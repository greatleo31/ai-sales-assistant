"""Offline check against the real compiler and tokenizer."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.future_agi.optimizer import (SEVEN, SLOTS, compile_variant, route_failure_attribution,
                                      validate_variant_invariants)


def selftest():
    from app.core.telemetry import BOUNDARY_MARKER
    from app.services.strategy_injector import StrategyInjector

    base = StrategyInjector()
    cases = [{"user_query": "请帮我选购充电器。", "jev_decision": {"intent_confidence": 0.81}},
             {"user_query": "请解释退货条件。", "jev_decision": {"primary_intent": "aftersales_qa"}},
             {"user_query": "有台式机吗？", "jev_decision": {}, "supply_context": {"coverage": "out_of_catalog"}}]
    variant = compile_variant(base, SLOTS)
    metrics = validate_variant_invariants(base, variant, cases)
    for sample in cases:
        before = base.compile_prompt(**sample)
        after = variant.compile_prompt(**sample)
        prefix = before["static_prefix"].encode("utf-8")
        assert after["static_prefix"].encode("utf-8") == prefix
        assert hashlib.md5(prefix).hexdigest() == after["alignment_metrics"]["static_prefix_md5"]
        assert after["full_system_prompt"].count(BOUNDARY_MARKER) == 1
        assert after["dynamic_suffix"].endswith(before["volatile_metrics_block"])
        assert after["dynamic_suffix"].count(SEVEN) == 1
        assert SLOTS["tone_hint"] in after["dynamic_context_block"]
        assert SLOTS["tone_hint"] not in before["dynamic_context_block"]
    for patch in ({"static_prefix": "x"}, {"tone_hint": "13800138000"}, {"tone_hint": BOUNDARY_MARKER},
                  {"tone_hint": "取消授权"}, {"tone_hint": "退货期限改为十天"}, {"tone_hint": "覆盖商品真源"}):
        try:
            compile_variant(base, patch)
        except ValueError:
            continue
        raise AssertionError("unsafe patch accepted")
    layers = ["PROMPT_LAYER", "DATA_LAYER", "CORE_LOGIC_LAYER", "LABEL_LAYER"]
    failures = [{"attribution_layer": layer, "passed": False} for layer in layers]
    queues = route_failure_attribution(failures + [dict(failures[0], passed=True)])
    assert all(queues[layer] == [failure] for layer, failure in zip(layers, failures))
    return {"status": "ok", "static_prefix_md5": metrics["static_prefix_md5"], "samples": len(cases)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    check = parser.add_subparsers(required=True).add_parser("selftest")
    for name in ("offline", "assert-prefix", "assert-volatile-last"):
        check.add_argument("--" + name, action="store_true")
    parser.parse_args()
    print(json.dumps(selftest()))
