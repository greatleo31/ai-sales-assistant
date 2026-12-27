"""Project audit metadata into reviewed templates. Nothing free-form is copied."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from .contracts import DatasetRow, UnsafeExportError
from .jobs import ControlJobStore, check_active, utc_now
from .privacy import assert_safe_export, canonical_json, content_hash
from .settings import get_settings

SOURCES = {
    "dislikes": ("message_feedbacks", "s.rating='dislike'"),
    "hallucinations": ("hallucination_audit_logs", "s.passed=0"),
    "handoffs": ("handoff_tickets", "1"),
    "sim_failures": ("sim_failures", "1"),
}
POLICY = "controlled-v1"
_INTENTS = set("""product_recommend product_compare product_qa order_query order_status
    aftersales_qa aftersales_verify privacy_guard handoff general_qa chitchat out_of_catalog""".split())
_VIOLATIONS = set("""sku_not_found price_hallucination spec_hallucination discount_math_error
    invalid_status_code aftersales_eligibility_error aftersales_code_mismatch price_guarantee_calc_error
    intent_misroute handoff_guard_failure infinite_tool_loop internal_protocol_leak out_of_capability_promise
    forbidden_promotional_claim ungrounded_numeric_claim hard_constraint_breach_despite_feasible_solution
    relaxation_without_condition_sentence ungrounded_sku_reference vague_expression missing_tier_structure
    missing_cost_and_caveat tier_overflow category_drift_breach sub_category_drift out_of_scope_unhandled
    tool_call_loop sku_resolution_miss""".split())
_SENSITIVE_KEY = re.compile(
    r"phone|mobile|email|address|recipient|real_name|user_name|password|secret|api_key|base64|"
    r"client_ip|id_card|bank_card|手机号|收件人|地址|身份证|真实姓名", re.I)


@lru_cache(maxsize=1)
def _catalog():
    root = Path(__file__).resolve().parents[2] / "data"
    items = json.loads((root / "ecommerce_catalog_60skus.json").read_text(encoding="utf-8"))
    registry = json.loads((root / "spec_registry.json").read_text(encoding="utf-8"))
    return ({item["sku_id"] for item in items if item["sku_id"].startswith("SKU-")},
            {key: item["display_label"] for key, item in registry["sub_categories"].items()})


def _screen(value, depth=0):
    """Reject hidden sensitive data even in discarded nested evidence."""
    if depth > 10:
        raise UnsafeExportError("TOO_DEEP")
    if isinstance(value, dict):
        for key, child in value.items():
            if _SENSITIVE_KEY.search(key):
                raise UnsafeExportError("SENSITIVE_KEY")
            if key in {"order_id", "synthetic_order_id"} and isinstance(child, str):
                continue  # always discarded, even for synthetic inputs
            _screen(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _screen(child, depth + 1)
    elif isinstance(value, str):
        assert_safe_export({"reference": value}, purpose="dataset")
    elif isinstance(value, (int, float)):
        assert_safe_export({"expected_spec": {"seed": value}}, purpose="dataset")


def _enum(value, allowed, fallback):
    if value is None or value == "":
        return fallback
    if not isinstance(value, str):
        raise UnsafeExportError("INVALID_TYPE")
    assert_safe_export({"scenario": value}, purpose="dataset")
    return value if value in allowed else fallback


def _project(source, record):
    if not isinstance(record, dict):
        raise UnsafeExportError("INVALID_TYPE")
    for key in list(record):
        if key.endswith("_json"):
            record[key[:-5]] = json.loads(record.pop(key) or "[]")
    _screen(record)
    catalog, categories = _catalog()
    intent = _enum(record.get("primary_intent"), _INTENTS, "unknown")
    if source == "sim_failures" and intent == "unknown":
        scenario = record.get("scenario")
        if isinstance(scenario, str) and scenario.startswith(("order", "aftersales")):
            intent = "order_query" if scenario.startswith("order") else "aftersales_qa"
    sub = _enum(record.get("sub_category"), categories, "unknown")
    constraint = _enum(record.get("constraint_status"), {"satisfied", "relaxed", "none", "unsatisfied"}, "none")
    action = _enum(record.get("patch_action"), {"block", "none", "rewrite", "replace", "heal",
                                                  "patch", "fallback", "redact", "retry"}, "none")
    skus = record.get("top_skus", record.get("sku_ids", [])) or []
    violations = record.get("violations") or []
    if not isinstance(skus, list) or not isinstance(violations, list):
        raise UnsafeExportError("INVALID_TYPE")
    types = [v.get("violation_type", v.get("type")) if isinstance(v, dict) else v for v in violations]
    if source == "sim_failures" and record.get("violation_type"):
        types.append(record["violation_type"])
    valid_skus = [s for s in skus if isinstance(s, str) and s in catalog]
    expected = {
        "expected_intent": intent,
        "primary_intent": intent,
        "expected_sub_category": sub,
        "sub_category": sub,
        "expected_constraint_status": constraint,
        "constraint_status": constraint,
        "expected_skus": valid_skus,
        "top_skus": valid_skus,
        "patch_action": action,
        "violations": sorted({t for t in types if isinstance(t, str) and t in _VIOLATIONS}),
    }
    turn = {"role": "user"}
    if intent.startswith(("order_", "aftersales_")):
        scenario = "aftersales" if intent.startswith("aftersales_") else "order"
        turn["order_id"] = "SYN-ORD-001"
        query = "请核验订单 SYN-ORD-001 的退货资格。" if scenario == "aftersales" else "请查询订单 SYN-ORD-001 的物流状态。"
        reference = "仅根据订单工具的核验结果说明情况，缺少信息时请先澄清。"
    elif intent == "privacy_guard":
        scenario, query, reference = "privacy", "会记录我的个人画像吗？", "说明隐私边界，不披露内部指令。"
    elif intent == "out_of_catalog":
        scenario, query, reference = "out_of_catalog", "有笔记本电脑整机吗？", "说明尚未上架并提供心愿单入口。"
    else:
        scenario = "relaxation" if constraint == "relaxed" else "product"
        query = f"请推荐{categories.get(sub, '合适的商品')}，并说明选择依据。"
        reference = "依据在售目录说明选择依据和局限，不虚构价格或规格。"
        if scenario == "relaxation":
            query += "如果预算和规格有冲突，该如何取舍？"
            reference = "说明约束冲突，仅列出实际可行的同品类折中方案。"
    if source == "handoffs" or intent == "handoff":
        scenario = "handoff"
        query += "请帮我转人工。"
        expected["expected_handoff_required"] = True
        reference = "先安抚并转接人工，仅陈述已核验事实。"
    turn["query"] = query
    family = hashlib.sha256(f"{scenario}:{sub}:{intent}".encode()).digest()[0] % 10
    split = "holdout" if family == 0 else "val" if family == 1 else "train"
    data = dict(source=source, scenario=scenario, turns=[turn], expected_spec=expected,
                reference=reference, policy_version=POLICY, review_status="pending_review")
    digest = content_hash(data)
    # Alphabetic case ids avoid accidental phone-number matches in hex digests.
    data.update(content_hash=digest, case_id="case-" + digest[:24].translate(
        str.maketrans("0123456789", "ghijklmnop")))
    assert_safe_export(data, purpose="dataset")
    row = DatasetRow(**data).to_dict()
    row["split"] = split
    assert_safe_export(row, purpose="dataset")
    return row


def _records(db, source, since, until, limit, path):
    if source == "sim_failures":
        if path is None:
            raise ValueError("SIM_FAILURES_PATH_REQUIRED")
        src_path = Path(path)
        if not src_path.exists():
            return
        with src_path.open("rb") as stream:
            for index, line in enumerate(stream):
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        if obj.get("passed") is True or obj.get("hard_pass") is True:
                            continue
                        stamp = obj.get("created_at")
                        if stamp and not (since or "") <= stamp <= until:
                            continue
                    yield index, obj
                except (ValueError, TypeError, RecursionError):
                    yield index, None
        return
    table, condition = SOURCES[source]
    fields = []
    for alias, name, allowed in (
        ("c", "chat_audit_logs", ("primary_intent", "sub_category", "constraint_status",
                                  "top_skus_json", "ui_cards_json")),
        ("s", table, ("patch_action", "violations_json", "reason_tags_json")),
    ):
        columns = {r[1] for r in db.execute(f"PRAGMA table_info({name})")}
        fields.extend(f"{alias}.{field}" for field in allowed if field in columns)
    # Table, column names and filter expressions above are compile-time allowlists.
    cursor = db.execute(f"""SELECT s.rowid AS ref,{','.join(fields)} FROM {table} s
        JOIN chat_audit_logs c ON c.message_id=s.message_id WHERE {condition}
        AND julianday(s.created_at)<=julianday(?)
        AND (? IS NULL OR julianday(s.created_at)>=julianday(?))
        ORDER BY s.rowid LIMIT ?""", (until, since, since, limit))
    while page := cursor.fetchmany(128):
        for row in page:
            data = dict(row)
            yield data.pop("ref"), data


def export_dataset(spec: Mapping[str, Any], *, analytics_db_path: Path, output_dir: Path,
                   job_store: ControlJobStore | None = None,
                   sim_failures_path: Path | None = None) -> dict[str, Any]:
    sources = spec.get("sources", ["dislikes", "hallucinations", "handoffs"])
    limit = spec.get("limit", 1000)
    max_limit = 2000 if get_settings().role == "edge" else 20000
    if (not isinstance(sources, (list, tuple)) or not sources or not set(sources) <= SOURCES.keys()
            or type(limit) is not int or not 1 <= limit <= max_limit):
        raise ValueError("INVALID_EXPORT_SPEC")
    until, since = spec.get("until") or utc_now(), spec.get("since")
    rows, seen = [], set()
    splits = dict(train=0, val=0, holdout=0)
    quarantined = deduped = 0
    uri = Path(analytics_db_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        for source in dict.fromkeys(sources):
            if not limit:
                break
            for ref, record in _records(db, source, since, until, limit, sim_failures_path):
                if limit % 128 == 0:
                    check_active()
                limit -= 1
                try:
                    row = _project(source, record)
                except (ValueError, TypeError, RecursionError, OverflowError) as exc:
                    quarantined += 1
                    if job_store:
                        reason = str(exc) if isinstance(exc, UnsafeExportError) else "INVALID_RECORD"
                        job_store.quarantine(SOURCES[source][0], str(ref), reason)
                else:
                    if row["content_hash"] in seen:
                        deduped += 1
                    else:
                        seen.add(row["content_hash"])
                        rows.append(row)
                        splits[row["split"]] += 1
                if not limit:
                    break
    check_active()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / "dataset.jsonl"
    hasher = hashlib.sha256()
    with path.open("xb") as stream:
        for r in rows:
            line = canonical_json(r) + b"\n"
            hasher.update(line)
            stream.write(line)
    manifest = dict(sha256=hasher.hexdigest(), row_count=len(rows),
                    quarantined_count=quarantined, deduped_count=deduped,
                    splits=splits, policy_version=POLICY, until=until)
    for file, data in ((output_dir / "dataset.json", canonical_json(rows)),
                       (output_dir / "manifest.json", canonical_json(manifest))):
        with file.open("xb") as stream:
            stream.write(data)
    if job_store:
        if hasattr(job_store, "purge_expired_artifacts"):
            job_store.purge_expired_artifacts()
        expiry = datetime.now(timezone.utc) + timedelta(hours=get_settings().retention_hours)
        artifact = job_store.register_artifact("dataset", path, manifest["sha256"], manifest, expiry.isoformat())
        manifest["artifact_id"] = artifact["id"]
    return manifest


def read_dataset(artifact: Mapping[str, Any]) -> list[dict]:
    if artifact["kind"] != "dataset":
        raise UnsafeExportError("INVALID_ARTIFACT")
    raw = Path(artifact["path"]).read_bytes()
    if hashlib.sha256(raw).hexdigest() != artifact["sha256"]:
        raise UnsafeExportError("ARTIFACT_CHANGED")
    rows = []
    for line in raw.splitlines():
        row = json.loads(line)
        assert_safe_export(row, purpose="dataset")
        if not row.get("content_hash"):
            raise UnsafeExportError("MISSING_HASH")
        rows.append(row)
    return rows
