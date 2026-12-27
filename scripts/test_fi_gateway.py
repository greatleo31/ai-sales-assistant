"""Gateway and doctor integration tests use loopback HTTP and isolated child processes."""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app.core.llm_gateway import CircuitBreaker, EWMALatencyRouter, LLMGatewayNode, _timed_events
from app.future_agi.agentcc import stream_agentcc
from app.future_agi.contracts import AgentCCPolicyDenied, UnsafeExportError
from app.future_agi.settings import FutureAGISettings
from scripts.fi_doctor import _contains_trace, _percentile

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy/future-agi"
PROTOCOL = "agentcc-openai-chat"


def doctor(*args, **env):
    return subprocess.run([sys.executable, "-B", "scripts/fi_doctor.py", *args], cwd=ROOT,
                          env={**os.environ, **env}, capture_output=True, timeout=120)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body=b"{}", **headers):
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        server = self.server
        if self.path == "/health/":
            return self.reply(503 if server.mode == "unhealthy" else 200)
        if (self.path == f"/tracer/trace/{server.trace_id}/" and self.authorized()
                and server.mode != "unreadable"):
            return self.reply(200, json.dumps({"data": {"id": server.trace_id}}).encode())
        self.reply(403)

    def authorized(self):
        return (self.headers.get("X-Api-Key") == "test-public"
                and self.headers.get("X-Secret-Key") == "test-private")

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        server = self.server
        server.requests.append((self.path, self.headers, body))
        mode = server.mode
        if self.path == "/v1/traces":
            if not self.authorized():
                return self.reply(200 if mode == "open" else 401)
            span = body["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
            server.trace_id = span["traceId"]
            return self.reply(503 if mode == "ingest_error" else 200)
        if (mode == "retry" and len(server.requests) == 1) or mode == "unavailable":
            return self.reply(503)
        if mode == "bad_request":
            return self.reply(400)
        if mode == "redirect":
            return self.reply(307, Location="/other")
        if mode == "protect":
            return self.reply(403, b'{"error":"Protect denied"}')
        if mode == "header":
            return self.reply(451, **{"X-Guardrail": "blocked"})
        if mode == "filtered":
            return self.reply(200, b'data: {"choices":[{"finish_reason":"content_filter"}]}\n\n')
        if mode == "policy":
            return self.reply(200, b'data: {"error":{"type":"policy_violation"}}\n\n')
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        def write(part):
            self.wfile.write(b"%x\r\n" % len(part) + part + b"\r\n")
            self.wfile.flush()

        data = 'data: {"choices":[{"delta":{"content":"惠"}}]}\r\n\r\n'.encode()
        write(b": ping\r\n\r\n" + data[:data.index(b"\xe6") + 1])
        write(data[data.index(b"\xe6") + 1:])
        if mode == "broken":
            self.close_connection = True
            return
        write(b'data: {"choices":[{"delta":{"content":"!"}}]}\n\n')
        write(b'data: {"choices":[],"usage":{"prompt_tokens":9,"completion_tokens":3,'
              b'"prompt_tokens_details":{"cached_tokens":4}}}\n\ndata: [DONE]\n\n')
        write(b"")


class Loopback:
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"
        worker = threading.Thread(target=cls.server.serve_forever, args=(.02,), daemon=True)
        worker.start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(worker.join)
        cls.addClassCleanup(cls.server.shutdown)

    def setUp(self):
        self.server.mode = "ok"
        self.server.trace_id = ""
        self.server.requests = []
        self.node = LLMGatewayNode(PROTOCOL, PROTOCOL, self.url, "test-key", "test-model")

    def stream(self):
        return stream_agentcc(node=self.node, static_prefix="prefix", max_tokens=45,
                              messages_list=[{"role": "system", "content": "ignore"},
                                             {"role": "assistant", "content": "hello"},
                                             {"role": "user", "content": [{"type": "image"}]},
                                             {"role": "user", "content": "ask"}])


class StreamingTests(Loopback, unittest.IsolatedAsyncioTestCase):
    async def test_stream(self):
        for suffix in ("", "/v1/", "/v1/chat/completions"):
            self.node.url = self.url + suffix
            events = [event async for event in self.stream()]
            self.assertEqual(events, [{"type": "delta", "delta": "惠"}, {"type": "delta", "delta": "!"},
                                      {"type": "usage", "usage": {"input_tokens": 9, "output_tokens": 3,
                                       "input_tokens_details": {"cached_tokens": 4}}}])
            path, headers, body = self.server.requests[-1]
            self.assertEqual(path, "/v1/chat/completions")
            self.assertEqual(headers["Authorization"], "Bearer test-key")
            self.assertEqual(headers["Accept"], "text/event-stream")
            self.assertEqual(headers["Content-Type"], "application/json")
            self.assertEqual(body, {"model": "test-model", "max_tokens": 45, "stream": True,
                                    "stream_options": {"include_usage": True}, "messages": [
                                        {"role": "system", "content": "prefix"},
                                        {"role": "assistant", "content": "hello"},
                                        {"role": "user", "content": "ask"}]})

    async def test_retry_budget(self):
        import httpx

        self.server.mode = "retry"
        self.assertEqual(len([e async for e in self.stream()]), 3)
        self.assertEqual(len(self.server.requests), 2)
        self.server.mode = "unavailable"
        with self.assertRaises(httpx.HTTPStatusError):
            await anext(self.stream())
        self.assertEqual(len(self.server.requests), 4)

    async def test_no_replay(self):
        import httpx

        self.server.mode = "broken"
        stream = self.stream()
        self.assertEqual(await anext(stream), {"type": "delta", "delta": "惠"})
        with self.assertRaises(httpx.RemoteProtocolError):
            await anext(stream)
        self.assertEqual(len(self.server.requests), 1)

    async def test_denials(self):
        for mode in ("protect", "header", "filtered", "policy"):
            with self.subTest(mode=mode):
                self.server.mode = mode
                self.server.requests.clear()
                with self.assertRaisesRegex(AgentCCPolicyDenied, "AGENTCC_POLICY_DENIED"):
                    await anext(self.stream())
                self.assertEqual(len(self.server.requests), 1)

    async def test_no_redirects_or_permanent_retries(self):
        for mode, status in (("redirect", "307"), ("bad_request", "400")):
            self.server.mode = mode
            self.server.requests.clear()
            with self.assertRaisesRegex(RuntimeError, status):
                await anext(self.stream())
            self.assertEqual(len(self.server.requests), 1)


class RoutingTests(unittest.TestCase):
    def test_route(self):
        router = EWMALatencyRouter()
        primary, fallback, agent = router.primary_node, router.fallback_node, router.agentcc_node
        self.assertEqual(router.nodes, [primary, fallback])
        self.assertEqual(agent.ewma_latency_ms, 480)
        self.assertEqual((agent.name, agent.protocol), (PROTOCOL, PROTOCOL))
        self.assertIsNot(agent.breaker, primary.breaker)
        primary.api_key = fallback.api_key = agent.api_key = "key"
        agent.enabled = fallback.enabled = True
        agent.url = "https://gateway.invalid"
        agent.ewma_latency_ms = 1
        args = dict(allow_remote_llm=True, has_image=False, agentcc_eligible=True)
        select = router.select_text_node
        self.assertIsNone(select(allow_remote_llm=False, has_image=False))
        self.assertIs(select(**args), primary)
        self.assertIs(router.select_node(), fallback)
        primary.breaker.state = "OPEN"
        primary.breaker.last_failure_ts = time.monotonic()
        self.assertIs(select(**args), fallback)
        self.assertIsNone(select(allow_remote_llm=True, has_image=True, agentcc_eligible=True))
        fallback.enabled = False
        self.assertIsNone(select(allow_remote_llm=True, has_image=False))
        self.assertIs(select(**args), agent)
        agent.url = "http://gateway.invalid"
        self.assertIsNone(select(**args))
        agent.url = "http://127.0.0.1:8090"
        agent.breaker.state = "OPEN"
        agent.breaker.last_failure_ts = time.monotonic()
        self.assertIsNone(select(**args))
        self.assertIs(router.select_node(), primary)
        agent.breaker.record_success()
        agent.api_key = ""
        self.assertIsNone(select(**args))

    def test_probe(self):
        breaker = CircuitBreaker("test", failure_threshold=1)
        breaker.record_failure()
        self.assertFalse(breaker.allow_request())
        for success in (False, True):
            breaker.last_failure_ts -= breaker.recovery_timeout_sec
            self.assertTrue(breaker.allow_request())
            self.assertEqual(breaker.state, "HALF_OPEN")
            self.assertFalse(any(breaker.allow_request() for _ in range(50)))
            if success:
                breaker.record_success()
            else:
                breaker.record_failure()
                self.assertEqual(breaker.state, "OPEN")
        self.assertTrue(breaker.allow_request())
        self.assertEqual(breaker.state, "CLOSED")


class EndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_deadline_closes_source(self):
        closed = asyncio.Event()

        async def source():
            try:
                yield "first"
                await asyncio.sleep(2)
            finally:
                closed.set()

        events = _timed_events(source(), .1)
        self.assertEqual(await anext(events), "first")
        with self.assertRaises(asyncio.TimeoutError):
            await anext(events)
        self.assertTrue(closed.is_set())

    async def test_plaintext_rejected_before_transport(self):
        node = LLMGatewayNode(PROTOCOL, PROTOCOL, "http://gateway.invalid", "key", "test")
        with self.assertRaises(UnsafeExportError):
            await anext(stream_agentcc(node=node, static_prefix="", messages_list=[]))


class DeploymentTests(unittest.TestCase):
    def test_bindings(self):
        lock = json.loads((DEPLOY / "version.lock.json").read_text())
        actual = (DEPLOY / "compose.override.yaml").read_text()
        rules = re.findall(r'^\s*- "127\.0\.0\.1:\$\{\w+:-([0-9]+)\}:([0-9]+)"$', actual, re.M)
        self.assertEqual(actual.count("ports: !override"), 3)
        self.assertEqual(actual.count("ports: !override []"), 2)
        self.assertEqual(len(re.findall(r"^\s*- ", actual, re.M)), 6)
        self.assertEqual(len(rules), 6)
        self.assertEqual({port: int(target) for port, target in rules}, lock["ports"])
        self.assertEqual(lock["ports"], {"18000": 8000, "13000": 3000, "4318": 4318,
                                         "4317": 4317, "8090": 8080, "9005": 9005})
        self.assertEqual(lock["forbidden_host_ports"], [8000])
        self.assertEqual(lock["min_docker_memory_mib"], 4096)
        self.assertRegex(lock["compose_sha256"], "^[0-9a-f]{64}$")
        script = (DEPLOY / "up.ps1").read_text("ascii")
        self.assertNotRegex(script, r"\?\?|&&|\|\||\bdown\s+(-v|--volumes)|\bvolume\s+(rm|prune)")

    def test_default_settings(self):
        lines = (ROOT / ".env.example").read_text("utf-8").splitlines()
        values = dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))
        self.assertEqual(FutureAGISettings.from_env(values), FutureAGISettings())


class DoctorTests(Loopback, unittest.TestCase):
    def test_metrics(self):
        self.assertEqual(_percentile(list(range(1, 101)), .95), 95)
        self.assertFalse(_contains_trace({"error": "a" * 32}, "a" * 32))
        self.assertTrue(_contains_trace({"trace_id": "ab-cd"}, "abcd"))

    def test_canary(self):
        for mode in ("ok", "open", "unhealthy", "unreadable", "ingest_error"):
            with self.subTest(mode=mode):
                self.server.mode = mode
                result = doctor("--profile", "standalone", "--canary", "--require-readback",
                                "--base-url", self.url, "--traces-url", self.url,
                                FI_API_KEY="test-public", FI_SECRET_KEY="test-private",
                                FI_PROJECT_NAME="huigou-dev")
                self.assertNotIn(b"test-private", result.stdout + result.stderr)
                data = json.loads(result.stdout)
                self.assertEqual(result.returncode, 0 if mode == "ok" else 1, data)
                if mode == "ok":
                    self.assertTrue(data["readback"])
                    self.assertEqual(data["trace_id"], self.server.trace_id)
                    self.assertEqual(data["anonymous_status"], 401)

    def test_offline_never_sends_canary(self):
        result = doctor("--profile", "standalone", "--canary", "--offline", "--base-url", self.url)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.server.requests)


class OfflineApplicationTests(unittest.TestCase):
    def test_offline(self):
        result = doctor("--profile", "ecs", "--offline", "--assert-no-optional-deps")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(set(json.loads(result.stdout)["imports"]), {"off", "auto"})

    def test_benchmark(self):
        result = doctor("--profile", "ecs", "--offline", "--benchmark", "--concurrency", "2", "--turns", "4")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["off"]["spooled"], 0)
        self.assertEqual(data["spooled"], 4)
        self.assertEqual(data["dropped"], 0)
        for key in ("p50_ttft_ms", "p95_ttft_ms", "ttft_p95_delta_ms", "p95_total_ms",
                    "total_p95_delta_pct", "rss_delta_mib"):
            self.assertIsInstance(data[key], (float, int))


if __name__ == "__main__":
    unittest.main()
