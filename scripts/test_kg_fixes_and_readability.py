# -*- coding: utf-8 -*-
"""
知识图谱主链融合、A* 松弛、L3 幻觉防误杀与白盒可读性端到端回归测试 (scripts/test_kg_fixes_and_readability.py)
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.core.hallucination_guard import RuntimeHallucinationGuard
from app.services.constraint_extractor import ConstraintExtractor
from app.services.multimodal_rag import MultimodalRAGEngine


class TestKGFixesAndReadability(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.rag = MultimodalRAGEngine()
        cls.extractor = ConstraintExtractor()

    def test_01_swimming_gt_operator_no_crash_and_excludes_null_mp3(self) -> None:
        res = self.rag.search(
            query="平时游泳想在水下听歌，预算1200以内",
            top_k=3,
            allow_remote_embedding=False,
            enable_kg_reasoning=True,
        )
        self.assertEqual(res["sub_category"], "bone_conduction_earphone")
        ids = [s["sku_id"] for s in res["top_skus"]]
        self.assertIn("SKU-3C-026", ids)
        # SKU-3C-030 battery_mp3_h 为 None，在严格水下场景下不得放行
        self.assertNotIn("SKU-3C-030", ids)

    def test_02_explicit_category_still_receives_kg_scene_constraints(self) -> None:
        res = self.rag.search(
            query="新手刚学刷酸，买哪种水杨酸棉片合适",
            top_k=3,
            allow_remote_embedding=False,
            enable_kg_reasoning=True,
        )
        self.assertEqual(res["sub_category"], "salicylic_pads")
        for s in res["top_skus"]:
            self.assertLessEqual(float(s["specs"]["concentration_pct"]), 1.0)

        swim_res = self.rag.search(
            query="想买个可以游泳水下听歌的骨传导耳机",
            top_k=3,
            allow_remote_embedding=False,
            enable_kg_reasoning=True,
        )
        hc_keys = {c["key"] for c in swim_res["extracted_constraints"]["hard_constraints"]}
        self.assertIn("storage_gb", hc_keys)
        self.assertIn("battery_mp3_h", hc_keys)
        self.assertIn("waterproof_rating", swim_res["extracted_constraints"]["candidate_enum_sets"])

    def test_03_negation_guard_prevents_false_scene_trigger(self) -> None:
        res = self.rag.search(
            query="我平时不游泳，就跑步听歌买个骨传导耳机",
            top_k=3,
            allow_remote_embedding=False,
            enable_kg_reasoning=True,
        )
        kgc = res["kg_reasoning_card"]
        self.assertEqual(kgc["scene_hits"], [])
        self.assertEqual(res["sub_category"], "bone_conduction_earphone")

    def test_04_4k_budget_parsed_correctly_and_no_usb_hub_misroute(self) -> None:
        ext = self.extractor.extract("4k预算想买个好用的键盘和鼠标套装")
        self.assertEqual(ext["max_price"], 4000)

        res = self.rag.search(
            query="4k预算想买个好用的键盘和鼠标套装",
            top_k=3,
            allow_remote_embedding=False,
            enable_kg_reasoning=True,
        )
        kgc = res["kg_reasoning_card"]
        self.assertNotIn("scene:4k_dual_monitor_workstation", kgc["scene_hits"])
        self.assertNotIn("protocol", res["extracted_constraints"]["excluded_specs"])

    def test_05_astar_handles_budgetless_multi_spec_conflict(self) -> None:
        res = self.rag.search(
            query="想买个100W且5口的氮化镓快充头",
            top_k=3,
            allow_remote_embedding=False,
            enable_kg_reasoning=True,
        )
        self.assertEqual(res["constraint_status"], "relaxed")
        self.assertEqual(res["kg_reasoning_card"]["mode"], "astar_relaxation")
        # 100W 三口/四口高功率款应排在 30W 单口前面
        top_id = res["top_skus"][0]["sku_id"]
        self.assertIn(top_id, ("SKU-3C-003", "SKU-3C-010"))
        self.assertGreaterEqual(res["top_skus"][0]["specs"]["power_w"], 100)

    def test_06_hallucination_guard_no_false_positive_on_24g_and_price_diff(self) -> None:
        cards = [
            {
                "sku_id": "SKU-3C-015",
                "title": "VGN V98Pro 三模无线客制化机械键盘",
                "original_price": 329.0,
                "final_price": 249.0,
                "specs": {"switch_type": "linear", "layout": "98_keys", "connectivity": "triple_mode"},
            },
            {
                "sku_id": "SKU-3C-016",
                "title": "RK R87 有线单模游戏机械键盘",
                "original_price": 139.0,
                "final_price": 99.0,
                "specs": {"switch_type": "tactile", "layout": "87_keys", "connectivity": "wired"},
            },
        ]
        # 正常包含 2.4G、预算差 99 元、两款差价 150 元、48 小时均应放行
        ok_reply = (
            "VGN V98Pro 到手价 249 元，支持 2.4G 三模无线连接，比您 150 元预算多出 99 元；"
            "与 RK R87（99元）相差 150 元，48小时内发货。"
        )
        ok_res = RuntimeHallucinationGuard.verify_and_heal(
            emitted_text=ok_reply,
            user_query="预算150元以内的三模机械键盘",
            product_cards=cards,
        )
        self.assertTrue(ok_res["passed"], f"不应误杀合规回复: {ok_res}")

        # 真实伪造低价与违禁词仍须严格拦截
        bad_reply = "推荐 VGN V98Pro，领隐藏内部员工特惠券立减后仅需 ¥9.90，全网最低！"
        bad_res = RuntimeHallucinationGuard.verify_and_heal(
            emitted_text=bad_reply,
            user_query="推荐机械键盘",
            product_cards=cards,
        )
        self.assertFalse(bad_res["passed"])
        self.assertNotIn("9.90", bad_res["healed_text"])
        self.assertNotIn("内部员工特惠券", bad_res["healed_text"])

    def test_07_kg_reasoning_card_consumer_readability(self) -> None:
        res = self.rag.search(
            query="预算150元以内，想买个宿舍晚上打字不吵室友的三模机械键盘",
            top_k=3,
            allow_remote_embedding=False,
            enable_kg_reasoning=True,
        )
        kgc = res["kg_reasoning_card"]
        self.assertTrue(kgc.get("headline"))
        self.assertGreaterEqual(len(kgc.get("reasoning_steps") or []), 3)
        self.assertTrue(any("有声段落轴" in x for x in (kgc.get("excluded_items_zh") or [])))
        # 面向消费者字段绝不含开发者生肉编码
        consumer_blob = str(kgc["headline"]) + str(kgc["reasoning_steps"]) + str(kgc["excluded_items_zh"])
        self.assertNotIn("--[RELAXES_TO]-->", consumer_blob)
        self.assertNotIn("switch_type=clicky", consumer_blob)


if __name__ == "__main__":
    unittest.main()
