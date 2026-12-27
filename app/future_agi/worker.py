"""Explicit, one-job-at-a-time runner. Importing this module starts no work."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .contracts import RunSpec, UnsafeExportError
from .flywheel import _project, export_dataset, read_dataset
from .jobs import ConflictError, ControlJobStore, active_job, check_active
from .optimizer import SLOTS, UNAVAILABLE, evaluate_candidate_variant, resolve, safe_diff
from .platform_client import push_verified
from .privacy import canonical_json
from .settings import FutureAGISettings

HEAVY = {"simulation", "experiment", "optimization"}
_HEAVY_EXEC_LOCK = threading.Lock()
_ROOT_DIR = Path(__file__).resolve().parents[2]


def _read_scores(path):
    text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    if isinstance(data, list):
        return data
    return data.get("results", data.get("scores", [data]))


def _run_artifact(store, key):
    job = store.get_job(key)
    item = store.get_artifact(job["artifact_id"] if job else key)
    if not item or item["kind"] not in ("experiment", "simulation"):
        raise KeyError(key)
    path = Path(item["path"])
    if hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
        raise UnsafeExportError("ARTIFACT_CHANGED")
    return item


def _experiment_diff_sync(store, baseline_id, exp_id):
    try:
        from app.future_agi.experiment_diff import compare_runs
    except ImportError:
        return dict(UNAVAILABLE)
    baseline, trial = (_run_artifact(store, key) for key in (baseline_id, exp_id))
    result = compare_runs(Path(baseline["path"]).parent, Path(trial["path"]).parent)
    return safe_diff(result)


async def experiment_diff(store, baseline_id, exp_id):
    return await asyncio.to_thread(_experiment_diff_sync, store, baseline_id, exp_id)


def _append_sim_failures(scores_path: Path, target_jsonl: Path) -> None:
    if not scores_path.exists():
        return
    rows = _read_scores(scores_path)
    failed = []
    for row in rows:
        if not isinstance(row, dict) or row.get("hard_pass") is True:
            continue
        viols = row.get("violations") or []
        vtype = None
        if viols and isinstance(viols[0], dict):
            vtype = viols[0].get("violation_type") or viols[0].get("type")
        elif row.get("oracle_errors"):
            vtype = str(row["oracle_errors"][0])
        failed.append({
            "case_id": row.get("case_id", ""),
            "scenario": row.get("scenario", "product"),
            "primary_intent": row.get("primary_intent") or "product_recommend",
            "sub_category": row.get("sub_category") or "unknown",
            "hard_pass": False,
            "root_cause": row.get("root_cause") or "CORE_LOGIC_LAYER",
            "violation_type": vtype,
            "created_at": datetime.now(timezone.utc).isoformat(),
        })
    if not failed:
        return
    target_jsonl.parent.mkdir(parents=True, exist_ok=True)
    with target_jsonl.open("ab") as stream:
        for item in failed:
            stream.write(canonical_json(item) + b"\n")


_SUBPROCESS_RUNNER = """
import asyncio, json, os, sys
from pathlib import Path
req = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
from app.future_agi.contracts import RunSpec
from app.future_agi.simulation import run_suite
spec = RunSpec(
    run_id=req['run_id'],
    dataset_path=Path(req['dataset_path']),
    output_dir=Path(req['output_dir']),
    seed=int(req['seed']),
    target='orchestrator',
    mode=req['mode'],
    offline=True,
    max_turns=int(req['max_turns']),
    variant_id=req['variant_id'],
)
if req['kind'] == 'optimization':
    from app.future_agi.optimizer import evaluate_candidate_variant
    res = asyncio.run(evaluate_candidate_variant(spec, eval_results=req['scores'], patch=req['patch']))
    out = {'status': res.get('status'), 'hard_pass': bool(res.get('hard_pass', False)),
           'manifest_path': str(spec.output_dir / 'candidate_manifest.json')}
else:
    kwargs = {}
    if req.get('patch'):
        from app.services.strategy_injector import StrategyInjector
        from app.future_agi.optimizer import compile_variant
        kwargs['strategy_injector'] = compile_variant(StrategyInjector(), req['patch'])
    run = asyncio.run(run_suite(spec, **kwargs))
    out = {'status': 'ok', 'hard_pass': bool(run.hard_pass),
           'manifest_path': str(run.manifest_path), 'scores_path': str(run.scores_path)}
Path(sys.argv[2]).write_text(json.dumps(out, ensure_ascii=False), encoding='utf-8')
"""


class FutureAGIWorker:
    def __init__(self, job_store: ControlJobStore, analytics_db_path: Path, observability,
                 settings: FutureAGISettings):
        self.store = job_store
        self.analytics_db_path = Path(analytics_db_path)
        self.observability = observability
        self.settings = settings
        self.worker_id = uuid.uuid4().hex

    async def process_next_job(self):
        return await self._claim(None)

    async def run_job_once(self, job_id):
        return await self._claim(job_id)

    async def _claim(self, job_id):
        await asyncio.to_thread(self.store.recover_expired_leases)
        job = await asyncio.to_thread(self.store.acquire_job, self.worker_id, job_id=job_id)
        if not job:
            return self.store.get_job(job_id) if job_id else None
        key = job["id"]
        token = active_job.set((self.store, key))
        task = asyncio.create_task(asyncio.to_thread(self._execute, job))
        try:
            while True:
                try:
                    result = await asyncio.wait_for(asyncio.shield(task), timeout=5)
                    break
                except asyncio.TimeoutError:
                    if task.done():
                        result = task.result()
                        break
                    if not await asyncio.to_thread(self.store.heartbeat, key, 0.5):
                        task.cancel()
                        self.store.recover_expired_leases()
                        return self.store.get_job(key)
            if result.get("status") == "capability_unavailable":
                return self.store.finish_job(key, result, error_code="capability_unavailable")
            return self.store.finish_job(key, result, artifact_id=result.get("artifact_id"))
        except asyncio.CancelledError:
            task.cancel()
            self.store.cancel_job(key)
            raise
        except ImportError:
            code = "capability_unavailable"
        except (PermissionError, UnsafeExportError):
            code = "POLICY_DENIED"
        except ConflictError:
            code = "CONFLICT"
        except (KeyError, FileNotFoundError):
            code = "NOT_FOUND"
        except Exception:
            code = "EXECUTION_FAILED"
        finally:
            active_job.reset(token)
        return self.store.finish_job(key, error_code=code)

    def _execute(self, job):
        kind, key = job["kind"], job["id"]
        payload = json.loads(job["payload_json"])
        root = self.settings.spool_dir / "jobs" / key
        if not self.store.heartbeat(key, 0.1):
            raise ConflictError("INACTIVE_JOB")
        if kind == "dataset_export":
            return export_dataset(payload, analytics_db_path=self.analytics_db_path,
                                  output_dir=root, job_store=self.store,
                                  sim_failures_path=self.settings.spool_dir / "sim_failures.jsonl")
        if kind == "dataset_push":
            return push_verified(payload["dataset_id"], payload["expected_revision"],
                                 job_store=self.store, settings=self.settings)
        if kind not in HEAVY or self.settings.role != "workbench":
            return dict(UNAVAILABLE)
        # Verify optional capability availability before spawning isolated OS process.
        import app.future_agi.simulation  # noqa: F401
        if kind == "optimization":
            import app.future_agi.experiment_diff  # noqa: F401
        while not _HEAVY_EXEC_LOCK.acquire(timeout=0.25):
            check_active()
        try:
            return self._run_isolated(kind, key, payload, root)
        finally:
            _HEAVY_EXEC_LOCK.release()

    def _run_isolated(self, kind, key, payload, root):
        root.mkdir(parents=True, exist_ok=True)
        dataset_id = payload.get("dataset_id") or payload.get("suite")
        if kind == "simulation" and dataset_id == "core8":
            dataset_path = "core8"
        else:
            if kind == "simulation" and dataset_id in {"smoke", "default"}:
                rows = [_project("sim_failures", {"primary_intent": intent})
                        for intent in ("order_query", "product_recommend", "aftersales_qa")]
            else:
                dataset = self.store.get_artifact(dataset_id)
                if not dataset:
                    raise KeyError(dataset_id)
                rows = read_dataset(dataset)
            path = root / "input.jsonl"
            path.write_bytes(b"".join(canonical_json(row) + b"\n" for row in rows))
            dataset_path = str(path)

        req_data = {
            "kind": kind,
            "run_id": key,
            "dataset_path": dataset_path,
            "output_dir": str(root / "run"),
            "seed": int(payload.get("seed", 42)),
            "mode": payload.get("mode", "fsm"),
            "max_turns": int(payload.get("max_turns", 8)),
            "variant_id": payload.get("variant_id", "baseline"),
            "patch": None,
            "scores": None,
        }
        if kind == "optimization":
            base = _run_artifact(self.store, payload["baseline_id"])
            meta = json.loads(base["metadata_json"])
            if meta["dataset_id"] != dataset_id:
                raise ConflictError("DATASET_MISMATCH")
            req_data["scores"] = _read_scores(Path(meta["scores_path"]))
            req_data["seed"] = int(meta["seed"])
            req_data["mode"] = meta["mode"]
            req_data["max_turns"] = int(meta["max_turns"])
            req_data["patch"] = dict(list(SLOTS.items())[:payload["budget"]])
        elif req_data["variant_id"] != "baseline":
            candidate = self.store.get_artifact(req_data["variant_id"])
            if not candidate or candidate["kind"] != "optimization":
                raise KeyError(req_data["variant_id"])
            data = Path(candidate["path"]).read_bytes()
            if hashlib.sha256(data).hexdigest() != candidate["sha256"]:
                raise UnsafeExportError("ARTIFACT_CHANGED")
            req_data["patch"] = json.loads(data)["patch"]

        req_file = root / "job_req.json"
        res_file = root / "job_res.json"
        req_file.write_text(json.dumps(req_data, ensure_ascii=False), encoding="utf-8")
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["HUIGOU_ANALYTICS_DB_PATH"] = str(root / "isolated_audit.db")
        env["HG_FI_MODE"] = "off"
        env["TYPESAFE_API_KEY"] = ""
        env["RERANK_ENABLED"] = "false"
        proc = subprocess.Popen(
            [sys.executable, "-B", "-c", _SUBPROCESS_RUNNER, str(req_file), str(res_file)],
            cwd=str(_ROOT_DIR), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        )
        try:
            while proc.poll() is None:
                check_active()
                time.sleep(0.25)
        except BaseException:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
            raise
        if proc.returncode != 0 or not res_file.exists():
            raise RuntimeError("ISOLATED_WORKER_FAILED")
        out = json.loads(res_file.read_text(encoding="utf-8"))
        if kind == "optimization":
            if out.get("status") != "candidate_only":
                return out
            manifest = Path(out["manifest_path"])
            metadata = {"hard_pass": out["hard_pass"], "status": "candidate_only"}
        else:
            manifest = Path(out["manifest_path"])
            scores_path = Path(out["scores_path"])
            _append_sim_failures(scores_path, self.settings.spool_dir / "sim_failures.jsonl")
            metadata = dict(hard_pass=out["hard_pass"], scores_path=str(scores_path), dataset_id=dataset_id,
                            seed=req_data["seed"], mode=req_data["mode"], max_turns=req_data["max_turns"])
        if hasattr(self.store, "purge_expired_artifacts"):
            self.store.purge_expired_artifacts()
        expiry = datetime.now(timezone.utc) + timedelta(hours=self.settings.retention_hours)
        item = self.store.register_artifact(kind, manifest, hashlib.sha256(manifest.read_bytes()).hexdigest(),
                                            metadata, expiry.isoformat())
        return {"artifact_id": item["id"], "hard_pass": metadata["hard_pass"]}
