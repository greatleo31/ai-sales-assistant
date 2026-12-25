"""Regression checks for the paper modules and the generated experiment report."""

from __future__ import annotations

import atexit
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from statistics import fmean

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# The admin singleton may be imported later by the endpoint suite in this process.
_AUDIT_DIR = tempfile.TemporaryDirectory(prefix="paper-unittest-")
atexit.register(_AUDIT_DIR.cleanup)
os.environ["HUIGOU_ANALYTICS_DB_PATH"] = str(Path(_AUDIT_DIR.name) / "audit.db")

from app.reasoning.ga_heuristic_optimizer import (
    BOUNDS, blind_problem, evaluate_fault_injection_guard, optimize_heuristic_config,
)
from app.reasoning.kg_search_engine import HeuristicConfig, KGSearchSpace
from app.services.cross_lingual_reranker import (
    ANCHORS, MODES, PARAPHRASES, BilingualContrastiveReranker,
    build_cross_lingual_cases, evaluate_cross_lingual,
)
from scripts.run_final_paper_benchmarks import REPORT, read_data


class GeneticSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.space = KGSearchSpace()
        cases = read_data("kg_multihop_benchmark.json")["cases"]
        cls.val = [c for c in cases if c["split"] == "val"]
        cls.test = [c for c in cases if c["split"] == "test"]

    def test_split_and_no_search_labels(self):
        self.assertEqual((len(self.val), len(self.test)), (16, 23))
        for cases in ([], self.val + self.test, [dict(self.test[0], split="val")], self.val * 2):
            with self.assertRaises(ValueError):
                optimize_heuristic_config(self.space, cases, 4, 2)
        with self.assertRaises(ValueError):
            evaluate_fault_injection_guard(self.space, self.val, HeuristicConfig())
        for case in self.val + self.test:
            poisoned = dict(case, rationale="leak", goal_desc="leak",
                            optimal_answers=["leak"], valid_answers=["leak"])
            self.assertEqual(blind_problem(case, self.space), blind_problem(poisoned, self.space))

    def test_reproducibility_bounds_and_elitism(self):
        first = optimize_heuristic_config(self.space, self.val, 8, 5, seed=73)
        second = optimize_heuristic_config(KGSearchSpace(), self.val, 8, 5, seed=73)
        self.assertEqual(first, second)
        self.assertEqual(len(first.history), 5)
        self.assertGreater(first.history[-1]["evaluated"], 8)
        fitness = [row["best_fitness"] for row in first.history]
        self.assertEqual(fitness, sorted(fitness))
        for value, (lo, hi) in zip(HeuristicConfig(**first.best_config).to_vector(), BOUNDS):
            self.assertTrue(lo <= value <= hi)
        for baseline in first.val_baseline_metrics.values():
            self.assertGreaterEqual(first.val_best_metrics["fitness"], baseline["fitness"])

    def test_fault_guard_uses_actions_not_reference_answers(self):
        cfg = HeuristicConfig.conservative_admissible()
        run = evaluate_fault_injection_guard(self.space, self.test, cfg)
        altered = [dict(c, optimal_answers=[], valid_answers=[]) for c in self.test]
        repeated = evaluate_fault_injection_guard(self.space, altered, cfg)
        self.assertEqual(run["without_guard"]["guard_pruned"], 0)
        guarded = run["with_guard"]
        self.assertGreater(guarded["guard_pruned"], 0)
        self.assertEqual(sum(guarded["reasons"].values()), guarded["guard_pruned"])
        self.assertFalse(guarded["has_unsupported_answers"])
        self.assertEqual(guarded["solved"], len(self.test))
        for k in ("reasons", "avg_expanded", "unsupported_ids", "solved"):
            self.assertEqual(guarded[k], repeated["with_guard"][k])
        self.assertEqual(repeated["with_guard"]["opt_acc"], 0)


class CrossLingualTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = BilingualContrastiveReranker().fit()
        cls.scores = evaluate_cross_lingual(cls.model)

    def test_real_catalog_and_held_out_phrases(self):
        cases = build_cross_lingual_cases(self.model.catalog)
        self.assertEqual(len(self.model.catalog), 110)
        self.assertEqual(len(self.model.categories), 22)
        self.assertEqual(len({c["query"] for c in cases}), len(cases))
        self.assertEqual(set(ANCHORS), set(PARAPHRASES))
        self.assertFalse(set(PARAPHRASES.values()) & {s for pair in ANCHORS.values() for s in pair})
        self.assertEqual(Counter(c["target_sku_id"] for c in cases), {k: 4 for k in self.model.by_id})
        for c in cases:
            self.assertEqual(c["expected_price"], self.model.by_id[c["target_sku_id"]][c["price_field"]])
        self.assertLess(self.model.losses[-1], self.model.losses[0])
        self.assertGreater(self.model.hard_negative_pairs, 0)

    def test_retrieval_and_selective_precision(self):
        for split in ("standard", "paraphrase", "overall"):
            lexical, rerank, verified = (self.scores[split][mode] for mode in MODES)
            self.assertGreater(rerank["accuracy"], lexical["accuracy"] + 0.1)
            self.assertEqual(verified["wrong_quotes"], 0)
            self.assertEqual(verified["precision_on_answered"], 1)
            self.assertGreater(verified["accuracy"], 0.7)
        self.assertGreater(self.scores["paraphrase"][MODES[-1]]["refused"], 0)

    def test_wrong_field_sku_amount_and_ambiguous_variant(self):
        case = build_cross_lingual_cases()[0]
        q = case["query"]
        sku, field, price = case["target_sku_id"], case["price_field"], case["expected_price"]
        check = self.model.verify_quote
        self.assertIsNone(check(q, sku, field, price))
        self.assertTrue(check(q, sku, "original_price", price))
        self.assertTrue(check(q, sku, field, price + 0.01))
        self.assertTrue(check(q, "UNKNOWN", field, price))
        self.assertTrue(self.model.quote("CeraVe krimu ya uso, bei ya awali?")["refused"])
        self.assertTrue(self.model.quote("Baseus bei ya awali bei ya mwisho")["refused"])

    def test_python_backend_agrees_with_default(self):
        fallback = BilingualContrastiveReranker(use_numpy=False).fit()
        self.assertAlmostEqual(fallback.losses[-1], self.model.losses[-1], places=8)
        result = evaluate_cross_lingual(fallback)
        for split in ("standard", "paraphrase"):
            self.assertEqual(result[split], self.scores[split])


class ReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not REPORT.exists():
            subprocess.run([sys.executable, "-B", "scripts/run_final_paper_benchmarks.py",
                            "--skip-optional-deps"], cwd=ROOT, check=True)
        cls.data = json.loads(REPORT.read_text(encoding="utf-8"))

    def test_pricing_and_retrieval(self):
        self.assertIn("timestamp", self.data)
        self.assertTrue(self.data["environment"]["python"])
        exp = self.data["exp1_retrieval_and_cross_lingual"]
        rag = exp["part_a_hybrid_rag"]
        self.assertFalse(rag["vector_mode"]["remote"])
        if self.data["mode"] == "full":
            self.assertEqual(len(rag["ablation"]), 6)
            self.assertGreater(rag["assertion_pyramid"]["total_assertions_checked"], 0)
        else:
            self.assertEqual(set(rag["top1_hits"]), {"bm25_only", "dense_only", "hybrid_rrf", "hybrid_rerank"})
        cross = exp["part_b_cross_lingual"]
        for mode in MODES:
            row = cross["overall"][mode]
            self.assertEqual(row["total"], sum(cross[s][mode]["total"] for s in ("standard", "paraphrase")))
            for split in ("standard", "paraphrase", "overall"):
                m = cross[split][mode]
                self.assertEqual(m["total"], m["correct"] + m["wrong_quotes"] + m["refused"])
                self.assertAlmostEqual(m["accuracy"], m["correct"] / m["total"])
                self.assertAlmostEqual(m["precision_on_answered"], m["correct"] / (m["total"] - m["refused"]))
        self.assertEqual(cross["overall"][MODES[-1]]["wrong_quotes"], 0)

    def test_search_metrics(self):
        exp = self.data["exp2_kg_multihop_and_ga"]
        self.assertEqual(exp["kg_stats"]["total_triples"], sum(exp["kg_stats"]["relation_types"].values()))
        ga = exp["ga"]
        self.assertEqual(len(ga["history"]), ga["generations"])
        self.assertEqual(ga["history"][-1]["best_fitness"], ga["val_best_metrics"]["fitness"])
        self.assertEqual(set(ga["training_ids"]), {c["id"] for c in read_data("kg_multihop_benchmark.json")["cases"]
                                                   if c["split"] == "val"})
        for split, total in (("blind_test", 23), ("all_cases", 39)):
            self.assertEqual(len(exp[split]), 6)
            for row in exp[split].values():
                self.assertEqual(row["total"], total)
                self.assertEqual(set(row["by_hops"]), {"2", "3", "4"})
                groups = list(row["by_hops"].values())
                self.assertEqual(sum(g["total"] for g in groups), total)
                self.assertTrue(0 <= row["opt_acc"] <= row["valid_acc"] <= 1)
                for key in ("opt_acc", "valid_acc", "avg_expanded", "avg_generated",
                            "avg_redundant_ratio", "avg_latency_ms"):
                    self.assertAlmostEqual(row[key], sum(g[key] * g["total"] for g in groups) / total)
        fault = exp["fault_injection"]
        self.assertGreater(fault["with_guard"]["guard_pruned"], 0)
        for key, delta in fault["delta"].items():
            self.assertAlmostEqual(delta, fault["with_guard"][key] - fault["without_guard"][key])

    def test_evidence_and_pruning(self):
        exp = self.data["exp3_neuro_symbolic_aftersales"]
        self.assertEqual([r["n"] for r in exp["pruning"]], [10, 20, 30, 50, 80, 100])
        for r in exp["pruning"]:
            self.assertAlmostEqual(r["compression_ratio"], 1 - r["pruned_attempts"] / r["unpruned_attempts"])
            self.assertAlmostEqual(r["speedup"], r["unpruned_us"] / r["pruned_us"])
        extreme = exp["conflict_scan"][-1]
        self.assertAlmostEqual(extreme["conflict_k"], 0.9999)
        self.assertGreater(extreme["dempster"]["buyer"], extreme["murphy"]["buyer"])
        for row in exp["conflict_scan"]:
            for rule in ("dempster", "murphy"):
                self.assertAlmostEqual(sum(row[rule].values()), 1, delta=2e-6)
        self.assertEqual(len(exp["arbitration"]), 5)
        self.assertEqual(exp["arbitration"]["marginal"]["decision"]["decision_code"], "SPECIAL_APPROVED")
        self.assertGreater(exp["arbitration"]["damaged"]["proof_depth"], 1)

    def test_guard_and_e2e(self):
        exp = self.data["exp4_runtime_hallucination_and_e2e"]
        guard = exp["runtime_guard"]
        rows = guard["samples"]
        self.assertEqual(len({r["group"] for r in rows}), 6)
        for name, stats in guard["by_group"].items():
            subset = [r for r in rows if r["group"] == name]
            self.assertGreater(len(subset), 1)
            self.assertEqual(len(subset), stats["total"])
            self.assertEqual(stats["detected"], sum(r["detected"] for r in subset))
            self.assertAlmostEqual(stats["avg_latency_ms"], fmean(r["latency_ms"] for r in subset))
        self.assertAlmostEqual(guard["detection_rate"], fmean(r["detected"] for r in rows if r["group"] != "control"))
        self.assertEqual(guard["residual_l3_violations"], sum(r["post_violations"] for r in rows))
        self.assertEqual(guard["residual_price_field_errors"], sum(not r["price_field_correct"] for r in rows))
        self.assertAlmostEqual(guard["healing_success_rate"], guard["healed_count"] / guard["detected"])
        e2e = exp["e2e"]
        if self.data["mode"] == "smoke":
            self.assertEqual(e2e["status"], "skipped")
            return
        self.assertEqual(e2e["status"], "completed")
        for key, n, sessions, turns in (("full", 80, 15, 90), ("legacy_subset", 50, 10, 30)):
            one, multi = e2e[key]["single_turn"], e2e[key]["multi_turn"]
            self.assertEqual(one["total_queries"], n)
            self.assertEqual(one["total_passed"], n - len(e2e[key]["failed_queries"]))
            self.assertGreater(one["overall_mean_latency_ms"], 0.0)
            self.assertIn("strict_replay_audit", multi)
            self.assertEqual((multi["total_sessions"], multi["total_turns"]), (sessions, turns))
            self.assertEqual(e2e[key]["safety"], one["group_breakdown"]["safety_and_escalation"])

    def test_json_vector_fallback_without_sqlite(self):
        from app.services.multimodal_rag import MultimodalRAGEngine
        rag = MultimodalRAGEngine(sqlite_db_path=ROOT / "data" / "__nonexistent_vector_store__.db")
        self.assertEqual(len(rag.sku_halfvecs), 110)
        self.assertTrue(all(len(v) == 1024 for v in rag.sku_halfvecs.values()))

    def test_conflict_synthesizer_labels_path_a_and_path_b_accurately(self):
        from app.core.synthesizer import synthesize_deterministic_response
        from app.services.multimodal_rag import MultimodalRAGEngine
        rag = MultimodalRAGEngine()
        queries = json.loads((ROOT / "data" / "eval_benchmark_50queries.json").read_text(encoding="utf-8"))["queries"]
        conflict_qs = [q for q in queries if q["scenario_group"] == "conflict_relaxation"]
        self.assertEqual(len(conflict_qs), 16)
        for q in conflict_qs:
            res = rag.search(q["query"], allow_remote_embedding=False)
            self.assertEqual(res["constraint_status"], "relaxed")
            txt = synthesize_deterministic_response(
                user_query=q["query"],
                jev_decision={"primary_intent": "product_recommend", "confidence_tier": "high"},
                emotion_signal={"emotion_type": "neutral"},
                rag_result=res,
                order_result=None,
                aftersales_result=None,
            )
            pa_id = res["relaxation"]["path_a"]["sku_id"]
            pb_id = res["relaxation"]["path_b"]["sku_id"]
            self.assertIn(f"方案 A（保规格·微调预算）：", txt)
            self.assertIn(f"方案 B（保预算·微调规格）：", txt)
            self.assertRegex(txt, rf"方案 A（保规格·微调预算）：[^\n]*\[\[SKU:{pa_id}\]\]")
            self.assertRegex(txt, rf"方案 B（保预算·微调规格）：[^\n]*\[\[SKU:{pb_id}\]\]")
            max_p = res["extracted_constraints"].get("max_price")
            if max_p is not None:
                self.assertLessEqual(float(res["relaxation"]["path_b"]["final_price"]), float(max_p))

    def test_single_path_astar_supplement_synthesizer_boundary(self):
        from app.core.synthesizer import synthesize_deterministic_response
        from app.services.multimodal_rag import MultimodalRAGEngine
        rag = MultimodalRAGEngine()
        for q in (
            "帮我找个 20 元以内的 18 寸防震游戏本电脑包",
            "帮我找个 20 元以内 18 寸防震游戏本电脑包",
        ):
            res = rag.search(q, allow_remote_embedding=False)
            self.assertEqual(res["constraint_status"], "relaxed", msg=q)
            self.assertIsNone(res["relaxation"]["path_a"], msg=q)
            self.assertIsNotNone(res["relaxation"]["path_b"], msg=q)
            self.assertNotIn("两条最优方案", res["relaxation_reason"], msg=q)
            txt = synthesize_deterministic_response(
                user_query=q,
                jev_decision={"primary_intent": "product_recommend", "confidence_tier": "high"},
                emotion_signal={"emotion_type": "neutral"},
                rag_result=res,
                order_result=None,
                aftersales_result=None,
            )
            self.assertNotIn("两条最优方案", txt, msg=q)
            self.assertNotIn("放宽至 ¥18.9 以上", txt, msg=q)
            self.assertIn("方案 B（保预算·微调规格）", txt, msg=q)
            self.assertIn("折中备选方案", txt, msg=q)

    def test_kg_scene_query_overrides_stale_session_subcategory(self):
        import asyncio
        from app.core.chat_orchestrator import ShoppingAgentOrchestrator
        orch = ShoppingAgentOrchestrator()
        sid = "test-3turn-scene-shift-session"

        async def _run_turn(query, history):
            events = []
            async for ev in orch.stream_chat(
                query=query,
                session_id=sid,
                user_id="test-user",
                history=history,
                allow_remote_llm=False,
                allow_remote_embedding=False,
                retrieval_mode="hybrid_rerank",
                enable_long_term_memory=False,
                enable_kg_reasoning=True,
            ):
                events.append(ev)
            return "\n".join(events)

        async def _three_turns():
            q1 = "帮我找个 20 元以内的 17 寸防震游戏本电脑包"
            r1 = await _run_turn(q1, [])
            hist1 = [
                {"role": "user", "content": q1},
                {"role": "assistant", "content": "方案 A：酷态科 17.3寸电脑包 [[SKU:SKU-3C-008]]；方案 B：毕亚兹 15.6寸电脑包 [[SKU:SKU-3C-009]]。"},
            ]
            q2 = "刷酸翻车脸颊泛红刺痛，想修护皮肤屏障，预算100元以内"
            r2 = await _run_turn(q2, hist1)
            hist2 = hist1 + [
                {"role": "user", "content": q2},
                {"role": "assistant", "content": "依据场景知识图谱推导，为您推荐理肤泉 B5多效修护霜 [[SKU:SKU-BEA-006]] 与适乐肤 C霜 [[SKU:SKU-BEA-004]]。"},
            ]
            q3 = "预算放宽到120元还有别的吗"
            r3 = await _run_turn(q3, hist2)
            return r1, r2, r3

        def _parse_sse(raw_sse: str):
            parsed = {"text": ""}
            cur_ev = None
            for line in raw_sse.splitlines():
                if line.startswith("event: "):
                    cur_ev = line[7:].strip()
                elif line.startswith("data: ") and cur_ev:
                    payload = line[6:]
                    if cur_ev in ("decision_meta", "ui_cards", "followup_pills"):
                        parsed[cur_ev] = json.loads(payload)
                    elif cur_ev == "text_delta":
                        parsed["text"] += json.loads(payload).get("delta", "")
            return parsed

        r1, r2, r3 = asyncio.run(_three_turns())
        p1, p2, p3 = _parse_sse(r1), _parse_sse(r2), _parse_sse(r3)

        self.assertEqual([c["sku_id"] for c in p1["ui_cards"]["product_cards"][:2]], ["SKU-3C-008", "SKU-3C-009"])
        self.assertEqual(p2["decision_meta"]["extracted_constraints"]["sub_category"], "facial_cream")
        self.assertEqual(p2["decision_meta"]["decision_ledger"]["locked_sub_category"], "facial_cream")
        self.assertEqual(p2["decision_meta"]["decision_ledger"]["specs_constraints"], {})
        self.assertTrue(all(c["sub_category"] == "facial_cream" for c in p2["ui_cards"]["product_cards"]))
        self.assertTrue(any(c["sku_id"] in ("SKU-BEA-004", "SKU-BEA-005", "SKU-BEA-006") for c in p2["ui_cards"]["product_cards"]))
        self.assertIn("角质屏障受损", p2["text"])
        self.assertNotIn("尺码/接口适配", p2["text"])

        p3_cards = p3["ui_cards"]["product_cards"]
        p3_ids = [c["sku_id"] for c in p3_cards]
        self.assertEqual(p3["decision_meta"]["extracted_constraints"]["sub_category"], "facial_cream")
        self.assertEqual(p3["decision_meta"]["decision_ledger"]["locked_sub_category"], "facial_cream")
        self.assertTrue(p3_cards)
        self.assertTrue(all(c["sub_category"] == "facial_cream" for c in p3_cards))
        self.assertFalse(any(sid in ("SKU-3C-008", "SKU-3C-009") for sid in p3_ids))
        self.assertEqual([c["sku_id"] for c in p3["ui_cards"]["price_explain_cards"]], p3_ids)
        if p3["ui_cards"].get("tradeoff_card"):
            self.assertEqual([c["sku_id"] for c in p3["ui_cards"]["tradeoff_card"]["candidates"]], p3_ids)
        if len(p3_cards) == 2:
            self.assertIn("两档推荐", p3["text"])
            self.assertNotIn("三档推荐", p3["text"])
        for pill in (p3.get("followup_pills") or {}).get("pills", []):
            if isinstance(pill, str) and pill.startswith("看 ") and pill.endswith("的详细参数"):
                self.assertIn(p3_cards[0]["title"][:12], pill)


if __name__ == "__main__":
    unittest.main()
