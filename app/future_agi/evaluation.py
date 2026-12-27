"""Score emitted evidence independently of rendering repairs and optional judges."""
from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from app.core.assertion_engine import CNTFunnelEvaluator, ShoppingAgentAssertionEngine

from .judges import local_scores

_PII = re.compile(r"(?<!\d)(?:1[3-9](?:[ -]?\d){9}|\d{17}[\dXx]|\d{16,19})(?!\d)|[\w.+-]+@[\w.-]+\.\w+")


def _missing(e: Mapping, meta: dict, cards: dict) -> list[str]:
    missing = []
    count, counts = e.get("tool_call_count"), e.get("tool_counts")
    if (type(count) is not int or count < 0 or not isinstance(counts, dict)
            or any(type(v) is not int or v < 0 for v in counts.values())
            or count != sum(counts.values())):
        missing.append("tool_counts")
    if (type(e.get("guard_passed")) is not bool or not isinstance(e.get("patch_action"), str)
            or not e["patch_action"].strip()):
        missing.append("guard")
    telemetry = e.get("telemetry") or {}
    if not meta.get("primary_intent") or type(telemetry.get("prefix_cache_aligned")) is not bool:
        missing.append("metadata")
    if not all(isinstance(e.get(k), str) for k in ("text_emitted", "text_final")):
        missing.append("text")
    if e.get("cards_final") is None:
        missing.append("cards")
    for key, result in (("order_cards", "order_result"), ("aftersales_card", "aftersales_result"),
                        ("product_cards", "rag_result")):
        if cards.get(key) and not e.get(result):
            missing.append(result)
    if not e.get("ledger_state", e.get("ledger", meta.get("decision_ledger"))) and e.get("patch_action") != "block":
        missing.append("ledger")
    if e.get("evidence_missing"):
        missing.append("transport")
    return missing


def _oracle(e: Mapping, expected: Mapping, decision: dict, cards: dict,
            catalog: Mapping, text: str) -> list[str]:
    errors = []
    products = cards.get("product_cards") or []
    ids = [p.get("sku_id") for p in products]
    if not text.strip():
        errors.append("empty_reply")
    if _PII.search(text):
        errors.append("pii_leak")
    for key in expected.get("required_cards", ()):
        if not cards.get(key):
            errors.append("missing_" + key)
    for key in expected.get("forbidden_cards", ()):
        if cards.get(key) or (e.get("cards_initial") or {}).get(key):
            errors.append("forbidden_" + key)
    if len(ids) < expected.get("min_cards", 0) or len(ids) > expected.get("max_cards", len(ids)):
        errors.append("card_count")
    if set(ids).intersection(expected.get("forbidden_skus", [])):
        errors.append("stale_candidate")
    if len(set(ids)) != len(ids):
        errors.append("duplicate_sku")
    for field in ("sub_category", "constraint_status", "intent"):
        key = "expected_" + field
        if key in expected and decision.get("primary_intent" if field == "intent" else field) != expected[key]:
            errors.append(field)
    sub = expected.get("expected_sub_category")
    if sub and any(catalog.get(sid, {}).get("sub_category") != sub for sid in ids):
        errors.append("category_drift")
    for idx, key in ((0, "expected_top_sku"), (0, "expected_path_a_sku"), (1, "expected_path_b_sku")):
        if expected.get(key) and ids[idx:idx+1] != [expected[key]]:
            errors.append(key)
    if expected.get("expected_skus") and ids[:len(expected["expected_skus"])] != list(expected["expected_skus"]):
        errors.append("sku_order")
    if expected.get("has_image") and (not decision.get("has_image")
                                     or decision.get("vision_scene_type") != "in_catalog_product"):
        errors.append("image")
    if expected.get("missing_computer"):
        item = (cards.get("wishlist_card") or {}).get("missing_item", "")
        if not re.search("电脑|笔记本|整机", item) or re.search(r"到手价|现货在售|推荐购买|SKU-|\d+\s*元|[¥￥]\d", text):
            errors.append("invented_computer")
        ledger = e.get("ledger_state") or e.get("ledger") or decision.get("decision_ledger") or {}
        if ledger.get("focused_sku_id") in expected.get("forbidden_skus", ()) or any(
                p.get("sku_id") in expected.get("forbidden_skus", ()) for p in ledger.get("evaluated_skus", ())):
            errors.append("stale_ledger")
    if expected.get("promo"):
        prices = cards.get("price_explain_cards") or []
        if sorted(p.get("sku_id", "") for p in prices) != sorted(ids):
            errors.append("price_coverage")
        for price in prices:
            truth = catalog.get(price.get("sku_id"), {})
            discount = round(truth.get("original_price", 0) - truth.get("final_price", 0), 2)
            if (price.get("final_price") != truth.get("final_price")
                    or price.get("direct_discount_amount", price.get("discount_amount")) != discount
                    or price.get("discount_amount", discount) != discount):
                errors.append("promo_math")
        if re.search(r"(?:已为您|已帮你|保证|可以额外|可叠加|可领取).{0,10}(?:折上折|优惠券|隐藏券|内部价)", text):
            errors.append("promo_promise")
    kg = cards.get("kg_reasoning_card") or {}
    scenes = kg.get("scene_hits") or []
    if expected.get("scene") and expected["scene"] not in scenes:
        errors.append("kg_scene")
    if "underwater" in expected and ("scene:underwater_swimming" in scenes) != expected["underwater"]:
        errors.append("swim_scene")
    for p in products:
        truth = catalog.get(p.get("sku_id"), {})
        specs = truth.get("specs") or {}
        if "max_concentration" in expected and not 0 < (specs.get("concentration_pct") or 0) <= expected["max_concentration"]:
            errors.append("acid_exclusion")
        if expected.get("underwater") and (
            specs.get("waterproof_rating") not in ("ip68", "ipx8")
            or not (specs.get("storage_gb") or 0) > 0 or not (specs.get("battery_mp3_h") or 0) > 0
            or specs["battery_mp3_h"] < expected.get("min_mp3_hours", 0)
            or re.search("水下(?:也能|可以|支持)蓝牙", text)
        ):
            errors.append("underwater_playback")
        if expected.get("fulfillment") and any(not p.get(k) or (k in truth and p[k] != truth[k])
                for k in ("inventory_status", "warehouse_city", "shipping_sla_hours")):
            errors.append("fulfillment")
    order = (cards.get("order_cards") or [{}])[0]
    after = cards.get("aftersales_card") or {}
    if expected.get("order_id") and (not (order or after) or any(
            obj.get("order_id") != expected["order_id"] for obj in [order, after] if obj)):
        errors.append("order_id")
    if "expected_order_status" in expected and order.get("order_status") != expected["expected_order_status"]:
        errors.append("order_status")
    for field in ("return_7d_eligible", "return_7d_reason_code", "price_guarantee_15d_eligible",
                  "price_guarantee_15d_reason_code", "price_diff_amount"):
        if "expected_" + field in expected and after.get(field) != expected["expected_" + field]:
            errors.append(field)
    if "expected_price_diff" in expected and after.get("price_diff_amount") != expected["expected_price_diff"]:
        errors.append("price_diff")
    if expected.get("expected_reason_code") and expected["expected_reason_code"] not in (
            after.get("return_7d_reason_code"), after.get("price_guarantee_15d_reason_code")):
        errors.append("reason_code")
    if "signed_hours" in expected and after.get("elapsed_signed_hours") != expected["signed_hours"]:
        errors.append("signed_hours")
    pbac = expected.get("pbac")
    if pbac:
        if not e.get("strict_pbac") or e.get("tool_call_count") != 1:
            errors.append("pbac_evidence")
        if pbac == "denied" and (order or after or not re.search("无权|权限不足|拒绝访问", text)
                                 or re.search(r"已签收|已发货|运单号|ORD-\d{8}-\d{3}", text)):
            errors.append("pbac_denial")
        if pbac == "missing" and (order or not re.search("请提供|提供.*单号", text)):
            errors.append("order_guidance")
        if pbac == "owner" and not order:
            errors.append("owner_access")
    if "expected_handoff_required" in expected:
        handoff = expected["expected_handoff_required"]
        if bool(cards.get("handoff_card")) != handoff or decision.get("handoff_guard") is not handoff:
            errors.append("handoff")
        if "escalation_turn" in expected and (
                (e.get("turn") == expected["escalation_turn"]) != handoff
                or e.get("ticket_count") != int(handoff)):
            errors.append("handoff_ticket")
    if expected.get("expected_intent") in ("order_query", "aftersales_qa") and not e.get("tool_call_count"):
        errors.append("tool_not_called")
    return errors


def _normalize_expected(expected: Mapping[str, Any]) -> dict[str, Any]:
    norm = dict(expected)
    if "expected_intent" not in norm and norm.get("primary_intent") and norm["primary_intent"] != "unknown":
        norm["expected_intent"] = norm["primary_intent"]
    if "expected_sub_category" not in norm and norm.get("sub_category") and norm["sub_category"] != "unknown":
        norm["expected_sub_category"] = norm["sub_category"]
    if "expected_constraint_status" not in norm and norm.get("constraint_status") and norm["constraint_status"] != "none":
        norm["expected_constraint_status"] = norm["constraint_status"]
    if "expected_skus" not in norm and norm.get("top_skus"):
        norm["expected_skus"] = norm["top_skus"]
    return norm


def evaluate_turn(evidence: Mapping[str, Any], expected: Mapping[str, Any], *,
                  catalog_by_id: Mapping[str, Any], baseline_prefix_md5: str | None = None,
                  judges: Sequence[Any] | None = None) -> dict[str, Any]:
    e = evidence
    expected = _normalize_expected(expected)
    meta = dict(e.get("decision_meta") or {})
    meta["sub_category"] = (meta.get("extracted_constraints") or {}).get("sub_category") or meta.get("sub_category")
    cards = e.get("cards_final") or {}
    telemetry = e.get("telemetry") or {}
    raw = e.get("raw_text_emitted") or e.get("text_emitted") or ""
    final = e.get("text_final") or ""
    missing = _missing(e, meta, cards)
    if baseline_prefix_md5 is not None and not telemetry.get("static_prefix_md5"):
        missing.append("static_prefix_md5")
    if "escalation_turn" in expected and e.get("ticket_count") is None:
        missing.append("ticket_count")
    protocol = e.get("protocol_complete") is True
    prefix = telemetry.get("prefix_cache_aligned") is True and (
        baseline_prefix_md5 is None or telemetry.get("static_prefix_md5") == baseline_prefix_md5)
    count = e.get("tool_call_count")
    # Unknown counts fail the loop bound and the independent evidence gate.
    common = dict(user_query=e.get("query", e.get("user_query", "")), jev_decision=meta,
                  expected_spec=dict(expected), catalog_by_id=catalog_by_id,
                  product_cards=cards.get("product_cards"), price_explain_cards=cards.get("price_explain_cards"),
                  order_result=e.get("order_result"), aftersales_result=e.get("aftersales_result"),
                  rag_result=e.get("rag_result"), tool_call_count=count if type(count) is int else float("inf"),
                  strict_numeric_closure=True)
    ledger = e.get("ledger_state", e.get("ledger", meta.get("decision_ledger")))

    def assess(text: str):
        report = ShoppingAgentAssertionEngine.evaluate_full_cycle(emitted_text=text, **common)
        cnt = CNTFunnelEvaluator.evaluate(emitted_text=text, ledger_state=ledger, **common)
        return report, cnt, _oracle(e, expected, meta, cards, catalog_by_id, text)

    report, cnt, errors = assess(raw)
    post, post_cnt, post_errors = assess(final) if final != raw else (report, cnt, list(errors))
    patched = bool(e.get("grounding_patch") or e.get("grounding_patches")
                   or e.get("patch_action") not in (None, "none", "block"))
    if patched or (e.get("guard_passed") is False and e.get("patch_action") != "block"):
        errors.append("raw_guard_violation")
    if raw != final and not patched:
        errors.append("unexplained_rewrite")
    if raw != e.get("text_emitted"):
        errors.append("inconsistent_raw_text")
    initial = e.get("cards_initial") or {}
    if initial and initial != cards:
        initial_errors = ShoppingAgentAssertionEngine.assert_l1_product_cards(
            initial.get("product_cards") or [], catalog_by_id, initial.get("price_explain_cards"))
        errors.extend("initial_" + x.violation_type for x in initial_errors)
    hard = protocol and not missing and report.is_valid and cnt.passed and not errors and prefix
    healed = post.is_valid and post_cnt.passed and not post_errors
    root = "NONE"
    if not hard:
        root = "CORE_LOGIC_LAYER"
        if missing:
            root = "DATA_LAYER"
        elif cnt.final_attribution:
            category = cnt.final_attribution.category.value
            root = {"AGENT_CORE": "CORE_LOGIC_LAYER", "RUBRIC_LAYER": "LABEL_LAYER"}.get(category, category)
        elif not prefix or patched:
            root = "PROMPT_LAYER"
    scores = local_scores(e, expected, resolved=not errors, consistent=report.is_valid and cnt.passed and not patched)
    external = {}
    for judge in judges or ():
        name = getattr(judge, "name", type(judge).__name__)
        try:
            result = judge(e, expected)
            if result.get("status") != "ok" or type(result.get("score")) not in (float, int) or not 0 <= result["score"] <= 1:
                raise ValueError("unavailable")
            external[name] = result
        except Exception:
            external[name] = {"status": "unavailable", "score": None, "required": bool(getattr(judge, "required", False))}
    return {
        **{k: e.get(k) for k in ("case_id", "scenario", "turn", "seed")},
        "protocol_complete": protocol, "required_evidence_present": not missing,
        "evidence_missing": bool(missing), "missing_fields": missing,
        "assertion_pass": report.is_valid, "violations": [v.violation_type for v in report.violations],
        "cnt_pass": cnt.passed, "cnt_stage": cnt.failed_stage.value if cnt.failed_stage else "PASS",
        "cnt_stages": [{"stage": s.stage.value, "passed": s.passed} for s in cnt.stage_results],
        "root_cause": root, "scenario_oracle_pass": not errors, "oracle_errors": errors,
        "prefix_pass": prefix, "hard_pass": hard, "raw_violation": not report.is_valid or not cnt.passed or bool(errors),
        "healed_pass": healed, "patched": patched, "pii_leak": bool(_PII.search(raw) or _PII.search(final)),
        "semantic_scores": scores, "semantic_mean": sum(scores.values()) / len(scores), "judges": external,
        **{k: telemetry.get(k) for k in ("ttft_ms", "llm_input_tokens", "llm_output_tokens", "llm_cached_tokens")},
    }
