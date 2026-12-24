# -*- coding: utf-8 -*-
"""
SSOT 驱动的供给覆盖三态门禁 (app/services/supply_gate.py)
彻底取代手工维护的 `missing_item_keywords` 黑名单，建立随 `data/spec_registry.json` 自动演进的开放世界边界判定：
  - IN_CATALOG: 明确命中在售子类目 / 在售品牌型号 / KG 领域场景（且非未上架整机求购）
  - AMBIGUOUS_EXPLORE: 泛化探索/送礼/问在售目录，需要 1 步聚焦澄清，严禁无锁乱推商品
  - OUT_OF_CATALOG: 明确求购未上架的开放世界商品主体，物理熔断 RAG 并 100% 触发心愿单 + KG 配套引导
  - NON_SHOPPING: 闲聊、查单、售后、隐私或上下文追溯等非选品意图
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from app.services.constraint_extractor import get_spec_registry


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").lower().strip()


# 外部宿主设备词汇（当其作为求购主体的最右侧中心词时，应判定为未上架整机；但若搭配配件中心词则为在售配件）
_EXTERNAL_HOST_HINTS: Tuple[str, ...] = (
    "笔记本电脑", "台式电脑", "游戏本", "台式机", "macbook", "笔记本", "电脑",
    "智能手机", "iphone", "手机", "ipad", "平板电脑", "平板",
    "无人机", "微单", "单反", "相机",
)

# 在售配件/关联品类中心词尾缀（用于保护“给笔记本买电脑包”、“手机充电宝”不被误判为买整机）
_IN_CATALOG_HEAD_CUES: Tuple[str, ...] = (
    "包", "袋", "内胆", "充电器", "充电头", "快充", "充头", "充电宝", "电源",
    "拓展坞", "扩展坞", "转接头", "数据线", "线", "键盘", "鼠标", "耳机",
    "手表", "腕表", "卫衣", "开衫", "冲锋衣", "外套", "防晒衣", "防晒服",
    "皮肤衣", "裤", "t恤", "短袖", "面霜", "乳液", "洁面", "洗面奶",
    "防晒霜", "防晒乳", "精华", "棉片", "润唇膏", "唇膏", "爽肤水", "化妆水",
)

_BROAD_CATEGORY_TERMS: Set[str] = {
    "3c", "3c数码", "数码", "数码产品", "数码好物", "数码配件", "配件", "电子产品",
    "服饰", "衣服", "服装", "穿搭", "外套", "男装", "女装", "上衣", "裤子",
    "美妆", "护肤", "护肤品", "个护", "化妆品", "护肤好物", "好物", "商品", "产品",
}

_ABSTRACT_NON_ENTITY_TERMS: Set[str] = {
    "东西", "礼物", "礼品", "好物", "商品", "产品", "宝贝", "物件", "装备",
    "套装", "款式", "什么", "啥", "哪款", "哪个", "哪些", "这个", "那个",
    "这些", "那些", "一点", "一些", "点东西", "点什么", "一点东西",
}

_EXPLORE_PATTERNS: Tuple[re.Pattern, ...] = (
    re.compile(r"送.{0,8}(?:礼物|礼品|什么好)"),
    re.compile(r"(?:店里|平台|你们|惠购).{0,6}(?:卖什么|有什么|有哪些|都卖)"),
    re.compile(r"(?:有什么|推荐点|看看|想买点).{0,4}(?:好物|好东西|礼物|礼品|东西|商品|产品|装备)"),
)

_SHOPPING_INTENT_PREFIX_RE = re.compile(
    r"(?:^|[，,。！？\s]|(?:给|为|替|帮)[\u4e00-\u9fa5a-zA-Z0-9]{1,14})(?:我也?|帮我|给我|请问|顺便|现在)?(?:想|打算|准备|要)?(?:买|购买|挑|选|找|配|推荐|来|入|入手|求购|有没有|卖不卖|有卖|上没上架|缺不缺|看看)"
    r"(?:一款|一个|一台|一部|一辆|一把|一张|一只|一双|一件|一瓶|一罐|一支|一盒|一包|一条|一根|一套|点|些|个|款|台|件|双|把|辆|张|副)?\s*(.+)$",
    re.IGNORECASE,
)

_TAIL_NOISE_RE = re.compile(
    r"(?:推荐|怎么选|选哪款|哪款好|怎么样|好用吗|多少钱|贵不贵|有卖吗|有货吗|有吗|卖吗|行吗|可以吗|合适吗|看看|吧|吗|呢|啊|呀|\?|？|!|！|。)+$"
)

_LEAD_MODIFIER_RE = re.compile(
    r"^(?:一款|一个|一台|一部|一辆|一把|一张|一只|一双|一件|一瓶|一罐|一支|一盒|一包|一条|一根|一套|个|款|台|件|双|把|辆|点|些|"
    r"好用的|便宜的|平价的|高端的|入门的|专业的|轻便的|便携的|耐用的|高性价比的|性价比高的|适合[^的]{1,6}的|比较好的|好看的|舒适的|"
    r"新的|二手|品牌|官方|自营)+\s*"
)

_BUDGET_FRAGMENT_RE = re.compile(
    r"(?:\d+(?:\.\d+)?\s*(?:[kK千]|元|块|rmb)?\s*(?:以内|以下|左右|预算|元|块)|预算\s*\d+(?:\.\d+)?[kK千元块]?|百元内|百元以内)",
    re.IGNORECASE,
)

# 配套子类目默认推荐引导文案模板（仅用于 wishlist followup_pills，不出商品卡）
_COMPLEMENT_PILL_MAP: Dict[str, str] = {
    "laptop_bag": "看看笔记本防震电脑包",
    "gan_charger": "看看笔记本/手机氮化镓快充头",
    "usb_hub_cable": "看看高速 Type-C 拓展坞",
    "mechanical_keyboard": "看看外接无线机械键盘",
    "wireless_mouse": "看看轻量化无线鼠标",
    "power_bank": "看看可登机大容量充电宝",
    "nc_headphones": "看看头戴式主动降噪耳机",
    "bone_conduction_earphone": "看看运动骨传导耳机",
    "amino_cleanser": "看看温和氨基酸洁面",
    "facial_cream": "看看修护保湿面霜",
    "lip_balm": "看看保湿修护润唇膏",
    "sunscreen": "看看清爽高倍防晒霜",
    "windbreaker": "看看防风防水冲锋衣",
    "sun_protection_clothing": "看看透气冰丝防晒衣",
    "cargo_pants": "看看户外机能工装裤",
}


@dataclass
class SupplyGateDecision:
    coverage: str  # "in_catalog" | "out_of_catalog" | "ambiguous_explore" | "non_shopping"
    reason: str
    requested_entity: Optional[str] = None
    matched_sub_category: Optional[str] = None
    complement_sub_categories: List[str] = field(default_factory=list)
    complement_pills: List[str] = field(default_factory=list)
    catalog_summary_zh: str = ""


class CatalogSupplyGate:
    """
    SSOT 驱动的供给覆盖三态门禁：
      1. 完全从 `spec_registry.json` + `catalog` + `HuigouDomainKG` 动态构建在售白名单与类目原型；
      2. 无黑名单硬编码：任何未落在在售白名单内的具体商品主体，统一进入 `out_of_catalog` 心愿单兜底；
      3. 泛探索/送礼需求不强行硬塞随机商品，转为 `ambiguous_explore` 目录引导。
    """

    def __init__(
        self,
        spec_registry: Optional[Dict[str, Any]] = None,
        kg: Optional[Any] = None,
        catalog: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        self.spec_registry = get_spec_registry(spec_registry)
        self.kg = kg
        self.catalog = catalog or []
        self._build_ssot_index()

    def _build_ssot_index(self) -> None:
        sub_cats = self.spec_registry.get("sub_categories") or {}
        self.valid_sub_categories: Set[str] = set(sub_cats.keys())
        self.sub_labels: Dict[str, str] = {}
        self.alias_to_sub: List[Tuple[str, str]] = []
        self.sub_prototype_tokens: Dict[str, Set[str]] = {}

        cat_groups: Dict[str, List[str]] = {"3c_digital": [], "apparel": [], "beauty": []}

        for sc_name, sc_meta in sub_cats.items():
            disp = str(sc_meta.get("display_label") or sc_name)
            self.sub_labels[sc_name] = disp
            top_cat = str(sc_meta.get("category") or "3c_digital")
            cat_groups.setdefault(top_cat, []).append(disp)

            proto: Set[str] = set()
            for token in [disp] + list(sc_meta.get("zh_aliases") or []):
                tn = _norm(token)
                if tn:
                    self.alias_to_sub.append((tn, sc_name))
                    proto.add(tn)
            for sdef in (sc_meta.get("specs") or {}).values():
                if sdef.get("type") == "enum":
                    for aliases in (sdef.get("zh_aliases") or {}).values():
                        for al in aliases:
                            aln = _norm(al)
                            if len(aln) >= 2:
                                proto.add(aln)
            for sf in sc_meta.get("soft_constraints") or []:
                sfn = _norm(sf)
                if sfn:
                    proto.add(sfn)
            self.sub_prototype_tokens[sc_name] = proto

        self.alias_to_sub.sort(key=lambda x: len(x[0]), reverse=True)

        self.ambiguous_terms: Set[str] = {
            _norm(k) for k in (self.spec_registry.get("ambiguous_terms") or {}).keys() if _norm(k)
        }

        # 从 catalog 采集在售品牌和关键型号词
        self.brand_cues: Set[str] = set()
        for item in self.catalog:
            brand = _norm(str(item.get("brand") or ""))
            if len(brand) >= 2:
                self.brand_cues.add(brand)

        cat_zh_names = {
            "3c_digital": "3C数码与配件",
            "apparel": "户外机能服饰",
            "beauty": "护肤与个护",
        }
        parts = []
        for ck, items in cat_groups.items():
            if items:
                parts.append(f"{cat_zh_names.get(ck, ck)}（{'、'.join(items)}）")
        self.catalog_summary_zh = "；".join(parts)

    def _matches_in_catalog_brand_or_prototype(self, norm_q: str) -> Optional[str]:
        # 1. 命中在售专属品牌（需排除明显外部整机主体如“Apple 电脑/MacBook”）
        for b in self.brand_cues:
            if len(b) >= 2 and b in norm_q:
                if b in ("apple", "小米", "华为", "联想", "rog") and any(
                    h in norm_q for h in ("买电脑", "买手机", "买平板", "台电脑", "笔记本电脑")
                ) and not any(c in norm_q for c in _IN_CATALOG_HEAD_CUES):
                    continue
                return b
        # 2. 模糊词表命中（如 108键/全肤质/USB3.2）
        for am in self.ambiguous_terms:
            if am and am in norm_q:
                return am
        return None

    def _is_explicit_external_host_request(self, norm_q: str) -> Optional[str]:
        """
        判定是否明确求购外部未上架宿主设备（如“买电脑”“想买台笔记本电脑”“买手机”），
        且句中未要求在售配件中心词（如包/充/线/坞/鼠/键）。
        """
        if any(cue in norm_q for cue in _IN_CATALOG_HEAD_CUES):
            return None
        for host in sorted(_EXTERNAL_HOST_HINTS, key=len, reverse=True):
            if host in norm_q:
                # 确保不是单纯问“电脑怎么用”之类，至少包含购物动作或直接设备名词
                if re.search(
                    r"(?:买|挑|选|找|推荐|来|入|入手|有没有|卖不卖|有卖|有现货|现货|有货|上没上架|求购|想要|需要|预算|价格|多少钱)",
                    norm_q,
                ) or len(norm_q) <= len(host) + 4:
                    return host
        return None

    def _extract_requested_entity(self, raw_query: str) -> Optional[str]:
        """从非白名单购物请求中提取用户求购的核心商品主体名（Head Noun）。"""
        cleaned = _norm(raw_query)
        cleaned = _BUDGET_FRAGMENT_RE.sub(" ", cleaned)
        cleaned = re.sub(r"[，,。！？!?\s]+", " ", cleaned).strip()
        if not cleaned:
            return None

        candidate: Optional[str] = None
        m = _SHOPPING_INTENT_PREFIX_RE.search(cleaned)
        if m:
            candidate = m.group(1).strip()
        elif re.search(r"(?:推荐|怎么选|哪款好|有卖吗|有货吗|多少钱)$", cleaned):
            candidate = cleaned

        if not candidate:
            return None

        # 如果中间有“用什么/配什么/买什么”等再分割
        if "配" in candidate and re.search(r"(?:配个|配一款|配什么)", candidate):
            candidate = re.split(r"配(?:个|一款|什么)?", candidate)[-1].strip()

        candidate = _TAIL_NOISE_RE.sub("", candidate).strip()
        # 多轮剥离前置形容词与量词
        for _ in range(3):
            new_cand = _LEAD_MODIFIER_RE.sub("", candidate).strip()
            if new_cand == candidate:
                break
            candidate = new_cand

        # 如果还带“适合...的XXX”，取“的”后面真正的主体名词
        if "的" in candidate:
            right = candidate.rsplit("的", 1)[-1].strip()
            if len(right) >= 2:
                candidate = right

        candidate = candidate.strip(" ，。！？?、")
        if not candidate or len(candidate) < 2 or len(candidate) > 16:
            return None
        if candidate in _ABSTRACT_NON_ENTITY_TERMS or candidate in _BROAD_CATEGORY_TERMS:
            return None
        if any(bad in candidate for bad in ("订单", "退货", "退款", "价保", "保价", "物流", "快递", "客服", "隐私", "画像")):
            return None
        return candidate

    def evaluate(
        self,
        query: str,
        extracted: Dict[str, Any],
        vision_info: Optional[Dict[str, Any]] = None,
        matched_single_sku_id: Optional[str] = None,
        has_locked_skus: bool = False,
        primary_intent_hint: Optional[str] = None,
    ) -> SupplyGateDecision:
        norm_q = _norm(query)

        # Layer 0: 视觉结果直判与非购物意图豁免
        if vision_info:
            v_scene = vision_info.get("scene_type")
            if v_scene == "out_of_catalog_product":
                entity = str(vision_info.get("recognized_item") or "图中商品")
                comps = self.kg.get_complementary_sub_categories(entity) if self.kg else []
                pills = [_COMPLEMENT_PILL_MAP[c] for c in comps if c in _COMPLEMENT_PILL_MAP][:3]
                return SupplyGateDecision(
                    coverage="out_of_catalog",
                    reason="vision_out_of_catalog",
                    requested_entity=entity,
                    complement_sub_categories=comps,
                    complement_pills=pills,
                    catalog_summary_zh=self.catalog_summary_zh,
                )
            if v_scene == "in_catalog_product":
                return SupplyGateDecision(
                    coverage="in_catalog",
                    reason="vision_in_catalog",
                    matched_sub_category=vision_info.get("sub_category"),
                    catalog_summary_zh=self.catalog_summary_zh,
                )
            if v_scene in ("non_product_or_blurry", "aftersales_evidence"):
                return SupplyGateDecision(
                    coverage="non_shopping",
                    reason=f"vision_{v_scene}",
                    catalog_summary_zh=self.catalog_summary_zh,
                )

        if primary_intent_hint in ("order_query", "aftersales_qa", "privacy_guard", "context_recall"):
            return SupplyGateDecision(
                coverage="non_shopping",
                reason=f"intent_{primary_intent_hint}",
                catalog_summary_zh=self.catalog_summary_zh,
            )

        if matched_single_sku_id or has_locked_skus:
            return SupplyGateDecision(
                coverage="in_catalog",
                reason="locked_sku",
                matched_sub_category=extracted.get("sub_category"),
                catalog_summary_zh=self.catalog_summary_zh,
            )

        # Layer 1: SSOT 封闭白名单直通
        sub_cat = extracted.get("sub_category")
        matched_subs = list(extracted.get("matched_sub_categories") or [])
        if sub_cat in self.valid_sub_categories or any(sc in self.valid_sub_categories for sc in matched_subs):
            return SupplyGateDecision(
                coverage="in_catalog",
                reason="ssot_sub_category_match",
                matched_sub_category=sub_cat or matched_subs[0],
                catalog_summary_zh=self.catalog_summary_zh,
            )

        # 防护：先检查是否为明确求购外部整机宿主设备（例如“买电脑”“想买台笔记本电脑”）
        # 避免 KG 的“17寸游戏本”场景词将“买电脑”拐去电脑包
        host_hit = self._is_explicit_external_host_request(norm_q)
        if host_hit:
            entity = self._extract_requested_entity(query) or host_hit
            comps = self.kg.get_complementary_sub_categories(f"{query} {entity}") if self.kg else []
            pills = [_COMPLEMENT_PILL_MAP[c] for c in comps if c in _COMPLEMENT_PILL_MAP][:3]
            return SupplyGateDecision(
                coverage="out_of_catalog",
                reason="external_host_device_request",
                requested_entity=entity,
                complement_sub_categories=comps,
                complement_pills=pills,
                catalog_summary_zh=self.catalog_summary_zh,
            )

        # 检查是否命中 KG 场景公理（如“刷酸翻车脸颊泛红”、“游泳水下听歌”）
        if self.kg is not None:
            scene_hits = self.kg.extract_scene_hits(query)
            if scene_hits:
                return SupplyGateDecision(
                    coverage="in_catalog",
                    reason="kg_scene_axiom_match",
                    catalog_summary_zh=self.catalog_summary_zh,
                )

        # 检查是否命中在售品牌、模糊词表或显式硬约束
        cue_hit = self._matches_in_catalog_brand_or_prototype(norm_q)
        if cue_hit or extracted.get("spec_constraints") or extracted.get("candidate_enum_sets"):
            return SupplyGateDecision(
                coverage="in_catalog",
                reason="brand_or_spec_match",
                catalog_summary_zh=self.catalog_summary_zh,
            )

        # 检查是否通过指代/量词+在售品类名进行售前库存/发货/规格追问（如“这款包有现货吗？一般从哪发货、几天能到”）
        if re.search(
            r"(?:这款|这个|这只|这件|这双|这根|这条|那款|那个|那只)(?:包|袋|线|裤)(?![含括装])",
            norm_q,
        ) or (
            any(len(c) >= 2 and c in norm_q for c in _IN_CATALOG_HEAD_CUES)
            and re.search(
                r"(?:有现货|现货|有货|发货|几天.{0,2}到|到货|包邮|多少钱|怎么卖|参数|尺寸|尺码|兼容|支持|哪款|这款|这个)",
                norm_q,
            )
        ):
            return SupplyGateDecision(
                coverage="in_catalog",
                reason="in_catalog_product_inquiry",
                catalog_summary_zh=self.catalog_summary_zh,
            )

        # Layer 2: 泛化探索 / 礼赠 / 目录问询 vs 开放世界未上架主体词
        for pat in _EXPLORE_PATTERNS:
            if pat.search(norm_q):
                return SupplyGateDecision(
                    coverage="ambiguous_explore",
                    reason="broad_explore_pattern",
                    catalog_summary_zh=self.catalog_summary_zh,
                )

        # 若明确询问某一级泛类目且无具体子类目词（如“推荐几款护肤品”、“看下3C数码”、“想买点衣服”）
        if any(bt in norm_q for bt in _BROAD_CATEGORY_TERMS) and not self._extract_requested_entity(query):
            return SupplyGateDecision(
                coverage="ambiguous_explore",
                reason="broad_category_explore",
                catalog_summary_zh=self.catalog_summary_zh,
            )

        entity = self._extract_requested_entity(query)
        if entity:
            # 再次核对提取出的实体是否恰好是泛类目词（如“推荐点护肤品”提取出了“护肤品”）
            if entity in _BROAD_CATEGORY_TERMS:
                return SupplyGateDecision(
                    coverage="ambiguous_explore",
                    reason="extracted_broad_category",
                    catalog_summary_zh=self.catalog_summary_zh,
                )
            # 原型兜底：若提取主体词恰好是某在售子类目的核心词子串（防止极端口语同义词误杀）
            for sc_name, proto_tokens in self.sub_prototype_tokens.items():
                if any(len(pt) >= 2 and (pt == entity or (len(entity) >= 3 and pt in entity)) for pt in proto_tokens):
                    return SupplyGateDecision(
                        coverage="in_catalog",
                        reason="prototype_rescue",
                        matched_sub_category=sc_name,
                        catalog_summary_zh=self.catalog_summary_zh,
                    )

            comps = self.kg.get_complementary_sub_categories(f"{query} {entity}") if self.kg else []
            pills = [_COMPLEMENT_PILL_MAP[c] for c in comps if c in _COMPLEMENT_PILL_MAP][:3]
            return SupplyGateDecision(
                coverage="out_of_catalog",
                reason="open_world_entity_out_of_catalog",
                requested_entity=entity,
                complement_sub_categories=comps,
                complement_pills=pills,
                catalog_summary_zh=self.catalog_summary_zh,
            )

        return SupplyGateDecision(
            coverage="non_shopping",
            reason="no_shopping_entity",
            catalog_summary_zh=self.catalog_summary_zh,
        )
