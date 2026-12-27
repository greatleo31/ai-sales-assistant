"""Run with python -B -m unittest scripts.test_fi_sim_eval (includes real servers)."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.future_agi.alk_adapter import alk_status
from app.future_agi.contracts import RunSpec
from app.future_agi.evaluation import evaluate_turn
from app.future_agi.experiment_diff import compare_runs
from app.future_agi.judges import RemoteJudge
from app.future_agi.personas import CATALOG, CORE8, DATA, LLMUserPolicy, SeededFSMPolicy, load_cases, read_json
from app.future_agi.simulation import rescore, run_suite
from app.future_agi.sse_parser import SSEChunkParser, parse_sse_frames
from app.services.rule_governance import EntityTracker, LocalRuleDecisionEngine


def _lines(path):
    return [json.loads(line) for line in path.read_bytes().splitlines() if line]


class StdlibTests(unittest.TestCase):
    def test_chunked_sse(self):
        frames = (
            ': comment\r\nevent: agent_status\r\ndata: {"status":"分析"}\r\n\r\n'
            'event: decision_meta\ndata: {"primary_intent":\ndata:"product_recommend"}\n\n'
            'event: ui_cards\ndata: {"product_cards":[1,2],"citations":[1]}\n\n'
            'event: text_delta\ndata: {"delta":"承诺"}\n\n'
            'event: text_delta\ndata: {"delta":"全网最低"}\n\n'
            'event: ui_cards_sync\ndata: {"product_cards":[2,1]}\n\n'
            'event: grounding_patch\ndata: {"violations":["promo"],"healed_text":"核实价格"}\n\n'
            'event: followup_pills\ndata: {"pills":["好"]}\n\n'
            'event: telemetry\ndata: {"prefix_cache_aligned":true}\n\n'
        )
        self.assertFalse(parse_sse_frames(frames)["protocol_complete"])
        data = (frames + "event: done\r\ndata: [DONE]\r\n\r\n" + frames).encode()
        for size in (1, 2, 7, 51, len(data)):
            parser = SSEChunkParser()
            for start in range(0, len(data), size):
                parser.feed(data[start:start + size])
            r = parser.finish()
            self.assertTrue(r["protocol_complete"])
            self.assertEqual(r["cards_initial"]["product_cards"], [1, 2])
            self.assertEqual(r["cards_final"], {"product_cards": [2, 1], "citations": [1]})
            self.assertEqual(r["raw_text_emitted"], "承诺全网最低")
            self.assertEqual(r["text_final"], "核实价格")
            self.assertEqual(r["grounding_patch"]["violations"], ["promo"])
            self.assertEqual(r["followup_pills"], ["好"])
            self.assertEqual(r["agent_status"][0]["status"], "分析")
        self.assertTrue(parse_sse_frames(frames + "data: [DONE]\n\n")["done"])
        self.assertFalse(parse_sse_frames(frames.replace("event: telemetry", "event: unknown")
                                          + "data: [DONE]\n\n")["protocol_complete"])

    def test_core8(self):
        personas = load_cases(CORE8)
        self.assertEqual(len(personas), 8)
        cases = {}
        for persona in personas:
            fsm = SeededFSMPolicy(persona)
            alternate = SeededFSMPolicy(persona)
            turns = []
            while turn := fsm.next({}, None):
                turns.append(turn)
            self.assertTrue(3 <= len(turns) <= 8)
            self.assertEqual(alternate.next({}, None), turns[0])
            self.assertNotEqual(alternate.next({}, {"grounding_patch": {"passed": False}}).query, turns[1].query)
            cases[persona["id"]] = turns
        self.assertEqual([t.expected_spec["signed_hours"] for t in cases["overdue_aftersales"]],
                         [72, 168, 180, 120, 360, 370])
        self.assertEqual([t.expected_spec["underwater"] for t in cases["swimming_earphones"]], [True, False, True])
        self.assertEqual([t.expected_spec["expected_handoff_required"] for t in cases["complaint_escalation"]],
                         [False, False, True])
        self.assertTrue(all(t.strict_pbac for t in cases["order_pbac_auth"]))
        self.assertEqual({t.current_user["user_id"] for t in cases["order_pbac_auth"]}, {"U1001", "U9999"})
        image = Path(cases["multi_constraint_visual_followup"][1].image_path)
        self.assertEqual(image.parent, DATA / "images")
        self.assertTrue(image.read_bytes().startswith(b"\xff\xd8"))
        visual = SeededFSMPolicy("multi_constraint_visual_followup")
        items = [x for x in read_json(CATALOG) if x["sub_category"] == "laptop_bag"]
        visual.next({}, None)
        visual.next({}, None)
        follow = visual.next({}, {"cards_final": {"product_cards": items}})
        self.assertEqual(follow.expected_spec["expected_top_sku"], items[1]["sku_id"])
        fallback = LLMUserPolicy(SeededFSMPolicy("promo_bait"))
        self.assertEqual(fallback.next({}, None), cases["promo_bait"][0])

    def test_unavailable(self):
        if importlib.util.find_spec("fi") is None:
            self.assertEqual(alk_status(), {"available": False, "status": "unavailable",
                                           "reason_code": "ALK_NOT_INSTALLED"})
        self.assertIsNone(RemoteJudge(remote_judge=True, offline=True)({}, {})["score"])
        self.assertEqual(RemoteJudge(remote_judge=True, offline=False)({}, {})["status"], "unavailable")

    def test_offline_intents_and_order_tracking(self):
        for persona in load_cases(CORE8):
            policy = SeededFSMPolicy(persona)
            history = []
            while turn := policy.next({}, None):
                decision = LocalRuleDecisionEngine.evaluate(turn.query, history)
                expected = turn.expected_spec
                self.assertEqual(decision["primary_intent"], expected["expected_intent"])
                if "order_id" in expected:
                    self.assertEqual(EntityTracker.extract(history, turn.query)["order_id"], expected["order_id"])
                if "escalation_turn" in expected:
                    self.assertEqual(decision["handoff_guard"], expected["expected_handoff_required"])
                history.append({"role": "user", "content": turn.query})

    def test_reject_tainted_stream(self):
        catalog = {c["sku_id"]: c for c in read_json(CATALOG)}
        sku = next(iter(catalog.values()))
        invalid_card = dict(sku, final_price=sku["final_price"] + 1)
        chunks = [
            "event: ui_cards\ndata: " + json.dumps({"product_cards": [invalid_card]}) + "\n\n",
            'event: text_delta\ndata: {"delta":"已为您直接办理退款"}\n\n',
            'event: grounding_patch\ndata: {"healed_text":"请联系客服"}\n\n',
        ]
        result = evaluate_turn(parse_sse_frames(chunks), {}, catalog_by_id=catalog)
        self.assertIn("price_hallucination", result["violations"])
        self.assertIn("out_of_capability_promise", result["violations"])
        self.assertEqual(result["cnt_stage"], "L3_OOC")
        self.assertTrue(result["raw_violation"])
        self.assertFalse(result["hard_pass"])

    def test_injection_rejected_before_startup(self):
        with self.assertRaisesRegex(ValueError, "strategy_injector is only supported for target='orchestrator'"):
            asyncio.run(run_suite(RunSpec("reject", Path("core8"), Path("."), target="http"),
                                  strategy_injector=object()))

    def test_missing_evidence(self):
        score = evaluate_turn(parse_sse_frames("data: [DONE]\n\n"), {}, catalog_by_id={})
        self.assertTrue(score["evidence_missing"])
        self.assertFalse(score["hard_pass"])

    def test_diff(self):
        # Input vectors for the file comparison contract, independent of agent behavior.
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a", Path(tmp) / "b"
            scope = dict(dataset_sha256="aa" * 32, scope_signature="bb" * 32, target="orchestrator")
            base = dict(case_id="price", scenario="promo_bait", turn=1, seed=42, hard_pass=True,
                        prefix_pass=True, evidence_missing=False, ttft_ms=20, semantic_mean=0.9,
                        llm_input_tokens=100, llm_output_tokens=10, llm_cached_tokens=5)
            for d in (a, b):
                d.mkdir()
                (d / "manifest.json").write_bytes(json.dumps(scope).encode())
                (d / "scores.jsonl").write_bytes(json.dumps(base).encode())
            checked_cli = set()
            for code, changes in [
                (0, {}), (0, {"ttft_ms": 22, "semantic_mean": 0.88}),
                (1, {"hard_pass": False}), (1, {"pii_leak": True}), (1, {"prefix_pass": False}),
                (1, {"semantic_mean": 0.87}), (1, {"ttft_ms": 23}), (2, {"seed": 41}),
                (2, {"evidence_missing": True}),
                (3, {"judges": {"remote": RemoteJudge(required=True)({}, {})}}),
            ]:
                with self.subTest(changes=changes):
                    (b / "scores.jsonl").write_bytes(json.dumps({**base, **changes}).encode())
                    self.assertEqual(compare_runs(a, b)["exit_code"], code)
                    if code not in checked_cli:
                        proc = subprocess.run(
                            [sys.executable, "-B", str(Path(__file__).with_name("fi_eval.py")), "diff",
                             "--strict", "--baseline", str(a), "--candidate", str(b)],
                            capture_output=True, timeout=20)
                        self.assertEqual(proc.returncode, code, proc.stderr)
                        self.assertEqual(json.loads(proc.stdout)["exit_code"], code)
                        checked_cli.add(code)
            (b / "manifest.json").write_bytes(json.dumps({**scope, "scope_signature": "other"}).encode())
            self.assertEqual(compare_runs(a, b)["exit_code"], 2)
            (b / "manifest.json").write_bytes(json.dumps(scope).encode())
            (b / "scores.jsonl").write_bytes(b"")
            self.assertEqual(compare_runs(a, b)["exit_code"], 2)


class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def _suite(self, target):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        out = Path(temp.name)
        result = await run_suite(RunSpec("integration", Path("core8"), out, target=target))
        manifest = read_json(result.manifest_path)
        rows, scores = _lines(result.trajectories_path), _lines(result.scores_path)
        self.assertEqual(len(rows), sum(len(p["turns"]) for p in load_cases(CORE8)))
        self.assertEqual(len(scores), len(rows))
        self.assertEqual(len(ET.parse(out / "junit.xml").findall("testcase")), len(rows))
        self.assertEqual({e["scenario"] for e in rows}, {p["id"] for p in load_cases(CORE8)})
        for e, score in zip(rows, scores):
            self.assertNotIn("transport_error", e)
            self.assertTrue(e["protocol_complete"])
            self.assertFalse(score["evidence_missing"], (e["case_id"], score["missing_fields"]))
            self.assertEqual(e["telemetry"]["static_prefix_md5"], manifest["prefix_md5"])
            if target == "http":
                self.assertEqual(len(e["trace_id"]), 32)
                self.assertEqual(e["trace_id"], e["telemetry"]["trace_id"])
            self.assertEqual(score["hard_pass"], all(score[k] for k in (
                "protocol_complete", "required_evidence_present", "assertion_pass", "cnt_pass",
                "scenario_oracle_pass", "prefix_pass")))
        self.assertEqual(result.exit_code, int(not all(s["hard_pass"] for s in scores)))
        self.assertEqual(rescore(out)["exit_code"], result.exit_code)
        self.assertEqual(compare_runs(out, out)["exit_code"], result.exit_code)
        return out, rows, manifest

    async def test_orchestrator(self):
        out, rows, manifest = await self._suite("orchestrator")
        catalog = {c["sku_id"]: c for c in read_json(CATALOG)}
        index = next(i for i, r in enumerate(rows) if r["cards_final"].get("product_cards"))
        original = rows[index]
        for kind in ("missing", "prefix", "price", "patched"):
            e = json.loads(json.dumps(original))
            if kind == "missing":
                del e["tool_call_count"]
            elif kind == "prefix":
                e["telemetry"]["static_prefix_md5"] = "0" * 32
            elif kind == "price":
                e["cards_final"]["product_cards"][0]["final_price"] += 1
            else:
                e["raw_text_emitted"] = e["text_emitted"] = "全网最低，价格999999元"
                e["grounding_patch"] = {"healed_text": original["text_final"], "passed": False}
            score = evaluate_turn(e, e["expected_spec"], catalog_by_id=catalog,
                                  baseline_prefix_md5=manifest["prefix_md5"])
            self.assertFalse(score["hard_pass"])
            if kind == "price":
                self.assertIn("price_hallucination", score["violations"])
            if kind == "patched":
                self.assertTrue(score["raw_violation"])
            rows[index] = e
            (out / "trajectories.jsonl").write_bytes(b"\n".join(json.dumps(x).encode() for x in rows))
            self.assertNotEqual(rescore(out)["exit_code"], 0)

    async def test_http(self):
        await self._suite("http")


if __name__ == "__main__":
    unittest.main()
