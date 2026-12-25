# -*- coding: utf-8 -*-
"""多模态混合检索与双路径约束松弛引擎 (app/services/multimodal_rag.py)"""

from __future__ import annotations

import asyncio, hashlib, json, logging, math, re, sqlite3, struct, time, urllib.request
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Set, Tuple

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]

from app.config import settings
from app.services.constraint_extractor import ConstraintExtractor, get_spec_registry, normalize_query_text

logger = logging.getLogger(__name__)
RRF_K = 60
HALFVEC_STRUCT_FMT = f"<{settings.embedding_dim}e"
HALFVEC_BYTE_LEN = settings.embedding_dim * 2
QUERY_EMBEDDINGS_CACHE_PATH = settings.embeddings_cache_path.parent / "query_embeddings_cache.json"

_ALNUM_SPEC_TOKEN_RE = re.compile(
    r"[a-z0-9]+(?:\.[0-9]+)?(?:\+{1,4}|w|mah|mm|ml|g/㎡|g|kg|db|h|寸|口|键|%)?|[\u4e00-\u9fff]+",
    re.IGNORECASE,
)
_CE_CLEAN_RE = re.compile(r"[^\w\.\-\+]+")
_CE_CJK_RE = re.compile(r"[\u4e00-\u9fa5]")
_FALLBACK_ENUM_ZH = {
    "bluetooth": "纯蓝牙连接", "wired": "有线单模", "clicky": "有声段落轴",
    "neckband_in_ear": "颈挂入耳式", "salicylic_acid": "水杨酸",
}


def _add_uniq(lst: List[Any], item: Any) -> None:
    if item not in lst:
        lst.append(item)


def _fmt_num(val: Any) -> str:
    try:
        return f"{float(val):.1f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return str(val)


# ==============================================================================
# 1. 基础算子与多规格归一化接近度得分
# ==============================================================================
def is_pure_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def compare_spec_value(actual: Any, op: str, target: Any) -> bool:
    if op in ("<=", ">=", ">", "<"):
        if not (is_pure_number(actual) and is_pure_number(target)):
            return False
        a, t = float(actual), float(target)
        return (a <= t + 1e-9) if op == "<=" else (a >= t - 1e-9) if op == ">=" else (a > t + 1e-9) if op == ">" else (a < t - 1e-9)
    if op == "==":
        return abs(float(actual) - float(target)) <= 1e-9 if (is_pure_number(actual) and is_pure_number(target)) else actual == target
    if op == "!=":
        return abs(float(actual) - float(target)) > 1e-9 if (is_pure_number(actual) and is_pure_number(target)) else actual != target
    if op == "in":
        return isinstance(target, (list, tuple, set, frozenset)) and actual in target
    raise ValueError(f"Unsupported operator: {op!r}")


def compute_numeric_closeness_score(
    sku: Dict[str, Any], spec_constraints: List[Dict[str, Any]], sub_cat_specs_meta: Dict[str, Any]
) -> float:
    if not isinstance(sku, dict) or not isinstance(sku.get("specs"), dict):
        raise ValueError("sku 必须包含有效的 specs 字典")
    if not spec_constraints:
        return 1.0
    specs, deficit_sum = sku["specs"], 0.0
    for c in spec_constraints:
        if not isinstance(c, dict):
            raise ValueError(f"非法的规格约束结构: {c!r}")
        key, op, raw_t = c.get("key"), c.get("op"), c.get("value")
        if key not in sub_cat_specs_meta:
            raise ValueError(f"未知的 spec_key: {key!r}")
        smeta = sub_cat_specs_meta[key]
        if not isinstance(smeta, dict):
            raise ValueError(f"损坏的 spec_meta: {key!r}")
        rng = smeta.get("range")
        if smeta.get("type") != "number" or not isinstance(rng, list) or len(rng) != 2 or not (is_pure_number(rng[0]) and is_pure_number(rng[1])):
            raise ValueError(f"compute_numeric_closeness_score 仅支持含有效 2 元 range 的数值型规格: {key!r}")
        if op not in ("<=", ">=", "==", ">", "<"):
            raise ValueError(f"不支持的比较算子: {op!r}")
        if not is_pure_number(raw_t):
            raise ValueError(f"目标值必须为有限数值: {key}={raw_t!r}")
        raw_a = specs.get(key)
        if not is_pure_number(raw_a):
            raise ValueError(f"SKU {sku.get('sku_id')} 的规格 {key}={raw_a!r} 不是有限数值")
        tv, av, span = float(raw_t), float(raw_a), float(rng[1]) - float(rng[0])
        if span <= 0 or not math.isfinite(span):
            raise ValueError(f"规格 {key} 的 range span 非法: {rng}")
        deficit = (
            max(0.0, tv - av) if op == ">=" else max(0.0, (tv + 1e-6) - av) if op == ">"
            else max(0.0, av - tv) if op == "<=" else max(0.0, av - (tv - 1e-6)) if op == "<" else abs(av - tv)
        )
        deficit_sum += deficit / span
    return 1.0 - deficit_sum / len(spec_constraints)


# ==============================================================================
# 2. 中文+专有名词混合分词与池级倒排 Okapi BM25 稀疏检索器
# ==============================================================================
def tokenize_for_bm25(text: str) -> List[str]:
    norm = normalize_query_text(text)
    tokens: List[str] = []
    append = tokens.append
    for chunk in _ALNUM_SPEC_TOKEN_RE.findall(norm):
        if "\u4e00" <= chunk[0] <= "\u9fff":
            n = len(chunk)
            for i in range(n):
                append(chunk[i])
                if i + 1 < n:
                    append(chunk[i : i + 2])
                if i + 2 < n:
                    append(chunk[i : i + 3])
        else:
            append(chunk)
    return tokens


_BM25_DOC_CACHE: Dict[int, Tuple[Dict[str, Any], Any, Tuple[Dict[str, int], int, str]]] = {}


def _get_bm25_doc(sku: Dict[str, Any]) -> Tuple[Dict[str, int], int, str]:
    oid = id(sku)
    c = _BM25_DOC_CACHE.get(oid)
    title = sku.get("title", "")
    if c is not None and c[0] is sku and c[1] == title:
        return c[2]
    hls = " ".join(str(x) for x in sku.get("highlights", ()))
    r_raw = str(sku.get("retrieval_text", ""))
    toks = tokenize_for_bm25(f"{title} {hls} {r_raw}")
    tf: Dict[str, int] = {}
    for t in toks:
        tf[t] = tf.get(t, 0) + 1
    entry = (tf, len(toks), normalize_query_text(r_raw))
    if len(_BM25_DOC_CACHE) >= 4096:
        _BM25_DOC_CACHE.clear()
    _BM25_DOC_CACHE[oid] = (sku, title, entry)
    return entry


class BM25Index:
    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        # pool_key (tuple of sku object ids) -> (sids, norm_r_texts, postings, k1_norm, idf_by_df)
        self._pool_cache: Dict[Tuple[int, ...], Tuple[List[str], List[str], Dict[str, List[Tuple[int, int]]], List[float], List[float]]] = {}

    def _get_pool_index(self, candidates: List[Dict[str, Any]]) -> Tuple[List[str], List[str], Dict[str, List[Tuple[int, int]]], List[float], List[float]]:
        pkey = tuple(id(c) for c in candidates)
        if (cached := self._pool_cache.get(pkey)) is not None:
            return cached
        docs = [_get_bm25_doc(c) for c in candidates]
        n = len(docs)
        avgdl = max(sum(d[1] for d in docs) / max(n, 1), 1.0)
        base, scale = self.k1 * (1.0 - self.b), self.k1 * self.b / avgdl
        k1_norm = [base + scale * d[1] for d in docs]
        postings: Dict[str, List[Tuple[int, int]]] = {}
        for idx, (tf_map, _, _) in enumerate(docs):
            for t, tf in tf_map.items():
                if (pl := postings.get(t)) is None:
                    postings[t] = [(idx, tf)]
                else:
                    pl.append((idx, tf))
        idf_by_df = [0.0] + [math.log(1.0 + (n - df + 0.5) / (df + 0.5)) for df in range(1, n + 1)]
        res = ([c["sku_id"] for c in candidates], [d[2] for d in docs], postings, k1_norm, idf_by_df)
        if len(self._pool_cache) >= 64:
            self._pool_cache.clear()
        self._pool_cache[pkey] = res
        return res

    def score_candidates(self, query: str, candidates: List[Dict[str, Any]], soft_constraints: Optional[List[str]] = None) -> List[Tuple[str, float]]:
        if not candidates:
            return []
        q_tokens = tokenize_for_bm25(query)
        norm_softs: List[str] = []
        if soft_constraints:
            for sc in soft_constraints:
                q_tokens.extend(tokenize_for_bm25(sc))
                norm_softs.append(normalize_query_text(sc))
        if not q_tokens:
            return [(c["sku_id"], 0.0) for c in candidates]

        q_counts, n_docs, k1p1 = Counter(q_tokens), len(candidates), self.k1 + 1.0
        scores = [0.0] * n_docs
        if n_docs >= 16:
            sids, norm_rs, postings, k1_norm, idf_by_df = self._get_pool_index(candidates)
            for qt, qf in q_counts.items():
                if (pl := postings.get(qt)) is None:
                    continue
                coeff = idf_by_df[len(pl)] * k1p1 * (1.0 + 0.1 * (qf - 1))
                for idx, tf in pl:
                    scores[idx] += coeff * tf / (tf + k1_norm[idx])
        else:
            docs = [_get_bm25_doc(c) for c in candidates]
            sids, norm_rs = [c["sku_id"] for c in candidates], [d[2] for d in docs]
            avgdl = max(sum(d[1] for d in docs) / max(n_docs, 1), 1.0)
            base, scale = self.k1 * (1.0 - self.b), self.k1 * self.b / avgdl
            k1_norm = [base + scale * d[1] for d in docs]
            for qt, qf in q_counts.items():
                hits = [(i, d[0][qt]) for i, d in enumerate(docs) if qt in d[0]]
                if not hits:
                    continue
                df = len(hits)
                coeff = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5)) * k1p1 * (1.0 + 0.1 * (qf - 1))
                for idx, tf in hits:
                    scores[idx] += coeff * tf / (tf + k1_norm[idx])

        if norm_softs:
            for idx, nr in enumerate(norm_rs):
                for ns in norm_softs:
                    if ns in nr:
                        scores[idx] += 0.5

        scored = [(sids[i], round(scores[i], 6)) for i in range(n_docs)]
        scored.sort(key=lambda x: (-x[1], x[0]))
        return scored


# ==============================================================================
# 3. IEEE 754 binary16 halfvec(1024) 与向量化余弦相似度
# ==============================================================================
def pack_halfvec_blob(vec: List[float]) -> bytes:
    return struct.pack(HALFVEC_STRUCT_FMT, *[float(x) for x in vec])


def unpack_halfvec_blob(blob: bytes) -> Tuple[float, ...]:
    if len(blob) != HALFVEC_BYTE_LEN:
        raise ValueError(f"Invalid halfvec(1024) blob size: expected {HALFVEC_BYTE_LEN}, got {len(blob)}")
    return struct.unpack(HALFVEC_STRUCT_FMT, blob)


def quantize_to_halfvec_floats(vec: List[float]) -> Tuple[float, ...]:
    return unpack_halfvec_blob(pack_halfvec_blob(vec))


_HV_UNIT_CACHE: Dict[int, Tuple[Tuple[float, ...], Optional[Any]]] = {}


def _to_unit_vec(v: Tuple[float, ...]) -> Optional[Any]:
    vid = id(v)
    if (c := _HV_UNIT_CACHE.get(vid)) is not None and c[0] is v:
        return c[1]
    if np is not None:
        arr = np.asarray(v, dtype=np.float64)
        norm = float(np.linalg.norm(arr))
        unit: Optional[Any] = None if norm <= 1e-12 else (arr / norm)
    else:
        norm = math.sqrt(math.sumprod(v, v))
        unit = None if norm <= 1e-12 else tuple(x / norm for x in v)
    if len(_HV_UNIT_CACHE) >= 1024:
        _HV_UNIT_CACHE.clear()
    _HV_UNIT_CACHE[vid] = (v, unit)
    return unit


def cosine_similarity_halfvec(v1: Tuple[float, ...], v2: Tuple[float, ...]) -> float:
    u1, u2 = _to_unit_vec(v1), _to_unit_vec(v2)
    if u1 is None or u2 is None:
        return 0.0
    return float(np.dot(u1, u2)) if np is not None else float(math.sumprod(u1, u2))


# ==============================================================================
# 4. 价格解释卡与双路径约束松弛诊断器
# ==============================================================================
def build_price_explain_card(sku: Dict[str, Any]) -> Dict[str, Any]:
    orig = float(sku.get("original_price", sku.get("final_price", 0.0)))
    final = float(sku.get("final_price", 0.0))
    disc = round(max(0.0, orig - final), 2)
    return {
        "card_type": "price_explain_card", "sku_id": sku.get("sku_id"), "title": sku.get("title"),
        "original_price": orig, "final_price": final, "direct_discount_amount": disc,
        "direct_discount_pct": round((disc / orig) * 100.0, 1) if orig > 0 else 0.0,
        "explanation": f"日常原价 ¥{orig:.1f}，当前官方直降立减 ¥{disc:.1f}，实付到手价 ¥{final:.1f}（无套路免凑单）" if disc > 0 else f"当前官方实付到手价 ¥{final:.1f}",
    }


def _format_spec_summary(sku: Dict[str, Any], spec_cs: List[Dict[str, Any]], specs_meta: Dict[str, Any]) -> str:
    specs, parts = sku.get("specs", {}), []
    for c in spec_cs:
        k, actual = c["key"], specs.get(c["key"])
        if actual is None:
            continue
        sm = specs_meta.get(k, {})
        if sm.get("type") == "number":
            parts.append(f"SPF{actual}" if k == "spf" else f"{actual}{sm.get('unit', '')}")
        elif sm.get("type") == "enum":
            parts.append(str(sm.get("display_labels", {}).get(actual, actual)))
    return " / ".join(parts) if parts else "标准规格"


def _filter_locked_pool(skus: Optional[List[Dict[str, Any]]], sub_cat: Optional[str], excluded_specs: Dict[str, List[Any]]) -> List[Dict[str, Any]]:
    excl = list(excluded_specs.items())
    return [
        s for s in (skus or ())
        if isinstance(s, dict) and isinstance(s.get("specs"), dict)
        and (not sub_cat or s.get("sub_category") == sub_cat)
        and (not excl or not any(s["specs"].get(ek) in ev for ek, ev in excl))
    ]


def relax_constraints_safely(
    extracted: Dict[str, Any], sub_category_skus: List[Dict[str, Any]],
    fallback_top_skus: List[Dict[str, Any]], spec_registry: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    registry = get_spec_registry(spec_registry)
    sub_cat = extracted.get("sub_category")
    max_price = float(extracted["max_price"]) if is_pure_number(extracted.get("max_price")) else None
    spec_cs: List[Dict[str, Any]] = list(extracted.get("spec_constraints") or ())
    enum_sets = list((extracted.get("candidate_enum_sets") or {}).items())
    sub_meta = (registry.get("sub_categories") or {}).get(sub_cat, {}) if sub_cat else {}
    specs_meta, sub_label = sub_meta.get("specs", {}), sub_meta.get("display_label", sub_cat or "商品")
    locked = _filter_locked_pool(sub_category_skus, sub_cat, dict(extracted.get("excluded_specs") or {}))

    if max_price is None or not spec_cs or not locked:
        opts = [{"path": "semantic_fallback", "type": "semantic_match", "sku": s, "sku_id": s.get("sku_id"), "badge": "同品类高口碑精选推荐", "price_explain_card": build_price_explain_card(s)} for s in (locked or (fallback_top_skus or []))[:2]]
        return {"status": "satisfied" if opts else "relaxed", "sub_category": sub_cat, "reason": None, "path_a": None, "path_b": None, "options": opts, "pills": ["查看商品详细参数", "有更便宜的平替款吗？", "看看同品类热销榜"]}

    num_cs = [c for c in spec_cs if specs_meta.get(c["key"], {}).get("type") == "number"]
    enum_cs = [c for c in spec_cs if specs_meta.get(c["key"], {}).get("type") == "enum"]
    n_num, n_enum = len(num_cs), len(enum_cs)
    pa_sku = pb_sku = best_a = best_b = pb_close = None

    for s in locked:
        sp = s["specs"]
        if not any(sp.get(c["key"]) is None or not compare_spec_value(sp.get(c["key"]), c["op"], c["value"]) for c in spec_cs) and (not enum_sets or not any(sp.get(ek) not in av for ek, av in enum_sets)):
            ak = (float(s["final_price"]), str(s.get("sku_id", "")))
            if best_a is None or ak < best_a:
                best_a, pa_sku = ak, s
        fp = s.get("final_price")
        if is_pure_number(fp) and float(fp) <= max_price + 1e-9:
            null_cnt = 0
            if n_num:
                nn = [c for c in num_cs if is_pure_number(sp.get(c["key"]))]
                null_cnt = n_num - len(nn)
                dsum = (1.0 - compute_numeric_closeness_score(s, nn, specs_meta)) * len(nn) if nn else 0.0
                nsc = 1.0 - (dsum + null_cnt * 0.65) / n_num
            else:
                nsc = 1.0
            esc = (sum(1 for c in enum_cs if compare_spec_value(sp.get(c["key"]), c["op"], c["value"])) / n_enum) if n_enum else 1.0
            rn, re_ = round(nsc, 9), round(esc, 9)
            bk = (-rn, -re_, null_cnt, float(fp), str(s.get("sku_id", "")))
            if best_b is None or bk < best_b:
                best_b, pb_sku, pb_close = bk, s, round(rn, 4)

    options, pills, pa_info, pb_info = [], [], None, None
    if pa_sku is not None:
        pd, sa = round(float(pa_sku["final_price"]) - max_price, 2), _format_spec_summary(pa_sku, spec_cs, specs_meta)
        pa_info = {"path": "A", "type": "relax_budget", "sku_id": pa_sku["sku_id"], "sku": pa_sku, "final_price": float(pa_sku["final_price"]), "budget_delta": pd, "spec_summary": sa, "badge": f"微调预算 +¥{pd:g} · 满足 {sa}", "price_explain_card": build_price_explain_card(pa_sku)}
        options.append(pa_info)
        pills.append(f"看 ¥{pa_sku['final_price']:g} 的 {sa} 款详情")
    if pb_sku is not None and (pa_sku is None or pb_sku["sku_id"] != pa_sku["sku_id"]):
        sb = _format_spec_summary(pb_sku, spec_cs, specs_meta)
        rdims = [c["key"] for c in spec_cs if pb_sku["specs"].get(c["key"]) is None or not compare_spec_value(pb_sku["specs"].get(c["key"]), c["op"], c["value"])]
        pb_info = {"path": "B", "type": "relax_spec", "sku_id": pb_sku["sku_id"], "sku": pb_sku, "final_price": float(pb_sku["final_price"]), "closeness_score": pb_close, "relaxed_dimensions": rdims, "spec_summary": sb, "badge": f"严守 ¥{max_price:g}内预算 · {sb} 折中方案", "price_explain_card": build_price_explain_card(pb_sku)}
        options.append(pb_info)
        pills.append(f"¥{pb_sku['final_price']:g} 的 {sb} 款能满足日常需求吗？")

    cdesc = " 且 ".join([f"预算 <=¥{max_price:g}"] + [f"{specs_meta.get(c['key'], {}).get('label', c['key'])} {c['op']} {c['value']}{specs_meta.get(c['key'], {}).get('unit', '')}" for c in spec_cs])
    if not options:
        fb = [{"path": "fallback", "type": "fallback", "sku_id": s.get("sku_id"), "sku": s, "badge": f"同品类({sub_label})热销替代", "price_explain_card": build_price_explain_card(s)} for s in (locked or (fallback_top_skus or []))[:2]]
        return {"status": "relaxed", "sub_category": sub_cat, "reason": f"当前在【{sub_label}】中暂未找到同时满足（{cdesc}）的商品，为您推荐相近款式：", "path_a": None, "path_b": None, "options": fb, "pills": ["放宽预算重新筛选", "调整规格要求看看", "转人工导购咨询"]}
    pills.append(f"还有其他{sub_label}推荐吗？")
    if pa_info and pb_info:
        reason = f"在【{sub_label}】下未找到同时满足（{cdesc}）的商品，已为您诊断生成『路径A：保规格微调预算』与『路径B：保预算微调规格』两条最优方案："
    elif pa_info:
        reason = f"在【{sub_label}】下未找到同时满足（{cdesc}）的商品，当前目录下暂无预算内折中款，已为您筛选『路径A：保规格微调预算』方案："
    else:
        reason = f"在【{sub_label}】下未找到同时满足（{cdesc}）的商品，当前目录下暂无满足全部极限规格的商品，已为您筛选『路径B：保预算微调规格』方案："
    return {"status": "relaxed", "sub_category": sub_cat, "reason": reason, "path_a": pa_info, "path_b": pb_info, "options": options, "pills": pills[:3]}


# ==============================================================================
# 5. Cross-Encoder 精排重排器（池级倒排权重表 + 合并子串预筛）
# ==============================================================================
_CE_FEAT_CACHE: Dict[int, Tuple[Dict[str, Any], Any, Tuple[FrozenSet[str], FrozenSet[str], FrozenSet[str], FrozenSet[str], str, str, str, str]]] = {}
_CE_POOL_CACHE: Dict[Tuple[int, ...], Tuple[List[str], Dict[str, List[Tuple[int, float]]], List[Tuple[str, str, str, str]]]] = {}


class EcommerceCrossEncoderReranker:
    STOPWORDS: Set[str] = {
        "帮我", "找个", "找一款", "推荐", "有什么", "我想买", "需要", "有没有",
        "可以", "一下", "一个", "这款", "那个", "的", "了", "和", "与", "及", "在", "为", "从", "对", "把", "是", "要",
    }

    @classmethod
    def tokenize_clean(cls, text: str) -> List[str]:
        tokens = [t for t in _CE_CLEAN_RE.sub(" ", (text or "").lower()).split() if t and t not in cls.STOPWORDS]
        expanded = list(tokens)
        for t in tokens:
            if len(t) >= 4 and _CE_CJK_RE.search(t):
                expanded.extend(t[i : i + 2] for i in range(len(t) - 1))
        return expanded

    @classmethod
    def _get_feat(cls, cand: Dict[str, Any]) -> Tuple[FrozenSet[str], FrozenSet[str], FrozenSet[str], FrozenSet[str], str, str, str, str]:
        cid, title = id(cand), cand.get("title", "")
        if (c := _CE_FEAT_CACHE.get(cid)) is not None and c[0] is cand and c[1] == title:
            return c[2]
        hl_s = " ".join(cand.get("highlights", ()))
        sp_s = " ".join(f"{k} {v}" for k, v in cand.get("specs", {}).items())
        tl, hl, sl = title.lower(), hl_s.lower(), sp_s.lower()
        feat = (
            frozenset(cls.tokenize_clean(title)), frozenset(cls.tokenize_clean(sp_s)),
            frozenset(cls.tokenize_clean(hl_s)), frozenset(cls.tokenize_clean(f"{cand.get('brand', '')} {cand.get('category_name', '')}")),
            tl, hl, sl, f"{tl}\x00{hl}\x00{sl}",
        )
        if len(_CE_FEAT_CACHE) >= 4096:
            _CE_FEAT_CACHE.clear()
        _CE_FEAT_CACHE[cid] = (cand, title, feat)
        return feat

    @classmethod
    def _get_pool_index(cls, candidates: List[Dict[str, Any]]) -> Tuple[List[str], Dict[str, List[Tuple[int, float]]], List[Tuple[str, str, str, str]]]:
        pkey = tuple(id(c) for c in candidates)
        if (cached := _CE_POOL_CACHE.get(pkey)) is not None:
            return cached
        sids, postings, texts = [], {}, []
        for idx, cand in enumerate(candidates):
            sids.append(cand.get("sku_id", ""))
            tt, st, ht, bct, tl, hl, sl, comb = cls._get_feat(cand)
            texts.append((tl, hl, sl, comb))
            acc: Dict[str, float] = {}
            for tok in tt:
                acc[tok] = acc.get(tok, 0.0) + 0.35
            for tok in st:
                acc[tok] = acc.get(tok, 0.0) + 0.30
            for tok in ht:
                acc[tok] = acc.get(tok, 0.0) + 0.20
            for tok in bct:
                acc[tok] = acc.get(tok, 0.0) + 0.15
            for tok, w in acc.items():
                if (pl := postings.get(tok)) is None:
                    postings[tok] = [(idx, w)]
                else:
                    pl.append((idx, w))
        res = (sids, postings, texts)
        if len(_CE_POOL_CACHE) >= 64:
            _CE_POOL_CACHE.clear()
        _CE_POOL_CACHE[pkey] = res
        return res

    @classmethod
    def score_candidates(
        cls, query: str, candidates: List[Dict[str, Any]],
        dense_scores: Optional[Dict[str, float]] = None, soft_constraints: Optional[List[str]] = None,
    ) -> List[Tuple[str, float, Dict[str, float]]]:
        if not candidates:
            return []
        q_tokens = frozenset(cls.tokenize_clean(query))
        inv_q = (1.0 / len(q_tokens)) if q_tokens else 0.0
        q_ge2 = [t for t in q_tokens if len(t) >= 2]
        dense_map = dense_scores or {}
        soft_lows = [s.lower() for s in set(soft_constraints or ())]
        soft_step = (0.15 / len(soft_lows)) if soft_lows else 0.0
        n = len(candidates)

        if n >= 16:
            sids, postings, texts = cls._get_pool_index(candidates)
            if inv_q:
                cross_arr = [0.0] * n
                for qt in q_tokens:
                    if (pl := postings.get(qt)) is not None:
                        for idx, w in pl:
                            cross_arr[idx] += w
                cross_arr = [x * inv_q for x in cross_arr]
            else:
                cross_arr = [0.5] * n
        else:
            sids, texts, cross_arr = [], [], []
            for cand in candidates:
                sids.append(cand.get("sku_id", ""))
                tt, st, ht, bct, tl, hl, sl, comb = cls._get_feat(cand)
                texts.append((tl, hl, sl, comb))
                cross_arr.append((0.35 * len(q_tokens & tt) + 0.30 * len(q_tokens & st) + 0.20 * len(q_tokens & ht) + 0.15 * len(q_tokens & bct)) * inv_q if inv_q else 0.5)

        scored: List[Tuple[str, float, Dict[str, float]]] = []
        for idx in range(n):
            sid, cross, (tl, hl, sl, comb) = sids[idx], cross_arr[idx], texts[idx]
            ehits = 0
            if q_ge2:
                for tok in q_ge2:
                    if tok in comb:
                        if tok in tl:
                            ehits += 1
                        if tok in hl:
                            ehits += 1
                        if tok in sl:
                            ehits += 1
                        if ehits >= 5:
                            break
            exact_b = min(ehits * 0.05, 0.25)
            soft_b = sum(soft_step for sc_l in soft_lows if sc_l in comb) if soft_lows else 0.0
            d_sc = max(0.0, min(1.0, dense_map.get(sid, 0.0)))
            raw = 0.45 * cross + 0.30 * d_sc + 0.15 * exact_b + 0.10 * soft_b
            scored.append((sid, round(min(0.999999, max(0.000001, raw)), 6), {"cross_score": round(cross, 4), "dense_score": round(d_sc, 4), "exact_boost": round(exact_b, 4), "soft_boost": round(soft_b, 4)}))
        scored.sort(key=lambda x: (-x[1], -x[2]["dense_score"], x[0]))
        return scored

    @classmethod
    def score_candidates_remote(cls, query: str, candidates: List[Dict[str, Any]], timeout_sec: Optional[float] = None) -> Optional[List[Tuple[str, float, Dict[str, Any]]]]:
        api_key, api_url, model = settings.rerank_api_key, settings.rerank_api_url, settings.rerank_model
        if not (settings.rerank_enabled and api_key and api_url and model and candidates):
            return None
        docs = [f"{c.get('title', '')} | 品牌: {c.get('brand', '')} | 类目: {c.get('category_name', '')} | 规格: {' '.join(f'{k}:{v}' for k, v in c.get('specs', {}).items())} | 卖点: {' '.join(c.get('highlights', []))}".strip() for c in candidates]
        try:
            req = urllib.request.Request(api_url, data=json.dumps({"model": model, "query": query, "documents": docs, "top_n": len(candidates)}).encode("utf-8"), headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=timeout_sec or settings.rerank_timeout_sec) as resp:
                smap = {r["index"]: float(r.get("relevance_score", 0.0)) for r in (json.loads(resp.read().decode("utf-8")).get("results") or ()) if "index" in r}
                out = [(c.get("sku_id", ""), round(smap.get(i, 0.0), 6), {"provider": settings.rerank_provider, "model": model, "raw_score": smap.get(i, 0.0)}) for i, c in enumerate(candidates)]
                out.sort(key=lambda x: (-x[1], x[0]))
                return out
        except Exception as exc:
            logger.warning("[EcommerceCrossEncoderReranker] 远端 Rerank API 调用失败，自动平滑降级至本地 Cross-Encoder: %s", exc)
            return None

    @classmethod
    def score_candidates_adaptive(cls, query: str, candidates: List[Dict[str, Any]], dense_scores: Optional[Dict[str, float]] = None, soft_constraints: Optional[List[str]] = None, allow_remote: bool = True) -> List[Tuple[str, float, Dict[str, Any]]]:
        if allow_remote and (remote := cls.score_candidates_remote(query, candidates)):
            return remote
        return cls.score_candidates(query=query, candidates=candidates, dense_scores=dense_scores, soft_constraints=soft_constraints)


# ==============================================================================
# 6. 多模态混合检索主引擎 (MultimodalRAGEngine)
# ==============================================================================
class MultimodalRAGEngine:
    def __init__(
        self, catalog: Optional[List[Dict[str, Any]]] = None, spec_registry: Optional[Dict[str, Any]] = None,
        sqlite_db_path: Optional[Path] = None, embeddings_cache_path: Optional[Path] = None,
        query_embed_fn: Optional[Callable[[str], List[float]]] = None,
    ) -> None:
        self.spec_registry = get_spec_registry(spec_registry)
        self.extractor = ConstraintExtractor(spec_registry=self.spec_registry)
        self.sqlite_db_path = sqlite_db_path or settings.sqlite_db_path
        self.embeddings_cache_path = embeddings_cache_path or settings.embeddings_cache_path
        self._custom_query_embed_fn = query_embed_fn
        self.catalog = catalog if catalog is not None else json.loads(settings.catalog_path.read_text(encoding="utf-8"))
        self.sku_by_id = {s["sku_id"]: s for s in self.catalog}
        self._skus_by_sub: Dict[str, List[Dict[str, Any]]] = {}
        for s in self.catalog:
            self._skus_by_sub.setdefault(s.get("sub_category", ""), []).append(s)
        self.bm25 = BM25Index(k1=1.5, b=0.75)
        self.sku_halfvecs: Dict[str, Tuple[float, ...]] = {}
        self.db_backend = "sqlite_halfvec_mirror"
        self._vec_ids: List[str] = []
        self._vec_idx: Dict[str, int] = {}
        self._vec_matrix: Optional[Any] = None
        self._unit_matrix: Optional[Any] = None
        self._unit_vecs: Dict[str, Optional[Any]] = {}
        self._catalog_aligned: bool = False
        self._load_sku_halfvecs()
        self._query_vec_cache = self._load_query_vec_cache()
        self._query_hv_mem: Dict[str, Tuple[float, ...]] = {}
        self._spec_zh_cache: Dict[Tuple[Tuple[Optional[str], ...], str, str], Tuple[str, str, str]] = {}
        self._domain_kg = self._kg_space = self._astar_kernel = self._supply_gate = None

    def _get_kg(self) -> Any:
        if self._domain_kg is None:
            from app.reasoning.domain_kg import get_domain_kg
            self._domain_kg = get_domain_kg()
        return self._domain_kg

    def _get_astar_kernel(self) -> Tuple[Any, Any]:
        if self._astar_kernel is None:
            from app.reasoning.kg_search_engine import AStarSearchKernel, HeuristicConfig, KGSearchSpace
            self._kg_space = KGSearchSpace(self._get_kg())
            self._astar_kernel = AStarSearchKernel(self._kg_space, HeuristicConfig.conservative_admissible(), max_expansions=450)
        return self._kg_space, self._astar_kernel

    def _get_supply_gate(self) -> Any:
        if self._supply_gate is None:
            from app.services.supply_gate import CatalogSupplyGate
            self._supply_gate = CatalogSupplyGate(spec_registry=self.spec_registry, kg=self._get_kg(), catalog=self.catalog)
        return self._supply_gate

    @staticmethod
    def _fmt_price_str(val: Any) -> str:
        return _fmt_num(val)

    def _get_sub_label(self, sub_cat: Optional[str]) -> str:
        return (self.spec_registry.get("sub_categories") or {}).get(sub_cat, {}).get("display_label", sub_cat) if sub_cat else "精选好物"

    def _translate_spec_value_zh(self, hints: List[Optional[str]], spec_key: str, raw_val: Any) -> Tuple[str, str, str]:
        s_raw = str(raw_val)
        ck = (tuple(hints), spec_key, s_raw)
        if ck in self._spec_zh_cache:
            return self._spec_zh_cache[ck]
        subs = self.spec_registry.get("sub_categories") or {}
        res = (spec_key, s_raw, "")
        for sc in ([s for s in hints if s and s in subs] or list(subs)):
            sdef = (subs.get(sc, {}).get("specs") or {}).get(spec_key)
            if not sdef:
                continue
            lbl, unit = str(sdef.get("label") or spec_key), str(sdef.get("unit") or "")
            if sdef.get("type") == "enum":
                dl = sdef.get("display_labels") or {}
                vzh = str(dl[s_raw]) if s_raw in dl else (_FALLBACK_ENUM_ZH.get(s_raw) or next((str(a[s_raw]) for m in subs.values() for a in [((m.get("specs") or {}).get(spec_key) or {}).get("display_labels") or {}] if s_raw in a), s_raw))
            else:
                vzh = f"{_fmt_num(raw_val)}{unit}"
            res = (lbl, vzh, unit)
            break
        self._spec_zh_cache[ck] = res
        return res

    def _format_constraint_zh(self, hints: List[Optional[str]], key: str, op: str, val: Any) -> str:
        if key == "final_price":
            return f"预算 ≤ ¥{_fmt_num(val)}"
        lbl, vzh, _ = self._translate_spec_value_zh(hints, key, val)
        return {"==": f"{lbl}为 {vzh}", ">": f"具备{lbl}（> {vzh}）", ">=": f"{lbl} ≥ {vzh}", "<=": f"{lbl} ≤ {vzh}", "<": f"{lbl} < {vzh}"}.get(op, f"{lbl} {op} {vzh}")

    def _apply_kg_pre_reasoning(self, query: str, extracted: Dict[str, Any], enable_kg: bool) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        en = {
            **extracted,
            "hard_constraints": [dict(c) for c in (extracted.get("hard_constraints") or ()) if isinstance(c, dict)],
            "spec_constraints": [dict(c) for c in (extracted.get("spec_constraints") or ()) if isinstance(c, dict)],
            "excluded_sub_categories": list(extracted.get("excluded_sub_categories") or ()),
            "excluded_specs": {k: list(v) for k, v in (extracted.get("excluded_specs") or {}).items()},
            "candidate_enum_sets": {k: list(v) for k, v in (extracted.get("candidate_enum_sets") or {}).items()},
            "soft_constraints": list(extracted.get("soft_constraints") or ()),
            "matched_sub_categories": list(extracted.get("matched_sub_categories") or ()),
        }
        ctx: Dict[str, Any] = {"enabled": bool(enable_kg), "scene_hits": [], "scene_labels": [], "mechanisms": [], "triple_paths": [], "excluded_rules": [], "excluded_items_zh": [], "derived_requirements_zh": []}
        if not enable_kg:
            return en, ctx
        try:
            kg = self._get_kg()
            scene_hits = kg.extract_scene_hits(query, sub_category=en.get("sub_category"), matched_sub_categories=en["matched_sub_categories"] or None)
        except Exception:
            return en, ctx

        ctx["scene_hits"] = list(scene_hits)
        implied, active_sub, hc_keys = [], en.get("sub_category"), {c.get("key") for c in en["hard_constraints"]}
        for sid in scene_hits:
            ax = kg.scene_axioms.get(sid) or {}
            slbl = str(ax.get("label") or sid)
            ctx["scene_labels"].append(slbl)
            for mech in ax.get("mechanisms") or ():
                mid, mlbl = str(mech.get("mech_id") or ""), str(mech.get("label") or mech.get("mech_id") or "")
                ctx["mechanisms"].append({"mech_id": mid, "label": mlbl, "scene": slbl})
                ctx["triple_paths"].append(f"{slbl} --[REQUIRES_MECHANISM]--> {mlbl}")
                msubs = list(mech.get("implies_sub_categories") or ())
                for sc in msubs:
                    if sc not in implied:
                        implied.append(sc)
                        ctx["triple_paths"].append(f"{mid} --[IMPLIES_SUBCATEGORY]--> {sc}")
                hints: List[Optional[str]] = [active_sub] + msubs
                for exc in mech.get("excluded_sub_categories") or ():
                    _add_uniq(en["excluded_sub_categories"], exc)
                    _add_uniq(ctx["excluded_rules"], f"禁用子类目: {exc}")
                    _add_uniq(ctx["excluded_items_zh"], f"已避开品类：{self._get_sub_label(exc)}")
                    ctx["triple_paths"].append(f"{mid} --[EXCLUDES_SUBCATEGORY]--> {exc}")
                for ek, evs in (mech.get("excluded_enums") or {}).items():
                    bkt = en["excluded_specs"].setdefault(ek, [])
                    for v in evs:
                        _add_uniq(bkt, v)
                        _add_uniq(ctx["excluded_rules"], f"禁用成分/属性: {ek}={v}")
                        lbl, vzh, _ = self._translate_spec_value_zh(hints, ek, v)
                        _add_uniq(ctx["excluded_items_zh"], f"已避开 {lbl}：{vzh}")
                        ctx["triple_paths"].append(f"{mid} --[EXCLUDES_ENUM]--> {ek}:{v}")
                for sf in mech.get("requires_soft_features") or ():
                    _add_uniq(en["soft_constraints"], sf)
                if (active_sub and (not msubs or active_sub in msubs)) or (not active_sub and len(implied) == 1):
                    for ic in mech.get("implies_constraints") or ():
                        ck, cv = ic.get("key"), ic.get("value")
                        if not ck or ck in hc_keys or cv in (en["excluded_specs"].get(ck) or ()):
                            continue
                        en["hard_constraints"].append(dict(ic))
                        en["spec_constraints"].append(dict(ic))
                        hc_keys.add(ck)
                        _add_uniq(ctx["derived_requirements_zh"], self._format_constraint_zh(hints, ck, ic.get("op", "=="), cv))
                        ctx["triple_paths"].append(f"{mid} --[IMPLIES_CONSTRAINT]--> {ck}{ic.get('op')}{cv}")
                    for ek, allowed in (mech.get("implies_enum_sets") or {}).items():
                        if ek in hc_keys:
                            continue
                        valid = [v for v in allowed if v not in set(en["excluded_specs"].get(ek) or ())]
                        if not valid:
                            continue
                        cur = en["candidate_enum_sets"].get(ek)
                        if cur:
                            if inter := [v for v in cur if v in valid]:
                                en["candidate_enum_sets"][ek] = inter
                        else:
                            en["candidate_enum_sets"][ek] = valid
                        vzh_s = " / ".join(self._translate_spec_value_zh(hints, ek, v)[1] for v in valid)
                        _add_uniq(ctx["derived_requirements_zh"], f"{self._translate_spec_value_zh(hints, ek, valid[0])[0]}限定：{vzh_s}")
                        ctx["triple_paths"].append(f"{mid} --[IMPLIES_ENUM_SET]--> {ek} in {valid}")

        excl_set = set(en["excluded_sub_categories"])
        if excl_set:
            if en.get("sub_category") in excl_set:
                en["sub_category"] = None
            en["matched_sub_categories"] = [sc for sc in en["matched_sub_categories"] if sc not in excl_set]
        if not en.get("sub_category") and not en["matched_sub_categories"] and implied:
            v_imp = [sc for sc in implied if sc not in excl_set]
            if len(v_imp) == 1:
                en["sub_category"], en["sub_category_ambiguity"] = v_imp[0], "single"
            elif len(v_imp) > 1:
                en["matched_sub_categories"], en["sub_category_ambiguity"] = v_imp, "multi_sub_category"
        return en, ctx

    def _solve_astar_relaxation(self, query: str, ext: Dict[str, Any], pool: List[Dict[str, Any]], kg_ctx: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not pool:
            return None
        try:
            from app.reasoning.kg_search_engine import build_search_problem_from_case
            kg, (_, kernel), sub_cat = self._get_kg(), self._get_astar_kernel(), ext.get("sub_category")
            prob = build_search_problem_from_case({
                "id": "ONLINE-RELAX", "task_type": "relaxation", "query": query, "hops": 3,
                "initial_input": {
                    "sub_category": sub_cat, "candidate_sub_categories": list(ext.get("matched_sub_categories") or ([sub_cat] if sub_cat else [])),
                    "excluded_sub_categories": list(ext.get("excluded_sub_categories") or ()), "scenes": list(kg_ctx.get("scene_hits") or ()),
                    "auto_extract_scenes": False, "hard_constraints": list(ext.get("hard_constraints") or ()), "max_price": ext.get("max_price"),
                    "candidate_enum_sets": dict(ext.get("candidate_enum_sets") or {}), "excluded_specs": dict(ext.get("excluded_specs") or {}),
                    "soft_features": list(ext.get("soft_constraints") or ()), "require_soft_strict": False, "strict_null": True,
                },
            }, kg)
            ares = kernel.solve(prob)
            ic, ip, excl = prob.initial_state.initial_constraints_dict(), prob.initial_state.initial_max_price, list((ext.get("excluded_specs") or {}).items())
            scored = sorted(((kg.compute_sku_total_deficit(s, ic, ip), float(s.get("final_price", 0.0)), str(s.get("sku_id", "")), s) for s in pool if not any((s.get("specs") or {}).get(ek) in ev for ek, ev in excl)), key=lambda it: (it[0], it[1], it[2]))
            ordered, seen = [], set()
            if ares.solved and ares.answer in self.sku_by_id:
                ordered.append(self.sku_by_id[ares.answer])
                seen.add(ares.answer)
            for _, _, sid, s in scored:
                if sid not in seen:
                    ordered.append(s)
                    seen.add(sid)
                if len(ordered) >= 3:
                    break
            acts = ares.path_actions or []
            return {
                "solved": bool(ares.solved), "answer": ares.answer, "ordered_skus": ordered,
                "expanded_nodes": int(ares.metrics.expanded_nodes), "solution_steps": int(ares.metrics.solution_steps),
                "latency_ms": round(float(ares.metrics.latency_ms), 2), "path_actions": [a.description for a in acts],
                "triple_paths": [f"{a.kg_triple[0]} --[{a.kg_triple[1]}]--> {a.kg_triple[2]}" for a in acts if a.kg_triple],
            }
        except Exception as exc:
            logger.warning(f"[MultimodalRAGEngine] A* 启发式松弛降级: {exc}")
            return None

    def _build_cards_for_response(
        self, cards: List[Dict[str, Any]], kg_ctx: Dict[str, Any], status: str, sub_cat: Optional[str],
        extracted: Optional[Dict[str, Any]] = None, relax_res: Optional[Dict[str, Any]] = None,
        recall_stats: Optional[Dict[str, int]] = None, astar_meta: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        tcard = None
        if len(cards) >= 2:
            try:
                from app.reasoning.tradeoff_engine import build_tradeoff_card
                tcard = build_tradeoff_card(cards, self.spec_registry, sub_category=sub_cat)
            except Exception as exc:
                logger.warning(f"[MultimodalRAGEngine] tradeoff_card 构建失败: {exc}")
        if not kg_ctx.get("enabled"):
            return None, tcard

        mechs, tpaths = list(kg_ctx.get("mechanisms") or ()), list(kg_ctx.get("triple_paths") or ())
        excl_r, excl_zh = list(kg_ctx.get("excluded_rules") or ()), list(kg_ctx.get("excluded_items_zh") or ())
        der_zh, slbls = list(kg_ctx.get("derived_requirements_zh") or ()), list(kg_ctx.get("scene_labels") or ())
        ext, stats = extracted or {}, recall_stats or {}
        eff_sub, msubs = sub_cat or (cards[0].get("sub_category") if cards else None), list(ext.get("matched_sub_categories") or ())
        sc_lbl = " / ".join(self._get_sub_label(s) for s in msubs[:2]) if (not sub_cat and len(msubs) > 1) else self._get_sub_label(eff_sub)
        for ek, evs in (ext.get("excluded_specs") or {}).items():
            for v in evs or ():
                lbl, vzh, _ = self._translate_spec_value_zh([eff_sub], ek, v)
                _add_uniq(excl_zh, f"已避开 {lbl}：{vzh}")

        tags = ([f"品类：{sc_lbl}"] if eff_sub else ([f"跨品类：{' / '.join(self._get_sub_label(s) for s in msubs[:2])}"] if msubs else []))
        if ext.get("max_price") is not None:
            tags.append(f"预算 ≤ ¥{_fmt_num(ext['max_price'])}")
        for sc in (ext.get("spec_constraints") or ())[:3]:
            _add_uniq(tags, self._format_constraint_zh([eff_sub], sc.get("key", ""), sc.get("op", "=="), sc.get("value")))

        has_sc, is_rel, use_a = bool(slbls), status == "relaxed", bool(astar_meta)
        mode, kname = (("astar_relaxation", "A* 图谱步进求解") if (is_rel and use_a) else ("dual_relaxation", "双路径取舍求解") if is_rel else ("scene_causal", "场景因果推理") if has_sc else ("exact_match", "条件直筛 + 混合优选"))
        if not tpaths and cards:
            f0, sid = cards[0], cards[0].get("sku_id", "")
            if is_rel and relax_res:
                tpaths += [f"品类锁:{sc_lbl} --[CONFLICT_DETECTED]--> 双路径图搜索松弛"] + [f"Path-{o.get('path')} --[RELAXES_TO]--> {(o.get('sku') or {}).get('sku_id')} (¥{(o.get('sku') or {}).get('final_price')})" for o in (relax_res.get("options") or ())[:2]]
                mechs.append({"mech_id": "mech:astar_conflict_relaxation", "label": "基于多规格归一化赤字最小化的双路径松弛推理"})
            else:
                tpaths += [f"品类锁:{sc_lbl} --[HARD_CONSTRAINT_MATCH]--> {sid}"] + [f"sku:{sid} --[SPEC:{k}]--> {v}" for k, v in list((f0.get("specs") or {}).items())[:3]]
                mechs.append({"mech_id": "mech:kg_constrained_retrieval", "label": f"同子类目硬约束隔离 + 混合重排优选 ({sc_lbl})"})

        pool_n, match_n = stats.get("sub_category_pool", len(cards)), stats.get("hard_filtered", len(cards))
        s1 = " · ".join(tags) if tags else f"在「{sc_lbl}」自营商品池内按需求检索"
        steps: List[Dict[str, Any]] = [{"step": 1, "stage": "identify", "title": "明确诉求与筛选边界", "detail": f"识别场景「{slbls[0]}」 · {s1}" if slbls else s1}]
        if has_sc or excl_zh or der_zh:
            mc = str(mechs[0].get("label") or "").split("：", 1)[-1] if mechs else ""
            dp = ([mc] if mc else []) + ([f"自动补全条件：{'、'.join(der_zh[:3])}"] if der_zh else []) + ([f"已帮您避开：{'、'.join(x.replace('已避开 ', '', 1).replace('已避开品类：', '品类：') for x in excl_zh[:3])}"] if excl_zh else [])
            steps.append({"step": 2, "stage": "deduce", "title": "专业避坑与硬条件推导", "detail": "；".join(dp) or f"从 {pool_n} 款同品类商品中逐项过滤不合规款式"})
        else:
            steps.append({"step": 2, "stage": "filter", "title": "同品类硬条件筛查", "detail": f"从同品类 {pool_n} 款在售商品中核验全部参数，{match_n} 款完全满足当前条件" if not is_rel else f"核验同品类 {pool_n} 款商品，发现当前预算与全部规格无法同时满足"})

        if is_rel:
            s3 = [
                f"保配置方案：{(c.get('title') or '')[:18]} · ¥{_fmt_num(c.get('final_price', 0))}（保留核心配置，预算 +{_fmt_num(max(0.0, float(c.get('final_price', 0)) - float(ext.get('max_price') or 0)))}元）" if c.get("relaxation_path") == "relax_budget" else
                f"保预算方案：{(c.get('title') or '')[:18]} · ¥{_fmt_num(c.get('final_price', 0))}（严守预算上限，参数最接近）" if c.get("relaxation_path") == "relax_spec" else
                f"{'最接近方案' if i == 0 else f'备选方案 {i}'}：{(c.get('title') or '')[:18]} · ¥{_fmt_num(c.get('final_price', 0))}"
                for i, c in enumerate(cards[:3])
            ]
            steps.append({"step": 3, "stage": "solve", "title": "图谱多跳折中求解" if (use_a and astar_meta) else "自动算出折中替代方案", "detail": f"通过知识图谱规格阶梯遍历 {astar_meta.get('expanded_nodes', 0)} 个方案状态（耗时 {astar_meta.get('latency_ms', 0)}ms），按参数总损失最小排出最优折中候选：" if (use_a and astar_meta) else "同步为您提供「保配置加预算」与「保预算微调参数」两条清晰取舍路径：", "items": s3})
        elif cards:
            steps.append({"step": 3, "stage": "rank", "title": "语义匹配与口碑优选", "detail": "结合场景匹配度与核心参数贴合度排序，优先为您呈现：" + "、".join(f"{(c.get('title') or '')[:14]}（¥{_fmt_num(c.get('final_price'))}）" for c in cards[:2])})

        headline = (
            (f"未找到同时满足全部极值条件的「{sc_lbl}」，已按参数贴合度为您排出最接近款式" if use_a else "当前预算与全部规格无法兼得，已算出「保配置」与「保预算」两套方案供权衡") if is_rel else
            (f"已结合「{slbls[0]}」{excl_zh[0]}，筛出 {len(cards)} 款合规{sc_lbl}" if excl_zh else f"已根据「{slbls[0]}」补全专业硬条件，筛出 {len(cards)} 款{sc_lbl}") if slbls else
            f"已在「{sc_lbl}」同品类 {pool_n} 款商品中精准锁定 {len(cards)} 款优选"
        )
        return {
            "card_type": "kg_reasoning_card", "mode": mode, "kernel_label": kname, "headline": headline,
            "summary_tags": tags[:4], "derived_requirements_zh": der_zh[:4], "excluded_items_zh": excl_zh[:4],
            "reasoning_steps": steps, "default_expanded": bool(is_rel or slbls),
            "search_metrics": {"kernel": "astar" if use_a else mode, "pool_size": pool_n, "matched_size": match_n, "hops": len(steps), "expanded_nodes": astar_meta.get("expanded_nodes", 0) if astar_meta else 0, "latency_ms": astar_meta.get("latency_ms", 0.0) if astar_meta else 0.0},
            "scene_hits": list(kg_ctx.get("scene_hits") or ()), "scene_labels": slbls, "mechanisms": mechs, "excluded_rules": excl_r, "triple_paths": tpaths[:8],
        }, tcard

    def _rebuild_vector_matrices(self) -> None:
        if not self.sku_halfvecs:
            self._vec_ids, self._vec_idx, self._vec_matrix, self._unit_matrix, self._unit_vecs, self._catalog_aligned = [], {}, None, None, {}, False
            return
        ids = list(self.sku_halfvecs)
        self._vec_ids = ids
        self._vec_idx = {sid: i for i, sid in enumerate(ids)}
        self._catalog_aligned = len(ids) == len(self.catalog) and all(ids[i] == self.catalog[i]["sku_id"] for i in range(len(ids)))
        if np is not None:
            mat = np.array([self.sku_halfvecs[sid] for sid in ids], dtype=np.float64)
            norms = np.linalg.norm(mat, axis=1, keepdims=True)
            self._vec_matrix, self._unit_matrix = mat, np.where(norms > 1e-12, mat / np.where(norms > 1e-12, norms, 1.0), 0.0)
            self._unit_vecs = {}
        else:
            self._vec_matrix = self._unit_matrix = None
            self._unit_vecs = {sid: _to_unit_vec(self.sku_halfvecs[sid]) for sid in ids}

    def _load_sku_halfvecs(self) -> None:
        if self.sqlite_db_path.exists():
            try:
                conn = sqlite3.connect(str(self.sqlite_db_path))
                try:
                    for sid, blob in conn.execute("SELECT sku_id, embedding_halfvec_blob FROM sku_catalog"):
                        if blob and len(blob) == HALFVEC_BYTE_LEN:
                            self.sku_halfvecs[sid] = unpack_halfvec_blob(blob)
                finally:
                    conn.close()
                if len(self.sku_halfvecs) >= len(self.catalog):
                    self._rebuild_vector_matrices()
                    return
            except Exception as exc:
                logger.warning(f"[MultimodalRAGEngine] SQLite halfvec 加载告警: {exc}")
        if self.embeddings_cache_path.exists():
            try:
                raw_cache = json.loads(self.embeddings_cache_path.read_text(encoding="utf-8"))
                sku_entries = raw_cache.get("sku_embeddings") or raw_cache.get("skus") or {}
                for sid, entry in sku_entries.items():
                    vec = entry.get("embedding") if isinstance(entry, dict) else entry
                    if isinstance(vec, list) and len(vec) == settings.embedding_dim:
                        self.sku_halfvecs[sid] = quantize_to_halfvec_floats(vec)
            except Exception as exc:
                logger.warning(f"[MultimodalRAGEngine] embeddings_cache.json 加载告警: {exc}")
        self._rebuild_vector_matrices()

    def _load_query_vec_cache(self) -> Dict[str, List[float]]:
        if QUERY_EMBEDDINGS_CACHE_PATH.exists():
            try:
                d = json.loads(QUERY_EMBEDDINGS_CACHE_PATH.read_text(encoding="utf-8"))
                if isinstance(d, dict) and isinstance(d.get("queries"), dict):
                    return d["queries"]
            except Exception:
                pass
        return {}

    def _save_query_vec_cache(self) -> None:
        try:
            QUERY_EMBEDDINGS_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            QUERY_EMBEDDINGS_CACHE_PATH.write_text(json.dumps({"model": settings.embedding_model, "dimension": settings.embedding_dim, "queries": self._query_vec_cache}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except Exception as exc:
            logger.warning(f"[MultimodalRAGEngine] 保存 query_embeddings_cache 失败: {exc}")

    def get_query_halfvec(self, query: str, allow_remote: bool = True, _catalog_bm25: Optional[List[Tuple[str, float]]] = None) -> Tuple[float, ...]:
        if self._custom_query_embed_fn is not None:
            return quantize_to_halfvec_floats(self._custom_query_embed_fn(query))
        ck = hashlib.sha256(f"{settings.embedding_model}:{settings.embedding_dim}:{normalize_query_text(query)}".encode("utf-8")).hexdigest()
        if ck in self._query_hv_mem:
            return self._query_hv_mem[ck]
        if ck in self._query_vec_cache:
            self._query_hv_mem[ck] = quantize_to_halfvec_floats(self._query_vec_cache[ck])
            return self._query_hv_mem[ck]
        if allow_remote and settings.embedding_api_key:
            try:
                from app.core.llm_gateway import MMSPLLMGateway
                vec = MMSPLLMGateway.embed_text_sync(query.strip(), model=settings.embedding_model, dimensions=settings.embedding_dim, timeout_sec=6.0)
                if isinstance(vec, list) and len(vec) == settings.embedding_dim:
                    self._query_vec_cache[ck] = vec
                    self._save_query_vec_cache()
                    self._query_hv_mem[ck] = quantize_to_halfvec_floats(vec)
                    return self._query_hv_mem[ck]
            except Exception as exc:
                logger.warning(f"[MultimodalRAGEngine] MMSP Embedding 调用降级为本地语义合成: {exc}")
        bm25_top = _catalog_bm25[:5] if _catalog_bm25 is not None else self.bm25.score_candidates(query, self.catalog)[:5]
        if np is not None and self._vec_matrix is not None:
            rows, weights = [], []
            for sid, sc in bm25_top:
                if (idx := self._vec_idx.get(sid)) is not None:
                    rows.append(idx)
                    weights.append(max(sc, 0.01))
            if rows:
                acc = np.asarray(weights, dtype=np.float64) @ self._vec_matrix[rows]
                q_f64 = (acc / (float(np.linalg.norm(acc)) or 1.0)).astype(np.float16).astype(np.float64)
                hv = tuple(q_f64.tolist())
                qn = float(np.linalg.norm(q_f64))
                if len(_HV_UNIT_CACHE) >= 1024:
                    _HV_UNIT_CACHE.clear()
                _HV_UNIT_CACHE[id(hv)] = (hv, None if qn <= 1e-12 else (q_f64 / qn))
                return hv
        else:
            dim = settings.embedding_dim
            acc_l = [0.0] * dim
            total_w = 0.0
            for sid, sc in bm25_top:
                if (hv := self.sku_halfvecs.get(sid)) is not None:
                    w = max(sc, 0.01)
                    for i in range(dim):
                        acc_l[i] += w * hv[i]
                    total_w += w
            if total_w > 0.0:
                norm = math.sqrt(math.sumprod(acc_l, acc_l)) or 1.0
                return quantize_to_halfvec_floats([x / norm for x in acc_l])
        return (0.0,) * settings.embedding_dim

    def filter_by_hard_constraints(self, pool: List[Dict[str, Any]], extracted: Dict[str, Any]) -> List[Dict[str, Any]]:
        hcs = [(h["key"], h["op"], h["value"]) for h in (extracted.get("hard_constraints") or ())]
        excl, enums = list((extracted.get("excluded_specs") or {}).items()), list((extracted.get("candidate_enum_sets") or {}).items())
        return [
            s for s in pool
            if not (excl and any((s.get("specs") or {}).get(ek) in ev for ek, ev in excl))
            and not (hcs and any((a := (s.get("final_price") if k == "final_price" else (s.get("specs") or {}).get(k))) is None or not compare_spec_value(a, op, t) for k, op, t in hcs))
            and not (enums and any((s.get("specs") or {}).get(ek) not in av for ek, av in enums))
        ]

    def rank_candidates_hybrid(self, query: str, candidates: List[Dict[str, Any]], soft_constraints: Optional[List[str]] = None, mode: str = "hybrid_rerank", allow_remote_embedding: bool = True) -> Dict[str, Any]:
        if not candidates:
            return {"ranked_skus": [], "bm25_ranking": [], "dense_ranking": [], "rrf_scores": {}, "rerank_scores": {}}
        bm25_scored = self.bm25.score_candidates(query, candidates, soft_constraints=soft_constraints)
        bm25_rank, bm25_score = {sid: r for r, (sid, _) in enumerate(bm25_scored, 1)}, dict(bm25_scored)

        if mode in ("hybrid_rerank", "rerank", "hybrid_rrf", "dense_only"):
            reuse_bm25 = bm25_scored if (candidates is self.catalog and not soft_constraints) else None
            q_hv = self.get_query_halfvec(query, allow_remote=allow_remote_embedding, _catalog_bm25=reuse_bm25)
            q_unit = _to_unit_vec(q_hv)
            if q_unit is not None and np is not None and self._unit_matrix is not None:
                if candidates is self.catalog and len(self._vec_idx) == len(self.catalog) and self._catalog_aligned:
                    sims = (self._unit_matrix @ q_unit).tolist()
                    dense_scored = [(sid, round(float(sim), 6)) for sid, sim in zip(self._vec_ids, sims)]
                else:
                    in_ids, in_rows, dense_scored = [], [], []
                    for c in candidates:
                        sid = c["sku_id"]
                        if (r := self._vec_idx.get(sid)) is not None:
                            in_ids.append(sid)
                            in_rows.append(r)
                        else:
                            s_hv = self.sku_halfvecs.get(sid)
                            dense_scored.append((sid, round(cosine_similarity_halfvec(q_hv, s_hv) if s_hv else 0.0, 6)))
                    if in_rows:
                        dense_scored.extend((sid, round(float(sim), 6)) for sid, sim in zip(in_ids, (self._unit_matrix[in_rows] @ q_unit).tolist()))
            elif q_unit is not None:
                dense_scored = []
                for c in candidates:
                    sid = c["sku_id"]
                    u_s = self._unit_vecs.get(sid)
                    if u_s is None and (s_hv := self.sku_halfvecs.get(sid)) is not None:
                        u_s = _to_unit_vec(s_hv)
                    sim = float(math.sumprod(q_unit, u_s)) if u_s is not None else 0.0
                    dense_scored.append((sid, round(sim, 6)))
            else:
                dense_scored = [(c["sku_id"], 0.0) for c in candidates]
            dense_scored.sort(key=lambda x: (-x[1], x[0]))
        else:
            dense_scored = [(c["sku_id"], 0.0) for c in candidates]

        dense_rank, dense_score = {sid: r for r, (sid, _) in enumerate(dense_scored, 1)}, dict(dense_scored)
        cand_by_id, fb = {c["sku_id"]: c for c in candidates}, len(candidates) + 1
        rrf_list = sorted(((sid, (1.0 / (RRF_K + bm25_rank.get(sid, fb))) + (1.0 / (RRF_K + dense_rank.get(sid, fb))), bm25_score.get(sid, 0.0), dense_score.get(sid, 0.0)) for sid in cand_by_id), key=lambda x: (-x[1], -x[2], -x[3], x[0]))
        rrf_scores = {sid: round(rv, 8) for sid, rv, _, _ in rrf_list}
        rr_res = EcommerceCrossEncoderReranker.score_candidates_adaptive(query, candidates, dense_score, soft_constraints, allow_remote_embedding)
        rr_scores, rr_meta = {s: sc for s, sc, _ in rr_res}, {s: m for s, _, m in rr_res}

        ordered_ids, fscores = (
            ([s for s, _, _ in rr_res], rr_scores) if mode in ("hybrid_rerank", "rerank") else
            ([s for s, _ in bm25_scored], bm25_score) if mode == "bm25_only" else
            ([s for s, _ in dense_scored], dense_score) if mode == "dense_only" else ([x[0] for x in rrf_list], rrf_scores)
        )
        ranked = [
            {**cand_by_id[sid], "_retrieval_meta": {"final_score": fscores[sid], "rerank_score": rr_scores.get(sid, 0.0), "rrf_score": rrf_scores.get(sid, 0.0), "bm25_rank": bm25_rank.get(sid), "bm25_score": bm25_score.get(sid, 0.0), "dense_rank": dense_rank.get(sid), "dense_score": dense_score.get(sid, 0.0), "cross_details": rr_meta.get(sid, {}), "mode": mode}}
            for sid in ordered_ids
        ]
        return {"ranked_skus": ranked, "bm25_ranking": bm25_scored, "dense_ranking": dense_scored, "rrf_scores": rrf_scores, "rerank_scores": rr_scores}

    @staticmethod
    def _make_card(s: Dict[str, Any], badge: str, rpath: Optional[str] = None) -> Dict[str, Any]:
        return {
            "sku_id": s["sku_id"], "sub_category": s.get("sub_category"), "title": s["title"],
            "original_price": float(s["original_price"]), "final_price": float(s["final_price"]),
            "image_url": f"/static/images/{s['sku_id']}.jpg", "cos_image_url": s.get("cos_image_url"),
            "match_badge": badge, "relaxation_path": rpath, "highlights": list(s.get("highlights", ())),
            "specs": dict(s.get("specs", {})), "warehouse_city": s.get("warehouse_city", "广州自营数码仓"),
            "shipping_sla_hours": s.get("shipping_sla_hours", 24), "inventory_status": s.get("inventory_status", "in_stock"),
        }

    def _make_resp(self, t0: float, **kw: Any) -> Dict[str, Any]:
        extra = kw.pop("extra", None)
        r = {
            "coverage_status": kw.get("coverage_status", "in_catalog"), "constraint_status": kw["constraint_status"],
            "sub_category": kw["sub_category"], "sub_category_ambiguity": kw["sub_ambiguity"], "extracted_constraints": kw["extracted"],
            "relaxation_reason": kw.get("relaxation_reason"), "relaxation": kw.get("relaxation"), "top_skus": kw["top_skus"],
            "product_cards": kw["product_cards"], "price_explain_cards": kw["price_explain_cards"], "kg_reasoning_card": kw["kg_card"],
            "tradeoff_card": kw["tradeoff_card"], "followup_pills": kw["pills"][:3], "rag_retrieve_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "index_mode": kw["index_mode"], "db_backend": self.db_backend, "recall_channels": kw["recall_channels"],
        }
        if extra:
            r.update(extra)
        return r

    def search(self, query: str, extracted_constraints: Optional[Dict[str, Any]] = None, top_k: int = 5, mode: str = "hybrid_rrf", allow_remote_embedding: bool = True, enable_kg_reasoning: bool = True) -> Dict[str, Any]:
        t0 = time.perf_counter()
        ext, kg_ctx = self._apply_kg_pre_reasoning(query, extracted_constraints if extracted_constraints is not None else self.extractor.extract(query), enable_kg_reasoning)
        sub_cat, msubs = ext.get("sub_category"), list(ext.get("matched_sub_categories") or ())
        excl_subs, sub_amb, soft_cs = set(ext.get("excluded_sub_categories") or ()), ext.get("sub_category_ambiguity", "none"), list(ext.get("soft_constraints") or ())

        if locked_ids := ext.get("locked_sku_ids"):
            locked = [self.sku_by_id[sid] for sid in locked_ids if sid in self.sku_by_id]
            if locked:
                cards, pe = [self._make_card(s, "多轮追问精准锁定 · 官方自营现货") for s in locked], [build_price_explain_card(s) for s in locked]
                eff_sub, n = sub_cat or locked[0].get("sub_category"), len(locked)
                kgc, tc = self._build_cards_for_response(cards, kg_ctx, "satisfied", eff_sub, ext, None, {"sub_category_pool": n, "hard_filtered": n})
                return self._make_resp(t0, constraint_status="satisfied", sub_category=eff_sub, sub_ambiguity="none", extracted=ext, top_skus=locked, product_cards=cards, price_explain_cards=pe, kg_card=kgc, tradeoff_card=tc, pills=[f"看 {locked[0]['title'][:12]} 的详细参数", "有更便宜的同品类平替吗？", "支持 7 天无理由和 15 天价保吗？"], index_mode="locked_sku_scan", recall_channels={"sub_category_pool": n, "hard_filtered": n, "bm25_hits": n})

        pool = (
            ([] if sub_cat in excl_subs else list(self._skus_by_sub.get(sub_cat, ()))) if sub_cat else
            [s for sc in msubs if sc not in excl_subs for s in self._skus_by_sub.get(sc, ())] if (sub_amb == "multi_sub_category" and msubs) else
            ([s for s in self.catalog if s.get("sub_category") not in excl_subs] if excl_subs else list(self.catalog))
        )
        has_hard = bool(ext.get("hard_constraints") or ext.get("excluded_specs") or ext.get("candidate_enum_sets"))
        hard_filtered = self.filter_by_hard_constraints(pool, ext) if has_hard else pool

        if has_hard and not hard_filtered:
            fb_top = [] if _filter_locked_pool(pool, sub_cat, dict(ext.get("excluded_specs") or {})) else self.rank_candidates_hybrid(query, pool, soft_cs, mode, allow_remote_embedding)["ranked_skus"]
            rel = relax_constraints_safely(ext, pool, fb_top, spec_registry=self.spec_registry)
            ameta, opts = None, list(rel.get("options") or ())
            if enable_kg_reasoning and (not opts or len(opts) < 2 or any(o.get("path") in ("fallback", "semantic_fallback") for o in opts)):
                ameta = self._solve_astar_relaxation(query, ext, pool, kg_ctx)
                if ameta and ameta.get("ordered_skus"):
                    if not opts or any(o.get("path") in ("fallback", "semantic_fallback") for o in opts):
                        rel["options"] = [{"path": "astar_relax", "type": "astar_relaxation", "sku_id": a["sku_id"], "sku": a, "badge": "A* 图谱最接近折中款" if i == 0 else f"A* 图谱备选折中 {i}", "price_explain_card": build_price_explain_card(a)} for i, a in enumerate(ameta["ordered_skus"][:3])]
                        rel["reason"] = f"在【{self._get_sub_label(sub_cat)}】中暂未找到同时满足全部规格上限的现货，已通过知识图谱多维参数贴合度计算为您排出最接近的折中款式："
                    elif len(opts) == 1:
                        seen = {o.get("sku_id") for o in opts}
                        added_astar = False
                        for a in ameta["ordered_skus"]:
                            if a["sku_id"] not in seen:
                                opts.append({"path": "astar_relax", "type": "astar_relaxation", "sku_id": a["sku_id"], "sku": a, "badge": "A* 图谱次优折中款", "price_explain_card": build_price_explain_card(a)})
                                seen.add(a["sku_id"])
                                added_astar = True
                            if len(opts) >= 2:
                                break
                        rel["options"] = opts
                        if added_astar:
                            has_a, has_b = rel.get("path_a") is not None, rel.get("path_b") is not None
                            if has_b and not has_a:
                                rel["reason"] = f"在【{self._get_sub_label(sub_cat)}】下未找到同时满足全部极限规格的商品，已为您筛选『路径B：保预算微调规格』方案，并由知识图谱 A* 补齐最接近的折中备选："
                            elif has_a and not has_b:
                                rel["reason"] = f"在【{self._get_sub_label(sub_cat)}】下未找到预算内折中款，已为您筛选『路径A：保规格微调预算』方案，并由知识图谱 A* 补齐最接近的折中备选："

            valid_opts = [o for o in rel.get("options", ()) if isinstance(o.get("sku"), dict)]
            rel_skus, cards, pe = [o["sku"] for o in valid_opts], [self._make_card(o["sku"], o.get("badge", "折中推荐"), o.get("path")) for o in valid_opts], [o["price_explain_card"] for o in valid_opts if o.get("price_explain_card")]
            kgc, tc = self._build_cards_for_response(cards, kg_ctx, "relaxed", sub_cat, ext, rel, {"sub_category_pool": len(pool), "hard_filtered": 0}, ameta)
            ph = min(len(pool), top_k)
            return self._make_resp(t0, constraint_status="relaxed", sub_category=sub_cat, sub_ambiguity=sub_amb, extracted=ext, relaxation_reason=rel.get("reason"), relaxation=rel, top_skus=rel_skus, product_cards=cards, price_explain_cards=pe, kg_card=kgc, tradeoff_card=tc, pills=rel.get("pills", []), index_mode="flat_exact_scan", recall_channels={"sub_category_pool": len(pool), "hard_filtered": 0, "bm25_hits": ph, "pgvector_halfvec_hits": ph, "relaxed_candidates": len(rel_skus)})

        hyb = self.rank_candidates_hybrid(query, hard_filtered, soft_cs, mode, allow_remote_embedding)
        top_skus = hyb["ranked_skus"][:top_k]
        if not (sub_cat or msubs or kg_ctx.get("scene_hits") or ext.get("spec_constraints") or ext.get("candidate_enum_sets")):
            gdec = self._get_supply_gate().evaluate(query=query, extracted=ext)
            m0 = (top_skus[0].get("_retrieval_meta") or {}) if top_skus else {}
            if gdec.coverage in ("out_of_catalog", "ambiguous_explore") or (bool(top_skus) and float(m0.get("rerank_score") or 0.0) < 0.14 and float(m0.get("bm25_score") or 0.0) < 0.8 and float(m0.get("dense_score") or 0.0) < 0.35):
                return self._make_resp(t0, coverage_status=gdec.coverage if gdec.coverage in ("out_of_catalog", "ambiguous_explore") else "out_of_catalog", constraint_status="none", sub_category=None, sub_ambiguity="none", extracted=ext, top_skus=[], product_cards=[], price_explain_cards=[], kg_card=None, tradeoff_card=None, pills=gdec.complement_pills[:3] if gdec.complement_pills else [], index_mode="abstention_gate", recall_channels={"sub_category_pool": len(pool), "hard_filtered": 0, "bm25_hits": 0, "pgvector_halfvec_hits": 0, "relaxed_candidates": 0}, extra={"requested_entity": gdec.requested_entity, "complement_pills": gdec.complement_pills})

        badge = "硬约束精准匹配 · 混合检索高分优选" if has_hard else "多模态高口碑优选"
        cards, pe = [self._make_card(s, badge) for s in top_skus[:3]], [build_price_explain_card(s) for s in top_skus[:3]]
        pills = ([f"先看{self._get_sub_label(sc)}推荐" for sc in msubs[:2]] + ["两类商品一起对比"]) if (sub_amb == "multi_sub_category" and len(msubs) > 1) else ([f"看 {top_skus[0]['title'][:12]} 的详细参数", "有更便宜的同品类平替吗？", "支持 7 天无理由和 15 天价保吗？"] if top_skus else ["换个预算范围看看", "转人工导购咨询"])
        kgc, tc = self._build_cards_for_response(cards, kg_ctx, "satisfied", sub_cat, ext, None, {"sub_category_pool": len(pool), "hard_filtered": len(hard_filtered)})
        return self._make_resp(t0, constraint_status="satisfied", sub_category=sub_cat, sub_ambiguity=sub_amb, extracted=ext, top_skus=top_skus, product_cards=cards, price_explain_cards=pe, kg_card=kgc, tradeoff_card=tc, pills=pills, index_mode="flat_exact_scan", recall_channels={"sub_category_pool": len(pool), "hard_filtered": len(hard_filtered), "bm25_hits": min(len(hyb["bm25_ranking"]), top_k), "pgvector_halfvec_hits": min(len(hyb["dense_ranking"]), top_k), "relaxed_candidates": 0})

    async def search_async(self, query: str, extracted_constraints: Optional[Dict[str, Any]] = None, top_k: int = 5, mode: str = "hybrid_rrf", allow_remote_embedding: bool = True, enable_kg_reasoning: bool = True) -> Dict[str, Any]:
        return await asyncio.to_thread(self.search, query=query, extracted_constraints=extracted_constraints, top_k=top_k, mode=mode, allow_remote_embedding=allow_remote_embedding, enable_kg_reasoning=enable_kg_reasoning)
