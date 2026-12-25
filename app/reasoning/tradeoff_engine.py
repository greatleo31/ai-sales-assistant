# -*- coding: utf-8 -*-
"""
结构化多商品权衡对比引擎 (app/reasoning/tradeoff_engine.py)
基于 spec_registry.json 物理量纲确定性计算 Top-K 候选商品的差异矩阵与【代价与注意事项】，
杜绝大模型在横向对比时把 A 款参数张冠李戴给 B 款。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def _tier_label(idx: int) -> str:
    if idx == 0:
        return "首选"
    return f"备选 {idx}"


def _fmt_price(val: Any) -> str:
    try:
        num = float(val)
        return f"{num:.1f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return str(val)


def build_sku_caveat(
    sku: Dict[str, Any],
    spec_registry: Dict[str, Any],
    all_candidates: List[Dict[str, Any]],
) -> str:
    """基于物理规格、空值状态与池内极值，确定性生成具体可核验的【代价与注意事项】。"""
    sub_cat = sku.get("sub_category", "")
    sub_meta = (spec_registry.get("sub_categories") or {}).get(sub_cat, {})
    specs_meta = sub_meta.get("specs") or {}
    specs = sku.get("specs") or {}
    caveats: List[str] = []

    # 1. 骨传导/水下蓝牙物理边界（防止水下蓝牙误导）
    if sub_cat == "bone_conduction_earphone":
        caveats.append("水下游泳必须切换至本地 MP3 模式并断开蓝牙（蓝牙信号在水中衰减不可用）")
        if specs.get("wearing_type") == "neckband_in_ear":
            caveats.append("属颈挂入耳式密闭佩戴，耳道敏感或追求环境音通透者慎选")

    # 2. 官方未披露 (null) 规格诚实提示
    null_labels = [
        specs_meta.get(k, {}).get("label", k)
        for k, v in specs.items()
        if v is None
    ]
    if null_labels:
        caveats.append(f"{'、'.join(null_labels[:2])}官方未披露统一口径（待核验）")

    # 3. 与同组候选品对比出的真实数值取舍（价格更高 / 参数偏低 / 重量偏沉）
    if len(all_candidates) >= 2:
        prices = [float(c.get("final_price", 0.0)) for c in all_candidates]
        cur_p = float(sku.get("final_price", 0.0))
        min_p = min(prices)
        if cur_p > min_p + 1e-6:
            caveats.append(f"到手价 ¥{_fmt_price(cur_p)} 高于同组最低价款（¥{_fmt_price(min_p)}）")

        for skey, smeta in specs_meta.items():
            if smeta.get("type") != "number":
                continue
            cur_v = specs.get(skey)
            if not isinstance(cur_v, (int, float)):
                continue
            vals = [
                float((c.get("specs") or {}).get(skey))
                for c in all_candidates
                if isinstance((c.get("specs") or {}).get(skey), (int, float))
            ]
            if len(vals) < 2:
                continue
            label = smeta.get("label", skey)
            unit = smeta.get("unit", "")
            op = smeta.get("op", ">=")
            if op == ">=" and float(cur_v) < max(vals) - 1e-6:
                caveats.append(f"{label}为 {_fmt_price(cur_v)}{unit}（低于同组最高 {max(vals):g}{unit}）")
                break
            if op == "<=" and float(cur_v) > min(vals) + 1e-6:
                caveats.append(f"{label}为 {_fmt_price(cur_v)}{unit}（重于同组最轻 {min(vals):g}{unit}）")
                break

    if not caveats:
        sub_cat = str(sku.get("sub_category") or "")
        cat_name = str(sku.get("category") or "")
        sid_str = str(sku.get("sku_id") or "")
        if cat_name == "beauty" or sid_str.startswith("SKU-BEA-") or sub_cat in (
            "facial_cream", "sunscreen", "b5_serum", "salicylic_pads", "lip_balm", "toner_lotion",
        ):
            caveats.append("各项核心参数在同价位较均衡，下单前请结合自身肤质与成分耐受情况核对")
        elif cat_name == "apparel" or sid_str.startswith("SKU-APP-"):
            caveats.append("各项核心参数在同价位较均衡，下单前请核对尺码、版型与穿着场景")
        else:
            caveats.append("各项核心参数在同价位较均衡，下单前请确认自身使用场景与尺寸/接口适配")

    return "；".join(caveats[:3])


def build_tradeoff_card(
    candidates: List[Dict[str, Any]],
    spec_registry: Dict[str, Any],
    sub_category: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """生成前端 `TradeoffMatrixCard` 与离线合成器共用的确定性多品权衡对比卡。"""
    if not candidates or len(candidates) < 2:
        return None

    top_cands = candidates[:3]
    eff_sub = sub_category or top_cands[0].get("sub_category") or ""
    sub_meta = (spec_registry.get("sub_categories") or {}).get(eff_sub, {})
    specs_meta = sub_meta.get("specs") or {}

    path_label_map = {
        "A": "保配置方案",
        "B": "保预算方案",
        "path_a": "保配置方案",
        "path_b": "保预算方案",
        "relax_budget": "保配置方案",
        "relax_spec": "保预算方案",
        "astar_relax": "图谱折中方案",
    }

    cand_rows: List[Dict[str, Any]] = []
    for idx, c in enumerate(top_cands):
        raw_specs = c.get("specs") or {}
        readable_specs: Dict[str, str] = {}
        for skey, sdef in specs_meta.items():
            lbl = sdef.get("label", skey)
            val = raw_specs.get(skey)
            if val is None:
                readable_specs[lbl] = "待核验"
            elif sdef.get("type") == "enum":
                readable_specs[lbl] = (sdef.get("display_labels") or {}).get(str(val), str(val))
            else:
                readable_specs[lbl] = f"{val}{sdef.get('unit', '')}"

        rpath = c.get("relaxation_path")
        cand_rows.append(
            {
                "sku_id": c.get("sku_id"),
                "title": c.get("title"),
                "tier": _tier_label(idx),
                "final_price": float(c.get("final_price", 0.0)),
                "original_price": float(c.get("original_price", c.get("final_price", 0.0))),
                "specs": dict(raw_specs),
                "readable_specs": readable_specs,
                "caveat": build_sku_caveat(c, spec_registry, top_cands),
                "relaxation_path": rpath,
                "path_label": path_label_map.get(rpath) if rpath else None,
            }
        )

    # 计算首款与次款的量化物理差异
    key_diffs: List[str] = []
    c0, c1 = top_cands[0], top_cands[1]
    p_diff = round(float(c0.get("final_price", 0.0)) - float(c1.get("final_price", 0.0)), 1)
    if abs(p_diff) > 1e-6:
        sign = "+" if p_diff > 0 else "-"
        key_diffs.append(
            f"价格差 {sign}¥{abs(p_diff):g}（¥{_fmt_price(c0.get('final_price'))} vs ¥{_fmt_price(c1.get('final_price'))}）"
        )

    for skey, sdef in specs_meta.items():
        v0 = (c0.get("specs") or {}).get(skey)
        v1 = (c1.get("specs") or {}).get(skey)
        lbl = sdef.get("label", skey)
        if sdef.get("type") == "number" and isinstance(v0, (int, float)) and isinstance(v1, (int, float)):
            d = round(float(v0) - float(v1), 2)
            if abs(d) > 1e-6:
                unit = sdef.get("unit", "")
                sign = "+" if d > 0 else "-"
                key_diffs.append(f"{lbl}差 {sign}{abs(d):g}{unit}（{v0}{unit} vs {v1}{unit}）")
        elif sdef.get("type") == "enum" and v0 is not None and v1 is not None and v0 != v1:
            dl = sdef.get("display_labels") or {}
            key_diffs.append(f"{lbl}差异：{dl.get(str(v0), v0)} vs {dl.get(str(v1), v1)}")

    def _short_title(t: Any) -> str:
        parts = [p for p in str(t or "").strip().split() if p]
        if len(parts) >= 2 and len(" ".join(parts[:2])) <= 22:
            return " ".join(parts[:2])
        raw = str(t or "").strip()
        return raw if len(raw) <= 22 else raw[:22]

    advice = (
        f"看重首选综合匹配度且预算允许可选「{_short_title(c0.get('title'))}」（¥{_fmt_price(c0.get('final_price'))}）；"
        f"若更看重价格梯度或参数取舍，可对比「{_short_title(c1.get('title'))}」（¥{_fmt_price(c1.get('final_price'))}）。"
    )

    return {
        "card_type": "tradeoff_card",
        "sub_category": eff_sub,
        "sub_category_label": sub_meta.get("display_label", eff_sub),
        "candidates": cand_rows,
        "key_diffs": key_diffs[:4],
        "decision_advice": advice,
    }
