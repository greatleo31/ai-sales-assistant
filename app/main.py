# -*- coding: utf-8 -*-
"""
FastAPI 应用主入口 (app/main.py)
严格对齐 HANDOFF.md §2, §3, §4 与 C端 H5 + Admin 多租户统计管理后台双端架构：
  1. 挂载本地静态商品图服务 `/static/images/{sku_id}.jpg` (`data/images`)，100% 返回 HTTP 200 与 `image/jpeg`；
  2. 挂载单页静态演示看板 `/static/showcase.html` (`static/showcase.html`) 及根路径 `/`（向后兼容全部评测套件）；
  3. 当 `h5-frontend/dist` 与 `admin-frontend/dist` 存在时，自动挂载 `/h5` 与 `/admin` 独立前端构建产物；
  4. 暴露惠购 (Huigou) 原生 Typed Multi-Event SSE 流式接口 `POST /api/v1/chat/stream`（含真实 Client IP 采集与多租户隔离）；
  5. 暴露 C 端店铺列表 `/api/v1/tenants/public` 与回答好坏评价接口 `POST /api/v1/feedback`；
  6. 暴露 Admin 管理后台全套统计与治理接口 `/api/v1/admin/*`（全景看板、多租户 CRUD、会话与 IP 审计、回答好坏反馈中心、RAG 松弛分析、Token 账单、12315 人工工单台、60 SKU 目录只读洞察）。
"""

from __future__ import annotations

import json
import logging
import secrets
from contextlib import aclosing, asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from app.config import DATA_DIR, ROOT_DIR, settings
from app.core.chat_orchestrator import ShoppingAgentOrchestrator
from app.future_agi.observe import get_observer
from app.future_agi.settings import get_settings
from app.future_agi.stream_response import wrap_sse_stream
from app.core.rate_limiter import (
    admin_login_rate_limiter,
    enforce_rate_limit,
    global_rate_limiter,
    ip_hard_rate_limiter,
    public_write_rate_limiter,
)
from app.core.security import (
    decode_guest_session_token,
    get_current_admin,
    get_current_user_optional,
    is_authenticated_admin,
    set_guest_session_cookie,
    validate_uploaded_image_base64,
    verify_memory_session_access,
    verify_memory_user_access,
)
from app.services.admin_analytics_service import (
    get_admin_analytics_service,
    get_static_constitution_metrics,
)
from app.services.order_tools import (
    evaluate_aftersales_eligibility,
    query_order_status,
)

STATIC_DIR: Path = ROOT_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
IMAGES_DIR: Path = DATA_DIR / "images"
H5_DIST_DIR: Path = ROOT_DIR / "h5-frontend" / "dist"
ADMIN_DIST_DIR: Path = ROOT_DIR / "admin-frontend" / "dist"


class _ClosingStreamingResponse(StreamingResponse):
    async def stream_response(self, send: Any) -> None:
        # ASGI send can fail while the generator is suspended at a yield.
        async with aclosing(self.body_iterator):
            await super().stream_response(send)


@asynccontextmanager
async def lifespan(app: FastAPI):
    observer = get_observer()
    await observer.start()
    try:
        yield
    finally:
        await observer.shutdown(timeout_sec=2.0)


app = FastAPI(
    lifespan=lifespan,
    title="Huigou AI Sales Assistant (惠购原生多模态电商导购 Agent)",
    description="System One (Jev) 门控 + 确定性硬约束预过滤 + BM25/halfvec(1024)/RRF 混合检索 + 双路径约束松弛 + 272K 状态机",
    version="2026.10.m6",
    docs_url="/docs" if settings.enable_api_docs else None,
    redoc_url="/redoc" if settings.enable_api_docs else None,
    openapi_url="/openapi.json" if settings.enable_api_docs else None,
)

# SEC-06: 明确 CORS 白名单，禁止通配符 * 与 allow_credentials=True 混用
_CORS_ORIGINS: List[str] = [
    o.strip()
    for o in (settings.cors_allowed_origins or "").split(",")
    if o.strip() and o.strip() != "*"
]
if not _CORS_ORIGINS:
    _CORS_ORIGINS = ["https://sales.greatleo.site", "http://127.0.0.1:8000", "http://localhost:8000"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-Guest-Token"],
)

_CSP_POLICY = (
    "default-src 'self'; "
    "img-src 'self' data: blob: https:; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com data:; "
    "script-src 'self' https://static.cloudflareinsights.com; "
    "connect-src 'self' https://cloudflareinsights.com; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next: Any) -> Response:
    """SEC-10: 全局 HTTP 安全响应头基线中间件。"""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
    response.headers.setdefault("Content-Security-Policy", _CSP_POLICY)
    is_https = (
        request.url.scheme == "https"
        or (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower() == "https"
    )
    if is_https:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


def _sanitize_gateway_url(raw_url: str) -> str:
    """SEC-09: 对上游网关地址脱敏，隐藏内部回环/私网端口与凭证信息。"""
    if not raw_url:
        return "internal://unconfigured"
    try:
        parsed = urlparse(raw_url)
        host = (parsed.hostname or "").lower()
        if host in ("127.0.0.1", "localhost", "::1") or host.startswith(("10.", "192.168.", "172.")):
            return "internal://local-gateway"
        scheme = parsed.scheme or "https"
        return f"{scheme}://{host}" if host else "internal://gateway"
    except Exception:
        return "internal://gateway"

# 1. 优先挂载 /static/images -> data/images (确保 /static/images/{sku_id}.jpg 精确映射)
if IMAGES_DIR.exists():
    app.mount(
        "/static/images",
        StaticFiles(directory=str(IMAGES_DIR)),
        name="static_images",
    )

# 2. 挂载 /static -> static/ (提供 /static/showcase.html)
app.mount(
    "/static",
    StaticFiles(directory=str(STATIC_DIR)),
    name="static_files",
)

# 全局单例状态机编排器与统计分析服务
orchestrator = ShoppingAgentOrchestrator()
analytics_service = get_admin_analytics_service()


def _mount_observe_control() -> None:
    if not get_settings().admin_enabled:
        return
    from importlib.util import find_spec

    observer = get_observer()
    first_route = len(app.router.routes)
    try:
        try:
            from app.future_agi.control import build_router
        except ModuleNotFoundError as exc:
            if exc.name != "app.future_agi.control" or find_spec("app.future_agi.control") is not None:
                raise
            observer.control_plane_status = "not_installed"
            return
        router = build_router(analytics=analytics_service, observability=observer,
                              sanitize_url=_sanitize_gateway_url)
        app.include_router(router)
        observer.control_plane_status = "loaded"
    except Exception:
        del app.router.routes[first_route:]
        observer.control_plane_status = "CONTROL_PLANE_LOAD_ERROR"
        logging.getLogger(__name__).error("CONTROL_PLANE_LOAD_ERROR")


_mount_observe_control()


def _extract_client_ip(request: Request) -> str:
    """
    提取真实客户端 IP 并防御 X-Forwarded-For / 请求体伪造攻击：
      1. 校验直接连接的 Socket 客户端是否属于受信任代理白名单；
      2. 仅当直连来源为受信任代理（如 cloudflared 本地回环 127.0.0.1 / ::1 / 内网私网 / testclient）时：
         - 优先采信 Cloudflare 边缘写入的 CF-Connecting-IP；
         - 其次采信 X-Real-IP 或 X-Forwarded-For；
      3. 否则直接取直连客户端 IP，绝不信任客户端请求体自报的 client_ip。
    """
    remote_ip = request.client.host if request.client and request.client.host else "127.0.0.1"
    trusted_list = [p.strip() for p in settings.trusted_proxies.split(",") if p.strip()]
    is_trusted = (
        remote_ip in trusted_list
        or remote_ip == "testclient"
        or remote_ip.startswith("10.")
        or remote_ip.startswith("192.168.")
        or (
            remote_ip.startswith("172.")
            and len(remote_ip.split(".")) >= 2
            and remote_ip.split(".")[1].isdigit()
            and 16 <= int(remote_ip.split(".")[1]) <= 31
        )
    )

    if is_trusted:
        cf_ip = request.headers.get("CF-Connecting-IP")
        if cf_ip and cf_ip.strip():
            return cf_ip.strip()
        xff = request.headers.get("X-Forwarded-For")
        if xff:
            first_ip = xff.split(",")[0].strip()
            if first_ip:
                return first_ip
        xri = request.headers.get("X-Real-IP")
        if xri and xri.strip():
            return xri.strip()

    return remote_ip


class GuestSessionRequest(BaseModel):
    new_session: bool = Field(default=False, description="是否保留用户画像并开启新对话会话")


# ============================================================================
# Pydantic 请求契约模型
# ============================================================================
class ChatStreamRequest(BaseModel):
    query: Optional[str] = Field(default=None, max_length=2000, description="用户输入的主查询文本（单次最多 2000 字符）")
    message: Optional[str] = Field(default=None, max_length=2000, description="兼容字段：用户消息文本（单次最多 2000 字符）")
    session_id: str = Field(default="default-session", max_length=128, description="会话 ID")
    tenant_id: str = Field(default="tenant_all", max_length=64, description="所属租户/店铺 ID")
    user_id: Optional[str] = Field(default=None, max_length=128, description="可选用户 ID（受签名会话凭证保护）")
    client_ip: Optional[str] = Field(default=None, max_length=64, description="已废弃字段：服务端忽略请求体自报 IP")
    history: List[Dict[str, str]] = Field(default_factory=list, description="多轮对话历史（上限 40 条）")
    refresh_jev: bool = Field(default=False, description="仅管理员生效：是否穿透 jev_cache.json 强制刷新远端 Jev")
    allow_remote_llm: bool = Field(default=True, description="是否调用远端 /v1/responses 生成模型")
    allow_remote_embedding: bool = Field(default=False, description="仅管理员生效：是否调用远端 Embedding 接口")
    retrieval_mode: str = Field(
        default="hybrid_rrf",
        max_length=32,
        description="检索模式：hybrid_rrf / bm25_only / dense_only",
    )
    image_base64: Optional[str] = Field(
        default=None,
        max_length=5600000,
        description="可选：用户拍照或手机相册上传的图片 DataURL (仅限 jpeg/png/webp, <=4MB)",
    )
    enable_long_term_memory: bool = Field(default=True, description="是否开启分层持久化会话账本与跨会话用户偏好记忆")
    enable_kg_reasoning: bool = Field(default=True, description="是否开启领域知识图谱因果机制推导与Trade-off矩阵卡")
    voice_input_enabled: bool = Field(default=False, description="可选 RTC 语音输入开关（默认关闭）")
    rtc_room_id: Optional[str] = Field(default=None, max_length=64, description="可选火山 RTC 房间号预留字段")

    @field_validator("history")
    @classmethod
    def _validate_history(cls, v: List[Dict[str, str]]) -> List[Dict[str, str]]:
        if len(v) > settings.max_history_messages:
            raise ValueError(f"history 最多允许携带 {settings.max_history_messages} 条历史消息")
        for item in v:
            content = str(item.get("content", ""))
            if len(content) > settings.max_history_item_chars:
                raise ValueError(f"单条 history 消息长度不得超过 {settings.max_history_item_chars} 字符")
        return v


class AftersalesEvalRequest(BaseModel):
    order_id: Optional[str] = Field(default=None, max_length=64, description="订单号，如 ORD-20261001-002")
    scenario: str = Field(default="auto", max_length=32, description="核验场景：auto / return_7d / price_guarantee")
    reference_time: Optional[str] = Field(default=None, max_length=64, description="带 UTC 时区偏移的 ISO-8601 基准时间")
    query_text: Optional[str] = Field(default=None, max_length=500, description="自然语言查询文本")
    user_id: Optional[str] = Field(default=None, max_length=128, description="已废弃：服务端仅采信已验签 JWT/凭证身份")


class CustomerFeedbackRequest(BaseModel):
    message_id: str = Field(..., min_length=1, max_length=80, description="绑定的助手消息唯一 ID")
    session_id: Optional[str] = Field(default=None, max_length=128, description="会话 ID")
    tenant_id: Optional[str] = Field(default="tenant_all", max_length=64, description="租户 ID")
    rating: str = Field(..., max_length=16, description="评价类型：like (点赞) / dislike (点踩)")
    reason_tags: List[str] = Field(default_factory=list, max_length=10, description="点踩/点赞快捷原因标签")
    comment: str = Field(default="", max_length=500, description="用户补充评价说明")
    user_query: Optional[str] = Field(default=None, max_length=500, description="可选传入的用户原始提问")
    assistant_response: Optional[str] = Field(default=None, max_length=1000, description="可选传入的助手回答摘要")


class AdminLoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64, description="管理员账号")
    password: str = Field(..., min_length=1, max_length=128, description="管理员密码")


class FeedbackUpdateRequest(BaseModel):
    status: str = Field(default="resolved", description="处理状态：pending / resolved / ignored")
    admin_note: str = Field(default="", description="管理员批注说明")


class HandoffUpdateRequest(BaseModel):
    status: str = Field(default="resolved", description="工单状态：pending / processing / resolved")
    assigned_specialist: str = Field(default="VIP专员-林夏 (工号 #8012)", description="指派专员")
    resolution_note: str = Field(default="", description="处理结论")


class WishlistSubmitRequest(BaseModel):
    missing_item: str = Field(..., min_length=1, max_length=120, description="缺货品类或商品名称")
    user_query: str = Field(default="", max_length=500, description="用户原始提问")
    session_id: str = Field(default="huigou-session", max_length=128, description="会话 ID")
    expected_budget: str = Field(default="", max_length=80, description="用户期望价格区间")
    user_subscribed: bool = Field(default=True, description="是否订阅到货通知")


class WishlistUpdateRequest(BaseModel):
    status: str = Field(default="sourcing", description="状态：pending / sourcing / stocked")
    admin_note: str = Field(default="", description="采买进展备注")


class EvalTriggerRequest(BaseModel):
    mode: str = Field(default="sandbox", description="运行模式：sandbox (快速沙箱回归) / e2e_llm (模型实测)")
    scenario_filter: Optional[str] = Field(default=None, description="可选指定评测场景组过滤")


class EvalCaseUpdateRequest(BaseModel):
    standard_response: Optional[str] = Field(default=None, description="修润后的官方自营标杆标准回复")
    audit_status: Optional[str] = Field(default=None, description="复核状态：verified (已确认) / pending_review (待复核)")
    hard_constraints: Optional[str] = Field(default=None, description="规格与预算硬约束 JSON 字符串")


class EvalAdoptFeedbackRequest(BaseModel):
    source_type: str = Field(description="来源类型：feedback (C端差评) / handoff (转人工工单)")
    source_id: str = Field(description="反馈ID或工单ID")
    scenario_group: str = Field(default="aftersales_verify", description="所属业务场景组")
    standard_response: str = Field(description="管理员核定的标杆标准答复")
    query_text: Optional[str] = Field(default=None, description="可选覆盖的用户原始提问")


# ============================================================================
# 基础与 C 端公共接口
# ============================================================================
@app.get("/", include_in_schema=False)
async def root_showcase() -> Any:
    """根路径直接呈现或重定向至 C 端现代移动导购助手。"""
    h5_index = H5_DIST_DIR / "index.html"
    if h5_index.exists():
        return FileResponse(str(h5_index), media_type="text/html; charset=utf-8")
    return RedirectResponse(url="/h5/", status_code=302)


@app.get("/health")
async def health_check(request: Request) -> Dict[str, Any]:
    """系统健康检查（公开仅返回基础就绪字段，内部模型/存储诊断仅对已认证管理员可见）。"""
    payload: Dict[str, Any] = {
        "status": "ok",
        "version": "2026.10.m6",
        "effective_context_window": settings.effective_context_window,
        "llm_protocol": settings.llm_protocol,
        "embedding_dim": settings.embedding_dim,
        "sku_count": len(orchestrator.rag_engine.catalog),
        "rtc_voice_enabled": settings.enable_rtc_voice,
    }
    if await is_authenticated_admin(request):
        payload.update(
            {
                "llm_primary_model": settings.llm_primary_model,
                "jev_model": settings.jev_model,
                "embedding_model": settings.embedding_model,
                "db_backend": orchestrator.rag_engine.db_backend,
            }
        )
    return payload


@app.get("/api/v1/catalog/summary")
async def catalog_summary() -> Dict[str, Any]:
    """返回 110 SKU 目录、22 子类目与 8 组冲突对概览供前端看板展示。"""
    return {
        "total_skus": len(orchestrator.rag_engine.catalog),
        "sub_category_count": len(orchestrator.rag_engine.spec_registry.get("sub_categories", {})),
        "sub_categories": list(orchestrator.rag_engine.spec_registry.get("sub_categories", {}).keys()),
        "conflict_pairs_count": 8,
        "orders_count": len(orchestrator.order_tools.orders),
    }


@app.post("/api/v1/auth/guest-session")
async def create_or_refresh_guest_session_endpoint(
    request: Request,
    response: Response,
    req: Optional[GuestSessionRequest] = None,
) -> Dict[str, Any]:
    """签发或续期服务端加密签名的 C 端访客会话 Cookie（防跨会话/跨用户 IDOR）。"""
    client_ip = _extract_client_ip(request)
    enforce_rate_limit(f"pubwrite:{client_ip}", limiter=public_write_rate_limiter)

    new_session = bool(req and req.new_session)
    existing = decode_guest_session_token(request)
    if existing and not new_session:
        session_id = str(existing.get("session_id") or f"hg-ses-{secrets.token_hex(12)}")
        user_id = str(existing.get("user_id") or f"hg-usr-{secrets.token_hex(12)}")
        session_ids = list(existing.get("session_ids") or [session_id])
    elif existing and new_session:
        user_id = str(existing.get("user_id") or f"hg-usr-{secrets.token_hex(12)}")
        session_id = f"hg-ses-{secrets.token_hex(12)}"
        session_ids = list(existing.get("session_ids") or []) + [session_id]
    else:
        user_id = f"hg-usr-{secrets.token_hex(12)}"
        session_id = f"hg-ses-{secrets.token_hex(12)}"
        session_ids = [session_id]

    set_guest_session_cookie(response, session_id=session_id, user_id=user_id, request=request, session_ids=session_ids)
    return {"status": "ok", "session_id": session_id, "user_id": user_id}


@app.get("/api/v1/memory/session/{session_id}")
async def get_session_memory_endpoint(session_id: str, request: Request) -> Dict[str, Any]:
    """获取当前会话的分层记忆账本与归档摘要快照（严格校验归属会话凭证或管理员身份）。"""
    await verify_memory_session_access(request, session_id)
    snap = orchestrator.memory_store.get_session_snapshot(session_id)
    if not snap:
        return {
            "session_id": session_id,
            "turn_count": 0,
            "ledger": None,
            "turn_digests": [],
            "archived_turns_count": 0,
        }
    return snap


@app.delete("/api/v1/memory/session/{session_id}")
async def delete_session_memory_endpoint(session_id: str, request: Request) -> Dict[str, Any]:
    """一键清空指定会话的工作记忆账本（严格校验归属会话凭证或管理员身份）。"""
    await verify_memory_session_access(request, session_id)
    orchestrator.memory_store.clear_session(session_id)
    return {"status": "ok", "session_id": session_id}


@app.get("/api/v1/memory/preferences")
async def get_user_preferences_endpoint(
    request: Request,
    user_id: str = Query(..., max_length=128, description="用户 ID"),
) -> Dict[str, Any]:
    """查询用户可控的跨会话偏好与避坑禁忌画像（严格校验用户归属凭证或管理员身份）。"""
    await verify_memory_user_access(request, user_id)
    prefs = orchestrator.memory_store.get_user_preferences(user_id)
    return {"user_id": user_id, "preferences": prefs}


@app.delete("/api/v1/memory/preferences")
async def delete_user_preferences_endpoint(
    request: Request,
    user_id: str = Query(..., max_length=128, description="用户 ID"),
    pref_key: Optional[str] = Query(default=None, max_length=64, description="可选仅清除单个偏好键"),
) -> Dict[str, Any]:
    """一键擦除用户的跨会话长期偏好与禁忌画像（严格校验用户归属凭证或管理员身份）。"""
    await verify_memory_user_access(request, user_id)
    deleted = orchestrator.memory_store.clear_user_preferences(user_id, pref_key=pref_key)
    return {"status": "ok", "user_id": user_id, "deleted": deleted}


@app.post("/api/v1/wishlist")
async def submit_wishlist_hook_endpoint(
    req: WishlistSubmitRequest,
    request: Request,
) -> Dict[str, Any]:
    """C 端「惠购」缺货品类心愿单登记钩子：用户遇到暂无的商品时一键登记上架提醒。"""
    client_ip = _extract_client_ip(request)
    enforce_rate_limit(f"pubwrite:{client_ip}", limiter=public_write_rate_limiter)
    record = analytics_service.record_wishlist_hook(
        missing_item=req.missing_item,
        user_query=req.user_query,
        session_id=req.session_id,
        client_ip=client_ip,
        expected_budget=req.expected_budget,
        user_subscribed=req.user_subscribed,
    )
    return {"status": "ok", "wishlist": record}


@app.post("/api/v1/feedback")
async def submit_customer_feedback_endpoint(
    req: CustomerFeedbackRequest,
    request: Request,
) -> Dict[str, Any]:
    """C 端客户对单条助手回答进行评价并实时同步至 Admin 反馈中心。"""
    client_ip = _extract_client_ip(request)
    enforce_rate_limit(f"pubwrite:{client_ip}", limiter=public_write_rate_limiter)
    try:
        record = analytics_service.submit_feedback(
            message_id=req.message_id,
            rating=req.rating,
            reason_tags=req.reason_tags,
            comment=req.comment,
            session_id=req.session_id,
            tenant_id=req.tenant_id,
            client_ip=client_ip,
            user_query=req.user_query,
            assistant_response=req.assistant_response,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "ok", "feedback": record}


@app.get("/api/v1/orders/{order_id}")
async def get_order_status_endpoint(order_id: str, request: Request) -> Dict[str, Any]:
    """只读订单物流状态查询接口（强制校验已认证用户或管理员凭证，防御 IDOR 枚举）。"""
    auth_user = await get_current_user_optional(request)
    if not auth_user:
        raise HTTPException(
            status_code=401,
            detail="未授权访问：查询订单物流详情需提供有效的登录凭证",
            headers={"WWW-Authenticate": "Bearer"},
        )
    res = query_order_status(order_id=order_id, current_user=auth_user, strict_pbac=True)
    if res.get("forbidden"):
        raise HTTPException(status_code=403, detail=res.get("message") or "权限拒绝：禁止跨用户访问他人订单")
    if not res.get("found"):
        raise HTTPException(status_code=404, detail=res.get("error", "Order not found"))
    return res


@app.post("/api/v1/aftersales/evaluate")
async def evaluate_aftersales_endpoint(req: AftersalesEvalRequest, request: Request) -> Dict[str, Any]:
    """只读确定性售后/价保资格核验接口（严格校验已验签 JWT/管理员凭证，绝不信任请求体自报 user_id）。"""
    auth_user = await get_current_user_optional(request)
    if not auth_user:
        raise HTTPException(
            status_code=401,
            detail="未授权访问：售后与价保资格核验需提供有效登录凭证",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        res = evaluate_aftersales_eligibility(
            order_id=req.order_id,
            scenario=req.scenario,
            reference_time=req.reference_time,
            query_text=req.query_text,
            current_user=auth_user,
            strict_pbac=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if res.get("forbidden"):
        raise HTTPException(status_code=403, detail=res.get("message") or "权限拒绝：禁止跨用户访问他人订单")
    if not res.get("found"):
        raise HTTPException(status_code=404, detail=res.get("error", "Order not found"))
    return res


@app.post("/api/v1/chat/stream")
async def chat_stream_endpoint(req: ChatStreamRequest, request: Request) -> StreamingResponse:
    """
    惠购 (Huigou) 原生 Typed Multi-Event SSE 流式对话接口：
    依次推送：`decision_meta` -> `ui_cards` -> `text_delta` -> `followup_pills` -> `telemetry` -> `done`。
    """
    user_query = (req.query or req.message or "").strip()
    has_image = bool(req.image_base64 and req.image_base64.strip())
    validated_image: Optional[str] = None
    if has_image and req.image_base64:
        mime_type, raw_b64 = validate_uploaded_image_base64(req.image_base64)
        validated_image = f"data:{mime_type};base64,{raw_b64}"
    if not user_query and has_image:
        user_query = "请帮我识别这张图片中的商品并推荐合适的款式"
    if not user_query:
        raise HTTPException(status_code=422, detail="Field 'query' (or 'message') must not be empty.")

    # 1. 真实 IP 提取（彻底忽略请求体自报的 req.client_ip）
    real_client_ip = _extract_client_ip(request)
    user_agent = request.headers.get("User-Agent", "Mozilla/5.0 (iPhone; CPU iPhone OS 27_0 like Mac OS X)")

    # 2. 身份提取（PBAC 仅采信已验签 JWT/管理员凭证，禁止未认证请求体 user_id 提权）
    auth_user = await get_current_user_optional(request)
    is_admin = bool(auth_user and auth_user.get("role") in ("super_admin", "admin", "tenant_admin"))
    guest_claims = decode_guest_session_token(request)

    # 3. 确定受保护的会话 ID 与长期偏好用户 ID（防会话固定/跨用户窃取）
    req_sid = (req.session_id or "default-session").strip()
    req_uid = (req.user_id or "").strip() or None
    issue_guest_cookie = False
    cookie_session_ids: List[str] = []

    if is_admin:
        effective_session_id = req_sid
        memory_user_id = req_uid
    elif auth_user:
        effective_session_id = req_sid
        memory_user_id = str(auth_user.get("user_id") or auth_user.get("sub") or "") or None
    elif guest_claims:
        guest_uid = str(guest_claims.get("user_id") or "")
        guest_sids = list(guest_claims.get("session_ids") or [])
        if guest_claims.get("session_id") and guest_claims["session_id"] not in guest_sids:
            guest_sids.append(str(guest_claims["session_id"]))
        memory_user_id = guest_uid or None
        if req_sid in guest_sids or orchestrator.memory_store.load_ledger(req_sid) is None:
            effective_session_id = req_sid
            if req_sid not in guest_sids:
                guest_sids.append(req_sid)
                issue_guest_cookie = True
                cookie_session_ids = guest_sids
        else:
            # 试图挂载他人的已有 session_id -> 回退至当前访客已签发的稳定会话，防止刷出无限随机 session
            fallback_sid = str(guest_claims.get("session_id") or "")
            if fallback_sid:
                effective_session_id = fallback_sid
            else:
                effective_session_id = f"hg-ses-{secrets.token_hex(12)}"
                guest_sids.append(effective_session_id)
                issue_guest_cookie = True
                cookie_session_ids = guest_sids
    else:
        # 无 Cookie 首次调用：仅当目标 session_id/user_id 均尚未被他人占用时绑定并下发 HttpOnly 签名 Cookie
        session_taken = req_sid != "default-session" and orchestrator.memory_store.load_ledger(req_sid) is not None
        effective_session_id = f"hg-ses-{secrets.token_hex(12)}" if session_taken else req_sid
        if req_uid:
            uid_taken = bool(orchestrator.memory_store.get_user_preferences(req_uid))
            memory_user_id = None if uid_taken else req_uid
        else:
            memory_user_id = f"hg-usr-{secrets.token_hex(12)}"
        issue_guest_cookie = True
        cookie_session_ids = [effective_session_id]

    # 4. 双层不可绕过频控：会话/已认证用户 20 RPM + 强制 IP 硬顶 40 RPM
    if auth_user and (auth_user.get("user_id") or auth_user.get("sub")):
        session_rate_key = f"user:{auth_user.get('user_id') or auth_user.get('sub')}"
    elif effective_session_id and effective_session_id != "default-session":
        session_rate_key = f"session:{real_client_ip}:{effective_session_id}"
    else:
        session_rate_key = f"ip_anon:{real_client_ip}"
    enforce_rate_limit(session_rate_key, limiter=global_rate_limiter)
    enforce_rate_limit(f"ip:{real_client_ip}", limiter=ip_hard_rate_limiter)

    # 5. 非管理员锁定高成本调试开关，防止公网穿透缓存刷上游额度
    effective_refresh_jev = bool(req.refresh_jev) if is_admin else False
    effective_remote_embedding = bool(req.allow_remote_embedding) if is_admin else False

    sse_generator = orchestrator.stream_chat(
        query=user_query,
        session_id=effective_session_id,
        history=req.history,
        refresh_jev=effective_refresh_jev,
        allow_remote_llm=req.allow_remote_llm,
        allow_remote_embedding=effective_remote_embedding,
        retrieval_mode=req.retrieval_mode,
        tenant_id=req.tenant_id or "platform_huigou",
        client_ip=real_client_ip,
        user_agent=user_agent,
        image_base64=validated_image,
        current_user=auth_user,
        strict_pbac=bool(auth_user),
        user_id=memory_user_id,
        enable_long_term_memory=req.enable_long_term_memory,
        enable_kg_reasoning=req.enable_kg_reasoning,
    )
    streaming_resp = _ClosingStreamingResponse(
        wrap_sse_stream(sse_generator),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
    if issue_guest_cookie and memory_user_id:
        set_guest_session_cookie(
            streaming_resp,
            session_id=effective_session_id,
            user_id=memory_user_id,
            request=request,
            session_ids=cookie_session_ids,
        )
    return streaming_resp


# ============================================================================
# Admin 管理后台统计与治理 API (/api/v1/admin/*)
# ============================================================================
@app.post("/api/v1/admin/login")
async def admin_login_endpoint(req: AdminLoginRequest, request: Request) -> Dict[str, Any]:
    """管理员登录接口（带 IP 防爆破限流与 PBKDF2 校验）。"""
    client_ip = _extract_client_ip(request)
    enforce_rate_limit(f"admin_login:{client_ip}", limiter=admin_login_rate_limiter)
    auth_res = analytics_service.authenticate_admin(req.username, req.password)
    if not auth_res:
        raise HTTPException(status_code=401, detail="管理员账号或密码错误")
    return {"status": "ok", **auth_res}


@app.get("/api/v1/admin/dashboard", dependencies=[Depends(get_current_admin)])
async def admin_dashboard_endpoint(
    tenant_id: Optional[str] = Query(default=None, description="按租户 ID 筛选"),
    days: int = Query(default=7, ge=1, le=30, description="统计天数范围"),
) -> Dict[str, Any]:
    """管理后台模块①：全景数据看板 (Dashboard Overview)。"""
    return analytics_service.get_dashboard_overview(tenant_id=tenant_id, days=days)


@app.get("/api/v1/admin/kg-stats", dependencies=[Depends(get_current_admin)])
async def admin_kg_stats_endpoint() -> Dict[str, Any]:
    """管理后台新增模块：领域知识图谱与机理统计看板。"""
    from app.reasoning.domain_kg import get_domain_kg

    return get_domain_kg().get_stats()


@app.get("/api/v1/admin/hallucination-audits", dependencies=[Depends(get_current_admin)])
async def admin_hallucination_audits_endpoint(
    limit: int = Query(default=50, ge=1, le=200),
) -> Dict[str, Any]:
    """管理后台新增模块：在线 L3 运行时幻觉拦截与自愈审计记录。"""
    return analytics_service.get_hallucination_audits(limit=limit)


@app.get("/api/v1/admin/conversations", dependencies=[Depends(get_current_admin)])
async def admin_conversations_endpoint(
    tenant_id: Optional[str] = Query(default=None, description="按租户筛选"),
    intent: Optional[str] = Query(default=None, description="按主意图筛选"),
    ip_keyword: Optional[str] = Query(default=None, description="按客户端 IP 或归属地搜索"),
    keyword: Optional[str] = Query(default=None, description="按提问或回答关键词搜索"),
    handoff_only: bool = Query(default=False),
    feedback_filter: Optional[str] = Query(default=None, description="like / dislike / none"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> Dict[str, Any]:
    """管理后台模块③：会话与客户端 IP 审计列表。"""
    return analytics_service.list_audit_logs(
        tenant_id=tenant_id,
        intent=intent,
        ip_keyword=ip_keyword,
        keyword=keyword,
        handoff_only=handoff_only,
        feedback_filter=feedback_filter,
        page=page,
        page_size=page_size,
    )


@app.get("/api/v1/admin/feedbacks", dependencies=[Depends(get_current_admin)])
async def admin_feedbacks_endpoint(
    tenant_id: Optional[str] = Query(default=None),
    rating: Optional[str] = Query(default=None, description="like / dislike"),
    status: Optional[str] = Query(default=None, description="pending / resolved / ignored"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> Dict[str, Any]:
    """管理后台模块④：回答好坏反馈中心（含正负评汇总与原因标签分布）。"""
    return analytics_service.list_feedbacks(
        tenant_id=tenant_id,
        rating=rating,
        status=status,
        page=page,
        page_size=page_size,
    )


@app.patch("/api/v1/admin/feedbacks/{feedback_id}", dependencies=[Depends(get_current_admin)])
async def admin_update_feedback_endpoint(
    feedback_id: str,
    req: FeedbackUpdateRequest,
) -> Dict[str, Any]:
    """管理后台模块④：标注单条客户反馈的处理状态与管理员批注。"""
    try:
        updated = analytics_service.update_feedback_status(
            feedback_id=feedback_id,
            status=req.status,
            admin_note=req.admin_note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"status": "ok", "feedback": updated}


@app.get("/api/v1/admin/rag-analytics", dependencies=[Depends(get_current_admin)])
async def admin_rag_analytics_endpoint(
    tenant_id: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    """管理后台模块⑤：RAG 检索与 C1~C5 双路径约束松弛分析。"""
    return analytics_service.get_rag_analytics(tenant_id=tenant_id)


@app.get("/api/v1/admin/token-analytics", dependencies=[Depends(get_current_admin)])
async def admin_token_analytics_endpoint(
    tenant_id: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    """管理后台模块⑥：272K 上下文与 Prefix Cache 命中率及 Token 账单统计。"""
    return analytics_service.get_token_analytics(tenant_id=tenant_id)


@app.get("/api/v1/admin/handoffs", dependencies=[Depends(get_current_admin)])
async def admin_handoffs_endpoint(
    tenant_id: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    """管理后台模块⑦：12315 暴怒维权与人工转接 P0 工单台。"""
    return analytics_service.list_handoff_tickets(tenant_id=tenant_id, status=status)


@app.patch("/api/v1/admin/handoffs/{ticket_id}", dependencies=[Depends(get_current_admin)])
async def admin_update_handoff_endpoint(
    ticket_id: str,
    req: HandoffUpdateRequest,
) -> Dict[str, Any]:
    """管理后台模块⑦：更新 P0 人工转接工单状态与处理结论。"""
    try:
        ticket = analytics_service.update_handoff_ticket(
            ticket_id=ticket_id,
            status=req.status,
            assigned_specialist=req.assigned_specialist,
            resolution_note=req.resolution_note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"status": "ok", "ticket": ticket}


@app.get("/api/v1/admin/catalog", dependencies=[Depends(get_current_admin)])
async def admin_catalog_insights_endpoint(
    category: Optional[str] = Query(default=None, description="3c / apparel / beauty"),
    sub_category: Optional[str] = Query(default=None),
    keyword: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    """管理后台模块⑦：60 SKU 商品库、3 条平台规则与 10 条模拟订单只读洞察。"""
    skus = list(orchestrator.rag_engine.catalog)
    if category:
        skus = [s for s in skus if s.get("category") == category]
    if sub_category:
        skus = [s for s in skus if s.get("sub_category") == sub_category]
    if keyword and keyword.strip():
        kw = keyword.strip().lower()
        skus = [
            s
            for s in skus
            if kw in str(s.get("sku_id", "")).lower()
            or kw in str(s.get("title", "")).lower()
            or kw in str(s.get("sub_category", "")).lower()
        ]
    return {
        "total_skus": len(orchestrator.rag_engine.catalog),
        "filtered_count": len(skus),
        "skus": skus,
        "platform_rules": list(orchestrator.order_tools.rules),
        "orders": list(orchestrator.order_tools.orders),
        "sub_categories": orchestrator.rag_engine.spec_registry.get("sub_categories", {}),
    }


@app.get("/api/v1/admin/wishlists", dependencies=[Depends(get_current_admin)])
async def admin_list_wishlists_endpoint(
    status: Optional[str] = Query(default=None, description="pending / sourcing / stocked"),
) -> Dict[str, Any]:
    """OA 管理后台：查询全平台缺货品类心愿单钩子汇总与明细。"""
    return analytics_service.list_wishlist_hooks(status=status)


@app.patch("/api/v1/admin/wishlists/{hook_id}", dependencies=[Depends(get_current_admin)])
async def admin_update_wishlist_endpoint(
    hook_id: str,
    req: WishlistUpdateRequest,
) -> Dict[str, Any]:
    """OA 管理后台：更新缺货品类心愿单采买状态与备注。"""
    try:
        updated = analytics_service.update_wishlist_hook(
            hook_id=hook_id,
            status=req.status,
            admin_note=req.admin_note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"status": "ok", "wishlist": updated}


@app.get("/api/v1/admin/context-manifest", dependencies=[Depends(get_current_admin)])
async def admin_context_manifest_endpoint() -> Dict[str, Any]:
    """启发 2：上下文缝补接口（返回全平台生效的软硬双锁、静态前缀 Hash、商品池与缺货心愿单快照）。"""
    return analytics_service.get_context_manifest()


@app.get("/api/v1/admin/runtime-status", dependencies=[Depends(get_current_admin)])
async def admin_runtime_status_endpoint() -> Dict[str, Any]:
    """管理后台研发中台：获取底层生成节点、熔断器、Jev 缓存与 Prefix Cache 运行状态快照。"""
    primary_node = orchestrator.llm_router.primary_node
    jev_cache = json.loads(settings.jev_cache_path.read_text(encoding="utf-8")) if settings.jev_cache_path.exists() else {}
    real_md5, real_static_tokens = get_static_constitution_metrics()
    return {
        "status": "ok",
        "gateway_node": primary_node.name,
        "gateway_url": _sanitize_gateway_url(primary_node.url),
        "llm_protocol": primary_node.protocol,
        "llm_model": primary_node.model,
        "llm_mode": "remote_llm" if bool(settings.llm_primary_api_key) else "deterministic_local",
        "circuit_breaker_state": primary_node.breaker.state,
        "circuit_breaker_failures": primary_node.breaker.failure_count,
        "ewma_latency_ms": primary_node.ewma_latency_ms,
        "effective_context_window": settings.effective_context_window,
        "static_prefix_md5": real_md5,
        "static_prefix_tokens": real_static_tokens,
        "jev_model": settings.jev_model,
        "jev_cache_entries": len(jev_cache.get("entries", {})),
        "embedding_model": settings.embedding_model,
        "embedding_dim": settings.embedding_dim,
        "db_backend": orchestrator.rag_engine.db_backend,
        "sku_count": len(orchestrator.rag_engine.catalog),
    }


@app.get("/api/v1/admin/eval-summary", dependencies=[Depends(get_current_admin)])
async def admin_eval_summary_endpoint() -> Dict[str, Any]:
    """管理后台研发中台：读取 50 题评测基准与三大 A/B 对照实验汇总结果。"""
    summary_path = DATA_DIR / "eval_results_summary.json"
    if not summary_path.exists():
        raise HTTPException(status_code=404, detail="data/eval_results_summary.json not found")
    return json.loads(summary_path.read_text(encoding="utf-8"))


@app.get("/api/v1/admin/paper-benchmarks", dependencies=[Depends(get_current_admin)])
async def admin_paper_benchmarks_endpoint() -> Dict[str, Any]:
    """只读返回论文四维离线基准报告。"""
    report_path = ROOT_DIR / "docs" / "eval_reports" / "final_paper_benchmark_results.json"
    if not report_path.is_file():
        raise HTTPException(status_code=404, detail="docs/eval_reports/final_paper_benchmark_results.json not found")
    return json.loads(report_path.read_text(encoding="utf-8"))


@app.get("/api/v1/admin/benchmark-queries", dependencies=[Depends(get_current_admin)])
async def admin_benchmark_queries_endpoint() -> Dict[str, Any]:
    """管理后台研发中台：读取 50 题黄金评测集全量题目与期望真值。"""
    bench_path = DATA_DIR / "eval_benchmark_50queries.json"
    if not bench_path.exists():
        raise HTTPException(status_code=404, detail="data/eval_benchmark_50queries.json not found")
    return json.loads(bench_path.read_text(encoding="utf-8"))


@app.get("/api/v1/admin/eval/attribution-audit", dependencies=[Depends(get_current_admin)])
async def admin_eval_attribution_audit_endpoint(
    layer: Optional[str] = None,
    stage: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    """管理后台研发中台：查询 CNT 六层漏斗短路判决与四层根因归因审计流水。"""
    audits = analytics_service.query_attribution_audits(
        attribution_layer=layer,
        funnel_stage=stage,
        limit=limit,
        offset=offset,
    )
    return {"status": "ok", "total": len(audits), "audits": audits}


@app.get("/api/v1/admin/eval/attribution-stats", dependencies=[Depends(get_current_admin)])
async def admin_eval_attribution_stats_endpoint() -> Dict[str, Any]:
    """管理后台研发中台：获取评测四层归因分布、六层漏斗通过率与高频根因建议统计。"""
    stats = analytics_service.get_attribution_summary_stats()
    return {"status": "ok", "stats": stats}


@app.post("/api/v1/admin/eval/trigger", dependencies=[Depends(get_current_admin)])
async def admin_eval_trigger_endpoint(req: EvalTriggerRequest) -> Dict[str, Any]:
    """管理后台评测中心：一键异步触发全量自动化评测（支持快速沙箱与实机测试模式）。"""
    try:
        task_id = analytics_service.trigger_eval_run(
            mode=req.mode,
            scenario_filter=req.scenario_filter,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "status": "started",
        "task_id": task_id,
        "mode": req.mode,
        "message": "评测任务已在后台启动",
    }


@app.get("/api/v1/admin/eval/progress/{task_id}", dependencies=[Depends(get_current_admin)])
async def admin_eval_progress_endpoint(task_id: str) -> Dict[str, Any]:
    """管理后台评测中心：轮询当前正在执行的评测进度或查询最新任务状态。"""
    progress = analytics_service.get_eval_progress(task_id)
    if not progress:
        raise HTTPException(status_code=404, detail=f"Eval task {task_id} not found")
    return progress


@app.get("/api/v1/admin/eval/cases", dependencies=[Depends(get_current_admin)])
async def admin_eval_cases_endpoint(
    scenario_group: Optional[str] = Query(default=None, description="场景组过滤"),
    audit_status: Optional[str] = Query(default=None, description="复核状态过滤 verified / pending_review"),
    case_type: Optional[str] = Query(default=None, description="类型 single_turn / multi_turn"),
    keyword: Optional[str] = Query(default=None, description="关键字检索"),
    page: int = Query(default=1, ge=1, description="页码"),
    page_size: int = Query(default=20, ge=1, le=100, description="每页条数"),
) -> Dict[str, Any]:
    """管理后台评测中心：分页查询基准题库与质检复核列表。"""
    return analytics_service.list_eval_cases(
        scenario_group=scenario_group,
        audit_status=audit_status,
        case_type=case_type,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )


@app.patch("/api/v1/admin/eval/cases/{case_id}", dependencies=[Depends(get_current_admin)])
async def admin_update_eval_case_endpoint(case_id: str, req: EvalCaseUpdateRequest) -> Dict[str, Any]:
    """管理后台评测中心：在线修订单个用例的标杆标准回答与复核状态。"""
    try:
        updated = analytics_service.update_eval_case(
            case_id=case_id,
            standard_response=req.standard_response,
            audit_status=req.audit_status,
            hard_constraints=req.hard_constraints,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"status": "ok", "case": updated}


@app.post("/api/v1/admin/eval/adopt-feedback", dependencies=[Depends(get_current_admin)])
async def admin_adopt_feedback_endpoint(req: EvalAdoptFeedbackRequest) -> Dict[str, Any]:
    """管理后台评测中心：将 C 端点踩反馈或转人工工单直接收录为官方基准用例。"""
    try:
        new_case = analytics_service.adopt_feedback_as_case(
            source_type=req.source_type,
            source_id=req.source_id,
            scenario_group=req.scenario_group,
            standard_response=req.standard_response,
            query_text=req.query_text,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        raise HTTPException(status_code=400, detail="收录基准用例失败，请检查提交参数后重试")
    return {"status": "ok", "new_case_id": new_case.get("case_id"), "case": new_case}


@app.get("/api/v1/admin/audit-logs", dependencies=[Depends(get_current_admin)])
async def admin_audit_logs_endpoint(
    operator_id: Optional[str] = Query(default=None, description="按操作人筛选"),
    action: Optional[str] = Query(default=None, description="按动作类型筛选"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> Dict[str, Any]:
    """管理后台模块⑩：全量管理员操作审计记录与快照查看。"""
    return analytics_service.list_admin_audit_logs(
        operator_id=operator_id,
        action=action,
        page=page,
        page_size=page_size,
    )



# 若独立前端已完成构建，自动挂载 /h5 与 /admin 静态资源
if H5_DIST_DIR.exists():
    app.mount(
        "/h5",
        StaticFiles(directory=str(H5_DIST_DIR), html=True),
        name="h5_frontend",
    )

if ADMIN_DIST_DIR.exists():
    app.mount(
        "/admin",
        StaticFiles(directory=str(ADMIN_DIST_DIR), html=True),
        name="admin_frontend",
    )
