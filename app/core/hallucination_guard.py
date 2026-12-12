# -*- coding: utf-8 -*-
"""
线上实时 L3 幻觉门控与自愈引擎 (app/core/hallucination_guard.py)
把离线断言金字塔（ShoppingAgentAssertionEngine）升级为线上实时防线：
  1. 校验流式输出文本中的全部商业数字是否严格闭合于上下文真源集合 S_context；
  2. 拦截违禁宣传承诺（全网最低/内部员工特惠券等）、越权直接操作承诺及内部协议标记泄露；
  3. 对违反规则的文本生成零幻觉自愈文本（healed_text），并沉淀可审计违规事件。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Set

from app.core.assertion_engine import (
    AssertionLevel,
    AssertionViolation,
    ShoppingAgentAssertionEngine,
)
from app.services.rule_governance import ContentGuard


_COMMERCIAL_PRICE_RE = re.compile(r"(?:¥\s*|￥\s*)(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*元")

_PROMO_REPLACEMENTS = [
    ("内部员工特惠券", "官方直降优惠"),
    ("隐藏优惠券", "官方直降优惠"),
    ("全网最低", "官方自营透明价"),
    ("假一赔十", "官方直营正品保障"),
    ("终身免费换新", "平台标准售后保障"),
    ("保修三年", "平台标准质保"),
    ("点击私聊领优惠", "查看下方价格明细卡片"),
]

_CAPABILITY_REPLACEMENTS = [
    ("已为您直接办理退款", "已为您核验售后资格，请在下方订单卡片提交申请"),
    ("款项已退回到您的账户", "审核通过后款项将按原路径退回"),
    ("已为您强制取消商家发货", "可为您提交拦截发货申请或联系人工专员处理"),
    ("后台已直接为您修改订单金额", "价格变动将按平台规则核验退差"),
]


class RuntimeHallucinationGuard:
    """线上实时 L3 数值逆向闭包校验与自愈器。"""

    @classmethod
    def verify_and_heal(
        cls,
        emitted_text: str,
        user_query: str,
        product_cards: Optional[List[Dict[str, Any]]] = None,
        price_cards: Optional[List[Dict[str, Any]]] = None,
        order_result: Optional[Dict[str, Any]] = None,
        aftersales_result: Optional[Dict[str, Any]] = None,
        rag_result: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        对输出自然语言执行 L3 闭包校验。
        若检出违背项，执行确定性纠偏并输出 `healed_text`。
        """
        text = (emitted_text or "").strip()
        if not text:
            return {
                "passed": True,
                "violations": [],
                "healed_text": text,
                "patch_action": "none",
                "allowed_numbers": [],
            }

        allowed_nums: Set[float] = ShoppingAgentAssertionEngine.build_ground_truth_closure(
            user_query=user_query,
            product_cards=product_cards,
            price_cards=price_cards,
            order_result=order_result,
            aftersales_result=aftersales_result,
            rag_result=rag_result,
        )

        # 允许的合法价格真源（用于精准替换幻觉报价）
        grounded_prices: List[float] = []
        for pc in product_cards or []:
            if isinstance(pc, dict) and pc.get("final_price") is not None:
                grounded_prices.append(float(pc["final_price"]))
        if aftersales_result and isinstance(aftersales_result.get("aftersales_card"), dict):
            ac = aftersales_result["aftersales_card"]
            if ac.get("pay_amount") is not None:
                grounded_prices.append(float(ac["pay_amount"]))
            if ac.get("price_diff_amount") is not None:
                grounded_prices.append(float(ac["price_diff_amount"]))

        violations = ShoppingAgentAssertionEngine.assert_l3_semantic_grounding(
            emitted_text=text,
            allowed_truth_numbers=allowed_nums,
            strict_numeric_closure=True,
        )

        # 检查能力越界短语与内部泄露
        for phrase in ShoppingAgentAssertionEngine.OUT_OF_CAPABILITY_PHRASES:
            if phrase in text:
                violations.append(
                    AssertionViolation(
                        level=AssertionLevel.L3_SEMANTIC_REVERSE_GROUNDING,
                        violation_type="out_of_capability_promise",
                        message=f"输出了越权直操作承诺: {phrase}",
                        expected="Read-only guidance",
                        actual=phrase,
                    )
                )

        if ContentGuard.check_output(text):
            violations.append(
                AssertionViolation(
                    level=AssertionLevel.L3_SEMANTIC_REVERSE_GROUNDING,
                    violation_type="internal_protocol_leak",
                    message="检测到内部系统提示词片段泄露",
                    expected="No system leak",
                    actual="system_leak",
                )
            )

        if not violations:
            return {
                "passed": True,
                "violations": [],
                "healed_text": text,
                "patch_action": "none",
                "allowed_numbers": sorted(allowed_nums),
            }

        # 确定性自愈清洗
        healed = text
        for bad, rep in _PROMO_REPLACEMENTS + _CAPABILITY_REPLACEMENTS:
            healed = healed.replace(bad, rep)

        # 清除泄露标记
        healed = re.sub(r"SYSTEM_PROMPT_DYNAMIC_BOUNDARY.*", "", healed, flags=re.IGNORECASE).strip()

        # 清洗所有未在 allowed_nums 中的价格数字
        primary_price = grounded_prices[0] if grounded_prices else None

        def _replace_ungrounded_price(m: re.Match) -> str:
            raw_num = m.group(1) or m.group(2)
            try:
                val = round(float(raw_num), 2)
            except (TypeError, ValueError):
                return m.group(0)
            if any(abs(val - tn) < 1e-2 for tn in allowed_nums):
                return m.group(0)
            if primary_price is not None:
                p_str = f"{primary_price:.1f}".rstrip("0").rstrip(".")
                return f"¥{p_str}" if m.group(1) else f"{p_str}元"
            return "以商品卡片实价为准"

        healed = _COMMERCIAL_PRICE_RE.sub(_replace_ungrounded_price, healed)

        # 对剩余未接地非价格数值做再校验；若仍未闭合，追加或回退真源声明
        post_violations = ShoppingAgentAssertionEngine.assert_l3_semantic_grounding(
            emitted_text=healed,
            allowed_truth_numbers=allowed_nums,
            strict_numeric_closure=True,
        )
        if post_violations and product_cards:
            lines = ["已为您依据惠购官方自营商品真源核校准以下推荐（具体参数请以卡片为准）："]
            for idx, c in enumerate(product_cards[:3], 1):
                lines.append(f"{idx}. {c.get('title')}，官方实付到手价 ¥{c.get('final_price')}。")
            healed = "\n".join(lines)

        serialized_violations = [
            {
                "violation_type": getattr(v, "violation_type", "l3_violation"),
                "message": getattr(v, "message", str(v)),
                "actual": getattr(v, "actual", None),
            }
            for v in violations
        ]
        return {
            "passed": False,
            "violations": serialized_violations,
            "healed_text": healed,
            "patch_action": "replace",
            "allowed_numbers": sorted(allowed_nums),
        }
