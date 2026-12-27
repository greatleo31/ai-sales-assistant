"""Isolated ECS import and latency checks, or an explicit Standalone OTLP canary."""
from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import math
import os
import pkgutil
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))


class CheckFailed(RuntimeError):
    """Only fixed diagnostic codes may be printed by the CLI."""


class _ExcludeOptional:
    names = {"numpy", "opentelemetry", "fi_instrumentation", "fi"}

    def find_spec(self, fullname, path=None, target=None):
        if fullname.partition(".")[0] in self.names:
            raise ModuleNotFoundError(name=fullname)


def _rss_mib() -> float:
    if os.name == "nt":
        import ctypes

        class Counters(ctypes.Structure):
            _fields_ = [("size", ctypes.c_ulong), ("faults", ctypes.c_ulong),
                        ("peak", ctypes.c_size_t), ("working_set", ctypes.c_size_t),
                        ("other", ctypes.c_size_t * 6)]

        info = Counters()
        info.size = ctypes.sizeof(info)
        if not ctypes.windll.psapi.GetProcessMemoryInfo(
                ctypes.c_void_p(-1), ctypes.byref(info), info.size):
            raise CheckFailed("RSS_UNAVAILABLE")
        return info.working_set / 2**20
    if sys.platform.startswith("linux"):
        pages = int(Path("/proc/self/statm").read_text().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE") / 2**20
    import resource

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (2**20 if sys.platform == "darwin" else 1024)


def _percentile(values, fraction):
    return round(sorted(values)[math.ceil(len(values) * fraction) - 1], 3)


async def _measure(concurrency, turns):
    from app.core.chat_orchestrator import ShoppingAgentOrchestrator
    from app.future_agi.observe import get_observer
    from app.services.admin_analytics_service import analytics_service
    from app.services.jev_router import JevDecisionRouter

    db = Path(os.environ["HUIGOU_ANALYTICS_DB_PATH"])
    agent = ShoppingAgentOrchestrator(jev_router=JevDecisionRouter(api_key="", cache_path=db.with_suffix(".json")))
    for service in (analytics_service, agent.memory_store):
        service.switch_db_path(db)
    observer = get_observer()
    ttft, total = [], []
    work = iter(range(turns))

    async def worker():
        for index in work:
            first = None
            done = False
            started = time.perf_counter()
            async for frame in agent.stream_chat(
                "推荐一款通勤电脑包", session_id=f"fi-bench-{index}", history=[],
                allow_remote_llm=False, allow_remote_embedding=False,
            ):
                if first is None and frame.startswith("event: text_delta"):
                    first = time.perf_counter()
                if frame.startswith("event: done"):
                    done = True
            if first is None or not done:
                raise CheckFailed("INCOMPLETE_TURN")
            total.append((time.perf_counter() - started) * 1000)
            ttft.append((first - started) * 1000)

    before = _rss_mib()
    await observer.start()
    try:
        await asyncio.gather(*(worker() for _ in range(min(concurrency, turns))))
    finally:
        await observer.shutdown(timeout_sec=15)
    stats = observer.snapshot()
    if stats["queue_depth"] or stats.get("last_error_code") == "SHUTDOWN_TIMEOUT":
        raise CheckFailed("INCOMPLETE_FLUSH")
    return {"p50_ttft_ms": _percentile(ttft, .50), "p95_ttft_ms": _percentile(ttft, .95),
            "p95_total_ms": _percentile(total, .95), "rss_delta_mib": round(_rss_mib() - before, 3),
            "dropped": stats["dropped"], "spooled": stats["spooled"]}


def _child(concurrency, turns):
    """Install guards before the first app import, only in a disposable process."""
    outbound = []
    importing = True

    def audit(event, args):
        # Windows asyncio creates a loopback socket pair for its wakeup pipe.
        if (os.name == "nt" and not importing and event == "socket.connect"
                and isinstance(args[1], tuple) and args[1][0] in {"127.0.0.1", "::1"}):
            return
        if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.sendto"}:
            outbound.append(event)
            raise CheckFailed("OFFLINE_NETWORK")
        if event == "sqlite3.connect" and Path(args[0]).resolve() == ROOT / "data/admin_analytics.db":
            raise CheckFailed("PRODUCTION_DB")

    sys.addaudithook(audit)
    sys.meta_path.insert(0, _ExcludeOptional())
    initial = set(threading.enumerate())
    import app.future_agi

    for module in pkgutil.walk_packages(app.future_agi.__path__, "app.future_agi."):
        importlib.import_module(module.name)
    importlib.import_module("app.core.llm_gateway")
    importlib.import_module("app.core.chat_orchestrator")
    if any(name.partition(".")[0] in _ExcludeOptional.names for name in sys.modules):
        raise CheckFailed("OPTIONAL_IMPORT")
    if set(threading.enumerate()) - initial:
        raise CheckFailed("IMPORT_THREAD")
    if outbound:
        raise CheckFailed("IMPORT_NETWORK")
    importing = False
    result = asyncio.run(_measure(concurrency, turns)) if turns else {"imported": True}
    if outbound:
        raise CheckFailed("OFFLINE_NETWORK")
    return result


def _worker_main():
    try:
        result = _child(*json.loads(sys.argv[1]))
    except CheckFailed as exc:
        result = {"error": str(exc)}
    except ModuleNotFoundError as exc:
        result = {"error": "MISSING_MODULE", "module": exc.name}
    except Exception as exc:
        result = {"error": type(exc).__name__}
    print(json.dumps(result))


def _isolated(mode, concurrency=1, turns=0):
    with tempfile.TemporaryDirectory(prefix="fi-doctor-") as tmp:
        env = dict(os.environ, HG_FI_MODE=mode, HG_FI_SAMPLE_RATE="1", PYTHONUTF8="1",
                   HUIGOU_ANALYTICS_DB_PATH=str(Path(tmp) / "audit.db"),
                   HG_FI_SPOOL_DIR=str(Path(tmp) / "spool"), HG_FI_AGENTCC_ENABLED="false",
                   FI_API_KEY="", FI_SECRET_KEY="", FI_TRACES_URL="", FI_BASE_URL="", FI_GRPC_URL="",
                   TYPESAFE_API_KEY="", RERANK_ENABLED="false", RERANK_API_KEY="", EMBEDDING_API_KEY="",
                   LLM_PRIMARY_API_KEY="", TIKTOKEN_CACHE_DIR=str(ROOT / "data/tiktoken_cache"))
        proc = subprocess.run(
            [sys.executable, "-B", "-c", "from scripts.fi_doctor import _worker_main; _worker_main()",
             json.dumps([concurrency, turns])], cwd=ROOT, env=env,
            capture_output=True, timeout=max(90, turns * 5))
        if proc.returncode or not proc.stdout.strip():
            raise CheckFailed(f"{mode}_CHILD_FAILED")
        result = json.loads(proc.stdout.splitlines()[-1])
        if "error" in result:
            raise CheckFailed(f"{mode}_{result['error']}" + (
                "_" + str(result["module"]) if result.get("module") else ""))
        return result


def _ecs(args):
    result = {"profile": "ecs", "offline": True}
    if args.assert_no_optional_deps or not args.benchmark:
        result["imports"] = {mode: _isolated(mode) for mode in ("off", "auto")}
    if args.benchmark:
        result.update(concurrency=args.concurrency, turns=args.turns)
        for mode in ("off", "jsonl"):
            result[mode] = _isolated(mode, args.concurrency, args.turns)
        baseline, observed = result["off"], result["jsonl"]
        result.update(observed)
        result["ttft_p95_delta_ms"] = round(observed["p95_ttft_ms"] - baseline["p95_ttft_ms"], 3)
        result["total_p95_delta_pct"] = round(100 * (
            observed["p95_total_ms"] / baseline["p95_total_ms"] - 1), 3)
        result["rss_delta_mib"] = round(observed["rss_delta_mib"] - baseline["rss_delta_mib"], 3)
    return result


def _contains_trace(value, trace_id):
    if isinstance(value, list):
        return any(_contains_trace(item, trace_id) for item in value)
    if isinstance(value, dict):
        for key, item in value.items():
            if (key in {"id", "traceId", "trace_id"} and isinstance(item, str)
                    and item.replace("-", "").lower() == trace_id):
                return True
            if _contains_trace(item, trace_id):
                return True
    return False


def _canary(args):
    from app.future_agi.contracts import SpanRecord, TurnTrace
    from app.future_agi.otlp_json import NoRedirectHandler, build_payload, trace_endpoint
    from app.future_agi.settings import get_settings, is_allowed_endpoint

    cfg = get_settings()
    base = (args.base_url or cfg.base_url or "http://127.0.0.1:18000").rstrip("/")
    traces = trace_endpoint(args.traces_url or cfg.traces_url or "http://127.0.0.1:4318")
    if not is_allowed_endpoint(base, has_credentials=True):
        raise CheckFailed("INVALID_ENDPOINT")
    if not cfg.api_key or not cfg.secret_key:
        raise CheckFailed("MISSING_CREDENTIALS")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirectHandler())

    def fetch(url, *, auth=False, body=None):
        headers = {"Content-Type": "application/json"}
        if auth:
            headers.update({"X-Api-Key": cfg.api_key, "X-Secret-Key": cfg.secret_key})
        req = urllib.request.Request(url, data=body, headers=headers)
        try:
            with opener.open(req, timeout=cfg.timeout_sec) as response:
                return response.status, response.read(1024 * 1024)
        except urllib.error.HTTPError as exc:
            exc.close()
            return exc.code, b""

    def synthetic():
        now = time.time_ns()
        span = SpanRecord(secrets.token_hex(16), secrets.token_hex(8), None, "agent.chat_turn",
                          "AGENT", now - 1000000, now, "ok", {"gen_ai.operation.name": "canary"})
        turn = TurnTrace(span.trace_id, span.span_id, True, "http_json", span.start_ns, now, "ok", (span,))
        return span.trace_id, json.dumps(build_payload([turn], cfg.project_name)).encode()

    if fetch(base + "/health/")[0] != 200:
        raise CheckFailed("HEALTH_FAILED")
    trace_id, payload = synthetic()
    status, raw = fetch(traces, body=payload, auth=True)
    if status != 200:
        raise CheckFailed(f"INGEST_HTTP_{status}")
    receipt = json.loads(raw or b"{}")
    if not isinstance(receipt, dict) or receipt.get("error") or receipt.get("partialSuccess"):
        raise CheckFailed("INGEST_REJECTED")
    anonymous, _ = fetch(traces, body=synthetic()[1])
    if anonymous not in (401, 403):
        raise CheckFailed("ANONYMOUS_NOT_REJECTED")
    if args.require_readback:
        for attempt in range(12):
            status, raw = fetch(f"{base}/tracer/trace/{trace_id}/", auth=True)
            if status == 200 and _contains_trace(json.loads(raw), trace_id):
                break
            if status not in (200, 404, 503) or attempt == 11:
                raise CheckFailed("READBACK_FAILED")
            time.sleep(.5)
    return {"profile": "standalone", "health": 200, "ingest": 200, "trace_id": trace_id,
            "anonymous_status": anonymous, "readback": True if args.require_readback else None}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, choices=("ecs", "standalone"))
    for name in ("offline", "assert-no-optional-deps", "benchmark", "canary", "require-readback"):
        parser.add_argument("--" + name, action="store_true")
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--turns", type=int, default=200)
    parser.add_argument("--traces-url")
    parser.add_argument("--base-url")
    args = parser.parse_args(argv)
    if min(args.concurrency, args.turns) < 1:
        parser.error("concurrency and turns must be positive")
    if args.profile == "ecs":
        if not args.offline or args.canary or args.require_readback:
            parser.error("ECS requires --offline and does not support canaries")
    elif not args.canary or args.offline or args.benchmark or args.assert_no_optional_deps:
        parser.error("Standalone requires an explicit online --canary")
    try:
        result = _ecs(args) if args.profile == "ecs" else _canary(args)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc) if isinstance(exc, CheckFailed)
                          else type(exc).__name__}))
        return 1
    print(json.dumps({"ok": True, **result}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
