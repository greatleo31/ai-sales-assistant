"""Optional platform adapter. Verify the local bytes before opening an SDK client."""
from __future__ import annotations

import hashlib
import json
import re
from contextlib import contextmanager
from typing import Any

from .flywheel import read_dataset
from .jobs import ControlJobStore, ConflictError, check_active
from .privacy import assert_safe_export, canonical_json
from .settings import FutureAGISettings, get_settings, is_allowed_endpoint

_COLUMNS = ("case_id", "scenario", "input", "expected", "reference", "policy_version", "content_hash")
_UNAVAILABLE = {"status": "capability_unavailable", "reason_code": "PLATFORM_SDK_UNAVAILABLE"}


def configured(settings):
    return (settings.push_enabled is True and is_allowed_endpoint(settings.base_url, has_credentials=True)
            and bool(settings.api_key.strip() and settings.secret_key.strip()))


@contextmanager
def _client(settings):
    if not configured(settings):
        raise PermissionError("PLATFORM_DISABLED_OR_UNCONFIGURED")
    try:
        from fi import Client
    except ImportError:
        yield None
        return
    client = Client(api_key=settings.api_key, secret_key=settings.secret_key,
                    base_url=settings.base_url, timeout=settings.timeout_sec, max_retries=0)
    try:
        yield client
    finally:
        if hasattr(client, "close"):
            client.close()


def _field(obj, name, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def _remote_hashes(datasets, remote_id):
    result, page = set(), 0
    while True:
        data = datasets.get(remote_id, current_page_index=page, page_size=100)
        columns = _field(data, "column_config") or []
        key = next((_field(c, "id") for c in columns if _field(c, "name") == "content_hash"), "content_hash")
        meta = _field(data, "metadata")
        for row in _field(data, "table") or []:
            if hasattr(row, "model_dump"):
                row = row.model_dump()
            value = _field(row, key, _field(row, "content_hash"))
            value = _field(value, "value", value)
            if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
                raise ConflictError("REMOTE_STATE_UNCERTAIN")
            result.add(value)
        if not _field(meta, "has_more"):
            if len(result) != _field(meta, "total_rows"):
                raise ConflictError("REMOTE_STATE_UNCERTAIN")
            return result
        page += 1
        if page > 1000:
            raise ConflictError("REMOTE_STATE_UNCERTAIN")


def _cells(row):
    assert_safe_export(row, purpose="dataset")
    values = (row["case_id"], row["scenario"], canonical_json(row["turns"]).decode(),
              canonical_json(row["expected_spec"]).decode(), row["reference"] or "",
              row["policy_version"], row["content_hash"])
    return {"cells": [{"column_name": k, "value": v} for k, v in zip(_COLUMNS, values)]}


def _target(settings, artifact):
    return hashlib.sha256(canonical_json({"url": settings.base_url, "artifact": artifact["id"],
                                          "digest": artifact["sha256"]})).hexdigest()


def push_verified(artifact_id: str, expected_revision: int, *, job_store: ControlJobStore,
                  settings: FutureAGISettings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    if settings.push_enabled is not True:
        raise PermissionError("PUSH_DISABLED")
    artifact = job_store.require_verified(artifact_id, expected_revision)
    if not configured(settings):
        raise PermissionError("PLATFORM_UNCONFIGURED")
    rows = read_dataset(artifact)
    pending = {row["content_hash"]: _cells(row) for row in rows}
    if not rows or len(pending) != len(rows):
        raise ConflictError("EMPTY_OR_DUPLICATE_DATASET")
    target = _target(settings, artifact)
    previous = job_store.get_checkpoint(target)
    remote = (previous or {}).get("remote_id")
    seq = (previous or {}).get("last_batch_seq", 0)
    sent = set(json.loads((previous or {}).get("pushed_hashes_json", "[]")))

    def save(status):
        nonlocal previous
        previous = job_store.save_checkpoint(target, artifact_id, remote, seq, sent, status, previous=previous)

    with _client(settings) as client:
        if client is None:
            return dict(_UNAVAILABLE)
        datasets = client.datasets
        name = "huigou-" + target[:24]
        if not previous:
            check_active()
            save("creating")
            try:
                remote = _field(datasets.create(new_dataset_name=name), "dataset_id")
            except Exception:
                matches = [d for d in datasets.list_names().datasets if d.name == name]
                if len(matches) != 1:
                    raise ConflictError("REMOTE_STATE_UNCERTAIN") from None
                remote = matches[0].dataset_id
            if not remote:
                raise ConflictError("REMOTE_STATE_UNCERTAIN")
            save("columns")
        if not remote:
            raise ConflictError("REMOTE_STATE_UNCERTAIN")
        if previous["status"] == "columns":
            existing = _field(datasets.get(remote, column_config_only=True), "column_config") or []
            names = {_field(c, "name") for c in existing}
            for column in _COLUMNS:
                if column not in names:
                    check_active()
                    datasets.columns.add_static(remote, new_column_name=column, column_type="text")
            save("ready")
        else:
            found = _remote_hashes(datasets, remote)
            if not sent <= found <= pending.keys():
                raise ConflictError("REMOTE_STATE_CHANGED")
            if previous["status"] == "sending":
                batch = [k for k in pending if k not in sent][:settings.batch_size]
                if not set(batch) <= found:
                    raise ConflictError("REMOTE_STATE_UNCERTAIN")
                seq += 1
            sent = found
        remaining = [k for k in pending if k not in sent]
        for index in range(0, len(remaining), settings.batch_size):
            check_active()
            job_store.require_verified(artifact_id, expected_revision)
            batch = remaining[index:index + settings.batch_size]
            save("sending")
            try:
                datasets.rows.add(remote, rows=[pending[k] for k in batch])
            except Exception:
                # Lost acknowledgements are safe only if the entire batch is visible.
                if not set(batch) <= _remote_hashes(datasets, remote):
                    raise ConflictError("REMOTE_STATE_UNCERTAIN") from None
            sent.update(batch)
            seq += 1
            save("ready")
        if _remote_hashes(datasets, remote) != pending.keys():
            raise ConflictError("REMOTE_STATE_UNCERTAIN")
        save("succeeded")
        return {"status": "succeeded", "remote_id": remote, "count": len(sent)}


def create_remote_experiment(artifact_id: str, expected_revision: int, *, job_store: ControlJobStore,
                             name: str, prompt_config: list[dict], user_eval_metrics: list[dict],
                             settings: FutureAGISettings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    artifact = job_store.require_verified(artifact_id, expected_revision)
    read_dataset(artifact)
    with _client(settings) as client:
        if client is None:
            return dict(_UNAVAILABLE)
        check = job_store.get_checkpoint(_target(settings, artifact))
        if not check or check["status"] != "succeeded":
            raise ConflictError("DATASET_NOT_SYNCED")
        result = client.experiments.create(name=name, dataset_id=check["remote_id"],
                                           prompt_config=prompt_config, user_eval_metrics=user_eval_metrics)
        match = re.search(r"experiment_id=([0-9a-fA-F-]{36})\b", str(result))
        if not match:
            raise ConflictError("REMOTE_STATE_UNCERTAIN")
        return {"status": "submitted", "kind": "remote_prompt", "remote_experiment_id": match[1]}
