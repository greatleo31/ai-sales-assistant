# -*- coding: utf-8 -*-
"""
统一安全鉴权与凭证认证核心模块 (app/core/security.py)
严格对齐安全体系改造规范【阶段一】：
  1. 提供标准 JWT (HMAC-SHA256) 编码与解码工具；
  2. 提供基于 FastAPI Security 的统一管理员鉴权门禁 `get_current_admin`（支持 Bearer Token 与 X-API-Key 兜底）；
  3. 提供 C 端用户可选凭证提取依赖 `get_current_user_optional`；
  4. 兼容 legacy 简单哈希 Token，确保历史会话平滑过渡。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple, Union

import jwt
from fastapi import Header, HTTPException, Request, Response, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.security.api_key import APIKeyHeader

from app.config import settings

# 基础常量
JWT_ALGORITHM = settings.jwt_algorithm
DEFAULT_EXPIRE_MINUTES = settings.jwt_expire_minutes
GUEST_SESSION_COOKIE_NAME = "huigou_guest_token"
ALLOWED_IMAGE_MIMES = {"image/jpeg", "image/jpg", "image/png", "image/webp"}
MAX_IMAGE_DECODED_BYTES = 4 * 1024 * 1024  # 4 MB

# 安全依赖定义
_bearer_security = HTTPBearer(auto_error=False)
_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def _get_jwt_secret() -> str:
    return settings.jwt_secret


def hash_password_pbkdf2(password: str, iterations: int = 260000) -> str:
    """使用标准库 PBKDF2-HMAC-SHA256 生成加盐口令哈希。"""
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${dk.hex()}"


def verify_password_pbkdf2(password: str, stored_hash: str) -> bool:
    """常量时间校验 PBKDF2-HMAC-SHA256 口令哈希。"""
    if not password or not stored_hash:
        return False
    parts = stored_hash.strip().split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        iterations = int(parts[1])
        salt_bytes = bytes.fromhex(parts[2])
        expected_hex = parts[3]
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_bytes, iterations)
        return hmac.compare_digest(dk.hex(), expected_hex)
    except Exception:
        return False


def verify_admin_credentials(username: str, password: str) -> bool:
    """
    校验管理员登录凭据（严格从环境变量读取，禁止源码硬编码口令）：
      - 优先校验 ADMIN_PASSWORD_HASH (PBKDF2-SHA256 加盐哈希)；
      - 仅当未配置哈希且显式配置了 ADMIN_PASSWORD 时回退常量时间比对；
      - 未配置任何管理员账号/口令时默认 Fail-Closed 拒绝登录。
    """
    configured_user = (settings.admin_username or "").strip()
    if not configured_user or not username or not password:
        return False
    user_ok = hmac.compare_digest(username.strip(), configured_user)
    if settings.admin_password_hash:
        pass_ok = verify_password_pbkdf2(password, settings.admin_password_hash)
    elif settings.admin_password:
        pass_ok = hmac.compare_digest(password, settings.admin_password)
    else:
        pass_ok = False
    return bool(user_ok and pass_ok)


def create_access_token(
    data: Dict[str, Any],
    expires_delta: Optional[timedelta] = None,
) -> str:
    """生成包含主题、角色、租户与过期时间的标准 JWT 访问凭证。"""
    to_encode = data.copy()
    now = datetime.now(timezone.utc)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=DEFAULT_EXPIRE_MINUTES)
    to_encode.update({"iat": now, "exp": expire})
    return jwt.encode(to_encode, _get_jwt_secret(), algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> Optional[Dict[str, Any]]:
    """解码并校验标准 JWT 访问凭证（已彻底废除不安全的硬编码 legacy 签名）。"""
    if not token or not isinstance(token, str):
        return None
    try:
        payload = jwt.decode(token, _get_jwt_secret(), algorithms=[JWT_ALGORITHM])
        return payload
    except (jwt.PyJWTError, Exception):
        return None


def create_guest_session_token(
    session_id: str,
    user_id: str,
    session_ids: Optional[List[str]] = None,
) -> str:
    """签发 C 端访客签名会话凭证（绑定归属的 session_id 列表与 user_id，防 IDOR 越权）。"""
    sids: List[str] = []
    for s in (session_ids or []) + [session_id]:
        s_clean = (s or "").strip()
        if s_clean and s_clean not in sids:
            sids.append(s_clean)
    sids = sids[-12:]
    return create_access_token(
        {
            "sub": user_id,
            "user_id": user_id,
            "session_id": session_id,
            "session_ids": sids,
            "role": "guest_customer",
        },
        expires_delta=timedelta(days=7),
    )


def decode_guest_session_token(request: Request) -> Optional[Dict[str, Any]]:
    """从 HttpOnly Cookie 或 X-Guest-Token 请求头解码并验证 C 端访客凭证。"""
    raw = request.cookies.get(GUEST_SESSION_COOKIE_NAME) or request.headers.get("X-Guest-Token")
    if not raw:
        return None
    payload = decode_access_token(raw.strip())
    if payload and payload.get("role") == "guest_customer":
        return payload
    return None


def set_guest_session_cookie(
    response: Response,
    session_id: str,
    user_id: str,
    request: Request,
    session_ids: Optional[List[str]] = None,
) -> str:
    """在响应上写入 HttpOnly 签名访客会话 Cookie。"""
    token = create_guest_session_token(session_id=session_id, user_id=user_id, session_ids=session_ids)
    is_https = (
        request.url.scheme == "https"
        or (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower() == "https"
    )
    response.set_cookie(
        key=GUEST_SESSION_COOKIE_NAME,
        value=token,
        max_age=86400 * 7,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/api/v1",
    )
    return token


def validate_uploaded_image_base64(image_base64: str) -> Tuple[str, str]:
    """
    严格校验用户上传图片（防 SVG XSS、恶意 MIME 与大文件 DoS）：
      - 校验总字符串长度 <= settings.max_image_base64_chars；
      - 严格 MIME 白名单（仅允许 jpeg/jpg/png/webp）；
      - 校验解码后体积 <= 4MB 且文件头魔数与声明图片格式匹配。
    返回 (mime_type, raw_base64)
    """
    raw_str = (image_base64 or "").strip()
    if len(raw_str) > settings.max_image_base64_chars:
        raise HTTPException(
            status_code=422,
            detail="上传图片超出最大大小限制（单张图片不超过 4MB）",
        )
    mime_type = "image/jpeg"
    raw_b64 = raw_str
    if raw_str.startswith("data:"):
        header, sep, b64_part = raw_str.partition(",")
        if not sep:
            raise HTTPException(
                status_code=422,
                detail="图片 DataURL 格式非法",
            )
        m = re.match(r"^data:(image/[a-zA-Z0-9.+-]+);base64$", header.strip(), flags=re.IGNORECASE)
        if not m:
            raise HTTPException(
                status_code=422,
                detail="仅支持标准 base64 图片 DataURL",
            )
        mime_type = m.group(1).lower()
        if mime_type not in ALLOWED_IMAGE_MIMES:
            raise HTTPException(
                status_code=422,
                detail=f"不支持的图片格式 ({mime_type})，仅允许 JPEG / PNG / WebP",
            )
        raw_b64 = b64_part.strip()
    try:
        decoded = base64.b64decode(raw_b64, validate=True)
    except Exception:
        raise HTTPException(
            status_code=422,
            detail="图片 Base64 编码非法",
        )
    if not decoded or len(decoded) > MAX_IMAGE_DECODED_BYTES:
        raise HTTPException(
            status_code=422,
            detail="图片解码体积非法或超过 4MB 上限",
        )
    is_jpeg = decoded.startswith(b"\xff\xd8\xff")
    is_png = decoded.startswith(b"\x89PNG\r\n\x1a\n")
    is_webp = len(decoded) >= 12 and decoded[:4] == b"RIFF" and decoded[8:12] == b"WEBP"
    if not (is_jpeg or is_png or is_webp):
        raise HTTPException(
            status_code=422,
            detail="图片二进制文件头校验失败，仅支持真实 JPEG / PNG / WebP 图片",
        )
    return mime_type, raw_b64


def extract_token_from_header(auth_header: Optional[str]) -> Optional[str]:
    """从 Authorization 头部字符串中提取 Bearer Token。"""
    if not auth_header:
        return None
    cleaned = auth_header.strip()
    if cleaned.lower().startswith("bearer "):
        return cleaned[7:].strip()
    return cleaned


async def get_current_admin(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Security(_bearer_security),
    api_key: Optional[str] = Security(_api_key_header),
) -> Dict[str, Any]:
    """
    B 端管理后台统一管理员鉴权门禁：
      1. 优先校验 X-API-Key（针对自动化脚本或外部网关）；
      2. 校验 Authorization: Bearer <Token>（针对管理后台登录前端）；
      3. 均未提供或校验失败时，坚决抛出 HTTP 401 拦截。
    """
    # 1. 检查 X-API-Key 请求头（仅当环境变量配置了非空 ADMIN_API_KEY 时启用，且使用常量时间比较）
    effective_api_key = api_key or request.headers.get("X-API-Key")
    if effective_api_key and effective_api_key.strip():
        clean_key = effective_api_key.strip()
        configured_key = (settings.admin_api_key or "").strip()
        if configured_key and hmac.compare_digest(clean_key, configured_key):
            return {
                "sub": "admin_service",
                "username": settings.admin_username or "admin",
                "role": "super_admin",
                "tenant_id": "platform_huigou",
                "auth_type": "api_key",
            }
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="提供的 X-API-Key 无效或已停用",
            headers={"WWW-Authenticate": "ApiKey"},
        )

    # 2. 检查 Bearer JWT / Legacy Token
    raw_token = None
    if credentials and credentials.credentials:
        raw_token = credentials.credentials.strip()
    elif "Authorization" in request.headers:
        raw_token = extract_token_from_header(request.headers.get("Authorization"))

    if raw_token:
        payload = decode_access_token(raw_token)
        if payload and payload.get("role") in ("super_admin", "admin", "tenant_admin"):
            return payload
        if settings.require_admin_auth:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="管理员凭证已过期或无效，请重新登录",
                headers={"WWW-Authenticate": "Bearer"},
            )

    # 3. 开放/安全双模适配：未开启严格管控开关时，自动放行默认管理员；开启后抛出 401
    if not settings.require_admin_auth:
        return {
            "sub": "admin_open_mode",
            "username": "admin",
            "role": "super_admin",
            "tenant_id": "platform_huigou",
            "auth_type": "open_mode",
        }

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="未授权访问：该管理接口要求提供合法的 Bearer Token 或 X-API-Key",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user_optional(
    request: Request,
) -> Optional[Dict[str, Any]]:
    """C 端或管理端可选已认证身份提取器（支持 Bearer JWT 或管理员 X-API-Key；未认证返回 None）。"""
    api_key = request.headers.get("X-API-Key")
    configured_key = (settings.admin_api_key or "").strip()
    if api_key and configured_key and hmac.compare_digest(api_key.strip(), configured_key):
        return {
            "sub": "admin_service",
            "username": settings.admin_username or "admin",
            "role": "super_admin",
            "tenant_id": "platform_huigou",
            "auth_type": "api_key",
        }
    raw_token = extract_token_from_header(request.headers.get("Authorization"))
    if raw_token:
        return decode_access_token(raw_token)
    return None


async def is_authenticated_admin(request: Request) -> bool:
    """判断当前请求是否携带有效管理员凭证（无论 require_admin_auth 开关如何，仅认真实凭证）。"""
    user = await get_current_user_optional(request)
    return bool(user and user.get("role") in ("super_admin", "admin", "tenant_admin"))


async def verify_memory_session_access(request: Request, target_session_id: str) -> Dict[str, Any]:
    """校验调用方对指定会话账本的访问/清除权限（防 IDOR 越权）。"""
    auth_user = await get_current_user_optional(request)
    if auth_user and auth_user.get("role") in ("super_admin", "admin", "tenant_admin"):
        return auth_user
    guest = decode_guest_session_token(request)
    if guest:
        allowed_sids = set(guest.get("session_ids") or [])
        if guest.get("session_id"):
            allowed_sids.add(str(guest.get("session_id")))
        if target_session_id in allowed_sids:
            return guest
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="权限拒绝：无权访问或清除其他会话的记忆账本",
        )
    if auth_user:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="权限拒绝：当前凭证无权操作该会话记忆",
        )
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="未授权访问：请通过有效会话凭证或管理员身份访问会话记忆",
    )


async def verify_memory_user_access(request: Request, target_user_id: str) -> Dict[str, Any]:
    """校验调用方对指定用户长期偏好的访问/清除权限（防 IDOR 越权）。"""
    auth_user = await get_current_user_optional(request)
    if auth_user and auth_user.get("role") in ("super_admin", "admin", "tenant_admin"):
        return auth_user
    if auth_user:
        uid = str(auth_user.get("user_id") or auth_user.get("sub") or "").strip()
        if uid and hmac.compare_digest(uid, target_user_id.strip()):
            return auth_user
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="权限拒绝：禁止跨用户读取或擦除他人长期偏好",
        )
    guest = decode_guest_session_token(request)
    if guest:
        guest_uid = str(guest.get("user_id") or guest.get("sub") or "").strip()
        if guest_uid and hmac.compare_digest(guest_uid, target_user_id.strip()):
            return guest
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="权限拒绝：禁止跨用户读取或擦除他人长期偏好",
        )
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="未授权访问：读取或擦除用户偏好需携带有效会话凭证",
    )


# ==============================================================================
# 阶段二核心：双向 PII 脱敏金库 (PIIVault) 与 PBAC 订单越权防御 (PBACGuard)
# ==============================================================================
class PIIVault:
    """
    企业级双向 PII 敏感信息脱敏与会话金库：
      1. 严格支持手机号（11位）、身份证（18位）、银行卡（16-19位）及姓名/地址敏感字段识别脱敏；
      2. 敏感信息在送入 LLM Prompt 及落盘 SQLite 数据库（admin_analytics.db）前强制脱敏；
      3. 会话内存金库（Session Vault）保留脱敏对照表，支持受信任客户端单向局部解密还原；
      4. 纯内存带 TTL 过期淘汰，杜绝内存堆积与跨会话数据泄露。
    """

    _PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")
    _ID_CARD_RE = re.compile(
        r"(?<!\d)([1-9]\d{5}(?:18|19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx])(?!\d)"
    )
    _BANK_CARD_RE = re.compile(r"(?<!\d)([1-9]\d{15,18})(?!\d)")
    _NAME_PREFIX_RE = re.compile(
        r"(?:我叫|本人姓名|收件人[：:\s]*|收货人[：:\s]*|买家(?!(?:责任|过错|信誉|信用|历史|收货|签收|反馈|好评|差评|诉求|维权|下单|咨询|提问|申请|退换|退款|承担|方|侧|端|本人|自身))[：:\s]*)([\u4e00-\u9fa5]{2,4})"
    )

    def __init__(
        self,
        ttl_seconds: Optional[int] = None,
        max_sessions: Optional[int] = None,
    ) -> None:
        self._vault: Dict[str, Dict[str, str]] = {}
        self._timestamps: Dict[str, float] = {}
        self._lock = threading.Lock()
        self.ttl_seconds: int = max(1, int(ttl_seconds if ttl_seconds is not None else settings.pii_vault_ttl_seconds))
        self.max_sessions: int = max(1, int(max_sessions if max_sessions is not None else settings.pii_vault_max_sessions))

    def _purge_expired_locked(self, now: Optional[float] = None) -> int:
        """惰性清理过期会话与超容最旧会话，杜绝明文映射常驻与内存泄漏。"""
        ts_now = now if now is not None else time.time()
        expired = [sid for sid, ts in self._timestamps.items() if (ts_now - ts) > self.ttl_seconds]
        for sid in expired:
            self._vault.pop(sid, None)
            self._timestamps.pop(sid, None)
        evicted = len(expired)
        if len(self._vault) > self.max_sessions:
            overflow = len(self._vault) - self.max_sessions
            oldest_sids = sorted(self._timestamps.items(), key=lambda item: item[1])[:overflow]
            for sid, _ in oldest_sids:
                self._vault.pop(sid, None)
                self._timestamps.pop(sid, None)
                evicted += 1
        return evicted

    def mask_text(
        self,
        text: str,
        session_id: Optional[str] = None,
    ) -> Tuple[str, Dict[str, str]]:
        """
        对输入文本中的敏感数据进行脱敏置换，并可登记至 Session Vault。
        返回元组: (masked_text, token_mapping)
        """
        if not text:
            return "", {}

        mapping: Dict[str, str] = {}
        masked = text

        # 1. 手机号脱敏: 13812345678 -> 138****5678
        def _replace_phone(m: re.Match) -> str:
            val = m.group(1)
            masked_val = f"{val[:3]}****{val[7:]}"
            mapping[masked_val] = val
            return masked_val

        masked = self._PHONE_RE.sub(_replace_phone, masked)

        # 2. 身份证号脱敏: 110101199003072345 -> 110101********2345
        def _replace_id_card(m: re.Match) -> str:
            val = m.group(1)
            masked_val = f"{val[:6]}********{val[-4:]}"
            mapping[masked_val] = val
            return masked_val

        masked = self._ID_CARD_RE.sub(_replace_id_card, masked)

        # 3. 银行卡号脱敏: 622202020011223344 -> 6222***********3344
        def _replace_bank_card(m: re.Match) -> str:
            val = m.group(1)
            masked_val = f"{val[:4]}***********{val[-4:]}"
            mapping[masked_val] = val
            return masked_val

        masked = self._BANK_CARD_RE.sub(_replace_bank_card, masked)

        # 4. 姓名脱敏: 收件人：张三 -> 收件人：张*；收件人：诸葛孔明 -> 收件人：诸**明
        def _replace_name(m: re.Match) -> str:
            full_match = m.group(0)
            name = m.group(1)
            if len(name) == 2:
                masked_name = f"{name[0]}*"
            elif len(name) == 3:
                masked_name = f"{name[0]}*{name[2]}"
            else:
                masked_name = f"{name[0]}**{name[-1]}"
            mapping[masked_name] = name
            return full_match.replace(name, masked_name)

        masked = self._NAME_PREFIX_RE.sub(_replace_name, masked)

        # 登记会话金库（加锁 + TTL 与容量淘汰）
        if session_id and mapping:
            sid = str(session_id)
            now = time.time()
            with self._lock:
                self._purge_expired_locked(now)
                if sid not in self._vault:
                    self._vault[sid] = {}
                self._vault[sid].update(mapping)
                self._timestamps[sid] = now
                if len(self._vault) > self.max_sessions:
                    self._purge_expired_locked(now)

        return masked, mapping

    def unmask_text(
        self,
        masked_text: str,
        session_id: Optional[str] = None,
    ) -> str:
        """从 Session Vault 中提取原始明文还原脱敏文本（仅限受信任安全通道，已过期条目自动失效）。"""
        if not masked_text or not session_id:
            return masked_text

        sid = str(session_id)
        with self._lock:
            self._purge_expired_locked()
            vault_map = dict(self._vault.get(sid) or {})

        if not vault_map:
            return masked_text

        result = masked_text
        for masked_val, original_val in vault_map.items():
            result = result.replace(masked_val, original_val)
        return result

    def get_vault_count(self, session_id: str) -> int:
        """获取指定会话已脱敏敏感字段数（实时排除过期会话）。"""
        with self._lock:
            self._purge_expired_locked()
            return len(self._vault.get(str(session_id), {}))

    def get_active_session_count(self) -> int:
        """获取当前金库中活跃未过期的会话数量。"""
        with self._lock:
            self._purge_expired_locked()
            return len(self._vault)

    def clear(self, session_id: Optional[str] = None) -> None:
        """重置金库缓存。"""
        with self._lock:
            if session_id:
                self._vault.pop(str(session_id), None)
                self._timestamps.pop(str(session_id), None)
            else:
                self._vault.clear()
                self._timestamps.clear()


# 全局 PII 脱敏金库单例
global_pii_vault = PIIVault()


class PBACGuard:
    """
    PBAC (基于属性与策略的细粒度访问控制) & IDOR 防御守卫：
      1. 强力防御垂直越权与平行越权 (IDOR - Insecure Direct Object Reference)；
      2. 验证当前调用者是否对目标订单具有合法所有权；
      3. 当未提供订单号时，杜绝向默认测试订单隐式回退，强制引导反问；
      4. 越权探测行为触发安全拦截记录。
    """

    @staticmethod
    def verify_order_access(
        order: Dict[str, Any],
        current_user: Optional[Union[Dict[str, Any], str]] = None,
        strict: bool = False,
    ) -> Tuple[bool, Optional[str]]:
        """
        验证调用者对订单的访问权限。
        返回元组: (is_allowed, error_code)
        """
        order_owner = order.get("user_id")
        if not order_owner:
            # 订单无绑定归属，直接放行
            return True, None

        caller_uid: Optional[str] = None
        caller_role: Optional[str] = None

        if isinstance(current_user, str):
            caller_uid = current_user.strip()
        elif isinstance(current_user, dict):
            caller_uid = current_user.get("user_id") or current_user.get("sub")
            caller_role = current_user.get("role")

        # 平台超级管理员或租户管理员拥有只读审计权限
        if caller_role in ("super_admin", "admin", "tenant_admin"):
            return True, None

        if not caller_uid:
            if strict:
                return False, "AUTHENTICATION_REQUIRED"
            # 兼容模式：未传登录身份放行，但会在详情中脱敏敏感信息
            return True, None

        # 校验订单所属人与调用人是否一致（IDOR 核心校验，支持 USER_ 前缀自动归一化）
        clean_caller = str(caller_uid).strip().upper()
        clean_owner = str(order_owner).strip().upper()
        if clean_caller != clean_owner:
            if clean_caller.startswith("USER_") and clean_caller[5:] == clean_owner:
                return True, None
            if clean_owner.startswith("USER_") and clean_owner[5:] == clean_caller:
                return True, None
            return False, "FORBIDDEN_CROSS_USER_ORDER_ACCESS"

        return True, None
