"""Stateless export policy. Evidence and conversation text stay inside the process."""
from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from typing import Any, Literal, Mapping, get_args

from .contracts import JsonObj, Outcome, SpanKind, UnsafeExportError

Projection = Literal["span", "dataset", "status", "audit"]

_KEYS = {
    "span": set("""
        fi.span.kind openinference.span.kind gen_ai.system gen_ai.provider.name
        gen_ai.operation.name gen_ai.request.model gen_ai.response.model
        gen_ai.usage.input_tokens gen_ai.usage.output_tokens gen_ai.usage.cached_tokens
        gen_ai.usage.cache_read.input_tokens huigou.outcome huigou.guard.healed
        huigou.guard.passed huigou.guard.blocked huigou.guard.pii_count huigou.has_image
        huigou.primary_intent huigou.supply.coverage huigou.rag.count huigou.tool.count
        huigou.llm_usage_source huigou.llm.fallback huigou.ttft_ms huigou.total_rtt_ms
        huigou.prefix_cache_aligned huigou.llm.usage_source huigou.guard.patch_action
    """.split()),
    "dataset": set("""
        schema_version case_id source scenario turns expected_spec reference policy_version
        content_hash review_status split
    """.split()),
    "status": set("""
        enabled backend queue_depth exported dropped failed spooled last_error_code mode
        role project_name control_plane_status sample_rate queue_max batch_size
        push_enabled remote_judge agentcc_enabled admin_enabled otel_sdk traceai
    """.split()),
    "audit": set("""
        schema_version trace_id span_id case_id run_id action outcome reason_code
        created_at policy_version content_hash count status review_status
    """.split()),
}
_STRUCTURED = set("""
    role turn turn_index turn_id intent primary_intent sub_category scenario scenario_group
    sub_type source_type template_id order_id synthetic_order_id sku_id sku_ids expected_skus
    expected_intent expected_sub_category expected_top_sku expected_constraint_status
    expected_path_a_sku expected_path_b_sku forbidden_category_drift expected_handoff_required
    expected_reason_code expected_price_diff constraints budget_max budget_min need_rag
    has_image guard_passed patch_action tool_counts tool_call_count query_order_status
    evaluate_aftersales_eligibility coverage_status handoff_guard constraint_status
    required_cards forbidden_cards card_type product_cards price_explain_cards top_skus
    min_cards max_cards reason_code rule_code violation_type violations max_turns seed
    split tags query reference
""".split())
_DATASET_TEMPLATE_KEYS = {"query", "reference"}
_DATASET_PII_CUES = re.compile(r"(?:收货地址|收件人|联系电话|真实姓名|身份证号|银行卡号|家庭住址)")
_PATTERNS = [
    ("PHONE", r"(?<!\d)1[3-9](?:[\s-]*\d){9}(?!\d)"),
    ("ID", r"(?<!\d)\d{17}[\dXx](?!\d)"),
    ("CARD", r"(?<!\d)\d(?:[ -]?\d){15,18}(?!\d)"),
    ("EMAIL", r"[\w.+-]+@[\w.-]+"),
    ("SECRET", r"eyJ[\w-]+|bearer\b|api[-_ ]?key|secret[-_ ]?key|(?:sk|pk|fi)[-_][\w-]{6,}|password"),
    ("DATA", r"data\s*:\s*image/|;base64,"),
    ("IP", r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)"),
    ("SESSION", r"(?:hg[-_])?(?:ses|sess|session|sid|usr|user|msg)[-_:]|default-session"),
    ("URL", r"://|www\."),
]
_CHECKS = [(code, re.compile(pattern, re.I)) for code, pattern in _PATTERNS]
_LABEL = re.compile(r"[a-zA-Z0-9_./:+-]{0,128}")
_ORDER = re.compile(r"(?:SYN-ORD-[A-Za-z0-9-]+|ORD-2026\d{4}-[A-Za-z0-9-]+)")
_RAW_ORDER_RE = re.compile(r"(?:^|[^a-z0-9])ord(?:er)?[-_:]?\d{4,}\b|\b\d{12,}\b", re.I)
_ENUMS = {
    "fi.span.kind": get_args(SpanKind),
    "openinference.span.kind": get_args(SpanKind),
    "huigou.outcome": get_args(Outcome),
    "huigou.llm_usage_source": ("provider_reported", "local_estimated"),
    "huigou.llm.usage_source": ("provider_reported", "local_estimated"),
}
_BOOL_ATTRS = {
    "huigou.has_image", "huigou.guard.passed", "huigou.guard.blocked",
    "huigou.guard.healed", "huigou.llm.fallback", "huigou.prefix_cache_aligned",
}


def canonical_json(data: JsonObj) -> bytes:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _string(key: str, value: str, dataset: bool) -> None:
    is_template_text = dataset and key in _DATASET_TEMPLATE_KEYS
    max_len = 512 if is_template_text else 256
    if len(value) > max_len:
        raise UnsafeExportError("PAYLOAD_TOO_LARGE")
    s = unicodedata.normalize("NFKC", value)
    if key in {"trace_id", "span_id", "content_hash"}:
        size = {"trace_id": 32, "span_id": 16, "content_hash": 64}[key]
        if (not s and key == "content_hash") or re.fullmatch("[0-9a-f]{%d}" % size, value):
            return
        raise UnsafeExportError("INVALID_ID")
    for code, pattern in _CHECKS:
        if pattern.search(s):
            raise UnsafeExportError("SENSITIVE_PATTERN_" + code)
    if key == "order_id" or _RAW_ORDER_RE.search(s):
        if not dataset or not (
            _ORDER.fullmatch(s) if key == "order_id" else all(_ORDER.fullmatch(m.group(0).strip()) for m in re.finditer(r"[A-Za-z0-9_-]{8,}", s) if _RAW_ORDER_RE.search(m.group(0)))
        ):
            raise UnsafeExportError("SENSITIVE_PATTERN_ORDER")
    if is_template_text:
        if re.search(r"[\x00-\x1f\x7f]", value) or _DATASET_PII_CUES.search(s):
            raise UnsafeExportError("UNSAFE_TEXT")
        return
    # Only structured tokens are exportable. No prose, prompt, name, address or comment.
    if not _LABEL.fullmatch(value):
        raise UnsafeExportError("UNSAFE_TEXT")


def _check(key: str, value: Any, purpose: Projection, depth: int) -> None:
    dataset = purpose == "dataset"
    if depth > 8:
        raise UnsafeExportError("PAYLOAD_TOO_LARGE")
    if purpose == "span":
        if key in _BOOL_ATTRS and type(value) is not bool:
            raise UnsafeExportError("INVALID_TYPE")
        if (key.endswith("_ms") or key.endswith("count") or key.startswith("gen_ai.usage.")):
            if type(value) not in (int, float) or value < 0:
                raise UnsafeExportError("INVALID_TYPE")
        if key in _ENUMS and value not in _ENUMS[key]:
            raise UnsafeExportError("INVALID_VALUE")
    if type(value) is str:
        _string(key, value, dataset)
    elif type(value) is bool:
        return
    elif type(value) in (int, float):
        if not (-2**63 <= value < 2**63) or not math.isfinite(value):
            raise UnsafeExportError("INVALID_TYPE")
        if abs(value) >= 1e10:
            raise UnsafeExportError("UNSAFE_NUMBER")
    elif value is None and (dataset or key == "last_error_code"):
        return
    elif dataset and isinstance(value, Mapping):
        for k, v in value.items():
            if type(k) is not str or k not in _STRUCTURED:
                raise UnsafeExportError("UNSAFE_KEY")
            _check(k, v, purpose, depth + 1)
    elif dataset and isinstance(value, (list, tuple)):
        if len(value) > 1024:
            raise UnsafeExportError("PAYLOAD_TOO_LARGE")
        for item in value:
            _check(key, item, purpose, depth + 1)
    else:
        raise UnsafeExportError("INVALID_TYPE")


def assert_safe_export(data: JsonObj, *, purpose: Projection) -> None:
    if purpose not in _KEYS or not isinstance(data, Mapping):
        raise UnsafeExportError("INVALID_TYPE")
    for k, v in data.items():
        if type(k) is not str or k not in _KEYS[purpose]:
            raise UnsafeExportError("UNSAFE_KEY")
        _check(k, v, purpose, 0)
    try:
        size = len(canonical_json(dict(data)))
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise UnsafeExportError("INVALID_TYPE") from None
    if size > (65536 if purpose == "dataset" else 16384):
        raise UnsafeExportError("PAYLOAD_TOO_LARGE")


def project_safe(data: JsonObj, *, purpose: Projection) -> dict[str, Any]:
    result = {}
    for key, value in data.items():
        try:
            assert_safe_export({key: value}, purpose=purpose)
        except UnsafeExportError:
            continue
        result[key] = value
    assert_safe_export(result, purpose=purpose)
    return json.loads(canonical_json(result))


def content_hash(data: JsonObj) -> str:
    assert_safe_export(data, purpose="dataset")
    return hashlib.sha256(canonical_json(data)).hexdigest()
