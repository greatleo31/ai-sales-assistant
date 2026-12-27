from __future__ import annotations

from dataclasses import dataclass, fields
from pathlib import Path
from types import MappingProxyType
from typing import Any, AsyncIterator, Callable, Literal, Mapping

SCHEMA_VERSION = "1.0"
Scalar = str | int | float | bool
Attrs = Mapping[str, Scalar]
JsonObj = Mapping[str, Any]
StreamEvent = dict[str, Any]
EvidenceSink = Callable[[JsonObj], None]
Outcome = Literal["ok", "blocked", "error", "cancelled"]
Backend = Literal["noop", "jsonl", "http_json", "otel_sdk", "traceai"]
SpanKind = Literal["AGENT", "CHAIN", "GUARDRAIL", "RETRIEVER", "TOOL", "LLM"]


class AgentCCPolicyDenied(RuntimeError):
    pass


class UnsafeExportError(ValueError):
    pass


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        if any(type(k) is not str for k in value):
            raise UnsafeExportError("INVALID_TYPE")
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(v) for v in value)
    if value is None or type(value) in (str, bool, int, float):
        return value
    raise UnsafeExportError("INVALID_TYPE")


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_plain(v) for v in value]
    if isinstance(value, SpanRecord):
        return value.to_dict()
    return value


class _Serializable:
    __slots__ = ()

    def to_dict(self) -> dict[str, Any]:
        return {f.name: _plain(getattr(self, f.name)) for f in fields(self)}


@dataclass(frozen=True, slots=True)
class SpanRecord(_Serializable):
    trace_id: str
    span_id: str
    parent_span_id: str | None
    name: str
    kind: SpanKind
    start_ns: int
    end_ns: int
    outcome: Outcome
    attrs: Attrs

    def __post_init__(self) -> None:
        object.__setattr__(self, "attrs", _freeze(self.attrs))


@dataclass(frozen=True, slots=True)
class TurnTrace(_Serializable):
    trace_id: str
    root_span_id: str
    sampled: bool
    backend: Backend
    started_ns: int
    ended_ns: int
    outcome: Outcome
    spans: tuple[SpanRecord, ...]
    schema_version: str = SCHEMA_VERSION

    def __post_init__(self) -> None:
        spans = tuple(self.spans)
        if any(type(s) is not SpanRecord for s in spans):
            raise UnsafeExportError("INVALID_TYPE")
        object.__setattr__(self, "spans", spans)


@dataclass(frozen=True, slots=True)
class DatasetRow(_Serializable):
    case_id: str
    source: str
    scenario: str
    turns: tuple[JsonObj, ...]
    expected_spec: JsonObj
    reference: str | None
    policy_version: str
    content_hash: str
    review_status: str
    schema_version: str = SCHEMA_VERSION

    def __post_init__(self) -> None:
        object.__setattr__(self, "turns", _freeze(self.turns))
        object.__setattr__(self, "expected_spec", _freeze(self.expected_spec))


@dataclass(frozen=True, slots=True)
class RunSpec:
    run_id: str
    dataset_path: Path
    output_dir: Path
    seed: int = 42
    target: str = "orchestrator"
    mode: str = "fsm"
    offline: bool = True
    max_turns: int = 8
    variant_id: str = "baseline"


@dataclass(frozen=True, slots=True)
class RunResult:
    run_id: str
    manifest_path: Path
    trajectories_path: Path
    scores_path: Path
    hard_pass: bool
    exit_code: int
