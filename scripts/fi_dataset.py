"""Offline export and review CLI. Paths here are local operator arguments only."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.future_agi.flywheel import SOURCES, export_dataset, read_dataset
from app.future_agi.jobs import ControlJobStore
from app.future_agi.privacy import assert_safe_export


def synthetic_db(path: Path):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE chat_audit_logs(message_id TEXT PRIMARY KEY, primary_intent TEXT,
                sub_category TEXT, constraint_status TEXT, top_skus_json TEXT, ui_cards_json TEXT,
                user_query TEXT, ai_response TEXT, client_ip TEXT, trace_id TEXT, tenant_id TEXT,
                prefix_cache_aligned INTEGER DEFAULT 1, ttft_ms REAL DEFAULT 2, total_rtt_ms REAL DEFAULT 8);
            CREATE TABLE message_feedbacks(message_id TEXT,rating TEXT,comment TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE hallucination_audit_logs(message_id TEXT,passed INTEGER,patch_action TEXT,
                violations_json TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE handoff_tickets(message_id TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            INSERT INTO message_feedbacks(message_id,rating,comment) VALUES
                ('a','dislike','PRIVATE_COMMENT'),('a','dislike','duplicate'),
                ('c','dislike','trap'),('b','like','like');
            INSERT INTO hallucination_audit_logs(message_id,passed,patch_action,violations_json)
                VALUES('b',0,'replace','[{"violation_type":"invalid_status_code"}]'),
                      ('a',0,'none','[{"details":[{"email":"trap@example.com"}]}]'),
                      ('a',1,'none','[]');
            INSERT INTO handoff_tickets(message_id) VALUES('a');
        """)
        for key, intent, cards in (
            ("a", "product_recommend", {"product_cards": [{"sku_id": "SKU-3C-001"}]}),
            ("b", "order_query", {"order_card": {"order_id": "ORD-20261130-007"}}),
            ("c", "product_recommend", {"cards": [{"details": {"extra": "13800138000"}}]}),
        ):
            db.execute("INSERT INTO chat_audit_logs VALUES(?,?,?,?,?,?,?,?,?,?,?,1,2,8)",
                       (key, intent, "gan_charger", "satisfied", '["SKU-3C-001","SKU-PRIVATE"]',
                        json.dumps(cards), "PRIVATE_QUERY", "PRIVATE_RESPONSE", "10.0.0.1",
                        key * 32, "platform_huigou"))


def selftest():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        path = root / "admin_analytics.db"
        synthetic_db(path)
        before = path.read_bytes(), path.stat().st_mtime_ns
        store = ControlJobStore(root / "fi_control.db")
        out = root / "out"
        result = export_dataset({}, analytics_db_path=path, output_dir=out, job_store=store)
        assert before == (path.read_bytes(), path.stat().st_mtime_ns)
        assert result["row_count"] == 3 and result["quarantined_count"] == 2
        assert result["deduped_count"] == 1 and sum(result["splits"].values()) == 3
        rows = read_dataset(store.get_artifact(result["artifact_id"]))
        assert rows == json.loads((out / "dataset.json").read_bytes())
        assert result["sha256"] == hashlib.sha256((out / "dataset.jsonl").read_bytes()).hexdigest()
        assert any(r["turns"][0].get("order_id") == "SYN-ORD-001" for r in rows)
        assert {row["source"] for row in rows} == {"dislikes", "hallucinations", "handoffs"}
        for row in rows:
            assert_safe_export(row, purpose="dataset")
            assert row["review_status"] == "pending_review"
        with closing(sqlite3.connect(store.db_path)) as db:
            refs = db.execute("SELECT internal_ref,reason_code FROM quarantine_records").fetchall()
            assert len(refs) == 2 and all(len(ref) == 64 for ref, _ in refs)
        for file in [*out.iterdir(), store.db_path]:
            assert all(token not in file.read_bytes() for token in
                       (b"PRIVATE", b"13800138000", b"trap@", b"ORD-20261130", b"10.0.0.1"))
        return {"status": "ok", "rows": len(rows), "quarantined": len(refs)}


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("selftest")
    for name in ("offline", "synthetic", "strict-pii"):
        check.add_argument("--" + name, action="store_true")
    export = commands.add_parser("export")
    export.add_argument("--analytics-db", type=Path, required=True)
    export.add_argument("--output-dir", type=Path, required=True)
    export.add_argument("--sources", nargs="+", choices=list(SOURCES), default=list(SOURCES)[:3])
    export.add_argument("--sim-failures", type=Path)
    export.add_argument("--since")
    export.add_argument("--until")
    export.add_argument("--limit", type=int, default=1000)
    review = commands.add_parser("review")
    review.add_argument("--artifact-id", required=True)
    review.add_argument("--decision", required=True, choices=("verified", "rejected"))
    review.add_argument("--expected-revision", type=int, required=True)
    for cmd in (export, review):
        cmd.add_argument("--control-db", type=Path)
    args = parser.parse_args()
    if args.command == "selftest":
        return selftest()
    store = ControlJobStore(args.control_db)
    if args.command == "export":
        spec = {key: vars(args)[key] for key in ("sources", "since", "until", "limit")}
        return export_dataset(spec, analytics_db_path=args.analytics_db, output_dir=args.output_dir,
                              job_store=store, sim_failures_path=args.sim_failures)
    artifact = store.get_artifact(args.artifact_id)
    if not artifact or artifact["kind"] != "dataset":
        parser.error("dataset unavailable")
    if args.decision == "verified":
        read_dataset(artifact)
    row = store.review_artifact(args.artifact_id, args.decision, args.expected_revision)
    return {k: row[k] for k in ("id", "revision", "review_status")}


if __name__ == "__main__":
    print(json.dumps(main()))
