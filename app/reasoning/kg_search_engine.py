# -*- coding: utf-8 -*-
"""
知识图谱多跳推理状态空间建模与多内核搜索引擎 (app/reasoning/kg_search_engine.py)

任务建模与核心组件（完全可插拔，支持 Stage 2 GA 优化 / LLM 节点评估 / 机器学习&专家剪枝钩子）：
  1. 形式化状态空间五元组 (S, A, T, C, G)：
     - S (SearchState)  : 导购推理场景/机理/歧义状态、活跃约束集合与累计松弛损失；或售后规则工作内存与推导状态
     - A (SearchAction) : 场景激活 (EXPAND_SCENE)、机理解析 (APPLY_MECHANISM)、歧义消解 (RESOLVE_AMBIGUOUS)、
                          品类切分 (CHOOSE_SUBCATEGORY)、图谱阶梯松弛 (RELAX_CONSTRAINT)、
                          实体选品 (SELECT_SKU)、规则推导 (FIRE_POLICY_RULE)、双轨证据仲裁 (EVALUATE_DISPUTE_EVIDENCE)
     - T (Transition)   : 确定性知识图谱边转移函数，支持规范签名去重（环路检测）
     - C (Step Cost)    : 非负步长代价 + spec_registry 同源归一化规格/价格 Closeness 违约代价
     - G (Goal Test)    : 结构化目标检验（严禁搜索核接触标准答案标签，杜绝测试泄漏）
  2. 三套独立可切换搜索内核：
     - BFSSearchKernel  : 宽度优先盲目搜索基线（无启发引导，仅按层级扩展）
     - AStarSearchKernel: 参数化 A* 启发式搜索（支持 HeuristicConfig 传参及 Stage 2 GA 调优、分支门禁与节点评估钩子）
     - MCTSSearchKernel : 蒙特卡洛树搜索（Selection-UCB1 / Expansion / Guided Rollout / Backpropagation）
  3. 搜索树白盒轨迹导出 (SearchTreeTrace)：
     - 原生支持导出 JSON 结构、Mermaid 流程图源码与 ASCII 推理证明树，服务可解释性与课堂汇报可视化。
"""

from __future__ import annotations

import heapq
import math
import random
import time
from collections import deque
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, Iterable, List, Literal, Optional, Sequence, Tuple

from app.reasoning.domain_kg import (
    HuigouDomainKG,
    compare_spec_value,
    get_domain_kg,
    is_pure_number,
)
from app.reasoning.hybrid_arbitrator import HybridArbitrator, get_hybrid_arbitrator


# ==============================================================================
# 1. 状态空间形式化定义：SearchState, SearchAction, SearchProblem
# ==============================================================================
@dataclass(frozen=True)
class SearchAction:
    action_type: str
    target: str
    params: Tuple[Tuple[str, Any], ...] = ()
    kg_triple: Optional[Tuple[str, str, str]] = None
    description: str = ""

    def param_dict(self) -> Dict[str, Any]:
        return dict(self.params)

    def short_label(self) -> str:
        return f"{self.action_type}({self.target})"


def _freeze_constraints(d: Dict[str, Tuple[str, Any]]) -> Tuple[Tuple[str, str, Any], ...]:
    items: List[Tuple[str, str, Any]] = []
    for k in sorted(d.keys()):
        op, v = d[k]
        if isinstance(v, list):
            v = tuple(v)
        items.append((k, op, v))
    return tuple(items)


def _freeze_dict_of_seqs(d: Dict[str, Sequence[Any]]) -> Tuple[Tuple[str, Tuple[Any, ...]], ...]:
    return tuple((k, tuple(sorted(set(d[k]), key=str))) for k in sorted(d.keys()) if d[k])


@dataclass(frozen=True)
class SearchState:
    """不可变、可哈希的推理搜索状态。"""

    task_type: Literal["deduction", "relaxation", "aftersales"]

    # ---- 导购多跳推导与约束松弛状态字段 ----
    pending_scenes: Tuple[str, ...] = ()
    expanded_scenes: Tuple[str, ...] = ()
    pending_mechanisms: Tuple[str, ...] = ()
    applied_mechanisms: Tuple[str, ...] = ()
    pending_ambiguous: Tuple[str, ...] = ()
    resolved_ambiguous: Tuple[Tuple[str, str], ...] = ()
    candidate_sub_categories: Tuple[str, ...] = ()
    sub_category: Optional[str] = None
    excluded_sub_categories: Tuple[str, ...] = ()
    max_price: Optional[float] = None
    initial_max_price: Optional[float] = None
    constraints: Tuple[Tuple[str, str, Any], ...] = ()
    initial_constraints: Tuple[Tuple[str, str, Any], ...] = ()
    candidate_enum_sets: Tuple[Tuple[str, Tuple[Any, ...]], ...] = ()
    excluded_specs: Tuple[Tuple[str, Tuple[Any, ...]], ...] = ()
    required_soft_features: Tuple[str, ...] = ()
    locked_keys: Tuple[str, ...] = ()
    require_soft_strict: bool = False
    strict_null: bool = True
    selected_sku: Optional[str] = None

    # ---- 售后合规证明状态字段 ----
    facts: Tuple[Tuple[str, Any], ...] = ()
    fired_rules: Tuple[str, ...] = ()
    target_predicate: Optional[str] = None
    terminal_outcome: Optional[str] = None

    # ---- 搜索元信息（不纳入 canonical_signature，从而支持置换等价识别） ----
    depth: int = 0
    g_cost: float = 0.0

    def canonical_signature(self) -> Tuple[Any, ...]:
        """规范状态签名：相同逻辑状态不同动作排列映射到同一签名，实现冗余环路/换序去重。"""
        if self.task_type == "aftersales":
            return (
                "aftersales",
                tuple(sorted(self.facts, key=lambda x: x[0])),
                self.terminal_outcome,
            )
        return (
            self.task_type,
            tuple(sorted(self.pending_scenes)),
            tuple(sorted(self.expanded_scenes)),
            tuple(sorted(self.pending_mechanisms)),
            tuple(sorted(self.applied_mechanisms)),
            tuple(sorted(self.pending_ambiguous)),
            tuple(sorted(self.resolved_ambiguous)),
            tuple(sorted(self.candidate_sub_categories)),
            self.sub_category,
            tuple(sorted(self.excluded_sub_categories)),
            round(float(self.max_price), 4) if self.max_price is not None else None,
            self.constraints,
            self.candidate_enum_sets,
            self.excluded_specs,
            tuple(sorted(self.required_soft_features)),
            self.selected_sku,
        )

    def constraints_dict(self) -> Dict[str, Tuple[str, Any]]:
        return {k: (op, v) for k, op, v in self.constraints}

    def initial_constraints_dict(self) -> Dict[str, Tuple[str, Any]]:
        return {k: (op, v) for k, op, v in self.initial_constraints}

    def candidate_enum_dict(self) -> Dict[str, Tuple[Any, ...]]:
        return {k: vals for k, vals in self.candidate_enum_sets}

    def excluded_specs_dict(self) -> Dict[str, Tuple[Any, ...]]:
        return {k: vals for k, vals in self.excluded_specs}

    def facts_dict(self) -> Dict[str, Any]:
        return dict(self.facts)


@dataclass
class SearchProblem:
    """
    形式化搜索问题实例（严格不含 ground_truth，确保搜索算法只基于图谱与状态自主求解）。
    """

    problem_id: str
    task_type: Literal["deduction", "relaxation", "aftersales"]
    query: str
    initial_state: SearchState
    hop_complexity: int = 2
    goal_description: str = ""
    extra_context: Dict[str, Any] = field(default_factory=dict)


# ==============================================================================
# 2. 参数化启发函数配置 (Stage 1 手工默认，Stage 2 GA 自动演进)
# ==============================================================================
@dataclass
class HeuristicConfig:
    w_pending_reasoning: float = 1.00   # 未展开场景/机理/歧义节点计数
    w_needs_relax: float = 1.00         # 无直接命中商品时仍需约束松弛的指示量
    w_constraint_tightness: float = 1.00  # 基于 spec_registry [min, max] 的数值约束紧绷度
    w_enum_rigidity: float = 1.00       # 严格枚举约束数量 (刚性高、违约惩罚大)
    w_budget_tightness: float = 1.00    # 预算上限相对同子类目价格区间的紧缺度
    w_policy_dist: float = 1.00         # 售后规则图距目标谓词的剩余推理跳数
    heuristic_weight: float = 1.00      # f(n) = g(n) + heuristic_weight * h(n)

    def to_vector(self) -> List[float]:
        return [
            self.w_pending_reasoning,
            self.w_needs_relax,
            self.w_constraint_tightness,
            self.w_enum_rigidity,
            self.w_budget_tightness,
            self.w_policy_dist,
            self.heuristic_weight,
        ]

    @classmethod
    def from_vector(cls, vec: Sequence[float]) -> "HeuristicConfig":
        if len(vec) != 7:
            raise ValueError(f"Expected 7 heuristic parameters, got {len(vec)}")
        return cls(
            w_pending_reasoning=float(vec[0]),
            w_needs_relax=float(vec[1]),
            w_constraint_tightness=float(vec[2]),
            w_enum_rigidity=float(vec[3]),
            w_budget_tightness=float(vec[4]),
            w_policy_dist=float(vec[5]),
            heuristic_weight=max(0.1, float(vec[6])),
        )

    @classmethod
    def default_manual(cls) -> "HeuristicConfig":
        """Stage 1 未经量纲标定的等权手工基线 (w_i = 1.0)，留给 Stage 2 遗传算法自动校准权重尺度。"""
        return cls()

    @classmethod
    def conservative_admissible(cls) -> "HeuristicConfig":
        """保守下界手工基线（严格不高于单步最小代价，保障可采纳性但可能增加扩展节点数）。"""
        return cls(0.20, 0.20, 0.20, 0.20, 0.20, 0.20, 1.00)


# ==============================================================================
# 3. 搜索树记录与可视化数据结构
# ==============================================================================
@dataclass
class SearchTreeNode:
    node_id: str
    parent_id: Optional[str]
    action_label: str
    description: str
    depth: int
    g_cost: float
    h_cost: float
    f_cost: float
    status: str  # root | expanded | pruned_duplicate | pruned_guard | dead_end | goal | rollout_goal
    kg_triple: Optional[Tuple[str, str, str]] = None
    visit_count: int = 1
    q_value: float = 0.0
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass
class SearchTreeTrace:
    problem_id: str
    kernel_name: str
    nodes: List[SearchTreeNode] = field(default_factory=list)
    winning_node_ids: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "problem_id": self.problem_id,
            "kernel_name": self.kernel_name,
            "total_recorded_nodes": len(self.nodes),
            "winning_node_ids": self.winning_node_ids,
            "nodes": [
                {
                    "node_id": n.node_id,
                    "parent_id": n.parent_id,
                    "action": n.action_label,
                    "description": n.description,
                    "depth": n.depth,
                    "g": round(n.g_cost, 4),
                    "h": round(n.h_cost, 4),
                    "f": round(n.f_cost, 4),
                    "status": n.status,
                    "kg_triple": list(n.kg_triple) if n.kg_triple else None,
                    "visits": n.visit_count,
                    "q": round(n.q_value, 4),
                }
                for n in self.nodes
            ],
        }

    def to_mermaid(self, max_nodes: int = 40) -> str:
        """导出可供课堂报告与 Markdown 直接渲染的 Mermaid 搜索树源码。"""
        lines = ["flowchart TD"]
        win_set = set(self.winning_node_ids)
        subset = self.nodes[:max_nodes]
        for n in subset:
            safe_action = (n.action_label or "ROOT").replace('"', "'")
            if len(safe_action) > 36:
                safe_action = safe_action[:34] + ".."
            tag = " [WIN]" if n.node_id in win_set else f" [{n.status}]"
            label = f"{n.node_id}: {safe_action}{tag}\\ng={n.g_cost:.2f}, h={n.h_cost:.2f}"
            lines.append(f'    {n.node_id}["{label}"]')
        for n in subset:
            if n.parent_id:
                lines.append(f"    {n.parent_id} --> {n.node_id}")
        for wid in self.winning_node_ids:
            if any(n.node_id == wid for n in subset):
                lines.append(f"    style {wid} fill:#d4f8d4,stroke:#2e7d32,stroke-width:2px")
        return "\n".join(lines)

    def render_ascii(self, max_lines: int = 35) -> str:
        win_set = set(self.winning_node_ids)
        lines = [f"=== 搜索树白盒轨迹 [{self.kernel_name} | {self.problem_id}] ==="]
        for n in self.nodes[:max_lines]:
            indent = "  " * min(n.depth, 6)
            star = "★" if n.node_id in win_set else "·"
            lines.append(
                f"{indent}{star} {n.node_id} (d={n.depth}, g={n.g_cost:.3f}, h={n.h_cost:.3f}, f={n.f_cost:.3f}) "
                f"[{n.status}] {n.action_label} -- {n.description}"
            )
        if len(self.nodes) > max_lines:
            lines.append(f"... 共记录 {len(self.nodes)} 个树节点，其余省略 ...")
        return "\n".join(lines)


@dataclass
class SearchMetrics:
    kernel_name: str
    solved: bool
    expanded_nodes: int
    generated_nodes: int
    duplicate_hits: int
    dead_ends: int
    guard_pruned: int
    solution_steps: int
    total_cost: float
    redundant_path_ratio: float
    latency_ms: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kernel_name": self.kernel_name,
            "solved": self.solved,
            "expanded_nodes": self.expanded_nodes,
            "generated_nodes": self.generated_nodes,
            "duplicate_hits": self.duplicate_hits,
            "dead_ends": self.dead_ends,
            "guard_pruned": self.guard_pruned,
            "solution_steps": self.solution_steps,
            "total_cost": round(self.total_cost, 4),
            "redundant_path_ratio": round(self.redundant_path_ratio, 4),
            "latency_ms": round(self.latency_ms, 3),
        }


@dataclass
class SearchResult:
    problem_id: str
    task_type: str
    kernel_name: str
    solved: bool
    answer: Optional[str]  # SKU ID 或 售后终局裁决代码
    path_actions: List[SearchAction]
    final_state: Optional[SearchState]
    metrics: SearchMetrics
    trace: SearchTreeTrace
    explanation: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "problem_id": self.problem_id,
            "task_type": self.task_type,
            "kernel_name": self.kernel_name,
            "solved": self.solved,
            "answer": self.answer,
            "path_steps": [
                {
                    "action": a.short_label(),
                    "description": a.description,
                    "kg_triple": list(a.kg_triple) if a.kg_triple else None,
                }
                for a in self.path_actions
            ],
            "metrics": self.metrics.to_dict(),
            "explanation": self.explanation,
        }


# ==============================================================================
# 4. 状态空间转移引擎 (动作生成、转移语义、目标检测、启发特征)
# ==============================================================================
# Stage 2 扩展钩子签名约定：
#   BranchGuardFn: (state, action, problem) -> (allowed: bool, reason: str)
#   NodeEvaluatorFn: (state, next_state, action, problem) -> (cost_delta: float, meta: Dict[str, Any])
BranchGuardFn = Callable[[SearchState, SearchAction, SearchProblem], Tuple[bool, str]]
NodeEvaluatorFn = Callable[[SearchState, SearchState, SearchAction, SearchProblem], Tuple[float, Dict[str, Any]]]

STEP_DEDUCTION_COST = 0.08
STEP_DISAMBIG_COST = 0.09
STEP_RELAX_BASE_COST = 0.16
STEP_POLICY_COST = 0.10


class KGSearchSpace:
    """领域知识图谱上的状态空间转移算子与启发函数计算器。"""

    def __init__(
        self,
        kg: Optional[HuigouDomainKG] = None,
        arbitrator: Optional[HybridArbitrator] = None,
    ) -> None:
        self.kg = kg or get_domain_kg()
        self.arbitrator = arbitrator or get_hybrid_arbitrator()

    # ------------------------------------------------------------------
    # Goal Test (G)
    # ------------------------------------------------------------------
    def is_goal(self, state: SearchState, problem: SearchProblem) -> bool:
        if state.task_type == "aftersales":
            if state.terminal_outcome is None:
                return False
            # 若目标为 price_guarantee_eligibility，确保产出了价保结论
            tp = state.target_predicate or "return_eligibility"
            facts = state.facts_dict()
            if tp == "price_guarantee_eligibility":
                return "price_guarantee_eligibility" in facts
            if tp == "aftersales_bundle":
                return "aftersales_bundle" in facts or (
                    facts.get("return_eligibility", "").startswith("REJECT_")
                    or facts.get("return_eligibility") in ("SPECIAL_APPROVED", "DISPUTE_MEDIATED_CARE", "ELIGIBLE_7D_STANDARD")
                )
            return "return_eligibility" in facts

        # 导购任务：必须待展开的场景/机理/歧义全部收口且成功锁定 SKU
        if state.pending_scenes or state.pending_mechanisms or state.pending_ambiguous:
            return False
        if not state.selected_sku:
            return False
        sku = self.kg.sku_by_id.get(state.selected_sku)
        if not sku:
            return False
        return self.kg.check_sku_satisfies(
            sku=sku,
            sub_category=state.sub_category,
            candidate_sub_categories=state.candidate_sub_categories,
            excluded_sub_categories=state.excluded_sub_categories,
            max_price=state.max_price,
            constraints=state.constraints_dict(),
            candidate_enum_sets=state.candidate_enum_dict(),
            excluded_specs=state.excluded_specs_dict(),
            required_soft_features=state.required_soft_features,
            require_soft_strict=state.require_soft_strict,
            strict_null=state.strict_null,
        )

    # ------------------------------------------------------------------
    # Legal Actions (A)
    # ------------------------------------------------------------------
    def get_legal_actions(self, state: SearchState, problem: SearchProblem) -> List[SearchAction]:
        if self.is_goal(state, problem):
            return []

        if state.task_type == "aftersales":
            return self._get_aftersales_actions(state, problem)
        return self._get_shopping_actions(state, problem)

    def _get_shopping_actions(self, state: SearchState, problem: SearchProblem) -> List[SearchAction]:
        actions: List[SearchAction] = []

        # 1. 场景展开 (允许多个待展开场景分支，形成有意义多跳)
        for scene_id in state.pending_scenes:
            for edge in self.kg.neighbors(scene_id, "REQUIRES_MECHANISM"):
                mech_id = edge.tail
                mnode = self.kg.nodes.get(mech_id)
                actions.append(
                    SearchAction(
                        action_type="EXPAND_SCENE",
                        target=mech_id,
                        params=(("scene_id", scene_id), ("mech_id", mech_id)),
                        kg_triple=edge.as_tuple(),
                        description=f"场景[{scene_id}]触发物理/领域机理[{mnode.label if mnode else mech_id}]",
                    )
                )

        # 2. 机理应用 -> 派生约束 / 类目 / 排斥项
        for mech_id in state.pending_mechanisms:
            mnode = self.kg.nodes.get(mech_id)
            actions.append(
                SearchAction(
                    action_type="APPLY_MECHANISM",
                    target=mech_id,
                    params=(("mech_id", mech_id),),
                    kg_triple=(mech_id, "IMPLIES_CONSTRAINT", f"constraints_of:{mech_id}"),
                    description=f"应用机理[{mnode.label if mnode else mech_id}]派生品类与规格约束",
                )
            )

        # 3. 模糊词歧义消解 (按候选值展开多个推理分支)
        if state.pending_ambiguous and not state.pending_scenes and not state.pending_mechanisms:
            term = state.pending_ambiguous[0]
            ameta = self.kg.spec_registry.get("ambiguous_terms", {}).get(term, {})
            scope = ameta.get("scope", "")
            for cand in ameta.get("candidates", []):
                actions.append(
                    SearchAction(
                        action_type="RESOLVE_AMBIGUOUS",
                        target=f"{term}->{cand}",
                        params=(("term", term), ("candidate", cand), ("scope", scope)),
                        kg_triple=(f"ambig:{term}", "DISAMBIGUATES_TO", str(cand)),
                        description=f"歧义词[{term}]试探消解候选 [{cand}]",
                    )
                )
            return actions

        # 4. 若多个候选子类目待锁定且已无待展开机理，允许显式选择目标子类目分支
        if (
            not state.pending_scenes
            and not state.pending_mechanisms
            and not state.pending_ambiguous
            and state.sub_category is None
            and len(state.candidate_sub_categories) > 1
        ):
            for sc in state.candidate_sub_categories:
                if sc not in state.excluded_sub_categories:
                    actions.append(
                        SearchAction(
                            action_type="CHOOSE_SUBCATEGORY",
                            target=sc,
                            params=(("sub_category", sc),),
                            kg_triple=("candidate_pool", "SWITCH_SUBCATEGORY", f"sub:{sc}"),
                            description=f"锁定多候选子类目之一 [{sc}] 进行精密检索与松弛",
                        )
                    )
            if actions:
                return actions

        # 5. 检查当前满足条件的候选 SKU（全部推理前置完成时）
        can_check_skus = not state.pending_scenes and not state.pending_mechanisms and not state.pending_ambiguous
        matching_skus: List[Dict[str, Any]] = []
        if can_check_skus:
            pool = (
                self.kg.skus_by_sub.get(state.sub_category, [])
                if state.sub_category
                else [
                    s
                    for sc in state.candidate_sub_categories
                    for s in self.kg.skus_by_sub.get(sc, [])
                ]
            )
            cdict = state.constraints_dict()
            cedict = state.candidate_enum_dict()
            exdict = state.excluded_specs_dict()
            for sku in pool:
                if self.kg.check_sku_satisfies(
                    sku=sku,
                    sub_category=state.sub_category,
                    candidate_sub_categories=state.candidate_sub_categories,
                    excluded_sub_categories=state.excluded_sub_categories,
                    max_price=state.max_price,
                    constraints=cdict,
                    candidate_enum_sets=cedict,
                    excluded_specs=exdict,
                    required_soft_features=state.required_soft_features,
                    require_soft_strict=state.require_soft_strict,
                    strict_null=state.strict_null,
                ):
                    matching_skus.append(sku)

            # 按 sku_id 稳定排序并产出 SELECT_SKU 动作
            matching_skus.sort(key=lambda x: x["sku_id"])
            for sku in matching_skus:
                sid = sku["sku_id"]
                actions.append(
                    SearchAction(
                        action_type="SELECT_SKU",
                        target=sid,
                        params=(("sku_id", sid),),
                        kg_triple=(f"sku:{sid}", "INSTANCE_OF", f"sub:{sku.get('sub_category')}"),
                        description=f"选中满足当前全部约束的商品 [{sid}] ({sku.get('title', '')[:20]} · ¥{sku.get('final_price')})",
                    )
                )

        # 6. 约束松弛动作：
        #    当尚无匹配 SKU 或处于显式多维折中松弛模式时，沿知识图谱 RELAXES_TO 阶梯探索松弛
        target_sub = state.sub_category or (
            state.candidate_sub_categories[0] if len(state.candidate_sub_categories) == 1 else None
        )
        if can_check_skus and target_sub and (not matching_skus or problem.task_type == "relaxation"):
            locked = set(state.locked_keys)
            # 6a. 预算松弛
            if state.max_price is not None and "final_price" not in locked:
                for nxt_p, delta_cost in self.kg.next_relaxation_targets(
                    target_sub, "final_price", "<=", state.max_price
                ):
                    actions.append(
                        SearchAction(
                            action_type="RELAX_CONSTRAINT",
                            target=f"final_price:{state.max_price}->{nxt_p}",
                            params=(
                                ("key", "final_price"),
                                ("op", "<="),
                                ("old_val", state.max_price),
                                ("new_val", nxt_p),
                                ("delta_cost", delta_cost),
                            ),
                            kg_triple=(f"price:{target_sub}:{state.max_price}", "RELAXES_TO", f"price:{target_sub}:{nxt_p}"),
                            description=f"沿价格阶梯松弛预算: ¥{state.max_price} -> ¥{nxt_p} (归一化增量={delta_cost:.3f})",
                        )
                    )

            # 6b. 规格条件松弛
            cdict = state.constraints_dict()
            for k in sorted(cdict.keys()):
                if k in locked:
                    continue
                op, cur_val = cdict[k]
                for nxt_v, delta_cost in self.kg.next_relaxation_targets(target_sub, k, op, cur_val):
                    actions.append(
                        SearchAction(
                            action_type="RELAX_CONSTRAINT",
                            target=f"{k}:{cur_val}->{nxt_v}",
                            params=(
                                ("key", k),
                                ("op", op),
                                ("old_val", cur_val),
                                ("new_val", nxt_v),
                                ("delta_cost", delta_cost),
                            ),
                            kg_triple=(f"val:{target_sub}:{k}:{cur_val}", "RELAXES_TO", f"val:{target_sub}:{k}:{nxt_v}"),
                            description=f"沿规格阶梯松弛[{k}]: {op} {cur_val} -> {nxt_v} (归一化增量={delta_cost:.3f})",
                        )
                    )

            # 6c. 候选枚举集放宽（如 2选1 枚举交集无法满足时放宽该键）
            cedict = state.candidate_enum_dict()
            for ek in sorted(cedict.keys()):
                if ek in locked:
                    continue
                actions.append(
                    SearchAction(
                        action_type="RELAX_CONSTRAINT",
                        target=f"{ek}:ENUM_SET->ANY",
                        params=(
                            ("key", f"enum_set:{ek}"),
                            ("op", "drop"),
                            ("old_val", cedict[ek]),
                            ("new_val", "ANY"),
                            ("delta_cost", 0.75),
                        ),
                        kg_triple=(f"dim:{target_sub}:{ek}", "RELAXES_TO", f"enum:{target_sub}:{ek}:ANY"),
                        description=f"放宽候选枚举集合[{ek}]约束为不限",
                    )
                )

        return actions

    def _get_aftersales_actions(self, state: SearchState, problem: SearchProblem) -> List[SearchAction]:
        facts = state.facts_dict()
        fired = set(state.fired_rules)
        actions: List[SearchAction] = []
        tp = state.target_predicate or "return_eligibility"

        elapsed = float(facts.get("elapsed_hours", 0.0))
        status = str(facts.get("order_status", "delivered"))
        is_opened = bool(facts.get("is_opened", False))
        issue_type = str(facts.get("issue_type", "normal_return"))
        risk = str(facts.get("buyer_risk_level", "NORMAL"))
        has_pg = bool(facts.get("has_price_guarantee", True))
        has_fi = bool(facts.get("has_freight_insurance", True))
        price_diff = float(facts.get("price_diff", 0.0))

        # 1. 黑名单风控一票否决 (R_VETO_COUNTERFEIT)
        if "RULE_FRAUD_GATE" not in fired and risk == "HIGH_FRAUD_RISK":
            actions.append(
                SearchAction(
                    action_type="FIRE_POLICY_RULE",
                    target="RULE_FRAUD_GATE",
                    params=(("rule_id", "RULE_FRAUD_GATE"), ("derive_key", "return_eligibility"), ("derive_val", "REJECT_FRAUD_LOCK"), ("terminal", True), ("priority", 100)),
                    kg_triple=("det_rule:R_VETO_COUNTERFEIT", "DERIVES_OUTCOME", "fact:return_eligibility=REJECT_FRAUD_LOCK"),
                    description="命中恶意欺诈黑名单一票否决门禁，直接终止并返回 REJECT_FRAUD_LOCK",
                )
            )

        # 2. 签收物流状态检查 (RULE_RECEIPT_CHECK)
        if "RULE_RECEIPT_CHECK" not in fired:
            if status == "delivered":
                actions.append(
                    SearchAction(
                        action_type="FIRE_POLICY_RULE",
                        target="RULE_RECEIPT_CHECK",
                        params=(("rule_id", "RULE_RECEIPT_CHECK"), ("derive_key", "fact_order_delivered"), ("derive_val", True), ("terminal", False), ("priority", 95)),
                        kg_triple=("cond:order_status==delivered", "TRIGGERS_RULE", "det_rule:RULE-AFTER-001"),
                        description="核验订单签收状态 order_status=='delivered' 成立，派生已签收前置事实",
                    )
                )
            else:
                # 若目标是退货类且未签收，一票否决；若目标是价保，按 paid_at 锚点继续
                if tp != "price_guarantee_eligibility":
                    actions.append(
                        SearchAction(
                            action_type="FIRE_POLICY_RULE",
                            target="RULE_VETO_NOT_SIGNED",
                            params=(("rule_id", "RULE_RECEIPT_CHECK"), ("derive_key", "return_eligibility"), ("derive_val", "REJECT_NOT_SIGNED"), ("terminal", True), ("priority", 95)),
                            kg_triple=("det_rule:R_VETO_NOT_SIGNED", "DERIVES_OUTCOME", "fact:return_eligibility=REJECT_NOT_SIGNED"),
                            description=f"订单物流状态为 '{status}' 未签收，触发一票否决 REJECT_NOT_SIGNED",
                        )
                    )

        # 3. 30 天极限定时硬门禁 (R_VETO_EXCEED_30D)
        if "RULE_30D_GATE" not in fired and elapsed > 720.0 and tp != "price_guarantee_eligibility":
            actions.append(
                SearchAction(
                    action_type="FIRE_POLICY_RULE",
                    target="RULE_30D_GATE",
                    params=(("rule_id", "RULE_30D_GATE"), ("derive_key", "return_eligibility"), ("derive_val", "REJECT_EXCEED_30D"), ("terminal", True), ("priority", 90)),
                    kg_triple=("det_rule:R_VETO_EXCEED_30D", "DERIVES_OUTCOME", "fact:return_eligibility=REJECT_EXCEED_30D"),
                    description=f"签收超 {elapsed:.1f}h (>720h / 30天)，触发超时硬驳回 REJECT_EXCEED_30D",
                )
            )

        # 4. 退货 7 天时间窗口核验 (需已签收前置)
        if facts.get("fact_order_delivered") is True and "RULE_RETURN_WINDOW" not in fired:
            if 0.0 <= elapsed <= 168.0:
                actions.append(
                    SearchAction(
                        action_type="FIRE_POLICY_RULE",
                        target="RULE_WITHIN_168H",
                        params=(("rule_id", "RULE_RETURN_WINDOW"), ("derive_key", "fact_within_168h"), ("derive_val", True), ("terminal", False), ("priority", 75)),
                        kg_triple=("cond:elapsed<=168h", "DERIVES_FACT", "fact:within_168h=True"),
                        description=f"核验签收时长 {elapsed:.1f}h <= 168h (含边界)，满足 7 天时间窗口",
                    )
                )
            elif 168.0 < elapsed <= 240.0:
                actions.append(
                    SearchAction(
                        action_type="FIRE_POLICY_RULE",
                        target="RULE_MARGINAL_OVERDUE",
                        params=(("rule_id", "RULE_RETURN_WINDOW"), ("derive_key", "fact_marginal_overdue"), ("derive_val", True), ("terminal", False), ("priority", 60)),
                        kg_triple=("det_rule:R_DISPUTE_MARGINAL_OVERDUE", "DERIVES_FACT", "fact:marginal_overdue=True"),
                        description=f"签收时长 {elapsed:.1f}h 落入微超期灰色区间 (168h~240h)，派生微超期争议事实",
                    )
                )
            elif elapsed > 240.0:
                actions.append(
                    SearchAction(
                        action_type="FIRE_POLICY_RULE",
                        target="RULE_EXCEED_240H",
                        params=(("rule_id", "RULE_RETURN_WINDOW"), ("derive_key", "fact_exceed_240h"), ("derive_val", True), ("terminal", False), ("priority", 65)),
                        kg_triple=("det_rule:R_EXCEED_168H_UNOPENED", "DERIVES_FACT", "fact:exceed_240h=True"),
                        description=f"签收时长 {elapsed:.1f}h > 240h，远超 7 天无理由窗口",
                    )
                )

        # 5. 商品完好 / 拆封故障核验 (可与时间窗并列分支探索，测试启发引导效果)
        if facts.get("fact_order_delivered") is True and "RULE_CONDITION_CHECK" not in fired:
            if not is_opened:
                actions.append(
                    SearchAction(
                        action_type="FIRE_POLICY_RULE",
                        target="RULE_CHECK_UNOPENED",
                        params=(("rule_id", "RULE_CONDITION_CHECK"), ("derive_key", "fact_item_unopened"), ("derive_val", True), ("terminal", False), ("priority", 72)),
                        kg_triple=("cond:is_opened==False", "DERIVES_FACT", "fact:item_unopened=True"),
                        description="核验商品未拆封完好 (is_opened=False)",
                    )
                )
            elif issue_type in ("quality_defect", "performance_failure", "damaged_on_arrival"):
                actions.append(
                    SearchAction(
                        action_type="FIRE_POLICY_RULE",
                        target="RULE_OPENED_DEFECT_CLAIM",
                        params=(("rule_id", "RULE_CONDITION_CHECK"), ("derive_key", "fact_opened_defect"), ("derive_val", True), ("terminal", False), ("priority", 70)),
                        kg_triple=("det_rule:R_DISPUTE_OPENED_DEFECT", "DERIVES_FACT", "fact:opened_defect=True"),
                        description=f"商品已拆封但用户主张质量/性能故障 ({issue_type})，派生质量争议事实",
                    )
                )
            else:
                actions.append(
                    SearchAction(
                        action_type="FIRE_POLICY_RULE",
                        target="RULE_OPENED_NO_DEFECT",
                        params=(("rule_id", "RULE_CONDITION_CHECK"), ("derive_key", "fact_opened_no_defect"), ("derive_val", True), ("terminal", False), ("priority", 68)),
                        kg_triple=("cond:is_opened==True", "DERIVES_FACT", "fact:opened_no_defect=True"),
                        description="商品已拆封且无明确质检故障申诉",
                    )
                )

        # 6. 标准 7 天无理由合规推导 (RULE-AFTER-001)
        if (
            facts.get("fact_within_168h") is True
            and facts.get("fact_item_unopened") is True
            and "RULE_AFTER_001_PASS" not in fired
        ):
            is_term = tp != "aftersales_bundle"
            actions.append(
                SearchAction(
                    action_type="FIRE_POLICY_RULE",
                    target="RULE_AFTER_001_PASS",
                    params=(("rule_id", "RULE_AFTER_001_PASS"), ("derive_key", "return_eligibility"), ("derive_val", "ELIGIBLE_7D_STANDARD"), ("terminal", is_term), ("priority", 85)),
                    kg_triple=("det_rule:R_STANDARD_PASS_7D", "DERIVES_OUTCOME", "fact:return_eligibility=ELIGIBLE_7D_STANDARD"),
                    description="满足 RULE-AFTER-001 全部前件，派生 7 天无理由退货资格 ELIGIBLE_7D_STANDARD",
                )
            )

        # 7. 运费险与极速垫付联动服务推导 (RULE-SHIP-001，依赖 RULE-AFTER-001)
        if (
            facts.get("return_eligibility") == "ELIGIBLE_7D_STANDARD"
            and has_fi
            and "RULE_SHIP_001_BUNDLE" not in fired
        ):
            actions.append(
                SearchAction(
                    action_type="FIRE_POLICY_RULE",
                    target="RULE_SHIP_001_BUNDLE",
                    params=(("rule_id", "RULE_SHIP_001_BUNDLE"), ("derive_key", "aftersales_bundle"), ("derive_val", "ELIGIBLE_7D_WITH_FREE_SHIPPING"), ("terminal", True), ("priority", 88)),
                    kg_triple=("fact:return_eligibility=ELIGIBLE_7D_STANDARD", "ENABLES_SERVICE", "fact:aftersales_bundle=ELIGIBLE_7D_WITH_FREE_SHIPPING"),
                    description="满足 RULE-SHIP-001 前置依赖与运费险持有，推导退货+免首重极速退款套餐",
                )
            )

        # 8. 硬性不合规退货驳回
        if facts.get("fact_exceed_240h") is True and facts.get("fact_opened_defect") is not True and "RULE_REJECT_EXPIRED" not in fired:
            if not is_opened or issue_type in ("expired_opened_return", "normal_return"):
                actions.append(
                    SearchAction(
                        action_type="FIRE_POLICY_RULE",
                        target="RULE_REJECT_EXPIRED",
                        params=(("rule_id", "RULE_REJECT_EXPIRED"), ("derive_key", "return_eligibility"), ("derive_val", "REJECT_WINDOW_EXPIRED"), ("terminal", True), ("priority", 62)),
                        kg_triple=("det_rule:R_EXCEED_168H_UNOPENED", "DERIVES_OUTCOME", "fact:return_eligibility=REJECT_WINDOW_EXPIRED"),
                        description="签收超 240h 且无故障举证，硬性驳回 REJECT_WINDOW_EXPIRED",
                    )
                )

        if facts.get("fact_within_168h") is True and facts.get("fact_opened_no_defect") is True and "RULE_REJECT_OPENED" not in fired:
            actions.append(
                SearchAction(
                    action_type="FIRE_POLICY_RULE",
                    target="RULE_REJECT_OPENED",
                    params=(("rule_id", "RULE_REJECT_OPENED"), ("derive_key", "return_eligibility"), ("derive_val", "REJECT_OPENED_NOT_ALLOWED"), ("terminal", True), ("priority", 62)),
                    kg_triple=("rule:RULE-AFTER-001", "DERIVES_OUTCOME", "fact:return_eligibility=REJECT_OPENED_NOT_ALLOWED"),
                    description="虽在 168h 内但已拆封且非质量问题，依据 RULE-AFTER-001 驳回无理由退货",
                )
            )

        # 9. 灰色争议转不确定性仲裁网关
        if (facts.get("fact_marginal_overdue") is True or facts.get("fact_opened_defect") is True) and "RULE_DISPUTE_GATE" not in fired and elapsed <= 720.0:
            actions.append(
                SearchAction(
                    action_type="FIRE_POLICY_RULE",
                    target="RULE_DISPUTE_GATE",
                    params=(("rule_id", "RULE_DISPUTE_GATE"), ("derive_key", "dispute_status"), ("derive_val", "UNCERTAIN_DISPUTE"), ("terminal", False), ("priority", 55)),
                    kg_triple=("det_rule:R_TRIGGER_UNCERTAIN_ARBITRATION", "DERIVES_FACT", "fact:return_eligibility=UNCERTAIN_DISPUTE"),
                    description="命中灰色争议复合前件，转入 D-S Murphy 融合 + Mamdani 模糊仲裁分支",
                )
            )

        if facts.get("dispute_status") == "UNCERTAIN_DISPUTE" and "RULE_HYBRID_EVAL" not in fired:
            actions.append(
                SearchAction(
                    action_type="EVALUATE_DISPUTE_EVIDENCE",
                    target="HYBRID_ARBITRATOR",
                    params=(("rule_id", "RULE_HYBRID_EVAL"), ("priority", 58)),
                    kg_triple=("fact:return_eligibility=UNCERTAIN_DISPUTE", "HYBRID_ARBITRATES_TO", "outcome:HYBRID"),
                    description="调用双轨神经-符号仲裁器融合买家信誉/物流传感/质检证据给出终审裁决",
                )
            )

        # 10. 15 天价格保护规则链 (RULE-PRICE-001)
        if "RULE_PRICE_ANCHOR" not in fired and has_pg:
            anchor = "signed_at" if status == "delivered" else "paid_at"
            actions.append(
                SearchAction(
                    action_type="FIRE_POLICY_RULE",
                    target="RULE_PRICE_ANCHOR",
                    params=(("rule_id", "RULE_PRICE_ANCHOR"), ("derive_key", "fact_price_anchor"), ("derive_val", anchor), ("terminal", False), ("priority", 80 if tp == "price_guarantee_eligibility" else 30)),
                    kg_triple=("rule:RULE-PRICE-001", "DERIVES_FACT", f"anchor:{anchor}"),
                    description=f"确认商品具备 15 天价保标识，确定计价起算锚点={anchor}",
                )
            )

        if facts.get("fact_price_anchor") is not None and "RULE_PRICE_WINDOW" not in fired:
            if 0.0 <= elapsed <= 360.0:
                actions.append(
                    SearchAction(
                        action_type="FIRE_POLICY_RULE",
                        target="RULE_PRICE_WITHIN_360H",
                        params=(("rule_id", "RULE_PRICE_WINDOW"), ("derive_key", "fact_within_360h"), ("derive_val", True), ("terminal", False), ("priority", 82 if tp == "price_guarantee_eligibility" else 30)),
                        kg_triple=("cond:elapsed<=360h", "DERIVES_FACT", "fact:within_360h=True"),
                        description=f"价保时间窗核验通过: {elapsed:.1f}h <= 360.0h (15天含边界)",
                    )
                )
            else:
                actions.append(
                    SearchAction(
                        action_type="FIRE_POLICY_RULE",
                        target="RULE_PRICE_EXPIRED",
                        params=(("rule_id", "RULE_PRICE_WINDOW"), ("derive_key", "price_guarantee_eligibility"), ("derive_val", "REJECT_PRICE_WINDOW_EXPIRED"), ("terminal", True), ("priority", 82 if tp == "price_guarantee_eligibility" else 30)),
                        kg_triple=("rule:RULE-PRICE-001", "DERIVES_OUTCOME", "fact:price_window=EXPIRED"),
                        description=f"距锚点已过 {elapsed:.1f}h (>360h)，超出 15 天保价窗口",
                    )
                )

        if facts.get("fact_within_360h") is True and "RULE_PRICE_DIFF_CALC" not in fired:
            if price_diff > 0.0:
                actions.append(
                    SearchAction(
                        action_type="FIRE_POLICY_RULE",
                        target="RULE_PRICE_DROP_ELIGIBLE",
                        params=(("rule_id", "RULE_PRICE_DIFF_CALC"), ("derive_key", "price_guarantee_eligibility"), ("derive_val", "REFUND_PRICE_DIFF"), ("terminal", True), ("priority", 84 if tp == "price_guarantee_eligibility" else 30)),
                        kg_triple=("det_rule:R_PRICE_DROP_ELIGIBLE", "DERIVES_OUTCOME", "fact:price_guarantee_eligibility=REFUND_PRICE_DIFF"),
                        description=f"存在正向降价差额 ¥{price_diff:.1f}，判定保价退差通过 REFUND_PRICE_DIFF",
                    )
                )
            else:
                actions.append(
                    SearchAction(
                        action_type="FIRE_POLICY_RULE",
                        target="RULE_NO_PRICE_DROP",
                        params=(("rule_id", "RULE_PRICE_DIFF_CALC"), ("derive_key", "price_guarantee_eligibility"), ("derive_val", "NO_PRICE_DROP"), ("terminal", True), ("priority", 84 if tp == "price_guarantee_eligibility" else 30)),
                        kg_triple=("det_rule:R_NO_PRICE_DROP", "DERIVES_OUTCOME", "fact:price_guarantee_eligibility=NO_PRICE_DROP"),
                        description="当前到手价未低于实付价 (price_diff <= 0)，判定 NO_PRICE_DROP",
                    )
                )

        # 按优先级微调动作确定性顺序（用于稳定性，但不替算法做决定）
        actions.sort(key=lambda a: a.short_label())
        return actions

    # ------------------------------------------------------------------
    # State Transition T(s, a) -> (s', step_cost)
    # ------------------------------------------------------------------
    def apply_action(
        self,
        state: SearchState,
        action: SearchAction,
        problem: SearchProblem,
    ) -> Tuple[SearchState, float]:
        p = action.param_dict()
        atype = action.action_type

        if atype == "EXPAND_SCENE":
            scene_id = p["scene_id"]
            mech_id = p["mech_id"]
            new_pending_sc = tuple(s for s in state.pending_scenes if s != scene_id)
            new_exp_sc = tuple(list(state.expanded_scenes) + [scene_id])
            new_pend_mech = tuple(
                list(state.pending_mechanisms)
                + ([mech_id] if mech_id not in state.pending_mechanisms and mech_id not in state.applied_mechanisms else [])
            )
            nxt = replace(
                state,
                pending_scenes=new_pending_sc,
                expanded_scenes=new_exp_sc,
                pending_mechanisms=new_pend_mech,
                depth=state.depth + 1,
                g_cost=state.g_cost + STEP_DEDUCTION_COST,
            )
            return nxt, STEP_DEDUCTION_COST

        if atype == "APPLY_MECHANISM":
            mech_id = p["mech_id"]
            mech = self.kg.mechanism_axioms.get(mech_id, {})
            new_pend_mech = tuple(m for m in state.pending_mechanisms if m != mech_id)
            new_app_mech = tuple(list(state.applied_mechanisms) + [mech_id])

            # 合并子类目候选与排除子类目
            ex_subs = set(state.excluded_sub_categories) | set(mech.get("excluded_sub_categories", []))
            imp_subs = [s for s in mech.get("implies_sub_categories", []) if s not in ex_subs]
            cur_cands = [s for s in state.candidate_sub_categories if s not in ex_subs]
            if imp_subs:
                if cur_cands:
                    inter = [s for s in cur_cands if s in imp_subs]
                    merged_cands = inter if inter else imp_subs
                else:
                    merged_cands = imp_subs
            else:
                merged_cands = cur_cands

            new_sub = state.sub_category
            if new_sub in ex_subs:
                new_sub = None
            if new_sub is None and len(merged_cands) == 1:
                new_sub = merged_cands[0]

            # 合并派生约束（显式约束与机理约束取交并）
            cdict = state.constraints_dict()
            init_cdict = state.initial_constraints_dict()
            for c in mech.get("implies_constraints", []):
                ck, cop, cval = c["key"], c["op"], c["value"]
                if ck not in cdict:
                    cdict[ck] = (cop, cval)
                else:
                    old_op, old_v = cdict[ck]
                    # 同方向取更严紧界
                    if old_op == cop == ">=" and is_pure_number(old_v) and is_pure_number(cval):
                        cdict[ck] = (cop, max(float(old_v), float(cval)))
                    elif old_op == cop == "<=" and is_pure_number(old_v) and is_pure_number(cval):
                        cdict[ck] = (cop, min(float(old_v), float(cval)))
                if ck not in init_cdict:
                    init_cdict[ck] = cdict[ck]

            # 合并枚举候选集（取交集）
            cedict: Dict[str, List[Any]] = {k: list(v) for k, v in state.candidate_enum_dict().items()}
            for ek, evals in (mech.get("implies_enum_sets") or {}).items():
                if ek not in cedict:
                    cedict[ek] = list(evals)
                else:
                    inter = [x for x in cedict[ek] if x in evals]
                    cedict[ek] = inter if inter else list(evals)

            # 合并否定排除项
            exdict: Dict[str, List[Any]] = {k: list(v) for k, v in state.excluded_specs_dict().items()}
            for ek, xvals in (mech.get("excluded_enums") or {}).items():
                cur_x = set(exdict.get(ek, []))
                cur_x.update(xvals)
                exdict[ek] = sorted(cur_x, key=str)

            # 合并软特征
            softs = list(state.required_soft_features)
            for sf in mech.get("requires_soft_features", []):
                if sf not in softs:
                    softs.append(sf)

            nxt = replace(
                state,
                pending_mechanisms=new_pend_mech,
                applied_mechanisms=new_app_mech,
                candidate_sub_categories=tuple(merged_cands),
                sub_category=new_sub,
                excluded_sub_categories=tuple(sorted(ex_subs)),
                constraints=_freeze_constraints(cdict),
                initial_constraints=_freeze_constraints(init_cdict),
                candidate_enum_sets=_freeze_dict_of_seqs(cedict),
                excluded_specs=_freeze_dict_of_seqs(exdict),
                required_soft_features=tuple(softs),
                depth=state.depth + 1,
                g_cost=state.g_cost + STEP_DEDUCTION_COST,
            )
            return nxt, STEP_DEDUCTION_COST

        if atype == "RESOLVE_AMBIGUOUS":
            term = p["term"]
            cand = p["candidate"]
            scope = p["scope"]
            new_pend_amb = tuple(t for t in state.pending_ambiguous if t != term)
            new_res_amb = tuple(list(state.resolved_ambiguous) + [(term, str(cand))])
            cdict = state.constraints_dict()
            init_cdict = state.initial_constraints_dict()
            new_sub = state.sub_category
            new_cands = list(state.candidate_sub_categories)

            if scope == "sub_category":
                new_sub = str(cand)
                new_cands = [new_sub]
            elif "." in scope:
                _, sk = scope.split(".", 1)
                cdict[sk] = ("==", cand)
                if sk not in init_cdict:
                    init_cdict[sk] = ("==", cand)

            # 对非主流/次优模糊消解略加微小先验代价（如 104键 与 98键 等权，全肤质等）
            nxt = replace(
                state,
                pending_ambiguous=new_pend_amb,
                resolved_ambiguous=new_res_amb,
                sub_category=new_sub,
                candidate_sub_categories=tuple(new_cands),
                constraints=_freeze_constraints(cdict),
                initial_constraints=_freeze_constraints(init_cdict),
                depth=state.depth + 1,
                g_cost=state.g_cost + STEP_DISAMBIG_COST,
            )
            return nxt, STEP_DISAMBIG_COST

        if atype == "CHOOSE_SUBCATEGORY":
            sc = p["sub_category"]
            # 微小排序偏置：优先首选子类目
            cost = STEP_DEDUCTION_COST
            nxt = replace(
                state,
                sub_category=sc,
                depth=state.depth + 1,
                g_cost=state.g_cost + cost,
            )
            return nxt, cost

        if atype == "RELAX_CONSTRAINT":
            key = p["key"]
            new_val = p["new_val"]
            delta_cost = float(p.get("delta_cost", 0.3))
            step_cost = STEP_RELAX_BASE_COST + delta_cost
            new_max_price = state.max_price
            cdict = state.constraints_dict()
            cedict = {k: list(v) for k, v in state.candidate_enum_dict().items()}

            if key == "final_price":
                new_max_price = float(new_val)
            elif key.startswith("enum_set:"):
                ek = key.split(":", 1)[1]
                cedict.pop(ek, None)
            else:
                if new_val == "ANY":
                    cdict.pop(key, None)
                else:
                    cdict[key] = (p["op"], new_val)

            nxt = replace(
                state,
                max_price=new_max_price,
                constraints=_freeze_constraints(cdict),
                candidate_enum_sets=_freeze_dict_of_seqs(cedict),
                depth=state.depth + 1,
                g_cost=state.g_cost + step_cost,
            )
            return nxt, step_cost

        if atype == "SELECT_SKU":
            sid = p["sku_id"]
            sku = self.kg.sku_by_id[sid]
            sub_cat = sku.get("sub_category")
            # 终端选品质量代价：相对初始原始需求的累计归一化损失 + 软特征/空值/性价比微调
            norm_deficit = self.kg.compute_sku_total_deficit(
                sku=sku,
                initial_constraints=state.initial_constraints_dict(),
                initial_max_price=state.initial_max_price,
            )
            _, miss_soft = self.kg.count_soft_feature_matches(sku, state.required_soft_features)
            null_cnt = self.kg.count_null_constrained_specs(sku, state.initial_constraints_dict())
            p_min, p_max = self.kg.sub_price_bounds.get(sub_cat or "", (0.0, 500.0))
            p_span = max(p_max - p_min, 50.0)
            price_tie = 0.02 * max(0.0, float(sku.get("final_price", 0.0)) - p_min) / p_span
            # 避免因已有 RELAX_CONSTRAINT 重复计入 delta_cost：以真实终端偏差与步数综合
            # 注：由于 RELAX_CONSTRAINT 已经支付了 delta_cost，此处对已发生的增量只补差额（包含松弛跳跃/软特征/空值/价格偏序）
            step_cost = 0.05 + 0.08 * miss_soft + 0.12 * null_cnt + price_tie + 0.15 * norm_deficit
            nxt = replace(
                state,
                selected_sku=sid,
                sub_category=sub_cat,
                depth=state.depth + 1,
                g_cost=state.g_cost + step_cost,
            )
            return nxt, step_cost

        if atype == "FIRE_POLICY_RULE":
            fdict = state.facts_dict()
            d_key = p["derive_key"]
            d_val = p["derive_val"]
            fdict[d_key] = d_val
            new_fired = tuple(list(state.fired_rules) + [p["rule_id"]])
            term_out = str(d_val) if p.get("terminal") else state.terminal_outcome
            # 若目标只看 return_eligibility 且触发的是 price_guarantee 规则，则微增无关分支代价值以体现启发/代价意识
            tp = state.target_predicate or "return_eligibility"
            is_irrelevant = (
                (tp == "price_guarantee_eligibility" and p["rule_id"].startswith(("RULE_RETURN", "RULE_CONDITION", "RULE_AFTER", "RULE_SHIP")))
                or (tp in ("return_eligibility", "aftersales_bundle") and p["rule_id"].startswith("RULE_PRICE"))
            )
            cost = STEP_POLICY_COST + (0.25 if is_irrelevant else 0.0)
            nxt = replace(
                state,
                facts=tuple(sorted(fdict.items(), key=lambda x: x[0])),
                fired_rules=new_fired,
                terminal_outcome=term_out,
                depth=state.depth + 1,
                g_cost=state.g_cost + cost,
            )
            return nxt, cost

        if atype == "EVALUATE_DISPUTE_EVIDENCE":
            fdict = state.facts_dict()
            arb = self.arbitrator.arbitrate(fdict)
            fdict["return_eligibility"] = arb.decision_code
            fdict["hybrid_compensation"] = arb.compensation_amount
            fdict["ds_conflict_k"] = arb.ds_conflict_k
            new_fired = tuple(list(state.fired_rules) + [p["rule_id"]])
            nxt = replace(
                state,
                facts=tuple(sorted(fdict.items(), key=lambda x: x[0])),
                fired_rules=new_fired,
                terminal_outcome=arb.decision_code,
                depth=state.depth + 1,
                g_cost=state.g_cost + STEP_POLICY_COST,
            )
            return nxt, STEP_POLICY_COST

        raise ValueError(f"Unknown action type: {atype!r}")

    # ------------------------------------------------------------------
    # Heuristic Function h(n; theta) (基于图谱元信息与状态结构的轻量启发式，严禁遍历全库计算Oracle残差)
    # ------------------------------------------------------------------
    def compute_heuristic_features(self, state: SearchState, problem: SearchProblem) -> Dict[str, float]:
        if self.is_goal(state, problem):
            return {
                "f_pending_reasoning": 0.0,
                "f_needs_relax": 0.0,
                "f_constraint_tightness": 0.0,
                "f_enum_rigidity": 0.0,
                "f_budget_tightness": 0.0,
                "f_policy_dist": 0.0,
            }

        if state.task_type == "aftersales":
            facts = state.facts_dict()
            tp = state.target_predicate or "return_eligibility"
            rem = 1.0
            if tp == "price_guarantee_eligibility":
                if facts.get("fact_price_anchor") is None:
                    rem += 2.0
                elif facts.get("fact_within_360h") is None:
                    rem += 1.0
            else:
                if str(facts.get("order_status", "delivered")) != "delivered" or facts.get("buyer_risk_level") == "HIGH_FRAUD_RISK":
                    rem = 1.0
                else:
                    if facts.get("fact_order_delivered") is not True:
                        rem += 2.5
                    elif facts.get("fact_within_168h") is None and facts.get("fact_marginal_overdue") is None and facts.get("fact_exceed_240h") is None:
                        rem += 1.5
                    if facts.get("fact_item_unopened") is None and facts.get("fact_opened_defect") is None and facts.get("fact_opened_no_defect") is None:
                        rem += 1.0
                    if tp == "aftersales_bundle" and facts.get("return_eligibility") != "ELIGIBLE_7D_STANDARD":
                        rem += 1.0
                    if facts.get("dispute_status") == "UNCERTAIN_DISPUTE":
                        rem = 1.0
            return {
                "f_pending_reasoning": 0.0,
                "f_needs_relax": 0.0,
                "f_constraint_tightness": 0.0,
                "f_enum_rigidity": 0.0,
                "f_budget_tightness": 0.0,
                "f_policy_dist": rem,
            }

        # 导购状态结构与 Schema 元数据特征计算（O(d) 不做全商品联合前瞻搜索）
        n_pending = float(len(state.pending_scenes) * 2 + len(state.pending_mechanisms) + len(state.pending_ambiguous))
        if state.sub_category:
            pool = self.kg.skus_by_sub.get(state.sub_category, [])
        elif state.candidate_sub_categories:
            pool = [
                s
                for sc in state.candidate_sub_categories
                if sc not in state.excluded_sub_categories
                for s in self.kg.skus_by_sub.get(sc, [])
            ]
        else:
            pool = self.kg.catalog

        cdict = state.constraints_dict()
        cedict = state.candidate_enum_dict()
        exdict = state.excluded_specs_dict()

        has_match = any(
            self.kg.check_sku_satisfies(
                sku=s,
                sub_category=state.sub_category,
                candidate_sub_categories=state.candidate_sub_categories,
                excluded_sub_categories=state.excluded_sub_categories,
                max_price=state.max_price,
                constraints=cdict,
                candidate_enum_sets=cedict,
                excluded_specs=exdict,
                required_soft_features=state.required_soft_features,
                require_soft_strict=state.require_soft_strict,
                strict_null=state.strict_null,
            )
            for s in pool
        )

        # 若全部场景/机理已完成且已有直接命中商品，只需最后 1 步 SELECT_SKU 即可完结
        if has_match and n_pending == 0:
            return {
                "f_pending_reasoning": 0.0,
                "f_needs_relax": 0.0,
                "f_constraint_tightness": 0.0,
                "f_enum_rigidity": 0.0,
                "f_budget_tightness": 0.0,
                "f_policy_dist": 0.0,
            }

        sub_sc = state.sub_category or (state.candidate_sub_categories[0] if len(state.candidate_sub_categories) == 1 else None)
        tightness = 0.0
        enum_rigid = 0.0
        budget_tight = 0.0

        for k, (op, val) in cdict.items():
            meta = self.kg.get_spec_meta(sub_sc, k)
            if meta.get("type") == "number" and is_pure_number(val):
                rng = meta.get("range", [0, 1])
                lo, hi = float(rng[0]), float(rng[1])
                span = max(hi - lo, 1e-9)
                if op in (">=", ">"):
                    tightness += max(0.0, min(1.5, (float(val) - lo) / span))
                elif op in ("<=", "<"):
                    tightness += max(0.0, min(1.5, (hi - float(val)) / span))
            elif meta.get("type") == "enum":
                enum_rigid += 1.0

        enum_rigid += 0.6 * len(cedict)

        if state.max_price is not None and sub_sc:
            p_min, p_max = self.kg.sub_price_bounds.get(sub_sc, (0.0, 500.0))
            p_span = max(p_max - p_min, 50.0)
            budget_tight = max(0.0, min(1.5, (p_max - float(state.max_price)) / p_span))

        return {
            "f_pending_reasoning": n_pending,
            "f_needs_relax": 0.0 if (has_match and n_pending == 0) else 1.0,
            "f_constraint_tightness": round(tightness, 6),
            "f_enum_rigidity": round(enum_rigid, 6),
            "f_budget_tightness": round(budget_tight, 6),
            "f_policy_dist": 0.0,
        }

    def compute_heuristic(
        self,
        state: SearchState,
        problem: SearchProblem,
        config: HeuristicConfig,
    ) -> float:
        feats = self.compute_heuristic_features(state, problem)
        raw = (
            config.w_pending_reasoning * feats["f_pending_reasoning"]
            + config.w_needs_relax * feats["f_needs_relax"]
            + config.w_constraint_tightness * feats["f_constraint_tightness"]
            + config.w_enum_rigidity * feats["f_enum_rigidity"]
            + config.w_budget_tightness * feats["f_budget_tightness"]
            + config.w_policy_dist * feats["f_policy_dist"]
        )
        return round(max(0.0, raw), 6)


def _extract_answer(state: Optional[SearchState], problem: SearchProblem) -> Optional[str]:
    if state is None:
        return None
    if state.task_type == "aftersales":
        return state.terminal_outcome
    return state.selected_sku


def _build_explanation(path_actions: Sequence[SearchAction], answer: Optional[str]) -> str:
    if not path_actions:
        return f"结论: {answer}" if answer else "未求得合法解"
    lines = [f"[{i+1}] {a.description}" for i, a in enumerate(path_actions)]
    if answer:
        lines.append(f"=> 最终推理输出: {answer}")
    return " -> ".join(lines)


# ==============================================================================
# 5. 三大独立可切换搜索内核 (BFS / A* / MCTS)
# ==============================================================================
class BaseKGSearchKernel:
    kernel_name: str = "BASE"

    def __init__(
        self,
        space: Optional[KGSearchSpace] = None,
        max_expansions: int = 1500,
    ) -> None:
        self.space = space or KGSearchSpace()
        self.max_expansions = max_expansions

    def solve(self, problem: SearchProblem) -> SearchResult:
        raise NotImplementedError


class BFSSearchKernel(BaseKGSearchKernel):
    """宽度优先盲目搜索基线 (Uninformed Breadth-First Search)."""

    kernel_name: str = "BFS"

    def solve(self, problem: SearchProblem) -> SearchResult:
        t0 = time.perf_counter_ns()
        root = problem.initial_state
        trace = SearchTreeTrace(problem_id=problem.problem_id, kernel_name=self.kernel_name)

        root_nid = "N0"
        trace.nodes.append(
            SearchTreeNode(
                node_id=root_nid,
                parent_id=None,
                action_label="INIT",
                description="初始问题状态",
                depth=0,
                g_cost=0.0,
                h_cost=0.0,
                f_cost=0.0,
                status="root",
            )
        )

        # Queue stores (state, path_actions, node_id, parent_node_ids)
        queue: deque = deque([(root, [], root_nid, [root_nid])])
        visited: set = {root.canonical_signature()}

        expanded = 0
        generated = 1
        duplicate_hits = 0
        dead_ends = 0
        nid_counter = 1

        while queue and expanded < self.max_expansions:
            state, path, cur_nid, chain_nids = queue.popleft()
            expanded += 1

            if self.space.is_goal(state, problem):
                for idx, n in enumerate(trace.nodes):
                    if n.node_id == cur_nid:
                        trace.nodes[idx].status = "goal"
                        break
                trace.winning_node_ids = chain_nids
                ans = _extract_answer(state, problem)
                elapsed_ms = (time.perf_counter_ns() - t0) / 1e6
                steps = len(path)
                wasted = max(0, expanded - steps)
                redund = (duplicate_hits + wasted) / max(expanded + duplicate_hits, 1)
                return SearchResult(
                    problem_id=problem.problem_id,
                    task_type=problem.task_type,
                    kernel_name=self.kernel_name,
                    solved=True,
                    answer=ans,
                    path_actions=path,
                    final_state=state,
                    metrics=SearchMetrics(
                        kernel_name=self.kernel_name,
                        solved=True,
                        expanded_nodes=expanded,
                        generated_nodes=generated,
                        duplicate_hits=duplicate_hits,
                        dead_ends=dead_ends,
                        guard_pruned=0,
                        solution_steps=steps,
                        total_cost=state.g_cost,
                        redundant_path_ratio=round(redund, 4),
                        latency_ms=elapsed_ms,
                    ),
                    trace=trace,
                    explanation=_build_explanation(path, ans),
                )

            legal = self.space.get_legal_actions(state, problem)
            if not legal:
                dead_ends += 1
                continue

            for act in legal:
                nxt, _ = self.space.apply_action(state, act, problem)
                generated += 1
                sig = nxt.canonical_signature()
                child_nid = f"N{nid_counter}"
                nid_counter += 1

                if sig in visited:
                    duplicate_hits += 1
                    if len(trace.nodes) < 120:
                        trace.nodes.append(
                            SearchTreeNode(
                                node_id=child_nid,
                                parent_id=cur_nid,
                                action_label=act.short_label(),
                                description=act.description,
                                depth=nxt.depth,
                                g_cost=nxt.g_cost,
                                h_cost=0.0,
                                f_cost=nxt.g_cost,
                                status="pruned_duplicate",
                                kg_triple=act.kg_triple,
                            )
                        )
                    continue

                visited.add(sig)
                if len(trace.nodes) < 120:
                    trace.nodes.append(
                        SearchTreeNode(
                            node_id=child_nid,
                            parent_id=cur_nid,
                            action_label=act.short_label(),
                            description=act.description,
                            depth=nxt.depth,
                            g_cost=nxt.g_cost,
                            h_cost=0.0,
                            f_cost=nxt.g_cost,
                            status="expanded",
                            kg_triple=act.kg_triple,
                        )
                    )
                queue.append((nxt, path + [act], child_nid, chain_nids + [child_nid]))

        elapsed_ms = (time.perf_counter_ns() - t0) / 1e6
        redund = (duplicate_hits + expanded) / max(expanded + duplicate_hits, 1)
        return SearchResult(
            problem_id=problem.problem_id,
            task_type=problem.task_type,
            kernel_name=self.kernel_name,
            solved=False,
            answer=None,
            path_actions=[],
            final_state=None,
            metrics=SearchMetrics(
                kernel_name=self.kernel_name,
                solved=False,
                expanded_nodes=expanded,
                generated_nodes=generated,
                duplicate_hits=duplicate_hits,
                dead_ends=dead_ends,
                guard_pruned=0,
                solution_steps=0,
                total_cost=0.0,
                redundant_path_ratio=round(redund, 4),
                latency_ms=elapsed_ms,
            ),
            trace=trace,
            explanation="BFS 达到最大节点预算，未求得满足条件的目标解。",
        )


class AStarSearchKernel(BaseKGSearchKernel):
    """
    A* 启发式搜索内核 (支持参数化 HeuristicConfig，并预留 Stage 2 专家规则剪枝与 LLM/ML 评估钩子).
    """

    kernel_name: str = "A_STAR"

    def __init__(
        self,
        space: Optional[KGSearchSpace] = None,
        heuristic_config: Optional[HeuristicConfig] = None,
        max_expansions: int = 1500,
        branch_guard: Optional[BranchGuardFn] = None,
        node_evaluator: Optional[NodeEvaluatorFn] = None,
        kernel_label: Optional[str] = None,
    ) -> None:
        super().__init__(space=space, max_expansions=max_expansions)
        self.heuristic_config = heuristic_config or HeuristicConfig.default_manual()
        self.branch_guard = branch_guard
        self.node_evaluator = node_evaluator
        if kernel_label:
            self.kernel_name = kernel_label

    def solve(self, problem: SearchProblem) -> SearchResult:
        t0 = time.perf_counter_ns()
        root = problem.initial_state
        h0 = self.space.compute_heuristic(root, problem, self.heuristic_config)
        f0 = root.g_cost + self.heuristic_config.heuristic_weight * h0

        trace = SearchTreeTrace(problem_id=problem.problem_id, kernel_name=self.kernel_name)
        root_nid = "N0"
        trace.nodes.append(
            SearchTreeNode(
                node_id=root_nid,
                parent_id=None,
                action_label="INIT",
                description="初始问题状态",
                depth=0,
                g_cost=0.0,
                h_cost=h0,
                f_cost=f0,
                status="root",
            )
        )

        # Heap tuple: (f_cost, h_cost, depth, tie_seq, state, path, node_id, chain_nids)
        seq = 0
        pq: List[Tuple[float, float, int, int, SearchState, List[SearchAction], str, List[str]]] = [
            (f0, h0, 0, seq, root, [], root_nid, [root_nid])
        ]
        best_g: Dict[Tuple[Any, ...], float] = {root.canonical_signature(): 0.0}
        closed: set = set()

        expanded = 0
        generated = 1
        duplicate_hits = 0
        dead_ends = 0
        guard_pruned = 0
        nid_counter = 1

        while pq and expanded < self.max_expansions:
            _, _, _, _, state, path, cur_nid, chain_nids = heapq.heappop(pq)
            sig = state.canonical_signature()
            if sig in closed:
                duplicate_hits += 1
                continue
            closed.add(sig)
            expanded += 1

            if self.space.is_goal(state, problem):
                for idx, n in enumerate(trace.nodes):
                    if n.node_id == cur_nid:
                        trace.nodes[idx].status = "goal"
                        break
                trace.winning_node_ids = chain_nids
                ans = _extract_answer(state, problem)
                elapsed_ms = (time.perf_counter_ns() - t0) / 1e6
                steps = len(path)
                wasted = max(0, expanded - steps)
                redund = (duplicate_hits + wasted) / max(expanded + duplicate_hits, 1)
                return SearchResult(
                    problem_id=problem.problem_id,
                    task_type=problem.task_type,
                    kernel_name=self.kernel_name,
                    solved=True,
                    answer=ans,
                    path_actions=path,
                    final_state=state,
                    metrics=SearchMetrics(
                        kernel_name=self.kernel_name,
                        solved=True,
                        expanded_nodes=expanded,
                        generated_nodes=generated,
                        duplicate_hits=duplicate_hits,
                        dead_ends=dead_ends,
                        guard_pruned=guard_pruned,
                        solution_steps=steps,
                        total_cost=state.g_cost,
                        redundant_path_ratio=round(redund, 4),
                        latency_ms=elapsed_ms,
                    ),
                    trace=trace,
                    explanation=_build_explanation(path, ans),
                )

            legal = self.space.get_legal_actions(state, problem)
            if not legal:
                dead_ends += 1
                continue

            for act in legal:
                if self.branch_guard is not None:
                    ok_guard, guard_reason = self.branch_guard(state, act, problem)
                    if not ok_guard:
                        guard_pruned += 1
                        if len(trace.nodes) < 120:
                            trace.nodes.append(
                                SearchTreeNode(
                                    node_id=f"N{nid_counter}",
                                    parent_id=cur_nid,
                                    action_label=act.short_label(),
                                    description=f"[专家剪枝] {guard_reason}",
                                    depth=state.depth + 1,
                                    g_cost=state.g_cost,
                                    h_cost=0.0,
                                    f_cost=state.g_cost,
                                    status="pruned_guard",
                                    kg_triple=act.kg_triple,
                                )
                            )
                            nid_counter += 1
                        continue

                nxt, _ = self.space.apply_action(state, act, problem)
                if self.node_evaluator is not None:
                    extra_cost, _ = self.node_evaluator(state, nxt, act, problem)
                    if extra_cost != 0.0:
                        nxt = replace(nxt, g_cost=max(0.0, nxt.g_cost + float(extra_cost)))

                generated += 1
                nxt_sig = nxt.canonical_signature()
                if nxt_sig in best_g and nxt.g_cost >= best_g[nxt_sig] - 1e-9:
                    duplicate_hits += 1
                    continue

                best_g[nxt_sig] = nxt.g_cost
                # 若之前曾以更高 g 值入关闭集，允许 reopen
                if nxt_sig in closed:
                    closed.remove(nxt_sig)

                h_nxt = self.space.compute_heuristic(nxt, problem, self.heuristic_config)
                f_nxt = nxt.g_cost + self.heuristic_config.heuristic_weight * h_nxt
                seq += 1
                child_nid = f"N{nid_counter}"
                nid_counter += 1

                if len(trace.nodes) < 120:
                    trace.nodes.append(
                        SearchTreeNode(
                            node_id=child_nid,
                            parent_id=cur_nid,
                            action_label=act.short_label(),
                            description=act.description,
                            depth=nxt.depth,
                            g_cost=nxt.g_cost,
                            h_cost=h_nxt,
                            f_cost=f_nxt,
                            status="expanded",
                            kg_triple=act.kg_triple,
                        )
                    )
                heapq.heappush(pq, (f_nxt, h_nxt, nxt.depth, seq, nxt, path + [act], child_nid, chain_nids + [child_nid]))

        elapsed_ms = (time.perf_counter_ns() - t0) / 1e6
        redund = (duplicate_hits + expanded) / max(expanded + duplicate_hits, 1)
        return SearchResult(
            problem_id=problem.problem_id,
            task_type=problem.task_type,
            kernel_name=self.kernel_name,
            solved=False,
            answer=None,
            path_actions=[],
            final_state=None,
            metrics=SearchMetrics(
                kernel_name=self.kernel_name,
                solved=False,
                expanded_nodes=expanded,
                generated_nodes=generated,
                duplicate_hits=duplicate_hits,
                dead_ends=dead_ends,
                guard_pruned=guard_pruned,
                solution_steps=0,
                total_cost=0.0,
                redundant_path_ratio=round(redund, 4),
                latency_ms=elapsed_ms,
            ),
            trace=trace,
            explanation="A* 搜索达到节点预算，未求得满足约束的目标解。",
        )


@dataclass
class _MCTSNode:
    node_id: str
    state: SearchState
    parent: Optional["_MCTSNode"] = None
    action_from_parent: Optional[SearchAction] = None
    children: List["_MCTSNode"] = field(default_factory=list)
    untried_actions: Optional[List[SearchAction]] = None
    visits: int = 0
    total_reward: float = 0.0
    prior_score: float = 0.5


class MCTSSearchKernel(BaseKGSearchKernel):
    """
    蒙特卡洛树搜索内核 (Selection-UCB1 / Expansion / Simulation Rollout / Backpropagation).
    同样预留 Stage 2 branch_guard 与 prior/node_evaluator 评估接口。
    """

    kernel_name: str = "MCTS"

    def __init__(
        self,
        space: Optional[KGSearchSpace] = None,
        heuristic_config: Optional[HeuristicConfig] = None,
        num_simulations: int = 80,
        max_rollout_depth: int = 8,
        exploration_c: float = 1.414,
        seed: int = 42,
        branch_guard: Optional[BranchGuardFn] = None,
        prior_evaluator: Optional[NodeEvaluatorFn] = None,
        kernel_label: Optional[str] = None,
    ) -> None:
        super().__init__(space=space, max_expansions=num_simulations * max_rollout_depth)
        self.heuristic_config = heuristic_config or HeuristicConfig.default_manual()
        self.num_simulations = num_simulations
        self.max_rollout_depth = max_rollout_depth
        self.exploration_c = exploration_c
        self.seed = seed
        self.branch_guard = branch_guard
        self.prior_evaluator = prior_evaluator
        if kernel_label:
            self.kernel_name = kernel_label

    def _filtered_legal_actions(self, state: SearchState, problem: SearchProblem, guard_cnt: List[int]) -> List[SearchAction]:
        raw = self.space.get_legal_actions(state, problem)
        if self.branch_guard is None:
            return raw
        out: List[SearchAction] = []
        for a in raw:
            ok, _ = self.branch_guard(state, a, problem)
            if ok:
                out.append(a)
            else:
                guard_cnt[0] += 1
        return out

    def _uct_select(self, node: _MCTSNode) -> _MCTSNode:
        ln_n = math.log(max(node.visits, 1))
        best_child = node.children[0]
        best_score = -1e18
        for ch in node.children:
            if ch.visits == 0:
                score = 1e9 + ch.prior_score
            else:
                q_mean = ch.total_reward / ch.visits
                u_val = self.exploration_c * math.sqrt(ln_n / ch.visits)
                score = q_mean + 0.15 * ch.prior_score + u_val
            if score > best_score:
                best_score = score
                best_child = ch
        return best_child

    def _reconstruct_actions(self, node: _MCTSNode) -> Tuple[List[SearchAction], List[str]]:
        acts: List[SearchAction] = []
        nids: List[str] = []
        cur: Optional[_MCTSNode] = node
        while cur is not None:
            nids.append(cur.node_id)
            if cur.action_from_parent is not None:
                acts.append(cur.action_from_parent)
            cur = cur.parent
        acts.reverse()
        nids.reverse()
        return acts, nids

    def solve(self, problem: SearchProblem) -> SearchResult:
        t0 = time.perf_counter_ns()
        rng = random.Random(self.seed)
        guard_cnt = [0]

        root_state = problem.initial_state
        root = _MCTSNode(
            node_id="M0",
            state=root_state,
            untried_actions=self._filtered_legal_actions(root_state, problem, guard_cnt),
        )

        best_goal_cost = float("inf")
        best_goal_state: Optional[SearchState] = None
        best_goal_actions: List[SearchAction] = []
        best_goal_node_id: Optional[str] = None

        seen_sigs: set = {root_state.canonical_signature()}
        expanded_nodes = 1
        generated_nodes = 1
        duplicate_hits = 0
        dead_ends = 0
        nid_counter = 1

        if self.space.is_goal(root_state, problem):
            best_goal_cost = 0.0
            best_goal_state = root_state
            best_goal_node_id = root.node_id

        for _sim in range(self.num_simulations):
            node = root
            branch_sigs = {root_state.canonical_signature()}

            # 1. Selection
            while (node.untried_actions is not None and len(node.untried_actions) == 0) and node.children:
                node = self._uct_select(node)
                branch_sigs.add(node.state.canonical_signature())

            # 2. Expansion
            if node.untried_actions is None:
                node.untried_actions = self._filtered_legal_actions(node.state, problem, guard_cnt)

            if node.untried_actions and not self.space.is_goal(node.state, problem):
                # 引导微偏好选一个尚未尝试的动作展开
                act = node.untried_actions.pop(rng.randrange(len(node.untried_actions)))
                nxt_state, _ = self.space.apply_action(node.state, act, problem)
                generated_nodes += 1
                sig = nxt_state.canonical_signature()
                if sig in seen_sigs:
                    duplicate_hits += 1
                else:
                    seen_sigs.add(sig)

                h_val = self.space.compute_heuristic(nxt_state, problem, self.heuristic_config)
                prior = math.exp(-0.4 * h_val)
                if self.prior_evaluator is not None:
                    cost_delta, _ = self.prior_evaluator(node.state, nxt_state, act, problem)
                    prior = max(0.05, min(1.0, prior - 0.3 * float(cost_delta)))

                child = _MCTSNode(
                    node_id=f"M{nid_counter}",
                    state=nxt_state,
                    parent=node,
                    action_from_parent=act,
                    untried_actions=None,
                    prior_score=prior,
                )
                nid_counter += 1
                expanded_nodes += 1
                node.children.append(child)
                node = child
                branch_sigs.add(sig)

            # 3. Simulation (Rollout)
            roll_state = node.state
            roll_actions: List[SearchAction] = []
            roll_steps = 0
            hit_dead_end = False

            while not self.space.is_goal(roll_state, problem) and roll_steps < self.max_rollout_depth:
                legal = self._filtered_legal_actions(roll_state, problem, guard_cnt)
                if not legal:
                    hit_dead_end = True
                    dead_ends += 1
                    break

                # 使用轻量启发半引导随机 rollout（避免盲目震荡死循环）
                scored_cands: List[Tuple[float, SearchAction, SearchState]] = []
                for cand_a in legal:
                    cs, _ = self.space.apply_action(roll_state, cand_a, problem)
                    generated_nodes += 1
                    if cs.canonical_signature() in branch_sigs:
                        duplicate_hits += 1
                        continue
                    ch = self.space.compute_heuristic(cs, problem, self.heuristic_config)
                    scored_cands.append((cs.g_cost + ch, cand_a, cs))

                if not scored_cands:
                    hit_dead_end = True
                    dead_ends += 1
                    break

                # Soft-greedy rollout：80% 走较优分支，20% 随机探索保持蒙特卡洛多样性
                scored_cands.sort(key=lambda x: x[0])
                if rng.random() < 0.80:
                    _, chosen_a, chosen_s = scored_cands[0]
                else:
                    _, chosen_a, chosen_s = scored_cands[rng.randrange(len(scored_cands))]

                branch_sigs.add(chosen_s.canonical_signature())
                roll_actions.append(chosen_a)
                roll_state = chosen_s
                roll_steps += 1

            # Reward assignment
            if self.space.is_goal(roll_state, problem):
                reward = 1.0 / (1.0 + 0.5 * roll_state.g_cost)
                if roll_state.g_cost < best_goal_cost - 1e-9:
                    base_acts, _ = self._reconstruct_actions(node)
                    best_goal_cost = roll_state.g_cost
                    best_goal_state = roll_state
                    best_goal_actions = base_acts + roll_actions
                    best_goal_node_id = node.node_id
            elif hit_dead_end:
                reward = 0.05
            else:
                h_leaf = self.space.compute_heuristic(roll_state, problem, self.heuristic_config)
                reward = 0.45 * math.exp(-0.5 * h_leaf)

            # 4. Backpropagation
            bp: Optional[_MCTSNode] = node
            while bp is not None:
                bp.visits += 1
                bp.total_reward += reward
                bp = bp.parent

        # 组装 Trace（从 BFS 遍历 MCTS 树导出结构化树迹，最多 120 节点）
        trace = SearchTreeTrace(problem_id=problem.problem_id, kernel_name=self.kernel_name)
        bfs_q: deque = deque([root])
        while bfs_q and len(trace.nodes) < 120:
            cur = bfs_q.popleft()
            h_c = self.space.compute_heuristic(cur.state, problem, self.heuristic_config)
            st_lbl = "root" if cur.parent is None else ("goal" if self.space.is_goal(cur.state, problem) else "expanded")
            trace.nodes.append(
                SearchTreeNode(
                    node_id=cur.node_id,
                    parent_id=cur.parent.node_id if cur.parent else None,
                    action_label=cur.action_from_parent.short_label() if cur.action_from_parent else "INIT",
                    description=cur.action_from_parent.description if cur.action_from_parent else "MCTS 根节点",
                    depth=cur.state.depth,
                    g_cost=cur.state.g_cost,
                    h_cost=h_c,
                    f_cost=cur.state.g_cost + h_c,
                    status=st_lbl,
                    kg_triple=cur.action_from_parent.kg_triple if cur.action_from_parent else None,
                    visit_count=cur.visits,
                    q_value=cur.total_reward / max(cur.visits, 1),
                )
            )
            for ch in sorted(cur.children, key=lambda c: -c.visits):
                bfs_q.append(ch)

        solved = best_goal_state is not None
        ans = _extract_answer(best_goal_state, problem)
        steps = len(best_goal_actions)
        elapsed_ms = (time.perf_counter_ns() - t0) / 1e6
        wasted = max(0, expanded_nodes - steps) if solved else expanded_nodes
        redund = (duplicate_hits + wasted) / max(expanded_nodes + duplicate_hits, 1)

        if best_goal_node_id:
            # trace chain back from best_goal_node_id if inside tree
            parent_map = {n.node_id: n.parent_id for n in trace.nodes}
            cur_id: Optional[str] = best_goal_node_id
            wchain: List[str] = []
            while cur_id is not None and cur_id in parent_map:
                wchain.append(cur_id)
                cur_id = parent_map[cur_id]
            wchain.reverse()
            trace.winning_node_ids = wchain

        return SearchResult(
            problem_id=problem.problem_id,
            task_type=problem.task_type,
            kernel_name=self.kernel_name,
            solved=solved,
            answer=ans,
            path_actions=best_goal_actions,
            final_state=best_goal_state,
            metrics=SearchMetrics(
                kernel_name=self.kernel_name,
                solved=solved,
                expanded_nodes=expanded_nodes,
                generated_nodes=generated_nodes,
                duplicate_hits=duplicate_hits,
                dead_ends=dead_ends,
                guard_pruned=guard_cnt[0],
                solution_steps=steps,
                total_cost=best_goal_cost if solved else 0.0,
                redundant_path_ratio=round(redund, 4),
                latency_ms=elapsed_ms,
            ),
            trace=trace,
            explanation=_build_explanation(best_goal_actions, ans) if solved else "MCTS 在模拟次数内未触达合法终止态。",
        )


# ==============================================================================
# 6. 便捷工厂函数：从基准样例字典/自然语言构建 SearchProblem
# ==============================================================================
def build_search_problem_from_case(
    case: Dict[str, Any],
    kg: Optional[HuigouDomainKG] = None,
) -> SearchProblem:
    """将结构化多跳问答评测样本或线上结构化请求转换为形式化 SearchProblem。"""
    domain_kg = kg or get_domain_kg()
    pid = str(case.get("id", "PROB-UNKNOWN"))
    task_type = case["task_type"]
    query = str(case.get("query", ""))

    if task_type == "aftersales":
        facts = dict(case.get("facts") or {})
        tp = str(case.get("target_predicate", "return_eligibility"))
        state = SearchState(
            task_type="aftersales",
            facts=tuple(sorted(facts.items(), key=lambda x: x[0])),
            target_predicate=tp,
        )
        return SearchProblem(
            problem_id=pid,
            task_type="aftersales",
            query=query,
            initial_state=state,
            hop_complexity=int(case.get("hops", 2)),
            goal_description=f"Prove {tp}",
            extra_context={"order_id": facts.get("order_id")},
        )

    # 导购推理 / 多维松弛问题构造
    inp = dict(case.get("initial_input") or {})
    cands = tuple(inp.get("candidate_sub_categories") or ([inp["sub_category"]] if inp.get("sub_category") else []))
    sub_cat = inp.get("sub_category")
    scenes = list(inp.get("scenes") or [])
    if not scenes and inp.get("auto_extract_scenes", True):
        scenes = domain_kg.extract_scene_hits(query, sub_category=sub_cat)

    ambiguous = list(inp.get("ambiguous_terms") or [])
    if not ambiguous and inp.get("auto_extract_ambiguous", False):
        ambiguous = domain_kg.detect_ambiguous_hits(query)

    init_c: Dict[str, Tuple[str, Any]] = {}
    for hc in inp.get("hard_constraints", []):
        k = hc["key"]
        if k == "final_price":
            continue
        init_c[k] = (hc["op"], hc["value"])

    max_price = inp.get("max_price")
    if max_price is None:
        for hc in inp.get("hard_constraints", []):
            if hc["key"] == "final_price":
                max_price = float(hc["value"])

    state = SearchState(
        task_type=task_type,
        pending_scenes=tuple(scenes),
        pending_ambiguous=tuple(ambiguous),
        candidate_sub_categories=cands,
        sub_category=sub_cat,
        excluded_sub_categories=tuple(inp.get("excluded_sub_categories") or ()),
        max_price=float(max_price) if max_price is not None else None,
        initial_max_price=float(max_price) if max_price is not None else None,
        constraints=_freeze_constraints(init_c),
        initial_constraints=_freeze_constraints(init_c),
        candidate_enum_sets=_freeze_dict_of_seqs(inp.get("candidate_enum_sets") or {}),
        excluded_specs=_freeze_dict_of_seqs(inp.get("excluded_specs") or {}),
        required_soft_features=tuple(inp.get("soft_features") or ()),
        locked_keys=tuple(inp.get("locked_keys") or ()),
        require_soft_strict=bool(inp.get("require_soft_strict", True)),
        strict_null=bool(inp.get("strict_null", True)),
    )
    return SearchProblem(
        problem_id=pid,
        task_type=task_type,
        query=query,
        initial_state=state,
        hop_complexity=int(case.get("hops", 2)),
        goal_description=str(case.get("goal_desc", "")),
        extra_context={"locked_keys": list(state.locked_keys)},
    )
