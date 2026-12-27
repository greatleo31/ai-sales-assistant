"""Opt-in OpenAI-compatible text streaming. No transport import at startup."""
from __future__ import annotations

import asyncio
import json
import re
from typing import TYPE_CHECKING, Any, AsyncIterator

from .contracts import AgentCCPolicyDenied, StreamEvent, UnsafeExportError
from .settings import is_allowed_endpoint

if TYPE_CHECKING:
    from app.core.llm_gateway import LLMGatewayNode

_TRANSIENT = {408, 429, 502, 503, 504}
_POLICY = re.compile(r"protect|guard[-_ ]?rail|policy|content[-_ ]?filter", re.I)


def _events(chunk: dict[str, Any]) -> list[StreamEvent]:
    error = chunk.get("error")
    choices = chunk.get("choices") or []
    if (any(c.get("finish_reason") == "content_filter" for c in choices)
            or (error and _POLICY.search(str(error)))):
        raise AgentCCPolicyDenied("AGENTCC_POLICY_DENIED")
    if error:
        raise RuntimeError("AGENTCC_STREAM_ERROR")
    events = []
    for choice in choices:
        text = (choice.get("delta") or {}).get("content")
        if isinstance(text, str) and text:
            events.append({"type": "delta", "delta": text})
    usage = chunk.get("usage")
    if usage:
        details = usage.get("prompt_tokens_details") or {}
        events.append({"type": "usage", "usage": {
            "input_tokens": int(usage.get("prompt_tokens") or 0),
            "output_tokens": int(usage.get("completion_tokens") or 0),
            "input_tokens_details": {"cached_tokens": int(details.get("cached_tokens") or 0)},
        }})
    return events


async def stream_agentcc(
    *,
    node: LLMGatewayNode,
    static_prefix: str,
    messages_list: list[dict[str, Any]],
    timeout_sec: float = 20.0,
    max_tokens: int = 1024,
) -> AsyncIterator[StreamEvent]:
    if node.protocol != "agentcc-openai-chat" or not (node.api_key or "").strip():
        raise RuntimeError("INVALID_AGENTCC_NODE")
    if not is_allowed_endpoint(node.url, has_credentials=True):
        raise UnsafeExportError("INVALID_ENDPOINT")
    try:
        import httpx
    except ImportError as exc:
        raise RuntimeError("HTTPX_NOT_INSTALLED") from exc

    url = node.url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions" if url.endswith("/v1") else "/v1/chat/completions"
    messages = [{"role": "system", "content": static_prefix}]
    for msg in messages_list:
        content = msg.get("content")
        if (msg.get("role") in ("user", "assistant")
                and isinstance(content, str) and content.strip()):
            messages.append({"role": msg["role"], "content": content})
    body = {"model": node.model, "stream": True, "stream_options": {"include_usage": True},
            "max_tokens": max_tokens, "messages": messages}
    headers = {"Authorization": "Bearer " + node.api_key, "Content-Type": "application/json",
               "Accept": "text/event-stream"}
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_sec
    emitted_any = False
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_sec), follow_redirects=False,
                                 trust_env=False) as client:
        for attempt in range(2):
            response = None
            try:
                request = client.build_request("POST", url, headers=headers, json=body)
                response = await asyncio.wait_for(
                    client.send(request, stream=True), deadline - loop.time())
                status = response.status_code
                if status in (403, 451):
                    if _POLICY.search(str(response.headers)):
                        raise AgentCCPolicyDenied("AGENTCC_POLICY_DENIED")
                    raw = await asyncio.wait_for(response.aread(), deadline - loop.time())
                    if _POLICY.search(raw.decode("utf-8", "replace")):
                        raise AgentCCPolicyDenied("AGENTCC_POLICY_DENIED")
                if status in _TRANSIENT:
                    raise httpx.HTTPStatusError("AGENTCC_TRANSIENT", request=request, response=response)
                if not 200 <= status < 300:
                    raise RuntimeError(f"AGENTCC_HTTP_{status}")

                lines = response.aiter_lines()
                finished = False
                while True:
                    try:
                        line = await asyncio.wait_for(anext(lines), deadline - loop.time())
                    except StopAsyncIteration:
                        if finished:
                            return
                        raise httpx.RemoteProtocolError("AGENTCC_TRUNCATED") from None
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data:
                        continue
                    if data == "[DONE]":
                        return
                    chunk = json.loads(data)
                    for event in _events(chunk):
                        if event["type"] == "delta":
                            emitted_any = True
                        yield event
                    if any(c.get("finish_reason") for c in chunk.get("choices") or []):
                        finished = True
            except (httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError,
                    httpx.HTTPStatusError, asyncio.TimeoutError):
                if (attempt or emitted_any or loop.time() + 0.1 >= deadline
                        or (response is not None and response.status_code in (403, 451))):
                    raise
            finally:
                if response is not None:
                    await response.aclose()
            await asyncio.sleep(0.1)
