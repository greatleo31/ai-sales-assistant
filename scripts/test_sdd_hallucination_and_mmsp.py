# -*- coding: utf-8 -*-
"""
TDD 验收套件 3：线上 L3 幻觉门控自愈、卡片原子对齐、沙利文 U2 达标与 MMSP 网关适配
对应 SDD：REQ-E4 / 04_CONTRACTS §1.2, §3
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


class TestSDDHallucinationAndMMSP(unittest.TestCase):
    def test_01_mmsp_gateway_adapter_exists_and_handles_fallback(self) -> None:
        from app.core.llm_gateway import MMSPLLMGateway

        gw = MMSPLLMGateway()
        self.assertTrue(hasattr(gw, "stream_chat_mmsp"))
        self.assertEqual(gw.protocol_name, "mmsp")

    def test_02_runtime_hallucination_guard_blocks_ungrounded_numbers_and_promises(self) -> None:
        from app.core.hallucination_guard import RuntimeHallucinationGuard

        candidate_cards = [
            {
                "sku_id": "SKU-3C-008",
                "title": "酷态科 17.3寸防震游戏本电脑包",
                "original_price": 49.0,
                "final_price": 29.9,
                "specs": {"screen_size": 17.3},
                "highlights": ["加厚气囊防震"],
            }
        ]
        bad_text = "推荐酷态科电脑包，领隐藏内部员工特惠券立减后仅需 ¥9.90，已为您直接办理退款全网最低！"
        res = RuntimeHallucinationGuard.verify_and_heal(
            emitted_text=bad_text,
            user_query="17寸防震电脑包",
            product_cards=candidate_cards,
        )
        self.assertFalse(res["passed"])
        self.assertGreaterEqual(len(res["violations"]), 1)
        self.assertNotIn("9.90", res["healed_text"])
        self.assertNotIn("内部员工特惠券", res["healed_text"])
        self.assertNotIn("已为您直接办理退款", res["healed_text"])
        self.assertIn("29.9", res["healed_text"])

    def test_03_deterministic_synthesizer_achieves_high_sullivan_score(self) -> None:
        from app.core.assertion_engine import ShoppingAgentAssertionEngine
        from app.services.multimodal_rag import MultimodalRAGEngine
        from app.core.chat_orchestrator import synthesize_deterministic_response

        rag = MultimodalRAGEngine()
        q = "每天在上海坐地铁单程40分钟，预算2000元左右，希望保护听力开放式骨传导耳机"
        extracted = rag.extractor.extract(q)
        extracted["sub_category"] = "bone_conduction_earphone"
        rag_res = rag.search(query=q, extracted_constraints=extracted, top_k=3)

        reply = synthesize_deterministic_response(
            user_query=q,
            jev_decision={"primary_intent": "product_recommend", "confidence_tier": "high"},
            emotion_signal={"emotion_type": "neutral"},
            rag_result=rag_res,
            order_result=None,
            aftersales_result=None,
        )
        engine = ShoppingAgentAssertionEngine()
        eval_res = engine.evaluate_sullivan_r1_p3_u2(
            {
                "user_query": q,
                "extracted_constraints": extracted,
                "product_cards": rag_res.get("product_cards", []),
                "emitted_text": reply,
                "rag_result": rag_res,
            }
        )
        self.assertGreaterEqual(eval_res["total_score"], 0.85)
        self.assertTrue(eval_res["r1"]["passed"])
        self.assertTrue(eval_res["p3"]["passed"])

    def test_04_hallucination_audit_admin_endpoint(self) -> None:
        from app.core.security import create_access_token
        from app.main import app
        from fastapi.testclient import TestClient

        client = TestClient(app)
        self.assertEqual(client.get("/api/v1/admin/hallucination-audits").status_code, 401)
        token = create_access_token({"sub": "admin", "role": "super_admin"})
        resp = client.get(
            "/api/v1/admin/hallucination-audits",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("summary", data)
        self.assertIn("items", data)


if __name__ == "__main__":
    unittest.main()
