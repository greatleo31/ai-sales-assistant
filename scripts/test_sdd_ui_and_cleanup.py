# -*- coding: utf-8 -*-
"""
TDD 验收套件 4：大破大立（清除多租户与玻璃拟态）及 H5/Admin UI/UX 升级契约
对应 SDD：REQ-E5 / 04_CONTRACTS §2.3, §5
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


class TestSDDUIAndArchitectureCleanup(unittest.TestCase):
    def test_01_legacy_multitenant_endpoints_removed(self) -> None:
        from app.main import app

        client = TestClient(app)
        self.assertEqual(client.get("/api/v1/tenants/public").status_code, 404)
        self.assertEqual(client.get("/api/v1/admin/tenants").status_code, 404)

    def test_02_h5_design_md_no_glassmorphism_no_emoji_and_new_components(self) -> None:
        h5_dir = ROOT_DIR / "h5-frontend" / "src"
        self.assertFalse((h5_dir / "styles" / "ios27-glass.css").exists(), "应移除玻璃拟态旧样式文件")
        css_file = h5_dir / "styles" / "huigou-mobile.css"
        self.assertTrue(css_file.exists(), "应创建纯净规范样式 huigou-mobile.css")
        css_text = css_file.read_text(encoding="utf-8")
        self.assertNotIn("backdrop-filter", css_text)
        self.assertIn("oklch(", css_text)

        all_h5_code = "\n".join(
            p.read_text(encoding="utf-8")
            for p in h5_dir.rglob("*")
            if p.suffix in (".js", ".jsx", ".css")
        )
        for forbidden_emoji in ("⚡", "👍", "👎", "💡", "⚖️", "🧪", "📊"):
            self.assertNotIn(forbidden_emoji, all_h5_code, f"H5 源码严禁出现 Emoji: {forbidden_emoji}")

        # 验证模块化新组件与新契约对接
        self.assertIn("KGCausalCard", all_h5_code)
        self.assertIn("TradeoffMatrixCard", all_h5_code)
        self.assertIn("MemoryDrawer", all_h5_code)
        self.assertIn("ui_cards_sync", all_h5_code)
        self.assertIn("grounding_patch", all_h5_code)

    def test_03_admin_modular_cockpit_and_no_emoji(self) -> None:
        admin_dir = ROOT_DIR / "admin-frontend" / "src"
        all_admin_code = "\n".join(
            p.read_text(encoding="utf-8")
            for p in admin_dir.rglob("*")
            if p.suffix in (".js", ".jsx", ".css")
        )
        for forbidden_emoji in ("⚡", "👍", "👎", "💡", "⚖️", "🧪", "📊"):
            self.assertNotIn(forbidden_emoji, all_admin_code, f"Admin 源码严禁出现 Emoji: {forbidden_emoji}")

        self.assertIn("/api/v1/admin/kg-stats", all_admin_code)
        self.assertIn("/api/v1/admin/hallucination-audits", all_admin_code)
        self.assertNotIn("/api/v1/admin/tenants", all_admin_code)
        self.assertTrue((admin_dir / "components").exists(), "Admin 应拆分模块化 components 目录")

    def test_04_orchestrator_covers_all_21_subcategories(self) -> None:
        from app.core.chat_orchestrator import VALID_IN_CATALOG_SUB_CATEGORIES

        self.assertGreaterEqual(len(VALID_IN_CATALOG_SUB_CATEGORIES), 21)
        self.assertIn("bone_conduction_earphone", VALID_IN_CATALOG_SUB_CATEGORIES)
        self.assertIn("smart_watch", VALID_IN_CATALOG_SUB_CATEGORIES)
        self.assertIn("sun_protection_clothing", VALID_IN_CATALOG_SUB_CATEGORIES)


if __name__ == "__main__":
    unittest.main()
