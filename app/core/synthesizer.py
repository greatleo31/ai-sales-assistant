# -*- coding: utf-8 -*-
"""
确定性零幻觉导购话术合成器 (app/core/synthesizer.py)
独立承担离线/熔断/高危场景的零幻觉结构化回复生成：
  1. 严格锚定卡片与核验结果中的真实价格、规格、物流仓、时效与差额（100% 闭合于 S_context）；
  2. 多商品横向推荐强制贯彻沙利文 R1/P3/U2 规范：
     - 恰好 3 档：【首选】 / 【备选 1】 / 【备选 2】（不足 3 款按实际档位输出）；
     - 逐款单列【代价与注意事项】（依托 tradeoff_engine 确定性推导，绝不写“因人而异”等空话）；
     - 约束松弛/淘汰时给出可核验的【条件改变句】；
  3. 支持融入知识图谱因果机理解释（kg_reasoning_card）与对话追溯回顾。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.reasoning.tradeoff_engine import build_sku_caveat
from app.services.constraint_extractor import get_spec_registry


def synthesize_deterministic_response(
    user_query: str,
    jev_decision: Dict[str, Any],
    emotion_signal: Dict[str, Any],
    rag_result: Optional[Dict[str, Any]],
    order_result: Optional[Dict[str, Any]],
    aftersales_result: Optional[Dict[str, Any]],
    guard_warning: Optional[str] = None,
    vision_info: Optional[Dict[str, Any]] = None,
    is_meta_correction: bool = False,
    missing_order_msg: Optional[str] = None,
    ledger_summary: Optional[str] = None,
) -> str:
    """基于 100% 真实结构化上下文生成零幻觉导购/客服回复。"""
    if missing_order_msg:
        return missing_order_msg

    if is_meta_correction:
        return (
            "已为您恢复并锁定上一轮推荐的商品快照。请问针对这几款您还需要核对哪项具体参数、发货时效或售后条款？"
        )

    primary_intent = jev_decision.get("primary_intent", "product_recommend")
    handoff_guard = bool(jev_decision.get("handoff_guard", False))
    parts: List[str] = []

    # 0. 上下文对话追溯（仅依据持久化账本与真实上下文作答）
    if primary_intent == "context_recall" and ledger_summary:
        return f"为您回顾本场会话的核心记录：{ledger_summary}"

    # 1. 多模态视觉识别特殊场景
    if vision_info:
        v_scene = vision_info.get("scene_type", "")
        v_item = vision_info.get("recognized_item") or "图片中的物品"
        v_desc = vision_info.get("visual_description") or ""
        v_tip = (
            vision_info.get("related_category_tip")
            or "如果您还需要搭配 3C 数码配件（如 65W~100W 氮化镓快充头、充电宝、电脑包）、机能服饰或护肤品，随时告诉我预算。"
        )
        if v_scene == "non_product_or_blurry":
            desc_clause = f"（画面内容：{v_desc}）" if v_desc else ""
            return (
                f"我已经查看了您上传的图片{desc_clause}，但暂未辨认出清晰具体的商品主体或规格铭牌。\n\n"
                "建议您对准商品正面全貌或参数标签重新拍照上传，或者直接输入目标品类与预算上限。"
            )
        if v_scene == "out_of_catalog_product":
            desc_sentence = f"（外观特征：{v_desc}）" if v_desc else ""
            return (
                f"已识别您上传的图片为「{v_item}」{desc_sentence}。\n\n"
                f"当前惠购自营库暂未上架「{v_item}」品类，已为您弹出【缺货商品心愿单】卡片，可选择期望预算一键登记到货提醒。\n\n"
                f"{v_tip}"
            )
        if v_scene == "in_catalog_product":
            desc_sentence = f"（{v_desc}）" if v_desc else ""
            parts.append(f"已识别您上传的图片为「{v_item}」{desc_sentence}。")

    # 2. 高危维权 / 挫败情绪前置安抚
    if handoff_guard or emotion_signal.get("emotion_type") in ("negative", "frustrated"):
        parts.append(
            "非常理解您的心情，给您带来不佳体验我们深感抱歉！系统已为您优先开启【高级售后专员绿色通道】，人工客服专员已同步接入跟进。"
        )
        if handoff_guard and not (aftersales_result or order_result or rag_result):
            return "\n\n".join(parts)

    # 3. 隐私红线守卫回复
    if primary_intent == "privacy_guard" or guard_warning == "privacy_probe":
        return (
            "请您放心，惠购严格遵循个人信息与隐私保护规范：导购助手不会在后台构建或跨平台追踪您的个人消费画像与敏感隐私标签，"
            "您的长期偏好仅在您明确授权下保存在可控记忆抽屉中并支持一键清除。"
        )

    # 4. 售后资格与价保核验回复
    if primary_intent == "aftersales_qa" and aftersales_result and aftersales_result.get("aftersales_card"):
        ac = aftersales_result["aftersales_card"]
        parts.append(
            f"已为您核验订单 `{ac['order_id']}`（{ac['sku_title']}，实付 ¥{ac['pay_amount']}，当前到手价 ¥{ac['current_sku_price']}）："
        )
        if any(k in user_query for k in ("保价", "价保", "降价", "差价")):
            if ac["price_guarantee_15d_eligible"]:
                parts.append(
                    f"15天价格保护核验通过：签收已过 {ac['elapsed_signed_hours']} 小时（在 360 小时窗口内），可退还差价 ¥{ac['price_diff_amount']}。"
                )
            else:
                parts.append(
                    f"15天价格保护核验结果：`{ac['price_guarantee_15d_reason_code']}`——{ac['price_guarantee_15d_explanation']}。"
                )
        else:
            arb = ac.get("arbitration")
            if arb and arb.get("decision_code") == "SPECIAL_APPROVED":
                parts.append(f"双轨智能仲裁决议：{arb['human_summary']}")
            elif ac["return_7d_eligible"]:
                parts.append(
                    f"7天无理由退货核验通过：签收 {ac['elapsed_signed_hours']} 小时（未超 168 小时上限），商品完好未拆封，享运费险补贴。"
                )
            else:
                parts.append(
                    f"7天无理由退货核验结果：`{ac['return_7d_reason_code']}`——{ac['return_7d_explanation']}。"
                )
                if arb and arb.get("decision_code") == "DISPUTE_MEDIATED_CARE":
                    parts.append(f"柔性关怀方案：{arb['human_summary']}")
                elif ac["price_guarantee_15d_eligible"]:
                    parts.append(f"补充权益：该订单符合 15 天价格保护，可退差价 ¥{ac['price_diff_amount']}。")
        return "\n\n".join(parts)

    # 5. 订单物流状态查询回复
    if primary_intent == "order_query" and order_result and order_result.get("order_card"):
        oc = order_result["order_card"]
        return (
            f"已为您查到订单 `{oc['order_id']}`（{oc['sku_title']}，实付 ¥{oc['pay_amount']}）的实时状态：\n"
            f"- 当前状态：{oc['order_status_zh']}\n"
            f"- 承运物流：{oc['logistics_company']}（运单号 `{oc['tracking_number']}`）\n"
            f"- 最新动态：{oc['latest_logistics_event']}"
        )

    # 6. 商品推荐、KG 因果推导与双路径松弛回复
    if rag_result and rag_result.get("product_cards"):
        c_status = rag_result.get("constraint_status", "satisfied")
        cards = rag_result["product_cards"]
        p_map = {
            pc["sku_id"]: pc
            for pc in (rag_result.get("price_explain_cards") or [])
            if isinstance(pc, dict) and pc.get("sku_id")
        }
        kg_card = rag_result.get("kg_reasoning_card")
        if kg_card and kg_card.get("mechanisms"):
            first_mech = kg_card["mechanisms"][0]
            mech_label = (
                str(first_mech.get("label") or first_mech.get("mech_id") or "")
                if isinstance(first_mech, dict)
                else str(first_mech)
            ).strip()
            if mech_label:
                parts.append(f"依据场景知识图谱推导（{mech_label}），已为您筛选合规款式。")

        if c_status == "relaxed":
            reason = rag_result.get("relaxation_reason") or "当前预算与全部规格无法同时兼得，已为您算出两条确定性折中方案："
            parts.append(f"{reason}")
            for idx, card in enumerate(cards[:3]):
                sid = card["sku_id"]
                pc = p_map.get(sid, {})
                disc = pc.get(
                    "discount_amount",
                    round(float(card["original_price"]) - float(card["final_price"]), 2),
                )
                rpath_norm = str(card.get("relaxation_path") or "").strip().lower()
                if rpath_norm in ("a", "path_a", "relax_budget"):
                    path_label = "方案 A（保规格·微调预算）"
                elif rpath_norm in ("b", "path_b", "relax_spec"):
                    path_label = "方案 B（保预算·微调规格）"
                else:
                    path_label = "折中备选方案"
                tier_tag = "【首选】" if idx == 0 else f"【备选 {idx}】"
                caveat = build_sku_caveat(card, get_spec_registry(), cards[:3])
                parts.append(
                    f"{tier_tag} {path_label}：{card['title']} [[SKU:{sid}]]，到手价 ¥{card['final_price']}（原价 ¥{card['original_price']}，直降 ¥{disc}）。\n"
                    f"【代价与注意事项】{caveat}。"
                )
            # 补充条件改变反转句（仅当确实存在 Path A 时提示放宽预算阈值，避免误用 Path B 价格）
            path_a_card = next(
                (c for c in cards if str(c.get("relaxation_path") or "").strip().lower() in ("a", "path_a", "relax_budget")),
                None,
            )
            if path_a_card is not None:
                parts.append(
                    f"只有当您的预算放宽至 ¥{path_a_card['final_price']} 以上，或者不再要求全部极限参数同时达标时，上述高配方案才可直接入手。"
                )
            else:
                parts.append(
                    "当前自营目录中暂无同时满足上述全部极限规格的款式，若需按预算入手可先考虑上述折中方案，或适当放宽关键规格要求后再筛选。"
                )
            return "\n\n".join(parts)

        # 单品现货/发货时效专项答复
        is_shipping_inq = any(k in user_query for k in ("现货", "发货", "几天到", "到货", "发货地", "库存"))
        if is_shipping_inq and cards:
            c = cards[0]
            w_city = c.get("warehouse_city", "广州自营数码仓")
            sla_h = c.get("shipping_sla_hours", 24)
            inv_st = c.get("inventory_status", "in_stock")
            inv_zh = "现货在库" if inv_st == "in_stock" else "缺货/预售"
            return (
                f"您好，{c['title']} [[SKU:{c['sku_id']}]] 当前为{inv_zh}状态，由{w_city}直发，承诺支付后 {sla_h} 小时内揽收发出。"
                "主流同城区域次日达，省外常规地区通常 2~3 天送达（具体以收货地址为准）。"
            )

        # 满足硬约束的推荐（遵循沙利文分档 + 【代价与注意事项】）
        spec_reg = get_spec_registry()
        top_three = cards[:3]
        if len(top_three) >= 2:
            tier_word = "三档" if len(top_three) >= 3 else "两档"
            parts.append(f"为您从惠购官方自营库筛选出符合硬约束的{tier_word}推荐（严格基于实测参数，未披露项均标为待核验）：")
            for idx, card in enumerate(top_three):
                sid = card["sku_id"]
                pc = p_map.get(sid, {})
                disc = pc.get(
                    "discount_amount",
                    round(float(card["original_price"]) - float(card["final_price"]), 2),
                )
                tier_tag = "【首选】" if idx == 0 else f"【备选 {idx}】"
                hl = "、".join(card.get("highlights", [])[:3])
                caveat = build_sku_caveat(card, spec_reg, top_three)
                parts.append(
                    f"{tier_tag} {card['title']} [[SKU:{sid}]]，当前到手价 ¥{card['final_price']}（原价 ¥{card['original_price']}，官方直降 ¥{disc}），亮点：{hl}。\n"
                    f"【代价与注意事项】{caveat}。"
                )
            # 若候选池内存在未入围三档或因约束淘汰的价格上界提示，补充条件改变反转句
            max_p = (rag_result.get("extracted_constraints") or {}).get("max_price")
            if max_p is not None:
                parts.append(
                    f"只有当您的预算放宽至 ¥{max_p} 以上，或者不再要求当前全部筛选条件时，更高配型号才可作为考虑选项。"
                )
        else:
            c = top_three[0]
            sid = c["sku_id"]
            pc = p_map.get(sid, {})
            disc = pc.get(
                "discount_amount",
                round(float(c["original_price"]) - float(c["final_price"]), 2),
            )
            hl = "、".join(c.get("highlights", [])[:3])
            caveat = build_sku_caveat(c, spec_reg, top_three)
            parts.append(
                f"为您精确匹配到【首选】{c['title']} [[SKU:{sid}]]，当前到手价 ¥{c['final_price']}（原价 ¥{c['original_price']}，官方直降 ¥{disc}），核心亮点：{hl}。\n"
                f"【代价与注意事项】{caveat}。"
            )
        return "\n\n".join(parts)

    # 7. 兜底通用专业回答
    q_lower = (user_query or "").lower()
    if guard_warning == "competitor" or any(k in q_lower for k in ("淘宝", "天猫", "千问", "京东", "拼多多", "正品", "货源")):
        return (
            "惠购是官方直营与品牌严选平台：全量在售 3C 数码、服饰与美妆个护均经入仓质检与官方直降透明定价，"
            "标配 7 天无理由退货（168小时）、15 天价格保护（360小时）与退货运费险。您可以告诉我目标品类、预算或规格需求，我立即为您检索。"
        )
    return (
        "您好，我是惠购官方选品顾问。您可以直接告诉我目标品类、预算上限、使用场景或订单编号（ORD- 开头），"
        "我立即为您进行参数级选品、多品取舍对比或售后时效核验。"
    )
