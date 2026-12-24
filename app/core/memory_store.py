# -*- coding: utf-8 -*-
"""
持久化分级会话记忆与可控用户偏好仓库 (app/core/memory_store.py)
解决多轮长对话失忆与跨会话偏好断裂：
  1. session_ledgers：持久化维护 DecisionLedgerState（支持 16~20 轮零品类/槽位漂移演化）；
  2. user_preference_memory：轻量可控的跨会话偏好与避坑禁忌存储（肤质/禁用成分/设备尺寸等），
     落盘前强制经由 PIIVault 脱敏，支持透明查询与一键清除；
  3. 仅在内存与 SQLite 双层同步，无外部数据库依赖。
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.config import DATA_DIR
from app.core.context_harness import DecisionLedgerState, DecisionStage, EvaluatedSKU
from app.core.security import global_pii_vault

DEFAULT_MEMORY_DB_PATH: Path = Path(
    os.environ.get("HUIGOU_ANALYTICS_DB_PATH") or (DATA_DIR / "admin_analytics.db")
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class SessionMemoryStore:
    """会话级工作账本 + 跨会话长期偏好记忆仓库。"""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else DEFAULT_MEMORY_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._ledger_cache: Dict[str, DecisionLedgerState] = {}
        self._archive_cache: Dict[str, List[Dict[str, Any]]] = {}
        self._init_schema()

    def switch_db_path(self, db_path: Path) -> Path:
        """切换会话账本 SQLite 路径并清空内存缓存（供测试隔离使用）。"""
        with self._lock:
            prev_path = self.db_path
            self.db_path = Path(db_path)
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._ledger_cache.clear()
            self._archive_cache.clear()
            self._init_schema()
            return prev_path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS session_ledgers (
                        session_id TEXT PRIMARY KEY,
                        ledger_json TEXT NOT NULL,
                        archived_turns_json TEXT NOT NULL DEFAULT '[]',
                        turn_count INTEGER NOT NULL DEFAULT 0,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS user_preference_memory (
                        user_id TEXT NOT NULL,
                        pref_key TEXT NOT NULL,
                        pref_val_json TEXT NOT NULL,
                        source TEXT NOT NULL DEFAULT 'explicit_dialogue',
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY (user_id, pref_key)
                    );
                    """
                )
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def _deserialize_ledger(raw: Dict[str, Any]) -> DecisionLedgerState:
        stage_val = raw.get("decision_stage", DecisionStage.EXPLORATION.value)
        try:
            stage = DecisionStage(stage_val)
        except ValueError:
            stage = DecisionStage.EXPLORATION

        def _parse_skus(items: Any) -> List[EvaluatedSKU]:
            out: List[EvaluatedSKU] = []
            for it in items or []:
                if isinstance(it, dict) and it.get("sku_id"):
                    out.append(
                        EvaluatedSKU(
                            sku_id=str(it["sku_id"]),
                            title=str(it.get("title") or it["sku_id"]),
                            final_price=float(it.get("final_price") or 0.0),
                            category_name=str(it.get("category_name") or ""),
                            status=str(it.get("status") or "recommended"),
                            matched_features=list(it.get("matched_features") or []),
                            turn_introduced=int(it.get("turn_introduced") or 1),
                        )
                    )
            return out

        return DecisionLedgerState(
            session_id=str(raw.get("session_id") or "default_session"),
            turn_count=int(raw.get("turn_count") or 0),
            decision_stage=stage,
            locked_category=raw.get("locked_category"),
            locked_sub_category=raw.get("locked_sub_category"),
            budget_min=raw.get("budget_min"),
            budget_max=raw.get("budget_max"),
            specs_constraints=dict(raw.get("specs_constraints") or {}),
            excluded_specs=list(raw.get("excluded_specs") or []),
            evaluated_skus=_parse_skus(raw.get("evaluated_skus")),
            archived_skus=_parse_skus(raw.get("archived_skus")),
            focused_sku_id=raw.get("focused_sku_id"),
            last_user_intent=raw.get("last_user_intent"),
            handoff_required=bool(raw.get("handoff_required", False)),
            pending_followup=raw.get("pending_followup"),
        )

    def load_ledger(self, session_id: str) -> Optional[DecisionLedgerState]:
        with self._lock:
            if session_id in self._ledger_cache:
                return self._ledger_cache[session_id]
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT ledger_json, archived_turns_json FROM session_ledgers WHERE session_id = ?",
                    (session_id,),
                ).fetchone()
                if not row:
                    return None
                ledger = self._deserialize_ledger(json.loads(row["ledger_json"]))
                self._ledger_cache[session_id] = ledger
                self._archive_cache[session_id] = json.loads(row["archived_turns_json"] or "[]")
                return ledger
            finally:
                conn.close()

    def save_ledger(
        self,
        session_id: str,
        ledger: DecisionLedgerState,
        turn_digest: Optional[Dict[str, Any]] = None,
    ) -> None:
        with self._lock:
            self._ledger_cache[session_id] = ledger
            digests = self._archive_cache.setdefault(session_id, [])
            if turn_digest:
                digests.append(turn_digest)
                if len(digests) > 40:
                    del digests[:-40]

            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO session_ledgers (session_id, ledger_json, archived_turns_json, turn_count, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(session_id) DO UPDATE SET
                        ledger_json = excluded.ledger_json,
                        archived_turns_json = excluded.archived_turns_json,
                        turn_count = excluded.turn_count,
                        updated_at = excluded.updated_at
                    """,
                    (
                        session_id,
                        json.dumps(ledger.to_dict(), ensure_ascii=False),
                        json.dumps(digests, ensure_ascii=False),
                        int(ledger.turn_count),
                        _utc_now_iso(),
                    ),
                )
                conn.commit()
            finally:
                conn.close()

    def get_session_snapshot(self, session_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            ledger = self.load_ledger(session_id)
            if not ledger:
                return None
            digests = list(self._archive_cache.get(session_id, []))
            return {
                "session_id": session_id,
                "turn_count": ledger.turn_count,
                "ledger": ledger.to_dict(),
                "turn_digests": digests,
                "archived_turns_count": max(0, len(digests) - 8),
            }

    def clear_session(self, session_id: str) -> None:
        with self._lock:
            self._ledger_cache.pop(session_id, None)
            self._archive_cache.pop(session_id, None)
            conn = self._connect()
            try:
                conn.execute("DELETE FROM session_ledgers WHERE session_id = ?", (session_id,))
                conn.commit()
            finally:
                conn.close()

    # ==========================================================================
    # 跨会话可控长期偏好与禁忌记忆 (UserPreferenceProfile)
    # ==========================================================================
    def get_user_preferences(self, user_id: str) -> Dict[str, Any]:
        if not user_id or not user_id.strip():
            return {}
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT pref_key, pref_val_json FROM user_preference_memory WHERE user_id = ? ORDER BY updated_at ASC",
                    (user_id.strip(),),
                ).fetchall()
                return {r["pref_key"]: json.loads(r["pref_val_json"]) for r in rows}
            finally:
                conn.close()

    def upsert_user_preference(
        self,
        user_id: str,
        pref_key: str,
        pref_val: Any,
        source: str = "explicit_dialogue",
    ) -> None:
        if not user_id or not user_id.strip():
            return
        safe_val_str = json.dumps(pref_val, ensure_ascii=False)
        masked_str, _ = global_pii_vault.mask_text(safe_val_str, session_id=f"pref-{user_id}")
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO user_preference_memory (user_id, pref_key, pref_val_json, source, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(user_id, pref_key) DO UPDATE SET
                        pref_val_json = excluded.pref_val_json,
                        source = excluded.source,
                        updated_at = excluded.updated_at
                    """,
                    (user_id.strip(), pref_key, masked_str, source, _utc_now_iso()),
                )
                conn.commit()
            finally:
                conn.close()

    def clear_user_preferences(self, user_id: str, pref_key: Optional[str] = None) -> int:
        if not user_id or not user_id.strip():
            return 0
        with self._lock:
            conn = self._connect()
            try:
                if pref_key:
                    cur = conn.execute(
                        "DELETE FROM user_preference_memory WHERE user_id = ? AND pref_key = ?",
                        (user_id.strip(), pref_key),
                    )
                else:
                    cur = conn.execute(
                        "DELETE FROM user_preference_memory WHERE user_id = ?",
                        (user_id.strip(),),
                    )
                conn.commit()
                return cur.rowcount
            finally:
                conn.close()

    def extract_and_persist_preferences(
        self,
        user_id: Optional[str],
        query_text: str,
        extracted_constraints: Dict[str, Any],
    ) -> None:
        """从当前表达中沉淀长期稳定体征与避坑禁忌（肤质、成分排除、不入耳等）。"""
        if not user_id or not user_id.strip():
            return
        q = (query_text or "").strip()

        # 1. 肤质特征（美妆类长期体征）
        if "干敏" in q or "干性敏感" in q:
            self.upsert_user_preference(user_id, "skin_type", "dry_sensitive")
        elif "油痘" in q:
            self.upsert_user_preference(user_id, "skin_type", "oily_acne")
        elif "敏感肌" in q and not self.get_user_preferences(user_id).get("skin_type"):
            self.upsert_user_preference(user_id, "skin_soft_tag", "敏感肌")

        # 2. 成分/形态禁忌黑名单（如“不要水杨酸”、“不要入耳式”、“不要青轴”）
        excl_specs = extracted_constraints.get("excluded_specs") or {}
        if excl_specs:
            existing = self.get_user_preferences(user_id).get("excluded_specs") or {}
            if not isinstance(existing, dict):
                existing = {}
            changed = False
            for k, vals in excl_specs.items():
                cur_list = list(existing.get(k) or [])
                for v in vals or []:
                    if v not in cur_list:
                        cur_list.append(v)
                        changed = True
                existing[k] = cur_list
            if changed:
                self.upsert_user_preference(user_id, "excluded_specs", existing)

        if "水杨酸" in q and any(neg in q for neg in ("不要", "过敏", "禁用", "刺激", "别推", "不含")):
            existing = self.get_user_preferences(user_id).get("excluded_specs") or {}
            cur_list = list(existing.get("key_ingredient") or [])
            if "salicylic_acid" not in cur_list:
                cur_list.append("salicylic_acid")
                existing["key_ingredient"] = cur_list
                self.upsert_user_preference(user_id, "excluded_specs", existing)

        if any(neg in q for neg in ("不习惯入耳", "不入耳", "不堵耳")):
            existing = self.get_user_preferences(user_id).get("excluded_specs") or {}
            cur_list = list(existing.get("wearing_type") or [])
            if "neckband_in_ear" not in cur_list:
                cur_list.append("neckband_in_ear")
                existing["wearing_type"] = cur_list
                self.upsert_user_preference(user_id, "excluded_specs", existing)

    def apply_user_preferences(
        self,
        user_id: Optional[str],
        extracted_constraints: Dict[str, Any],
    ) -> Tuple[Dict[str, Any], List[str]]:
        """在检索前静默注入持久化长期偏好与禁忌，返回 (updated_constraints, applied_labels)。"""
        if not user_id or not user_id.strip():
            return extracted_constraints, []
        prefs = self.get_user_preferences(user_id)
        if not prefs:
            return extracted_constraints, []

        applied: List[str] = []
        sub_cat = extracted_constraints.get("sub_category")

        # 注入长期肤质（仅适用于护肤相关子类目且本轮未显式指定）
        beauty_skin_cats = {"facial_cream", "toner_lotion", "b5_serum", "amino_cleanser", "sunscreen"}
        if prefs.get("skin_type") and (sub_cat in beauty_skin_cats or sub_cat is None):
            if sub_cat == "facial_cream" or sub_cat == "toner_lotion":
                has_skin_hc = any(hc.get("key") == "skin_type" for hc in (extracted_constraints.get("hard_constraints") or []))
                if not has_skin_hc:
                    extracted_constraints.setdefault("hard_constraints", []).append(
                        {"key": "skin_type", "op": "==", "value": prefs["skin_type"]}
                    )
                    applied.append(f"skin_type={prefs['skin_type']}")

        if prefs.get("skin_soft_tag") and (sub_cat in beauty_skin_cats or sub_cat is None):
            softs = extracted_constraints.setdefault("soft_constraints", [])
            if prefs["skin_soft_tag"] not in softs:
                softs.append(prefs["skin_soft_tag"])
                applied.append(f"soft:{prefs['skin_soft_tag']}")

        # 注入长期负向禁忌（始终安全作为排除项注入）
        saved_excl = prefs.get("excluded_specs")
        if isinstance(saved_excl, dict):
            target_excl = extracted_constraints.setdefault("excluded_specs", {})
            for k, vals in saved_excl.items():
                cur = target_excl.setdefault(k, [])
                for v in vals or []:
                    if v not in cur:
                        cur.append(v)
                        applied.append(f"exclude:{k}!={v}")

        return extracted_constraints, applied


_DEFAULT_MEMORY_STORE: Optional[SessionMemoryStore] = None


def get_memory_store(db_path: Optional[Path] = None) -> SessionMemoryStore:
    global _DEFAULT_MEMORY_STORE
    if _DEFAULT_MEMORY_STORE is None or (db_path is not None and _DEFAULT_MEMORY_STORE.db_path != db_path):
        _DEFAULT_MEMORY_STORE = SessionMemoryStore(db_path=db_path)
    return _DEFAULT_MEMORY_STORE
