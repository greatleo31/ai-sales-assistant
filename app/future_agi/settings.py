from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

_MODES = {"off", "jsonl", "http_json", "otel_http", "otel_grpc", "traceai", "auto"}


def is_allowed_endpoint(url: str, *, has_credentials: bool) -> bool:
    if not isinstance(url, str) or not url or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        return False
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        if (not host or parsed.scheme not in {"https", "http"} or parsed.port == 0
                or parsed.username is not None or parsed.query or parsed.fragment
                or "%" in parsed.netloc or parsed.netloc.endswith(":")):
            return False
        if ":" in host:
            if not re.fullmatch(r"\[[0-9A-Fa-f:.]+\](?::[0-9]+)?", parsed.netloc):
                return False
        elif not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
            for part in host.split(".")
        ):
            return False
        return (host in {"127.0.0.1", "localhost", "::1"}
                or not has_credentials or parsed.scheme == "https")
    except ValueError:
        return False


@dataclass(frozen=True, slots=True)
class FutureAGISettings:
    mode: str = "off"
    role: str = "edge"
    project_name: str = "huigou-dev"
    base_url: str = ""
    traces_url: str = ""
    grpc_url: str = ""
    api_key: str = field(default="", repr=False)
    secret_key: str = field(default="", repr=False)
    sample_rate: float = 0.05
    queue_max: int = 256
    batch_size: int = 32
    timeout_sec: float = 1.5
    spool_dir: Path = Path("data/private/future_agi")
    spool_max_bytes: int = 33554432
    retention_hours: int = 72
    admin_enabled: bool = False
    push_enabled: bool = False
    remote_judge: bool = False
    agentcc_enabled: bool = False
    agentcc_base_url: str = ""
    agentcc_api_key: str = field(default="", repr=False)
    agentcc_model: str = ""

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> FutureAGISettings:
        env = os.environ if env is None else env

        def read(key: str, default: str = "") -> str:
            return env.get(key, "").strip() or default

        def enabled(key: str) -> bool:
            return read("HG_FI_" + key).lower() in {"true", "1", "yes", "on"}

        def positive(key: str, default: int) -> int:
            try:
                value = int(read("HG_FI_" + key))
                return value if 0 < value <= 2**31 - 1 else default
            except ValueError:
                return default

        try:
            rate = float(read("HG_FI_SAMPLE_RATE"))
        except ValueError:
            rate = 0.05
        mode = read("HG_FI_MODE").lower()
        return cls(
            mode=mode if mode in _MODES else "off",
            role="workbench" if read("HG_FI_ROLE").lower() == "workbench" else "edge",
            project_name=read("FI_PROJECT_NAME", "huigou-dev"),
            base_url=read("FI_BASE_URL"), traces_url=read("FI_TRACES_URL"),
            grpc_url=read("FI_GRPC_URL"), api_key=read("FI_API_KEY"),
            secret_key=read("FI_SECRET_KEY"),
            sample_rate=max(0.0, min(rate, 1.0)) if math.isfinite(rate) else 0.05,
            queue_max=positive("QUEUE_MAX", 256), batch_size=positive("BATCH_SIZE", 32),
            timeout_sec=positive("TIMEOUT_MS", 1500) / 1000,
            spool_dir=Path(read("HG_FI_SPOOL_DIR", "data/private/future_agi")),
            spool_max_bytes=positive("SPOOL_MAX_MB", 32) * 1024**2,
            retention_hours=positive("RETENTION_HOURS", 72),
            admin_enabled=enabled("ADMIN_ENABLED"), push_enabled=enabled("PUSH_ENABLED"),
            remote_judge=enabled("REMOTE_JUDGE"), agentcc_enabled=enabled("AGENTCC_ENABLED"),
            agentcc_base_url=read("AGENTCC_BASE_URL"), agentcc_api_key=read("AGENTCC_API_KEY"),
            agentcc_model=read("HG_FI_AGENTCC_MODEL"),
        )


def get_settings() -> FutureAGISettings:
    return FutureAGISettings.from_env()
