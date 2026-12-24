# -*- coding: utf-8 -*-
"""
领域知识图谱自动编译引擎 (app/reasoning/domain_kg.py)

架构定位（拒绝人工 SKU 配对枚举补丁）：
  从项目现有的四大单一真源 (SSOT) 与领域通用因果公理中全自动编译有向多关系知识图谱：
    1. data/spec_registry.json       -> 品类本体、18 个子类目、数值/枚举规格定义、范围 span、歧义消解规则
    2. data/ecommerce_catalog_60skus.json -> 动态 65 SKU 事实节点、价格梯度与实测规格松弛阶梯边 (RELAXES_TO)
    3. data/platform_rules.json      -> 平台 7 天无理由、15 天价保、运费险前置依赖合规图谱
    4. deterministic_engine.py       -> 产生式规则因果链与一票否决门禁结构
    5. 领域物理/使用场景/成分公理     -> 用户隐含需求场景 -> 物理/成分机制 -> 品类/规格约束/互斥排除（绝不硬编码 SKU）

当商品目录新增、下架或改价，或 platform_rules / spec_registry 变更时，重新编译即可自动更新全部实体与三元组，
零人工维护成本，彻底消除静态枚举补丁脆弱性。
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from app.config import settings
from app.reasoning.deterministic_engine import DeterministicInferenceEngine


# ==============================================================================
# 1. 基础数值与字符串规范化工具（与 validate_catalog.py / multimodal_rag.py 同源语义）
# ==============================================================================
def normalize_kg_text(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").lower().strip()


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
    if op == ">":
        if not (is_pure_number(actual) and is_pure_number(target)):
            return False
        return float(actual) > float(target) + 1e-9
    if op == "<":
        if not (is_pure_number(actual) and is_pure_number(target)):
            return False
        return float(actual) < float(target) - 1e-9
    if op == "==":
        if is_pure_number(actual) and is_pure_number(target):
            return abs(float(actual) - float(target)) <= 1e-9
        return actual == target
    if op == "!=":
        if is_pure_number(actual) and is_pure_number(target):
            return abs(float(actual) - float(target)) > 1e-9
        return actual != target
    if op == "in":
        return isinstance(target, (list, tuple, set, frozenset)) and actual in target
    raise ValueError(f"Unsupported KG comparison operator: {op!r}")


# ==============================================================================
# 2. 图谱核心数据结构：实体 (KGNode) 与三元组 (KGTriple)
# ==============================================================================
@dataclass(frozen=True)
class KGNode:
    node_id: str
    node_type: str
    label: str
    attrs: Dict[str, Any] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class KGTriple:
    head: str
    relation: str
    tail: str
    weight: float = 1.0
    metadata: Dict[str, Any] = field(default_factory=dict, compare=False)

    def as_tuple(self) -> Tuple[str, str, str]:
        return (self.head, self.relation, self.tail)


# ==============================================================================
# 3. 领域通用因果公理定义（场景 -> 机理 -> 约束/排斥，仅作用于概念与维度，严禁枚举 SKU）
# ==============================================================================
DOMAIN_SCENE_AXIOMS: List[Dict[str, Any]] = [
    # ---------- 3C 数码物理/场景公理 ----------
    {
        "scene_id": "scene:underwater_swimming",
        "label": "水下游泳/泳池训练场景",
        "keywords": ["游泳", "水下", "泳池", "水中", "水上运动", "不带手机游"],
        "mechanisms": [
            {
                "mech_id": "mech:bt_attenuates_in_water",
                "label": "2.4GHz蓝牙水下剧烈衰减机理：必须具备高等级防水与机内本地存储MP3离线播放",
                "implies_sub_categories": ["bone_conduction_earphone"],
                "implies_constraints": [
                    {"key": "storage_gb", "op": ">=", "value": 4},
                    {"key": "battery_mp3_h", "op": ">", "value": 0.0},
                ],
                "implies_enum_sets": {
                    "waterproof_rating": ["ip68", "ipx8"],
                },
            }
        ],
    },
    {
        "scene_id": "scene:open_ear_safety",
        "label": "开放式不入耳安全佩戴需求",
        "keywords": ["不入耳", "不堵耳朵", "开放式", "听到环境音", "护耳", "不塞耳道"],
        "mechanisms": [
            {
                "mech_id": "mech:bone_conduction_open_transducer",
                "label": "颞骨振动开放式传声机理：需骨传导佩戴形态，排除颈挂入耳式密闭堵耳",
                "implies_sub_categories": ["bone_conduction_earphone"],
                "implies_constraints": [
                    {"key": "wearing_type", "op": "==", "value": "bone_conduction"},
                ],
                "excluded_enums": {
                    "wearing_type": ["neckband_in_ear"],
                },
            }
        ],
    },
    {
        "scene_id": "scene:dorm_library_quiet_typing",
        "label": "宿舍/图书馆夜间静音码字场景",
        "keywords": ["图书馆敲代码", "夜间打字", "宿舍打字", "宿舍键盘", "不吵室友", "办公室静音", "宿舍敲代码", "图书馆用键盘"],
        "keyword_groups": [
            [["宿舍", "室友", "图书馆", "深夜", "夜间", "办公室"], ["安静", "不吵", "静音"], ["键盘", "打字", "码字", "敲代码", "轴"]],
            [["不吵", "静音", "怕吵"], ["室友"], ["键盘", "打字", "码字", "敲代码"]],
        ],
        "mechanisms": [
            {
                "mech_id": "mech:quiet_non_clicky_switch",
                "label": "发声机械结构降噪机理：禁用发声咔哒清脆青轴，优先线性轻柔/静音轴体",
                "implies_sub_categories": ["mechanical_keyboard"],
                "excluded_enums": {
                    "switch_type": ["clicky"],
                },
                "implies_enum_sets": {
                    "switch_type": ["linear", "tactile"],
                },
            }
        ],
    },
    {
        "scene_id": "scene:gaming_low_latency_compact_desk",
        "label": "小桌面无线低延迟电竞游戏场景",
        "keywords": ["无线低延迟", "打电竞", "打游戏不拖线", "小桌面无线", "低延迟电竞"],
        "mechanisms": [
            {
                "mech_id": "mech:low_latency_24g_compact",
                "label": "射频抗干扰与桌面人机工程机理：排除单模有线与高延迟纯蓝牙，需2.4G/三模无线",
                "implies_sub_categories": ["mechanical_keyboard"],
                "excluded_enums": {
                    "connectivity": ["wired", "bluetooth"],
                },
                "implies_enum_sets": {
                    "connectivity": ["2.4g", "triple_mode"],
                },
            }
        ],
    },
    {
        "scene_id": "scene:airline_portable_laptop_charge",
        "label": "差旅登机笔记本应急快充场景",
        "keywords": ["上飞机", "登机", "给笔记本充电的充电宝", "笔记本应急电源", "差旅带电脑充电"],
        "mechanisms": [
            {
                "mech_id": "mech:airline_100wh_pd_powerbank",
                "label": "民航锂电池安全规约与PD供电机理：20000mAh(<=100Wh)合规容量且输出功率>=45W支持笔记本PD协议",
                "implies_sub_categories": ["power_bank"],
                "implies_constraints": [
                    {"key": "capacity_mah", "op": ">=", "value": 20000},
                    {"key": "output_w", "op": ">=", "value": 45},
                ],
                "requires_soft_features": ["登机可带"],
            }
        ],
    },
    {
        "scene_id": "scene:4k_dual_monitor_workstation",
        "label": "高分多屏工作站高速外接扩展场景",
        "keywords": ["4k显示", "4k输出", "4k屏", "4k视频", "4k投屏", "4k60", "4k扩展", "4k显示器", "双屏", "8k", "高速传大文件", "视频剪辑扩展坞", "多屏异显"],
        "keyword_groups": [
            [["4k"], ["显示器", "双屏", "扩展坞", "拓展坞", "投屏", "外接", "输出", "视频剪辑", "刷新率"]],
        ],
        "mechanisms": [
            {
                "mech_id": "mech:high_bandwidth_usb_protocol",
                "label": "视频流与PCIe数据带宽需求机理：需至少10Gbps(USB3.2 Gen2)或40Gbps(雷电4)协议，排除低速USB2.0/5Gbps",
                "implies_sub_categories": ["usb_hub_cable"],
                "implies_enum_sets": {
                    "protocol": ["usb3.2gen2", "thunderbolt4"],
                },
                "excluded_enums": {
                    "protocol": ["usb2.0", "usb3.0"],
                },
            }
        ],
    },
    {
        "scene_id": "scene:long_flight_commute_anc",
        "label": "长途航班/高铁深降噪通勤场景",
        "keywords": ["坐飞机", "长途航班", "高铁通勤", "飞机引擎声", "深度降噪长续航"],
        "mechanisms": [
            {
                "mech_id": "mech:deep_anc_long_battery",
                "label": "低频引擎噪声主动反相抵消机理：降噪深度>=40dB且续航>=45小时",
                "implies_sub_categories": ["nc_headphones"],
                "implies_constraints": [
                    {"key": "anc_db", "op": ">=", "value": 40},
                    {"key": "battery_h", "op": ">=", "value": 45},
                ],
            }
        ],
    },
    {
        "scene_id": "scene:multi_device_laptop_travel",
        "label": "差旅轻装同充笔记本与手机场景",
        "keywords": ["笔记本手机同充", "出差少带几个头", "同时充电脑和手机", "多设备快充头"],
        "mechanisms": [
            {
                "mech_id": "mech:gan_multiport_pd",
                "label": "氮化镓高功率密度动态分流机理：功率>=65W且至少双口/多口并行输出",
                "implies_sub_categories": ["gan_charger"],
                "implies_constraints": [
                    {"key": "power_w", "op": ">=", "value": 65},
                    {"key": "ports", "op": ">=", "value": 2},
                ],
            }
        ],
    },
    {
        "scene_id": "scene:17inch_gaming_laptop_protection",
        "label": "大型游戏本防摔保护携带场景",
        "keywords": ["拯救者", "rog游戏本", "17寸游戏本", "大游戏本装包", "保护大笔记本"],
        "mechanisms": [
            {
                "mech_id": "mech:large_padded_sleeve",
                "label": "大尺寸机箱防跌落吸能机理：包体兼容性>=17寸且含防震气囊保护",
                "implies_sub_categories": ["laptop_bag"],
                "implies_constraints": [
                    {"key": "screen_size", "op": ">=", "value": 17.0},
                ],
                "requires_soft_features": ["防震"],
            }
        ],
    },
    # ---------- 服饰户外物理公理 ----------
    {
        "scene_id": "scene:heavy_rain_alpine_hike",
        "label": "高海拔暴雨徒步轻量化防护场景",
        "keywords": ["暴雨徒步", "高海拔徒步", "爬山遇暴雨", "重装暴雨防护", "高山冲锋"],
        "mechanisms": [
            {
                "mech_id": "mech:high_hydrostatic_head_lightweight",
                "label": "暴雨静水压阻渗与负重平衡机理：静水压防水指数>=10000mm且整衣轻量化<=300g",
                "implies_sub_categories": ["windbreaker"],
                "implies_constraints": [
                    {"key": "waterproof_mm", "op": ">=", "value": 10000},
                    {"key": "weight_g", "op": "<=", "value": 300},
                ],
            }
        ],
    },
    {
        "scene_id": "scene:outdoor_abrasion_loose_trail",
        "label": "户外山野防刮宽松机能裤装场景",
        "keywords": ["户外山野防刮", "徒步防刮裤", "户外宽松防撕裂", "山野机能裤"],
        "mechanisms": [
            {
                "mech_id": "mech:ripstop_nylon_loose",
                "label": "织物抗撕裂与关节大跨步活动度机理：选用防撕裂尼龙面料且宽松阔腿版型",
                "implies_sub_categories": ["cargo_pants"],
                "implies_constraints": [
                    {"key": "material", "op": "==", "value": "nylon"},
                    {"key": "fit", "op": "==", "value": "loose"},
                ],
            }
        ],
    },
    {
        "scene_id": "scene:autumn_layer_breathable_tee",
        "label": "夏季通勤不透肉耐穿重磅打底T恤场景",
        "keywords": ["不透肉白t", "防凸点短袖", "领口不垮重磅t恤", "耐洗不透的短袖"],
        "mechanisms": [
            {
                "mech_id": "mech:heavy_combed_cotton_opacity",
                "label": "纱线密织遮蔽与罗纹加固机理：面料克重>=240g/㎡避免透光与领口松垮",
                "implies_sub_categories": ["tshirt"],
                "implies_constraints": [
                    {"key": "fabric_weight_gm2", "op": ">=", "value": 240},
                ],
            }
        ],
    },
    # ---------- 美妆成分与皮肤科学公理 ----------
    {
        "scene_id": "scene:post_acid_barrier_repair",
        "label": "刷酸翻车/换季泛红屏障修护场景",
        "keywords": ["刷酸翻车", "脸颊泛红", "屏障受损", "皮肤刺痛泛红", "烂脸维稳", "换季泛红刺痛"],
        "mechanisms": [
            {
                "mech_id": "mech:lipid_soothing_no_exfoliant",
                "label": "角质屏障受损禁忌机理：严禁继续水杨酸角质剥脱(禁用含水杨酸产品/棉片)，需补充神经酰胺NP/泛醇B5/依克多因修护脂质屏障",
                "implies_sub_categories": ["facial_cream", "b5_serum"],
                "excluded_sub_categories": ["salicylic_pads"],
                "excluded_enums": {
                    "key_ingredient": ["salicylic_acid"],
                },
                "implies_enum_sets": {
                    "key_ingredient": ["ceramide_np", "vitamin_b5", "ectoin"],
                },
                "requires_soft_features": ["修护屏障"],
            }
        ],
    },
    {
        "scene_id": "scene:dry_sensitive_barrier_cream",
        "label": "干性敏感肌深层修护锁水场景",
        "keywords": ["干敏皮", "干敏肌急救", "干皮换季爆皮泛红", "干性敏感肌面霜"],
        "mechanisms": [
            {
                "mech_id": "mech:ceramide_b5_occlusive_repair",
                "label": "干敏肌脂质补充机理：锁定干敏肌专用配方(dry_sensitive)并排除控油水杨酸",
                "implies_sub_categories": ["facial_cream"],
                "implies_constraints": [
                    {"key": "skin_type", "op": "==", "value": "dry_sensitive"},
                ],
                "excluded_enums": {
                    "key_ingredient": ["salicylic_acid"],
                },
            }
        ],
    },
    {
        "scene_id": "scene:beginner_acid_tolerance",
        "label": "油痘闭口新手温和建立刷酸耐受场景",
        "keywords": ["新手刷酸", "刚学刷酸", "怕高浓度刺激去闭口", "温和去闭口建立耐受"],
        "mechanisms": [
            {
                "mech_id": "mech:low_concentration_bha_tolerance",
                "label": "角质渗透梯度耐受机理：新手应选用浓度<=1.0%的低浓度水杨酸，规避2.0%高浓度灼伤刺激",
                "implies_sub_categories": ["salicylic_pads"],
                "implies_constraints": [
                    {"key": "concentration_pct", "op": "<=", "value": 1.0},
                ],
            }
        ],
    },
    {
        "scene_id": "scene:tropical_beach_uv_protection",
        "label": "海边/军训全天强紫外线防晒场景",
        "keywords": ["海边暴晒", "军训防晒", "全天户外暴晒", "高原防晒", "热带海岛暴晒"],
        "keyword_groups": [
            [["海边", "军训", "高原", "海岛", "暴晒", "户外长时间"], ["防晒", "紫外线", "晒黑", "spf"]],
        ],
        "mechanisms": [
            {
                "mech_id": "mech:broad_spectrum_spf50_pa4",
                "label": "UVB红斑与UVA光老化全波段阻隔机理：需SPF>=50且最高等级PA++++防护",
                "implies_sub_categories": ["sunscreen"],
                "implies_constraints": [
                    {"key": "spf", "op": ">=", "value": 50},
                    {"key": "pa", "op": "==", "value": "pa_plus_plus_plus_plus"},
                ],
            }
        ],
    },
    {
        "scene_id": "scene:post_sunscreen_gentle_removal",
        "label": "高倍防晒晚间温和卸除清洁场景",
        "keywords": ["洗防晒", "卸除防晒", "洗掉防晒", "涂防晒后温和洁面", "不用额外卸妆油洗防晒"],
        "mechanisms": [
            {
                "mech_id": "mech:amino_surfactant_washoff",
                "label": "表活温和兼溶防晒膜机理：选用明确具备可卸防晒能力的氨基酸洁面，不伤皮肤屏障",
                "implies_sub_categories": ["amino_cleanser"],
                "requires_soft_features": ["可卸防晒"],
            }
        ],
    },
    # ---------- 扩展类目物理与护肤公理 ----------
    {
        "scene_id": "scene:triathlon_swimming_watch",
        "label": "铁人三项/泳池训练长续航智能手表场景",
        "keywords": ["游泳戴的手表", "泳池运动手表", "铁三手表", "两周不充电运动手表", "5atm运动手表"],
        "mechanisms": [
            {
                "mech_id": "mech:5atm_long_endurance_watch",
                "label": "水压密封与低功耗GNSS续航机理：防水等级>=5ATM且续航>=10天",
                "implies_sub_categories": ["smart_watch"],
                "implies_constraints": [
                    {"key": "waterproof_atm", "op": ">=", "value": 5},
                    {"key": "battery_days", "op": ">=", "value": 10},
                ],
            }
        ],
    },
    {
        "scene_id": "scene:lightweight_esports_mouse",
        "label": "FPS轻量化无线低延迟电竞鼠标场景",
        "keywords": ["打fps轻鼠标", "不累手无线鼠标", "低延迟电竞鼠标", "无线游戏鼠标", "轻量无线鼠标"],
        "keyword_groups": [
            [["fps", "打游戏", "电竞", "吃鸡"], ["轻", "不累手", "轻量化"], ["鼠标"]],
        ],
        "mechanisms": [
            {
                "mech_id": "mech:ultralight_high_dpi_wireless",
                "label": "手腕惯量控制与光学传感器追踪机理：整重<=65g且支持2.4G/三模无线高DPI",
                "implies_sub_categories": ["wireless_mouse"],
                "implies_constraints": [
                    {"key": "weight_g", "op": "<=", "value": 65},
                    {"key": "dpi", "op": ">=", "value": 12000},
                ],
                "excluded_enums": {
                    "connectivity": ["wired", "bluetooth"],
                },
            }
        ],
    },
    {
        "scene_id": "scene:summer_commute_uv_jacket",
        "label": "盛夏强紫外线通勤轻薄防晒衣场景",
        "keywords": ["夏天骑车防晒衣", "冰丝透气防晒服", "户外高倍防晒衣", "轻量防晒外套"],
        "mechanisms": [
            {
                "mech_id": "mech:upf50_breathable_ultralight",
                "label": "原纱抗UV与热湿交换透气机理：防晒指数UPF>=50且整衣轻量化<=160g",
                "implies_sub_categories": ["sun_protection_clothing"],
                "implies_constraints": [
                    {"key": "upf", "op": ">=", "value": 50},
                    {"key": "weight_g", "op": "<=", "value": 160},
                ],
            }
        ],
    },
    {
        "scene_id": "scene:post_acid_soothing_toner",
        "label": "刷酸后舒缓补水爽肤水维稳场景",
        "keywords": ["刷酸后拍什么水", "泛红湿敷水", "敏肌维稳爽肤水", "不含酸的修护水"],
        "mechanisms": [
            {
                "mech_id": "mech:alcohol_acid_free_soothing_toner",
                "label": "角质受损后无刺激补水锁水机理：禁用含水杨酸成分，优先神经酰胺/B5/依克多因湿敷水",
                "implies_sub_categories": ["toner_lotion"],
                "excluded_enums": {
                    "key_ingredient": ["salicylic_acid"],
                },
                "implies_enum_sets": {
                    "key_ingredient": ["ceramide_np", "vitamin_b5", "ectoin", "hyaluronic_acid"],
                },
            }
        ],
    },
]

# 有序枚举松弛序（其余类别枚举直接以 1 跳松弛至 ANY）
ORDERED_ENUM_RELAXATIONS: Dict[Tuple[str, str], List[str]] = {
    ("sunscreen", "pa"): [
        "pa_plus_plus_plus_plus",
        "pa_plus_plus_plus",
        "pa_plus_plus",
        "pa_plus",
    ],
    ("usb_hub_cable", "protocol"): [
        "thunderbolt4",
        "usb3.2gen2",
        "usb3.0",
        "usb2.0",
    ],
    ("cargo_pants", "fit"): [
        "loose",
        "regular",
        "slim",
    ],
}

# 外部未上架宿主商品 -> 在售配套子类目关联公理 (COMPLEMENT_OF)
EXTERNAL_COMPLEMENT_AXIOMS: List[Dict[str, Any]] = [
    {
        "host_id": "external:laptop_pc",
        "label": "笔记本/台式电脑",
        "keywords": ["笔记本电脑", "游戏本", "台式机", "台式电脑", "macbook", "笔记本", "电脑"],
        "complements": ["laptop_bag", "gan_charger", "usb_hub_cable", "mechanical_keyboard", "wireless_mouse"],
    },
    {
        "host_id": "external:smartphone",
        "label": "智能手机",
        "keywords": ["智能手机", "iphone", "华为手机", "小米手机", "手机"],
        "complements": ["gan_charger", "power_bank", "nc_headphones", "bone_conduction_earphone"],
    },
    {
        "host_id": "external:tablet",
        "label": "平板电脑",
        "keywords": ["ipad", "平板电脑", "平板"],
        "complements": ["gan_charger", "power_bank", "usb_hub_cable", "laptop_bag"],
    },
    {
        "host_id": "external:camera",
        "label": "相机/无人机",
        "keywords": ["微单", "单反", "无人机", "相机"],
        "complements": ["power_bank", "usb_hub_cable"],
    },
    {
        "host_id": "external:makeup",
        "label": "彩妆用品",
        "keywords": ["粉底液", "口红", "眼影", "气垫", "遮瑕", "彩妆"],
        "complements": ["amino_cleanser", "facial_cream", "lip_balm", "sunscreen"],
    },
    {
        "host_id": "external:outdoor_gear",
        "label": "户外运动大件",
        "keywords": ["公路自行车", "自行车", "山地车", "跑鞋", "运动鞋", "登山鞋", "帐篷", "露营"],
        "complements": ["windbreaker", "sun_protection_clothing", "cargo_pants", "sunscreen", "bone_conduction_earphone"],
    },
]


# ==============================================================================
# 4. 领域知识图谱与自动编译器
# ==============================================================================
class HuigouDomainKG:
    """领域知识图谱数据结构：支持实体检索、三元组导出、子图邻接查询、动态规格满足度检查。"""

    def __init__(self) -> None:
        self.nodes: Dict[str, KGNode] = {}
        self.triples: List[KGTriple] = []
        self._triple_keys: Set[Tuple[str, str, str]] = set()
        self.out_edges: Dict[str, List[KGTriple]] = defaultdict(list)
        self.in_edges: Dict[str, List[KGTriple]] = defaultdict(list)

        # 结构化运行时索引（均从 SSOT 动态编译填充，零手动硬编码）
        self.spec_registry: Dict[str, Any] = {}
        self.catalog: List[Dict[str, Any]] = []
        self.sku_by_id: Dict[str, Dict[str, Any]] = {}
        self.skus_by_sub: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        self.sub_price_bounds: Dict[str, Tuple[float, float]] = {}
        self.sub_price_ladder: Dict[str, List[float]] = {}
        self.spec_value_ladder: Dict[Tuple[str, str], List[Any]] = {}
        self.scene_axioms: Dict[str, Dict[str, Any]] = {}
        self.mechanism_axioms: Dict[str, Dict[str, Any]] = {}
        self.external_complements: List[Dict[str, Any]] = []
        self.platform_rules: List[Dict[str, Any]] = []
        self.det_engine: Optional[DeterministicInferenceEngine] = None
        self.policy_graph_adjacency: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    def get_complementary_sub_categories(self, query_or_entity: str) -> List[str]:
        """依据 KG COMPLEMENT_OF 配套边，返回外部未上架宿主商品关联的在售配套子类目列表。"""
        norm = normalize_kg_text(query_or_entity)
        if not norm:
            return []
        valid_subs = set((self.spec_registry.get("sub_categories") or {}).keys())
        matched: List[str] = []
        for item in self.external_complements:
            for kw in item.get("keywords", []):
                if normalize_kg_text(kw) in norm:
                    for sc in item.get("complements", []):
                        if sc in valid_subs and sc not in matched:
                            matched.append(sc)
                    break
        return matched

    def add_node(self, node: KGNode) -> None:
        self.nodes[node.node_id] = node

    def add_triple(self, triple: KGTriple) -> None:
        key = triple.as_tuple()
        if key in self._triple_keys:
            return
        self._triple_keys.add(key)
        self.triples.append(triple)
        self.out_edges[triple.head].append(triple)
        self.in_edges[triple.tail].append(triple)

    def neighbors(self, node_id: str, relation: Optional[str] = None) -> List[KGTriple]:
        edges = self.out_edges.get(node_id, [])
        if relation is None:
            return list(edges)
        return [e for e in edges if e.relation == relation]

    def incoming(self, node_id: str, relation: Optional[str] = None) -> List[KGTriple]:
        edges = self.in_edges.get(node_id, [])
        if relation is None:
            return list(edges)
        return [e for e in edges if e.relation == relation]

    def export_triples(self) -> List[Tuple[str, str, str]]:
        return [t.as_tuple() for t in self.triples]

    def get_stats(self) -> Dict[str, Any]:
        node_types: Dict[str, int] = defaultdict(int)
        for n in self.nodes.values():
            node_types[n.node_type] += 1
        rel_counts: Dict[str, int] = defaultdict(int)
        for t in self.triples:
            rel_counts[t.relation] += 1
        return {
            "total_nodes": len(self.nodes),
            "total_triples": len(self.triples),
            "node_types": dict(sorted(node_types.items())),
            "relation_types": dict(sorted(rel_counts.items())),
            "sku_count": len(self.catalog),
            "sub_category_count": len(self.spec_registry.get("sub_categories", {})),
            "scene_count": len(self.scene_axioms),
            "mechanism_count": len(self.mechanism_axioms),
        }

    # ------------------------------------------------------------------
    # 动态规格元信息、弛豫邻阶与商品满足性校验
    # ------------------------------------------------------------------
    def get_spec_meta(self, sub_category: Optional[str], key: str) -> Dict[str, Any]:
        if key == "final_price":
            p_min, p_max = self.sub_price_bounds.get(sub_category or "", (10.0, 3000.0))
            return {
                "type": "number",
                "integer": False,
                "unit": "元",
                "op": "<=",
                "label": "到手价格",
                "range": [p_min, p_max],
            }
        if not sub_category:
            return {}
        return dict(
            self.spec_registry.get("sub_categories", {})
            .get(sub_category, {})
            .get("specs", {})
            .get(key, {})
        )

    def get_spec_span(self, sub_category: Optional[str], key: str) -> float:
        meta = self.get_spec_meta(sub_category, key)
        rng = meta.get("range")
        if isinstance(rng, (list, tuple)) and len(rng) == 2:
            span = float(rng[1]) - float(rng[0])
            if span > 1e-9:
                return span
        if key == "final_price":
            p_min, p_max = self.sub_price_bounds.get(sub_category or "", (0.0, 500.0))
            return max(float(p_max) - float(p_min), 50.0)
        return 1.0

    def compute_constraint_deficit(
        self,
        sub_category: Optional[str],
        key: str,
        op: str,
        target_val: Any,
        actual_val: Any,
    ) -> float:
        """
        计算单个约束在具体实测值上的归一化违约度 deficit_i / span_i（严格对齐 spec_registry 与 Closeness 定义）。
        满足约束返回 0.0；缺失 (None) 返回不确定性罚项 0.55；枚举不满足返回 1.0。
        """
        if actual_val is None:
            return 0.55
        if compare_spec_value(actual_val, op, target_val):
            return 0.0
        meta = self.get_spec_meta(sub_category, key)
        if meta.get("type") == "number" or key == "final_price":
            if not (is_pure_number(target_val) and is_pure_number(actual_val)):
                return 1.0
            t_f = float(target_val)
            a_f = float(actual_val)
            span = self.get_spec_span(sub_category, key)
            if op in (">=", ">"):
                raw_def = max(0.0, t_f - a_f)
            elif op in ("<=", "<"):
                raw_def = max(0.0, a_f - t_f)
            else:
                raw_def = abs(a_f - t_f)
            return round(raw_def / max(span, 1e-9), 6)

        # 有序枚举可按序距归一化，无序枚举记 0.85
        order = ORDERED_ENUM_RELAXATIONS.get((sub_category or "", key))
        if order and target_val in order and actual_val in order:
            idx_t = order.index(target_val)
            idx_a = order.index(actual_val)
            return round(abs(idx_a - idx_t) / max(len(order) - 1, 1), 6)
        return 0.85

    def compute_sku_total_deficit(
        self,
        sku: Dict[str, Any],
        initial_constraints: Dict[str, Tuple[str, Any]],
        initial_max_price: Optional[float],
    ) -> float:
        """计算某个 SKU 相对于用户原始（未松弛前）全部约束的累计归一化损失。"""
        sub_cat = sku.get("sub_category")
        total = 0.0
        if initial_max_price is not None:
            total += self.compute_constraint_deficit(
                sub_cat, "final_price", "<=", initial_max_price, sku.get("final_price")
            )
        specs = sku.get("specs", {})
        for k, (op, val) in initial_constraints.items():
            total += self.compute_constraint_deficit(sub_cat, k, op, val, specs.get(k))
        return round(total, 6)

    def check_sku_satisfies(
        self,
        sku: Dict[str, Any],
        sub_category: Optional[str] = None,
        candidate_sub_categories: Sequence[str] = (),
        excluded_sub_categories: Sequence[str] = (),
        max_price: Optional[float] = None,
        constraints: Optional[Dict[str, Tuple[str, Any]]] = None,
        candidate_enum_sets: Optional[Dict[str, Sequence[str]]] = None,
        excluded_specs: Optional[Dict[str, Sequence[Any]]] = None,
        required_soft_features: Sequence[str] = (),
        require_soft_strict: bool = False,
        strict_null: bool = True,
    ) -> bool:
        sc = sku.get("sub_category")
        if sc in excluded_sub_categories:
            return False
        if sub_category and sc != sub_category:
            return False
        if not sub_category and candidate_sub_categories and sc not in candidate_sub_categories:
            return False

        if max_price is not None:
            fp = sku.get("final_price")
            if not is_pure_number(fp) or float(fp) > float(max_price) + 1e-9:
                return False

        specs = sku.get("specs", {}) or {}

        # 否定排除项
        if excluded_specs:
            for ek, ex_vals in excluded_specs.items():
                if specs.get(ek) in ex_vals:
                    return False

        # 候选枚举集（如 waterproof_rating in [ip68, ipx8]）
        if candidate_enum_sets:
            for ek, allowed in candidate_enum_sets.items():
                if not allowed:
                    continue
                if specs.get(ek) not in allowed:
                    return False

        # 硬规格约束
        if constraints:
            for k, (op, tgt) in constraints.items():
                actual = specs.get(k)
                if actual is None:
                    if strict_null:
                        return False
                    continue
                if not compare_spec_value(actual, op, tgt):
                    return False

        # 软特征需求
        if require_soft_strict and required_soft_features:
            blob = normalize_kg_text(
                sku.get("title", "") + " " + " ".join(str(x) for x in sku.get("highlights", []))
            )
            for feat in required_soft_features:
                if normalize_kg_text(feat) not in blob:
                    return False

        return True

    def count_soft_feature_matches(self, sku: Dict[str, Any], features: Sequence[str]) -> Tuple[int, int]:
        if not features:
            return 0, 0
        blob = normalize_kg_text(
            sku.get("title", "") + " " + " ".join(str(x) for x in sku.get("highlights", []))
        )
        matched = sum(1 for f in features if normalize_kg_text(f) in blob)
        return matched, len(features) - matched

    def count_null_constrained_specs(
        self, sku: Dict[str, Any], constraints: Dict[str, Tuple[str, Any]]
    ) -> int:
        specs = sku.get("specs", {}) or {}
        return sum(1 for k in constraints if specs.get(k) is None)

    def next_relaxation_targets(
        self,
        sub_category: str,
        key: str,
        op: str,
        current_target: Any,
    ) -> List[Tuple[Any, float]]:
        """
        沿知识图谱编译出的 `RELAXES_TO` 实测阶梯给出单步合理松弛目标及归一化步进代价值。
        返回 [(new_target_value, delta_normalized_cost), ...]，按一步邻近阶梯给出，避免跨跳遗漏中间最优解。
        """
        if key == "final_price":
            ladder = self.sub_price_ladder.get(sub_category, [])
            cur = float(current_target)
            looser = [p for p in ladder if p > cur + 1e-9]
            if not looser:
                return []
            nxt = looser[0]
            span = self.get_spec_span(sub_category, "final_price")
            return [(nxt, round((nxt - cur) / max(span, 1e-9), 6))]

        meta = self.get_spec_meta(sub_category, key)
        if not meta:
            return []

        if meta.get("type") == "number":
            ladder = self.spec_value_ladder.get((sub_category, key), [])
            if not is_pure_number(current_target):
                return [("ANY", 0.9)]
            cur = float(current_target)
            span = self.get_spec_span(sub_category, key)
            if op in (">=", ">"):
                # ladder 降序排列
                looser = [v for v in ladder if float(v) < cur - 1e-9]
                if not looser:
                    return [("ANY", 0.5)] if meta.get("nullable") else []
                nxt = looser[0]
                return [(nxt, round((cur - float(nxt)) / max(span, 1e-9), 6))]
            if op in ("<=", "<"):
                # ladder 升序排列
                looser = [v for v in ladder if float(v) > cur + 1e-9]
                if not looser:
                    return [("ANY", 0.5)] if meta.get("nullable") else []
                nxt = looser[0]
                return [(nxt, round((float(nxt) - cur) / max(span, 1e-9), 6))]
            # op == "=="
            return [("ANY", 0.85)]

        # enum 类型：优先按有序表步进，无序则直接放宽至 ANY
        order = ORDERED_ENUM_RELAXATIONS.get((sub_category, key))
        if order and current_target in order:
            idx = order.index(current_target)
            if idx + 1 < len(order):
                return [(order[idx + 1], round(1.0 / max(len(order) - 1, 1), 6))]
        return [("ANY", 0.85)]

    @staticmethod
    def _is_keyword_negated(norm_q: str, start_idx: int) -> bool:
        if start_idx <= 0:
            return False
        prefix = norm_q[max(0, start_idx - 7) : start_idx]
        # 若紧邻数值比较词如“不超过/不少于”不视作否定
        if re.search(r"(?:不超过|不少于|不低于|不高于)\s*$", prefix):
            return False
        return bool(
            re.search(
                r"(?:平时不|从不|很少|不用|不要|并非|不是|不买|不选|无需|不需要|不打算|不|没|别)\s*[去玩用想买看选的]?\s*$",
                prefix,
            )
        )

    def _matches_scene_axiom(self, norm_q: str, ax: Dict[str, Any]) -> bool:
        for kw in ax.get("keywords", []):
            kw_norm = normalize_kg_text(kw)
            if not kw_norm:
                continue
            for m in re.finditer(re.escape(kw_norm), norm_q):
                # 对“4k预算/4k以内”等货币语境做额外保护
                if kw_norm.startswith("4k") and re.search(r"^4k\s*(?:预算|以内|以下|左右|块|元)", norm_q[m.start() :]):
                    continue
                if not self._is_keyword_negated(norm_q, m.start()):
                    return True
        for group in ax.get("keyword_groups", []):
            if not isinstance(group, (list, tuple)) or not group:
                continue
            group_ok = True
            for slot_terms in group:
                slot_matched = False
                for term in slot_terms:
                    t_norm = normalize_kg_text(term)
                    if not t_norm:
                        continue
                    for m in re.finditer(re.escape(t_norm), norm_q):
                        if t_norm == "4k" and re.search(r"^4k\s*(?:预算|以内|以下|左右|块|元)", norm_q[m.start() :]):
                            continue
                        if not self._is_keyword_negated(norm_q, m.start()):
                            slot_matched = True
                            break
                    if slot_matched:
                        break
                if not slot_matched:
                    group_ok = False
                    break
            if group_ok:
                return True
        return False

    def extract_scene_hits(
        self,
        query: str,
        sub_category: Optional[str] = None,
        matched_sub_categories: Optional[List[str]] = None,
    ) -> List[str]:
        norm_q = normalize_kg_text(query)
        hits: List[str] = []
        active_subs: Set[str] = set()
        if sub_category:
            active_subs.add(sub_category)
        for sc in matched_sub_categories or []:
            if sc:
                active_subs.add(sc)

        for scene_id, ax in self.scene_axioms.items():
            if not self._matches_scene_axiom(norm_q, ax):
                continue
            if active_subs:
                mechs = ax.get("mechanisms") or []
                implied_subs: set[str] = set()
                for m in mechs:
                    implied_subs.update(m.get("implies_sub_categories") or [])
                # 若用户已显式指定了其他子类目且与场景目标类目无交集，禁止跨类目误触发
                if implied_subs and not (active_subs & implied_subs):
                    continue
            if scene_id not in hits:
                hits.append(scene_id)
        return hits

    def detect_ambiguous_hits(self, query: str) -> List[str]:
        norm_q = normalize_kg_text(query)
        hits: List[str] = []
        ambig = self.spec_registry.get("ambiguous_terms", {})
        for term in sorted(ambig.keys(), key=len, reverse=True):
            if normalize_kg_text(term) in norm_q:
                hits.append(term)
        return hits


class HuigouDomainKGCompiler:
    """自动图谱编译器：读取 SSOT 数据与公理，全自动构建 `HuigouDomainKG`。"""

    @classmethod
    def compile_default(cls) -> HuigouDomainKG:
        spec_registry = json.loads(settings.spec_registry_path.read_text(encoding="utf-8"))
        catalog = json.loads(settings.catalog_path.read_text(encoding="utf-8"))
        platform_rules_path = settings.spec_registry_path.parent / "platform_rules.json"
        platform_rules = (
            json.loads(platform_rules_path.read_text(encoding="utf-8"))
            if platform_rules_path.exists()
            else []
        )
        return cls.compile_from_sources(
            spec_registry=spec_registry,
            catalog=catalog,
            platform_rules=platform_rules,
            det_engine=DeterministicInferenceEngine(),
        )

    @classmethod
    def compile_from_sources(
        cls,
        spec_registry: Dict[str, Any],
        catalog: Sequence[Dict[str, Any]],
        platform_rules: Optional[Sequence[Dict[str, Any]]] = None,
        det_engine: Optional[DeterministicInferenceEngine] = None,
    ) -> HuigouDomainKG:
        kg = HuigouDomainKG()
        kg.spec_registry = spec_registry
        kg.catalog = list(catalog)
        kg.platform_rules = list(platform_rules or [])
        kg.det_engine = det_engine or DeterministicInferenceEngine()

        # ------------------------------------------------------------------
        # Step 1: 编译 spec_registry 本体层（Category / SubCategory / SpecDim / Enum / Soft / Ambiguous）
        # ------------------------------------------------------------------
        for cat_id, sub_list in (spec_registry.get("categories") or {}).items():
            c_node_id = f"cat:{cat_id}"
            kg.add_node(KGNode(c_node_id, "Category", cat_id))
            for sc in sub_list:
                kg.add_triple(KGTriple(f"sub:{sc}", "BELONGS_TO_CATEGORY", c_node_id))

        for sub_id, sub_meta in (spec_registry.get("sub_categories") or {}).items():
            sub_node_id = f"sub:{sub_id}"
            kg.add_node(
                KGNode(
                    sub_node_id,
                    "SubCategory",
                    sub_meta.get("display_label", sub_id),
                    {"category": sub_meta.get("category"), "zh_aliases": sub_meta.get("zh_aliases", [])},
                )
            )
            cat_id = sub_meta.get("category")
            if cat_id:
                kg.add_node(KGNode(f"cat:{cat_id}", "Category", cat_id))
                kg.add_triple(KGTriple(sub_node_id, "BELONGS_TO_CATEGORY", f"cat:{cat_id}"))

            # Soft constraints vocabulary
            for sf in sub_meta.get("soft_constraints", []):
                sf_id = f"feat:{sf}"
                kg.add_node(KGNode(sf_id, "SoftFeature", sf))
                kg.add_triple(KGTriple(sub_node_id, "SUPPORTS_SOFT_FEATURE", sf_id))

            # Specs dimension definitions
            for spec_key, s_meta in (sub_meta.get("specs") or {}).items():
                dim_id = f"dim:{sub_id}:{spec_key}"
                kg.add_node(
                    KGNode(
                        dim_id,
                        "SpecDimension",
                        s_meta.get("label", spec_key),
                        dict(s_meta),
                    )
                )
                kg.add_triple(KGTriple(sub_node_id, "HAS_SPEC_DIM", dim_id))

                if s_meta.get("type") == "enum":
                    dlabels = s_meta.get("display_labels", {})
                    for enum_val in s_meta.get("vocabulary", []):
                        ev_id = f"enum:{sub_id}:{spec_key}:{enum_val}"
                        kg.add_node(
                            KGNode(
                                ev_id,
                                "EnumValue",
                                dlabels.get(enum_val, enum_val),
                                {"sub_category": sub_id, "spec_key": spec_key, "value": enum_val},
                            )
                        )
                        kg.add_triple(KGTriple(dim_id, "HAS_VOCAB_VALUE", ev_id))

        # Ambiguous terms nodes
        for term, ameta in (spec_registry.get("ambiguous_terms") or {}).items():
            am_id = f"ambig:{term}"
            scope = ameta.get("scope", "")
            kg.add_node(KGNode(am_id, "AmbiguousTerm", term, dict(ameta)))
            for cand in ameta.get("candidates", []):
                if scope == "sub_category":
                    kg.add_triple(
                        KGTriple(am_id, "DISAMBIGUATES_TO", f"sub:{cand}", metadata={"action": ameta.get("action")})
                    )
                elif "." in scope:
                    sc, sk = scope.split(".", 1)
                    kg.add_triple(
                        KGTriple(
                            am_id,
                            "DISAMBIGUATES_TO",
                            f"enum:{sc}:{sk}:{cand}",
                            metadata={"action": ameta.get("action"), "candidate": cand},
                        )
                    )

        # ------------------------------------------------------------------
        # Step 2: 从动态 Catalog 编译全部 SKU 事实节点、卖点边与价格/规格阶梯
        # ------------------------------------------------------------------
        sub_prices: Dict[str, Set[float]] = defaultdict(set)
        sub_spec_vals: Dict[Tuple[str, str], Set[Any]] = defaultdict(set)

        for sku in kg.catalog:
            sid = sku["sku_id"]
            sub_id = sku.get("sub_category", "unknown")
            fp = float(sku.get("final_price", 0.0))
            kg.sku_by_id[sid] = sku
            kg.skus_by_sub[sub_id].append(sku)
            sub_prices[sub_id].add(fp)

            sku_node_id = f"sku:{sid}"
            kg.add_node(
                KGNode(
                    sku_node_id,
                    "SKU",
                    sku.get("title", sid),
                    {
                        "sku_id": sid,
                        "sub_category": sub_id,
                        "category": sku.get("category"),
                        "final_price": fp,
                        "original_price": float(sku.get("original_price", fp)),
                        "brand": sku.get("brand", ""),
                    },
                )
            )
            kg.add_triple(KGTriple(sku_node_id, "INSTANCE_OF", f"sub:{sub_id}"))

            price_node_id = f"price:{sub_id}:{fp}"
            kg.add_node(KGNode(price_node_id, "PricePoint", f"¥{fp:.1f}", {"sub_category": sub_id, "value": fp}))
            kg.add_triple(KGTriple(sku_node_id, "PRICED_AT", price_node_id, weight=fp))

            specs = sku.get("specs") or {}
            sub_specs_meta = (spec_registry.get("sub_categories") or {}).get(sub_id, {}).get("specs", {})
            for sk, sv in specs.items():
                if sv is None:
                    # 严格遵守 nullable 规则：显式标记缺失规格节点，绝不估值填充
                    kg.add_triple(KGTriple(sku_node_id, "MISSING_SPEC", f"dim:{sub_id}:{sk}"))
                    continue
                sub_spec_vals[(sub_id, sk)].add(sv)
                s_meta = sub_specs_meta.get(sk, {})
                if s_meta.get("type") == "enum":
                    ev_id = f"enum:{sub_id}:{sk}:{sv}"
                    if ev_id not in kg.nodes:
                        kg.add_node(KGNode(ev_id, "EnumValue", str(sv), {"sub_category": sub_id, "spec_key": sk, "value": sv}))
                    kg.add_triple(KGTriple(sku_node_id, "HAS_ENUM_SPEC", ev_id))
                else:
                    val_id = f"val:{sub_id}:{sk}:{sv}"
                    if val_id not in kg.nodes:
                        unit = s_meta.get("unit", "")
                        kg.add_node(
                            KGNode(val_id, "SpecValue", f"{sv}{unit}", {"sub_category": sub_id, "spec_key": sk, "value": sv})
                        )
                    kg.add_triple(KGTriple(sku_node_id, "HAS_NUMERIC_SPEC", val_id))

            # Highlights -> SoftFeature 边
            text_blob = normalize_kg_text(
                sku.get("title", "") + " " + " ".join(str(x) for x in sku.get("highlights", []))
            )
            supported_softs = (spec_registry.get("sub_categories") or {}).get(sub_id, {}).get("soft_constraints", [])
            for sf in supported_softs:
                if normalize_kg_text(sf) in text_blob:
                    sf_id = f"feat:{sf}"
                    kg.add_node(KGNode(sf_id, "SoftFeature", sf))
                    kg.add_triple(KGTriple(sku_node_id, "HAS_SOFT_FEATURE", sf_id))

        # Step 2.2: 自动从目录分布编译价格梯度与数值/有序枚举松弛边 (RELAXES_TO)
        for sub_id, p_set in sub_prices.items():
            sorted_prices = sorted(p_set)
            kg.sub_price_ladder[sub_id] = sorted_prices
            kg.sub_price_bounds[sub_id] = (sorted_prices[0], sorted_prices[-1]) if sorted_prices else (0.0, 500.0)
            span = max(sorted_prices[-1] - sorted_prices[0], 50.0) if len(sorted_prices) >= 2 else 50.0
            for idx in range(len(sorted_prices) - 1):
                p_lo, p_hi = sorted_prices[idx], sorted_prices[idx + 1]
                cost = round((p_hi - p_lo) / span, 6)
                kg.add_triple(
                    KGTriple(
                        f"price:{sub_id}:{p_lo}",
                        "RELAXES_TO",
                        f"price:{sub_id}:{p_hi}",
                        weight=cost,
                        metadata={"sub_category": sub_id, "spec_key": "final_price", "op": "<="},
                    )
                )

        for (sub_id, sk), val_set in sub_spec_vals.items():
            s_meta = (spec_registry.get("sub_categories") or {}).get(sub_id, {}).get("specs", {}).get(sk, {})
            if s_meta.get("type") == "number":
                default_op = s_meta.get("op", ">=")
                rng = s_meta.get("range", [0, 1])
                span = max(float(rng[1]) - float(rng[0]), 1e-9) if len(rng) == 2 else 1.0
                if default_op in (">=", ">"):
                    ladder = sorted((float(v) if not isinstance(v, int) else v for v in val_set), reverse=True)
                else:
                    ladder = sorted((float(v) if not isinstance(v, int) else v for v in val_set))
                kg.spec_value_ladder[(sub_id, sk)] = ladder
                for idx in range(len(ladder) - 1):
                    v1, v2 = ladder[idx], ladder[idx + 1]
                    cost = round(abs(float(v1) - float(v2)) / span, 6)
                    kg.add_triple(
                        KGTriple(
                            f"val:{sub_id}:{sk}:{v1}",
                            "RELAXES_TO",
                            f"val:{sub_id}:{sk}:{v2}",
                            weight=cost,
                            metadata={"sub_category": sub_id, "spec_key": sk, "op": default_op},
                        )
                    )
            elif s_meta.get("type") == "enum":
                order = ORDERED_ENUM_RELAXATIONS.get((sub_id, sk))
                any_id = f"enum:{sub_id}:{sk}:ANY"
                kg.add_node(KGNode(any_id, "EnumValue", "不限", {"sub_category": sub_id, "spec_key": sk, "value": "ANY"}))
                if order:
                    for idx in range(len(order) - 1):
                        kg.add_triple(
                            KGTriple(
                                f"enum:{sub_id}:{sk}:{order[idx]}",
                                "RELAXES_TO",
                                f"enum:{sub_id}:{sk}:{order[idx+1]}",
                                weight=round(1.0 / max(len(order) - 1, 1), 6),
                                metadata={"sub_category": sub_id, "spec_key": sk, "op": "=="},
                            )
                        )
                    kg.add_triple(
                        KGTriple(
                            f"enum:{sub_id}:{sk}:{order[-1]}",
                            "RELAXES_TO",
                            any_id,
                            weight=0.5,
                            metadata={"sub_category": sub_id, "spec_key": sk, "op": "=="},
                        )
                    )
                else:
                    for ev in s_meta.get("vocabulary", []):
                        kg.add_triple(
                            KGTriple(
                                f"enum:{sub_id}:{sk}:{ev}",
                                "RELAXES_TO",
                                any_id,
                                weight=0.85,
                                metadata={"sub_category": sub_id, "spec_key": sk, "op": "=="},
                            )
                        )

        # ------------------------------------------------------------------
        # Step 3: 编译领域通用物理/使用场景/成分公理（Scene -> Mechanism -> Constraints）
        # ------------------------------------------------------------------
        for ax in DOMAIN_SCENE_AXIOMS:
            sid = ax["scene_id"]
            kg.scene_axioms[sid] = ax
            kg.add_node(KGNode(sid, "UserScene", ax["label"], {"keywords": ax["keywords"]}))
            for mech in ax.get("mechanisms", []):
                mid = mech["mech_id"]
                kg.mechanism_axioms[mid] = mech
                kg.add_node(KGNode(mid, "DomainMechanism", mech["label"], dict(mech)))
                kg.add_triple(KGTriple(sid, "REQUIRES_MECHANISM", mid))

                for sub_id in mech.get("implies_sub_categories", []):
                    kg.add_triple(KGTriple(mid, "IMPLIES_SUBCATEGORY", f"sub:{sub_id}"))
                for ex_sub in mech.get("excluded_sub_categories", []):
                    kg.add_triple(KGTriple(mid, "EXCLUDES_SUBCATEGORY", f"sub:{ex_sub}"))
                for c in mech.get("implies_constraints", []):
                    c_node = f"axiom_cond:{mid}:{c['key']}:{c['op']}:{c['value']}"
                    kg.add_node(KGNode(c_node, "SpecConstraint", f"{c['key']} {c['op']} {c['value']}", dict(c)))
                    kg.add_triple(KGTriple(mid, "IMPLIES_CONSTRAINT", c_node, metadata=dict(c)))
                for ek, ex_vals in mech.get("excluded_enums", {}).items():
                    for ev in ex_vals:
                        for sub_id in mech.get("implies_sub_categories", []):
                            kg.add_triple(
                                KGTriple(
                                    mid,
                                    "EXCLUDES_ENUM",
                                    f"enum:{sub_id}:{ek}:{ev}",
                                    metadata={"key": ek, "value": ev},
                                )
                            )
                for ek, allow_vals in mech.get("implies_enum_sets", {}).items():
                    for av in allow_vals:
                        for sub_id in mech.get("implies_sub_categories", []):
                            ev_id = f"enum:{sub_id}:{ek}:{av}"
                            if ev_id not in kg.nodes:
                                kg.add_node(KGNode(ev_id, "EnumValue", str(av), {"sub_category": sub_id, "spec_key": ek, "value": av}))
                            kg.add_triple(
                                KGTriple(
                                    mid,
                                    "IMPLIES_ENUM_CANDIDATE",
                                    ev_id,
                                    metadata={"key": ek, "value": av},
                                )
                            )
                for sf in mech.get("requires_soft_features", []):
                    sf_id = f"feat:{sf}"
                    kg.add_node(KGNode(sf_id, "SoftFeature", sf))
                    kg.add_triple(KGTriple(mid, "REQUIRES_SOFT_FEATURE", sf_id, metadata={"soft_feature": sf}))

        # ------------------------------------------------------------------
        # Step 4: 从 platform_rules.json 与 DeterministicInferenceEngine 编译售后合规图
        # ------------------------------------------------------------------
        for pr in kg.platform_rules:
            rid = pr["rule_id"]
            r_node = f"rule:{rid}"
            kg.add_node(KGNode(r_node, "PlatformPolicyRule", pr.get("title", rid), dict(pr)))
            dep = pr.get("depends_on_rule_id")
            if dep:
                kg.add_triple(KGTriple(r_node, "DEPENDS_ON_RULE", f"rule:{dep}"))
            cat_node = f"policy_type:{pr.get('rule_type', 'general')}"
            kg.add_node(KGNode(cat_node, "PolicyDomain", pr.get("rule_type", "general")))
            kg.add_triple(KGTriple(r_node, "IN_POLICY_DOMAIN", cat_node))

        for rule in kg.det_engine.rules:
            rn_id = f"det_rule:{rule.rule_id}"
            kg.add_node(
                KGNode(
                    rn_id,
                    "ProductionRule",
                    rule.name,
                    {
                        "rule_id": rule.rule_id,
                        "category": rule.category,
                        "priority": rule.priority,
                        "is_veto": rule.is_veto,
                    },
                )
            )
            cons = rule.consequence
            fact_head = f"fact:{cons.derived_fact_key}={cons.derived_value}"
            kg.add_node(
                KGNode(
                    fact_head,
                    "PolicyOutcome" if cons.is_terminal else "PolicyFact",
                    f"{cons.derived_fact_key}={cons.derived_value}",
                    {"fact_key": cons.derived_fact_key, "value": cons.derived_value, "is_terminal": cons.is_terminal},
                )
            )
            kg.add_triple(KGTriple(rn_id, "DERIVES_OUTCOME" if cons.is_terminal else "DERIVES_FACT", fact_head))
            for cond in rule.conditions:
                cond_id = f"cond:{cond.to_readable()}"
                kg.add_node(KGNode(cond_id, "PolicyCondition", cond.to_readable()))
                kg.add_triple(KGTriple(cond_id, "TRIGGERS_RULE", rn_id))

        # 运费险联动节点与混合证据节点（对齐 RULE-SHIP-001 & HybridArbitrator）
        kg.add_node(KGNode("fact:return_eligibility=ELIGIBLE_7D_STANDARD", "PolicyOutcome", "7天无理由标准合规", {}))
        kg.add_node(KGNode("fact:aftersales_bundle=ELIGIBLE_7D_WITH_FREE_SHIPPING", "PolicyOutcome", "7天无理由+运费险免邮极速退款", {}))
        kg.add_triple(
            KGTriple(
                "fact:return_eligibility=ELIGIBLE_7D_STANDARD",
                "ENABLES_SERVICE",
                "fact:aftersales_bundle=ELIGIBLE_7D_WITH_FREE_SHIPPING",
                metadata={"rule_id": "RULE-SHIP-001"},
            )
        )
        kg.add_node(KGNode("fact:return_eligibility=UNCERTAIN_DISPUTE", "PolicyFact", "灰色争议态转双轨仲裁", {}))
        kg.add_node(KGNode("fact:return_eligibility=SPECIAL_APPROVED", "PolicyOutcome", "D-S+模糊推理特批退换", {}))
        kg.add_node(KGNode("fact:return_eligibility=DISPUTE_MEDIATED_CARE", "PolicyOutcome", "柔性感怀协商结案", {}))
        kg.add_triple(
            KGTriple(
                "fact:return_eligibility=UNCERTAIN_DISPUTE",
                "HYBRID_ARBITRATES_TO",
                "fact:return_eligibility=SPECIAL_APPROVED",
            )
        )
        kg.add_triple(
            KGTriple(
                "fact:return_eligibility=UNCERTAIN_DISPUTE",
                "HYBRID_ARBITRATES_TO",
                "fact:return_eligibility=DISPUTE_MEDIATED_CARE",
            )
        )

        # ------------------------------------------------------------------
        # Step 5: 编译外部宿主商品 COMPLEMENT_OF 在售配套子类目关联边
        # ------------------------------------------------------------------
        valid_subs = set((spec_registry.get("sub_categories") or {}).keys())
        kg.external_complements = []
        for ext_ax in EXTERNAL_COMPLEMENT_AXIOMS:
            h_id = ext_ax["host_id"]
            avail_comps = [sc for sc in ext_ax.get("complements", []) if sc in valid_subs]
            if not avail_comps:
                continue
            kg.external_complements.append({**ext_ax, "complements": avail_comps})
            kg.add_node(KGNode(h_id, "ExternalHost", ext_ax["label"], {"keywords": ext_ax.get("keywords", [])}))
            for sc in avail_comps:
                kg.add_triple(KGTriple(h_id, "COMPLEMENT_OF", f"sub:{sc}"))

        return kg


_DEFAULT_DOMAIN_KG: Optional[HuigouDomainKG] = None


def get_domain_kg(force_reload: bool = False) -> HuigouDomainKG:
    global _DEFAULT_DOMAIN_KG
    if _DEFAULT_DOMAIN_KG is None or force_reload:
        _DEFAULT_DOMAIN_KG = HuigouDomainKGCompiler.compile_default()
    return _DEFAULT_DOMAIN_KG
