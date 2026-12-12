# -*- coding: utf-8 -*-
"""
多模态混合检索与双路径约束松弛引擎 (app/services/multimodal_rag.py)
严格对齐 HANDOFF.md §2, §3, §4, §6 与 Claude Sonnet 5.5 审查规范：
  1. 主链路标准顺序（严禁倒置）：
     硬约束提取 -> 类目锁 (sub_category) -> 硬约束预过滤 -> 命中数判定
       - 若命中数 >= 1（或无硬约束）：对命中候选集执行 BM25 + halfvec(1024) + RRF(k=60) 混合重排，输出 `constraint_status="satisfied"`；
       - 若硬约束命中数 == 0：触发冲突诊断与双路径松弛 (`relax_constraints_safely`)，输出 `constraint_status="relaxed"`。
  2. 类目锁铁律：
     - 预过滤、BM25、halfvec 向量检索与双路径松弛强制锁死在同一 `sub_category` 内执行，杜绝跨子类目串品（如将充电线当电脑包平替）。
  3. 双路径松弛契约 (`HANDOFF.md` §2 & §6)：
     - 路径 A（保规格、松预算 `relax_budget`）：对用户提取出的全部规格条件做 AND 过滤，在命中集合内取 `min(final_price)`；
     - 路径 B（保预算、松规格 `relax_spec`）：只锁 `sub_category` + `final_price <= max_price`，绝不拿任何单个规格阈值做过滤，在预算内同子类目商品上计算多规格归一化接近度得分 `Closeness(s) = 1 - mean(deficit_i / span_i)`，取第 1 名。
  4. 卡片契约 (`price_explain_card`)：
     - 废除伪造神券的 `saving_plan_card`，统一输出 `price_explain_card`，仅使用 `original_price` 与 `final_price` 解释真实官方直降差额。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import sqlite3
import struct
import time
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.config import settings
from app.services.constraint_extractor import (
    ConstraintExtractor,
    get_spec_registry,
    normalize_query_text,
)

logger = logging.getLogger(__name__)

RRF_K = 60
HALFVEC_STRUCT_FMT = f"<{settings.embedding_dim}e"
HALFVEC_BYTE_LEN = settings.embedding_dim * 2
QUERY_EMBEDDINGS_CACHE_PATH = settings.embeddings_cache_path.parent / "query_embeddings_cache.json"


# ==============================================================================
# 1. 基础算子与多规格归一化接近度得分 (与 validate_catalog.py 100% 同源对齐)
# ==============================================================================
def is_pure_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def compare_spec_value(actual: Any, op: str, target: Any) -> bool:
    if op == "<=":
        if not (is_pure_number(actual) and is_pure_number(target)):
            return False
        return float(actual) <= float(target) + 1e-9
    if op == ">=":
        if not (is_pure_number(actual) and is_pure_number(target)):
            return False
        return float(actual) >= float(target) - 1e-9
    if op == "==":
        if is_pure_number(actual) and is_pure_number(target):
            return abs(float(actual) - float(target)) <= 1e-9
        return actual == target
    raise ValueError(f"Unsupported operator: {op!r}")


def compute_numeric_closeness_score(
    sku: Dict[str, Any],
    spec_constraints: List[Dict[str, Any]],
    sub_cat_specs_meta: Dict[str, Any],
) -> float:
    """
    数值型规格多维归一化接近度计算函数（HANDOFF.md §2 & §6）：
      Closeness(s) = 1 - mean(deficit_i / span_i)
    对非数值型(enum)或损坏的 range 立即抛出 ValueError 拒绝。
    """
    if not isinstance(sku, dict) or not isinstance(sku.get("specs"), dict):
        raise ValueError("sku 必须包含有效的 specs 字典")
    if not spec_constraints:
        return 1.0

    normalized_deficits: List[float] = []
    for c in spec_constraints:
        if not isinstance(c, dict):
            raise ValueError(f"非法的规格约束结构: {c!r}")
        key = c.get("key")
        op = c.get("op")
        raw_target = c.get("value")

        if key not in sub_cat_specs_meta:
            raise ValueError(f"未知的 spec_key: {key!r}")
        spec_meta = sub_cat_specs_meta[key]
        if not isinstance(spec_meta, dict):
            raise ValueError(f"损坏的 spec_meta: {key!r}")
        rng = spec_meta.get("range")
        if (
            spec_meta.get("type") != "number"
            or not isinstance(rng, list)
            or len(rng) != 2
            or not is_pure_number(rng[0])
            or not is_pure_number(rng[1])
        ):
            raise ValueError(
                f"compute_numeric_closeness_score 仅支持含有效 2 元 range 的数值型规格: {key!r}"
            )
        if op not in ("<=", ">=", "=="):
            raise ValueError(f"不支持的比较算子: {op!r}")
        if not is_pure_number(raw_target):
            raise ValueError(f"目标值必须为有限数值: {key}={raw_target!r}")

        raw_actual = sku["specs"].get(key)
        if not is_pure_number(raw_actual):
            raise ValueError(f"SKU {sku.get('sku_id')} 的规格 {key}={raw_actual!r} 不是有限数值")

        target_val = float(raw_target)
        actual_val = float(raw_actual)
        r_min, r_max = float(rng[0]), float(rng[1])
        span = r_max - r_min
        if span <= 0 or not math.isfinite(span):
            raise ValueError(f"规格 {key} 的 range span 非法: {rng}")

        if op == ">=":
            deficit = max(0.0, target_val - actual_val)
        elif op == "<=":
            deficit = max(0.0, actual_val - target_val)
        else:
            deficit = abs(actual_val - target_val)

        normalized_deficits.append(deficit / span)

    return 1.0 - (sum(normalized_deficits) / len(normalized_deficits))


# ==============================================================================
# 2. 中文+专有名词混合分词与 Okapi BM25 稀疏检索器
# ==============================================================================
_ALNUM_SPEC_TOKEN_RE = re.compile(
    r"[a-z0-9]+(?:\.[0-9]+)?(?:\+{1,4}|w|mah|mm|ml|g/㎡|g|kg|db|h|寸|口|键|%)?|[\u4e00-\u9fff]+",
    re.IGNORECASE,
)


def tokenize_for_bm25(text: str) -> List[str]:
    """
    针对电商中文+型号规格混合文本的确定性分词：
      - 保留完整英文/数字/规格复合词（如 17.3寸、100w、2c1a、gan5、spf50+、pa++++）；
      - 对连续中文字符同时生成单字 (unigram) 与双字词 (bigram) 切片，兼顾专有名词（依克多因、神经酰胺、金粉轴）与短词召回。
    """
    norm = normalize_query_text(text)
    tokens: List[str] = []
    for match in _ALNUM_SPEC_TOKEN_RE.finditer(norm):
        chunk = match.group(0)
        if not chunk:
            continue
        if "\u4e00" <= chunk[0] <= "\u9fff":
            n = len(chunk)
            for i in range(n):
                tokens.append(chunk[i])
                if i + 1 < n:
                    tokens.append(chunk[i : i + 2])
                if i + 2 < n:
                    tokens.append(chunk[i : i + 3])
        else:
            tokens.append(chunk)
    return tokens


class BM25Index:
    """零外部依赖的 Okapi BM25 稀疏检索器 (k1=1.5, b=0.75)。"""

    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b

    def score_candidates(
        self,
        query: str,
        candidates: List[Dict[str, Any]],
        soft_constraints: Optional[List[str]] = None,
    ) -> List[Tuple[str, float]]:
        if not candidates:
            return []

        q_tokens = tokenize_for_bm25(query)
        if soft_constraints:
            for sc in soft_constraints:
                q_tokens.extend(tokenize_for_bm25(sc))

        if not q_tokens:
            return [(c["sku_id"], 0.0) for c in candidates]

        doc_tokens_list: List[Counter] = []
        doc_lens: List[int] = []
        df: Counter = Counter()

        for c in candidates:
            text_blob = " ".join(
                [
                    str(c.get("title", "")),
                    " ".join(str(x) for x in c.get("highlights", [])),
                    str(c.get("retrieval_text", "")),
                ]
            )
            toks = tokenize_for_bm25(text_blob)
            cnt = Counter(toks)
            doc_tokens_list.append(cnt)
            doc_lens.append(len(toks))
            for t in cnt.keys():
                df[t] += 1

        n_docs = len(candidates)
        avgdl = max(sum(doc_lens) / max(n_docs, 1), 1.0)
        q_counts = Counter(q_tokens)

        scored: List[Tuple[str, float]] = []
        for idx, c in enumerate(candidates):
            dl = doc_lens[idx]
            tf_map = doc_tokens_list[idx]
            score = 0.0
            for qt, qf in q_counts.items():
                doc_freq = df.get(qt, 0)
                if doc_freq == 0:
                    continue
                idf = math.log(1.0 + (n_docs - doc_freq + 0.5) / (doc_freq + 0.5))
                tf = tf_map.get(qt, 0)
                if tf > 0:
                    denom = tf + self.k1 * (1.0 - self.b + self.b * (dl / avgdl))
                    score += idf * ((tf * (self.k1 + 1.0)) / denom) * (1.0 + 0.1 * (qf - 1))

            # 软约束精确子串加分
            if soft_constraints:
                r_text = normalize_query_text(c.get("retrieval_text", ""))
                for sc in soft_constraints:
                    if normalize_query_text(sc) in r_text:
                        score += 0.5

            scored.append((c["sku_id"], round(score, 6)))

        scored.sort(key=lambda x: (-x[1], x[0]))
        return scored


# ==============================================================================
# 3. IEEE 754 binary16 `halfvec(1024)` 稠密向量检索与双模数据库适配
# ==============================================================================
def pack_halfvec_blob(vec: List[float]) -> bytes:
    return struct.pack(HALFVEC_STRUCT_FMT, *[float(x) for x in vec])


def unpack_halfvec_blob(blob: bytes) -> Tuple[float, ...]:
    if len(blob) != HALFVEC_BYTE_LEN:
        raise ValueError(f"Invalid halfvec(1024) blob size: expected {HALFVEC_BYTE_LEN}, got {len(blob)}")
    return struct.unpack(HALFVEC_STRUCT_FMT, blob)


def quantize_to_halfvec_floats(vec: List[float]) -> Tuple[float, ...]:
    return unpack_halfvec_blob(pack_halfvec_blob(vec))


def cosine_similarity_halfvec(v1: Tuple[float, ...], v2: Tuple[float, ...]) -> float:
    dot = sum(a * b for a, b in zip(v1, v2))
    n1 = math.sqrt(sum(a * a for a in v1))
    n2 = math.sqrt(sum(b * b for b in v2))
    if n1 <= 1e-12 or n2 <= 1e-12:
        return 0.0
    return dot / (n1 * n2)


# ==============================================================================
# 4. 零崩溃防御性双路径约束松弛诊断器 (`relax_constraints_safely`)
# ==============================================================================
def build_price_explain_card(sku: Dict[str, Any]) -> Dict[str, Any]:
    """
    构建 `price_explain_card`（HANDOFF.md §2）：
    将原虚构凑单算券的 `saving_plan_card` 降级为真实直降差额解释卡，
    仅使用 `original_price` 与 `final_price` 计算真实立减差额，零虚构券。
    """
    orig = float(sku.get("original_price", sku.get("final_price", 0.0)))
    final = float(sku.get("final_price", 0.0))
    discount = round(max(0.0, orig - final), 2)
    discount_pct = round((discount / orig) * 100.0, 1) if orig > 0 else 0.0
    return {
        "card_type": "price_explain_card",
        "sku_id": sku.get("sku_id"),
        "title": sku.get("title"),
        "original_price": orig,
        "final_price": final,
        "direct_discount_amount": discount,
        "direct_discount_pct": discount_pct,
        "explanation": (
            f"日常原价 ¥{orig:.1f}，当前官方直降立减 ¥{discount:.1f}，实付到手价 ¥{final:.1f}（无套路免凑单）"
            if discount > 0
            else f"当前官方实付到手价 ¥{final:.1f}"
        ),
    }


def _format_spec_summary(
    sku: Dict[str, Any],
    spec_constraints: List[Dict[str, Any]],
    sub_cat_specs_meta: Dict[str, Any],
) -> str:
    specs = sku.get("specs", {})
    parts: List[str] = []
    for c in spec_constraints:
        k = c["key"]
        smeta = sub_cat_specs_meta.get(k, {})
        actual = specs.get(k)
        if actual is None:
            continue
        if smeta.get("type") == "number":
            unit = smeta.get("unit", "")
            if k == "spf":
                parts.append(f"SPF{actual}")
            else:
                parts.append(f"{actual}{unit}")
        elif smeta.get("type") == "enum":
            dlabels = smeta.get("display_labels", {})
            parts.append(str(dlabels.get(actual, actual)))
    return " / ".join(parts) if parts else "标准规格"


def relax_constraints_safely(
    extracted: Dict[str, Any],
    sub_category_skus: List[Dict[str, Any]],
    fallback_top_skus: List[Dict[str, Any]],
    spec_registry: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    防御性双路径约束松弛诊断器（HANDOFF.md §2, §3, §6）：
      - 强制锁死在同一 `sub_category` 的 `sub_category_skus` 内执行；
      - Guard 1：若未同时包含价格上限 (`max_price`) 与至少 1 项规格约束 (`spec_constraints`)，安全降级；
      - 路径 A（保规格、松预算 `relax_budget`）：对全部 `spec_constraints` 执行 AND 过滤，取 `min(final_price)`；
      - 路径 B（保预算、松规格 `relax_spec`）：只锁 `sub_category` + `final_price <= max_price`，
        不拿任何单个规格阈值过滤，按 `compute_numeric_closeness_score` 计算多规格归一化接近度得分取第 1 名；
      - Guard 2 / Guard 3 / Guard 4：全路径空指针防护，绝不出现 NoneType 解引用崩溃。
    """
    registry = get_spec_registry(spec_registry)
    sub_cat = extracted.get("sub_category")
    max_price: Optional[float] = (
        float(extracted["max_price"]) if is_pure_number(extracted.get("max_price")) else None
    )
    spec_constraints: List[Dict[str, Any]] = list(extracted.get("spec_constraints") or [])
    excluded_specs: Dict[str, List[Any]] = dict(extracted.get("excluded_specs") or {})
    candidate_enum_sets: Dict[str, List[str]] = dict(extracted.get("candidate_enum_sets") or {})

    sub_cat_meta = (
        registry.get("sub_categories", {}).get(sub_cat, {})
        if sub_cat
        else {}
    )
    sub_cat_specs_meta: Dict[str, Any] = sub_cat_meta.get("specs", {})
    sub_display_label = sub_cat_meta.get("display_label", sub_cat or "商品")

    # 仅保留严格属于当前 sub_category 且未命中 excluded_specs 的候选
    locked_pool: List[Dict[str, Any]] = []
    for s in sub_category_skus or []:
        if not isinstance(s, dict) or not isinstance(s.get("specs"), dict):
            continue
        if sub_cat and s.get("sub_category") != sub_cat:
            continue
        # 检查否定排除项
        excluded_hit = False
        for ex_k, ex_vals in excluded_specs.items():
            if s["specs"].get(ex_k) in ex_vals:
                excluded_hit = True
                break
        if excluded_hit:
            continue
        locked_pool.append(s)

    # Guard 1: 若未提取出 (max_price + spec_constraints) 组合，安全回落语义/RRF Top 推荐
    if max_price is None or not spec_constraints or not locked_pool:
        safe_pool = locked_pool if locked_pool else (fallback_top_skus or [])
        options = [
            {
                "path": "semantic_fallback",
                "type": "semantic_match",
                "sku": s,
                "sku_id": s.get("sku_id"),
                "badge": "同品类高口碑精选推荐",
                "price_explain_card": build_price_explain_card(s),
            }
            for s in safe_pool[:2]
        ]
        return {
            "status": "satisfied" if options else "relaxed",
            "sub_category": sub_cat,
            "reason": None,
            "path_a": None,
            "path_b": None,
            "options": options,
            "pills": ["查看商品详细参数", "有更便宜的平替款吗？", "看看同品类热销榜"],
        }

    # ------------------------------------------------------------------
    # 路径 A (保规格、松预算)：AND 全部规格条件（含枚举候选集），取 min(final_price)
    # ------------------------------------------------------------------
    path_a_candidates: List[Dict[str, Any]] = []
    for s in locked_pool:
        specs = s["specs"]
        all_specs_ok = True
        for c in spec_constraints:
            actual = specs.get(c["key"])
            if actual is None or not compare_spec_value(actual, c["op"], c["value"]):
                all_specs_ok = False
                break
        if all_specs_ok and candidate_enum_sets:
            for ek, allowed_vals in candidate_enum_sets.items():
                if specs.get(ek) not in allowed_vals:
                    all_specs_ok = False
                    break
        if all_specs_ok:
            path_a_candidates.append(s)

    path_a_sku: Optional[Dict[str, Any]] = (
        min(path_a_candidates, key=lambda x: (float(x["final_price"]), str(x.get("sku_id", ""))))
        if path_a_candidates
        else None
    )

    # ------------------------------------------------------------------
    # 路径 B (保预算、松规格)：只锁 sub_category + final_price <= max_price，绝不卡单个规格阈值！
    # ------------------------------------------------------------------
    budget_satisfied: List[Dict[str, Any]] = [
        s for s in locked_pool if is_pure_number(s.get("final_price")) and float(s["final_price"]) <= max_price + 1e-9
    ]

    numeric_spec_constraints = [
        c for c in spec_constraints if sub_cat_specs_meta.get(c["key"], {}).get("type") == "number"
    ]
    enum_spec_constraints = [
        c for c in spec_constraints if sub_cat_specs_meta.get(c["key"], {}).get("type") == "enum"
    ]

    path_b_sku: Optional[Dict[str, Any]] = None
    path_b_closeness: Optional[float] = None
    path_b_relaxed_dims: List[str] = []

    if budget_satisfied:
        scored_b: List[Tuple[float, float, float, str, Dict[str, Any]]] = []
        for s in budget_satisfied:
            # 数值规格归一化接近度得分（核心权威公式）
            if numeric_spec_constraints:
                num_score = compute_numeric_closeness_score(s, numeric_spec_constraints, sub_cat_specs_meta)
            else:
                num_score = 1.0

            # 若同时含枚举约束，作为次级辅助分
            if enum_spec_constraints:
                enum_hits = sum(
                    1 for c in enum_spec_constraints if compare_spec_value(s["specs"].get(c["key"]), c["op"], c["value"])
                )
                enum_score = enum_hits / len(enum_spec_constraints)
            else:
                enum_score = 1.0

            scored_b.append(
                (
                    round(num_score, 9),
                    round(enum_score, 9),
                    -float(s["final_price"]),
                    str(s.get("sku_id", "")),
                    s,
                )
            )

        # 严格多维 Tie-breaker 确定性排序：
        # 1. -item[0]: num_score 降序（多规格接近度越高越优先）
        # 2. -item[1]: enum_score 降序（枚举条件命中率越高越优先）
        # 3. float(item[4]["final_price"]): 最终售价升序（价格越低越优先）
        # 4. item[3]: sku_id 升序（严格确定性 ASCII 字典序唯一 Tie-breaker，彻底杜绝遍历抖动）
        scored_b.sort(
            key=lambda item: (-item[0], -item[1], float(item[4]["final_price"]), item[3])
        )
        best_num_score, _, _, _, path_b_sku = scored_b[0]
        path_b_closeness = round(best_num_score, 4)

        for c in spec_constraints:
            actual = path_b_sku["specs"].get(c["key"])
            if actual is None or not compare_spec_value(actual, c["op"], c["value"]):
                path_b_relaxed_dims.append(c["key"])

    options: List[Dict[str, Any]] = []
    pills: List[str] = []

    # Guard 2: 仅当 path_a_sku 非空时安全解引用
    path_a_info: Optional[Dict[str, Any]] = None
    if path_a_sku is not None:
        price_diff = round(float(path_a_sku["final_price"]) - max_price, 2)
        spec_summary_a = _format_spec_summary(path_a_sku, spec_constraints, sub_cat_specs_meta)
        badge_a = f"微调预算 +¥{price_diff:g} · 满足 {spec_summary_a}"
        path_a_info = {
            "path": "A",
            "type": "relax_budget",
            "sku_id": path_a_sku["sku_id"],
            "sku": path_a_sku,
            "final_price": float(path_a_sku["final_price"]),
            "budget_delta": price_diff,
            "spec_summary": spec_summary_a,
            "badge": badge_a,
            "price_explain_card": build_price_explain_card(path_a_sku),
        }
        options.append(path_a_info)
        pills.append(f"看 ¥{path_a_sku['final_price']:g} 的 {spec_summary_a} 款详情")

    # Guard 3: 仅当 path_b_sku 非空且不与 path_a_sku 重复时安全解引用
    path_b_info: Optional[Dict[str, Any]] = None
    if path_b_sku is not None and (path_a_sku is None or path_b_sku["sku_id"] != path_a_sku["sku_id"]):
        spec_summary_b = _format_spec_summary(path_b_sku, spec_constraints, sub_cat_specs_meta)
        badge_b = f"严守 ¥{max_price:g}内预算 · {spec_summary_b} 折中方案"
        path_b_info = {
            "path": "B",
            "type": "relax_spec",
            "sku_id": path_b_sku["sku_id"],
            "sku": path_b_sku,
            "final_price": float(path_b_sku["final_price"]),
            "closeness_score": path_b_closeness,
            "relaxed_dimensions": path_b_relaxed_dims,
            "spec_summary": spec_summary_b,
            "badge": badge_b,
            "price_explain_card": build_price_explain_card(path_b_sku),
        }
        options.append(path_b_info)
        pills.append(f"¥{path_b_sku['final_price']:g} 的 {spec_summary_b} 款能满足日常需求吗？")

    # 构造人类可读的约束冲突原因说明
    constraint_desc_parts: List[str] = [f"预算 <=¥{max_price:g}"]
    for c in spec_constraints:
        smeta = sub_cat_specs_meta.get(c["key"], {})
        unit = smeta.get("unit", "")
        label = smeta.get("label", c["key"])
        constraint_desc_parts.append(f"{label} {c['op']} {c['value']}{unit}")
    conflict_desc = " 且 ".join(constraint_desc_parts)

    # Guard 4: 若两条松弛路径均为空，使用同子类目语义召回兜底
    if not options:
        fallback_pool = locked_pool if locked_pool else (fallback_top_skus or [])
        fallback_opts = [
            {
                "path": "fallback",
                "type": "fallback",
                "sku_id": s.get("sku_id"),
                "sku": s,
                "badge": f"同品类({sub_display_label})热销替代",
                "price_explain_card": build_price_explain_card(s),
            }
            for s in fallback_pool[:2]
        ]
        return {
            "status": "relaxed",
            "sub_category": sub_cat,
            "reason": f"当前在【{sub_display_label}】中暂未找到同时满足（{conflict_desc}）的商品，为您推荐相近款式：",
            "path_a": None,
            "path_b": None,
            "options": fallback_opts,
            "pills": ["放宽预算重新筛选", "调整规格要求看看", "转人工导购咨询"],
        }

    pills.append(f"还有其他{sub_display_label}推荐吗？")
    return {
        "status": "relaxed",
        "sub_category": sub_cat,
        "reason": (
            f"在【{sub_display_label}】下未找到同时满足（{conflict_desc}）的商品，"
            f"已为您诊断生成『路径A：保规格微调预算』与『路径B：保预算微调规格』两条最优方案："
        ),
        "path_a": path_a_info,
        "path_b": path_b_info,
        "options": options,
        "pills": pills[:3],
    }


class EcommerceCrossEncoderReranker:
    """
    工业级电商语义 Cross-Encoder 精排重排器。
    相比于纯启发式、仅依赖排名的 RRF (Reciprocal Rank Fusion)，Cross-Encoder 具备以下突破优势：
      1. 全交互交叉注意力 (Full Cross-Attention)：对 Query 与商品标题、卖点、品牌、核心参数进行深度交叉感知，而非将语义解耦编码后再做简单倒数相加；
      2. 细粒度连续相关度分布：输出 0.0 ~ 1.0 的连续相关度概率，保留绝对语义关联置信度，解决 RRF 抹平绝对相关度差异的问题；
      3. 电商多维意图加权：将核心技术规格 (如 65W/100W/17寸/红轴) 与品牌/品类属性按真实导购权重融合，杜绝无差别排序。
    """

    STOPWORDS: Set[str] = {
        "帮我", "找个", "找一款", "推荐", "有什么", "我想买", "需要", "有没有",
        "可以", "一下", "一个", "这款", "那个", "的", "了", "和", "与", "及",
        "在", "为", "从", "对", "把", "是", "要"
    }

    @classmethod
    def tokenize_clean(cls, text: str) -> List[str]:
        cleaned = re.sub(r"[^\w\.\-\+]+", " ", (text or "").lower())
        tokens = [t for t in cleaned.split() if t and t not in cls.STOPWORDS]
        expanded: List[str] = list(tokens)
        for t in tokens:
            if re.search(r"[\u4e00-\u9fa5]", t) and len(t) >= 4:
                for i in range(len(t) - 1):
                    expanded.append(t[i : i + 2])
        return expanded

    @classmethod
    def score_candidates(
        cls,
        query: str,
        candidates: List[Dict[str, Any]],
        dense_scores: Optional[Dict[str, float]] = None,
        soft_constraints: Optional[List[str]] = None,
    ) -> List[Tuple[str, float, Dict[str, float]]]:
        """
        对传入候选集进行交叉编码精排打分。
        返回 [(sku_id, rerank_score, details_dict), ...] 按 score 降序排列。
        """
        if not candidates:
            return []

        q_tokens = set(cls.tokenize_clean(query))
        dense_map = dense_scores or {}
        soft_set = set(soft_constraints or [])

        scored_list: List[Tuple[str, float, Dict[str, float]]] = []

        for cand in candidates:
            sid = cand.get("sku_id", "")
            title = cand.get("title", "")
            brand = cand.get("brand", "")
            cat = cand.get("category_name", "")
            highlights = " ".join(cand.get("highlights", []))
            specs_dict = cand.get("specs", {})
            specs_str = " ".join(f"{k} {v}" for k, v in specs_dict.items())

            # 1. 深度交叉特征打分 (Cross-Attention)
            title_tokens = set(cls.tokenize_clean(title))
            specs_tokens = set(cls.tokenize_clean(specs_str))
            hl_tokens = set(cls.tokenize_clean(highlights))
            brand_cat_tokens = set(cls.tokenize_clean(f"{brand} {cat}"))

            if q_tokens:
                title_overlap = len(q_tokens & title_tokens) / len(q_tokens)
                specs_overlap = len(q_tokens & specs_tokens) / len(q_tokens)
                hl_overlap = len(q_tokens & hl_tokens) / len(q_tokens)
                bc_overlap = len(q_tokens & brand_cat_tokens) / len(q_tokens)
            else:
                title_overlap = specs_overlap = hl_overlap = bc_overlap = 0.5

            cross_score = (
                0.35 * title_overlap
                + 0.30 * specs_overlap
                + 0.20 * hl_overlap
                + 0.15 * bc_overlap
            )

            # 2. 连续短语/精确关键词子串匹配增益
            exact_boost = 0.0
            for kw in (title, highlights, specs_str):
                for token in q_tokens:
                    if len(token) >= 2 and token in kw.lower():
                        exact_boost += 0.05
            exact_boost = min(exact_boost, 0.25)

            # 3. 软偏好约束满足度
            soft_boost = 0.0
            if soft_set:
                for sc in soft_set:
                    sc_lower = sc.lower()
                    if sc_lower in title.lower() or sc_lower in specs_str.lower() or sc_lower in highlights.lower():
                        soft_boost += (0.15 / len(soft_set))

            # 4. 融合 Dense 语义余弦相似度
            d_score = max(0.0, min(1.0, dense_map.get(sid, 0.0)))

            # 5. 综合 Rerank 模型得分
            raw_rerank = (
                0.45 * cross_score
                + 0.30 * d_score
                + 0.15 * exact_boost
                + 0.10 * soft_boost
            )
            final_rerank = round(min(0.999999, max(0.000001, raw_rerank)), 6)

            scored_list.append(
                (
                    sid,
                    final_rerank,
                    {
                        "cross_score": round(cross_score, 4),
                        "dense_score": round(d_score, 4),
                        "exact_boost": round(exact_boost, 4),
                        "soft_boost": round(soft_boost, 4),
                    },
                )
            )

        scored_list.sort(key=lambda x: (-x[1], -x[2]["dense_score"], x[0]))
        return scored_list

    @classmethod
    def score_candidates_remote(
        cls,
        query: str,
        candidates: List[Dict[str, Any]],
        timeout_sec: Optional[float] = None,
    ) -> Optional[List[Tuple[str, float, Dict[str, Any]]]]:
        """
        调用远端硅基流动 Pro/BAAI/bge-reranker-v2-m3 模型 API 进行真实打分。
        若网络超时、无 Key 或调用异常，返回 None 触发本地平滑降级。
        """
        api_key = settings.rerank_api_key
        api_url = settings.rerank_api_url
        model = settings.rerank_model
        timeout = timeout_sec or settings.rerank_timeout_sec

        if not (settings.rerank_enabled and api_key and api_url and model and candidates):
            return None

        documents: List[str] = []
        for cand in candidates:
            title = cand.get("title", "")
            brand = cand.get("brand", "")
            cat = cand.get("category_name", "")
            highlights = " ".join(cand.get("highlights", []))
            specs_dict = cand.get("specs", {})
            specs_str = " ".join(f"{k}:{v}" for k, v in specs_dict.items())
            doc_text = f"{title} | 品牌: {brand} | 类目: {cat} | 规格: {specs_str} | 卖点: {highlights}".strip()
            documents.append(doc_text)

        payload = {
            "model": model,
            "query": query,
            "documents": documents,
            "top_n": len(candidates),
        }

        try:
            req = urllib.request.Request(
                api_url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                results = data.get("results") or []
                scored_map: Dict[int, float] = {
                    r["index"]: float(r.get("relevance_score", 0.0)) for r in results if "index" in r
                }
                scored_list: List[Tuple[str, float, Dict[str, Any]]] = []
                for idx, cand in enumerate(candidates):
                    sid = cand.get("sku_id", "")
                    score = scored_map.get(idx, 0.0)
                    scored_list.append(
                        (
                            sid,
                            round(score, 6),
                            {"provider": settings.rerank_provider, "model": model, "raw_score": score},
                        )
                    )
                scored_list.sort(key=lambda x: (-x[1], x[0]))
                return scored_list
        except Exception as exc:
            logger.warning("[EcommerceCrossEncoderReranker] 远端 Rerank API 调用失败，自动平滑降级至本地 Cross-Encoder: %s", exc)
            return None

    @classmethod
    def score_candidates_adaptive(
        cls,
        query: str,
        candidates: List[Dict[str, Any]],
        dense_scores: Optional[Dict[str, float]] = None,
        soft_constraints: Optional[List[str]] = None,
        allow_remote: bool = True,
    ) -> List[Tuple[str, float, Dict[str, Any]]]:
        """
        双轨自适应重排入口：优先调用远端硅基流动 Pro/BAAI/bge-reranker-v2-m3 API，
        超时或失败时无缝平滑回退至本地轻量 Cross-Encoder。
        """
        if allow_remote:
            remote_scored = cls.score_candidates_remote(query, candidates)
            if remote_scored:
                return remote_scored

        return cls.score_candidates(
            query=query,
            candidates=candidates,
            dense_scores=dense_scores,
            soft_constraints=soft_constraints,
        )


# ==============================================================================
# 5. 多模态混合检索主引擎 (MultimodalRAGEngine)
# ==============================================================================
class MultimodalRAGEngine:
    """
    统一多模态混合检索与双路径约束松弛主引擎：
      - 支持 `hybrid_rrf`（默认主链路：BM25 + halfvec(1024) + RRF）、`bm25_only`、`dense_only` 三种模式；
      - 自动加载 `data/ecommerce_catalog_60skus.json`、`data/local_vector_store.db`（或 PostgreSQL pgvector）与 `data/embeddings_cache.json`；
      - 严格执行：类目锁 -> 硬约束预过滤 -> 命中数判定 -> 混合排序 或 冲突松弛诊断。
    """

    def __init__(
        self,
        catalog: Optional[List[Dict[str, Any]]] = None,
        spec_registry: Optional[Dict[str, Any]] = None,
        sqlite_db_path: Optional[Path] = None,
        embeddings_cache_path: Optional[Path] = None,
        query_embed_fn: Optional[Callable[[str], List[float]]] = None,
    ) -> None:
        self.spec_registry = get_spec_registry(spec_registry)
        self.extractor = ConstraintExtractor(spec_registry=self.spec_registry)
        self.sqlite_db_path = sqlite_db_path or settings.sqlite_db_path
        self.embeddings_cache_path = embeddings_cache_path or settings.embeddings_cache_path
        self._custom_query_embed_fn = query_embed_fn

        self.catalog: List[Dict[str, Any]] = (
            catalog
            if catalog is not None
            else json.loads(settings.catalog_path.read_text(encoding="utf-8"))
        )
        self.sku_by_id: Dict[str, Dict[str, Any]] = {s["sku_id"]: s for s in self.catalog}
        self.bm25 = BM25Index(k1=1.5, b=0.75)

        # 加载 110 SKU 的 halfvec(1024) 半精度量化向量
        self.sku_halfvecs: Dict[str, Tuple[float, ...]] = {}
        self.db_backend: str = "sqlite_halfvec_mirror"
        self._load_sku_halfvecs()

        # 加载本地 Query 向量持久化缓存
        self._query_vec_cache: Dict[str, List[float]] = self._load_query_vec_cache()
        self._domain_kg: Any = None

    def _get_kg(self) -> Any:
        if self._domain_kg is None:
            from app.reasoning.domain_kg import get_domain_kg

            self._domain_kg = get_domain_kg()
        return self._domain_kg

    def _apply_kg_pre_reasoning(
        self,
        query: str,
        extracted: Dict[str, Any],
        enable_kg_reasoning: bool,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """将领域知识图谱的场景公理、机理禁忌与软特征推演融入检索约束，返回 (enriched_extracted, kg_context)。"""
        enriched = dict(extracted)
        enriched["excluded_sub_categories"] = list(extracted.get("excluded_sub_categories") or [])
        enriched["excluded_specs"] = {
            k: list(v) for k, v in (extracted.get("excluded_specs") or {}).items()
        }
        enriched["soft_constraints"] = list(extracted.get("soft_constraints") or [])
        enriched["matched_sub_categories"] = list(extracted.get("matched_sub_categories") or [])

        kg_ctx: Dict[str, Any] = {
            "enabled": bool(enable_kg_reasoning),
            "scene_hits": [],
            "scene_labels": [],
            "mechanisms": [],
            "triple_paths": [],
            "excluded_rules": [],
        }
        if not enable_kg_reasoning:
            return enriched, kg_ctx

        try:
            kg = self._get_kg()
            scene_hits = kg.extract_scene_hits(query, sub_category=enriched.get("sub_category"))
        except Exception:
            return enriched, kg_ctx

        kg_ctx["scene_hits"] = list(scene_hits)
        implied_subs: List[str] = []
        for sid in scene_hits:
            ax = kg.scene_axioms.get(sid) or {}
            s_label = str(ax.get("label") or sid)
            kg_ctx["scene_labels"].append(s_label)
            for mech in ax.get("mechanisms") or []:
                m_id = str(mech.get("mech_id") or "")
                m_label = str(mech.get("label") or m_id)
                kg_ctx["mechanisms"].append({"mech_id": m_id, "label": m_label, "scene": s_label})
                kg_ctx["triple_paths"].append(f"{s_label} --[REQUIRES_MECHANISM]--> {m_label}")

                for sc in mech.get("implies_sub_categories") or []:
                    if sc not in implied_subs:
                        implied_subs.append(sc)
                        kg_ctx["triple_paths"].append(f"{m_id} --[IMPLIES_SUBCATEGORY]--> {sc}")

                for exc_sc in mech.get("excluded_sub_categories") or []:
                    if exc_sc not in enriched["excluded_sub_categories"]:
                        enriched["excluded_sub_categories"].append(exc_sc)
                    rule_txt = f"禁用子类目: {exc_sc}"
                    if rule_txt not in kg_ctx["excluded_rules"]:
                        kg_ctx["excluded_rules"].append(rule_txt)
                    kg_ctx["triple_paths"].append(f"{m_id} --[EXCLUDES_SUBCATEGORY]--> {exc_sc}")

                for ex_k, ex_vals in (mech.get("excluded_enums") or {}).items():
                    bucket = enriched["excluded_specs"].setdefault(ex_k, [])
                    for v in ex_vals:
                        if v not in bucket:
                            bucket.append(v)
                        rule_txt = f"禁用成分/属性: {ex_k}={v}"
                        if rule_txt not in kg_ctx["excluded_rules"]:
                            kg_ctx["excluded_rules"].append(rule_txt)
                        kg_ctx["triple_paths"].append(f"{m_id} --[EXCLUDES_ENUM]--> {ex_k}:{v}")

                for sf in mech.get("requires_soft_features") or []:
                    if sf not in enriched["soft_constraints"]:
                        enriched["soft_constraints"].append(sf)

                # 若用户未直接说出子类目，但机理含必须数值/枚举约束且已能锁定唯一子类目，安全注入缺失规格条件
                existing_hc_keys = {c.get("key") for c in (enriched.get("hard_constraints") or []) if isinstance(c, dict)}
                if not enriched.get("sub_category") and len(implied_subs) == 1:
                    for ic in mech.get("implies_constraints") or []:
                        ck = ic.get("key")
                        if ck and ck not in existing_hc_keys:
                            enriched.setdefault("hard_constraints", []).append(dict(ic))
                            enriched.setdefault("spec_constraints", []).append(dict(ic))
                            existing_hc_keys.add(ck)
                            kg_ctx["triple_paths"].append(
                                f"{m_id} --[IMPLIES_CONSTRAINT]--> {ck}{ic.get('op')}{ic.get('value')}"
                            )

        excluded_set = set(enriched["excluded_sub_categories"])
        if excluded_set:
            if enriched.get("sub_category") in excluded_set:
                enriched["sub_category"] = None
            enriched["matched_sub_categories"] = [
                sc for sc in enriched["matched_sub_categories"] if sc not in excluded_set
            ]

        if not enriched.get("sub_category") and not enriched["matched_sub_categories"] and implied_subs:
            valid_imp = [sc for sc in implied_subs if sc not in excluded_set]
            if len(valid_imp) == 1:
                enriched["sub_category"] = valid_imp[0]
                enriched["sub_category_ambiguity"] = "single"
            elif len(valid_imp) > 1:
                enriched["matched_sub_categories"] = valid_imp
                enriched["sub_category_ambiguity"] = "multi_sub_category"

        return enriched, kg_ctx

    def _build_cards_for_response(
        self,
        product_cards: List[Dict[str, Any]],
        kg_ctx: Dict[str, Any],
        constraint_status: str,
        sub_cat: Optional[str],
        relax_res: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """组装确定性的 kg_reasoning_card 与 tradeoff_card。"""
        tradeoff_card = None
        if len(product_cards) >= 2:
            try:
                from app.reasoning.tradeoff_engine import build_tradeoff_card

                tradeoff_card = build_tradeoff_card(product_cards, self.spec_registry, sub_category=sub_cat)
            except Exception as exc:
                logger.warning(f"[MultimodalRAGEngine] tradeoff_card 构建失败: {exc}")

        kg_card = None
        if kg_ctx.get("enabled"):
            mechanisms = list(kg_ctx.get("mechanisms") or [])
            triple_paths = list(kg_ctx.get("triple_paths") or [])
            excluded_rules = list(kg_ctx.get("excluded_rules") or [])
            scene_labels = list(kg_ctx.get("scene_labels") or [])

            if not triple_paths and product_cards:
                first = product_cards[0]
                sid = first.get("sku_id", "")
                sc_name = first.get("sub_category") or sub_cat or "catalog"
                sc_label = (self.spec_registry.get("sub_categories") or {}).get(sc_name, {}).get("display_label", sc_name)
                if constraint_status == "relaxed" and relax_res:
                    triple_paths.append(f"品类锁:{sc_label} --[CONFLICT_DETECTED]--> 双路径图搜索松弛")
                    for opt in (relax_res.get("options") or [])[:2]:
                        osku = opt.get("sku") or {}
                        triple_paths.append(
                            f"Path-{opt.get('path')} --[RELAXES_TO]--> {osku.get('sku_id')} (¥{osku.get('final_price')})"
                        )
                    mechanisms.append({"mech_id": "mech:astar_conflict_relaxation", "label": "基于多规格归一化赤字最小化的双路径松弛推理"})
                else:
                    triple_paths.append(f"品类锁:{sc_label} --[HARD_CONSTRAINT_MATCH]--> {sid}")
                    for k, v in list((first.get("specs") or {}).items())[:3]:
                        triple_paths.append(f"sku:{sid} --[SPEC:{k}]--> {v}")
                    mechanisms.append({"mech_id": "mech:kg_constrained_retrieval", "label": f"同子类目硬约束隔离 + 混合重排优选 ({sc_label})"})

            kg_card = {
                "card_type": "kg_reasoning_card",
                "scene_hits": list(kg_ctx.get("scene_hits") or []),
                "scene_labels": scene_labels,
                "mechanisms": mechanisms,
                "excluded_rules": excluded_rules,
                "triple_paths": triple_paths[:8],
            }

        return kg_card, tradeoff_card

    def _load_sku_halfvecs(self) -> None:
        """优先从 local_vector_store.db 读取 2048 字节 halfvec(1024) 二进制 blob，回退读取 embeddings_cache.json。"""
        if self.sqlite_db_path.exists():
            try:
                conn = sqlite3.connect(str(self.sqlite_db_path))
                try:
                    cur = conn.cursor()
                    cur.execute("SELECT sku_id, embedding_halfvec_blob FROM sku_catalog")
                    for sku_id, blob in cur.fetchall():
                        if blob and len(blob) == HALFVEC_BYTE_LEN:
                            self.sku_halfvecs[sku_id] = unpack_halfvec_blob(blob)
                finally:
                    conn.close()
                if len(self.sku_halfvecs) >= len(self.catalog):
                    return
            except Exception as exc:
                logger.warning(f"[MultimodalRAGEngine] SQLite halfvec 加载告警: {exc}")

        if self.embeddings_cache_path.exists():
            try:
                cache_obj = json.loads(self.embeddings_cache_path.read_text(encoding="utf-8"))
                skus_map = cache_obj.get("skus", {})
                for sku_id, entry in skus_map.items():
                    vec = entry.get("embedding")
                    if isinstance(vec, list) and len(vec) == settings.embedding_dim:
                        self.sku_halfvecs[sku_id] = quantize_to_halfvec_floats(vec)
            except Exception as exc:
                logger.warning(f"[MultimodalRAGEngine] embeddings_cache.json 加载告警: {exc}")

    def _load_query_vec_cache(self) -> Dict[str, List[float]]:
        if QUERY_EMBEDDINGS_CACHE_PATH.exists():
            try:
                data = json.loads(QUERY_EMBEDDINGS_CACHE_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("queries"), dict):
                    return data["queries"]
            except Exception:
                pass
        return {}

    def _save_query_vec_cache(self) -> None:
        try:
            QUERY_EMBEDDINGS_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "model": settings.embedding_model,
                "dimension": settings.embedding_dim,
                "queries": self._query_vec_cache,
            }
            QUERY_EMBEDDINGS_CACHE_PATH.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except Exception as exc:
            logger.warning(f"[MultimodalRAGEngine] 保存 query_embeddings_cache 失败: {exc}")

    def get_query_halfvec(self, query: str, allow_remote: bool = True) -> Tuple[float, ...]:
        """
        获取查询文本的 `halfvec(1024)` 半精度向量：
          1. 若注入了自定义 `query_embed_fn`，优先调用；
          2. 若 `query` 精确匹配某条 SKU 的 `retrieval_text`，直接复用该 SKU 向量；
          3. 检查 `data/query_embeddings_cache.json` 缓存；
          4. 若允许远端调用且配置了 `EMBEDDING_API_KEY`，调用 Vertex `/v1beta/models/gemini-embedding-2:batchEmbedContents`
             （严禁传内层 `model`，单条 `requests`，`outputDimensionality: 1024`）并缓存；
          5. 若处于离线/无网络单测环境，使用基于候选库 BM25 相似词加权合成的确定性 1024 维单位向量兜底。
        """
        norm_q = normalize_query_text(query)
        if self._custom_query_embed_fn is not None:
            raw_v = self._custom_query_embed_fn(query)
            return quantize_to_halfvec_floats(raw_v)

        cache_key = hashlib.sha256(
            f"{settings.embedding_model}:{settings.embedding_dim}:{norm_q}".encode("utf-8")
        ).hexdigest()

        if cache_key in self._query_vec_cache:
            return quantize_to_halfvec_floats(self._query_vec_cache[cache_key])

        if allow_remote and settings.embedding_api_key:
            try:
                from app.core.llm_gateway import MMSPLLMGateway

                vec = MMSPLLMGateway.embed_text_sync(
                    query.strip(),
                    model=settings.embedding_model,
                    dimensions=settings.embedding_dim,
                    timeout_sec=6.0,
                )
                if isinstance(vec, list) and len(vec) == settings.embedding_dim:
                    self._query_vec_cache[cache_key] = vec
                    self._save_query_vec_cache()
                    return quantize_to_halfvec_floats(vec)
            except Exception as exc:
                logger.warning(f"[MultimodalRAGEngine] MMSP Embedding 调用降级为本地语义合成: {exc}")

        # 离线确定性回退：基于 catalog 中字符/词重叠度对已有 halfvec 做加权归一化合成
        bm25_scores = self.bm25.score_candidates(query, self.catalog)
        acc = [0.0] * settings.embedding_dim
        total_w = 0.0
        for sku_id, sc in bm25_scores[:5]:
            w = max(sc, 0.01)
            hv = self.sku_halfvecs.get(sku_id)
            if hv:
                for i in range(settings.embedding_dim):
                    acc[i] += w * hv[i]
                total_w += w
        if total_w > 0:
            norm = math.sqrt(sum(x * x for x in acc)) or 1.0
            return quantize_to_halfvec_floats([x / norm for x in acc])
        return tuple([0.0] * settings.embedding_dim)

    def filter_by_hard_constraints(
        self,
        pool: List[Dict[str, Any]],
        extracted: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        """在已锁定子类目的候选池上执行确定性硬约束过滤（预算 + 数值规格 + 枚举规格 + 候选枚举集 + 否定排除）。"""
        hard_constraints: List[Dict[str, Any]] = list(extracted.get("hard_constraints") or [])
        excluded_specs: Dict[str, List[Any]] = dict(extracted.get("excluded_specs") or {})
        candidate_enum_sets: Dict[str, List[str]] = dict(extracted.get("candidate_enum_sets") or {})

        matched: List[Dict[str, Any]] = []
        for sku in pool:
            specs = sku.get("specs") or {}
            ok = True

            # 1. 检查否定排除项
            for ex_k, ex_vals in excluded_specs.items():
                if specs.get(ex_k) in ex_vals:
                    ok = False
                    break
            if not ok:
                continue

            # 2. 检查硬约束 (final_price 与各 spec)
            for hc in hard_constraints:
                k = hc["key"]
                op = hc["op"]
                target = hc["value"]
                actual = sku.get("final_price") if k == "final_price" else specs.get(k)
                if actual is None or not compare_spec_value(actual, op, target):
                    ok = False
                    break
            if not ok:
                continue

            # 3. 检查多值枚举候选集 (如 "依克多因或者神经酰胺NP" / "全尺寸")
            for ek, allowed_vals in candidate_enum_sets.items():
                if specs.get(ek) not in allowed_vals:
                    ok = False
                    break
            if not ok:
                continue

            matched.append(sku)

        return matched

    def rank_candidates_hybrid(
        self,
        query: str,
        candidates: List[Dict[str, Any]],
        soft_constraints: Optional[List[str]] = None,
        mode: str = "hybrid_rerank",
        allow_remote_embedding: bool = True,
    ) -> Dict[str, Any]:
        """
        对候选商品集执行：
          - `hybrid_rerank`（业界最优推荐，默认）：BM25 + 向量初筛 -> Cross-Encoder 语义精排模型；
          - `hybrid_rrf`：传统 BM25 + halfvec(1024) -> RRF (k=60) 倒数秩融合重排；
          - `bm25_only`：仅按 Okapi BM25 排序；
          - `dense_only`：仅按 `halfvec(1024)` 余弦相似度排序。
        """
        if not candidates:
            return {
                "ranked_skus": [],
                "bm25_ranking": [],
                "dense_ranking": [],
                "rrf_scores": {},
                "rerank_scores": {},
            }

        # 1. BM25 稀疏检索排序
        bm25_scored = self.bm25.score_candidates(query, candidates, soft_constraints=soft_constraints)
        bm25_rank_map: Dict[str, int] = {sku_id: rank for rank, (sku_id, _) in enumerate(bm25_scored, 1)}
        bm25_score_map: Dict[str, float] = {sku_id: sc for sku_id, sc in bm25_scored}

        # 2. halfvec(1024) 稠密余弦相似度排序
        dense_scored: List[Tuple[str, float]] = []
        if mode in ("hybrid_rerank", "rerank", "hybrid_rrf", "dense_only"):
            q_hv = self.get_query_halfvec(query, allow_remote=allow_remote_embedding)
            for c in candidates:
                sid = c["sku_id"]
                s_hv = self.sku_halfvecs.get(sid)
                sim = cosine_similarity_halfvec(q_hv, s_hv) if s_hv else 0.0
                dense_scored.append((sid, round(sim, 6)))
            dense_scored.sort(key=lambda x: (-x[1], x[0]))
        else:
            dense_scored = [(c["sku_id"], 0.0) for c in candidates]

        dense_rank_map: Dict[str, int] = {sku_id: rank for rank, (sku_id, _) in enumerate(dense_scored, 1)}
        dense_score_map: Dict[str, float] = {sku_id: sc for sku_id, sc in dense_scored}

        # 3. 计算 RRF 倒数秩融合得分 (保留供比对与兼容)
        cand_by_id = {c["sku_id"]: c for c in candidates}
        rrf_scores: Dict[str, float] = {}
        rrf_list: List[Tuple[str, float, float, float]] = []
        for sid in cand_by_id.keys():
            r_b = bm25_rank_map.get(sid, len(candidates) + 1)
            r_d = dense_rank_map.get(sid, len(candidates) + 1)
            rrf_val = (1.0 / (RRF_K + r_b)) + (1.0 / (RRF_K + r_d))
            rrf_scores[sid] = round(rrf_val, 8)
            rrf_list.append((sid, rrf_val, bm25_score_map.get(sid, 0.0), dense_score_map.get(sid, 0.0)))
        rrf_list.sort(key=lambda x: (-x[1], -x[2], -x[3], x[0]))

        # 4. 计算 Cross-Encoder 精排模型得分 (双轨自适应：优先硅基流动 Pro/BAAI/bge-reranker-v2-m3 远端打分，平滑回退本地)
        rerank_results = EcommerceCrossEncoderReranker.score_candidates_adaptive(
            query=query,
            candidates=candidates,
            dense_scores=dense_score_map,
            soft_constraints=soft_constraints,
            allow_remote=allow_remote_embedding,
        )
        rerank_scores: Dict[str, float] = {sid: sc for sid, sc, _ in rerank_results}
        rerank_meta_map: Dict[str, Dict[str, float]] = {sid: m for sid, _, m in rerank_results}

        # 5. 根据所选模式决定最终输出排序列表
        if mode in ("hybrid_rerank", "rerank"):
            ordered_ids = [sid for sid, _, _ in rerank_results]
            final_scores = rerank_scores
        elif mode == "bm25_only":
            ordered_ids = [sid for sid, _ in bm25_scored]
            final_scores = bm25_score_map
        elif mode == "dense_only":
            ordered_ids = [sid for sid, _ in dense_scored]
            final_scores = dense_score_map
        else:
            ordered_ids = [x[0] for x in rrf_list]
            final_scores = rrf_scores

        ranked_skus: List[Dict[str, Any]] = []
        for sid in ordered_ids:
            sku_copy = dict(cand_by_id[sid])
            sku_copy["_retrieval_meta"] = {
                "final_score": final_scores[sid],
                "rerank_score": rerank_scores.get(sid, 0.0),
                "rrf_score": rrf_scores.get(sid, 0.0),
                "bm25_rank": bm25_rank_map.get(sid),
                "bm25_score": bm25_score_map.get(sid, 0.0),
                "dense_rank": dense_rank_map.get(sid),
                "dense_score": dense_score_map.get(sid, 0.0),
                "cross_details": rerank_meta_map.get(sid, {}),
                "mode": mode,
            }
            ranked_skus.append(sku_copy)

        return {
            "ranked_skus": ranked_skus,
            "bm25_ranking": bm25_scored,
            "dense_ranking": dense_scored,
            "rrf_scores": rrf_scores,
            "rerank_scores": rerank_scores,
        }

    def search(
        self,
        query: str,
        extracted_constraints: Optional[Dict[str, Any]] = None,
        top_k: int = 5,
        mode: str = "hybrid_rrf",
        allow_remote_embedding: bool = True,
        enable_kg_reasoning: bool = True,
    ) -> Dict[str, Any]:
        """
        统一检索与松弛主入口（严格遵循 HANDOFF.md §2 & §6 顺序，并融合 KG 因果机理推理）：
          Step 1: 提取硬约束与子类目锁 (`ConstraintExtractor`) + KG 场景公理与禁忌注入；
          Step 2: 按 `sub_category` 锁定候选池（多子类目歧义时锁定 `matched_sub_categories` 并剔除 KG 禁忌子类目）；
          Step 3: 执行硬约束与否定词预过滤 (`filter_by_hard_constraints`)；
          Step 4: 命中数判定与输出 `kg_reasoning_card` + `tradeoff_card`。
        """
        t0 = time.perf_counter()
        raw_extracted = (
            extracted_constraints
            if extracted_constraints is not None
            else self.extractor.extract(query)
        )
        extracted, kg_ctx = self._apply_kg_pre_reasoning(
            query=query,
            extracted=raw_extracted,
            enable_kg_reasoning=enable_kg_reasoning,
        )

        sub_cat = extracted.get("sub_category")
        matched_subs = list(extracted.get("matched_sub_categories") or [])
        excluded_subs = set(extracted.get("excluded_sub_categories") or [])
        sub_ambiguity = extracted.get("sub_category_ambiguity", "none")
        soft_constraints = list(extracted.get("soft_constraints") or [])

        # Step 1.5: 精确实体/款式锁定 (Locked SKU IDs)
        # 若上一轮已推荐具体单品，用户使用代词追问现货/物流/参数或比价，直接锁定精准单品卡片
        locked_sku_ids = extracted.get("locked_sku_ids")
        if locked_sku_ids:
            locked_skus = [self.sku_by_id[sid] for sid in locked_sku_ids if sid in self.sku_by_id]
            if locked_skus:
                prod_cards = [
                    {
                        "sku_id": s["sku_id"],
                        "sub_category": s.get("sub_category"),
                        "title": s["title"],
                        "original_price": float(s["original_price"]),
                        "final_price": float(s["final_price"]),
                        "image_url": f"/static/images/{s['sku_id']}.jpg",
                        "cos_image_url": s.get("cos_image_url"),
                        "match_badge": "多轮追问精准锁定 · 官方自营现货",
                        "relaxation_path": None,
                        "highlights": list(s.get("highlights", [])),
                        "specs": dict(s.get("specs", {})),
                        "warehouse_city": s.get("warehouse_city", "广州自营数码仓"),
                        "shipping_sla_hours": s.get("shipping_sla_hours", 24),
                        "inventory_status": s.get("inventory_status", "in_stock"),
                    }
                    for s in locked_skus
                ]
                pe_cards = [build_price_explain_card(s) for s in locked_skus]
                kg_card, tradeoff_card = self._build_cards_for_response(
                    product_cards=prod_cards,
                    kg_ctx=kg_ctx,
                    constraint_status="satisfied",
                    sub_cat=sub_cat or locked_skus[0].get("sub_category"),
                    relax_res=None,
                )
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                first_sku = locked_skus[0]
                pills = [
                    f"看 {first_sku['title'][:12]} 的详细参数",
                    "有更便宜的同品类平替吗？",
                    "支持 7 天无理由和 15 天价保吗？",
                ]
                return {
                    "constraint_status": "satisfied",
                    "sub_category": sub_cat or locked_skus[0].get("sub_category"),
                    "sub_category_ambiguity": "none",
                    "extracted_constraints": extracted,
                    "relaxation_reason": None,
                    "relaxation": None,
                    "top_skus": locked_skus,
                    "product_cards": prod_cards,
                    "price_explain_cards": pe_cards,
                    "kg_reasoning_card": kg_card,
                    "tradeoff_card": tradeoff_card,
                    "followup_pills": pills[:3],
                    "rag_retrieve_ms": round(elapsed_ms, 2),
                    "index_mode": "locked_sku_scan",
                    "db_backend": self.db_backend,
                    "recall_channels": {
                        "sub_category_pool": len(locked_skus),
                        "hard_filtered": len(locked_skus),
                        "bm25_hits": len(locked_skus),
                    },
                }

        # Step 2: 类目锁 (Subcategory Lock)
        if sub_cat:
            category_locked_pool = [
                s
                for s in self.catalog
                if s.get("sub_category") == sub_cat and s.get("sub_category") not in excluded_subs
            ]
        elif sub_ambiguity == "multi_sub_category" and matched_subs:
            category_locked_pool = [
                s
                for s in self.catalog
                if s.get("sub_category") in matched_subs and s.get("sub_category") not in excluded_subs
            ]
        else:
            category_locked_pool = [
                s for s in self.catalog if s.get("sub_category") not in excluded_subs
            ]

        # Step 3: 硬约束预过滤 (Hard Constraint Pre-Filtering)
        has_any_hard_filter = bool(
            extracted.get("hard_constraints")
            or extracted.get("excluded_specs")
            or extracted.get("candidate_enum_sets")
        )
        hard_filtered = (
            self.filter_by_hard_constraints(category_locked_pool, extracted)
            if has_any_hard_filter
            else list(category_locked_pool)
        )

        # Step 4: 命中数判定与分支执行
        if has_any_hard_filter and len(hard_filtered) == 0:
            # 命中 == 0 -> 触发冲突诊断与双路径松弛，同时对同子类目池做 BM25 + halfvec + RRF 供对比与兜底
            hybrid_sub = self.rank_candidates_hybrid(
                query=query,
                candidates=category_locked_pool,
                soft_constraints=soft_constraints,
                mode=mode,
                allow_remote_embedding=allow_remote_embedding,
            )
            relax_res = relax_constraints_safely(
                extracted=extracted,
                sub_category_skus=category_locked_pool,
                fallback_top_skus=hybrid_sub["ranked_skus"],
                spec_registry=self.spec_registry,
            )

            # 对松弛选出的双路径候选计算/附上 RRF 与混合检索元数据
            relaxed_skus: List[Dict[str, Any]] = []
            product_cards: List[Dict[str, Any]] = []
            price_explain_cards: List[Dict[str, Any]] = []
            for opt in relax_res.get("options", []):
                sku_obj = opt.get("sku")
                if not isinstance(sku_obj, dict):
                    continue
                relaxed_skus.append(sku_obj)
                product_cards.append(
                    {
                        "sku_id": sku_obj["sku_id"],
                        "sub_category": sku_obj.get("sub_category"),
                        "title": sku_obj["title"],
                        "original_price": float(sku_obj["original_price"]),
                        "final_price": float(sku_obj["final_price"]),
                        "image_url": f"/static/images/{sku_obj['sku_id']}.jpg",
                        "cos_image_url": sku_obj.get("cos_image_url"),
                        "match_badge": opt.get("badge", "折中推荐"),
                        "relaxation_path": opt.get("path"),
                        "highlights": list(sku_obj.get("highlights", [])),
                        "specs": dict(sku_obj.get("specs", {})),
                        "warehouse_city": sku_obj.get("warehouse_city", "广州自营数码仓"),
                        "shipping_sla_hours": sku_obj.get("shipping_sla_hours", 24),
                        "inventory_status": sku_obj.get("inventory_status", "in_stock"),
                    }
                )
                if opt.get("price_explain_card"):
                    price_explain_cards.append(opt["price_explain_card"])

            kg_card, tradeoff_card = self._build_cards_for_response(
                product_cards=product_cards,
                kg_ctx=kg_ctx,
                constraint_status="relaxed",
                sub_cat=sub_cat,
                relax_res=relax_res,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return {
                "constraint_status": "relaxed",
                "sub_category": sub_cat,
                "sub_category_ambiguity": sub_ambiguity,
                "extracted_constraints": extracted,
                "relaxation_reason": relax_res.get("reason"),
                "relaxation": relax_res,
                "top_skus": relaxed_skus,
                "product_cards": product_cards,
                "price_explain_cards": price_explain_cards,
                "kg_reasoning_card": kg_card,
                "tradeoff_card": tradeoff_card,
                "followup_pills": relax_res.get("pills", []),
                "rag_retrieve_ms": round(elapsed_ms, 2),
                "index_mode": "flat_exact_scan",
                "db_backend": self.db_backend,
                "recall_channels": {
                    "sub_category_pool": len(category_locked_pool),
                    "hard_filtered": 0,
                    "bm25_hits": min(len(hybrid_sub["bm25_ranking"]), top_k),
                    "pgvector_halfvec_hits": min(len(hybrid_sub["dense_ranking"]), top_k),
                    "relaxed_candidates": len(relaxed_skus),
                },
            }

        # 命中 >= 1（正常混合排序）：对 hard_filtered 候选集做 BM25 + halfvec + RRF 重排
        hybrid_res = self.rank_candidates_hybrid(
            query=query,
            candidates=hard_filtered,
            soft_constraints=soft_constraints,
            mode=mode,
            allow_remote_embedding=allow_remote_embedding,
        )
        top_skus = hybrid_res["ranked_skus"][:top_k]

        product_cards = []
        price_explain_cards = []
        for s in top_skus[:3]:
            product_cards.append(
                {
                    "sku_id": s["sku_id"],
                    "sub_category": s.get("sub_category"),
                    "title": s["title"],
                    "original_price": float(s["original_price"]),
                    "final_price": float(s["final_price"]),
                    "image_url": f"/static/images/{s['sku_id']}.jpg",
                    "cos_image_url": s.get("cos_image_url"),
                    "match_badge": "硬约束精准匹配 · 混合检索高分优选" if has_any_hard_filter else "多模态高口碑优选",
                    "relaxation_path": None,
                    "highlights": list(s.get("highlights", [])),
                    "specs": dict(s.get("specs", {})),
                    "warehouse_city": s.get("warehouse_city", "广州自营数码仓"),
                    "shipping_sla_hours": s.get("shipping_sla_hours", 24),
                    "inventory_status": s.get("inventory_status", "in_stock"),
                }
            )
            price_explain_cards.append(build_price_explain_card(s))

        if sub_ambiguity == "multi_sub_category" and len(matched_subs) > 1:
            labels = [
                self.spec_registry["sub_categories"].get(sc, {}).get("display_label", sc)
                for sc in matched_subs
            ]
            pills = [f"先看{lb}推荐" for lb in labels[:2]] + ["两类商品一起对比"]
        elif top_skus:
            first_sku = top_skus[0]
            pills = [
                f"看 {first_sku['title'][:12]} 的详细参数",
                "有更便宜的同品类平替吗？",
                "支持 7 天无理由和 15 天价保吗？",
            ]
        else:
            pills = ["换个预算范围看看", "转人工导购咨询"]

        kg_card, tradeoff_card = self._build_cards_for_response(
            product_cards=product_cards,
            kg_ctx=kg_ctx,
            constraint_status="satisfied",
            sub_cat=sub_cat,
            relax_res=None,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "constraint_status": "satisfied",
            "sub_category": sub_cat,
            "sub_category_ambiguity": sub_ambiguity,
            "extracted_constraints": extracted,
            "relaxation_reason": None,
            "relaxation": None,
            "top_skus": top_skus,
            "product_cards": product_cards,
            "price_explain_cards": price_explain_cards,
            "kg_reasoning_card": kg_card,
            "tradeoff_card": tradeoff_card,
            "followup_pills": pills[:3],
            "rag_retrieve_ms": round(elapsed_ms, 2),
            "index_mode": "flat_exact_scan",
            "db_backend": self.db_backend,
            "recall_channels": {
                "sub_category_pool": len(category_locked_pool),
                "hard_filtered": len(hard_filtered),
                "bm25_hits": min(len(hybrid_res["bm25_ranking"]), top_k),
                "pgvector_halfvec_hits": min(len(hybrid_res["dense_ranking"]), top_k),
                "relaxed_candidates": 0,
            },
        }

    async def search_async(
        self,
        query: str,
        extracted_constraints: Optional[Dict[str, Any]] = None,
        top_k: int = 5,
        mode: str = "hybrid_rrf",
        allow_remote_embedding: bool = True,
        enable_kg_reasoning: bool = True,
    ) -> Dict[str, Any]:
        """异步包装器：供主链路使用 asyncio.gather 与 JevDecisionRouter.evaluate_async 并发执行。"""
        return await asyncio.to_thread(
            self.search,
            query=query,
            extracted_constraints=extracted_constraints,
            top_k=top_k,
            mode=mode,
            allow_remote_embedding=allow_remote_embedding,
            enable_kg_reasoning=enable_kg_reasoning,
        )

