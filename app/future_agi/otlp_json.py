"""Shared trace validation and dependency-free OTLP/HTTP JSON transport."""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from typing import Any, Sequence, get_args

from .contracts import Backend, Outcome, SCHEMA_VERSION, Scalar, SpanKind, SpanRecord, TurnTrace, UnsafeExportError
from .privacy import assert_safe_export, canonical_json
from .settings import is_allowed_endpoint

MAX_TURN = 16 * 1024
_RETRY = {408, 429, 502, 503, 504}


def _id(value: str, size: int) -> bool:
    return (type(value) is str and len(value) == size
            and bool(re.fullmatch("[0-9a-f]+", value)) and int(value, 16) != 0)


def validate_trace(turn: TurnTrace) -> bytes:
    if (turn.schema_version != SCHEMA_VERSION or not _id(turn.trace_id, 32)
            or not _id(turn.root_span_id, 16) or turn.sampled is not True
            or turn.backend not in get_args(Backend) or not turn.spans
            or type(turn.started_ns) is not int or type(turn.ended_ns) is not int
            or not 0 < turn.started_ns <= turn.ended_ns < 2**64):
        raise UnsafeExportError("INVALID_TRACE")
    seen = set()
    for span in turn.spans:
        if (span.trace_id != turn.trace_id or not _id(span.span_id, 16)
                or span.span_id in seen or span.kind not in get_args(SpanKind)
                or span.outcome not in get_args(Outcome)
                or type(span.start_ns) is not int or type(span.end_ns) is not int
                or not turn.started_ns <= span.start_ns <= span.end_ns <= turn.ended_ns):
            raise UnsafeExportError("INVALID_SPAN")
        if not seen:
            if (span.span_id != turn.root_span_id or span.parent_span_id is not None
                    or span.name != "agent.chat_turn" or span.kind != "AGENT"
                    or span.outcome != turn.outcome or span.start_ns != turn.started_ns
                    or span.end_ns != turn.ended_ns):
                raise UnsafeExportError("INVALID_ROOT")
        elif span.parent_span_id not in seen:
            raise UnsafeExportError("INVALID_PARENT")
        if type(span.name) is not str or not re.fullmatch("[a-z][a-z0-9_.-]{0,63}", span.name):
            raise UnsafeExportError("INVALID_NAME")
        assert_safe_export({"gen_ai.operation.name": span.name}, purpose="span")
        assert_safe_export(span.attrs, purpose="span")
        seen.add(span.span_id)
    raw = canonical_json(turn.to_dict())
    if len(raw) > MAX_TURN:
        raise UnsafeExportError("PAYLOAD_TOO_LARGE")
    return raw


def resource_attributes(project_name: str) -> dict[str, str]:
    if not isinstance(project_name, str) or not project_name:
        raise UnsafeExportError("INVALID_PROJECT")
    assert_safe_export({"project_name": project_name}, purpose="status")
    return {"service.name": "huigou-sales", "project_name": project_name, "project_type": "observe"}


def span_attributes(span: SpanRecord) -> dict[str, Scalar]:
    return {**span.attrs, "fi.span.kind": span.kind, "openinference.span.kind": span.kind,
            "huigou.outcome": span.outcome}


def _kv(key: str, value: Scalar) -> dict[str, Any]:
    tag = {bool: "boolValue", int: "intValue", float: "doubleValue", str: "stringValue"}[type(value)]
    return {"key": key, "value": {tag: str(value) if type(value) is int else value}}


def build_payload(turns: Sequence[TurnTrace], project_name: str) -> dict[str, Any]:
    resource = resource_attributes(project_name)
    spans = []
    for turn in turns:
        validate_trace(turn)
        for s in turn.spans:
            item = {
                "traceId": s.trace_id, "spanId": s.span_id, "name": s.name,
                "kind": 2 if s.parent_span_id is None else 3 if s.kind == "LLM" else 1,
                "startTimeUnixNano": str(s.start_ns), "endTimeUnixNano": str(s.end_ns),
                "attributes": [_kv(k, v) for k, v in span_attributes(s).items()],
                "status": {"code": 2 if s.outcome in ("error", "cancelled") else 1},
            }
            if s.parent_span_id:
                item["parentSpanId"] = s.parent_span_id
            spans.append(item)
    return {"resourceSpans": [{
        "resource": {"attributes": [_kv(k, v) for k, v in resource.items()]},
        "scopeSpans": [{"scope": {"name": "huigou.observe"}, "spans": spans}],
    }]}


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def trace_endpoint(url: str) -> str:
    if not is_allowed_endpoint(url, has_credentials=True):
        raise UnsafeExportError("INVALID_ENDPOINT")
    base = url.rstrip("/")
    return base if base.endswith("/v1/traces") else base + "/v1/traces"


def _retry_delay(header: str | None, attempt: int) -> float:
    if header:
        try:
            return max(0, int(header))
        except ValueError:
            try:
                return max(0, parsedate_to_datetime(header).timestamp() - time.time())
            except (TypeError, ValueError, OverflowError):
                pass
    return 0.05 * 2**attempt


def send_batch(turns: Sequence[TurnTrace], *, traces_url: str, api_key: str,
               secret_key: str, project_name: str, timeout_sec: float) -> str | None:
    """Return a fixed error code. Partial success acknowledges the batch."""
    if not api_key.strip() or not secret_key.strip():
        raise UnsafeExportError("MISSING_CREDENTIALS")
    request = urllib.request.Request(
        trace_endpoint(traces_url), data=canonical_json(build_payload(turns, project_name)),
        headers={"Content-Type": "application/json", "X-Api-Key": api_key, "X-Secret-Key": secret_key},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirectHandler())
    deadline = time.monotonic() + timeout_sec
    for attempt in range(3):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        retry_after = None
        try:
            with opener.open(request, timeout=remaining) as response:
                if response.status != 200:
                    return "HTTP_ERROR"
                body = response.read(65537)
                if len(body) > 65536:
                    return "INVALID_RESPONSE"
                payload = json.loads(body or b"{}")
                if not isinstance(payload, dict):
                    return "INVALID_RESPONSE"
                return "PARTIAL_SUCCESS" if payload.get("partialSuccess") else None
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code not in _RETRY:
                return "HTTP_ERROR"
            retry_after = exc.headers.get("Retry-After")
        except (OSError, HTTPException):
            pass
        except (ValueError, RecursionError):
            return "INVALID_RESPONSE"
        delay = _retry_delay(retry_after, attempt)
        if attempt == 2 or delay >= deadline - time.monotonic():
            break
        time.sleep(delay)
    return "TRANSPORT_ERROR"
