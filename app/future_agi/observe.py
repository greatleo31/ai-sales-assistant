"""Explicit turn ownership across SSE yields. Only the writer performs I/O."""
from __future__ import annotations

import asyncio
import random
import secrets
import threading
import time
from collections import deque
from typing import Any

from .contracts import Attrs, Backend, Outcome, Scalar, SpanKind, SpanRecord, TurnTrace
from .otel_adapter import Adapter, detect_capabilities
from .otlp_json import send_batch, validate_trace
from .privacy import project_safe
from .settings import FutureAGISettings, get_settings, is_allowed_endpoint
from .spool import write_spool


def _new_id(bits: int) -> str:
    return f"{secrets.randbits(bits) or 1:0{bits // 4}x}"


class SpanHandle:
    span_id: str

    def __init__(self, turn: TurnHandle, name: str, kind: SpanKind,
                 parent_id: str | None, attrs: Attrs | None = None):
        self._turn = turn
        self._name, self._kind, self._parent = name, kind, parent_id
        self.span_id = _new_id(64) if turn.backend != "noop" else ""
        self._started = time.time_ns()
        self._attrs: dict[str, Scalar] = {}
        self._record: SpanRecord | None = None
        if attrs:
            self.set_attributes(attrs)

    def set_attributes(self, attrs: Attrs) -> None:
        if self._record or not self.span_id:
            return
        try:
            safe = project_safe(attrs, purpose="span")
            self._attrs.update(safe)
            if safe.get("huigou.guard.healed") is True or safe.get("huigou.guard.blocked") is True:
                self._turn._promote = True
        except Exception:
            self._turn._invalid = True

    def end(self, outcome: Outcome = "ok") -> None:
        if self._record or not self.span_id:
            return
        try:
            self._record = SpanRecord(
                self._turn.trace_id, self.span_id, self._parent, self._name, self._kind,
                self._started, max(time.time_ns(), self._started), outcome, self._attrs,
            )
        except Exception:
            self._turn._invalid = True


class TurnHandle:
    trace_id: str
    root_span_id: str
    sampled: bool
    backend: Backend

    def __init__(self, observer: Observer, attrs: Attrs | None = None, *, disabled: bool = False):
        self._observer = observer
        self.backend = "noop" if disabled else observer.backend
        self.trace_id = _new_id(128) if self.backend != "noop" else ""
        self.sampled = bool(self.trace_id and random.random() < observer.settings.sample_rate)
        self._finished = self._invalid = self._promote = False
        self._root = SpanHandle(self, "agent.chat_turn", "AGENT", None, attrs)
        self.root_span_id = self._root.span_id
        self._spans = [self._root]

    def start_child(self, name: str, kind: SpanKind, *, parent: SpanHandle | None = None,
                    attrs: Attrs | None = None) -> SpanHandle:
        if not self.trace_id or self._finished:
            return self._root
        try:
            if len(self._spans) >= 80 or (parent is not None and parent._turn is not self):
                self._invalid = True
            else:
                child = SpanHandle(self, name, kind, (parent or self._root).span_id, attrs)
                self._spans.append(child)
                return child
        except Exception:
            self._invalid = True
        return self._root

    def set_attributes(self, attrs: Attrs) -> None:
        self._root.set_attributes(attrs)

    def telemetry(self) -> dict[str, Scalar]:
        if not self.trace_id:
            return {}
        return {
            "trace_id": self.trace_id,
            "trace_sampled": self.sampled or self._promote,
            "trace_backend": self.backend,
        }

    def finish(self, outcome: Outcome = "ok") -> None:
        if self._finished or not self.trace_id:
            return
        self._finished = True
        try:
            self.sampled = self.sampled or self._promote or outcome in ("blocked", "error", "cancelled")
            for span in reversed(self._spans):
                span.end(outcome)
            if not self.sampled:
                return
            root = self._root._record
            if not root or self._invalid:
                raise ValueError("INVALID_TURN")
            turn = TurnTrace(self.trace_id, self.root_span_id, True, self.backend,
                             root.start_ns, root.end_ns, outcome,
                             tuple(s._record for s in self._spans if s._record))
            self._observer._submit(turn, len(validate_trace(turn)))
        except Exception:
            self._observer._failure("INVALID_TURN", dropped=1)


class Observer:
    def __init__(self, settings: FutureAGISettings) -> None:
        self.settings = settings
        self._condition = threading.Condition()
        self._queue: deque[tuple[TurnTrace, int, float]] = deque()
        self._bytes = 0
        self._thread: threading.Thread | None = None
        self._closing = False
        self._stats = dict(exported=0, dropped=0, failed=0, spooled=0)
        self._error = ""
        self.control_plane_status = "disabled"
        self._adapter: Adapter | None = None
        self._http = settings.traces_url or settings.base_url
        keys = bool(settings.api_key.strip() and settings.secret_key.strip())
        self._can_http = keys and is_allowed_endpoint(self._http, has_credentials=True)
        self._can_grpc = keys and is_allowed_endpoint(settings.grpc_url, has_credentials=True)
        self.backend: Backend = "noop"
        if settings.mode == "jsonl":
            self.backend = "jsonl"
        elif settings.mode in {"auto", "traceai", "otel_http", "otel_grpc", "http_json"}:
            self.backend = "http_json" if self._can_http and settings.mode != "otel_grpc" else "jsonl"

    def _configure(self) -> None:
        mode = self.settings.mode
        if mode not in {"auto", "traceai", "otel_http", "otel_grpc"}:
            return
        if not (self._can_http or self._can_grpc):
            return
        caps = detect_capabilities()
        for choice in ("traceai", "otel_http", "otel_grpc"):
            if mode not in ("auto", choice) or not caps.get(choice):
                continue
            if not (self._can_grpc if choice == "otel_grpc" else self._can_http):
                continue
            try:
                self._adapter = Adapter(self.settings, choice)
                self.backend = "traceai" if choice == "traceai" else "otel_sdk"
                return
            except Exception:
                self._failure("SDK_INIT_ERROR")

    async def start(self) -> None:
        if self.backend == "noop" or (self._thread and self._thread.is_alive()):
            return
        try:
            self._closing = False
            self._configure()
            self._thread = threading.Thread(target=self._run, name="huigou-observe", daemon=True)
            self._thread.start()
        except Exception:
            self.backend = "noop"
            self._failure("START_ERROR")

    async def shutdown(self, timeout_sec: float = 2.0) -> None:
        if not self._thread:
            return
        with self._condition:
            self._closing = True
            self._condition.notify_all()

        async def drained():
            while self._thread.is_alive():
                await asyncio.sleep(0.005)

        try:
            await asyncio.wait_for(drained(), timeout=max(0, timeout_sec))
        except asyncio.TimeoutError:
            self._failure("SHUTDOWN_TIMEOUT")

    def begin_turn(self, *, attrs: Attrs | None = None) -> TurnHandle:
        try:
            return TurnHandle(self, attrs)
        except Exception:
            return TurnHandle(self, disabled=True)

    def snapshot(self) -> dict[str, Any]:
        with self._condition:
            data = dict(self._stats, queue_depth=len(self._queue), enabled=self.backend != "noop",
                        backend=self.backend, mode=self.settings.mode, role=self.settings.role,
                        project_name=self.settings.project_name, last_error_code=self._error,
                        control_plane_status=self.control_plane_status)
        return project_safe(data, purpose="status")

    def _failure(self, code: str, *, dropped: int = 0, failed: int = 0) -> None:
        with self._condition:
            self._error = code
            self._stats["failed"] += failed
            self._stats["dropped"] += dropped

    def _submit(self, turn: TurnTrace, size: int) -> None:
        with self._condition:
            if (self._closing or len(self._queue) >= self.settings.queue_max
                    or self._bytes + size > 4 * 1024**2):
                self._failure("QUEUE_FULL", dropped=1)
                return
            self._queue.append((turn, size, time.monotonic()))
            self._bytes += size
            self._condition.notify()

    def _take(self) -> list[TurnTrace]:
        limit = max(1, self.settings.batch_size)
        with self._condition:
            while not self._closing and len(self._queue) < limit:
                delay = self._queue[0][2] + 1 - time.monotonic() if self._queue else None
                if delay is not None and delay <= 0:
                    break
                self._condition.wait(delay)
            batch = []
            while self._queue and len(batch) < limit:
                turn, size, _ = self._queue.popleft()
                self._bytes -= size
                batch.append(turn)
            return batch

    def _run(self) -> None:
        try:
            while batch := self._take():
                try:
                    self._export(batch)
                except Exception:
                    self._failure("WRITER_ERROR", dropped=len(batch), failed=len(batch))
        finally:
            if self._adapter:
                try:
                    self._adapter.close()
                except Exception:
                    self._failure("SDK_CLOSE_ERROR")
                self._adapter = None

    def _export(self, batch: list[TurnTrace]) -> None:
        n = len(batch)
        s = self.settings
        if self.backend != "jsonl":
            try:
                code = self._adapter.send(batch) if self._adapter else send_batch(
                    batch, traces_url=self._http, api_key=s.api_key, secret_key=s.secret_key,
                    project_name=s.project_name, timeout_sec=s.timeout_sec,
                )
            except Exception:
                code = "EXPORT_ERROR"
            if not code or code == "PARTIAL_SUCCESS":
                with self._condition:
                    self._stats["exported"] += n
                    if code:
                        self._error = code
                return
            self._failure(code, failed=n)
        code = write_spool(batch, s)
        if code:
            self._failure(code, dropped=n, failed=n if self.backend == "jsonl" else 0)
        else:
            with self._condition:
                self._stats["spooled"] += n


_instance: Observer | None = None
_instance_lock = threading.Lock()


def get_observer() -> Observer:
    global _instance
    with _instance_lock:
        if _instance is None:
            _instance = Observer(get_settings())
        return _instance


def set_observer_for_tests(observer: Observer | None) -> None:
    global _instance
    with _instance_lock:
        _instance = observer
