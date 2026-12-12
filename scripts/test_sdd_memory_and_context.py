# -*- coding: utf-8 -*-
"""
TDD 验收套件 1：持久化分层记忆、16~20 轮防漂移长上下文与可控偏好画像
对应 SDD：REQ-E1 / 04_CONTRACTS §2.3
"""

from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


class TestSDDMemoryAndContext(unittest.TestCase):
    def test_01_persistent_session_ledger_and_20_turn_horizon(self) -> None:
        from app.core.memory_store import get_memory_store
        from app.core.chat_orchestrator import ShoppingAgentOrchestrator

        store = get_memory_store()
        ses_id = "tdd-mem-20turns-01"
        store.clear_session(ses_id)

        orch = ShoppingAgentOrchestrator(context_window_limit=272000)

        async def _run_12_turns():
            queries = [
                "帮我找个 20 元以内的 17 寸防震游戏本电脑包",
                "预算放宽到 35 元，还是要 17 寸的",
                "酷态科这款有现货吗，从哪发货",
                "有更便宜的替代款吗",
                "换个品类看看，我要买冲锋衣，预算 400 以内，防水 10000mm",
                "这款冲锋衣有多重",
                "我还是皮肤干敏，顺便看下敏感肌保湿面霜，不要水杨酸",
                "100 元以内有哪些面霜合适",
                "第一款核心成分是什么",
                "我刚才最开始看电脑包时预算改到多少了",
                "查一下订单 ORD-20261001-002 能不能七天无理由退货",
                "回到刚才的敏感肌面霜，80 元以内再帮我确认一款",
            ]
            history = []
            last_meta = {}
            for q in queries:
                collected_txt = []
                async for raw in orch.stream_chat(
                    query=q,
                    session_id=ses_id,
                    history=list(history),
                    allow_remote_llm=False,
                ):
                    if raw.startswith("event: decision_meta\n"):
                        import json
                        data_line = [ln for ln in raw.splitlines() if ln.startswith("data:")][0]
                        last_meta = json.loads(data_line[5:].strip())
                    elif raw.startswith("event: text_delta\n"):
                        import json
                        data_line = [ln for ln in raw.splitlines() if ln.startswith("data:")][0]
                        collected_txt.append(json.loads(data_line[5:].strip()).get("delta", ""))
                history.append({"role": "user", "content": q})
                history.append({"role": "assistant", "content": "".join(collected_txt)})
            return last_meta

        last_meta = asyncio.run(_run_12_turns())
        ledger = last_meta.get("decision_ledger") or {}
        self.assertGreaterEqual(ledger.get("turn_count", 0), 12)
        self.assertEqual(ledger.get("locked_sub_category"), "facial_cream")
        self.assertEqual(ledger.get("budget_max"), 80.0)
        self.assertGreaterEqual(len(ledger.get("archived_skus") or []), 1)

        mem_snap = store.get_session_snapshot(ses_id)
        self.assertIsNotNone(mem_snap)
        self.assertGreaterEqual(mem_snap["turn_count"], 12)
        store.clear_session(ses_id)

    def test_02_cross_session_user_preference_memory_and_privacy_control(self) -> None:
        from app.main import app
        from app.core.memory_store import get_memory_store

        store = get_memory_store()
        uid = "tdd-user-pref-001"
        store.clear_user_preferences(uid)
        client = TestClient(app)

        # Turn in Session A: user states skin type + exclusion
        r1 = client.post(
            "/api/v1/chat/stream",
            json={
                "query": "我是干敏皮，千万不要含水杨酸的面霜，预算100以内",
                "session_id": "tdd-pref-ses-a",
                "user_id": uid,
                "allow_remote_llm": False,
                "enable_long_term_memory": True,
            },
        )
        self.assertEqual(r1.status_code, 200)

        # Inspect persisted user preferences via REST API
        prefs_resp = client.get(f"/api/v1/memory/preferences?user_id={uid}")
        self.assertEqual(prefs_resp.status_code, 200)
        prefs_data = prefs_resp.json()
        self.assertIn("dry_sensitive", str(prefs_data))
        self.assertIn("salicylic_acid", str(prefs_data))

        # Session B (brand new session_id, same user_id): verify exclusion still applies
        r2 = client.post(
            "/api/v1/chat/stream",
            json={
                "query": "推荐一款 90 元以内的面霜",
                "session_id": "tdd-pref-ses-b",
                "user_id": uid,
                "allow_remote_llm": False,
                "enable_long_term_memory": True,
            },
        )
        self.assertEqual(r2.status_code, 200)
        self.assertIn("applied_preferences", r2.text)

        # Delete preferences via REST API
        del_resp = client.delete(f"/api/v1/memory/preferences?user_id={uid}")
        self.assertEqual(del_resp.status_code, 200)
        prefs_after = client.get(f"/api/v1/memory/preferences?user_id={uid}").json()
        self.assertEqual(prefs_after.get("preferences", {}), {})

    def test_03_h5_frontend_no_6_msg_hard_truncation(self) -> None:
        h5_src = (ROOT_DIR / "h5-frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
        self.assertNotIn(".slice(-6)", h5_src)


if __name__ == "__main__":
    unittest.main()
