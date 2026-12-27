"""Admin control plane. Router construction is the only initialization entry point."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Callable, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from app.core.rate_limiter import enforce_rate_limit
from app.core.security import get_current_admin

from .flywheel import read_dataset
from .jobs import ConflictError, ControlJobStore
from .platform_client import configured
from .privacy import assert_safe_export, project_safe
from .settings import get_settings
from .worker import HEAVY, FutureAGIWorker, experiment_diff

if TYPE_CHECKING:
    from app.services.admin_analytics_service import AdminAnalyticsService
    from .observe import Observer

Identifier = Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,95}$")]
TraceId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
Revision = Annotated[int, Field(strict=True, ge=1, le=2147483647)]
Source = Literal["dislikes", "hallucinations", "handoffs", "sim_failures"]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Submission(Body):
    request_id: Identifier


class Export(Submission):
    sources: list[Source] = Field(min_length=1, max_length=4)
    since: str | None = None
    until: str | None = None
    limit: int = Field(default=1000, ge=1, le=20000)

    @field_validator("since", "until")
    @classmethod
    def timestamp(cls, value):
        if value is None:
            return None
        if not re.fullmatch(r"\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d{1,6})?)?(?:Z|[+-]\d\d:\d\d)?)?", value):
            raise ValueError("INVALID_TIMESTAMP")
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if not parsed.tzinfo:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat()

    @model_validator(mode="after")
    def check_range(self):
        if self.since and self.until and datetime.fromisoformat(self.since) > datetime.fromisoformat(self.until):
            raise ValueError("INVALID_RANGE")
        return self


class Review(Body):
    decision: Literal["verified", "rejected"]
    expected_revision: Revision


class Push(Submission):
    expected_revision: Revision


class Simulation(Submission):
    suite: Identifier
    mode: Literal["fsm", "llm"] = "fsm"
    seed: int = Field(default=42, ge=0, le=2147483647)
    max_turns: int = Field(default=8, ge=1, le=8)


class Experiment(Submission):
    dataset_id: Identifier
    variant_id: Identifier
    mode: Literal["fsm", "llm"] = "fsm"


class Optimization(Submission):
    dataset_id: Identifier
    baseline_id: Identifier
    budget: int = Field(ge=1, le=100)


def _require_real_admin(request: Request, admin=Depends(get_current_admin)):
    if admin.get("auth_type") == "open_mode":
        raise HTTPException(403, "OPEN_MODE_FORBIDDEN")
    if admin.get("tenant_id", "platform_huigou") != "platform_huigou":
        raise HTTPException(403, "OUT_OF_SCOPE")
    allowed = {"baseline_id"} if request.url.path.endswith("/diff") else set()
    if set(request.query_params) - allowed or len(request.query_params.getlist("baseline_id")) > 1:
        raise HTTPException(422, "UNKNOWN_PARAMETER")
    enforce_rate_limit("future-agi:" + str(admin.get("sub") or admin.get("username") or "admin"))
    return admin


def _require_super_admin(admin=Depends(_require_real_admin)):
    if admin.get("role") != "super_admin":
        raise HTTPException(403, "SUPER_ADMIN_REQUIRED")
    return admin


def _installed(name):
    try:
        return find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _inspect(item):
    try:
        if item["kind"] == "dataset":
            return read_dataset(item)
        raw = Path(item["path"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != item["sha256"]:
            raise ValueError("ARTIFACT_CHANGED")
        meta = json.loads(item["metadata_json"])
        report = {"content_hash": item["sha256"], "action": item["kind"],
                  "outcome": "ok" if meta.get("hard_pass") is True else "blocked"}
        assert_safe_export(report, purpose="audit")
        return report
    except FileNotFoundError:
        raise HTTPException(404, "NOT_FOUND") from None
    except (ValueError, TypeError, OSError, RecursionError):
        raise HTTPException(403, "UNSAFE_ARTIFACT") from None


def build_router(*, analytics: AdminAnalyticsService, observability: Observer,
                 sanitize_url: Callable[[str], str]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/admin/future-agi", tags=["future-agi-control"],
                       dependencies=[Depends(get_current_admin), Depends(_require_real_admin)])
    settings = get_settings()
    store = ControlJobStore(settings.spool_dir / "fi_control.db")
    worker = FutureAGIWorker(store, analytics.db_path, observability, settings)

    def audit(admin, action, key, status):
        summary = {"action": action, "status": status, "count": 1}
        assert_safe_export(summary, purpose="audit")
        operator = str(admin.get("sub") or admin.get("username") or "admin")
        analytics.record_admin_audit(operator_id=hashlib.sha256(operator.encode()).hexdigest(),
                                     action=action, resource_type="future_agi", resource_id=key,
                                     client_ip="redacted", diff_snapshot=summary)

    def submit(kind, body, admin, tasks, **extra):
        if kind in HEAVY and settings.role != "workbench":
            raise HTTPException(503, "CAPABILITY_UNAVAILABLE_ON_EDGE")
        if kind == "dataset_export" and settings.role == "edge" and getattr(body, "limit", 0) > 2000:
            raise HTTPException(422, "EDGE_EXPORT_LIMIT_EXCEEDED")
        payload = body.model_dump(exclude={"request_id"})
        try:
            job = store.create_job(kind, body.request_id, {**payload, **extra})
        except ConflictError:
            raise HTTPException(409, "REQUEST_ID_CONFLICT") from None
        audit(admin, kind, job["id"], job["state"])
        if job["state"] == "queued":
            tasks.add_task(worker.run_job_once, job["id"])
        return {"job_id": job["id"], "state": job["state"]}

    @router.get("/status")
    def status():
        simulation = settings.role == "workbench" and _installed("app.future_agi.simulation")
        caps = {"dataset_export": True, "dataset_push": configured(settings) and _installed("fi"),
                "simulation": simulation, "experiment": simulation,
                "optimization": simulation and _installed("app.future_agi.experiment_diff")}
        config = project_safe({"role": settings.role, "mode": settings.mode,
                               "push_enabled": settings.push_enabled, "sample_rate": settings.sample_rate,
                               "admin_enabled": settings.admin_enabled}, purpose="status")
        url = settings.traces_url or settings.base_url or settings.grpc_url
        if url:
            try:
                sanitize_url(url)
            except (TypeError, ValueError):
                pass
            # Even a public hostname can contain credentials or tenant information.
            config["collector"] = "internal://fi-collector"
        snapshot = project_safe(observability.snapshot(), purpose="status")
        for k, value in list(snapshot.items()):
            if value and value in (settings.api_key, settings.secret_key, settings.agentcc_api_key):
                del snapshot[k]
        return {"capabilities": caps, "observability": snapshot, "config": config,
                "control_plane_status": snapshot.get("control_plane_status", "loaded")}

    @router.get("/traces/{trace_id}")
    def trace(trace_id: TraceId):
        uri = Path(analytics.db_path).resolve().as_uri() + "?mode=ro"
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as db:
                row = db.execute("""SELECT primary_intent,prefix_cache_aligned,ttft_ms,total_rtt_ms
                    FROM chat_audit_logs WHERE trace_id=? AND tenant_id='platform_huigou' LIMIT 1""",
                                 (trace_id,)).fetchone()
        except sqlite3.OperationalError:
            row = None
        if not row:
            raise HTTPException(404, "TRACE_NOT_FOUND")
        return {"trace_id": trace_id, "summary": project_safe({
            "huigou.primary_intent": row[0], "huigou.prefix_cache_aligned": bool(row[1]),
            "huigou.ttft_ms": row[2], "huigou.total_rtt_ms": row[3]}, purpose="span")}

    @router.post("/datasets/export", status_code=202)
    def export(body: Export, tasks: BackgroundTasks, admin=Depends(_require_super_admin)):
        return submit("dataset_export", body, admin, tasks)

    @router.post("/datasets/{dataset_id}/review")
    def review(dataset_id: Identifier, body: Review, admin=Depends(_require_super_admin)):
        item = store.get_artifact(dataset_id)
        if not item or item["kind"] != "dataset":
            raise HTTPException(404, "NOT_FOUND")
        if body.decision == "verified":
            _inspect(item)
        try:
            row = store.review_artifact(dataset_id, body.decision, body.expected_revision)
        except KeyError:
            raise HTTPException(404, "NOT_FOUND") from None
        except ConflictError:
            raise HTTPException(409, "REVISION_CONFLICT") from None
        audit(admin, "dataset_review", dataset_id, row["review_status"])
        return {k: row[k] for k in ("id", "revision", "review_status")}

    @router.post("/datasets/{dataset_id}/push", status_code=202)
    def push(dataset_id: Identifier, body: Push, tasks: BackgroundTasks, admin=Depends(_require_super_admin)):
        try:
            store.require_verified(dataset_id, body.expected_revision)
        except KeyError:
            raise HTTPException(404, "NOT_FOUND") from None
        except ConflictError:
            raise HTTPException(409, "DATASET_NOT_VERIFIED_OR_STALE") from None
        if not configured(settings) or not _installed("fi"):
            raise HTTPException(503, "PLATFORM_UNAVAILABLE")
        return submit("dataset_push", body, admin, tasks, dataset_id=dataset_id)

    @router.post("/simulations", status_code=202)
    def simulate(body: Simulation, tasks: BackgroundTasks, admin=Depends(_require_super_admin)):
        return submit("simulation", body, admin, tasks)

    @router.post("/experiments", status_code=202)
    def experiment(body: Experiment, tasks: BackgroundTasks, admin=Depends(_require_super_admin)):
        return submit("experiment", body, admin, tasks)

    @router.get("/experiments/{exp_id}/diff")
    async def diff(exp_id: Identifier, baseline_id: Identifier):
        try:
            result = await experiment_diff(store, baseline_id, exp_id)
        except (KeyError, FileNotFoundError):
            raise HTTPException(404, "NOT_FOUND") from None
        except ValueError:
            raise HTTPException(403, "UNSAFE_ARTIFACT") from None
        if result.get("status") == "capability_unavailable":
            raise HTTPException(503, "SIMULATION_MODULE_UNAVAILABLE")
        return result

    @router.post("/optimizations", status_code=202)
    def optimize(body: Optimization, tasks: BackgroundTasks, admin=Depends(_require_super_admin)):
        return submit("optimization", body, admin, tasks)

    @router.get("/jobs/{job_id}")
    def job_status(job_id: Identifier):
        row = store.get_job(job_id)
        if not row:
            raise HTTPException(404, "NOT_FOUND")
        return {"job_id": row["id"], **{k: row[k] for k in ("state", "progress", "error_code", "artifact_id")}}

    @router.post("/jobs/{job_id}/cancel")
    def cancel(job_id: Identifier, body: Body | None = None, admin=Depends(_require_super_admin)):
        try:
            row = store.cancel_job(job_id)
        except KeyError:
            raise HTTPException(404, "NOT_FOUND") from None
        except ConflictError:
            raise HTTPException(409, "JOB_TERMINAL") from None
        audit(admin, "job_cancel", job_id, row["state"])
        return {"job_id": job_id, "state": row["state"]}

    @router.get("/artifacts/{artifact_id}")
    def artifact(artifact_id: Identifier, admin=Depends(_require_real_admin)):
        item = store.get_artifact(artifact_id)
        if not item:
            raise HTTPException(404, "NOT_FOUND")
        return {"artifact_id": item["id"], "kind": item["kind"], "revision": item["revision"],
                "review_status": item["review_status"], "content": _inspect(item)}

    return router
