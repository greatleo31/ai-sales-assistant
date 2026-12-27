"""Private append-only trace files and acknowledged-prefix replay."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import fields
from pathlib import Path

from .contracts import SpanRecord, TurnTrace, UnsafeExportError
from .otlp_json import MAX_TURN, send_batch, trace_endpoint, validate_trace
from .privacy import canonical_json
from .settings import FutureAGISettings

_FILE_LIMIT = 8 * 1024**2
_LOCK = threading.Lock()


@contextmanager
def _writer_lock(directory: Path):
    # Quotas apply across workers, including during rotation. Never lock a trace
    # file itself because a closed file may be removed by the next worker.
    with _LOCK:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (directory / ".rotation.lock").open("a+b") as lock:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX)
            yield


def _replace(path: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        name = Path(temp.name)
        try:
            temp.write(data)
            temp.flush()
            os.fsync(temp.fileno())
            temp.close()
            os.replace(name, path)
        finally:
            temp.close()
            name.unlink(missing_ok=True)


def write_spool(turns: list[TurnTrace], settings: FutureAGISettings) -> str | None:
    try:
        rows = [validate_trace(turn) + b"\n" for turn in turns]
        if not rows:
            return None
        limit = min(_FILE_LIMIT, settings.spool_max_bytes)
        if sum(map(len, rows)) > limit:
            return "SPOOL_WRITE_ERROR"
        directory = Path(settings.spool_dir)
        with _writer_lock(directory):
            cutoff = time.time() - settings.retention_hours * 3600
            prefix = f"traces-pid{os.getpid()}-"
            files = []
            for p in directory.glob("traces-pid*-*.jsonl"):
                if p.is_symlink() or not p.is_file():
                    continue
                if p.stat().st_mtime < cutoff:
                    p.unlink(missing_ok=True)
                else:
                    files.append(p)
            files.sort(key=lambda p: p.stat().st_mtime_ns)
            own = [p for p in files if p.name.startswith(prefix)]
            payload = b"".join(rows)
            if own and own[-1].stat().st_size + len(payload) <= limit:
                target = own[-1]
                with target.open("ab") as output:
                    output.write(payload)
            else:
                seq = max((int(p.stem[len(prefix):]) for p in own), default=0) + 1
                target = directory / f"{prefix}{seq:04d}.jsonl"
                _replace(target, payload)
                files.append(target)
            size = sum(p.stat().st_size for p in files)
            for p in list(files):
                if len(files) <= 4 and size <= settings.spool_max_bytes:
                    break
                if p != target:
                    size -= p.stat().st_size
                    p.unlink(missing_ok=True)
                    files.remove(p)
        return None
    except Exception:
        return "SPOOL_WRITE_ERROR"


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise UnsafeExportError("DUPLICATE_KEY")
    return result


def _read(path: Path) -> list[TurnTrace]:
    turns = []
    try:
        with path.open("rb") as source:
            if os.fstat(source.fileno()).st_size > _FILE_LIMIT:
                raise UnsafeExportError("PAYLOAD_TOO_LARGE")
            for line in source:
                if len(line) > MAX_TURN + 1:
                    raise UnsafeExportError("PAYLOAD_TOO_LARGE")
                obj = json.loads(line, object_pairs_hook=_unique)
                if not isinstance(obj, dict) or set(obj) != {f.name for f in fields(TurnTrace)}:
                    raise UnsafeExportError("INVALID_TRACE")
                if not isinstance(obj["spans"], list):
                    raise UnsafeExportError("INVALID_TRACE")
                obj["spans"] = tuple(SpanRecord(**s) for s in obj["spans"])
                turn = TurnTrace(**obj)
                validate_trace(turn)
                turns.append(turn)
        if not turns:
            raise UnsafeExportError("EMPTY_SPOOL")
    except UnsafeExportError:
        raise
    except (TypeError, ValueError, KeyError, OverflowError, RecursionError):
        raise UnsafeExportError("INVALID_SPOOL") from None
    return turns


def validate_spool_file(path: Path | str) -> int:
    return len(_read(Path(path)))


def replay_spool_file(path: Path | str, *, traces_url: str, api_key: str, secret_key: str,
                      project_name: str, timeout_sec: float,
                      checkpoint_path: Path | str | None = None) -> int:
    source = Path(path)
    checkpoint = Path(checkpoint_path) if checkpoint_path else Path(str(source) + ".checkpoint")
    if checkpoint.resolve() == source.resolve():
        raise UnsafeExportError("INVALID_CHECKPOINT")
    # Preflight all rows before sending anything, including a possibly corrupted tail.
    turns = _read(source)
    digest = hashlib.sha256(canonical_json({"url": trace_endpoint(traces_url), "project": project_name}))
    offset = seq = 0
    if checkpoint.exists():
        state = json.loads(checkpoint.read_bytes())
        offset, seq = state["confirmed"], state["batch_seq"]
        if type(offset) is not int or type(seq) is not int or not 0 <= offset <= len(turns):
            raise UnsafeExportError("INVALID_CHECKPOINT")
        for turn in turns[:offset]:
            digest.update(validate_trace(turn))
        if state["prefix_hash"] != digest.hexdigest():
            raise UnsafeExportError("INVALID_CHECKPOINT")
    sent = 0
    while offset < len(turns):
        batch = turns[offset:offset + 32]
        code = send_batch(batch, traces_url=traces_url, api_key=api_key, secret_key=secret_key,
                          project_name=project_name, timeout_sec=timeout_sec)
        if code and code != "PARTIAL_SUCCESS":
            raise RuntimeError(code)
        for turn in batch:
            digest.update(validate_trace(turn))
        seq += 1
        offset += len(batch)
        sent += len(batch)
        _replace(checkpoint, canonical_json({"confirmed": offset, "batch_seq": seq,
                                            "prefix_hash": digest.hexdigest()}))
    return sent
