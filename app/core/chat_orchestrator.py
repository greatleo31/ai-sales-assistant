# -*- coding: utf-8 -*-
"""
272K 全量对话状态机与流式编排器 (app/core/chat_orchestrator.py)
严格对齐 HANDOFF.md §1, §2, §3, §4 与 Claude Sonnet 5.5 模块四实施规范：
  1. 有效上下文窗口锁定为配置值 `272K` (`settings.effective_context_window = 272000`)；
  2. 保留 EWMA 延迟感知路由器 (`EWMALatencyRouter`) + 无锁三态熔断器 (`CircuitBreaker`: CLOSED/OPEN/HALF_OPEN)，
     主节点为 `deepseek-flash` (`POST https://go.penguin.ooo/api/v1/responses`)，预留 `vllm` 备用节点槽位 (`LLM_FALLBACK_ENABLED=false`)；
  3. 完整状态机主链路：
     用户消息输入 -> ContentGuard 输入护栏 -> EmotionTracker & EntityTracker
     -> asyncio.gather 并发执行 JevDecisionRouter 与 MultimodalRAGEngine / OrderTools
     -> StrategyInjector (SYSTEM_PROMPT_DYNAMIC_BOUNDARY 静态前缀冻结 + 动态策略后缀组装)
     -> 主生成模型 (/v1/responses) 流式生成 + 事实一致性校验兜底
     -> SlidingWindowStreamFilter 跨 Chunk 剥离协议标记与伪造神券词
     -> 依次推送 6 类标准 SSE 事件：decision_meta -> ui_cards -> text_delta -> followup_pills -> telemetry -> done。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import sqlite3
import time
import uuid
from contextlib import aclosing
from copy import deepcopy
from typing import Any, AsyncGenerator, Dict, List, Optional

from app.config import settings
from app.future_agi.contracts import AgentCCPolicyDenied, EvidenceSink, Outcome
from app.future_agi.observe import TurnHandle, get_observer
from app.future_agi.settings import get_settings
from app.core.candidate_lock import (
    CandidateDiffMeta,
    CandidateLockManager,
    StreamOrderAligner,
    META_CORRECTION_RE,
    COMMON_SCENE_VOCAB,
    COMMON_COLOR_VOCAB,
)
from app.core.context_harness import DecisionLedgerState, HierarchicalContextHarness
from app.core.hallucination_guard import RuntimeHallucinationGuard
from app.core.llm_gateway import (
    CircuitBreaker,
    EWMALatencyRouter,
    LLMGatewayNode,
    MMSPLLMGateway,
)
from app.core.memory_store import get_memory_store
from app.core.synthesizer import synthesize_deterministic_response
from app.core.telemetry import count_tokens_exact
from app.services.admin_analytics_service import analytics_service
from app.services.constraint_extractor import ConstraintExtractor
from app.services.jev_router import JevDecisionRouter
from app.services.multimodal_rag import MultimodalRAGEngine
from app.services.order_tools import DeterministicOrderTools, get_order_tools
from app.services.rule_governance import (
    ContentGuard,
    EmotionTracker,
    EntityTracker,
    GuardAction,
    INTENT_CONTEXT_RECALL,
    _CONTEXT_RECALL_PATTERNS,
    SlidingWindowStreamFilter,
)
from app.services.strategy_injector import StrategyInjector
from app.services.supply_gate import CatalogSupplyGate

logger = logging.getLogger(__name__)

# 内存级多轮推荐会话缓存，加速多轮代词与比价实体继承
_SESSION_RECOMMENDED_CACHE: Dict[str, Dict[str, Any]] = {}

_PRONOUN_INQUIRY_RE = re.compile(
    r"(?:^|[，。！？\s])(?:这[款个件台副条支]|那[款个件台副条支]|它|这件衣服|这款包|这个包|这款充电宝|这个充电头|这个耳机|这款键盘|这款冲锋衣|这个手表)"
    r".*(?:有现货|现货|发货|几天到|几天能到|什么时候到|从哪发|哪发货|什么快递|时效|物流|保修|质保|防水|尺寸|多大|重量|多重|能装下|能放下|怎么用|适合吗|多少瓦|参数|材质|能退|退货|正品|到手价|价格)",
    re.IGNORECASE,
)

_CHEAPER_INQUIRY_RE = re.compile(
    r"(?:那个|那款|哪款|哪个)?(?:更便宜|最便宜|便宜点|便宜的|低价|价格更低|实惠点)",
    re.IGNORECASE,
)

_ORDINAL_INQUIRY_RE = re.compile(
    r"(?:第([一二两三123])|前([一1])|后([一1])|另一)[个款]",
    re.IGNORECASE,
)


def get_session_last_recommendations(
    session_id: str,
    conv_history: Optional[List[Dict[str, Any]]] = None,
    catalog: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """获取当前会话最近一轮成功推荐的商品清单与类目信息，三级防穿透。"""
    if conv_history is not None and len(conv_history) == 0:
        return None

    # 1. 内存会话缓存优先
    if session_id in _SESSION_RECOMMENDED_CACHE:
        entry = _SESSION_RECOMMENDED_CACHE[session_id]
        if entry.get("recommended_skus"):
            return entry

    # 2. SQLite 历史审计日志查询
    try:
        conn = sqlite3.connect(str(analytics_service.db_path), timeout=3.0)
        cur = conn.cursor()
        row = cur.execute(
            "SELECT top_skus_json, ui_cards_json, sub_category, primary_intent, user_query FROM chat_audit_logs "
            "WHERE session_id = ? AND top_skus_json IS NOT NULL AND top_skus_json != '[]' "
            "ORDER BY rowid DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        conn.close()
        if row and row[0]:
            top_skus = json.loads(row[0])
            cards = json.loads(row[1]) if row[1] else {}
            if top_skus:
                rec = {
                    "recommended_skus": top_skus,
                    "product_cards": cards.get("product_cards", []),
                    "sub_category": row[2],
                    "primary_intent": row[3],
                    "user_query": row[4],
                }
                _SESSION_RECOMMENDED_CACHE[session_id] = rec
                return rec
    except Exception:
        pass

    # 3. 历史对话文本回溯兜底
    if conv_history and catalog:
        for msg in reversed(conv_history):
            if msg.get("role") != "user":
                content = str(msg.get("content") or "")
                found_skus = re.findall(r"(SKU-(?:3C|APP|BEA)-\d{3})", content, re.IGNORECASE)
                if not found_skus:
                    for item in catalog:
                        if item["title"][:6] in content:
                            found_skus.append(item["sku_id"])
                if found_skus:
                    rec = {
                        "recommended_skus": list(dict.fromkeys(found_skus)),
                        "product_cards": [],
                        "sub_category": None,
                        "primary_intent": "product_recommend",
                        "user_query": "",
                    }
                    return rec
    return None

VALID_IN_CATALOG_SUB_CATEGORIES = {
    "laptop_bag",
    "gan_charger",
    "mechanical_keyboard",
    "nc_headphones",
    "power_bank",
    "usb_hub_cable",
    "bone_conduction_earphone",
    "smart_watch",
    "wireless_mouse",
    "hoodie",
    "knit_cardigan",
    "windbreaker",
    "cargo_pants",
    "tshirt",
    "sun_protection_clothing",
    "facial_cream",
    "amino_cleanser",
    "sunscreen",
    "b5_serum",
    "salicylic_pads",
    "lip_balm",
    "toner_lotion",
}


def format_sse_event(event: str, data: Any) -> str:
    """将事件名与载荷序列化为标准 SSE 帧 (`event: <name>\\ndata: <payload>\\n\\n`)。"""
    if isinstance(data, str):
        payload_str = data
    else:
        payload_str = json.dumps(data, ensure_ascii=False)
    return f"event: {event}\ndata: {payload_str}\n\n"


# ============================================================================
# 3. 272K 全量对话状态机与多事件 SSE 编排器
# ============================================================================
class _ChatObservation:
    """One generator owns this state, even when different tasks consume its frames."""

    def __init__(self, turn: TurnHandle, sink: EvidenceSink | None):
        self.turn = turn
        self.sink = sink
        self.outcome: Outcome = "ok"
        self.counts: dict[str, int] = {}

    def tool(self, fn, **kwargs):
        name = getattr(fn, "__name__", "order_tool")
        self.counts[name] = self.counts.get(name, 0) + 1
        return fn(**kwargs)

    def evidence(self, meta, *, guard_passed, patch_action, ledger=None,
                 rag_result=None, order_result=None, aftersales_result=None):
        if self.sink is None:
            return
        try:
            self.sink(deepcopy({
                "message_id": meta["message_id"], "trace_id": self.turn.trace_id,
                "tool_call_count": sum(self.counts.values()), "tool_counts": self.counts,
                "guard_passed": guard_passed, "patch_action": patch_action,
                "ledger": ledger, "decision_meta": meta, "rag_result": rag_result,
                "order_result": order_result, "aftersales_result": aftersales_result,
            }))
        except Exception:
            logger.warning("EVIDENCE_SINK_ERROR")

    def record(self, **kwargs):
        span = self.turn.start_child("analytics.record", "CHAIN")
        try:
            analytics_service.record_chat_turn(**kwargs)
        except Exception:
            span.end("error")
            logger.warning("CHAT_AUDIT_WRITE_ERROR")
        else:
            span.end()


class ShoppingAgentOrchestrator:
    """
    电商导购 Agent 核心状态机 (`chat_orchestrator.py`)：
      - 锁死有效上下文窗口 `context_window_limit = 272000`；
      - Jev System One 与预检索通过 `asyncio.gather` 异步并发执行；
      - 支持 `/v1/responses` & `/v1/chat/completions` (`deepseek-flash`) 原生多模态视觉识别与流式生成。
    """

    def __init__(
        self,
        jev_router: Optional[JevDecisionRouter] = None,
        rag_engine: Optional[MultimodalRAGEngine] = None,
        order_tools: Optional[DeterministicOrderTools] = None,
        strategy_injector: Optional[StrategyInjector] = None,
        llm_router: Optional[EWMALatencyRouter] = None,
        context_window_limit: Optional[int] = None,
    ) -> None:
        self.context_window_limit = (
            context_window_limit or settings.effective_context_window
        )
        self.jev_router = jev_router or JevDecisionRouter()
        self.rag_engine = rag_engine or MultimodalRAGEngine()
        self.order_tools = order_tools or get_order_tools()
        self.extractor = ConstraintExtractor()
        self.strategy_injector = strategy_injector or StrategyInjector(
            context_window_limit=self.context_window_limit
        )
        self.llm_router = llm_router or EWMALatencyRouter()
        self.mmsp_gateway = MMSPLLMGateway()
        self.memory_store = get_memory_store()
        self.supply_gate = CatalogSupplyGate(
            spec_registry=self.rag_engine.spec_registry,
            kg=self.rag_engine._get_kg(),
            catalog=self.rag_engine.catalog,
        )

        # 加载 60-SKU 图像指纹库 (image_manifest.json + ecommerce_catalog_60skus.json)，用于 0ms 精确识别在售商品原图及离线视觉兜底
        self._image_sha256_map: Dict[str, Dict[str, Any]] = {}
        try:
            catalog_sku_map: Dict[str, Dict[str, Any]] = {}
            if settings.catalog_path.exists():
                cat_obj = json.loads(settings.catalog_path.read_text(encoding="utf-8"))
                if isinstance(cat_obj, list):
                    skus_list = cat_obj
                elif isinstance(cat_obj, dict):
                    skus_list = cat_obj.get("products") or cat_obj.get("skus") or []
                else:
                    skus_list = []
                for p in skus_list:
                    if isinstance(p, dict) and p.get("sku_id"):
                        catalog_sku_map[str(p["sku_id"])] = p

            if settings.image_manifest_path.exists():
                manifest_obj = json.loads(
                    settings.image_manifest_path.read_text(encoding="utf-8")
                )
                entries = (
                    manifest_obj.get("images")
                    if isinstance(manifest_obj.get("images"), dict)
                    else manifest_obj
                )
                for sku_id, item in (entries or {}).items():
                    if isinstance(item, dict) and item.get("sha256"):
                        cat_p = catalog_sku_map.get(str(sku_id), {})
                        enriched = dict(item)
                        enriched.setdefault("sku_id", str(sku_id))
                        enriched.setdefault("title", cat_p.get("title", str(sku_id)))
                        enriched.setdefault("sub_category", cat_p.get("sub_category"))
                        self._image_sha256_map[str(item["sha256"])] = enriched
        except Exception as exc:
            logger.warning(f"[ShoppingAgentOrchestrator] 加载 image_manifest.json 失败: {exc}")

    async def _analyze_uploaded_image(
        self,
        image_base64: str,
        user_query: str,
        node: Optional[LLMGatewayNode],
        allow_remote_llm: bool = True,
    ) -> Dict[str, Any]:
        """
        V4.1 (deepseek-flash) 原生多模态视觉预解析：
          1. 若上传图片 SHA-256 命中 60-SKU 图像 Manifest，0ms 精准返回对应在售 SKU 与细分类目；
          2. 否则调用 V4.1 原生多模态接口提取结构化 JSON (scene_type, recognized_item, sub_category, visual_description, visual_keywords, related_category_tip)；
          3. 在离线模式或网络抖动时提供 100% 确定性降级识别。
        """
        raw_str = (image_base64 or "").strip()
        mime_type = "image/jpeg"
        raw_b64 = raw_str
        if raw_str.startswith("data:"):
            header, _, b64_part = raw_str.partition(",")
            raw_b64 = b64_part.strip()
            m = re.match(r"data:(image/(?:jpeg|jpg|png|webp));base64", header, flags=re.IGNORECASE)
            if m:
                mime_type = m.group(1).lower()
        data_url = f"data:{mime_type};base64,{raw_b64}"

        # Step A: 0ms 校验是否命中 60-SKU 官方商品图 SHA-256 指纹
        try:
            img_bytes = base64.b64decode(raw_b64)
            sha256_hex = hashlib.sha256(img_bytes).hexdigest()
            if sha256_hex in self._image_sha256_map:
                entry = self._image_sha256_map[sha256_hex]
                return {
                    "scene_type": "in_catalog_product",
                    "recognized_item": entry.get("title") or entry.get("sub_category") or "在售商品",
                    "matched_sku_id": entry.get("sku_id"),
                    "sub_category": entry.get("sub_category"),
                    "visual_description": entry.get("calibrated_visual_description") or "",
                    "visual_keywords": f"{entry.get('title', '')} {entry.get('sub_category', '')}".strip(),
                    "related_category_tip": "",
                    "data_url": data_url,
                    "vision_source": "manifest_sha256_exact",
                }
        except Exception:
            pass

        # Step B: 调用 MMSP (deepseek-flash) 原生多模态接口进行结构化视觉理解
        if allow_remote_llm and node is not None and node.api_key:
            vision_prompt = (
                "你是惠购官方首席选品顾问的原生视觉识别模块。请仔细观察用户上传的图片，并结合用户的文字提问："
                f"「{user_query}」\n"
                "惠购当前在售的 22 个细分类目英文 key 列表如下：\n"
                "- 3C数码：laptop_bag(笔记本电脑包), gan_charger(氮化镓快充头), mechanical_keyboard(机械键盘), "
                "nc_headphones(降噪耳机), power_bank(充电宝), usb_hub_cable(拓展坞), bone_conduction_earphone(骨传导运动耳机), "
                "smart_watch(智能运动手表), wireless_mouse(无线/电竞鼠标)\n"
                "- 换季服饰：hoodie(连帽卫衣), knit_cardigan(针织开衫), windbreaker(冲锋衣), cargo_pants(工装裤), tshirt(短袖T恤), "
                "sun_protection_clothing(户外防晒衣/防晒服)\n"
                "- 美妆个护：facial_cream(保湿面霜), amino_cleanser(氨基酸洁面), sunscreen(防晒霜), b5_serum(B5修护精华液), "
                "salicylic_pads(水杨酸棉片), lip_balm(润唇膏), toner_lotion(爽肤水/保湿水)\n\n"
                "请严格只输出一个合法的 JSON 对象（禁止输出 Markdown 代码块标记），字段如下：\n"
                "{\n"
                '  "scene_type": "in_catalog_product" | "out_of_catalog_product" | "aftersales_evidence" | "non_product_or_blurry",\n'
                '  "recognized_item": "识别出的具体物品中文名称",\n'
                '  "sub_category": "若 scene_type 为 in_catalog_product 则填写上述 22 个英文 key 之一，否则填 null",\n'
                '  "visual_description": "35~65字客观描述图中物品的外观结构与细节特征",\n'
                '  "visual_keywords": "2~4个核心中文检索词（空格分隔）",\n'
                '  "related_category_tip": "若为 out_of_catalog_product，给出一句与惠购在售品类自然联动的搭配建议"\n'
                "}"
            )
            parsed = await self.mmsp_gateway.analyze_image_mmsp(
                node=node,
                image_data_url=data_url,
                vision_prompt=vision_prompt,
            )
            if isinstance(parsed, dict):
                scene = str(parsed.get("scene_type") or "").strip()
                rec_item = str(parsed.get("recognized_item") or "图中物品").strip()
                sub_cat = parsed.get("sub_category")
                if isinstance(sub_cat, str):
                    sub_cat = sub_cat.strip()
                if sub_cat not in VALID_IN_CATALOG_SUB_CATEGORIES:
                    ext_probe = self.extractor.extract(f"{rec_item} {parsed.get('visual_keywords', '')}")
                    sub_cat = ext_probe.get("sub_category")

                if missing_item_keywords and any(kw in rec_item for kw in missing_item_keywords):
                    scene = "out_of_catalog_product"
                    sub_cat = None
                elif scene == "in_catalog_product" and not sub_cat:
                    scene = "out_of_catalog_product"
                elif sub_cat in VALID_IN_CATALOG_SUB_CATEGORIES and scene not in (
                    "aftersales_evidence",
                    "non_product_or_blurry",
                ):
                    scene = "in_catalog_product"

                if scene not in (
                    "in_catalog_product",
                    "out_of_catalog_product",
                    "aftersales_evidence",
                    "non_product_or_blurry",
                ):
                    scene = "in_catalog_product" if sub_cat else "out_of_catalog_product"

                return {
                    "scene_type": scene,
                    "recognized_item": rec_item,
                    "matched_sku_id": None,
                    "sub_category": sub_cat if scene == "in_catalog_product" else None,
                    "visual_description": str(parsed.get("visual_description") or "").strip(),
                    "visual_keywords": str(parsed.get("visual_keywords") or rec_item).strip(),
                    "related_category_tip": str(parsed.get("related_category_tip") or "").strip(),
                    "data_url": data_url,
                    "vision_source": "mmsp_native_multimodal",
                }

        # Step C: 离线确定性视觉降级（结合用户附加文本与特征词推断）
        q_text = (user_query or "").strip()
        if any(k in q_text for k in ("退货", "换货", "破损", "瑕疵", "保价", "价保", "差价", "ORD-")):
            return {
                "scene_type": "aftersales_evidence",
                "recognized_item": "订单与售后凭证图片",
                "matched_sku_id": None,
                "sub_category": None,
                "visual_description": "用户上传的售后或订单核验凭证图片",
                "visual_keywords": q_text,
                "related_category_tip": "",
                "data_url": data_url,
                "vision_source": "deterministic_offline_fallback",
            }

        ext_q = self.extractor.extract(q_text)
        if ext_q.get("sub_category"):
            return {
                "scene_type": "in_catalog_product",
                "recognized_item": q_text or ext_q["sub_category"],
                "matched_sku_id": None,
                "sub_category": ext_q["sub_category"],
                "visual_description": "根据您上传的商品图片与规格偏好匹配到的同品类款式",
                "visual_keywords": q_text,
                "related_category_tip": "",
                "data_url": data_url,
                "vision_source": "deterministic_offline_fallback",
            }

        supply_fb = self.supply_gate.evaluate(query=q_text, extracted=ext_q)
        if supply_fb.coverage == "out_of_catalog" and supply_fb.requested_entity:
            kw = supply_fb.requested_entity
            return {
                "scene_type": "out_of_catalog_product",
                "recognized_item": kw,
                "matched_sku_id": None,
                "sub_category": None,
                "visual_description": f"图中展示的「{kw}」实物外观细节清晰",
                "visual_keywords": kw,
                "related_category_tip": "如果您日常出行或居家还需要搭配 65W~100W 氮化镓快充头、磁吸充电宝、防风冲锋衣或温和护肤品，可以随时告诉我预算，我为您同场严选。",
                "data_url": data_url,
                "vision_source": "deterministic_offline_fallback",
            }

        return {
            "scene_type": "non_product_or_blurry",
            "recognized_item": "未识别出明确在售商品主体",
            "matched_sku_id": None,
            "sub_category": None,
            "visual_description": "图片画面未包含清晰的商品主体或规格参数标签",
            "visual_keywords": "",
            "related_category_tip": "",
            "data_url": data_url,
            "vision_source": "deterministic_offline_fallback",
        }

    def _trim_history_to_window(
        self,
        history: List[Dict[str, str]],
        reserved_tokens: int,
    ) -> tuple[List[Dict[str, str]], int]:
        """
        基于有效上下文窗口 `272K` 对多轮历史消息执行微压缩与窗口预算裁剪：
          返回裁剪后的历史列表与精确历史 Token 计数。
        """
        budget = max(self.context_window_limit - reserved_tokens - 4096, 2048)
        kept: List[Dict[str, str]] = []
        used_tokens = 0
        for msg in reversed(history or []):
            role = str(msg.get("role", "user"))
            content = str(msg.get("content", ""))
            t_cnt = count_tokens_exact(content) + 4
            if used_tokens + t_cnt > budget:
                break
            kept.append({"role": role, "content": content})
            used_tokens += t_cnt
        kept.reverse()
        return kept, used_tokens

    async def _stream_remote_responses_api(
        self,
        node: LLMGatewayNode,
        instructions: str,
        input_text: str,
        image_data_url: Optional[str] = None,
        timeout_sec: float = 18.0,
        messages_list: Optional[List[Dict[str, Any]]] = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """统一委托给 MMSP 网关执行异步流式生成。"""
        msgs = list(messages_list[1:] if (messages_list and messages_list[0].get('role') == 'system') else (messages_list or [{'role': 'user', 'content': input_text}]))
        async with aclosing(self.mmsp_gateway.stream_chat_mmsp(
            node=node,
            static_prefix=instructions,
            messages_list=msgs,
            image_data_url=image_data_url,
            timeout_sec=timeout_sec,
        )) as events:
            async for ev in events:
                yield ev

    async def stream_chat(
        self,
        query: str,
        session_id: str = "default-session",
        history: Optional[List[Dict[str, str]]] = None,
        refresh_jev: bool = False,
        allow_remote_llm: bool = True,
        allow_remote_embedding: bool = False,
        retrieval_mode: str = "hybrid_rrf",
        tenant_id: str = "platform_huigou",
        client_ip: str = "127.0.0.1",
        user_agent: str = "Mozilla/5.0",
        image_base64: Optional[str] = None,
        current_user: Optional[Dict[str, Any]] = None,
        strict_pbac: bool = False,
        user_id: Optional[str] = None,
        enable_long_term_memory: bool = True,
        enable_kg_reasoning: bool = True,
        evidence_sink: EvidenceSink | None = None,
    ) -> AsyncGenerator[str, None]:
        """
        执行全链路状态机并按序 yield 标准 SSE 帧：
          1. `event: decision_meta`
          2. `event: ui_cards`
          3. `event: text_delta`
          4. `event: followup_pills`
          5. `event: telemetry`
          6. `event: done`
        """
        turn = get_observer().begin_turn(attrs={"huigou.has_image": bool(image_base64)})
        observation = _ChatObservation(turn, evidence_sink)
        try:
            async with aclosing(self._stream_chat(
                observation, query, session_id, history, refresh_jev, allow_remote_llm,
                allow_remote_embedding, retrieval_mode, tenant_id, client_ip, user_agent,
                image_base64, current_user, strict_pbac, user_id, enable_long_term_memory,
                enable_kg_reasoning,
            )) as events:
                async for frame in events:
                    yield frame
        except BaseException as exc:
            observation.outcome = (
                "cancelled" if isinstance(exc, (asyncio.CancelledError, GeneratorExit)) else "error"
            )
            raise
        finally:
            turn.finish(observation.outcome)

    async def _stream_chat(
        self,
        observation: _ChatObservation,
        query: str,
        session_id: str = "default-session",
        history: Optional[List[Dict[str, str]]] = None,
        refresh_jev: bool = False,
        allow_remote_llm: bool = True,
        allow_remote_embedding: bool = False,
        retrieval_mode: str = "hybrid_rrf",
        tenant_id: str = "platform_huigou",
        client_ip: str = "127.0.0.1",
        user_agent: str = "Mozilla/5.0",
        image_base64: Optional[str] = None,
        current_user: Optional[Dict[str, Any]] = None,
        strict_pbac: bool = False,
        user_id: Optional[str] = None,
        enable_long_term_memory: bool = True,
        enable_kg_reasoning: bool = True,
    ) -> AsyncGenerator[str, None]:
        turn = observation.turn
        input_span = turn.start_child("guard.input_pii", "GUARDRAIL")
        t_start = time.perf_counter()
        ttft_ms: Optional[float] = None
        clean_query = (query or "").strip()
        has_image = bool(image_base64 and image_base64.strip())
        if not clean_query and has_image:
            clean_query = "请帮我识别这张图片中的商品并推荐合适的款式"

        # 阶段二双向 PII 脱敏金库：在送入 Prompt 和落盘前自动置换脱敏敏感手机、身份证、银行卡与姓名
        from app.core.security import global_pii_vault
        clean_query, pii_mapping = global_pii_vault.mask_text(clean_query, session_id=session_id)
        has_pii_masked = bool(pii_mapping)

        # SEC-07: 客户端回传的多轮 history 同样逐条执行角色白名单归一化、PII 脱敏与输入注入护栏校验
        conv_history: List[Dict[str, str]] = []
        for raw_msg in (history or []):
            if not isinstance(raw_msg, dict):
                continue
            h_role = str(raw_msg.get("role") or "user").strip().lower()
            if h_role not in ("user", "assistant"):
                h_role = "user"
            h_content_raw = str(raw_msg.get("content") or "")
            h_masked, h_pii = global_pii_vault.mask_text(h_content_raw, session_id=session_id)
            if h_pii:
                has_pii_masked = True
            if h_role == "user" and h_masked.strip():
                h_guard = ContentGuard.check_input(h_masked)
                if h_guard.action == GuardAction.BLOCK:
                    h_masked = "[已由安全护栏过滤的违规历史内容]"
            conv_history.append({"role": h_role, "content": h_masked})

        message_id = f"msg-{uuid.uuid4().hex[:12]}"

        # ====================================================================
        # Step 1: ContentGuard 输入安全护栏（零延迟同步拦截）
        # ====================================================================
        input_guard = ContentGuard.check_input(clean_query)
        emotion_sig = EmotionTracker.detect(conv_history, clean_query)
        entities = EntityTracker.extract(conv_history, clean_query)

        blocked = input_guard.action == GuardAction.BLOCK
        input_span.set_attributes({"huigou.guard.pii_count": len(pii_mapping),
                                   "huigou.guard.blocked": blocked})
        input_span.end("blocked" if blocked else "ok")
        if blocked:
            observation.outcome = "blocked"
            turn.set_attributes({"huigou.guard.blocked": True})
            # 话题衰减：物理斩断旧品类与商品缓存，杜绝越界/黑客探测后在后续轮次强推旧品类
            _SESSION_RECOMMENDED_CACHE.pop(session_id, None)
            # 输入触发 Prompt 注入或违法违禁词，Fail-Closed 安全阻断并输出完整 6 类 SSE 事件
            blocked_meta = {
                "message_id": message_id,
                "session_id": session_id,
                "tenant_id": tenant_id,
                "client_ip": client_ip,
                "primary_intent": "privacy_guard",
                "intent_confidence": 1.0,
                "confidence_tier": "high",
                "has_pii_masked": has_pii_masked,
                "pii_masked_count": len(pii_mapping),
                "intent_probabilities": {
                    "product_recommend": 0.0,
                    "order_query": 0.0,
                    "aftersales_qa": 0.0,
                    "privacy_guard": 1.0,
                    "chitchat": 0.0,
                },
                "need_rag": False,
                "need_rag_score": 0.0,
                "is_context_dependent": False,
                "handoff_guard": False,
                "handoff_guard_score": 0.0,
                "buying_readiness_raw": 0.0,
                "buying_readiness_score": 1.0,
                "decision_source": "content_guard_block",
                "fallback_triggered": False,
                "guard_category": input_guard.category,
                "extracted_constraints": {},
                "constraint_status": "none",
                "relaxation_reason": None,
                "sub_category": None,
                "jev_rtt_ms": 0.0,
                "has_image": has_image,
                "vision_recognized_item": None,
                "vision_scene_type": None,
            }
            empty_cards = {
                "product_cards": [],
                "price_explain_cards": [],
                "order_cards": [],
                "aftersales_card": None,
                "handoff_card": None,
            }
            yield format_sse_event("decision_meta", blocked_meta)
            yield format_sse_event("ui_cards", empty_cards)
            safe_msg = input_guard.safe_reply or "抱歉，您的请求触发了平台安全护栏，我是电商导购助手，很高兴为您提供选品与订单售后咨询。"
            ttft_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
            yield format_sse_event("text_delta", {"delta": safe_msg})
            yield format_sse_event(
                "followup_pills",
                {"pills": ["帮我推荐一款 20 元以内的 17 寸电脑包", "查下我的订单发货状态", "了解 7 天无理由退货规则"]},
            )
            prompt_pkg = self.strategy_injector.compile_prompt(
                user_query=clean_query,
                jev_decision=blocked_meta,
                guard_warning=input_guard.category,
            )
            align = prompt_pkg["alignment_metrics"]
            total_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
            blocked_telemetry = {
                "ttft_ms": ttft_ms,
                "total_rtt_ms": total_ms,
                "rag_retrieve_ms": 0.0,
                "jev_rtt_ms": 0.0,
                "index_mode": "none",
                "db_backend": self.rag_engine.db_backend,
                "recall_channels": {
                    "sub_category_pool": 0,
                    "hard_filtered": 0,
                    "bm25_hits": 0,
                    "pgvector_halfvec_hits": 0,
                    "relaxed_candidates": 0,
                },
                "prefix_cache_aligned": align["prefix_cache_aligned"],
                "static_prefix_md5": align["static_prefix_md5"],
                "static_prefix_tokens": 0,
                "dynamic_suffix_tokens": 0,
                "static_ratio_pct": align["static_ratio_pct"],
                "tokenizer": align["tokenizer"],
                "context_window_limit": self.context_window_limit,
                "history_tokens": 0,
                "jev_input_tokens": 0,
                "jev_output_tokens": 0,
                "jev_cache_hit": False,
                "llm_input_tokens": 0,
                "llm_output_tokens": 0,
                "llm_cached_tokens": 0,
                "gateway_node": "content_guard_shortcircuit",
                "circuit_breaker_state": self.llm_router.primary_node.breaker.state,
                "rtc_voice_enabled": settings.enable_rtc_voice,
                "has_image": has_image,
                "vision_recognized_item": None,
                "vision_scene_type": None,
            }
            blocked_telemetry.update(turn.telemetry())
            observation.evidence(blocked_meta, guard_passed=False, patch_action="block")
            yield format_sse_event("telemetry", blocked_telemetry)
            observation.record(
                message_id=message_id,
                session_id=session_id,
                tenant_id=tenant_id,
                client_ip=client_ip,
                user_agent=user_agent,
                user_query=clean_query,
                ai_response=safe_msg,
                decision_meta=blocked_meta,
                ui_cards=empty_cards,
                telemetry=blocked_telemetry,
            )
            yield format_sse_event("done", "[DONE]")
            return

        # ====================================================================
        # Step 2: 多模态视觉预解析 + 多轮上下文类目锁继承 + asyncio.gather 并发执行
        # ====================================================================
        yield format_sse_event("agent_status", {"status": "analyzing", "text": "惠购小助手正在理解您的需求与偏好..."})

        router_span = turn.start_child("router.jev_supply_gate", "CHAIN")
        current_ledger = self.memory_store.load_ledger(session_id)
        extracted = self.extractor.extract(clean_query)
        applied_prefs: List[str] = []
        if enable_long_term_memory and user_id:
            self.memory_store.extract_and_persist_preferences(user_id, clean_query, extracted)
            extracted, applied_prefs = self.memory_store.apply_user_preferences(user_id, extracted)

        vision_info: Optional[Dict[str, Any]] = None
        if has_image and image_base64:
            vision_info = await self._analyze_uploaded_image(
                image_base64=image_base64,
                user_query=clean_query,
                node=self.llm_router.select_node(),
                allow_remote_llm=allow_remote_llm,
            )
            if vision_info.get("scene_type") == "in_catalog_product":
                v_sub = vision_info.get("sub_category")
                if v_sub in VALID_IN_CATALOG_SUB_CATEGORIES:
                    extracted["sub_category"] = v_sub
                    extracted["matched_sub_categories"] = [v_sub]
                    extracted["sub_category_ambiguity"] = "none"

        # SSOT 供给覆盖三态门禁前置判定（先于历史类目继承，防止“想买电脑”误继承前轮耳机/键盘类目）
        early_supply = self.supply_gate.evaluate(
            query=clean_query,
            extracted=extracted,
            vision_info=vision_info,
        )
        has_missing_kw_in_current = early_supply.coverage == "out_of_catalog"

        # 多轮代词指代与候选比价锁定 (Pronoun & Candidate Context Locking)
        context_locking_directive = ""
        last_rec = get_session_last_recommendations(
            session_id=session_id,
            conv_history=conv_history,
            catalog=self.rag_engine.catalog,
        )

        is_sub_category_conflict = bool(
            extracted.get("excluded_sub_categories")
            and last_rec
            and last_rec.get("sub_category") in extracted.get("excluded_sub_categories")
        )

        # 若当前句未显式点名品类但命中了领域知识图谱场景（如“刷酸翻车修护皮肤屏障”），
        # 先解析场景蕴含与排除的子类目，避免上一轮无关类目（如 laptop_bag）覆写本轮场景推导
        kg_scene_implied_subs: List[str] = []
        kg_scene_excluded_subs: List[str] = []
        if enable_kg_reasoning and not extracted.get("sub_category"):
            try:
                _kg = self.rag_engine._get_kg()
                _cur_scenes = _kg.extract_scene_hits(
                    clean_query,
                    sub_category=None,
                    matched_sub_categories=extracted.get("matched_sub_categories") or None,
                )
                for _sid in _cur_scenes:
                    _ax = _kg.scene_axioms.get(_sid) or {}
                    for _mech in _ax.get("mechanisms") or ():
                        for _sc in _mech.get("implies_sub_categories") or ():
                            if _sc not in kg_scene_implied_subs:
                                kg_scene_implied_subs.append(_sc)
                        for _esc in _mech.get("excluded_sub_categories") or ():
                            if _esc not in kg_scene_excluded_subs:
                                kg_scene_excluded_subs.append(_esc)
            except Exception:
                pass

        def _is_compatible_with_kg_scene(candidate_sub: Optional[str]) -> bool:
            if not candidate_sub:
                return False
            if candidate_sub in kg_scene_excluded_subs:
                return False
            if kg_scene_implied_subs and candidate_sub not in kg_scene_implied_subs:
                return False
            return True

        effective_rag_query = clean_query

        # 检查是否为元对话纠错（如“怎么和上一轮不一样”、“卡片呢”）
        is_meta_correction = bool(
            last_rec
            and last_rec.get("product_cards")
            and META_CORRECTION_RE.search(clean_query)
        )

        # 导购激活态下的短词属性识别（如“通勤”、“换黑色”、“250元”），防止 Jev 判为 chitchat
        is_short_query = len(clean_query) <= 15
        hit_scenes = [sc for sc in COMMON_SCENE_VOCAB if sc in clean_query]
        hit_colors = [co for co in COMMON_COLOR_VOCAB if co in clean_query]
        is_relax_query, _ = CandidateLockManager.is_relaxation_query(clean_query)

        if (
            is_short_query
            and (hit_scenes or hit_colors or is_relax_query)
            and last_rec
            and last_rec.get("sub_category")
            and _is_compatible_with_kg_scene(last_rec.get("sub_category"))
        ):
            if not extracted.get("sub_category"):
                extracted["sub_category"] = last_rec["sub_category"]
                extracted["matched_sub_categories"] = [last_rec["sub_category"]]
                extracted["sub_category_ambiguity"] = "none"
            for sc in hit_scenes:
                if sc not in (extracted.get("soft_constraints") or []):
                    extracted.setdefault("soft_constraints", []).append(sc)
            effective_rag_query = f"{last_rec['sub_category']} {clean_query}"

        # 单品精准点名识别（如“漫步者 W820NB”，触发单品聚焦，严禁混入竞品）
        matched_single_sku_id = None
        q_upper = clean_query.upper().replace(" ", "")
        for s in self.rag_engine.catalog:
            title_clean = s.get("title", "").upper().replace(" ", "")
            brand_clean = s.get("brand", "").upper().replace(" ", "")
            sid = s.get("sku_id")
            aliases = [brand_clean + title_clean, title_clean]
            if "W820NB" in title_clean:
                aliases.extend(["W820NB", "漫步者W820NB", "漫步者耳机"])
            if "V98" in title_clean:
                aliases.extend(["V98", "VGNV98", "V98键盘"])
            for al in aliases:
                if len(al) >= 4 and al in q_upper:
                    matched_single_sku_id = sid
                    break
            if matched_single_sku_id:
                break

        # 检查跨轮品类跃迁跳转 (Category Shift Guard，含领域知识图谱隐式场景跃迁)
        curr_sub = extracted.get("sub_category")
        prev_sub = last_rec.get("sub_category") if last_rec else None
        is_scene_category_shift = bool(
            prev_sub
            and not curr_sub
            and not _is_compatible_with_kg_scene(prev_sub)
        )
        is_category_shift = bool((curr_sub and prev_sub and curr_sub != prev_sub) or is_scene_category_shift)
        if is_category_shift:
            # 用户主动切换品类或命中跨品类图谱场景，前序推荐快照主动失效，杜绝旧品类 SKU 污染本轮
            last_rec = None

        # 检查是否满足代词追问或比价追问（若当前句明确指向未上架新品类，不触发旧品锁定）
        if (
            last_rec
            and last_rec.get("recommended_skus")
            and not is_sub_category_conflict
            and not is_category_shift
            and not has_missing_kw_in_current
        ):
            rec_skus = last_rec["recommended_skus"]
            prev_sub = last_rec.get("sub_category")

            # 场景 A: 单品代词追问现货/物流/参数（例如“这款包有现货吗？一般从哪发货、几天能到”）
            if _PRONOUN_INQUIRY_RE.search(clean_query):
                target_sku_id = rec_skus[0]
                locked_item = self.rag_engine.sku_by_id.get(target_sku_id)
                if locked_item:
                    extracted["locked_sku_ids"] = [target_sku_id]
                    if prev_sub:
                        extracted["sub_category"] = prev_sub
                        extracted["matched_sub_categories"] = [prev_sub]
                        extracted["sub_category_ambiguity"] = "none"
                    wh_city = locked_item.get("warehouse_city", "广州自营数码仓")
                    sla = locked_item.get("shipping_sla_hours", 24)
                    inv = "现货在库" if locked_item.get("inventory_status") == "in_stock" else "少量现货"
                    context_locking_directive = (
                        f"\n【单品追问指代锁定】：用户使用代词追问前序推荐的款式【{locked_item['title']} ({target_sku_id})】。"
                        f"该商品真实库存状态为【{inv}】，发货仓为【{wh_city}】，"
                        f"发货履约承诺为【承诺 {sla} 小时内揽收发货，主流城市通常 2~3 天送达】。请直接基于该款式真源数据回答，严禁更换为全库其他无关款式！\n"
                    )

            # 场景 B: 比较/更便宜追问（例如“那个更便宜的呢？”）
            elif _CHEAPER_INQUIRY_RE.search(clean_query):
                cand_items = [
                    self.rag_engine.sku_by_id[sid]
                    for sid in rec_skus
                    if sid in self.rag_engine.sku_by_id
                ]
                if cand_items:
                    cand_items.sort(key=lambda x: float(x.get("final_price", 0)))
                    cheapest_item = cand_items[0]
                    cheaper_skus = [c["sku_id"] for c in cand_items]
                    extracted["locked_sku_ids"] = cheaper_skus
                    if prev_sub:
                        extracted["sub_category"] = prev_sub
                        extracted["matched_sub_categories"] = [prev_sub]
                        extracted["sub_category_ambiguity"] = "none"
                    effective_rag_query = f"{prev_sub or ''} 便宜 性价比".strip()
                    cand_summary_lines = "\n".join(
                        f"- {c['title']} ({c['sku_id']}): 到手价 ¥{float(c['final_price']):.1f}"
                        for c in cand_items
                    )
                    context_locking_directive = (
                        "\n【多轮候选比价确定性指令】：用户正在追问前序推荐中更便宜的款式。"
                        f"前序推荐候选商品到手价分别为：\n{cand_summary_lines}\n"
                        f"★ 必须直接说明其中最便宜的款式为【{cheapest_item['title']}】（到手价 ¥{float(cheapest_item['final_price']):.1f}）；"
                        "严禁颠倒价格高低，严禁声称更高价格的款式是当前推荐中最便宜的！\n"
                    )

            # 场景 C: 序数代词追问（如“第一款”、“第二款”）
            elif _ORDINAL_INQUIRY_RE.search(clean_query):
                m_ord = _ORDINAL_INQUIRY_RE.search(clean_query)
                ord_char = m_ord.group(1) or m_ord.group(2) or m_ord.group(3) or "1"
                ord_idx = 1 if ord_char in ("二", "两", "2") else 0
                if ord_char in ("三", "3"):
                    ord_idx = 2
                target_sku_id = rec_skus[ord_idx] if ord_idx < len(rec_skus) else rec_skus[0]
                locked_item = self.rag_engine.sku_by_id.get(target_sku_id)
                if locked_item:
                    extracted["locked_sku_ids"] = [target_sku_id]
                    if prev_sub:
                        extracted["sub_category"] = prev_sub
                        extracted["matched_sub_categories"] = [prev_sub]
                        extracted["sub_category_ambiguity"] = "none"
                    effective_rag_query = f"{prev_sub or ''} {clean_query}".strip()
                    context_locking_directive = (
                        f"\n【序数款式指代锁定】：用户追问前序第 {ord_idx + 1} 款商品【{locked_item['title']} ({target_sku_id})】。"
                        f"请直接围绕该款式的规格、价格与物流时效进行答复，严禁漂移到其他无关商品！\n"
                    )

        # 若当前追问未命中单品锁定且省略了商品名，自动从最近的历史对话轮次继承 sub_category 类目锁与软约束
        if not extracted.get("locked_sku_ids"):
            if vision_info and vision_info.get("scene_type") == "in_catalog_product":
                effective_rag_query = (
                    f"{vision_info.get('recognized_item', '')} "
                    f"{vision_info.get('visual_keywords', '')} "
                    f"{clean_query}"
                ).strip()
            elif (
                not extracted.get("sub_category")
                and not has_missing_kw_in_current
                and early_supply.coverage != "ambiguous_explore"
                and (conv_history or last_rec)
            ):
                # 优先继承最近一轮真实活跃推荐的类目（兼容前轮由 KG 场景推导出的类目，避免跨回更早话题）
                if last_rec and last_rec.get("sub_category") and _is_compatible_with_kg_scene(last_rec.get("sub_category")):
                    inherited_sub = last_rec["sub_category"]
                    if inherited_sub not in (extracted.get("excluded_sub_categories") or []):
                        extracted["sub_category"] = inherited_sub
                        extracted["matched_sub_categories"] = [inherited_sub]
                        extracted["sub_category_ambiguity"] = "none"
                        effective_rag_query = f"{inherited_sub} {clean_query}"
                if not extracted.get("sub_category") and conv_history:
                    user_hist = [m for m in reversed(conv_history) if m.get("role") == "user"]
                    all_hist = user_hist + [m for m in reversed(conv_history) if m.get("role") != "user"]
                    for h_msg in all_hist:
                        h_text = str(h_msg.get("content") or "").strip()
                        if not h_text:
                            continue
                        h_ext = self.extractor.extract(h_text)
                        if h_ext.get("sub_category"):
                            inherited_sub = h_ext["sub_category"]
                            if inherited_sub in (extracted.get("excluded_sub_categories") or []):
                                continue
                            if not _is_compatible_with_kg_scene(inherited_sub):
                                continue
                            extracted["sub_category"] = inherited_sub
                            extracted["matched_sub_categories"] = [inherited_sub]
                            extracted["sub_category_ambiguity"] = "none"
                            effective_rag_query = f"{inherited_sub} {clean_query}"

                            # 继承历史对话中的软约束偏好（不强锁上一轮已冲突的硬规格，使放宽预算后能正常筛出同品类候选）
                            if h_msg.get("role") == "user":
                                for sc in h_ext.get("soft_constraints") or []:
                                    if sc not in (extracted.get("soft_constraints") or []):
                                        extracted.setdefault("soft_constraints", []).append(sc)
                            break
                        # 若较新的一轮用户提问虽未显式写类目词但命中了领域知识图谱场景，以此场景作为话题边界，
                        # 禁止穿透该轮去继承更早轮次的无关类目（如从刷酸穿透回第 1 轮电脑包）
                        if enable_kg_reasoning and h_msg.get("role") == "user":
                            try:
                                _h_kg = self.rag_engine._get_kg()
                                _h_scenes = _h_kg.extract_scene_hits(h_text, sub_category=None)
                                _h_imp: List[str] = []
                                for _hsid in _h_scenes:
                                    for _hm in (_h_kg.scene_axioms.get(_hsid) or {}).get("mechanisms") or ():
                                        for _hsc in _hm.get("implies_sub_categories") or ():
                                            if _hsc not in _h_imp:
                                                _h_imp.append(_hsc)
                                if _h_imp:
                                    compat_imp = [sc for sc in _h_imp if _is_compatible_with_kg_scene(sc) and sc not in (extracted.get("excluded_sub_categories") or [])]
                                    if compat_imp:
                                        extracted["sub_category"] = compat_imp[0]
                                        extracted["matched_sub_categories"] = compat_imp
                                        extracted["sub_category_ambiguity"] = "none" if len(compat_imp) == 1 else "multi_sub_category"
                                        effective_rag_query = f"{compat_imp[0]} {clean_query}"
                                    break
                            except Exception:
                                pass

        # 若历史继承注入了 sub_category 或命中单品锁定，复核一次供给门禁
        supply_decision = self.supply_gate.evaluate(
            query=clean_query,
            extracted=extracted,
            vision_info=vision_info,
            matched_single_sku_id=matched_single_sku_id,
            has_locked_skus=bool(extracted.get("locked_sku_ids")),
        )

        yield format_sse_event("agent_status", {"status": "retrieving", "text": "惠购小助手正在检索自营库存与履约时效..."})

        router_span.set_attributes({"huigou.supply.coverage": supply_decision.coverage})
        rag_pre_task = None
        jev_task = asyncio.create_task(self.jev_router.evaluate_async(
            state=clean_query, messages=conv_history, refresh=refresh_jev,
        ))
        try:
            if supply_decision.coverage == "in_catalog":
                rag_span = turn.start_child("retriever.multimodal_rag_kg", "RETRIEVER")
                rag_pre_task = asyncio.create_task(self.rag_engine.search_async(
                    query=effective_rag_query, extracted_constraints=extracted,
                    mode=retrieval_mode, allow_remote_embedding=allow_remote_embedding,
                    enable_kg_reasoning=enable_kg_reasoning,
                ))
                jev_decision, pre_rag_result = await asyncio.gather(jev_task, rag_pre_task)
                rag_span.set_attributes({
                    "huigou.rag.count": len((pre_rag_result or {}).get("product_cards") or [])
                })
                rag_span.end()
            else:
                jev_decision = await jev_task
                pre_rag_result = None
            router_span.end()
        except BaseException:
            tasks = [task for task in (jev_task, rag_pre_task) if task is not None]
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

        # 元对话纠错覆盖：若为质疑推荐或卡片丢失，100% 恢复上一轮快照，不重新检索
        if is_meta_correction and last_rec and last_rec.get("product_cards"):
            primary_intent = "product_recommend"
            jev_decision["primary_intent"] = "product_recommend"
            jev_decision["need_rag"] = True
            pre_rag_result = {
                "product_cards": list(last_rec["product_cards"]),
                "price_explain_cards": list(last_rec.get("price_explain_cards") or []),
                "constraint_status": "satisfied",
                "relaxation_reason": None,
                "sub_category": last_rec.get("sub_category"),
            }
        elif is_short_query and (hit_scenes or hit_colors or is_relax_query) and last_rec and last_rec.get("sub_category"):
            if jev_decision.get("primary_intent") == "chitchat":
                jev_decision["primary_intent"] = "product_recommend"
                jev_decision["need_rag"] = True

        # 若上传图片命中了 60-SKU 原图 SHA-256 指纹且 pre_rag_result 有商品卡，确保对应同款排在首位
        if (
            vision_info
            and vision_info.get("matched_sku_id")
            and pre_rag_result
            and pre_rag_result.get("product_cards")
        ):
            target_sku_id = vision_info["matched_sku_id"]
            cards = list(pre_rag_result["product_cards"])
            cards.sort(key=lambda c: 0 if c.get("sku_id") == target_sku_id else 1)
            pre_rag_result["product_cards"] = cards

        # 合并本地情绪护栏与隐私试探信号（不覆盖明确的查单与售后业务流）
        primary_intent = jev_decision["primary_intent"]
        if input_guard.category == "privacy_probe" and primary_intent not in ("order_query", "aftersales_qa"):
            primary_intent = "privacy_guard"

        # 上下文历史追溯意图短路（“我刚才问你什么”、“上面推荐过什么”）
        if _CONTEXT_RECALL_PATTERNS.search(clean_query) or primary_intent == INTENT_CONTEXT_RECALL:
            primary_intent = INTENT_CONTEXT_RECALL
            jev_decision["primary_intent"] = INTENT_CONTEXT_RECALL
            jev_decision["need_rag"] = False
            pre_rag_result = None

        handoff_guard = bool(
            jev_decision.get("handoff_guard", False) or emotion_sig.trigger_handoff
        )
        jev_decision["primary_intent"] = primary_intent
        jev_decision["handoff_guard"] = handoff_guard

        # ====================================================================
        # Step 3: 按意图与视觉场景路由至多模态 RAG、确定性订单查询、售后核验或「缺货品类心愿单钩子」
        # ====================================================================
        rag_result: Optional[Dict[str, Any]] = None
        order_result: Optional[Dict[str, Any]] = None
        aftersales_result: Optional[Dict[str, Any]] = None
        missing_stock_reply_msg: Optional[str] = None
        wishlist_card: Optional[Dict[str, Any]] = None

        has_product_constraints = bool(
            extracted.get("sub_category")
            or extracted.get("matched_sub_categories")
            or extracted.get("hard_constraints")
            or extracted.get("soft_constraints")
        )

        detected_missing_item: Optional[str] = None
        complement_pills_override: List[str] = []
        if vision_info:
            v_scene = vision_info.get("scene_type")
            if v_scene == "aftersales_evidence":
                primary_intent = "aftersales_qa"
                jev_decision["primary_intent"] = "aftersales_qa"
            elif v_scene == "out_of_catalog_product":
                detected_missing_item = vision_info.get("recognized_item") or "图中商品"
            elif v_scene == "in_catalog_product":
                primary_intent = "product_recommend"
                jev_decision["primary_intent"] = "product_recommend"
                jev_decision["need_rag"] = True
                has_product_constraints = True
            elif v_scene == "non_product_or_blurry":
                primary_intent = "chitchat"
                jev_decision["primary_intent"] = "chitchat"
                jev_decision["need_rag"] = False
                has_product_constraints = False

        # 若未由视觉/查单/售后/隐私/人工/回溯拦截，采纳 CatalogSupplyGate 或 RAG Abstention Gate 缺货判定
        is_special_flow = bool(
            primary_intent in ("order_query", "aftersales_qa", "privacy_guard", INTENT_CONTEXT_RECALL)
            or handoff_guard
            or (vision_info and vision_info.get("scene_type") == "non_product_or_blurry")
        )
        if not detected_missing_item and not is_special_flow:
            if supply_decision.coverage == "out_of_catalog" and supply_decision.requested_entity:
                detected_missing_item = supply_decision.requested_entity
                complement_pills_override = list(supply_decision.complement_pills or [])
            elif (
                pre_rag_result
                and pre_rag_result.get("coverage_status") == "out_of_catalog"
                and pre_rag_result.get("requested_entity")
            ):
                detected_missing_item = str(pre_rag_result["requested_entity"])
                complement_pills_override = list(pre_rag_result.get("complement_pills") or [])

        missing_order_reply_msg: Optional[str] = None
        tool_span = (turn.start_child("tool.order_aftersales", "TOOL")
                     if primary_intent in ("order_query", "aftersales_qa") else None)
        if primary_intent == "order_query":
            order_result = observation.tool(
                self.order_tools.query_order_status,
                order_id=entities.get("order_id"),
                query_text=clean_query,
                current_user=current_user,
                strict_pbac=strict_pbac,
            )
            if order_result and order_result.get("forbidden"):
                missing_order_reply_msg = (
                    "【安全拦截】抱歉，您无权查询其他用户的订单物流信息。请登录对应购买账号或提供您本人的订单编号。"
                )
                order_result = None
            elif not order_result or not order_result.get("found"):
                missing_order_reply_msg = (
                    "为了帮您准确核实订单与最新物流轨迹，请提供您的**订单编号（以 ORD- 开头，如 ORD-20261001-XXX）**，"
                    "或告知您购买的具体商品名称。"
                )
                order_result = None
        elif primary_intent == "aftersales_qa":
            aftersales_result = observation.tool(
                self.order_tools.evaluate_aftersales_eligibility,
                order_id=entities.get("order_id"),
                query_text=clean_query,
                current_user=current_user,
                strict_pbac=strict_pbac,
            )
            if aftersales_result and aftersales_result.get("forbidden"):
                missing_order_reply_msg = (
                    "【安全拦截】抱歉，您无权核验或申请其他用户的订单售后。请登录对应购买账号或提供您本人的订单编号。"
                )
                aftersales_result = None
                order_result = None
            elif aftersales_result and aftersales_result.get("found"):
                order_result = observation.tool(
                    self.order_tools.query_order_status,
                    order_id=aftersales_result.get("order_id") or entities.get("order_id"),
                    query_text=clean_query,
                    current_user=current_user,
                    strict_pbac=strict_pbac,
                )
            else:
                missing_order_reply_msg = (
                    "为了帮您准确核实 7 天无理由退货（168h）或 15 天价保（360h）退差资格，"
                    "请提供您的**订单编号（以 ORD- 开头，如 ORD-20261001-XXX）**，或告知您需要办理售后的具体商品名称。"
                )
                aftersales_result = None
                order_result = None
        elif detected_missing_item:
            # 切换至未上架缺货品类：物理斩断旧品类会话推荐缓存，杜绝后续轮次强推旧配件
            _SESSION_RECOMMENDED_CACHE.pop(session_id, None)
            primary_intent = "product_recommend"
            jev_decision["primary_intent"] = "product_recommend"
            hook_rec = analytics_service.record_wishlist_hook(
                missing_item=detected_missing_item,
                user_query=clean_query,
                session_id=session_id,
                client_ip=client_ip,
                user_subscribed=False,
            )
            wishlist_card = {
                "card_type": "wishlist_card",
                "hook_id": hook_rec.get("hook_id", "wish-live"),
                "missing_item": detected_missing_item,
                "query": clean_query,
                "title": f"暂无「{detected_missing_item}」在售商品",
                "subtitle": (
                    "已通过 V4.1 视觉识别提取商品特征，点击下方按钮一键登记到货提醒"
                    if vision_info
                    else "我们会尽快安排采买上架，点击下方按钮登记到货提醒"
                ),
                "budget_options": ["¥100以内", "¥100-300", "¥300-800", "¥800以上"],
                "request_count": int(hook_rec.get("request_count") or 1),
                "status": hook_rec.get("status", "pending"),
            }
            rag_result = None
            if not vision_info:
                comp_hint = (
                    "如果您已有设备需要配套配件（如下方快捷入口），我也可以立即帮您挑选。"
                    if complement_pills_override
                    else ""
                )
                missing_stock_reply_msg = (
                    f"抱歉，惠购官方自营库目前暂未上架「{detected_missing_item}」品类，暂不支持该整机/品类的在线选品。"
                    f"您可以点击下方【缺货心愿单】卡片一键登记到货提醒，补货上架后第一时间通知您。{comp_hint}"
                )
        elif primary_intent == INTENT_CONTEXT_RECALL:
            # 彻底置空商品检索，防止在回顾历史时胡乱召回洗面奶等无关商品
            rag_result = None
            pre_rag_result = None
        elif supply_decision.coverage == "ambiguous_explore":
            # 泛探索/送礼需求不强行硬推随机商品，交由 LLM 基于 SSOT 在售目录清单做温和澄清
            rag_result = None
        elif (
            primary_intent == "product_recommend"
            or (jev_decision.get("need_rag") and primary_intent not in ("privacy_guard", "chitchat", "order_query", "aftersales_qa", INTENT_CONTEXT_RECALL))
        ) and (has_product_constraints or (pre_rag_result and pre_rag_result.get("product_cards"))):
            rag_result = pre_rag_result

            # 候选集集合代数锁定 (CandidateLockManager)
            raw_pre_cards = list(rag_result["product_cards"]) if (rag_result and rag_result.get("product_cards")) else []
            if last_rec and last_rec.get("product_cards") and rag_result and rag_result.get("product_cards"):
                reconciled_cards, diff_meta = CandidateLockManager.reconcile_candidates(
                    current_query=clean_query,
                    previous_cards=last_rec["product_cards"],
                    new_retrieved_cards=rag_result["product_cards"],
                    constraints=extracted,
                    matched_single_sku_id=matched_single_sku_id,
                    is_meta_correction=is_meta_correction,
                )
                rag_result["product_cards"] = reconciled_cards
            elif matched_single_sku_id and rag_result and rag_result.get("product_cards"):
                target_cards = [c for c in rag_result["product_cards"] if c.get("sku_id") == matched_single_sku_id]
                if target_cards:
                    rag_result["product_cards"] = target_cards

            # 视觉原图 SHA-256 指纹命中同款时，在保留横评候选的前提下稳定置顶该同款
            if vision_info and vision_info.get("matched_sku_id") and rag_result and rag_result.get("product_cards"):
                v_sid = vision_info["matched_sku_id"]
                cur_cards = list(rag_result["product_cards"])
                v_card = next((c for c in cur_cards if c.get("sku_id") == v_sid), None) or next(
                    (c for c in raw_pre_cards if c.get("sku_id") == v_sid), None
                )
                if v_card is not None:
                    rag_result["product_cards"] = (
                        [v_card] + [c for c in cur_cards if c.get("sku_id") != v_sid]
                    )[: CandidateLockManager.DEFAULT_CAPACITY]

            # 单品现货/发货/库存问询聚焦：只保留锁定款式
            is_single_item_fulfillment_query = (
                any(k in clean_query for k in ("现货", "发货", "几天到", "到货", "发货地", "库存"))
                and any(k in clean_query for k in ("这款", "这个", "此款", "该款", "包", "宝贝", "商品"))
            )
            if is_single_item_fulfillment_query and rag_result and rag_result.get("product_cards"):
                rag_result["product_cards"] = rag_result["product_cards"][:1]

            # 统一派生卡片与追问与最终 product_cards 100% 顺序同步（价格卡、权衡对比卡、top_skus 与首推追问词）
            if rag_result and rag_result.get("product_cards") is not None:
                final_cards = rag_result["product_cards"]
                final_ids = [c.get("sku_id") for c in final_cards if c.get("sku_id")]
                old_pe_map = {
                    pc.get("sku_id"): pc
                    for pc in (rag_result.get("price_explain_cards") or [])
                    if isinstance(pc, dict) and pc.get("sku_id")
                }
                from app.services.multimodal_rag import build_price_explain_card
                from app.reasoning.tradeoff_engine import build_tradeoff_card
                synced_pe = []
                for sid in final_ids:
                    if sid in old_pe_map:
                        synced_pe.append(old_pe_map[sid])
                    elif sid in self.rag_engine.sku_by_id:
                        synced_pe.append(build_price_explain_card(self.rag_engine.sku_by_id[sid]))
                rag_result["price_explain_cards"] = synced_pe
                rag_result["top_skus"] = [
                    self.rag_engine.sku_by_id[sid] for sid in final_ids if sid in self.rag_engine.sku_by_id
                ]
                eff_sub_for_tc = rag_result.get("sub_category") or (
                    final_cards[0].get("sub_category") if final_cards else None
                )
                rag_result["tradeoff_card"] = (
                    build_tradeoff_card(final_cards, self.rag_engine.spec_registry, sub_category=eff_sub_for_tc)
                    if len(final_cards) >= 2
                    else None
                )
                if final_cards and rag_result.get("followup_pills"):
                    top_prefix = f"看 {final_cards[0]['title'][:12]} 的详细参数"
                    rag_result["followup_pills"] = [
                        (top_prefix if (isinstance(pl, str) and pl.startswith("看 ") and pl.endswith("的详细参数")) else pl)
                        for pl in rag_result["followup_pills"]
                    ]

        if tool_span is not None:
            tool_span.set_attributes({"huigou.tool.count": sum(observation.counts.values())})
            tool_span.end()
        turn.set_attributes({"huigou.primary_intent": primary_intent})

        # ====================================================================
        # Step 4: 发送 SSE 事件 1 —— `event: decision_meta`
        # ====================================================================
        constraint_status = (
            rag_result["constraint_status"] if rag_result else "none"
        )
        relaxation_reason = (
            rag_result.get("relaxation_reason") if rag_result else None
        )
        sub_category = (
            rag_result.get("sub_category")
            if rag_result
            else extracted.get("sub_category")
        )

        product_cards_list = rag_result["product_cards"] if rag_result else []
        # 当多子类目 KG 场景推导产出了一致或明确的候选卡片类目时，回填有效活动子类目供账本与 Trace 使用
        if not sub_category and product_cards_list:
            card_subs = [c.get("sub_category") for c in product_cards_list if c.get("sub_category")]
            if card_subs:
                sub_category = card_subs[0]

        ledger_constraints = dict(extracted)
        if sub_category:
            ledger_constraints["sub_category"] = sub_category
        if detected_missing_item:
            ledger_constraints["sub_category"] = None
            ledger_constraints["_force_category_reset"] = True
        elif is_scene_category_shift or (
            current_ledger is not None
            and current_ledger.locked_sub_category
            and not _is_compatible_with_kg_scene(current_ledger.locked_sub_category)
        ):
            ledger_constraints["_force_category_reset"] = True
        if ledger_constraints.get("max_price") is not None and "budget_max" not in ledger_constraints:
            ledger_constraints["budget_max"] = ledger_constraints["max_price"]
        if isinstance(ledger_constraints.get("excluded_specs"), dict):
            ledger_constraints["excluded_specs"] = [
                f"{k}!={v}" for k, vals in ledger_constraints["excluded_specs"].items() for v in (vals or [])
            ]
        num_specs = dict(ledger_constraints.get("numeric_specs") or {})
        for sc in ledger_constraints.get("spec_constraints") or []:
            if isinstance(sc, dict) and sc.get("key") and sc.get("key") != "final_price":
                num_specs[sc["key"]] = f"{sc.get('op', '')}{sc.get('value')}"
        ledger_constraints["numeric_specs"] = num_specs
        session_ledger = HierarchicalContextHarness.evolve_ledger(
            current_ledger=current_ledger,
            session_id=session_id,
            current_query=clean_query,
            detected_intent=primary_intent,
            extracted_constraints=ledger_constraints,
            recommended_cards=product_cards_list,
            handoff_flag=handoff_guard,
        )
        self.memory_store.save_ledger(
            session_id=session_id,
            ledger=session_ledger,
            turn_digest={
                "turn": session_ledger.turn_count,
                "query": clean_query[:80],
                "intent": primary_intent,
                "sub_category": sub_category or session_ledger.locked_sub_category,
                "budget_max": session_ledger.budget_max,
                "top_skus": [c.get("sku_id") for c in product_cards_list[:3] if c.get("sku_id")],
            },
        )

        decision_meta_payload = {
            "message_id": message_id,
            "session_id": session_id,
            "tenant_id": "platform_huigou",
            "user_id": user_id,
            "applied_preferences": applied_prefs,
            "client_ip": client_ip,
            "primary_intent": primary_intent,
            "intent_confidence": jev_decision.get("intent_confidence", 1.0),
            "confidence_tier": jev_decision.get("confidence_tier", "high"),
            "has_pii_masked": has_pii_masked,
            "pii_masked_count": len(pii_mapping),
            "clarification_needed": bool(jev_decision.get("clarification_needed", False)),
            "intent_probabilities": jev_decision.get("intent_probabilities", {}),
            "need_rag": bool(jev_decision.get("need_rag", False)),
            "need_rag_score": jev_decision.get("need_rag_score", 0.0),
            "is_context_dependent": bool(jev_decision.get("is_context_dependent", False)),
            "handoff_guard": handoff_guard,
            "handoff_guard_score": jev_decision.get("handoff_guard_score", 0.0),
            "buying_readiness_raw": jev_decision.get("buying_readiness_raw", 2.0),
            "buying_readiness_score": jev_decision.get("buying_readiness_score", 3.0),
            "decision_source": jev_decision.get("decision_source", "local_rule_fallback"),
            "fallback_triggered": bool(jev_decision.get("fallback_triggered", False)),
            "fallback_reason": jev_decision.get("fallback_reason"),
            "emotion_type": emotion_sig.emotion_type,
            "extracted_constraints": {
                "sub_category": sub_category,
                "max_price": extracted.get("max_price"),
                "hard_constraints": extracted.get("hard_constraints", []),
                "excluded_specs": extracted.get("excluded_specs", {}),
            },
            "constraint_status": constraint_status,
            "relaxation_reason": relaxation_reason,
            "jev_rtt_ms": jev_decision.get("jev_rtt_ms", 0.0),
            "has_image": bool(vision_info),
            "vision_recognized_item": (
                vision_info.get("recognized_item") if vision_info else None
            ),
            "vision_scene_type": (
                vision_info.get("scene_type") if vision_info else None
            ),
            "decision_ledger": session_ledger.to_dict(),
        }
        yield format_sse_event("decision_meta", decision_meta_payload)

        # ====================================================================
        # Step 5: 发送 SSE 事件 2 —— `event: ui_cards`
        # ====================================================================
        handoff_card = None
        if handoff_guard:
            handoff_card = {
                "card_type": "handoff_card",
                "title": "高级售后维权专员绿色通道已开启",
                "priority": "P0_URGENT",
                "reason": emotion_sig.strategy_hint.strip() or "触发高优维权转人工阈值 (handoff_guard >= 0.8)",
                "specialist_queue": "VIP_AFTERSALES_DESK",
                "sla_promise": "人工专员将在 15 秒内优先接入处理您的诉求",
            }

        # 阶段三来源溯源卡片 (Citations)
        citations_list = []
        if rag_result and rag_result.get("product_cards"):
            for idx, pc in enumerate(rag_result["product_cards"]):
                citations_list.append({
                    "citation_index": idx + 1,
                    "marker": f"[^{idx + 1}]",
                    "sku_id": pc.get("sku_id"),
                    "title": pc.get("title") or pc.get("sku_title"),
                    "source": "platform_catalog_v2026",
                })

        ui_cards_payload = {
            "product_cards": rag_result["product_cards"] if rag_result else [],
            "price_explain_cards": rag_result["price_explain_cards"] if rag_result else [],
            "citations": citations_list,
            "order_cards": (
                [order_result["order_card"]]
                if (order_result and order_result.get("order_card"))
                else []
            ),
            "aftersales_card": (
                aftersales_result["aftersales_card"]
                if (aftersales_result and aftersales_result.get("aftersales_card"))
                else None
            ),
            "arbitration_card": (
                aftersales_result["aftersales_card"].get("arbitration")
                if (aftersales_result and aftersales_result.get("aftersales_card"))
                else None
            ),
            "handoff_card": handoff_card,
            "wishlist_card": wishlist_card,
            "kg_reasoning_card": rag_result.get("kg_reasoning_card") if rag_result else None,
            "tradeoff_card": rag_result.get("tradeoff_card") if rag_result else None,
        }
        yield format_sse_event("ui_cards", ui_cards_payload)

        # 记录本轮推荐至会话缓存，供后续代词追问与比价快速继承
        if rag_result and rag_result.get("product_cards"):
            _SESSION_RECOMMENDED_CACHE[session_id] = {
                "recommended_skus": [c["sku_id"] for c in rag_result["product_cards"] if c.get("sku_id")],
                "product_cards": rag_result["product_cards"],
                "sub_category": sub_category or extracted.get("sub_category"),
                "primary_intent": primary_intent,
                "user_query": clean_query,
            }

        # ====================================================================
        # Step 6: 编译缓存对齐系统提示词 (SYSTEM_PROMPT_DYNAMIC_BOUNDARY)
        # ====================================================================
        prompt_pkg = self.strategy_injector.compile_prompt(
            user_query=clean_query,
            jev_decision=jev_decision,
            emotion_signal={
                "emotion_type": emotion_sig.emotion_type,
                "reason": emotion_sig.strategy_hint.strip(),
            },
            entities=entities,
            rag_result=rag_result,
            order_result=order_result,
            aftersales_result=aftersales_result,
            guard_warning=input_guard.category if input_guard.action == GuardAction.WARN else None,
            supply_context={
                "coverage": supply_decision.coverage,
                "requested_entity": detected_missing_item or supply_decision.requested_entity,
                "catalog_summary_zh": supply_decision.catalog_summary_zh,
            },
        )
        static_prefix = prompt_pkg["static_prefix"]
        dynamic_suffix = prompt_pkg["dynamic_suffix"]
        # KV Cache 对齐改造：动态块拆分为「稳定真源 §1~§6」与「易变度量 §7」，后者必须恒居消息最末尾
        dynamic_context_block = prompt_pkg.get("dynamic_context_block", dynamic_suffix)
        volatile_metrics_block = prompt_pkg.get("volatile_metrics_block", "")
        align_metrics = prompt_pkg["alignment_metrics"]

        trimmed_history, history_tokens = self._trim_history_to_window(
            conv_history,
            reserved_tokens=align_metrics["total_system_tokens"],
        )

        history_block, active_msgs = HierarchicalContextHarness.assemble_hierarchical_context(
            history=trimmed_history,
            ledger=session_ledger,
            active_turns_window=20,
        )

        vision_context_block = ""
        if vision_info:
            v_scene = vision_info.get("scene_type", "")
            v_item = vision_info.get("recognized_item") or "图中物品"
            v_desc = vision_info.get("visual_description") or ""
            v_tip = vision_info.get("related_category_tip") or ""
            if v_scene == "out_of_catalog_product":
                vision_context_block = (
                    "\n## V4.1 原生多模态视觉识别结果（未上架商品三步应对指令）\n"
                    f"- 识别出的商品名称：「{v_item}」\n"
                    f"- 视觉外观特征：{v_desc}\n"
                    f"- 跨品类联动建议：{v_tip}\n"
                    "- **回答硬约束（必须严格按以下三步在 140~220 字内输出）**：\n"
                    f"  1. 先精准描述图片中的「{v_item}」外观细节，体现你已看清看懂图片；\n"
                    f"  2. 坦诚说明惠购官方自营库目前暂未上架「{v_item}」，严禁拿店内不相干商品硬凑同款，并引导客户在上方弹出的【缺货商品心愿单】卡片一键选择预算并登记到货提醒；\n"
                    "  3. 自然给出 1 句克制贴心的跨品类在售好物（如氮化镓快充、磁吸充电宝、电脑包、冲锋衣、护肤品）搭配建议。\n"
                )
            elif v_scene == "in_catalog_product":
                vision_context_block = (
                    "\n## V4.1 原生多模态视觉识别结果（在售品类精准匹配）\n"
                    f"- 识别出的商品/款式：「{v_item}」（细分类目：`{vision_info.get('sub_category')}`）\n"
                    f"- 视觉外观特征：{v_desc}\n"
                    "- **回答指引**：先用一句话点明已识别出图片中的商品款式与外观细节，再结合上方召回的在售商品卡片给出选品结论与亮点对比。\n"
                )
            elif v_scene == "non_product_or_blurry":
                vision_context_block = (
                    "\n## V4.1 原生多模态视觉识别结果（非商品或画面不清晰引导）\n"
                    f"- 画面识别摘要：{v_desc or v_item}\n"
                    "- **回答指引**：先温和说明已在图片中看到的内容，指出暂未识别出清晰具体的商品主体或规格标签，引导客户重新拍摄清晰的商品正面照/包装规格铭牌，或直接用文字告知目标品类与预算上限。\n"
                )
            elif v_scene == "aftersales_evidence":
                vision_context_block = (
                    "\n## V4.1 原生多模态视觉识别结果（售后/订单凭证图片）\n"
                    f"- 凭证识别摘要：{v_desc or v_item}\n"
                    "- **回答指引**：说明已收到客户上传的图片凭证，并结合上方确定性售后/订单核验卡片给出清晰结论。\n"
                )

        context_recall_directive = ""
        if primary_intent == INTENT_CONTEXT_RECALL:
            context_recall_directive = (
                "\n【上下文追溯与对话记忆指引（最高红线）】：用户正在追溯或回顾本会话历史、刚才提问的问题或此前推荐的商品。"
                "★ 必须严格基于下方「分级对话上下文与决策记忆」中的活跃轮次高保真记录与事实回顾作答；"
                "★ 直接、清晰、准确地回答用户刚才所问的内容或刚才讨论过的商品，不要敷衍；"
                "★ 严禁凭空捏造本会话中从未出现过的商品，严禁推荐无关品类！\n"
            )

        c_end_format_rule = (
            "\n【C端客户界面排版硬约束】：直接输出面向消费者的自然专业中文流式回答（120~220字），"
            "语言自然流畅、专业得体、直击要害，像大厂自营专业客服顾问一样高效说人话。"
            "严禁生成‘先给结论：’、‘结论：’、‘观点先行：’、‘针对您的诉求’等任何生硬格式化小标题，也严禁使用轻浮俚语网梗。"
            "严禁输出 `<br>`、`<div>` 等任何 HTML 标签，严禁输出 `$...$`、`\\rightarrow` 等 LaTeX 数学公式符号或 Markdown 表格线。\n"
        )
        # 当前轮 user 消息定序：用户问题 → 排版格式硬约束 → 视觉/追溯/锁定指令 → 分级记忆 → 动态真源(§1~§6) → 易变度量(§7 恒居末尾)
        llm_input_text = (
            f"{clean_query}\n"
            f"{c_end_format_rule}"
            f"{vision_context_block}"
            f"{context_recall_directive}"
            f"{context_locking_directive}"
            f"{history_block}"
            f"{dynamic_context_block}"
            f"{volatile_metrics_block}"
        )

        # Append-Only 多轮 messages 数组：[system 静态前缀] + [至多 20 轮高保真历史 (不与 history_block 重复)] + [当前轮 user]
        messages_list: List[Dict[str, Any]] = [{"role": "system", "content": static_prefix}]
        for h_msg in active_msgs:
            h_role = str(h_msg.get("role") or "user")
            if h_role not in ("user", "assistant"):
                h_role = "user"
            h_content = str(h_msg.get("content") or "")
            if not h_content.strip():
                continue
            messages_list.append({"role": h_role, "content": h_content})
        messages_list.append({"role": "user", "content": llm_input_text})

        # ====================================================================
        # Step 7: 调用主生成模型 (/v1/responses) 或确定性合成器，经滑动窗口过滤推送 `text_delta`
        # ====================================================================
        yield format_sse_event("agent_status", {"status": "generating", "text": "惠购小助手正在组织专业回答..."})

        stream_filter = SlidingWindowStreamFilter(overlap_chars=12)
        agentcc_eligible = False
        policy_denied = False
        selected_node = None
        is_local_shortcircuit = bool(missing_order_reply_msg or missing_stock_reply_msg)
        if not is_local_shortcircuit:
            select_text_fn = getattr(self.llm_router, "select_text_node", None)
            if select_text_fn is not None:
                agentcc_eligible = (
                    not has_image and primary_intent not in ("order_query", "aftersales_qa", "privacy_guard")
                    and order_result is None and aftersales_result is None and get_settings().agentcc_enabled
                )
                try:
                    selected_node = select_text_fn(
                        allow_remote_llm=allow_remote_llm, has_image=has_image,
                        agentcc_eligible=agentcc_eligible,
                    )
                except AgentCCPolicyDenied:
                    selected_node = None
                    policy_denied = True
            elif allow_remote_llm:
                selected_node = self.llm_router.select_node()
        metrics_node = selected_node or self.llm_router.primary_node
        gateway_node_used = selected_node.name if selected_node else "deterministic-local-synthesizer"
        llm_span = None
        llm_usage_source = "local_estimated"
        llm_input_tokens = count_tokens_exact(static_prefix) + count_tokens_exact(llm_input_text)
        llm_output_tokens = 0
        llm_cached_tokens = 0
        emitted_full_text_parts: List[str] = []

        remote_succeeded = False
        if missing_order_reply_msg and not policy_denied:
            gateway_node_used = "missing-order-guard"
            chunk_size = 28
            for i in range(0, len(missing_order_reply_msg), chunk_size):
                piece = missing_order_reply_msg[i : i + chunk_size]
                safe_piece = stream_filter.filter_delta(piece)
                if safe_piece:
                    if ttft_ms is None:
                        ttft_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
                    emitted_full_text_parts.append(safe_piece)
                    yield format_sse_event("text_delta", {"delta": safe_piece})
            tail_piece = stream_filter.flush()
            if tail_piece:
                if ttft_ms is None:
                    ttft_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
                emitted_full_text_parts.append(tail_piece)
                yield format_sse_event("text_delta", {"delta": tail_piece})
            remote_succeeded = True
        elif missing_stock_reply_msg and not policy_denied:
            gateway_node_used = "missing-stock-wishlist"
            chunk_size = 28
            for i in range(0, len(missing_stock_reply_msg), chunk_size):
                piece = missing_stock_reply_msg[i : i + chunk_size]
                safe_piece = stream_filter.filter_delta(piece)
                if safe_piece:
                    if ttft_ms is None:
                        ttft_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
                    emitted_full_text_parts.append(safe_piece)
                    yield format_sse_event("text_delta", {"delta": safe_piece})
            tail_piece = stream_filter.flush()
            if tail_piece:
                if ttft_ms is None:
                    ttft_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
                emitted_full_text_parts.append(tail_piece)
                yield format_sse_event("text_delta", {"delta": tail_piece})
            remote_succeeded = True
        elif allow_remote_llm and selected_node is not None and selected_node.api_key:
            llm_span = turn.start_child("llm.mmsp_stream", "LLM", attrs={
                "gen_ai.operation.name": "chat",
                "gen_ai.request.model": selected_node.model,
                "gen_ai.provider.name": selected_node.protocol,
                "huigou.llm_usage_source": llm_usage_source,
            })
            initial_cards = list(rag_result["product_cards"]) if (rag_result and rag_result.get("product_cards")) else []
            aligner = StreamOrderAligner(candidate_cards=initial_cards)
            t_llm_0 = time.perf_counter()
            breaker_settled = False
            llm_outcome: Outcome = "error"
            try:
                if selected_node.protocol == "agentcc-openai-chat":
                    if not agentcc_eligible:
                        raise AgentCCPolicyDenied()
                    from app.future_agi.agentcc import stream_agentcc
                    raw_stream = stream_agentcc(
                        node=selected_node,
                        static_prefix=static_prefix,
                        messages_list=messages_list[1:],
                    )
                else:
                    raw_stream = self.mmsp_gateway.stream_chat_mmsp(
                        node=selected_node,
                        static_prefix=static_prefix,
                        messages_list=messages_list[1:],
                        image_data_url=vision_info.get("data_url") if vision_info else None,
                        session_id=session_id,
                    )
                async with aclosing(raw_stream) as chunks:
                    async for item in chunks:
                        if item["type"] == "delta":
                            clean_delta = aligner.feed_chunk(item["delta"])
                            safe_chunk = stream_filter.filter_delta(clean_delta)
                            if safe_chunk:
                                if ttft_ms is None:
                                    ttft_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
                                emitted_full_text_parts.append(safe_chunk)
                                yield format_sse_event("text_delta", {"delta": safe_chunk})
                        elif item["type"] == "usage":
                            u = item["usage"]
                            if isinstance(u, dict) and u:
                                llm_usage_source = "provider_reported"
                                llm_span.set_attributes({"huigou.llm_usage_source": llm_usage_source})
                                llm_input_tokens = int(u.get("input_tokens") or llm_input_tokens)
                                llm_output_tokens = int(u.get("output_tokens") or 0)
                                details = u.get("input_tokens_details") or {}
                                if isinstance(details, dict):
                                    llm_cached_tokens = int(details.get("cached_tokens") or 0)

                aligner_tail = aligner.flush()
                tail_chunk = stream_filter.flush()
                combined_tail = (aligner_tail or "") + (tail_chunk or "")
                if combined_tail:
                    is_leaked = ContentGuard.check_output(combined_tail)
                    final_tail = (
                        "（系统安全拦截：已过滤内部配置文本）"
                        if is_leaked
                        else combined_tail
                    )
                    if ttft_ms is None:
                        ttft_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
                    emitted_full_text_parts.append(final_tail)
                    yield format_sse_event("text_delta", {"delta": final_tail})

                if emitted_full_text_parts:
                    remote_succeeded = True
                    llm_outcome = "ok"
                    selected_node.breaker.record_success()
                    breaker_settled = True
                    selected_node.update_latency((time.perf_counter() - t_llm_0) * 1000.0)
                    aligned_cards = aligner.finalize_aligned_cards()
                    if aligned_cards and rag_result:
                        rag_result["product_cards"] = aligned_cards
                        if session_id in _SESSION_RECOMMENDED_CACHE:
                            _SESSION_RECOMMENDED_CACHE[session_id]["product_cards"] = aligned_cards
                            _SESSION_RECOMMENDED_CACHE[session_id]["recommended_skus"] = [
                                c["sku_id"] for c in aligned_cards if c.get("sku_id")
                            ]
                        if [c.get("sku_id") for c in aligned_cards] != [c.get("sku_id") for c in initial_cards]:
                            yield format_sse_event(
                                "ui_cards_sync",
                                {"product_cards": aligned_cards, "reason": "stream_order_alignment"},
                            )
            except AgentCCPolicyDenied:
                policy_denied = True
                llm_outcome = "blocked"
            except (asyncio.CancelledError, GeneratorExit):
                llm_outcome = "cancelled"
                raise
            except Exception:
                logger.warning("MMSP_STREAM_ERROR")
                selected_node.breaker.record_failure()
                breaker_settled = True
                llm_outcome = "error"
            finally:
                if not breaker_settled and hasattr(selected_node.breaker, "release_probe"):
                    selected_node.breaker.release_probe()
                usage_attrs = {
                    "huigou.llm_usage_source": llm_usage_source,
                    "huigou.llm.fallback": not remote_succeeded and not policy_denied,
                }
                if llm_usage_source == "provider_reported" or remote_succeeded:
                    usage_attrs.update({
                        "gen_ai.usage.input_tokens": llm_input_tokens,
                        "gen_ai.usage.output_tokens": llm_output_tokens or count_tokens_exact("".join(emitted_full_text_parts)),
                        "gen_ai.usage.cache_read.input_tokens": llm_cached_tokens,
                    })
                llm_span.set_attributes(usage_attrs)
                llm_span.end(llm_outcome)
        elif selected_node is not None and hasattr(selected_node.breaker, "release_probe"):
            selected_node.breaker.release_probe()

        if policy_denied:
            observation.outcome = "blocked"
            turn.set_attributes({"huigou.guard.blocked": True})
            gateway_node_used = "agentcc-policy-denied"
            refusal = "抱歉，您的请求触发了平台安全策略，无法继续回答。"
            if ttft_ms is None:
                ttft_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
            emitted_full_text_parts.append(refusal)
            yield format_sse_event("text_delta", {"delta": refusal})
        elif not remote_succeeded and not emitted_full_text_parts:
            stream_filter = SlidingWindowStreamFilter(overlap_chars=12)
            if not allow_remote_llm:
                gateway_node_used = "deterministic-local-synthesizer"
            elif selected_node is None:
                gateway_node_used = "all-nodes-open->deterministic-fallback"
            else:
                gateway_node_used = f"{selected_node.name}->deterministic-fallback"
            det_text = synthesize_deterministic_response(
                user_query=clean_query,
                jev_decision=jev_decision,
                emotion_signal={
                    "emotion_type": emotion_sig.emotion_type,
                    "reason": emotion_sig.strategy_hint.strip(),
                },
                rag_result=rag_result,
                order_result=order_result,
                aftersales_result=aftersales_result,
                guard_warning=input_guard.category if input_guard.action == GuardAction.WARN else None,
                vision_info=vision_info,
                is_meta_correction=is_meta_correction,
                missing_order_msg=missing_order_reply_msg,
                ledger_summary=session_ledger.to_prompt_summary(),
            )
            # 模拟真实流式切片经过 SlidingWindowStreamFilter 输出
            chunk_size = 28
            for i in range(0, len(det_text), chunk_size):
                piece = det_text[i : i + chunk_size]
                safe_piece = stream_filter.filter_delta(piece)
                if safe_piece:
                    if ttft_ms is None:
                        ttft_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
                    emitted_full_text_parts.append(safe_piece)
                    yield format_sse_event("text_delta", {"delta": safe_piece})
            tail_piece = stream_filter.flush()
            if tail_piece:
                if ttft_ms is None:
                    ttft_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
                emitted_full_text_parts.append(tail_piece)
                yield format_sse_event("text_delta", {"delta": tail_piece})

        # 阶段三分级置信度与兜底免责声明（仅当真正降级到本地合成器或极低置信度时追加，不污染真大模型输出）
        conf_val = float(jev_decision.get("intent_confidence", 1.0))
        is_rule_synth = not remote_succeeded
        if not policy_denied and (conf_val < 0.60 or is_rule_synth) and not missing_order_reply_msg and not missing_stock_reply_msg and not handoff_guard:
            disclaimer = "\n\n[温馨提示] 以上信息由惠购平台规则知识库生成，具体商品配置、实时库存与优惠规则请以商品详情页最终结算为准。"
            emitted_full_text_parts.append(disclaimer)
            yield format_sse_event("text_delta", {"delta": disclaimer})

        full_emitted_text = "".join(emitted_full_text_parts)
        # 在线 L3 运行时幻觉门控与自愈闭环
        guard_span = turn.start_child("guard.hallucination", "GUARDRAIL")
        guard_res = RuntimeHallucinationGuard.verify_and_heal(
            emitted_text=full_emitted_text,
            user_query=clean_query,
            product_cards=rag_result.get("product_cards") if rag_result else None,
            price_cards=rag_result.get("price_explain_cards") if rag_result else None,
            order_result=order_result,
            aftersales_result=aftersales_result,
            rag_result=rag_result,
            history_texts=[str(m.get("content") or "") for m in active_msgs[-6:]],
        )
        guard_span.set_attributes({"huigou.guard.passed": bool(guard_res["passed"]),
                                   "huigou.guard.healed": not guard_res["passed"]})
        guard_span.end()
        if not guard_res["passed"]:
            full_emitted_text = guard_res["healed_text"]
            yield format_sse_event(
                "grounding_patch",
                {
                    "passed": False,
                    "violations": guard_res["violations"],
                    "healed_text": guard_res["healed_text"],
                    "patch_action": guard_res["patch_action"],
                },
            )
        try:
            if hasattr(analytics_service, "record_hallucination_audit"):
                analytics_service.record_hallucination_audit(
                    session_id=session_id,
                    message_id=message_id,
                    passed=bool(guard_res["passed"]),
                    patch_action=str(guard_res.get("patch_action") or "none"),
                    violations=guard_res.get("violations") or [],
                    gateway_node=gateway_node_used,
                )
        except Exception:
            pass

        if llm_output_tokens == 0:
            llm_output_tokens = count_tokens_exact(full_emitted_text)

        # ====================================================================
        # Step 8: 发送 SSE 事件 4 —— `event: followup_pills`
        # ====================================================================
        if handoff_guard:
            pills = [
                "立即接入人工售后专员",
                "查看订单价保与退差明细",
                "上传凭证加速处理",
            ]
        elif primary_intent == "privacy_guard":
            pills = [
                "帮我找个 20 元以内的 17 寸防震电脑包",
                "推荐一款百元内氮化镓快充头",
                "查看平台7天无理由退货规则",
            ]
        elif wishlist_card and detected_missing_item:
            if complement_pills_override:
                pills = complement_pills_override[:3]
            else:
                pills = [
                    "帮我推荐百元内 65W 氮化镓快充头",
                    "看看 200 元以内的防风防水冲锋衣",
                    "推荐敏感肌温和氨基酸洁面乳",
                ]
        elif supply_decision.coverage == "ambiguous_explore":
            pills = [
                "帮我挑 3C 数码实用好物",
                "看看户外防风防晒服饰",
                "推荐敏感肌温和护肤好物",
            ]
        elif vision_info and vision_info.get("scene_type") == "non_product_or_blurry":
            pills = [
                "帮我推荐百元内 65W 氮化镓快充头",
                "60 元以内、2 万毫安的轻便充电宝",
                "查下我的订单发货状态",
            ]
        elif primary_intent == "aftersales_qa" and aftersales_result and aftersales_result.get("aftersales_card"):
            ac = aftersales_result["aftersales_card"]
            if ac["price_guarantee_15d_eligible"]:
                pills = [
                    f"一键申请 ¥{ac['price_diff_amount']} 价保退差",
                    "退差金额多久到账？",
                    "查看该订单完整物流轨迹",
                ]
            elif ac["return_7d_eligible"]:
                pills = [
                    "一键申请 7 天无理由退货",
                    "运费险怎么自动抵扣首重？",
                    "换货流程怎么操作？",
                ]
            else:
                pills = [
                    "转接人工客服协商处理",
                    "查看15天价格保护规则详情",
                    "查询我的其他订单状态",
                ]
        elif primary_intent == "order_query" and order_result and order_result.get("order_card"):
            oc = order_result["order_card"]
            pills = [
                f"核验订单 {oc['order_id']} 能否申请7天无理由退货",
                f"核验订单 {oc['order_id']} 是否有15天价保差额",
                "联系物流客服催派件",
            ]
        elif rag_result and rag_result.get("followup_pills"):
            pills = list(rag_result["followup_pills"])
        else:
            pills = [
                "帮我找个 20 元以内的 17 寸防震游戏本电脑包",
                "60 元以内、2 万毫安、200 克以内的充电宝",
                "查下我的订单发货状态",
            ]

        yield format_sse_event("followup_pills", {"pills": pills[:3]})

        # ====================================================================
        # Step 9: 发送 SSE 事件 5 —— `event: telemetry`
        # ====================================================================
        total_rtt_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
        if ttft_ms is None:
            ttft_ms = total_rtt_ms

        is_shortcircuit_reply = gateway_node_used in (
            "missing-stock-wishlist", "content_guard_shortcircuit", "missing-order-guard", "agentcc-policy-denied"
        )
        reported_static_tokens = 0 if is_shortcircuit_reply else align_metrics["static_prefix_tokens"]
        reported_dynamic_tokens = 0 if is_shortcircuit_reply else align_metrics["dynamic_suffix_tokens"]
        reported_llm_out_tokens = 0 if is_shortcircuit_reply else llm_output_tokens

        telemetry_payload = {
            "ttft_ms": ttft_ms,
            "total_rtt_ms": total_rtt_ms,
            "rag_retrieve_ms": rag_result.get("rag_retrieve_ms", 0.0) if rag_result else 0.0,
            "jev_rtt_ms": jev_decision.get("jev_rtt_ms", 0.0),
            "index_mode": rag_result.get("index_mode", "none") if rag_result else "none",
            "db_backend": (
                rag_result.get("db_backend", self.rag_engine.db_backend) if rag_result else self.rag_engine.db_backend
            ),
            "recall_channels": (
                rag_result.get("recall_channels")
                if (rag_result and rag_result.get("recall_channels"))
                else {
                    "sub_category_pool": 0,
                    "hard_filtered": 0,
                    "bm25_hits": 0,
                    "pgvector_halfvec_hits": 0,
                    "relaxed_candidates": 0,
                }
            ),
            "prefix_cache_aligned": align_metrics["prefix_cache_aligned"],
            "static_prefix_md5": align_metrics["static_prefix_md5"],
            "static_prefix_tokens": reported_static_tokens,
            "dynamic_suffix_tokens": reported_dynamic_tokens,
            "static_ratio_pct": align_metrics["static_ratio_pct"],
            "tokenizer": align_metrics["tokenizer"],
            "context_window_limit": self.context_window_limit,
            "history_tokens": history_tokens,
            "jev_input_tokens": jev_decision.get("jev_input_tokens", 0),
            "jev_output_tokens": jev_decision.get("jev_output_tokens", 0),
            "jev_cache_hit": bool(jev_decision.get("cache_hit", False)),
            "llm_input_tokens": 0 if is_shortcircuit_reply else llm_input_tokens,
            "llm_output_tokens": reported_llm_out_tokens,
            "llm_cached_tokens": 0 if is_shortcircuit_reply else llm_cached_tokens,
            "gateway_node": gateway_node_used,
            "llm_fallback_active": not remote_succeeded and not policy_denied,
            "ewma_latency_ms": metrics_node.ewma_latency_ms,
            "circuit_breaker_state": metrics_node.breaker.state,
            "rtc_voice_enabled": settings.enable_rtc_voice,
            "has_image": bool(vision_info),
            "vision_recognized_item": (
                vision_info.get("recognized_item") if vision_info else None
            ),
            "vision_scene_type": (
                vision_info.get("scene_type") if vision_info else None
            ),
        }
        turn.set_attributes({"huigou.ttft_ms": ttft_ms, "huigou.total_rtt_ms": total_rtt_ms,
                             "huigou.prefix_cache_aligned": align_metrics["prefix_cache_aligned"]})
        telemetry_payload.update(turn.telemetry())
        observation.evidence(
            decision_meta_payload, guard_passed=bool(guard_res["passed"]) and not policy_denied,
            patch_action="block" if policy_denied else guard_res.get("patch_action", "none"),
            ledger=decision_meta_payload.get("decision_ledger"), rag_result=rag_result,
            order_result=order_result, aftersales_result=aftersales_result,
        )
        yield format_sse_event("telemetry", telemetry_payload)

        # 实时审计入库 (AdminAnalyticsService)
        observation.record(
            message_id=message_id,
            session_id=session_id,
            tenant_id=tenant_id,
            client_ip=client_ip,
            user_agent=user_agent,
            user_query=clean_query,
            response_text=full_emitted_text,
            decision_meta=decision_meta_payload,
            ui_cards=ui_cards_payload,
            telemetry=telemetry_payload,
        )

        # ====================================================================
        # Step 10: 发送 SSE 事件 6 —— `event: done`
        # ====================================================================
        yield format_sse_event("done", "[DONE]")

