"""Incremental decoder shared by the in-process and HTTP transports."""
from __future__ import annotations

import codecs
import json
from copy import deepcopy
from typing import Any, Iterable


class SSEChunkParser:
    def __init__(self) -> None:
        self._decoder = codecs.getincrementaldecoder("utf-8-sig")()
        self._buffer = ""
        self._event = ""
        self._data: list[str] = []
        self._seen: set[str] = set()
        self._parts: list[str] = []
        self._result: dict[str, Any] = {
            "decision_meta": {}, "cards_initial": {}, "cards_final": {},
            "agent_status": [], "followup_pills": [], "telemetry": {},
            "grounding_patch": None, "grounding_patches": [], "ui_cards_sync": [],
            "done": False, "protocol_errors": [],
        }

    def feed(self, chunk: bytes | str) -> None:
        raw = chunk.encode("utf-8") if isinstance(chunk, str) else chunk
        self._consume(self._decoder.decode(raw))

    def _consume(self, text: str) -> None:
        *lines, self._buffer = (self._buffer + text).split("\n")
        for line in lines:
            if self._result["done"]:
                break
            line = line.removesuffix("\r")
            if not line:
                if self._data:
                    self._dispatch(self._event, "\n".join(self._data))
                self._event, self._data = "", []
                continue
            field, _, value = line.partition(":")
            if field == "event":
                self._event = value.removeprefix(" ")
            elif field == "data":
                self._data.append(value.removeprefix(" "))

    def _dispatch(self, event: str, data: str) -> None:
        out = self._result
        if data.strip() == "[DONE]":
            out["done"] = True
            return
        if event not in {"decision_meta", "ui_cards", "ui_cards_sync", "text_delta",
                         "agent_status", "followup_pills", "grounding_patch", "telemetry", "done"}:
            return
        try:
            obj = json.loads(data)
        except ValueError:
            obj = None
        if not isinstance(obj, dict) or event == "done":
            out["protocol_errors"].append(event)
            return
        if event in ("decision_meta", "ui_cards", "telemetry") and event in self._seen:
            out["protocol_errors"].append("duplicate_" + event)
            return
        self._seen.add(event)
        if event == "ui_cards":
            out["cards_initial"] = obj
            out["cards_final"] = deepcopy(obj)
        elif event == "ui_cards_sync":
            if "ui_cards" not in self._seen:
                out["protocol_errors"].append(event)
            out[event].append(obj)
            out["cards_final"].update({k: v for k, v in obj.items() if k != "reason"})
        elif event == "text_delta":
            if isinstance(obj.get("delta"), str):
                self._parts.append(obj["delta"])
            else:
                out["protocol_errors"].append(event)
        elif event == "grounding_patch":
            out[event] = obj
            out["grounding_patches"].append(obj)
            if not isinstance(obj.get("healed_text"), str):
                out["protocol_errors"].append(event)
        elif event == "agent_status":
            out[event].append(obj)
        elif event == "followup_pills":
            out[event] = obj.get("pills", [])
        else:
            out[event] = obj

    def finish(self) -> dict[str, Any]:
        self._consume(self._decoder.decode(b"", final=True) + "\n\n")
        out = self._result
        out["text_emitted"] = out["raw_text_emitted"] = "".join(self._parts)
        out["text_final"] = (out["grounding_patch"] or {}).get("healed_text", out["text_emitted"])
        out["protocol_complete"] = bool(
            out["done"] and not out["protocol_errors"]
            and {"decision_meta", "ui_cards", "telemetry"} <= self._seen
        )
        return out


def parse_sse_frames(frames: Iterable[bytes | str] | bytes | str) -> dict[str, Any]:
    parser = SSEChunkParser()
    for frame in ([frames] if isinstance(frames, (str, bytes)) else frames):
        parser.feed(frame)
    return parser.finish()
