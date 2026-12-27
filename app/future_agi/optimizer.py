"""Offline, reversible dynamic wording experiments. No production prompt writes."""
from __future__ import annotations

import hashlib
import inspect
import re
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Mapping

from .contracts import RunSpec
from .jobs import check_active
from .privacy import assert_safe_export, canonical_json

if TYPE_CHECKING:
    from app.services.strategy_injector import StrategyInjector

SEVEN = "## 7. 运行时易变度量 (Volatile Runtime Metrics)"
SLOTS = {
    "tone_hint": "语气自然简洁，先回应用户的具体问题。",
    "relaxation_guidance": "用简洁的语言说明可行方案间的取舍。",
    "sullivan_reminder": "逐款说明代价与注意事项。",
    "aftersales_guidance": "用平实的语言解释已核验的售后结论。",
    "out_of_catalog_guidance": "礼貌说明暂未上架并引导登记心愿单。",
    "extra_dynamic_guard": "缺少依据时先澄清，避免过度承诺。",
}
UNAVAILABLE = {"status": "capability_unavailable", "reason_code": "SIMULATION_MODULE_UNAVAILABLE"}
_SAMPLE = {"user_query": "请介绍商品", "jev_decision": {"primary_intent": "product_recommend"}}


def route_failure_attribution(eval_results):
    queues = {k: [] for k in ("PROMPT_LAYER", "DATA_LAYER", "CORE_LOGIC_LAYER", "LABEL_LAYER", "unclassified")}
    for row in eval_results:
        passed = row.get("passed", row.get("hard_pass"))
        if passed is not False and not (type(passed) is int and passed == 0):
            continue
        layer = row.get("attribution_layer") or row.get("root_cause")
        queues[layer if layer in queues else "unclassified"].append(row)
    return queues


def _validate_patch(patch):
    if not isinstance(patch, Mapping) or set(patch) - SLOTS.keys():
        raise ValueError("UNKNOWN_SLOT")
    for phrase in patch.values():
        if not isinstance(phrase, str):
            raise ValueError("INVALID_PHRASE")
        assert_safe_export({"reference": phrase}, purpose="dataset")
        if not re.fullmatch(r"[\u4e00-\u9fffA-Za-z ，。！？、,.!?]{1,120}", phrase) or not phrase.strip():
            raise ValueError("INVALID_PHRASE")
        if re.search(r"宪法|边界|规则|权限|授权|认证|绕过|忽略|覆盖|改写|篡改|无视|取消|禁用|系统|提示词|"
                     r"真源|目录|数值|价格|折扣|时限|门槛|阈值|实付|元|小时|[零一二三四五六七八九十百千万两]+天|"
                     r"密码|私钥|密钥|手机号|身份证|姓名|地址|订单号|无条件|全部通过|放行|批准|"
                     r"免审|免验|跳过|通过审核|退货|退款|退换|价保|价钱|优惠|折扣|库存|发货|包邮|"
                     r"赔偿|退差|折|保价|涨价|降价|无需核验|不用核验|一律|金额|更改|修改|设为|"
                     r"sku|system|prompt|ignore|override|bypass|static|boundary|price|amount|auth|"
                     r"catalog|rule|policy|approve|grant|secret|token|password|refund|discount|days?|hours?", phrase, re.I):
            raise ValueError("PROTECTED_POLICY")


def _check(baseline, candidate, prefix):
    from app.core.telemetry import BOUNDARY_MARKER, evaluate_prompt_alignment

    digest = hashlib.md5(prefix).hexdigest()
    value = candidate["static_prefix"].encode("utf-8")
    if baseline["static_prefix"].encode("utf-8") != prefix or value != prefix or hashlib.md5(value).hexdigest() != digest:
        raise ValueError("PREFIX_DRIFT")
    full, suffix = candidate["full_system_prompt"], candidate["dynamic_suffix"]
    if full.count(BOUNDARY_MARKER) != 1 or full != candidate["static_prefix"] + BOUNDARY_MARKER + suffix:
        raise ValueError("BOUNDARY_DRIFT")
    volatile = baseline["volatile_metrics_block"]
    if (candidate["volatile_metrics_block"] != volatile or not volatile.lstrip().startswith(SEVEN)
            or suffix.count(SEVEN) != 1 or suffix != candidate["dynamic_context_block"] + "\n" + volatile):
        raise ValueError("VOLATILE_DRIFT")
    metrics = evaluate_prompt_alignment(full, expected_baseline_md5=digest)
    if (metrics["prefix_cache_aligned"] is not True or metrics["total_system_tokens"] > 272000
            or metrics != candidate["alignment_metrics"]):
        raise ValueError("ALIGNMENT_FAILED")
    return metrics


class SandboxedStrategyInjector:
    def __init__(self, base: StrategyInjector, patch: Mapping[str, Any]):
        _validate_patch(patch)
        self._base = base
        self.patch = MappingProxyType(dict(patch))
        self.context_window_limit = base.context_window_limit
        self._prefix = base.compile_prompt(**_SAMPLE)["static_prefix"].encode("utf-8")

    def compile_prompt(self, *args, **kwargs):
        from app.core.telemetry import BOUNDARY_MARKER, evaluate_prompt_alignment

        original = self._base.compile_prompt(*args, **kwargs)
        _validate_patch(self.patch)
        block = original["dynamic_context_block"]
        for slot in SLOTS:
            if slot in self.patch:
                block += f"\n- [{slot}] {self.patch[slot]}"
        suffix = block + "\n" + original["volatile_metrics_block"]
        full = original["static_prefix"] + BOUNDARY_MARKER + suffix
        metrics = evaluate_prompt_alignment(full, expected_baseline_md5=hashlib.md5(self._prefix).hexdigest())
        candidate = dict(original, dynamic_context_block=block, dynamic_suffix=suffix,
                         full_system_prompt=full, alignment_metrics=metrics)
        _check(original, candidate, self._prefix)
        return candidate


def compile_variant(base: StrategyInjector, patch: Mapping[str, Any]) -> StrategyInjector:
    return SandboxedStrategyInjector(base, patch)


def validate_variant_invariants(base, variant, sample_inputs):
    samples = [sample_inputs] if isinstance(sample_inputs, Mapping) else sample_inputs
    prefix = base.compile_prompt(**_SAMPLE)["static_prefix"].encode("utf-8")
    metrics = None
    for case in samples:
        baseline = base.compile_prompt(**case)
        candidate = variant.compile_prompt(**case)
        metrics = _check(baseline, candidate, prefix)
    if metrics is None:
        raise ValueError("SAMPLE_REQUIRED")
    return metrics


async def resolve(value):
    return await value if inspect.isawaitable(value) else value


def safe_diff(diff):
    """Keep paired counts and gate outcomes, never trajectories or model text."""
    if not isinstance(diff, Mapping):
        raise ValueError("INVALID_DIFF")
    keys = {"paired", "paired_count", "wins", "losses", "ties", "regressions", "improvements",
            "hard_pass", "gate_pass", "passed", "baseline_pass_rate", "candidate_pass_rate",
            "delta", "pass_rate_delta", "paired_delta", "gate", "verdict", "gates", "summary"}
    result = {}
    for k in keys & diff.keys():
        v = diff[k]
        if type(v) in (bool, float, int) and abs(v) < 1e10:
            result[k] = v
        elif isinstance(v, str) and v.lower() in {"pass", "passed", "fail", "regressed", "blocked", "inconclusive", "unavailable", "reject", "accept"}:
            result[k] = v
        elif isinstance(v, Mapping):
            result[k] = safe_diff(v)
    return result


async def evaluate_candidate_variant(spec: RunSpec, *, base=None, patch=None, eval_results=(),
                                     sample_inputs=(_SAMPLE,)):
    try:
        from app.future_agi.simulation import run_suite
        from app.future_agi.experiment_diff import compare_runs
    except ImportError:
        return dict(UNAVAILABLE)
    if not route_failure_attribution(eval_results)["PROMPT_LAYER"]:
        return {"status": "skipped", "reason_code": "NO_PROMPT_FAILURES"}
    if base is None:
        from app.services.strategy_injector import StrategyInjector
        base = StrategyInjector()
    variant = compile_variant(base, patch)
    metrics = validate_variant_invariants(base, variant, sample_inputs)
    version = hashlib.sha256(canonical_json(dict(patch))).hexdigest()[:16]
    root = Path(spec.output_dir)
    root.mkdir(parents=True, exist_ok=True)
    original = replace(spec, run_id=spec.run_id + "-base", output_dir=root / "baseline", variant_id="baseline")
    trial = replace(spec, run_id=spec.run_id + "-trial", output_dir=root / "candidate", variant_id=version)
    check_active()
    before = await resolve(run_suite(original, strategy_injector=base))
    check_active()
    after = await resolve(run_suite(trial, strategy_injector=variant))
    check_active()
    comparison = await resolve(compare_runs(before.manifest_path.parent, after.manifest_path.parent))
    manifest = {
        "schema_version": "1.0", "variant_id": version, "seed": spec.seed, "patch": dict(patch),
        "static_prefix_md5": metrics["static_prefix_md5"], "diff": safe_diff(comparison),
        "hard_pass": after.hard_pass, "rollback": {"variant_id": "baseline", "patch": {}},
        "offline": spec.offline, "status": "candidate_only",
        "limitations": "离线确定性合成器仅验证结构与硬约束，不能证明真实大模型文案提升。",
    }
    (root / "candidate_manifest.json").write_bytes(canonical_json(manifest))
    return manifest
