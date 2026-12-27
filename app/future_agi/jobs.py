"""SQLite control plane. Each transition is a single, short write transaction."""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .privacy import canonical_json
from .settings import get_settings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs(
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, request_id TEXT UNIQUE NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('queued','running','succeeded','failed','cancelled')),
 progress REAL NOT NULL DEFAULT 0.0, lease_until REAL, error_code TEXT, artifact_id TEXT,
 payload_json TEXT NOT NULL, result_json TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS queue_idx ON jobs(state,created_at);
CREATE TABLE IF NOT EXISTS artifacts(
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, sha256 TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
 review_status TEXT NOT NULL DEFAULT 'pending_review', path TEXT NOT NULL,
 metadata_json TEXT NOT NULL DEFAULT '{}', expires_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS quarantine_records(
 id TEXT PRIMARY KEY, source_table TEXT NOT NULL, internal_ref TEXT NOT NULL,
 reason_code TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sync_checkpoints(
 id TEXT PRIMARY KEY, target_key TEXT UNIQUE NOT NULL, dataset_id TEXT, remote_id TEXT,
 last_batch_seq INTEGER NOT NULL DEFAULT 0, pushed_hashes_json TEXT NOT NULL DEFAULT '[]',
 status TEXT NOT NULL, updated_at TEXT NOT NULL);
"""


class ConflictError(ValueError):
    pass


active_job = ContextVar("active_job", default=None)


def check_active():
    current = active_job.get()
    if current:
        store, key = current
        job = store.get_job(key)
        if not job or job["state"] != "running" or job["lease_until"] <= time.time():
            raise ConflictError("INACTIVE_JOB")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _one(db, sql, *args):
    row = db.execute(sql, args).fetchone()
    return dict(row) if row else None


class ControlJobStore:
    def __init__(self, control_db_path: Path | None = None):
        self.db_path = Path(control_db_path or get_settings().spool_dir / "fi_control.db").resolve()
        if self.db_path.name.lower() == "admin_analytics.db":
            raise ValueError("BUSINESS_DB_FORBIDDEN")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='chat_audit_logs'").fetchone():
                raise ValueError("BUSINESS_DB_FORBIDDEN")
            db.executescript(_SCHEMA)

    @contextmanager
    def _db(self, write=False):
        db = sqlite3.connect(self.db_path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def create_job(self, kind: str, request_id: str, payload: Mapping[str, Any]) -> dict:
        data = canonical_json(dict(payload)).decode()
        with self._db(True) as db:
            old = _one(db, "SELECT * FROM jobs WHERE request_id=?", request_id)
            if old:
                if (old["kind"], old["payload_json"]) != (kind, data):
                    raise ConflictError("REQUEST_ID_CONFLICT")
                return old
            key, now = uuid.uuid4().hex, utc_now()
            db.execute("""INSERT INTO jobs(id,kind,request_id,state,payload_json,created_at,updated_at)
                          VALUES(?,?,?,'queued',?,?,?)""", (key, kind, request_id, data, now, now))
            return _one(db, "SELECT * FROM jobs WHERE id=?", key)

    def get_job(self, job_id: str) -> dict | None:
        with self._db() as db:
            return _one(db, "SELECT * FROM jobs WHERE id=?", job_id)

    def acquire_job(self, worker_id: str, lease_sec: float = 60.0, *, job_id=None) -> dict | None:
        if not worker_id or not math.isfinite(lease_sec) or lease_sec <= 0:
            raise ValueError("INVALID_LEASE")
        with self._db(True) as db:
            job = _one(db, """SELECT id FROM jobs WHERE state='queued' AND (? IS NULL OR id=?)
                               ORDER BY created_at,rowid LIMIT 1""", job_id, job_id)
            if job:
                db.execute("UPDATE jobs SET state='running',lease_until=?,updated_at=? WHERE id=?",
                           (time.time() + lease_sec, utc_now(), job["id"]))
                return _one(db, "SELECT * FROM jobs WHERE id=?", job["id"])
            return None

    def heartbeat(self, job_id: str, progress: float, lease_sec: float = 60.0) -> bool:
        if not 0 <= progress <= 1 or not math.isfinite(lease_sec) or lease_sec <= 0:
            raise ValueError("INVALID_HEARTBEAT")
        with self._db(True) as db:
            now = time.time()
            return bool(db.execute("""UPDATE jobs SET progress=max(progress,?),lease_until=?,updated_at=?
                WHERE id=? AND state='running' AND lease_until>?""",
                (progress, now + lease_sec, utc_now(), job_id, now)).rowcount)

    def recover_expired_leases(self) -> int:
        # Never silently replay a possibly committed remote mutation.
        with self._db(True) as db:
            return db.execute("""UPDATE jobs SET state='failed',error_code='LEASE_EXPIRED',
                lease_until=NULL,updated_at=? WHERE state='running' AND lease_until<=?""",
                (utc_now(), time.time())).rowcount

    def cancel_job(self, job_id: str) -> dict:
        with self._db(True) as db:
            db.execute("""UPDATE jobs SET state='cancelled',lease_until=NULL,updated_at=?
                          WHERE id=? AND state IN ('queued','running')""", (utc_now(), job_id))
            job = _one(db, "SELECT * FROM jobs WHERE id=?", job_id)
            if not job:
                raise KeyError(job_id)
            if job["state"] != "cancelled":
                raise ConflictError("JOB_TERMINAL")
            return job

    def finish_job(self, job_id: str, result=None, *, error_code=None, artifact_id=None) -> dict:
        with self._db(True) as db:
            now = time.time()
            db.execute("""UPDATE jobs SET state=?,progress=CASE WHEN ? IS NULL THEN 1 ELSE progress END,
                result_json=?,error_code=?,artifact_id=?,lease_until=NULL,updated_at=?
                WHERE id=? AND state='running' AND lease_until>?""",
                ("failed" if error_code else "succeeded", error_code,
                 canonical_json(result or {}).decode(), error_code, artifact_id, utc_now(), job_id, now))
        self.recover_expired_leases()
        return self.get_job(job_id)

    def register_artifact(self, kind: str, path: Path, sha256: str, metadata=None, expires_at=None) -> dict:
        check_active()
        key, now = uuid.uuid4().hex, utc_now()
        with self._db(True) as db:
            db.execute("""INSERT INTO artifacts(id,kind,path,sha256,metadata_json,expires_at,created_at,
                          updated_at) VALUES(?,?,?,?,?,?,?,?)""",
                       (key, kind, str(Path(path).resolve()), sha256, canonical_json(metadata or {}).decode(),
                        expires_at, now, now))
            return _one(db, "SELECT * FROM artifacts WHERE id=?", key)

    def get_artifact(self, artifact_id: str) -> dict | None:
        with self._db() as db:
            row = _one(db, "SELECT * FROM artifacts WHERE id=?", artifact_id)
        if row and row["expires_at"]:
            expiry = datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00"))
            if (expiry if expiry.tzinfo else expiry.replace(tzinfo=timezone.utc)) <= datetime.now(timezone.utc):
                return None
        return row

    def purge_expired_artifacts(self) -> int:
        now = datetime.now(timezone.utc)
        jobs_root = (self.db_path.parent / "jobs").resolve()
        removed = 0
        with self._db(True) as db:
            rows = db.execute("SELECT id, path, expires_at FROM artifacts WHERE expires_at IS NOT NULL").fetchall()
            expired_ids = []
            for row in rows:
                try:
                    expiry = datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00"))
                except ValueError:
                    continue
                if (expiry if expiry.tzinfo else expiry.replace(tzinfo=timezone.utc)) <= now:
                    expired_ids.append(row["id"])
                    try:
                        p = Path(row["path"]).resolve()
                        if jobs_root in p.parents:
                            p.unlink(missing_ok=True)
                    except OSError:
                        pass
            for aid in expired_ids:
                db.execute("DELETE FROM artifacts WHERE id=?", (aid,))
                removed += 1
        return removed

    def require_verified(self, artifact_id: str, expected_revision: int) -> dict:
        row = self.get_artifact(artifact_id)
        if not row or row["kind"] != "dataset":
            raise KeyError(artifact_id)
        if row["review_status"] != "verified" or row["revision"] != expected_revision:
            raise ConflictError("DATASET_NOT_VERIFIED_OR_STALE")
        return row

    def review_artifact(self, artifact_id: str, decision: str, expected_revision: int) -> dict:
        if decision not in {"verified", "rejected"}:
            raise ValueError("INVALID_DECISION")
        if not self.get_artifact(artifact_id):
            raise KeyError(artifact_id)
        with self._db(True) as db:
            if not db.execute("""UPDATE artifacts SET review_status=?,revision=revision+1,updated_at=?
                              WHERE id=? AND revision=?""",
                              (decision, utc_now(), artifact_id, expected_revision)).rowcount:
                raise ConflictError("REVISION_CONFLICT")
            return _one(db, "SELECT * FROM artifacts WHERE id=?", artifact_id)

    def quarantine(self, source_table: str, internal_ref: str, reason_code: str) -> None:
        if not re.fullmatch("[A-Z_]{1,64}", reason_code):
            reason_code = "UNSAFE_RECORD"
        digest = hashlib.sha256(f"{source_table}:{internal_ref}".encode()).hexdigest()
        with self._db(True) as db:
            db.execute("INSERT INTO quarantine_records VALUES(?,?,?,?,?)",
                       (uuid.uuid4().hex, source_table, digest, reason_code, utc_now()))

    def get_checkpoint(self, target_key: str) -> dict | None:
        with self._db() as db:
            return _one(db, "SELECT * FROM sync_checkpoints WHERE target_key=?", target_key)

    def save_checkpoint(self, target_key, dataset_id, remote_id, seq, hashes, status, *, previous=None):
        with self._db(True) as db:
            old = _one(db, "SELECT * FROM sync_checkpoints WHERE target_key=?", target_key)
            if old != previous:
                raise ConflictError("SYNC_CONFLICT")
            db.execute("""INSERT OR REPLACE INTO sync_checkpoints VALUES(?,?,?,?,?,?,?,?)""",
                       ((old or {}).get("id") or uuid.uuid4().hex, target_key, dataset_id, remote_id,
                        seq, json.dumps(sorted(hashes)), status, utc_now()))
            return _one(db, "SELECT * FROM sync_checkpoints WHERE target_key=?", target_key)
