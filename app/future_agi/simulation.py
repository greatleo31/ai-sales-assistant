"""Real, isolated ShoppingAgent simulation and replayable local evidence."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from contextlib import aclosing, asynccontextmanager, closing, contextmanager
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from .contracts import SCHEMA_VERSION, RunResult, RunSpec
from .evaluation import evaluate_turn
from .experiment_diff import judge_unavailable
from .judges import RemoteJudge, generate_query
from .personas import CATALOG, CORE8, DATA, ROOT, LLMUserPolicy, SeededFSMPolicy, load_cases, read_json
from .privacy import canonical_json
from .settings import FutureAGISettings, get_settings
from .sse_parser import SSEChunkParser

if TYPE_CHECKING:
    from app.services.strategy_injector import StrategyInjector

# The production singletons are process global. Never overlap their database switches.
_RUN_LOCK = threading.Lock()
_TURN_TIMEOUT = 60
_CASE_TIMEOUT = 180
_CASE_TOKEN_BUDGET = 256000


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _manifest(spec: RunSpec, injector: StrategyInjector, path: Path) -> dict:
    from app.config import settings

    prefix = injector.compile_prompt(user_query="", jev_decision={})["static_prefix"]
    scope = dict(catalog_sha256=_sha(CATALOG), registry_sha256=_sha(DATA / "spec_registry.json"),
                 policy_sha256=_sha(DATA / "platform_rules.json"), orders_sha256=_sha(DATA / "mock_orders.json"),
                 conflicts_sha256=_sha(DATA / "conflict_pairs.json"), images_sha256=_sha(DATA / "image_manifest.json"),
                 mode=spec.mode, offline=spec.offline, seed=spec.seed, max_turns=spec.max_turns)
    versions = {}
    for dist in ("fi-sdk", "futureagi", "uvicorn", "httpx", "tiktoken"):
        try:
            versions[dist] = metadata.version(dist)
        except metadata.PackageNotFoundError:
            versions[dist] = None
    try:
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True,
                                      stderr=subprocess.DEVNULL, timeout=5).strip()
    except (OSError, subprocess.SubprocessError):
        sha = None
    return dict(scope, schema_version=SCHEMA_VERSION, git_sha=sha, run_id=spec.run_id,
                dataset_sha256=_sha(path), prefix_md5=hashlib.md5(prefix.encode("utf-8")).hexdigest(),
                variant_id=spec.variant_id, model=settings.llm_primary_model, target=spec.target,
                sdk_versions=versions, scope_signature=hashlib.sha256(canonical_json(scope)).hexdigest(),
                created_at=datetime.now(timezone.utc).isoformat(), incomplete=False)


@contextmanager
def _agent(tmp: Path, db: Path, injector: StrategyInjector):
    # AdminAnalyticsService initializes SQLite at import. Switch the environment first.
    key = "HUIGOU_ANALYTICS_DB_PATH"
    old = os.environ.get(key)
    default = Path(old) if old else DATA / "admin_analytics.db"
    os.environ[key] = str(db)
    try:
        from app.services import admin_analytics_service as admin
        from app.core import memory_store
        from app.future_agi import observe

        analytics = admin.analytics_service
        previous_db = default if analytics.db_path == db else analytics.db_path
        previous_store = memory_store._DEFAULT_MEMORY_STORE
        previous_observer = observe._instance
        old_sessions = None
        try:
            from app.core.chat_orchestrator import ShoppingAgentOrchestrator, _SESSION_RECOMMENDED_CACHE
            from app.services.jev_router import JevDecisionRouter

            old_sessions = set(_SESSION_RECOMMENDED_CACHE)
            analytics.switch_db_path(db)
            memory_store.get_memory_store(db)
            observer = observe.Observer(FutureAGISettings(
                mode="jsonl", sample_rate=1, spool_dir=tmp / "spool", batch_size=1))
            observe.set_observer_for_tests(observer)
            agent = ShoppingAgentOrchestrator(
                strategy_injector=injector, jev_router=JevDecisionRouter(api_key="", cache_path=tmp / "jev.json"))
            agent.memory_store.switch_db_path(db)
            yield agent, observer
        finally:
            # switch_db_path runs migrations. Restore references without opening the prior DB.
            analytics.db_path = previous_db
            if admin.ANALYTICS_DB_PATH == db:
                admin.ANALYTICS_DB_PATH = default
            if memory_store.DEFAULT_MEMORY_DB_PATH == db:
                memory_store.DEFAULT_MEMORY_DB_PATH = default
            memory_store._DEFAULT_MEMORY_STORE = previous_store
            observe.set_observer_for_tests(previous_observer)
            if old_sessions is not None:
                for sid in set(_SESSION_RECOMMENDED_CACHE) - old_sessions:
                    if sid.startswith("simulation-"):
                        _SESSION_RECOMMENDED_CACHE.pop(sid, None)
    finally:
        if old is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = old


def _free_port() -> int:
    while True:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            if port != 8000:
                return port


@asynccontextmanager
async def _server(tmp: Path, db: Path, offline: bool):
    import httpx

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    secret = secrets.token_urlsafe(48)
    env = dict(os.environ, HUIGOU_ANALYTICS_DB_PATH=str(db), HG_FI_MODE="jsonl",
               HG_FI_SPOOL_DIR=str(tmp / "spool"), HG_FI_SAMPLE_RATE="1", HG_FI_BATCH_SIZE="1",
               HG_FI_ADMIN_ENABLED="false", HG_FI_AGENTCC_ENABLED="false",
               TYPESAFE_API_KEY="", RERANK_ENABLED="false", LLM_FALLBACK_ENABLED="false",
               JWT_SECRET=secret, JWT_ALGORITHM="HS256", PYTHONDONTWRITEBYTECODE="1",
               PYTHONUTF8="1")
    if offline:
        env.update(LLM_PRIMARY_API_KEY="", EMBEDDING_API_KEY="")
    proc = subprocess.Popen([sys.executable, "-B", "-m", "uvicorn", "app.main:app",
                             "--host", "127.0.0.1", "--port", str(port), "--no-access-log",
                             "--log-level", "warning"], cwd=ROOT, env=env,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        async with httpx.AsyncClient(base_url=base, trust_env=False, timeout=1) as probe:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError("isolated uvicorn exited during startup")
                try:
                    if (await probe.get("/health")).status_code == 200 and db.is_file() and proc.poll() is None:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.1)
            else:
                raise TimeoutError("isolated uvicorn health check timed out")
        yield base, secret
    finally:
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def _audit(db: Path, evidence: dict):
    meta = evidence["decision_meta"]
    params = (meta.get("message_id"), meta.get("session_id"))
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        evidence["ticket_count"] = conn.execute(
            "SELECT count(*) FROM handoff_tickets WHERE message_id=? AND session_id=?", params).fetchone()[0]
        return conn.execute("SELECT passed, patch_action FROM hallucination_audit_logs "
                            "WHERE message_id=? AND session_id=?", params).fetchone()


async def _find_trace(spool: Path, trace_id: str) -> dict | None:
    if not trace_id:
        return None
    for _ in range(60):
        for path in spool.glob("*.jsonl"):
            for line in reversed(path.read_bytes().splitlines()):
                if trace_id.encode() in line:
                    try:
                        trace = json.loads(line)
                    except ValueError:  # writer still appending
                        continue
                    if trace["trace_id"] == trace_id:
                        return trace
        await asyncio.sleep(0.05)
    return None


async def _http_evidence(e: dict, tmp: Path, audit) -> None:
    meta, cards = e["decision_meta"], e["cards_final"]
    trace_id = e["telemetry"].get("trace_id")
    e.update(trace_id=trace_id, ledger=meta.get("decision_ledger"), evidence_missing=True,
             order_result=None, aftersales_result=None, rag_result=None)
    if cards.get("order_cards"):
        e["order_result"] = {"order_card": cards["order_cards"][0]}
    if cards.get("aftersales_card"):
        e["aftersales_result"] = {"aftersales_card": cards["aftersales_card"]}
    if cards.get("product_cards"):
        e["rag_result"] = {k: cards.get(k) for k in (
            "product_cards", "price_explain_cards", "kg_reasoning_card", "tradeoff_card")}
        e["rag_result"]["extracted_constraints"] = meta.get("extracted_constraints")
    trace = await _find_trace(tmp / "spool", trace_id)
    if not trace or trace["outcome"] not in ("ok", "blocked"):
        return
    spans = trace["spans"]
    attrs = {k: v for s in spans for k, v in s["attrs"].items()}
    # Stage 1 exposes a real aggregate order/aftersales span, not individual tool names.
    tools = {s["name"]: s["attrs"].get("huigou.tool.count") for s in spans if s["kind"] == "TOOL"}
    if (any(type(n) is not int or n < 0 for n in tools.values()) or
            (not tools and meta.get("primary_intent") in {"order_query", "aftersales_qa"})):
        return
    e.update(tool_counts=tools, tool_call_count=sum(tools.values()))
    if attrs.get("huigou.guard.blocked") or e["telemetry"].get("gateway_node") == "agentcc-policy-denied":
        e.update(guard_passed=False, patch_action="block", evidence_missing=False)
        return
    guard = attrs.get("huigou.guard.passed")
    action = (e.get("grounding_patch") or {}).get("patch_action") or attrs.get("huigou.guard.patch_action")
    if audit:
        if bool(audit[0]) != guard or (action and action != audit[1]):
            return
        action = audit[1]
    if type(guard) is bool and action:
        e.update(guard_passed=guard, patch_action=action, evidence_missing=False)


async def _stream(turn, sid, history, tmp, db, offline, agent, client, secret):
    args = dict(query=turn.query, session_id=sid, history=history, allow_remote_llm=not offline,
                allow_remote_embedding=False, enable_long_term_memory=False)
    if turn.image_path:
        path = Path(turn.image_path).resolve()
        if path.suffix != ".jpg" or path.parent != (DATA / "images").resolve():
            raise ValueError("invalid fixture image")
        args["image_base64"] = "data:image/jpeg;base64," + base64.b64encode(path.read_bytes()).decode("ascii")
    parser = SSEChunkParser()
    if agent is not None:
        sink = []
        async with aclosing(agent.stream_chat(**args, current_user=turn.current_user,
                                             strict_pbac=turn.strict_pbac, evidence_sink=sink.append)) as stream:
            async for chunk in stream:
                parser.feed(chunk)
        e = parser.finish()
        if (len(sink) == 1 and sink[0].get("message_id") == e["decision_meta"].get("message_id")
                and sink[0].get("trace_id") and sink[0]["trace_id"] == e["telemetry"].get("trace_id")):
            e.update({k: v for k, v in sink[0].items() if k != "decision_meta"})
        else:
            e["evidence_missing"] = True
        _audit(db, e)
    else:
        headers = {}
        if turn.current_user:
            import jwt

            claims = dict(turn.current_user, exp=int(time.time()) + 120)
            headers["Authorization"] = "Bearer " + jwt.encode(claims, secret, algorithm="HS256")
        async with client.stream("POST", "/api/v1/chat/stream", json=args, headers=headers) as response:
            response.raise_for_status()
            if not response.headers.get("content-type", "").startswith("text/event-stream"):
                raise ValueError("expected SSE")
            async for chunk in response.aiter_bytes():
                parser.feed(chunk)
        e = parser.finish()
        await _http_evidence(e, tmp, _audit(db, e))
    return e


def _local_evidence(value):
    """Retain local scoring inputs, stripping transport identifiers and binary data."""
    if isinstance(value, dict):
        return {k: _local_evidence(v) for k, v in value.items()
                if k not in {"message_id", "session_id", "client_ip", "user_id", "image_base64",
                             "data_url", "cos_image_url", "hook_id", "tracking_number", "user_agent"}}
    if isinstance(value, (set, frozenset)):
        value = sorted(value)
    if isinstance(value, (tuple, list)):
        return [_local_evidence(v) for v in value]
    return value


def _judges(spec: RunSpec):
    if get_settings().remote_judge:
        return [RemoteJudge(remote_judge=True, offline=spec.offline)]
    return []


async def _run_case(spec, policy, tmp, db, agent, client, secret):
    user = LLMUserPolicy(policy, None if spec.offline else generate_query) if spec.mode == "llm" else policy
    history = []
    sid = "simulation-" + secrets.token_hex(16)
    deadline = time.monotonic() + _CASE_TIMEOUT
    tokens = 0
    previous = None
    for i in range(1, policy.limit + 1):
        state = {"turn": i, "budget_exhausted": time.monotonic() >= deadline or tokens >= _CASE_TOKEN_BUDGET}
        turn = await asyncio.to_thread(user.next, state, previous)
        if turn is None:
            break
        try:
            e = await asyncio.wait_for(
                _stream(turn, sid, history, tmp, db, spec.offline, agent, client, secret),
                timeout=min(_TURN_TIMEOUT, deadline - time.monotonic()))
        except Exception as exc:
            e = SSEChunkParser().finish()
            e.update(evidence_missing=True, transport_error=type(exc).__name__)
        e.update(case_id=policy.case_id, scenario=policy.scenario, turn=i, seed=spec.seed,
                 query=turn.query, strict_pbac=turn.strict_pbac, expected_spec=turn.expected_spec,
                 previous_reply=(previous or {}).get("text_final", ""),
                 source="synthetic" if policy.builtin else policy.case.get("source", "dataset"),
                 review_status=policy.case.get("review_status"), redacted=policy.case.get("redacted") is True)
        previous = e
        tokens += sum(e["telemetry"].get(k, 0) for k in ("llm_input_tokens", "llm_output_tokens"))
        history.extend([{"role": "user", "content": turn.query},
                        {"role": "assistant", "content": e["text_final"][:2000]}])
        yield _local_evidence(e)
        if e.get("transport_error"):
            break


@asynccontextmanager
async def _transport(spec, tmp, db, injector):
    if spec.target == "http":
        async with _server(tmp, db, spec.offline) as (base, secret):
            yield None, base, secret
    else:
        with _agent(tmp, db, injector) as (agent, observer):
            await observer.start()
            try:
                yield agent, None, None
            finally:
                await observer.shutdown()


@asynccontextmanager
async def _client(base):
    if base:
        import httpx

        async with httpx.AsyncClient(base_url=base, timeout=_TURN_TIMEOUT, trust_env=False) as client:
            yield client
    else:
        yield None


def _write_results(out: Path, manifest: dict, scores: list[dict]) -> RunResult:
    passed = bool(scores) and all(r["hard_pass"] for r in scores)
    incomplete = manifest["incomplete"] or any(r["evidence_missing"] or not r["protocol_complete"] for r in scores)
    unavailable = any(judge_unavailable(r) for r in scores)
    code = 2 if incomplete or not scores else 3 if unavailable else 0 if passed else 1
    suite = ET.Element("testsuite", name="huigou", tests=str(len(scores)), failures="0")
    failures = 0
    with (out / "scores.jsonl").open("wb") as f:
        for r in scores:
            f.write(canonical_json(r) + b"\n")
            case = ET.SubElement(suite, "testcase", classname=r["scenario"], name=f"{r['case_id']}.{r['turn']}")
            if not r["hard_pass"] or judge_unavailable(r):
                failures += 1
                ET.SubElement(case, "failure", message=r["root_cause"]).text = json.dumps(
                    [r["cnt_stage"], r["violations"], r["oracle_errors"], r["missing_fields"]])
    if manifest["incomplete"]:
        failures += 1
        suite.set("tests", str(len(scores) + 1))
        ET.SubElement(ET.SubElement(suite, "testcase", name="coverage"), "failure", message="incomplete")
    suite.set("failures", str(failures))
    ET.ElementTree(suite).write(out / "junit.xml", encoding="utf-8", xml_declaration=True)
    manifest.update(turn_count=len(scores), exit_code=code, hard_pass=passed and not incomplete)
    (out / "manifest.json").write_bytes(canonical_json(manifest) + b"\n")
    return RunResult(manifest["run_id"], out / "manifest.json", out / "trajectories.jsonl",
                     out / "scores.jsonl", manifest["hard_pass"], code)


def rescore(directory: Path) -> dict:
    manifest = read_json(directory / "manifest.json")
    catalog = {x["sku_id"]: x for x in read_json(CATALOG)}
    rows = [json.loads(s) for s in (directory / "trajectories.jsonl").read_bytes().splitlines() if s.strip()]
    scores = [evaluate_turn(r, r["expected_spec"], catalog_by_id=catalog,
                            baseline_prefix_md5=manifest["prefix_md5"]) for r in rows]
    incomplete = (not scores or manifest["incomplete"] or len(scores) != manifest["turn_count"]
                  or manifest["catalog_sha256"] != _sha(CATALOG)
                  or len({(r["case_id"], r["turn"], r["seed"]) for r in rows}) != len(rows)
                  or any(r["evidence_missing"] or not r["protocol_complete"] for r in scores))
    passed = sum(r["hard_pass"] for r in scores)
    return {"run_id": manifest["run_id"], "turns": len(scores), "passed": passed,
            "semantic_mean": sum(r["semantic_mean"] for r in scores) / len(scores) if scores else None,
            "exit_code": 2 if incomplete else int(passed != len(scores))}


async def run_suite(spec: RunSpec, *, strategy_injector: StrategyInjector | None = None) -> RunResult:
    if strategy_injector is not None and spec.target != "orchestrator":
        raise ValueError("strategy_injector is only supported for target='orchestrator'")
    if spec.target not in ("orchestrator", "http") or spec.mode not in ("fsm", "llm") or not 1 <= spec.max_turns <= 8:
        raise ValueError("invalid RunSpec")
    if not _RUN_LOCK.acquire(blocking=False):
        raise RuntimeError("simulation already running in this process")
    try:
        from app.config import settings
        from app.services.strategy_injector import StrategyInjector
        if not spec.offline and any(urlsplit(url).port == 8000 for url in (
                settings.llm_primary_base_url, settings.llm_primary_responses_url,
                settings.llm_fallback_base_url if settings.llm_fallback_enabled else "")):
            raise ValueError("port 8000 is reserved")
        path = CORE8 if str(spec.dataset_path) == "core8" else Path(spec.dataset_path)
        cases = load_cases(path)
        injector = strategy_injector if strategy_injector is not None else StrategyInjector()
        manifest = _manifest(spec, injector, path)
        out = Path(spec.output_dir)
        out.mkdir(parents=True, exist_ok=True)
        scores = []
        judges = _judges(spec)
        with tempfile.TemporaryDirectory(prefix="huigou-sim-") as name:
            tmp = Path(name).resolve()
            db = tmp / "simulation.sqlite"
            async with _transport(spec, tmp, db, injector) as (agent, base, secret):
                with (out / "trajectories.jsonl").open("wb") as f:
                    for data in cases:
                        policy = SeededFSMPolicy(data, spec.seed, spec.max_turns)
                        completed = 0
                        async with _client(base) as client:
                            async for e in _run_case(spec, policy, tmp, db, agent, client, secret):
                                result = await asyncio.to_thread(
                                    evaluate_turn, e, e["expected_spec"], catalog_by_id=policy.catalog,
                                    baseline_prefix_md5=manifest["prefix_md5"], judges=judges)
                                e["evidence_missing"] = result["evidence_missing"]
                                f.write(canonical_json(e) + b"\n")
                                scores.append(result)
                                completed += 1
                        if completed < policy.limit:
                            manifest["incomplete"] = True
        return _write_results(out, manifest, scores)
    finally:
        _RUN_LOCK.release()
