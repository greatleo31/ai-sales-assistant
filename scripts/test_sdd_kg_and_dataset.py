# -*- coding: utf-8 -*-
"""
TDD 验收套件 2：知识图谱主链融合、Trade-off 矩阵与 110 SKU / 21 子类目数据集扩大
对应 SDD：REQ-E2, REQ-E3 / 04_CONTRACTS §2.1, §2.2, §4
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def _parse_sse(raw_text: str):
    events = {}
    for block in raw_text.replace("\r\n", "\n").split("\n\n"):
        block = block.strip()
        if not block:
            continue
        ev = "message"
        data_lines = []
        for ln in block.split("\n"):
            if ln.startswith("event:"):
                ev = ln[6:].strip()
            elif ln.startswith("data:"):
                data_lines.append(ln[5:].strip())
        ds = "\n".join(data_lines)
        if ds == "[DONE]":
            events[ev] = ds
        else:
            try:
                events[ev] = json.loads(ds)
            except Exception:
                events[ev] = ds
    return events


class TestSDDKGAndExpandedDataset(unittest.TestCase):
    def test_01_expanded_catalog_and_registry_scale(self) -> None:
        spec_reg = json.loads((ROOT_DIR / "data" / "spec_registry.json").read_text(encoding="utf-8"))
        catalog = json.loads((ROOT_DIR / "data" / "ecommerce_catalog_60skus.json").read_text(encoding="utf-8"))
        conflicts = json.loads((ROOT_DIR / "data" / "conflict_pairs.json").read_text(encoding="utf-8"))["pairs"]
        orders = json.loads((ROOT_DIR / "data" / "mock_orders.json").read_text(encoding="utf-8"))

        sub_cats = spec_reg.get("sub_categories", {})
        self.assertGreaterEqual(len(sub_cats), 21)
        self.assertIn("smart_watch", sub_cats)
        self.assertIn("sun_protection_clothing", sub_cats)
        self.assertGreaterEqual(len(catalog), 105)
        self.assertGreaterEqual(len(conflicts), 8)
        self.assertGreaterEqual(len(orders), 20)
        self.assertTrue(any(o.get("order_status") == "refunded" for o in orders))

    def test_02_kg_causal_reasoning_wired_into_live_chat_stream(self) -> None:
        from app.main import app

        client = TestClient(app)
        resp = client.post(
            "/api/v1/chat/stream",
            json={
                "query": "刷酸翻车脸颊泛红刺痛想修护屏障，预算100元以内",
                "session_id": "tdd-kg-live-01",
                "allow_remote_llm": False,
                "enable_kg_reasoning": True,
            },
        )
        self.assertEqual(resp.status_code, 200)
        ev_map = _parse_sse(resp.text)

        ui_cards = ev_map.get("ui_cards") or {}
        kg_card = ui_cards.get("kg_reasoning_card")
        self.assertIsNotNone(kg_card, "主链路应生成 kg_reasoning_card")
        self.assertEqual(kg_card.get("card_type"), "kg_reasoning_card")
        self.assertTrue(len(kg_card.get("mechanisms") or []) >= 1)
        self.assertTrue(len(kg_card.get("triple_paths") or []) >= 1)

        # 排除水杨酸棉片与含水杨酸面霜
        for pc in ui_cards.get("product_cards") or []:
            self.assertNotEqual(pc.get("sub_category"), "salicylic_pads")
            self.assertNotEqual((pc.get("specs") or {}).get("key_ingredient"), "salicylic_acid")

        # 应伴随多品权衡对比卡
        tradeoff = ui_cards.get("tradeoff_card")
        self.assertIsNotNone(tradeoff, "多商品推荐应输出确定性 tradeoff_card")
        self.assertEqual(tradeoff.get("card_type"), "tradeoff_card")
        self.assertTrue(len(tradeoff.get("candidates") or []) >= 2)

    def test_03_admin_kg_stats_endpoint_reachable(self) -> None:
        from app.core.security import create_access_token
        from app.main import app

        client = TestClient(app)
        self.assertEqual(client.get("/api/v1/admin/kg-stats").status_code, 401)
        token = create_access_token({"sub": "admin", "role": "super_admin"})
        r = client.get("/api/v1/admin/kg-stats", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertGreaterEqual(data.get("sub_category_count", 0), 21)
        self.assertGreaterEqual(data.get("sku_count", 0), 105)
        self.assertGreaterEqual(data.get("total_triples", 0), 1000)


if __name__ == "__main__":
    unittest.main()
