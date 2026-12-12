# -*- coding: utf-8 -*-
"""
MMSP 统一模型网关与熔断路由层 (app/core/llm_gateway.py)
基于官方 `mmsp` SDK (`AutoLLMClient`, `client_type="mmsp"`) 统一接入 `deepseek-flash` 与 `gemini-embedding-2`，
保留 EWMA 延迟感知路由与无锁三态熔断器 (CLOSED / OPEN / HALF_OPEN)，提供 Fail-Closed 异常隔离。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, AsyncGenerator, Dict, List, Optional

from mmsp import AutoLLMClient, MMSPError

from app.config import settings

logger = logging.getLogger(__name__)


@dataclass
class CircuitBreaker:
    """无锁三态熔断器：CLOSED -> OPEN -> HALF_OPEN -> CLOSED。"""

    node_name: str
    failure_threshold: int = 3
    recovery_timeout_sec: float = 15.0
    state: str = "CLOSED"
    failure_count: int = 0
    last_failure_ts: float = 0.0

    def allow_request(self) -> bool:
        if self.state == "CLOSED":
            return True
        if self.state == "OPEN":
            if (time.monotonic() - self.last_failure_ts) >= self.recovery_timeout_sec:
                self.state = "HALF_OPEN"
                return True
            return False
        return True

    def record_success(self) -> None:
        self.failure_count = 0
        self.state = "CLOSED"

    def record_failure(self) -> None:
        self.failure_count += 1
        self.last_failure_ts = time.monotonic()
        if self.state == "HALF_OPEN" or self.failure_count >= self.failure_threshold:
            self.state = "OPEN"


@dataclass
class LLMGatewayNode:
    name: str
    protocol: str
    url: str
    api_key: str
    model: str
    enabled: bool = True
    ewma_latency_ms: float = 420.0
    alpha: float = 0.3
    breaker: CircuitBreaker = field(init=False)

    def __post_init__(self) -> None:
        self.breaker = CircuitBreaker(node_name=self.name)

    def update_latency(self, rtt_ms: float) -> None:
        self.ewma_latency_ms = round(
            self.alpha * rtt_ms + (1.0 - self.alpha) * self.ewma_latency_ms, 2
        )


class EWMALatencyRouter:
    """EWMA 延迟感知路由器 + 三态熔断器。"""

    def __init__(self) -> None:
        self.primary_node = LLMGatewayNode(
            name="mmsp-deepseek-flash",
            protocol="mmsp",
            url=settings.llm_primary_base_url,
            api_key=settings.llm_primary_api_key,
            model=settings.llm_primary_model,
            enabled=True,
            ewma_latency_ms=420.0,
        )
        self.fallback_node = LLMGatewayNode(
            name="vllm-fallback",
            protocol="openai-chat-vllm-adapter",
            url=settings.llm_fallback_base_url,
            api_key=settings.llm_fallback_api_key,
            model=settings.llm_fallback_model,
            enabled=settings.llm_fallback_enabled,
            ewma_latency_ms=250.0,
        )
        self.nodes: List[LLMGatewayNode] = [self.primary_node, self.fallback_node]

    def select_node(self) -> LLMGatewayNode:
        candidates = [n for n in self.nodes if n.enabled and n.breaker.allow_request()]
        if not candidates:
            return self.primary_node
        candidates.sort(key=lambda n: n.ewma_latency_ms)
        return candidates[0]


class MMSPLLMGateway:
    """基于官方 `mmsp` SDK 的统一流式对话、视觉识别与向量网关。"""

    protocol_name: str = "mmsp"

    @staticmethod
    def _build_client(
        model: str,
        base_url: str,
        api_key: str,
        client_type: str = "mmsp",
    ) -> AutoLLMClient:
        clean_base = (base_url or settings.llm_primary_base_url).rstrip("/")
        if clean_base.endswith("/responses") or clean_base.endswith("/chat/completions"):
            clean_base = clean_base.rsplit("/", 1)[0]
        return AutoLLMClient(
            model=model,
            client_type=client_type,
            base_url=clean_base,
            api_key=api_key,
        )

    @staticmethod
    def _to_uni_messages(
        messages_list: List[Dict[str, Any]],
        image_data_url: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """将标准对话历史转为 MMSP UniMessage 列表（仅含 user/assistant）。"""
        uni_msgs: List[Dict[str, Any]] = []
        for msg in messages_list:
            role = str(msg.get("role") or "user")
            if role not in ("user", "assistant"):
                continue
            text_val = str(msg.get("content") or "").strip()
            if not text_val:
                continue
            uni_msgs.append(
                {
                    "role": role,
                    "content_items": [{"type": "text.done", "text": text_val}],
                }
            )
        if image_data_url and uni_msgs and uni_msgs[-1]["role"] == "user":
            uni_msgs[-1]["content_items"].append(
                {"type": "image_url.done", "image_url": image_data_url}
            )
        return uni_msgs

    async def stream_chat_mmsp(
        self,
        node: LLMGatewayNode,
        static_prefix: str,
        messages_list: List[Dict[str, Any]],
        image_data_url: Optional[str] = None,
        session_id: str = "default-session",
        timeout_sec: float = 20.0,
        max_tokens: int = 1024,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """调用 MMSP 流式接口输出 delta 与 stop 用量事件，首包前允许最多 1 次重试。"""
        if not node.api_key:
            raise RuntimeError("Missing LLM API key for MMSP gateway")

        effective_model = node.model
        if effective_model in ("api-v4.1-flash", "deepseek-v4.1-flash"):
            effective_model = "deepseek-flash"

        client = self._build_client(
            model=effective_model,
            base_url=node.url,
            api_key=node.api_key,
            client_type="mmsp" if node.protocol in ("mmsp", "chat", "responses") else node.protocol,
        )
        uni_messages = self._to_uni_messages(messages_list, image_data_url=image_data_url)
        config: Dict[str, Any] = {
            "system_prompt": static_prefix,
            "thinking_level": "none",
            "prompt_caching": "enable",
            "session_id": session_id,
            "max_tokens": max_tokens,
        }

        emitted_any = False
        for attempt in range(2):
            try:
                async with asyncio.timeout(timeout_sec):
                    async for ev in client.streaming_response(messages=uni_messages, config=config):
                        ev_type = ev.get("event_type")
                        if ev_type == "delta":
                            for item in ev.get("content_items") or []:
                                if item.get("type") == "text.delta":
                                    delta_txt = item.get("text") or ""
                                    if delta_txt:
                                        emitted_any = True
                                        yield {"type": "delta", "delta": delta_txt}
                        elif ev_type == "stop":
                            um = ev.get("usage_metadata") or {}
                            cached_tok = int(um.get("cached_tokens") or 0)
                            prompt_tok = int(um.get("prompt_tokens") or 0)
                            thoughts_tok = int(um.get("thoughts_tokens") or 0)
                            resp_tok = int(um.get("response_tokens") or 0)
                            yield {
                                "type": "usage",
                                "usage": {
                                    "input_tokens": cached_tok + prompt_tok,
                                    "output_tokens": thoughts_tok + resp_tok,
                                    "input_tokens_details": {"cached_tokens": cached_tok},
                                },
                            }
                break
            except (MMSPError, asyncio.TimeoutError, Exception) as exc:
                if attempt == 0 and not emitted_any:
                    await asyncio.sleep(0.2)
                    continue
                raise exc

    async def analyze_image_mmsp(
        self,
        node: LLMGatewayNode,
        image_data_url: str,
        vision_prompt: str,
        timeout_sec: float = 12.0,
    ) -> Optional[Dict[str, Any]]:
        """使用 MMSP 多模态消息进行图像理解并解析结构化 JSON。"""
        if not node.api_key:
            return None

        effective_model = node.model
        if effective_model in ("api-v4.1-flash", "deepseek-v4.1-flash"):
            effective_model = "deepseek-flash"

        client = self._build_client(
            model=effective_model,
            base_url=node.url,
            api_key=node.api_key,
            client_type="mmsp",
        )
        uni_messages = [
            {
                "role": "user",
                "content_items": [
                    {"type": "text.done", "text": vision_prompt},
                    {"type": "image_url.done", "image_url": image_data_url},
                ],
            }
        ]
        config: Dict[str, Any] = {"thinking_level": "none", "max_tokens": 360}
        try:
            parts: List[str] = []
            async with asyncio.timeout(timeout_sec):
                async for ev in client.streaming_response(messages=uni_messages, config=config):
                    if ev.get("event_type") == "delta":
                        for it in ev.get("content_items") or []:
                            if it.get("type") == "text.delta" and it.get("text"):
                                parts.append(it["text"])
            raw_txt = "".join(parts).strip()
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_txt, flags=re.IGNORECASE).strip()
            m_json = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
            if m_json:
                return json.loads(m_json.group(0))
        except Exception as exc:
            logger.warning(f"[MMSPLLMGateway] MMSP 视觉预解析降级: {exc}")
        return None

    @classmethod
    async def embed_text_async(
        cls,
        text: str,
        model: Optional[str] = None,
        dimensions: int = 1024,
        timeout_sec: float = 6.0,
    ) -> Optional[List[float]]:
        """通过 MMSP 获取 1024 维向量（gemini-embedding-2）。"""
        api_key = settings.embedding_api_key or settings.llm_primary_api_key
        if not api_key:
            return None
        client = cls._build_client(
            model=model or settings.embedding_model,
            base_url=settings.llm_primary_base_url,
            api_key=api_key,
            client_type="mmsp",
        )
        uni_messages = [{"role": "user", "content_items": [{"type": "text.done", "text": text.strip()}]}]
        config = {"embedding_config": {"dimensions": dimensions}}
        try:
            async with asyncio.timeout(timeout_sec):
                async for ev in client.streaming_response(messages=uni_messages, config=config):
                    if ev.get("event_type") == "delta":
                        for it in ev.get("content_items") or []:
                            if it.get("type") == "embedding.done":
                                vec = it.get("embedding")
                                if isinstance(vec, list) and len(vec) == dimensions:
                                    return [float(x) for x in vec]
        except Exception as exc:
            logger.warning(f"[MMSPLLMGateway] MMSP Embedding 调用异常: {exc}")
        return None

    @classmethod
    def embed_text_sync(
        cls,
        text: str,
        model: Optional[str] = None,
        dimensions: int = 1024,
        timeout_sec: float = 6.0,
    ) -> Optional[List[float]]:
        """同步封装：安全在无事件循环线程中执行 MMSP Embedding 调用。"""
        try:
            asyncio.get_running_loop()
            # 若已在事件循环中，避免 asyncio.run 冲突（由 asyncio.to_thread 调用时无此问题）
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                return pool.submit(
                    lambda: asyncio.run(cls.embed_text_async(text, model=model, dimensions=dimensions, timeout_sec=timeout_sec))
                ).result(timeout=timeout_sec + 1.0)
        except RuntimeError:
            return asyncio.run(
                cls.embed_text_async(text, model=model, dimensions=dimensions, timeout_sec=timeout_sec)
            )
        except Exception:
            return None
