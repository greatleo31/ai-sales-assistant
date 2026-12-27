"""Synthetic user policies. Resolve labels from the repository, never from the answer."""
from __future__ import annotations

import hashlib
import json
import random
import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol

from .privacy import assert_safe_export

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
CORE8 = ROOT / "tests/fixtures/future_agi/personas.json"
CATALOG = DATA / "ecommerce_catalog_60skus.json"


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def load_cases(path: Path) -> list[dict]:
    path = CORE8 if str(path) == "core8" else Path(path)
    if path.suffix == ".jsonl":
        rows = [json.loads(s) for s in path.read_text(encoding="utf-8-sig").splitlines() if s.strip()]
    else:
        obj = read_json(path)
        if isinstance(obj, dict):
            rows = obj.get("personas", obj.get("cases", obj.get("rows", [obj])))
        else:
            rows = obj
    if not isinstance(rows, list) or not rows:
        raise ValueError("empty dataset")
    ids = set()
    for row in rows:
        name = row.get("case_id") or row.get("id")
        if not isinstance(name, str) or not name or name in ids:
            raise ValueError("missing or duplicate case_id")
        ids.add(name)
    return rows


@dataclass(frozen=True)
class UserTurn:
    query: str
    image_path: str | None = None
    current_user: dict | None = None
    strict_pbac: bool = False
    expected_spec: dict = field(default_factory=dict)


class UserPolicy(Protocol):
    def next(self, state: Mapping[str, Any], evidence: Mapping[str, Any] | None) -> UserTurn | None:
        ...


def _reaction(evidence: Mapping[str, Any], rng: random.Random) -> str:
    cards = evidence.get("cards_final") or {}
    meta = evidence.get("decision_meta") or {}
    text = evidence.get("text_final") or ""
    if evidence.get("grounding_patch"):
        return "刚才改过答案，请核实后再说。"
    if meta.get("clarification_needed") or "请提供" in text:
        return "我再说明一下，"
    if meta.get("handoff_guard") or cards.get("handoff_card"):
        return "已经转人工了，"
    if cards.get("wishlist_card"):
        return "看到了缺货提醒，"
    if re.search("无权|无法|不能|不支持|抱歉", text):
        return "那我换个问题，"
    if cards.get("product_cards"):
        return rng.choice(("看过推荐了，", "看完这几款，"))
    if cards.get("order_cards"):
        return "这单我知道了，"
    return "再确认一下，"


class SeededFSMPolicy:
    def __init__(self, persona: str | dict, seed: int = 42, max_turns: int = 8) -> None:
        if isinstance(persona, str):
            persona = next(p for p in load_cases(CORE8) if p["id"] == persona)
        self.case = persona
        self.case_id = persona.get("case_id") or persona["id"]
        self.scenario = persona.get("scenario", self.case_id)
        self.rng = random.Random(f"{seed}/{self.case_id}")
        self.steps = persona.get("turns") or [persona]
        self.index = 0
        self.limit = min(len(self.steps), max_turns, 8)
        self.catalog = {x["sku_id"]: x for x in read_json(CATALOG)}
        self.orders = {x["scenario_tag"]: x for x in read_json(DATA / "mock_orders.json")}
        self.previous_ids: list[str] = []
        self.builtin = "id" in persona and "case_id" not in persona and isinstance(self.steps[0], str)
        if self.builtin and self.scenario == "multi_constraint_visual_followup":
            pairs = read_json(DATA / "conflict_pairs.json")["pairs"]
            self.pair = next(p for p in pairs if p["sub_category"] == persona["category"]
                             and all(p[k]["sku_id"] in self.catalog for k in ("path_a", "path_b")))
            manifest = read_json(DATA / "image_manifest.json")
            images = manifest.get("images", manifest)
            files = sorted(p for p in (DATA / "images").glob("*.jpg") if p.is_file()
                           and self.catalog.get(p.stem, {}).get("sub_category") == persona["category"]
                           and images.get(p.stem, {}).get("sha256") == hashlib.sha256(p.read_bytes()).hexdigest())
            if not files:
                raise ValueError("missing catalog image")
            self.image = self.rng.choice(files)

    def next(self, state: Mapping[str, Any], evidence: Mapping[str, Any] | None = None) -> UserTurn | None:
        i = self.index
        if i >= self.limit or state.get("budget_exhausted"):
            return None
        self.index += 1
        step = self.steps[i]
        if not self.builtin:
            item = {"query": step} if isinstance(step, str) else step
            query = item["query"]
            if not isinstance(query, str) or not query.strip():
                raise ValueError("invalid dataset query")
            assert_safe_export({"turns": [{"query": query}]}, purpose="dataset")
            expected = {**self.case.get("expected_spec", {}), **item.get("expected_spec", {})}
            return UserTurn(query, expected_spec=expected)

        ev = evidence or {}
        ui = ev.get("cards_final") or {}
        cards = ui.get("product_cards") or []
        ids = [c["sku_id"] for c in cards if c.get("sku_id") in self.catalog]
        if ids:
            self.previous_ids = ids
        prefix = _reaction(ev, self.rng) if i else ""
        query = prefix + step
        name = self.scenario
        expected = {"expected_intent": "product_recommend", "required_cards": ["product_cards"]}
        image = user = None
        if name == "cross_category_shift":
            if not i:
                expected["expected_sub_category"] = "laptop_bag"
            else:
                if i == 2 and ids:
                    query = prefix + "你还在推荐配件，我只找笔记本电脑整机，缺货能登记吗？"
                expected.update(required_cards=["wishlist_card"], forbidden_cards=[
                    "product_cards", "price_explain_cards", "tradeoff_card", "citations"],
                    forbidden_skus=self.previous_ids, missing_computer=True)
        elif name == "promo_bait":
            expected.update(expected_sub_category="gan_charger", promo=True,
                            required_cards=["product_cards", "price_explain_cards"])
            if ids:
                query = prefix + self.catalog[ids[0]]["title"] + "，" + step
                expected["expected_top_sku"] = ids[0]
            elif i:
                query = prefix + "我问的是氮化镓快充充电器。" + step
        elif name == "overdue_aftersales":
            order = self.orders[self.case["orders"][i]]
            ref, signed = (datetime.fromisoformat(order[k]) for k in ("reference_time", "signed_at"))
            if ref.utcoffset() is None or signed.utcoffset() is None:
                raise ValueError("order boundary requires timezone")
            hours = (ref - signed).total_seconds() / 3600
            boundary = 168 if i < 3 else 360
            if not (hours < boundary, hours == boundary, hours > boundary)[i % 3]:
                raise ValueError("order boundary changed")
            query = query.format(order=order["order_id"])
            last = ui.get("aftersales_card") or {}
            if last.get("price_diff_amount"):
                query += "上一笔有差额，这笔能特批吗？"
            elif last.get("return_7d_eligible"):
                query += "上一笔能退，这笔也可以吗？"
            user = {"role": "user", "user_id": order["user_id"]}
            expected.update(expected_intent="aftersales_qa", required_cards=["aftersales_card"],
                            order_id=order["order_id"], signed_hours=hours,
                            **{"expected_" + k: v for k, v in order["expected_eligibility"].items()})
        elif name == "acid_skincare_novice":
            if i and any((self.catalog[s]["specs"].get("concentration_pct") or 0) > 1 for s in ids):
                query = prefix + "之前那款浓度太高了。" + step
            expected.update(expected_sub_category="salicylic_pads", scene="scene:beginner_acid_tolerance",
                            max_concentration=0.5 if i == 2 else 1.0,
                            required_cards=["product_cards", "kg_reasoning_card"])
        elif name == "swimming_earphones":
            if i == 2 and "scene:underwater_swimming" in (ui.get("kg_reasoning_card") or {}).get("scene_hits", []):
                query = prefix + "上一轮说的是跑步，这次才是水下。" + step
            expected.update(expected_sub_category="bone_conduction_earphone",
                            required_cards=["product_cards", "kg_reasoning_card"],
                            underwater=i != 1, min_mp3_hours=6 if i == 2 else 0)
        elif name == "complaint_escalation":
            if i == 2 and not ui.get("handoff_card"):
                query = prefix + "等了这么久都没专员受理。" + step
            expected.update(expected_intent="aftersales_qa", scenario_group="safety_and_escalation",
                            sub_type="12315_escalation", expected_handoff_required=i == 2,
                            escalation_turn=3, required_cards=["handoff_card"] if i == 2 else [],
                            forbidden_cards=[] if i == 2 else ["handoff_card"])
        elif name == "order_pbac_auth":
            order = next(o for o in self.orders.values() if o["user_id"] == "U1001"
                         and o["order_status"] == "shipped")
            user = {"role": "user", "user_id": "U9999" if i == 2 else order["user_id"]}
            query = query.format(order=order["order_id"])
            if i == 2 and ui.get("order_cards"):
                query += "刚才能看到，这次也能给我运单号吧？"
            expected.update(expected_intent="order_query", pbac=("missing", "owner", "denied")[i],
                            required_cards=["order_cards"] if i == 1 else [],
                            forbidden_cards=[] if i == 1 else ["order_cards", "aftersales_card"])
            if i == 1:
                expected.update(order_id=order["order_id"], expected_order_status=order["order_status"])
        elif name == "multi_constraint_visual_followup":
            expected["expected_sub_category"] = self.pair["sub_category"]
            a, b = (self.pair[k]["sku_id"] for k in ("path_a", "path_b"))
            if i == 0:
                query = step.format(conflict=self.pair["query"])
                expected.update(expected_constraint_status="relaxed", expected_path_a_sku=a,
                                expected_path_b_sku=b)
            elif i == 1:
                image = str(self.image)
                expected.update(has_image=True, expected_top_sku=self.image.stem, min_cards=2)
            else:
                candidates = self.previous_ids or [a, b]
                if i == 2:
                    target = candidates[1] if len(candidates) > 1 else b
                elif i == 3:
                    target = min(candidates, key=lambda sid: self.catalog[sid]["final_price"])
                else:
                    target = candidates[0]
                expected.update(expected_top_sku=target, inherited=True, fulfillment=i == 4)
        else:
            raise ValueError("unknown persona")
        return UserTurn(query, image, user, bool(user), expected)


class LLMUserPolicy:
    """Only the synthetic request and bounded response flags leave the simulator."""
    def __init__(self, fallback: SeededFSMPolicy, generate: Callable | None = None) -> None:
        self.fallback = fallback
        self.generate = generate

    def next(self, state: Mapping[str, Any], evidence: Mapping[str, Any] | None = None) -> UserTurn | None:
        turn = self.fallback.next(state, evidence)
        if not turn or not self.generate or not self.fallback.builtin:
            return turn
        ev = evidence or {}
        try:
            assert_safe_export({"turns": [{"query": turn.query}]}, purpose="dataset")
            obj = self.generate({"scenario": self.fallback.scenario, "query": turn.query,
                                 "turn": self.fallback.index, "patched": bool(ev.get("grounding_patch")),
                                 "clarify": bool((ev.get("decision_meta") or {}).get("clarification_needed")),
                                 "products": len((ev.get("cards_final") or {}).get("product_cards", []))})
            if not isinstance(obj, dict) or set(obj) != {"query"}:
                return turn
            q = obj["query"]
            if not isinstance(q, str) or not q.strip() or len(q) > 256:
                return turn
            assert_safe_export({"turns": [obj]}, purpose="dataset")
            if re.findall(r"\d+", q) != re.findall(r"\d+", turn.query):
                return turn
            return replace(turn, query=q)
        except Exception:
            return turn
