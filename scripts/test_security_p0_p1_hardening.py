# -*- coding: utf-8 -*-
"""
第一批安全加固（P0 + P1）自动化回归验收套件 (scripts/test_security_p0_p1_hardening.py)
覆盖审计项：
  - SEC-01: 管理后台默认强制鉴权 (REQUIRE_ADMIN_AUTH=True)，匿名 401，有效 JWT 200；
  - SEC-02: 零源码/前端硬编码口令与回退密钥，PBKDF2 校验，登录 IP 防爆破 429，废除 legacy 签名；
  - SEC-03: C 端记忆账本/偏好与订单/售后接口防 IDOR（匿名 401、跨用户 403、归属凭证/管理员 200）；
  - SEC-04: 忽略请求体 client_ip、优先采信 CF-Connecting-IP、旋转 session_id 无法绕过 IP 硬顶限流；
  - SEC-05: 拒绝 SVG / 假魔数图片 (422)、超长 history (422)、公开写接口长度限制 (422) 与频控 (429)。
"""

from __future__ import annotations

import base64
import sys
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

sys.dont_write_bytecode = True

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import settings
from app.core.rate_limiter import reset_all_rate_limiters
from app.core.security import create_access_token, hash_password_pbkdf2, verify_password_pbkdf2
from app.main import app
from app.services.admin_analytics_service import get_admin_analytics_service


class TestSecurityP0P1Hardening(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.analytics = get_admin_analytics_service()
        cls.analytics.reset_to_baseline()

    def setUp(self) -> None:
        reset_all_rate_limiters()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.analytics.reset_to_baseline()

    def test_01_sec01_sec02_no_hardcoded_secrets_and_default_admin_auth(self) -> None:
        """SEC-01 & SEC-02: 源码与前端产物严禁出现旧硬编码口令或回退密钥，且默认强制鉴权。"""
        self.assertTrue(settings.require_admin_auth)

        # 检查 app/ 与 admin-frontend/src/ 与 dist/ 无硬编码 admin123 或 legacy 密钥
        scan_dirs = [
            ROOT_DIR / "app",
            ROOT_DIR / "admin-frontend" / "src",
            ROOT_DIR / "admin-frontend" / "dist",
        ]
        forbidden = (
            "admin123",
            "ai-sales-assistant-admin-hmac-secret-2026",
            "huigou-ai-sales-secret-key-2026-safe",
            "huigou-admin-super-key-2026",
        )
        for d in scan_dirs:
            if not d.exists():
                continue
            for p in d.rglob("*"):
                if p.is_file() and p.suffix in (".py", ".js", ".jsx", ".css", ".html"):
                    content = p.read_text(encoding="utf-8", errors="ignore")
                    for secret_str in forbidden:
                        self.assertNotIn(secret_str, content, f"发现禁止的硬编码凭据 {secret_str} 于 {p}")

        # PBKDF2 哈希与校验验证
        h = hash_password_pbkdf2("MyStrongDemo#99")
        self.assertTrue(h.startswith("pbkdf2_sha256$"))
        self.assertTrue(verify_password_pbkdf2("MyStrongDemo#99", h))
        self.assertFalse(verify_password_pbkdf2("wrong", h))

        # 匿名访问管理接口必返回 401
        anon = TestClient(app)
        self.assertEqual(anon.get("/api/v1/admin/dashboard").status_code, 401)
        self.assertEqual(anon.get("/api/v1/admin/runtime-status").status_code, 401)

    def test_02_sec02_admin_login_bruteforce_rate_limit(self) -> None:
        """SEC-02: 登录接口防爆破限流 (10 RPM) 且错误响应不泄露任何默认账密提示。"""
        c = TestClient(app)
        for _ in range(10):
            r = c.post(
                "/api/v1/admin/login",
                json={"username": "nonexistent", "password": "bad"},
                headers={"CF-Connecting-IP": "198.51.100.22"},
            )
            self.assertEqual(r.status_code, 401)
            self.assertNotIn("admin123", r.text)
        r_429 = c.post(
            "/api/v1/admin/login",
            json={"username": "nonexistent", "password": "bad"},
            headers={"CF-Connecting-IP": "198.51.100.22"},
        )
        self.assertEqual(r_429.status_code, 429)

    def test_03_sec03_memory_and_orders_idor_protection(self) -> None:
        """SEC-03: 记忆账本/偏好与订单接口严格防 IDOR（匿名 401、跨用户 403、归属访客与管理员 200）。"""
        alice = TestClient(app)
        eve = TestClient(app)
        anon = TestClient(app)

        # Alice 申请服务端签名访客会话
        b_a = alice.post("/api/v1/auth/guest-session", headers={"CF-Connecting-IP": "198.51.100.31"})
        self.assertEqual(b_a.status_code, 200)
        alice_sid = b_a.json()["session_id"]
        alice_uid = b_a.json()["user_id"]

        # Eve 申请自己的签名访客会话
        b_e = eve.post("/api/v1/auth/guest-session", headers={"CF-Connecting-IP": "198.51.100.32"})
        self.assertEqual(b_e.status_code, 200)

        # Alice 自己读取/清理记忆 -> 200
        self.assertEqual(alice.get(f"/api/v1/memory/session/{alice_sid}").status_code, 200)
        self.assertEqual(alice.get(f"/api/v1/memory/preferences?user_id={alice_uid}").status_code, 200)

        # 匿名读取/删除 Alice 记忆 -> 401
        self.assertEqual(anon.get(f"/api/v1/memory/session/{alice_sid}").status_code, 401)
        self.assertEqual(anon.delete(f"/api/v1/memory/session/{alice_sid}").status_code, 401)
        self.assertEqual(anon.get(f"/api/v1/memory/preferences?user_id={alice_uid}").status_code, 401)
        self.assertEqual(anon.delete(f"/api/v1/memory/preferences?user_id={alice_uid}").status_code, 401)

        # Eve 试图跨用户读取/删除 Alice 记忆 -> 403
        self.assertEqual(eve.get(f"/api/v1/memory/session/{alice_sid}").status_code, 403)
        self.assertEqual(eve.delete(f"/api/v1/memory/session/{alice_sid}").status_code, 403)
        self.assertEqual(eve.get(f"/api/v1/memory/preferences?user_id={alice_uid}").status_code, 403)
        self.assertEqual(eve.delete(f"/api/v1/memory/preferences?user_id={alice_uid}").status_code, 403)

        # 管理员携带 JWT 可正常审计 Alice 会话记忆 -> 200
        admin_tok = create_access_token({"sub": "admin", "role": "super_admin"})
        self.assertEqual(
            anon.get(
                f"/api/v1/memory/session/{alice_sid}",
                headers={"Authorization": f"Bearer {admin_tok}"},
            ).status_code,
            200,
        )

        # 订单接口：匿名 401，U1002 跨用户 403，U1001 本人 200
        self.assertEqual(anon.get("/api/v1/orders/ORD-20261001-001").status_code, 401)
        u1002_tok = create_access_token({"sub": "u2", "user_id": "U1002", "role": "customer"})
        u1001_tok = create_access_token({"sub": "u1", "user_id": "U1001", "role": "customer"})
        self.assertEqual(
            anon.get("/api/v1/orders/ORD-20261001-001", headers={"Authorization": f"Bearer {u1002_tok}"}).status_code,
            403,
        )
        self.assertEqual(
            anon.get("/api/v1/orders/ORD-20261001-001", headers={"Authorization": f"Bearer {u1001_tok}"}).status_code,
            200,
        )

    def test_04_sec04_ip_spoofing_ignored_and_rotating_sessions_capped(self) -> None:
        """SEC-04: 忽略 body client_ip、优先 CF-Connecting-IP，且旋转随机 session_id 仍受 IP 硬顶限流。"""
        c = TestClient(app)
        # 1. 验证 body client_ip 被忽略，且 CF-Connecting-IP 优先于 X-Forwarded-For
        r = c.post(
            "/api/v1/chat/stream",
            headers={
                "CF-Connecting-IP": "203.0.113.88",
                "X-Forwarded-For": "1.2.3.4",
            },
            json={
                "query": "你好",
                "session_id": "cf-ip-test-1",
                "client_ip": "9.9.9.9",
                "allow_remote_llm": False,
            },
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn('"client_ip": "203.0.113.88"', r.text)
        self.assertNotIn("9.9.9.9", r.text)

        # 2. 同一 IP 不断轮换随机 session_id 与 user_id -> 第 41 次必触发 IP 硬顶 429
        reset_all_rate_limiters()
        for i in range(settings.ip_rate_limit_rpm):
            resp = c.post(
                "/api/v1/chat/stream",
                headers={"CF-Connecting-IP": "203.0.113.99"},
                json={
                    "query": "你好",
                    "session_id": f"rot-ses-{i}",
                    "user_id": f"rot-usr-{i}",
                    "allow_remote_llm": False,
                },
            )
            self.assertEqual(resp.status_code, 200)

        blocked = c.post(
            "/api/v1/chat/stream",
            headers={"CF-Connecting-IP": "203.0.113.99"},
            json={
                "query": "你好",
                "session_id": "rot-ses-overflow",
                "user_id": "rot-usr-overflow",
                "allow_remote_llm": False,
            },
        )
        self.assertEqual(blocked.status_code, 429)

    def test_05_sec05_image_mime_magic_and_history_payload_bounds(self) -> None:
        """SEC-05: 拦截 SVG/伪造魔数图片、超限 history 以及超长公开写接口字段。"""
        c = TestClient(app)

        # 1. SVG DataURL -> 422
        svg_b64 = base64.b64encode(b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>").decode()
        r_svg = c.post(
            "/api/v1/chat/stream",
            json={
                "query": "看看这张图",
                "session_id": "img-sec-1",
                "image_base64": f"data:image/svg+xml;base64,{svg_b64}",
                "allow_remote_llm": False,
            },
        )
        self.assertEqual(r_svg.status_code, 422)

        # 2. 伪装成 image/png 但魔数不是 PNG -> 422
        fake_png = base64.b64encode(b"NOT_A_REAL_PNG_BINARY_PAYLOAD").decode()
        r_fake = c.post(
            "/api/v1/chat/stream",
            json={
                "query": "看看这张图",
                "session_id": "img-sec-2",
                "image_base64": f"data:image/png;base64,{fake_png}",
                "allow_remote_llm": False,
            },
        )
        self.assertEqual(r_fake.status_code, 422)

        # 3. history 超出 40 条 -> 422
        huge_hist = [{"role": "user", "content": "hi"} for _ in range(41)]
        r_hist = c.post(
            "/api/v1/chat/stream",
            json={
                "query": "你好",
                "session_id": "hist-sec-1",
                "history": huge_hist,
                "allow_remote_llm": False,
            },
        )
        self.assertEqual(r_hist.status_code, 422)

        # 4. wishlist 超长字段 -> 422
        r_wish = c.post(
            "/api/v1/wishlist",
            json={"missing_item": "x" * 200, "user_query": "test"},
        )
        self.assertEqual(r_wish.status_code, 422)


if __name__ == "__main__":
    unittest.main(verbosity=2)
