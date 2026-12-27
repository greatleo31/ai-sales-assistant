"""Run with python -B -m unittest scripts.test_fi_control."""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.future_agi.contracts import RunResult, RunSpec, UnsafeExportError
from app.future_agi.flywheel import export_dataset, read_dataset
from app.future_agi.jobs import ConflictError, ControlJobStore
from app.future_agi.optimizer import UNAVAILABLE, evaluate_candidate_variant, route_failure_attribution
from app.future_agi.platform_client import create_remote_experiment, push_verified
from app.future_agi.settings import FutureAGISettings
from app.future_agi.worker import FutureAGIWorker
from scripts.fi_dataset import selftest, synthetic_db


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "admin_analytics.db"
        synthetic_db(self.path)
        self.store = ControlJobStore(self.root / "fi_control.db")
        self.settings = FutureAGISettings(spool_dir=self.root, role="workbench", batch_size=2,
            base_url="https://platform.invalid", push_enabled=True, api_key="test", secret_key="example")

    def dataset(self):
        return export_dataset({}, analytics_db_path=self.path, output_dir=self.root / "ds",
                              job_store=self.store)["artifact_id"]


class StoreTests(Fixture):
    def test_idempotency_and_single_acquisition(self):
        job = self.store.create_job("dataset_export", "req", {"a": 1, "b": 2})
        self.assertEqual(job, self.store.create_job("dataset_export", "req", {"b": 2, "a": 1}))
        for kind, args in (("dataset_push", {"a": 1, "b": 2}), ("dataset_export", {})):
            with self.assertRaises(ConflictError):
                self.store.create_job(kind, "req", args)
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(self.store.acquire_job, ["a", "b", "c", "d"]))
        self.assertEqual(sum(bool(row) for row in results), 1)
        self.assertTrue(self.store.heartbeat(job["id"], 0.6))
        self.store.cancel_job(job["id"])
        self.assertFalse(self.store.heartbeat(job["id"], 0.8))
        self.assertEqual(self.store.finish_job(job["id"])["state"], "cancelled")

    def test_expiry(self):
        job = self.store.create_job("dataset_export", "req", {})
        with patch("app.future_agi.jobs.time.time", return_value=100):
            self.store.acquire_job("worker", 1)
        self.assertEqual(self.store.recover_expired_leases(), 1)
        self.assertEqual(self.store.recover_expired_leases(), 0)
        self.assertEqual(self.store.get_job(job["id"])["error_code"], "LEASE_EXPIRED")
        self.assertEqual(self.store.finish_job(job["id"])["state"], "failed")
        with self.assertRaises(ValueError):
            ControlJobStore(self.path)

    def test_review(self):
        key = self.dataset()
        self.assertEqual(self.store.review_artifact(key, "verified", 1)["revision"], 2)
        with self.assertRaises(ConflictError):
            self.store.review_artifact(key, "rejected", 1)
        with self.assertRaises(ValueError):
            self.store.review_artifact(key, "pending_review", 2)

    def test_read_only_projection(self):
        self.assertEqual(selftest()["quarantined"], 2)
        missing = self.root / "absent.db"
        with self.assertRaises(sqlite3.OperationalError):
            export_dataset({}, analytics_db_path=missing, output_dir=self.root)
        self.assertFalse(missing.exists())

    def test_sim_failures_family_and_quarantine(self):
        path = self.root / "synthetic.jsonl"
        rows = [{"primary_intent": "order_query", "passed": False, "patch_action": action}
                for action in ("none", "replace")]
        rows.extend([{"passed": True}, {"extra": [{"tags": ["13800138000"]}]}])
        path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
        report = export_dataset({"sources": ["sim_failures"]}, analytics_db_path=self.path,
                                output_dir=self.root / "sim", job_store=self.store, sim_failures_path=path)
        self.assertEqual(report["quarantined_count"], 1)
        self.assertEqual(report["row_count"], 2)
        self.assertEqual(max(report["splits"].values()), 2)


class PlatformTests(Fixture):
    def push(self, settings=None, revision=2):
        return push_verified(self.key, revision, job_store=self.store, settings=settings or self.settings)

    def setUp(self):
        super().setUp()
        self.key = self.dataset()

    def test_fail_closed(self):
        with self.assertRaises(ConflictError):
            self.push(revision=1)
        self.store.review_artifact(self.key, "verified", 1)
        with self.assertRaises(ConflictError):
            self.push(revision=1)
        for change in (dict(push_enabled=False), dict(api_key=""), dict(secret_key=""),
                       dict(base_url="http://example.org"), dict(base_url="https://example.org/?key=test")):
            with self.assertRaises(PermissionError):
                self.push(replace(self.settings, **change))
        with patch.dict(sys.modules, {"fi": None}):
            self.assertEqual(self.push()["status"], "capability_unavailable")
            result = create_remote_experiment(self.key, 2, job_store=self.store, settings=self.settings,
                                              name="demo", prompt_config=[], user_eval_metrics=[])
            self.assertEqual(result["status"], "capability_unavailable")
        file = self.root / "ds" / "dataset.jsonl"
        file.write_bytes(b'{"reference":"13800138000"}\n')
        with self.assertRaises(UnsafeExportError):
            self.push()
        self.key = self.store.register_artifact("dataset", file, hashlib.sha256(file.read_bytes()).hexdigest())["id"]
        self.store.review_artifact(self.key, "verified", 1)
        with self.assertRaises(UnsafeExportError):
            self.push()

    def test_lost_ack_and_resume(self):
        self.store.review_artifact(self.key, "verified", 1)
        remote = []
        sdk = Mock()
        sdk.create.return_value = {"dataset_id": "remote"}
        sdk.get.side_effect = lambda *a, **kw: {"table": remote, "metadata": {"total_rows": len(remote)}}

        def append(key, rows):
            for item in rows:
                data = {cell["column_name"]: cell["value"] for cell in item["cells"]}
                self.assertEqual(len(data), 7)
                self.assertIsInstance(json.loads(data["input"]), list)
                remote.append(data)
            raise TimeoutError

        sdk.rows.add.side_effect = append
        fake = SimpleNamespace(Client=lambda **kw: SimpleNamespace(datasets=sdk))
        with patch.dict(sys.modules, {"fi": fake}):
            self.assertEqual(self.push()["count"], 3)
            self.assertEqual(self.push()["count"], 3)
        self.assertEqual(sdk.rows.add.call_count, 2)
        self.assertEqual(sdk.columns.add_static.call_count, 7)
        with closing(sqlite3.connect(self.store.db_path)) as db:
            self.assertEqual(db.execute("SELECT last_batch_seq,status FROM sync_checkpoints").fetchone(),
                             (2, "succeeded"))


class WorkerTests(Fixture):
    def test_candidate_pair_with_offline_stubs(self):
        from app.future_agi.optimizer import SEVEN
        calls = []

        def metrics(text, expected_baseline_md5):
            return {"prefix_cache_aligned": True, "total_system_tokens": len(text),
                    "static_prefix_md5": expected_baseline_md5}

        def compile_prompt(**kwargs):
            volatile = "\n" + SEVEN + "\n- confidence=1"
            return dict(static_prefix="frozen", dynamic_context_block="dynamic",
                        volatile_metrics_block=volatile)

        def run_suite(spec, *, strategy_injector):
            calls.append((spec.seed, spec.dataset_path, spec.variant_id))
            return RunResult(spec.run_id, spec.output_dir / "manifest.json", spec.output_dir / "t",
                             spec.output_dir / "s", True, 0)

        modules = {
            "app.core.telemetry": SimpleNamespace(BOUNDARY_MARKER="@@", evaluate_prompt_alignment=metrics),
            "app.future_agi.simulation": SimpleNamespace(run_suite=run_suite),
            "app.future_agi.experiment_diff": SimpleNamespace(compare_runs=lambda a, b: {"paired": 2,
                                                          "gate_pass": True, "raw": "PRIVATE"}),
        }
        spec = RunSpec("pair", self.root / "cases.jsonl", self.root / "result")
        base = SimpleNamespace(context_window_limit=272000, compile_prompt=compile_prompt)
        with patch.dict(sys.modules, modules):
            result = asyncio.run(evaluate_candidate_variant(spec, base=base, patch={"tone_hint": "简洁"},
                eval_results=[{"attribution_layer": "PROMPT_LAYER", "passed": False}]))
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][:2], calls[1][:2])
        self.assertNotEqual(calls[0][2], calls[1][2])
        self.assertEqual(result["status"], "candidate_only")
        self.assertEqual(result["rollback"]["variant_id"], "baseline")
        self.assertEqual(result["diff"], {"paired": 2, "gate_pass": True})
        self.assertEqual(json.loads((spec.output_dir / "candidate_manifest.json").read_bytes()), result)

    def test_missing_capability_and_export(self):
        worker = FutureAGIWorker(self.store, self.path, None, self.settings)
        with patch.dict(sys.modules, {"app.future_agi.simulation": None, "app.future_agi.experiment_diff": None}):
            for kind in ("optimization", "experiment", "simulation"):
                self.store.create_job(kind, kind, {})
                job = asyncio.run(worker.process_next_job())
                self.assertEqual((job["state"], job["error_code"]), ("failed", "capability_unavailable"))
            spec = RunSpec("test", self.root / "input", self.root)
            self.assertEqual(asyncio.run(evaluate_candidate_variant(spec)), UNAVAILABLE)
        export = self.store.create_job("dataset_export", "export", {})
        done = asyncio.run(worker.run_job_once(export["id"]))
        self.assertEqual(done["state"], "succeeded")
        self.assertEqual(len(read_dataset(self.store.get_artifact(done["artifact_id"]))), 3)
        self.assertIsNone(asyncio.run(worker.process_next_job()))

    def test_attribution(self):
        rows = [{"attribution_layer": name, "passed": False} for name in
                ("PROMPT_LAYER", "DATA_LAYER", "CORE_LOGIC_LAYER", "LABEL_LAYER", "UNKNOWN")]
        queues = route_failure_attribution(rows + [dict(rows[0], passed=True)])
        self.assertEqual(queues["PROMPT_LAYER"], rows[:1])
        self.assertEqual(queues["unclassified"], rows[-1:])

    @unittest.skipUnless(importlib.util.find_spec("tiktoken"), "host tokenizer required")
    def test_prefix_and_volatile(self):
        from scripts.fi_optimize import selftest as optimize
        self.assertEqual(optimize()["status"], "ok")


@unittest.skipUnless(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"),
                     "host FastAPI and TestClient required")
class RouterTests(Fixture):
    prefix = "/api/v1/admin/future-agi"
    body = {"request_id": "test", "sources": ["dislikes"]}

    def setUp(self):
        super().setUp()
        from fastapi import FastAPI, HTTPException
        from fastapi.testclient import TestClient
        from app.core.security import get_current_admin
        from app.future_agi.control import build_router

        self.admin = {"role": "super_admin", "sub": self.root.name}
        self.analytics = SimpleNamespace(db_path=self.path, record_admin_audit=Mock())
        observer = SimpleNamespace(snapshot=lambda: {"mode": "off", "api_key": "SECRET", "backend": "noop"})
        app = FastAPI()

        def auth():
            if not self.admin:
                raise HTTPException(401, "UNAUTHORIZED")
            return self.admin

        app.dependency_overrides[get_current_admin] = auth
        edge = replace(self.settings, role="edge", push_enabled=False, traces_url="http://127.0.0.1/private")
        with patch("app.future_agi.control.get_settings", return_value=edge):
            router = build_router(analytics=self.analytics, observability=observer, sanitize_url=lambda value: value)
        self.assertEqual(len(router.routes), 12)
        app.include_router(router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def post(self, path, body):
        return self.client.post(self.prefix + path, json=body)

    def test_auth(self):
        self.admin = {}
        self.assertEqual(self.client.get(self.prefix + "/status").status_code, 401)
        self.admin = {"role": "super_admin", "auth_type": "open_mode"}
        self.assertEqual(self.client.get(self.prefix + "/status").status_code, 403)
        self.assertEqual(self.post("/datasets/export", self.body).status_code, 403)
        self.admin = {"role": "admin", "sub": self.root.name}
        self.assertEqual(self.post("/datasets/export", self.body).status_code, 403)
        self.analytics.record_admin_audit.assert_not_called()
        status = self.client.get(self.prefix + "/status")
        self.assertEqual(status.status_code, 200)
        self.assertNotIn("127.0.0.1", status.text)
        self.assertNotIn("SECRET", status.text)

    def test_validation_and_edge(self):
        for field in ({"url": "http://localhost"}, {"path": "C:\\a"}, {"command": "python"},
                      {"code": "import os"}, {"request_id": "../bad"}, {"until": "http://host"},
                      {"request_id": "x;echo test"}, {"sources": ["unknown"]}):
            self.assertEqual(self.post("/datasets/export", {**self.body, **field}).status_code, 422)
        self.assertEqual(self.post("/simulations", {"suite": "smoke", "request_id": "sim"}).status_code, 503)
        self.assertEqual(self.client.get(self.prefix + "/traces/ABC").status_code, 422)
        self.assertEqual(self.client.get(self.prefix + "/status?url=http://localhost").status_code, 422)

    def test_trace_and_cancel(self):
        trace = self.client.get(self.prefix + "/traces/" + "a" * 32)
        self.assertEqual(trace.status_code, 200)
        self.assertEqual(trace.json()["summary"]["huigou.primary_intent"], "product_recommend")
        self.assertNotIn("PRIVATE", trace.text)
        self.assertEqual(self.client.get(self.prefix + "/traces/" + "d" * 32).status_code, 404)
        key = self.store.create_job("simulation", "cancel", {})["id"]
        self.assertEqual(self.post("/jobs/" + key + "/cancel", {}).json()["state"], "cancelled")

    def test_review_and_push(self):
        first = self.post("/datasets/export", self.body)
        self.assertEqual(first.status_code, 202, first.text)
        key = first.json()["job_id"]
        self.assertEqual(self.post("/datasets/export", self.body).json()["job_id"], key)
        self.assertEqual(self.post("/datasets/export", dict(self.body, limit=2)).status_code, 409)
        item = self.client.get(self.prefix + "/jobs/" + key).json()
        self.assertEqual(item["state"], "succeeded")
        key = item["artifact_id"]
        content = self.client.get(self.prefix + "/artifacts/" + key)
        self.assertEqual(content.status_code, 200)
        self.assertNotIn("PRIVATE", content.text)
        path = "/datasets/" + key
        push = {"request_id": "push", "expected_revision": 1}
        self.assertEqual(self.post(path + "/push", push).status_code, 409)
        review = {"decision": "verified", "expected_revision": 1}
        self.assertEqual(self.post(path + "/review", review).status_code, 200)
        self.assertEqual(self.post(path + "/review", review).status_code, 409)
        self.assertEqual(self.post(path + "/push", dict(push, expected_revision=2)).status_code, 503)
        self.assertTrue(self.analytics.record_admin_audit.called)
        Path(self.store.get_artifact(key)["path"]).write_bytes(b"unsafe")
        self.assertEqual(self.client.get(self.prefix + "/artifacts/" + key).status_code, 403)


if __name__ == "__main__":
    unittest.main()
