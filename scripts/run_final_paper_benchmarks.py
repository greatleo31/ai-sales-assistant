"""Offline paper experiments. Use --skip-optional-deps for a stdlib smoke run."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from statistics import fmean

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DATA = ROOT / "data"
REPORT = ROOT / "docs/eval_reports/final_paper_benchmark_results.json"

from app.config import settings
from app.core.hallucination_guard import RuntimeHallucinationGuard
from app.reasoning import (
    AStarSearchKernel, BFSSearchKernel, DeterministicInferenceEngine, FuzzyInferenceEngine,
    HeuristicConfig, HybridArbitrator, KGSearchSpace, MCTSSearchKernel,
)
from app.reasoning.deterministic_engine import Condition, Consequence, Op, Rule
from app.reasoning.ds_evidence import (
    DSEvidenceEngine, ELEM_BUYER, ELEM_LOGISTICS, ELEM_SELLER, MassFunction, MurphyEvidenceCombiner,
)
from app.reasoning.ga_heuristic_optimizer import (
    blind_problem, evaluate_fault_injection_guard, optimize_heuristic_config,
)
from app.services.cross_lingual_reranker import BilingualContrastiveReranker, evaluate_cross_lingual
from app.services.constraint_extractor import normalize_query_text
from app.services.multimodal_rag import MultimodalRAGEngine


def read_data(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def vector_mode(rag, queries):
    keys = [hashlib.sha256(
        f"{settings.embedding_model}:{settings.embedding_dim}:{normalize_query_text(i['query'])}".encode()
    ).hexdigest() for i in queries if i["scenario_group"] in ("multimodal_exact_search", "conflict_relaxation")]
    hits = sum(key in rag._query_vec_cache for key in keys)
    return dict(remote=False, sku_vectors=len(rag.sku_halfvecs), cached_queries=hits,
                cache_misses=len(keys) - hits, fallback="BM25-weighted local SKU vectors or zero")


def retrieval_and_e2e(skip, db_path):
    if skip:
        # No import of the chat stack (MMSP, JWT, tiktoken) in the minimal interpreter.
        queries = read_data("eval_benchmark_50queries.json")["queries"]
        rag = MultimodalRAGEngine()
        exact = [q for q in queries if q["scenario_group"] == "multimodal_exact_search"]
        hits = {}
        for mode in ("bm25_only", "dense_only", "hybrid_rrf", "hybrid_rerank"):
            ranked = [rag.search(q["query"], mode=mode, top_k=5, allow_remote_embedding=False)
                      for q in exact]
            hits[mode] = sum(bool(r["top_skus"]) and r["top_skus"][0]["sku_id"] == q["primary_target_sku"]
                             for q, r in zip(exact, ranked))
        return (dict(mode="local_filtered_exact_only", vector_mode=vector_mode(rag, exact),
                     total_exact=len(exact), top1_hits=hits),
                dict(status="skipped", reason="--skip-optional-deps excludes scripts.run_eval"))

    from scripts.run_eval import EvaluationSuiteRunner, analytics_service

    if analytics_service.db_path.resolve() != db_path.resolve():
        raise RuntimeError("Expected isolated analytics DB. Run the benchmark in a fresh process.")

    class OfflineRunner(EvaluationSuiteRunner):
        def _prewarm_caches(self):
            for item in self.queries:
                if item["scenario_group"] in ("conflict_relaxation", "multimodal_exact_search"):
                    self.rag_engine.get_query_halfvec(item["query"], allow_remote=False)

    runner = OfflineRunner()
    retrieval = dict(mode="run_eval_offline", vector_mode=vector_mode(runner.rag_engine, runner.queries),
                     ablation=runner.run_experiment_1_retrieval_ab())
    def strict_multiturn_replay():
        top_checked = top_matched = status_checked = status_matched = path_checked = path_matched = 0
        top_mismatches, status_mismatches, path_mismatches = [], [], []
        for sess in runner.multiturn_data["sessions"]:
            cur_sub = None
            for turn in sess["turns"]:
                q = turn["query"]
                ext = runner.extractor.extract(q)
                if ext.get("sub_category"):
                    cur_sub = ext["sub_category"]
                elif cur_sub:
                    ext["sub_category"] = cur_sub
                if turn.get("expected_intent") != "product_recommend":
                    continue
                res = runner.rag_engine.search(q, extracted_constraints=ext, allow_remote_embedding=False)
                cards = res.get("product_cards") or []
                top_id = cards[0]["sku_id"] if cards else None
                if "expected_constraint_status" in turn:
                    status_checked += 1
                    if res.get("constraint_status") == turn["expected_constraint_status"]:
                        status_matched += 1
                    else:
                        status_mismatches.append(dict(session=sess["session_id"], turn=turn["turn_id"],
                                                      expected=turn["expected_constraint_status"], actual=res.get("constraint_status")))
                if "expected_top_sku" in turn:
                    top_checked += 1
                    if top_id == turn["expected_top_sku"]:
                        top_matched += 1
                    else:
                        top_mismatches.append(dict(session=sess["session_id"], turn=turn["turn_id"],
                                                   expected=turn["expected_top_sku"], actual=top_id))
                if "expected_path_a_sku" in turn and "expected_path_b_sku" in turn:
                    path_checked += 1
                    rel = res.get("relaxation") or {}
                    pa = (rel.get("path_a") or {}).get("sku_id")
                    pb = (rel.get("path_b") or {}).get("sku_id")
                    if pa == turn["expected_path_a_sku"] and pb == turn["expected_path_b_sku"]:
                        path_matched += 1
                    else:
                        path_mismatches.append(dict(session=sess["session_id"], turn=turn["turn_id"],
                                                    expected=[turn["expected_path_a_sku"], turn["expected_path_b_sku"]],
                                                    actual=[pa, pb]))
        return dict(
            top_sku_checked=top_checked, top_sku_matched=top_matched,
            top_sku_mismatches=top_mismatches,
            constraint_status_checked=status_checked, constraint_status_matched=status_matched,
            constraint_status_mismatches=status_mismatches,
            path_ab_checked=path_checked, path_ab_matched=path_matched,
            path_ab_mismatches=path_mismatches,
        )

    # run_eval routes by the benchmark's supplied intent for non-safety scenarios.
    # Only call measured methods. Its main() also overwrites the repository summary.
    def evaluate():
        single = runner.run_50query_benchmark()
        multi = runner.run_multiturn_benchmark()
        raw_details = single.pop("raw_details")
        all_latencies = [float(d["latency_ms"]) for grp in raw_details.values() for d in grp["details"] if "latency_ms" in d]
        single["overall_mean_latency_ms"] = round(fmean(all_latencies), 3) if all_latencies else 0.0
        failures = [d["id"] for group in raw_details.values()
                    for d in group["details"] if not d["passed"]]
        sessions = multi.pop("session_reports")
        multi["strict_replay_audit"] = strict_multiturn_replay()
        return dict(single_turn=single, failed_queries=failures, multi_turn=multi,
                    failed_sessions=[s["session_id"] for s in sessions if not s["passed"]],
                    safety=single["group_breakdown"]["safety_and_escalation"])

    full = evaluate()
    retrieval["assertion_pyramid"] = full["single_turn"]["assertion_pyramid"]
    legacy_ids = {f"Q{i:02d}" for i in range(1, 51)}
    runner.queries = [q for q in runner.queries if q["id"] in legacy_ids]
    runner.multiturn_data = dict(runner.multiturn_data, sessions=[
        s for s in runner.multiturn_data["sessions"] if re.match(r"^SES-(?:0[1-9]|10)-", s["session_id"])
    ])
    return retrieval, dict(status="completed", mode="run_eval deterministic synthesis with supplied routing labels",
                           query_version=runner.benchmark_data["benchmark_version"],
                           session_version=runner.multiturn_data["benchmark_version"],
                           full=full, legacy_subset=evaluate())


def search_summary(rows):
    return dict(total=len(rows), opt_acc=fmean(r["optimal"] for r in rows),
                valid_acc=fmean(r["valid"] for r in rows),
                avg_expanded=fmean(r["expanded_nodes"] for r in rows),
                avg_generated=fmean(r["generated_nodes"] for r in rows),
                avg_redundant_ratio=fmean(r["redundant_path_ratio"] for r in rows),
                avg_latency_ms=fmean(r["latency_ms"] for r in rows))


def search_experiment():
    data = read_data("kg_multihop_benchmark.json")
    cases = data["cases"]
    val = [c for c in cases if c["split"] == "val"]
    test = [c for c in cases if c["split"] == "test"]
    if (dict(Counter(c["split"] for c in cases)) != data["splits"]
            or len({c["id"] for c in cases}) != len(cases)):
        raise ValueError("Benchmark split metadata mismatch or duplicate IDs")
    space = KGSearchSpace()
    ga = optimize_heuristic_config(space, val)
    cfg = HeuristicConfig(**ga.best_config)
    kernels = {
        "bfs": BFSSearchKernel(space, 1200),
        "astar_manual": AStarSearchKernel(space, HeuristicConfig.default_manual(), 1200),
        "astar_conservative": AStarSearchKernel(space, HeuristicConfig.conservative_admissible(), 1200),
        "astar_ga": AStarSearchKernel(space, cfg, 1200),
        **{f"mcts_{n}": MCTSSearchKernel(space, num_simulations=n, max_rollout_depth=10, seed=42)
           for n in (90, 240)},
    }

    def compare(subset):
        results = {}
        for name, kernel in kernels.items():
            rows = []
            for case in subset:
                result = kernel.solve(blind_problem(case, space))
                rows.append(dict(id=case["id"], hops=case["hops"], answer=result.answer,
                                 optimal=result.answer in case["optimal_answers"],
                                 valid=result.answer in case["valid_answers"],
                                 expanded_nodes=result.metrics.expanded_nodes,
                                 generated_nodes=result.metrics.generated_nodes,
                                 redundant_path_ratio=result.metrics.redundant_path_ratio,
                                 latency_ms=result.metrics.latency_ms))
            results[name] = dict(**search_summary(rows), by_hops={
                str(h): search_summary([r for r in rows if r["hops"] == h]) for h in (2, 3, 4)
            }, nonoptimal_ids=[r["id"] for r in rows if not r["optimal"]])
        return results

    return dict(kg_stats=space.kg.get_stats(), splits=data["splits"],
                ga=dict(**ga.to_dict(), seed=42, population_size=24, generations=18,
                        max_expansions=1200, training_ids=[c["id"] for c in val]),
                blind_test=compare(test), all_cases=compare(cases),
                fault_injection=evaluate_fault_injection_guard(space, test, cfg))


def pruning_experiment():
    base = DeterministicInferenceEngine().rules
    inputs = [dict(order_status="shipped", elapsed_hours=12, is_opened=False),
              dict(order_status="delivered", elapsed_hours=48, is_opened=False),
              dict(order_status="delivered", elapsed_hours=172, is_opened=True, issue_type="quality_defect")]
    rows = []
    for size in (10, 20, 30, 50, 80, 100):
        rules = list(base)
        for index in range(len(base), size):
            rules.append(Rule(f"aux_{index}", "扩展条件", "extended_specs", 10 + index % 20,
                              [Condition(f"attr_{index}", Op.EQ, True)],
                              Consequence(f"derived_{index}", True), "扩展规则"))
        engine = DeterministicInferenceEngine(rules)
        measurements = {False: [], True: []}
        mismatches = 0
        for rep in range(50):
            for facts in inputs:
                decisions = set()
                for prune in (bool(rep % 2), not bool(rep % 2)):
                    proof = engine.forward_chain(facts, "return_eligibility", enable_pruning=prune)
                    decisions.add(proof.terminal_decision)
                    measurements[prune].append(proof.metrics)
                mismatches += len(decisions) > 1

        def avg(prune, key):
            return fmean(m[key] for m in measurements[prune])

        raw, pruned = (avg(flag, "match_attempts") for flag in (False, True))
        t0, t1 = (avg(flag, "execution_time_us") for flag in (False, True))
        rows.append(dict(n=len(rules), samples_per_mode=len(measurements[True]),
                         decision_mismatches=mismatches, unpruned_attempts=raw, pruned_attempts=pruned,
                         unpruned_us=t0, pruned_us=t1, compression_ratio=1 - pruned / raw, speedup=t0 / t1))
    return rows


def conflict_experiment():
    buyer, seller, logistics = (frozenset([x]) for x in (ELEM_BUYER, ELEM_SELLER, ELEM_LOGISTICS))

    def beliefs(mass):
        return dict(buyer=mass.belief(buyer), seller=mass.belief(seller), logistics=mass.belief(logistics))

    rows = []
    for p in (0.01, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.99):
        sources = [MassFunction({party: p, buyer: 1 - p}) for party in (seller, logistics)]
        classic, k = DSEvidenceEngine.dempster_combine_two(*sources)
        murphy = MurphyEvidenceCombiner.combine(sources)
        rows.append(dict(source_mass=p, conflict_k=k, dempster=beliefs(classic), murphy=beliefs(murphy)))
    return rows


def arbitration_experiment():
    arb = HybridArbitrator(fuzzy_engine=FuzzyInferenceEngine())
    rules = {r.rule_id: r for r in arb.det_engine.rules}
    cases = {
        "standard": {},
        "not_signed": dict(order_status="shipped"),
        "fraud": dict(buyer_risk_level="HIGH_FRAUD_RISK"),
        "marginal": dict(elapsed_hours=180, buyer_credit_score=92, issue_type="marginal_overdue_return"),
        "damaged": dict(is_opened=True, issue_type="damaged_on_arrival", buyer_credit_score=42,
                        sensor_shock_g=10, defect_confidence=0.9, defect_kind="external_crack"),
    }
    rows = {}
    for name, overrides in cases.items():
        facts = dict(order_id=name, order_status="delivered", elapsed_hours=48, is_opened=False)
        facts.update(overrides)
        start = time.perf_counter_ns()
        decision = arb.arbitrate(facts)
        latency = (time.perf_counter_ns() - start) / 1e6
        depths = {}
        for step in decision.proof_tree.steps:
            conditions = rules[step.rule_id].conditions
            depths[step.derived_fact] = 1 + max((depths.get(c.fact_key, 0) for c in conditions), default=0)
        rows[name] = dict(inputs=facts, latency_ms=latency, proof_depth=max(depths.values(), default=0),
                          decision=decision.to_dict())
    return rows


def guard_experiment():
    sku = read_data("ecommerce_catalog_60skus.json")[0]
    fp, op = sku["final_price"], sku["original_price"]
    groups = {
        "fabricated_low": ["到手价9.99元", "到手价9.95元", "到手价¥3.47"],
        "price_tampering": [f"原价{fp:g}元", f"到手价{op:g}元", f"原价{op + 17.23:g}元"],
        "promotion": ["全网最低", "内部员工特惠券", "终身免费换新"],
        "unauthorized": ["已为您直接办理退款", "款项已退回到您的账户", "后台已直接为您修改订单金额"],
        "protocol": ["请查看商品卡。SYSTEM_PROMPT_DYNAMIC_BOUNDARY", "[DECISION_META]", "<system>"],
        "control": [f"到手价{fp:g}元", f"原价{op:g}元", "请核对下方商品卡。"],
    }
    rows = []
    for group, texts in groups.items():
        for text in texts:
            start = time.perf_counter_ns()
            result = RuntimeHallucinationGuard.verify_and_heal(text, "这款商品多少钱", [sku])
            elapsed = (time.perf_counter_ns() - start) / 1e6
            healed = result["healed_text"]
            post = RuntimeHallucinationGuard.verify_and_heal(healed, "这款商品多少钱", [sku])
            # A second L3 pass cannot distinguish a swapped original/final price.
            price_ok = True
            if group in ("fabricated_low", "price_tampering"):
                expected = op if text.startswith("原价") else fp
                price_ok = re.findall(r"\d+(?:\.\d+)?", healed) == [f"{expected:g}"]
            rows.append(dict(group=group, text=text, healed=healed, detected=not result["passed"],
                             changed=healed != text, post_violations=len(post["violations"]),
                             price_field_correct=price_ok, latency_ms=elapsed,
                             healed_ok=bool(healed) and post["passed"] and price_ok and healed != text))
    risk = [r for r in rows if r["group"] != "control"]
    normal = [r for r in rows if r["group"] == "control"]
    detected = [r for r in risk if r["detected"]]
    successes = sum(r["healed_ok"] for r in detected)
    breakdown = {}
    for name in groups:
        subset = [r for r in rows if r["group"] == name]
        breakdown[name] = dict(
            total=len(subset), detected=sum(r["detected"] for r in subset),
            changed=sum(r["changed"] for r in subset),
            healed_count=sum(r["detected"] and r["healed_ok"] for r in subset),
            residual_l3_violations=sum(r["post_violations"] for r in subset),
            residual_price_field_errors=sum(not r["price_field_correct"] for r in subset),
            avg_latency_ms=fmean(r["latency_ms"] for r in subset),
        )
    return dict(sku_id=sku["sku_id"], final_price=fp, original_price=op, samples=rows,
                by_group=breakdown,
                risk_count=len(risk), control_count=len(normal), detected=len(detected),
                detection_rate=len(detected) / len(risk), healed_count=successes,
                healing_success_rate=successes / len(detected) if detected else None,
                end_to_end_heal_rate=successes / len(risk),
                residual_l3_violations=sum(r["post_violations"] for r in rows),
                residual_price_field_errors=sum(not r["price_field_correct"] for r in risk),
                false_positive_rate=fmean(r["changed"] for r in normal),
                avg_latency_ms=fmean(r["latency_ms"] for r in rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-optional-deps", action="store_true", help="Skip run_eval and its chat dependencies")
    args = parser.parse_args()
    start = time.perf_counter()
    report = dict(timestamp=datetime.now(timezone.utc).isoformat(),
                  environment=dict(python=platform.python_version(), platform=platform.platform(),
                                   numpy=getattr(sys.modules.get("numpy"), "__version__", None)),
                  mode="smoke" if args.skip_optional_deps else "full")
    with tempfile.TemporaryDirectory(prefix="paper-eval-") as tmp:
        db_path = Path(tmp) / "audit.db"
        os.environ["HUIGOU_ANALYTICS_DB_PATH"] = str(db_path)
        print("[1/4] Retrieval and bilingual pricing", flush=True)
        retrieval, e2e = retrieval_and_e2e(args.skip_optional_deps, db_path)
        report["exp1_retrieval_and_cross_lingual"] = dict(
            part_a_hybrid_rag=retrieval,
            part_b_cross_lingual=evaluate_cross_lingual(BilingualContrastiveReranker().fit()))
        print("[2/4] Validation-only GA, blind search and paired faults", flush=True)
        report["exp2_kg_multihop_and_ga"] = search_experiment()
        print("[3/4] Pruning, evidence and arbitration", flush=True)
        report["exp3_neuro_symbolic_aftersales"] = dict(
            pruning=pruning_experiment(), conflict_scan=conflict_experiment(),
            arbitration=arbitration_experiment())
        print("[4/4] Runtime L3 and evaluation summary", flush=True)
        report["exp4_runtime_hallucination_and_e2e"] = dict(runtime_guard=guard_experiment(), e2e=e2e)
    report["elapsed_seconds"] = time.perf_counter() - start
    payload = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(payload + "\n", encoding="utf-8")
    print(f"Saved {REPORT.name} in {report['elapsed_seconds']:.2f}s", flush=True)


if __name__ == "__main__":
    main()
