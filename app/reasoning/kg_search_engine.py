# -*- coding: utf-8 -*-
"""知识图谱多跳推理状态空间建模与多内核搜索引擎 (app/reasoning/kg_search_engine.py)"""

from __future__ import annotations

import heapq, math, random, time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Literal, Optional, Sequence, Tuple

from app.reasoning.domain_kg import HuigouDomainKG, compare_spec_value, get_domain_kg, is_pure_number, normalize_kg_text
from app.reasoning.hybrid_arbitrator import HybridArbitrator, get_hybrid_arbitrator

STEP_DEDUCTION_COST, STEP_DISAMBIG_COST, STEP_RELAX_BASE_COST, STEP_POLICY_COST = 0.08, 0.09, 0.16, 0.10


# ==============================================================================
# 1. 状态空间形式化数据结构 (slots + 零 dict.get 构造 + O(1) 签名缓存)
# ==============================================================================
@dataclass(frozen=True, slots=True)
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
    return tuple((k, d[k][0], tuple(d[k][1]) if isinstance(d[k][1], list) else d[k][1]) for k in sorted(d))


def _freeze_dict_of_seqs(d: Dict[str, Sequence[Any]]) -> Tuple[Tuple[str, Tuple[Any, ...]], ...]:
    return tuple((k, tuple(sorted(set(d[k]), key=str))) for k in sorted(d) if d[k])


def _sort_tup(t: Tuple[Any, ...]) -> Tuple[Any, ...]:
    return t if len(t) <= 1 else tuple(sorted(t))


@dataclass(frozen=True, slots=True)
class SearchState:
    task_type: Literal["deduction", "relaxation", "aftersales"]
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
    facts: Tuple[Tuple[str, Any], ...] = ()
    fired_rules: Tuple[str, ...] = ()
    target_predicate: Optional[str] = None
    terminal_outcome: Optional[str] = None
    depth: int = 0
    g_cost: float = 0.0
    _sig: Optional[Tuple[Any, ...]] = field(default=None, init=False, repr=False, compare=False, hash=False)

    def _with_cost(self, depth: int, g_cost: float) -> "SearchState":
        return SearchState(
            self.task_type, self.pending_scenes, self.expanded_scenes, self.pending_mechanisms, self.applied_mechanisms,
            self.pending_ambiguous, self.resolved_ambiguous, self.candidate_sub_categories, self.sub_category,
            self.excluded_sub_categories, self.max_price, self.initial_max_price, self.constraints, self.initial_constraints,
            self.candidate_enum_sets, self.excluded_specs, self.required_soft_features, self.locked_keys,
            self.require_soft_strict, self.strict_null, self.selected_sku, self.facts, self.fired_rules,
            self.target_predicate, self.terminal_outcome, depth, g_cost,
        )

    def canonical_signature(self) -> Tuple[Any, ...]:
        sig = self._sig
        if sig is None:
            if self.task_type == "aftersales":
                f = self.facts
                sig = ("aftersales", f if len(f) <= 1 else tuple(sorted(f, key=lambda x: x[0])), self.terminal_outcome)
            else:
                sig = (
                    self.task_type, _sort_tup(self.pending_scenes), _sort_tup(self.expanded_scenes),
                    _sort_tup(self.pending_mechanisms), _sort_tup(self.applied_mechanisms),
                    _sort_tup(self.pending_ambiguous), _sort_tup(self.resolved_ambiguous),
                    _sort_tup(self.candidate_sub_categories), self.sub_category, _sort_tup(self.excluded_sub_categories),
                    round(float(self.max_price), 4) if self.max_price is not None else None,
                    self.constraints, self.candidate_enum_sets, self.excluded_specs,
                    _sort_tup(self.required_soft_features), self.selected_sku,
                )
            object.__setattr__(self, "_sig", sig)
        return sig

    def constraints_dict(self) -> Dict[str, Tuple[str, Any]]:
        return {k: (op, v) for k, op, v in self.constraints}

    def initial_constraints_dict(self) -> Dict[str, Tuple[str, Any]]:
        return {k: (op, v) for k, op, v in self.initial_constraints}

    def candidate_enum_dict(self) -> Dict[str, Tuple[Any, ...]]:
        return dict(self.candidate_enum_sets)

    def excluded_specs_dict(self) -> Dict[str, Tuple[Any, ...]]:
        return dict(self.excluded_specs)

    def facts_dict(self) -> Dict[str, Any]:
        return dict(self.facts)


@dataclass
class SearchProblem:
    problem_id: str
    task_type: Literal["deduction", "relaxation", "aftersales"]
    query: str
    initial_state: SearchState
    hop_complexity: int = 2
    goal_description: str = ""
    extra_context: Dict[str, Any] = field(default_factory=dict)


@dataclass
class HeuristicConfig:
    w_pending_reasoning: float = 1.00
    w_needs_relax: float = 1.00
    w_constraint_tightness: float = 1.00
    w_enum_rigidity: float = 1.00
    w_budget_tightness: float = 1.00
    w_policy_dist: float = 1.00
    heuristic_weight: float = 1.00

    def to_vector(self) -> List[float]:
        return [self.w_pending_reasoning, self.w_needs_relax, self.w_constraint_tightness, self.w_enum_rigidity, self.w_budget_tightness, self.w_policy_dist, self.heuristic_weight]

    @classmethod
    def from_vector(cls, vec: Sequence[float]) -> "HeuristicConfig":
        if len(vec) != 7:
            raise ValueError(f"Expected 7 heuristic parameters, got {len(vec)}")
        return cls(*(float(vec[i]) for i in range(6)), max(0.1, float(vec[6])))

    @classmethod
    def default_manual(cls) -> "HeuristicConfig":
        return cls()

    @classmethod
    def conservative_admissible(cls) -> "HeuristicConfig":
        return cls(0.20, 0.20, 0.20, 0.20, 0.20, 0.20, 1.00)


@dataclass(slots=True)
class SearchTreeNode:
    node_id: str
    parent_id: Optional[str]
    action_label: str
    description: str
    depth: int
    g_cost: float
    h_cost: float
    f_cost: float
    status: str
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
            "problem_id": self.problem_id, "kernel_name": self.kernel_name, "total_recorded_nodes": len(self.nodes), "winning_node_ids": self.winning_node_ids,
            "nodes": [{"node_id": n.node_id, "parent_id": n.parent_id, "action": n.action_label, "description": n.description, "depth": n.depth, "g": round(n.g_cost, 4), "h": round(n.h_cost, 4), "f": round(n.f_cost, 4), "status": n.status, "kg_triple": list(n.kg_triple) if n.kg_triple else None, "visits": n.visit_count, "q": round(n.q_value, 4)} for n in self.nodes],
        }

    def to_mermaid(self, max_nodes: int = 40) -> str:
        lines, win_set, sub = ["flowchart TD"], set(self.winning_node_ids), self.nodes[:max_nodes]
        for n in sub:
            act = (n.action_label or "ROOT").replace('"', "'")
            lines.append(f'    {n.node_id}["{n.node_id}: {act[:34] + ".." if len(act) > 36 else act}{" [WIN]" if n.node_id in win_set else f" [{n.status}]"}\\ng={n.g_cost:.2f}, h={n.h_cost:.2f}"]')
        lines.extend(f"    {n.parent_id} --> {n.node_id}" for n in sub if n.parent_id)
        sids = {n.node_id for n in sub}
        lines.extend(f"    style {w} fill:#d4f8d4,stroke:#2e7d32,stroke-width:2px" for w in self.winning_node_ids if w in sids)
        return "\n".join(lines)

    def render_ascii(self, max_lines: int = 35) -> str:
        ws = set(self.winning_node_ids)
        lines = [f"=== 搜索树白盒轨迹 [{self.kernel_name} | {self.problem_id}] ==="] + [f"{'  ' * min(n.depth, 6)}{'★' if n.node_id in ws else '·'} {n.node_id} (d={n.depth}, g={n.g_cost:.3f}, h={n.h_cost:.3f}, f={n.f_cost:.3f}) [{n.status}] {n.action_label} -- {n.description}" for n in self.nodes[:max_lines]]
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
        return {"kernel_name": self.kernel_name, "solved": self.solved, "expanded_nodes": self.expanded_nodes, "generated_nodes": self.generated_nodes, "duplicate_hits": self.duplicate_hits, "dead_ends": self.dead_ends, "guard_pruned": self.guard_pruned, "solution_steps": self.solution_steps, "total_cost": round(self.total_cost, 4), "redundant_path_ratio": round(self.redundant_path_ratio, 4), "latency_ms": round(self.latency_ms, 3)}


@dataclass
class SearchResult:
    problem_id: str
    task_type: str
    kernel_name: str
    solved: bool
    answer: Optional[str]
    path_actions: List[SearchAction]
    final_state: Optional[SearchState]
    metrics: SearchMetrics
    trace: SearchTreeTrace
    explanation: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"problem_id": self.problem_id, "task_type": self.task_type, "kernel_name": self.kernel_name, "solved": self.solved, "answer": self.answer, "metrics": self.metrics.to_dict(), "explanation": self.explanation, "path_steps": [{"action": a.short_label(), "description": a.description, "kg_triple": list(a.kg_triple) if a.kg_triple else None} for a in self.path_actions]}


BranchGuardFn = Callable[[SearchState, SearchAction, SearchProblem], Tuple[bool, str]]
NodeEvaluatorFn = Callable[[SearchState, SearchState, SearchAction, SearchProblem], Tuple[float, Dict[str, Any]]]


def _policy_act(rid: str, tgt: str, key: str, val: Any, term: bool, pri: int, tri: Tuple[str, str, str], desc: str) -> SearchAction:
    return SearchAction("FIRE_POLICY_RULE", tgt, (("rule_id", rid), ("derive_key", key), ("derive_val", val), ("terminal", term), ("priority", pri)), tri, desc)


# ==============================================================================
# 2. 预索引状态空间转移与启发式引擎 (KGSearchSpace)
# ==============================================================================
class KGSearchSpace:
    def __init__(self, kg: Optional[HuigouDomainKG] = None, arbitrator: Optional[HybridArbitrator] = None) -> None:
        self.kg, self.arbitrator = kg or get_domain_kg(), arbitrator or get_hybrid_arbitrator()
        self._rec_by_id: Dict[str, Tuple[str, Dict[str, Any], Optional[str], Optional[float], Dict[str, Any], str]] = {}
        self._recs_by_sub: Dict[str, List[Tuple[str, Dict[str, Any], Optional[str], Optional[float], Dict[str, Any], str]]] = {}
        self._all_recs: List[Tuple[str, Dict[str, Any], Optional[str], Optional[float], Dict[str, Any], str]] = []
        self._select_actions: Dict[str, SearchAction] = {}
        for sku in self.kg.catalog:
            sid, sc, fp = sku["sku_id"], sku.get("sub_category"), sku.get("final_price")
            p_val = float(fp) if is_pure_number(fp) else None
            blob = normalize_kg_text(sku.get("title", "") + " " + " ".join(str(x) for x in sku.get("highlights", ())))
            rec = (sid, sku, sc, p_val, sku.get("specs") or {}, blob)
            self._rec_by_id[sid] = rec
            self._recs_by_sub.setdefault(sc or "", []).append(rec)
            self._all_recs.append(rec)
            self._select_actions[sid] = SearchAction("SELECT_SKU", sid, (("sku_id", sid),), (f"sku:{sid}", "INSTANCE_OF", f"sub:{sc}"), f"选中满足当前全部约束的商品 [{sid}] ({sku.get('title', '')[:20]} · ¥{fp})")
        for recs in self._recs_by_sub.values():
            recs.sort(key=lambda r: r[0])
        self._all_recs.sort(key=lambda r: r[0])
        self._scene_actions: Dict[str, List[SearchAction]] = {}
        self._mech_actions: Dict[str, SearchAction] = {}
        self._choose_sub_actions: Dict[str, SearchAction] = {}
        self._spec_meta_cache: Dict[Tuple[Optional[str], str], Dict[str, Any]] = {}
        self._relax_cache: Dict[Tuple[str, str, str, Any], List[Tuple[Any, float]]] = {}
        self._norm_soft_cache: Dict[Tuple[str, ...], Tuple[str, ...]] = {}
        self._match_cache: Dict[Tuple[Any, ...], Tuple[str, ...]] = {}

    def _get_spec_meta(self, sub_cat: Optional[str], key: str) -> Dict[str, Any]:
        ck = (sub_cat, key)
        if (m := self._spec_meta_cache.get(ck)) is None:
            m = self.kg.get_spec_meta(sub_cat, key)
            self._spec_meta_cache[ck] = m
        return m

    def _get_relax_targets(self, sub_cat: str, key: str, op: str, val: Any) -> List[Tuple[Any, float]]:
        ck = (sub_cat, key, op, val)
        if (res := self._relax_cache.get(ck)) is None:
            res = self.kg.next_relaxation_targets(sub_cat, key, op, val)
            self._relax_cache[ck] = res
        return res

    def _norm_softs(self, feats: Tuple[str, ...]) -> Tuple[str, ...]:
        if (res := self._norm_soft_cache.get(feats)) is None:
            res = tuple(normalize_kg_text(f) for f in feats)
            self._norm_soft_cache[feats] = res
        return res

    @staticmethod
    def _rec_satisfies(rec: Tuple[str, Dict[str, Any], Optional[str], Optional[float], Dict[str, Any], str], st: SearchState, norm_softs: Tuple[str, ...], check_sub: bool = False) -> bool:
        _, _, sc, p_val, specs, blob = rec
        if check_sub and (sc in st.excluded_sub_categories or (st.sub_category and sc != st.sub_category) or (not st.sub_category and st.candidate_sub_categories and sc not in st.candidate_sub_categories)):
            return False
        if st.max_price is not None and (p_val is None or p_val > st.max_price + 1e-9):
            return False
        for ek, evs in st.excluded_specs:
            if specs.get(ek) in evs:
                return False
        for ek, allowed in st.candidate_enum_sets:
            if allowed and specs.get(ek) not in allowed:
                return False
        snull = st.strict_null
        for k, op, tgt in st.constraints:
            act = specs.get(k)
            if act is None:
                if snull:
                    return False
                continue
            ta, tt = type(act), type(tgt)
            if (ta is int or ta is float) and (tt is int or tt is float):
                ok = (act <= tgt + 1e-9) if op == "<=" else (act >= tgt - 1e-9) if op == ">=" else (act > tgt + 1e-9) if op == ">" else (act < tgt - 1e-9) if op == "<" else (abs(act - tgt) <= 1e-9) if op == "==" else (abs(act - tgt) > 1e-9) if op == "!=" else compare_spec_value(act, op, tgt)
                if not ok:
                    return False
            elif op == "==":
                if act != tgt:
                    return False
            elif op == "!=":
                if act == tgt:
                    return False
            elif not compare_spec_value(act, op, tgt):
                return False
        for nf in norm_softs:
            if nf not in blob:
                return False
        return True

    def _matching_sku_ids(self, st: SearchState, fallback_all: bool = False) -> Tuple[str, ...]:
        mk = (st.sub_category, st.candidate_sub_categories, st.excluded_sub_categories, st.max_price, st.constraints, st.candidate_enum_sets, st.excluded_specs, st.required_soft_features if st.require_soft_strict else (), st.strict_null, fallback_all)
        if (cached := self._match_cache.get(mk)) is not None:
            return cached
        need_sub = False
        if st.sub_category:
            pool = [] if st.sub_category in st.excluded_sub_categories else self._recs_by_sub.get(st.sub_category, [])
        elif st.candidate_sub_categories:
            ex = st.excluded_sub_categories
            if len(st.candidate_sub_categories) == 1:
                sc = st.candidate_sub_categories[0]
                pool = [] if sc in ex else self._recs_by_sub.get(sc, [])
            else:
                pool = sorted((r for sc in st.candidate_sub_categories if sc not in ex for r in self._recs_by_sub.get(sc, ())), key=lambda r: r[0])
        else:
            pool, need_sub = (self._all_recs, True) if fallback_all else ([], False)
        ns = self._norm_softs(st.required_soft_features) if (st.require_soft_strict and st.required_soft_features) else ()
        res = tuple(r[0] for r in pool if self._rec_satisfies(r, st, ns, check_sub=need_sub))
        if len(self._match_cache) >= 8192:
            self._match_cache.clear()
        self._match_cache[mk] = res
        return res

    def is_goal(self, st: SearchState, problem: SearchProblem) -> bool:
        if st.task_type == "aftersales":
            if st.terminal_outcome is None:
                return False
            tp, facts = st.target_predicate or "return_eligibility", st.facts_dict()
            if tp == "price_guarantee_eligibility":
                return "price_guarantee_eligibility" in facts
            if tp == "aftersales_bundle":
                rv = facts.get("return_eligibility", "")
                return "aftersales_bundle" in facts or rv.startswith("REJECT_") or rv in ("SPECIAL_APPROVED", "DISPUTE_MEDIATED_CARE", "ELIGIBLE_7D_STANDARD")
            return "return_eligibility" in facts
        if not st.selected_sku or st.pending_scenes or st.pending_mechanisms or st.pending_ambiguous:
            return False
        if (rec := self._rec_by_id.get(st.selected_sku)) is None:
            return False
        return self._rec_satisfies(rec, st, self._norm_softs(st.required_soft_features) if (st.require_soft_strict and st.required_soft_features) else (), check_sub=True)

    def get_legal_actions(self, state: SearchState, problem: SearchProblem) -> List[SearchAction]:
        if self.is_goal(state, problem):
            return []
        return self._get_aftersales_actions(state, problem) if state.task_type == "aftersales" else self._get_shopping_actions(state, problem)

    def _get_shopping_actions(self, st: SearchState, problem: SearchProblem) -> List[SearchAction]:
        acts: List[SearchAction] = []
        for sid in st.pending_scenes:
            if (c := self._scene_actions.get(sid)) is None:
                c = [SearchAction("EXPAND_SCENE", e.tail, (("scene_id", sid), ("mech_id", e.tail)), e.as_tuple(), f"场景[{sid}]触发物理/领域机理[{self.kg.nodes[e.tail].label if e.tail in self.kg.nodes else e.tail}]") for e in self.kg.neighbors(sid, "REQUIRES_MECHANISM")]
                self._scene_actions[sid] = c
            acts.extend(c)
        for mid in st.pending_mechanisms:
            if (a := self._mech_actions.get(mid)) is None:
                mn = self.kg.nodes.get(mid)
                a = SearchAction("APPLY_MECHANISM", mid, (("mech_id", mid),), (mid, "IMPLIES_CONSTRAINT", f"constraints_of:{mid}"), f"应用机理[{mn.label if mn else mid}]派生品类与规格约束")
                self._mech_actions[mid] = a
            acts.append(a)
        if st.pending_scenes or st.pending_mechanisms:
            return acts
        if st.pending_ambiguous:
            term = st.pending_ambiguous[0]
            am = self.kg.spec_registry.get("ambiguous_terms", {}).get(term, {})
            scope = am.get("scope", "")
            return [SearchAction("RESOLVE_AMBIGUOUS", f"{term}->{c}", (("term", term), ("candidate", c), ("scope", scope)), (f"ambig:{term}", "DISAMBIGUATES_TO", str(c)), f"歧义词[{term}]试探消解候选 [{c}]") for c in am.get("candidates", ())]
        if st.sub_category is None and len(st.candidate_sub_categories) > 1:
            for sc in st.candidate_sub_categories:
                if sc not in st.excluded_sub_categories:
                    if (ca := self._choose_sub_actions.get(sc)) is None:
                        ca = SearchAction("CHOOSE_SUBCATEGORY", sc, (("sub_category", sc),), ("candidate_pool", "SWITCH_SUBCATEGORY", f"sub:{sc}"), f"锁定多候选子类目之一 [{sc}] 进行精密检索与松弛")
                        self._choose_sub_actions[sc] = ca
                    acts.append(ca)
            if acts:
                return acts

        mids = self._matching_sku_ids(st)
        acts.extend(self._select_actions[sid] for sid in mids)
        tsub = st.sub_category or (st.candidate_sub_categories[0] if len(st.candidate_sub_categories) == 1 else None)
        if tsub and (not mids or problem.task_type == "relaxation"):
            locked = set(st.locked_keys)
            if st.max_price is not None and "final_price" not in locked:
                for np_, dc in self._get_relax_targets(tsub, "final_price", "<=", st.max_price):
                    acts.append(SearchAction("RELAX_CONSTRAINT", f"final_price:{st.max_price}->{np_}", (("key", "final_price"), ("op", "<="), ("old_val", st.max_price), ("new_val", np_), ("delta_cost", dc)), (f"price:{tsub}:{st.max_price}", "RELAXES_TO", f"price:{tsub}:{np_}"), f"沿价格阶梯松弛预算: ¥{st.max_price} -> ¥{np_} (归一化增量={dc:.3f})"))
            for k, op, cv in st.constraints:
                if k not in locked:
                    for nv, dc in self._get_relax_targets(tsub, k, op, cv):
                        acts.append(SearchAction("RELAX_CONSTRAINT", f"{k}:{cv}->{nv}", (("key", k), ("op", op), ("old_val", cv), ("new_val", nv), ("delta_cost", dc)), (f"val:{tsub}:{k}:{cv}", "RELAXES_TO", f"val:{tsub}:{k}:{nv}"), f"沿规格阶梯松弛[{k}]: {op} {cv} -> {nv} (归一化增量={dc:.3f})"))
            for ek, evals in st.candidate_enum_sets:
                if ek not in locked:
                    acts.append(SearchAction("RELAX_CONSTRAINT", f"{ek}:ENUM_SET->ANY", (("key", f"enum_set:{ek}"), ("op", "drop"), ("old_val", evals), ("new_val", "ANY"), ("delta_cost", 0.75)), (f"dim:{tsub}:{ek}", "RELAXES_TO", f"enum:{tsub}:{ek}:ANY"), f"放宽候选枚举集合[{ek}]约束为不限"))
        return acts

    def _get_aftersales_actions(self, st: SearchState, problem: SearchProblem) -> List[SearchAction]:
        f, fired, acts = st.facts_dict(), set(st.fired_rules), []
        tp = st.target_predicate or "return_eligibility"
        el, status, opened = float(f.get("elapsed_hours", 0.0)), str(f.get("order_status", "delivered")), bool(f.get("is_opened", False))
        issue, risk = str(f.get("issue_type", "normal_return")), str(f.get("buyer_risk_level", "NORMAL"))
        has_pg, has_fi, pd = bool(f.get("has_price_guarantee", True)), bool(f.get("has_freight_insurance", True)), float(f.get("price_diff", 0.0))
        pg_p = 80 if tp == "price_guarantee_eligibility" else 30

        if "RULE_FRAUD_GATE" not in fired and risk == "HIGH_FRAUD_RISK":
            acts.append(_policy_act("RULE_FRAUD_GATE", "RULE_FRAUD_GATE", "return_eligibility", "REJECT_FRAUD_LOCK", True, 100, ("det_rule:R_VETO_COUNTERFEIT", "DERIVES_OUTCOME", "fact:return_eligibility=REJECT_FRAUD_LOCK"), "命中恶意欺诈黑名单一票否决门禁，直接终止并返回 REJECT_FRAUD_LOCK"))
        if "RULE_RECEIPT_CHECK" not in fired:
            if status == "delivered":
                acts.append(_policy_act("RULE_RECEIPT_CHECK", "RULE_RECEIPT_CHECK", "fact_order_delivered", True, False, 95, ("cond:order_status==delivered", "TRIGGERS_RULE", "det_rule:RULE-AFTER-001"), "核验订单签收状态 order_status=='delivered' 成立，派生已签收前置事实"))
            elif tp != "price_guarantee_eligibility":
                acts.append(_policy_act("RULE_RECEIPT_CHECK", "RULE_VETO_NOT_SIGNED", "return_eligibility", "REJECT_NOT_SIGNED", True, 95, ("det_rule:R_VETO_NOT_SIGNED", "DERIVES_OUTCOME", "fact:return_eligibility=REJECT_NOT_SIGNED"), f"订单物流状态为 '{status}' 未签收，触发一票否决 REJECT_NOT_SIGNED"))
        if "RULE_30D_GATE" not in fired and el > 720.0 and tp != "price_guarantee_eligibility":
            acts.append(_policy_act("RULE_30D_GATE", "RULE_30D_GATE", "return_eligibility", "REJECT_EXCEED_30D", True, 90, ("det_rule:R_VETO_EXCEED_30D", "DERIVES_OUTCOME", "fact:return_eligibility=REJECT_EXCEED_30D"), f"签收超 {el:.1f}h (>720h / 30天)，触发超时硬驳回 REJECT_EXCEED_30D"))
        if f.get("fact_order_delivered") is True:
            if "RULE_RETURN_WINDOW" not in fired:
                if 0.0 <= el <= 168.0:
                    acts.append(_policy_act("RULE_RETURN_WINDOW", "RULE_WITHIN_168H", "fact_within_168h", True, False, 75, ("cond:elapsed<=168h", "DERIVES_FACT", "fact:within_168h=True"), f"核验签收时长 {el:.1f}h <= 168h (含边界)，满足 7 天时间窗口"))
                elif 168.0 < el <= 240.0:
                    acts.append(_policy_act("RULE_RETURN_WINDOW", "RULE_MARGINAL_OVERDUE", "fact_marginal_overdue", True, False, 60, ("det_rule:R_DISPUTE_MARGINAL_OVERDUE", "DERIVES_FACT", "fact:marginal_overdue=True"), f"签收时长 {el:.1f}h 落入微超期灰色区间 (168h~240h)，派生微超期争议事实"))
                elif el > 240.0:
                    acts.append(_policy_act("RULE_RETURN_WINDOW", "RULE_EXCEED_240H", "fact_exceed_240h", True, False, 65, ("det_rule:R_EXCEED_168H_UNOPENED", "DERIVES_FACT", "fact:exceed_240h=True"), f"签收时长 {el:.1f}h > 240h，远超 7 天无理由窗口"))
            if "RULE_CONDITION_CHECK" not in fired:
                if not opened:
                    acts.append(_policy_act("RULE_CONDITION_CHECK", "RULE_CHECK_UNOPENED", "fact_item_unopened", True, False, 72, ("cond:is_opened==False", "DERIVES_FACT", "fact:item_unopened=True"), "核验商品未拆封完好 (is_opened=False)"))
                elif issue in ("quality_defect", "performance_failure", "damaged_on_arrival"):
                    acts.append(_policy_act("RULE_CONDITION_CHECK", "RULE_OPENED_DEFECT_CLAIM", "fact_opened_defect", True, False, 70, ("det_rule:R_DISPUTE_OPENED_DEFECT", "DERIVES_FACT", "fact:opened_defect=True"), f"商品已拆封但用户主张质量/性能故障 ({issue})，派生质量争议事实"))
                else:
                    acts.append(_policy_act("RULE_CONDITION_CHECK", "RULE_OPENED_NO_DEFECT", "fact_opened_no_defect", True, False, 68, ("cond:is_opened==True", "DERIVES_FACT", "fact:opened_no_defect=True"), "商品已拆封且无明确质检故障申诉"))
        if f.get("fact_within_168h") is True and f.get("fact_item_unopened") is True and "RULE_AFTER_001_PASS" not in fired:
            acts.append(_policy_act("RULE_AFTER_001_PASS", "RULE_AFTER_001_PASS", "return_eligibility", "ELIGIBLE_7D_STANDARD", tp != "aftersales_bundle", 85, ("det_rule:R_STANDARD_PASS_7D", "DERIVES_OUTCOME", "fact:return_eligibility=ELIGIBLE_7D_STANDARD"), "满足 RULE-AFTER-001 全部前件，派生 7 天无理由退货资格 ELIGIBLE_7D_STANDARD"))
        if f.get("return_eligibility") == "ELIGIBLE_7D_STANDARD" and has_fi and "RULE_SHIP_001_BUNDLE" not in fired:
            acts.append(_policy_act("RULE_SHIP_001_BUNDLE", "RULE_SHIP_001_BUNDLE", "aftersales_bundle", "ELIGIBLE_7D_WITH_FREE_SHIPPING", True, 88, ("fact:return_eligibility=ELIGIBLE_7D_STANDARD", "ENABLES_SERVICE", "fact:aftersales_bundle=ELIGIBLE_7D_WITH_FREE_SHIPPING"), "满足 RULE-SHIP-001 前置依赖与运费险持有，推导退货+免首重极速退款套餐"))
        if f.get("fact_exceed_240h") is True and f.get("fact_opened_defect") is not True and "RULE_REJECT_EXPIRED" not in fired and (not opened or issue in ("expired_opened_return", "normal_return")):
            acts.append(_policy_act("RULE_REJECT_EXPIRED", "RULE_REJECT_EXPIRED", "return_eligibility", "REJECT_WINDOW_EXPIRED", True, 62, ("det_rule:R_EXCEED_168H_UNOPENED", "DERIVES_OUTCOME", "fact:return_eligibility=REJECT_WINDOW_EXPIRED"), "签收超 240h 且无故障举证，硬性驳回 REJECT_WINDOW_EXPIRED"))
        if f.get("fact_within_168h") is True and f.get("fact_opened_no_defect") is True and "RULE_REJECT_OPENED" not in fired:
            acts.append(_policy_act("RULE_REJECT_OPENED", "RULE_REJECT_OPENED", "return_eligibility", "REJECT_OPENED_NOT_ALLOWED", True, 62, ("rule:RULE-AFTER-001", "DERIVES_OUTCOME", "fact:return_eligibility=REJECT_OPENED_NOT_ALLOWED"), "虽在 168h 内但已拆封且非质量问题，依据 RULE-AFTER-001 驳回无理由退货"))
        if (f.get("fact_marginal_overdue") is True or f.get("fact_opened_defect") is True) and "RULE_DISPUTE_GATE" not in fired and el <= 720.0:
            acts.append(_policy_act("RULE_DISPUTE_GATE", "RULE_DISPUTE_GATE", "dispute_status", "UNCERTAIN_DISPUTE", False, 55, ("det_rule:R_TRIGGER_UNCERTAIN_ARBITRATION", "DERIVES_FACT", "fact:return_eligibility=UNCERTAIN_DISPUTE"), "命中灰色争议复合前件，转入 D-S Murphy 融合 + Mamdani 模糊仲裁分支"))
        if f.get("dispute_status") == "UNCERTAIN_DISPUTE" and "RULE_HYBRID_EVAL" not in fired:
            acts.append(SearchAction("EVALUATE_DISPUTE_EVIDENCE", "HYBRID_ARBITRATOR", (("rule_id", "RULE_HYBRID_EVAL"), ("priority", 58)), ("fact:return_eligibility=UNCERTAIN_DISPUTE", "HYBRID_ARBITRATES_TO", "outcome:HYBRID"), "调用双轨神经-符号仲裁器融合买家信誉/物流传感/质检证据给出终审裁决"))
        if "RULE_PRICE_ANCHOR" not in fired and has_pg:
            anc = "signed_at" if status == "delivered" else "paid_at"
            acts.append(_policy_act("RULE_PRICE_ANCHOR", "RULE_PRICE_ANCHOR", "fact_price_anchor", anc, False, pg_p, ("rule:RULE-PRICE-001", "DERIVES_FACT", f"anchor:{anc}"), f"确认商品具备 15 天价保标识，确定计价起算锚点={anc}"))
        if f.get("fact_price_anchor") is not None and "RULE_PRICE_WINDOW" not in fired:
            p2 = pg_p + 2 if pg_p == 80 else 30
            if 0.0 <= el <= 360.0:
                acts.append(_policy_act("RULE_PRICE_WINDOW", "RULE_PRICE_WITHIN_360H", "fact_within_360h", True, False, p2, ("cond:elapsed<=360h", "DERIVES_FACT", "fact:within_360h=True"), f"价保时间窗核验通过: {el:.1f}h <= 360.0h (15天含边界)"))
            else:
                acts.append(_policy_act("RULE_PRICE_WINDOW", "RULE_PRICE_EXPIRED", "price_guarantee_eligibility", "REJECT_PRICE_WINDOW_EXPIRED", True, p2, ("rule:RULE-PRICE-001", "DERIVES_OUTCOME", "fact:price_window=EXPIRED"), f"距锚点已过 {el:.1f}h (>360h)，超出 15 天保价窗口"))
        if f.get("fact_within_360h") is True and "RULE_PRICE_DIFF_CALC" not in fired:
            p4 = pg_p + 4 if pg_p == 80 else 30
            if pd > 0.0:
                acts.append(_policy_act("RULE_PRICE_DIFF_CALC", "RULE_PRICE_DROP_ELIGIBLE", "price_guarantee_eligibility", "REFUND_PRICE_DIFF", True, p4, ("det_rule:R_PRICE_DROP_ELIGIBLE", "DERIVES_OUTCOME", "fact:price_guarantee_eligibility=REFUND_PRICE_DIFF"), f"存在正向降价差额 ¥{pd:.1f}，判定保价退差通过 REFUND_PRICE_DIFF"))
            else:
                acts.append(_policy_act("RULE_PRICE_DIFF_CALC", "RULE_NO_PRICE_DROP", "price_guarantee_eligibility", "NO_PRICE_DROP", True, p4, ("det_rule:R_NO_PRICE_DROP", "DERIVES_OUTCOME", "fact:price_guarantee_eligibility=NO_PRICE_DROP"), "当前到手价未低于实付价 (price_diff <= 0)，判定 NO_PRICE_DROP"))
        acts.sort(key=lambda a: a.short_label())
        return acts

    def apply_action(self, st: SearchState, act: SearchAction, problem: SearchProblem) -> Tuple[SearchState, float]:
        p, at = act.param_dict(), act.action_type
        d1 = st.depth + 1
        if at == "EXPAND_SCENE":
            sid, mid = p["scene_id"], p["mech_id"]
            nm = st.pending_mechanisms + ((mid,) if mid not in st.pending_mechanisms and mid not in st.applied_mechanisms else ())
            return SearchState(st.task_type, tuple(s for s in st.pending_scenes if s != sid), st.expanded_scenes + (sid,), nm, st.applied_mechanisms, st.pending_ambiguous, st.resolved_ambiguous, st.candidate_sub_categories, st.sub_category, st.excluded_sub_categories, st.max_price, st.initial_max_price, st.constraints, st.initial_constraints, st.candidate_enum_sets, st.excluded_specs, st.required_soft_features, st.locked_keys, st.require_soft_strict, st.strict_null, st.selected_sku, st.facts, st.fired_rules, st.target_predicate, st.terminal_outcome, d1, st.g_cost + STEP_DEDUCTION_COST), STEP_DEDUCTION_COST

        if at == "APPLY_MECHANISM":
            mid = p["mech_id"]
            mech = self.kg.mechanism_axioms.get(mid, {})
            ex_subs = set(st.excluded_sub_categories) | set(mech.get("excluded_sub_categories", ()))
            imp, cur = [s for s in mech.get("implies_sub_categories", ()) if s not in ex_subs], [s for s in st.candidate_sub_categories if s not in ex_subs]
            merged = ([s for s in cur if s in imp] or imp) if imp else cur
            nsub = None if st.sub_category in ex_subs else st.sub_category
            if nsub is None and len(merged) == 1:
                nsub = merged[0]
            cd, icd = st.constraints_dict(), st.initial_constraints_dict()
            for c in mech.get("implies_constraints", ()):
                ck, cop, cv = c["key"], c["op"], c["value"]
                if ck not in cd:
                    cd[ck] = (cop, cv)
                else:
                    oo, ov = cd[ck]
                    if oo == cop == ">=" and is_pure_number(ov) and is_pure_number(cv):
                        cd[ck] = (cop, max(float(ov), float(cv)))
                    elif oo == cop == "<=" and is_pure_number(ov) and is_pure_number(cv):
                        cd[ck] = (cop, min(float(ov), float(cv)))
                icd.setdefault(ck, cd[ck])
            ced = {k: list(v) for k, v in st.candidate_enum_sets}
            for ek, ev in (mech.get("implies_enum_sets") or {}).items():
                ced[ek] = ([x for x in ced[ek] if x in ev] or list(ev)) if ek in ced else list(ev)
            exd = {k: list(v) for k, v in st.excluded_specs}
            for ek, xv in (mech.get("excluded_enums") or {}).items():
                exd[ek] = sorted(set(exd.get(ek, ())) | set(xv), key=str)
            softs = list(st.required_soft_features)
            for sf in mech.get("requires_soft_features", ()):
                if sf not in softs:
                    softs.append(sf)
            return SearchState(st.task_type, st.pending_scenes, st.expanded_scenes, tuple(m for m in st.pending_mechanisms if m != mid), st.applied_mechanisms + (mid,), st.pending_ambiguous, st.resolved_ambiguous, tuple(merged), nsub, tuple(sorted(ex_subs)), st.max_price, st.initial_max_price, _freeze_constraints(cd), _freeze_constraints(icd), _freeze_dict_of_seqs(ced), _freeze_dict_of_seqs(exd), tuple(softs), st.locked_keys, st.require_soft_strict, st.strict_null, st.selected_sku, st.facts, st.fired_rules, st.target_predicate, st.terminal_outcome, d1, st.g_cost + STEP_DEDUCTION_COST), STEP_DEDUCTION_COST

        if at == "RESOLVE_AMBIGUOUS":
            term, cand, scope = p["term"], p["candidate"], p["scope"]
            cd, icd, nsub, ncands = st.constraints_dict(), st.initial_constraints_dict(), st.sub_category, st.candidate_sub_categories
            if scope == "sub_category":
                nsub, ncands = str(cand), (str(cand),)
            elif "." in scope:
                sk = scope.split(".", 1)[1]
                cd[sk] = ("==", cand)
                icd.setdefault(sk, ("==", cand))
            return SearchState(st.task_type, st.pending_scenes, st.expanded_scenes, st.pending_mechanisms, st.applied_mechanisms, tuple(t for t in st.pending_ambiguous if t != term), st.resolved_ambiguous + ((term, str(cand)),), ncands, nsub, st.excluded_sub_categories, st.max_price, st.initial_max_price, _freeze_constraints(cd), _freeze_constraints(icd), st.candidate_enum_sets, st.excluded_specs, st.required_soft_features, st.locked_keys, st.require_soft_strict, st.strict_null, st.selected_sku, st.facts, st.fired_rules, st.target_predicate, st.terminal_outcome, d1, st.g_cost + STEP_DISAMBIG_COST), STEP_DISAMBIG_COST

        if at == "CHOOSE_SUBCATEGORY":
            return SearchState(st.task_type, st.pending_scenes, st.expanded_scenes, st.pending_mechanisms, st.applied_mechanisms, st.pending_ambiguous, st.resolved_ambiguous, st.candidate_sub_categories, p["sub_category"], st.excluded_sub_categories, st.max_price, st.initial_max_price, st.constraints, st.initial_constraints, st.candidate_enum_sets, st.excluded_specs, st.required_soft_features, st.locked_keys, st.require_soft_strict, st.strict_null, st.selected_sku, st.facts, st.fired_rules, st.target_predicate, st.terminal_outcome, d1, st.g_cost + STEP_DEDUCTION_COST), STEP_DEDUCTION_COST

        if at == "RELAX_CONSTRAINT":
            key, nv, sc = p["key"], p["new_val"], STEP_RELAX_BASE_COST + float(p.get("delta_cost", 0.3))
            mp, cd, ced = st.max_price, st.constraints_dict(), {k: list(v) for k, v in st.candidate_enum_sets}
            if key == "final_price":
                mp = float(nv)
            elif key.startswith("enum_set:"):
                ced.pop(key.split(":", 1)[1], None)
            elif nv == "ANY":
                cd.pop(key, None)
            else:
                cd[key] = (p["op"], nv)
            return SearchState(st.task_type, st.pending_scenes, st.expanded_scenes, st.pending_mechanisms, st.applied_mechanisms, st.pending_ambiguous, st.resolved_ambiguous, st.candidate_sub_categories, st.sub_category, st.excluded_sub_categories, mp, st.initial_max_price, _freeze_constraints(cd), st.initial_constraints, _freeze_dict_of_seqs(ced), st.excluded_specs, st.required_soft_features, st.locked_keys, st.require_soft_strict, st.strict_null, st.selected_sku, st.facts, st.fired_rules, st.target_predicate, st.terminal_outcome, d1, st.g_cost + sc), sc

        if at == "SELECT_SKU":
            sid = p["sku_id"]
            _, sku, sc_cat, fp, specs, blob = self._rec_by_id[sid]
            ic = st.initial_constraints_dict()
            nd = self.kg.compute_sku_total_deficit(sku, ic, st.initial_max_price)
            ms = sum(1 for nf in self._norm_softs(st.required_soft_features) if nf not in blob) if st.required_soft_features else 0
            nc = sum(1 for k in ic if specs.get(k) is None)
            p_min, p_max = self.kg.sub_price_bounds.get(sc_cat or "", (0.0, 500.0))
            cost = 0.05 + 0.08 * ms + 0.12 * nc + 0.02 * max(0.0, (fp or 0.0) - p_min) / max(p_max - p_min, 50.0) + 0.15 * nd
            return SearchState(st.task_type, st.pending_scenes, st.expanded_scenes, st.pending_mechanisms, st.applied_mechanisms, st.pending_ambiguous, st.resolved_ambiguous, st.candidate_sub_categories, sc_cat, st.excluded_sub_categories, st.max_price, st.initial_max_price, st.constraints, st.initial_constraints, st.candidate_enum_sets, st.excluded_specs, st.required_soft_features, st.locked_keys, st.require_soft_strict, st.strict_null, sid, st.facts, st.fired_rules, st.target_predicate, st.terminal_outcome, d1, st.g_cost + cost), cost

        if at == "FIRE_POLICY_RULE":
            fd, tp, rid = st.facts_dict(), st.target_predicate or "return_eligibility", p["rule_id"]
            fd[p["derive_key"]] = p["derive_val"]
            irrel = (tp == "price_guarantee_eligibility" and rid.startswith(("RULE_RETURN", "RULE_CONDITION", "RULE_AFTER", "RULE_SHIP"))) or (tp in ("return_eligibility", "aftersales_bundle") and rid.startswith("RULE_PRICE"))
            cost = STEP_POLICY_COST + (0.25 if irrel else 0.0)
            return SearchState(st.task_type, st.pending_scenes, st.expanded_scenes, st.pending_mechanisms, st.applied_mechanisms, st.pending_ambiguous, st.resolved_ambiguous, st.candidate_sub_categories, st.sub_category, st.excluded_sub_categories, st.max_price, st.initial_max_price, st.constraints, st.initial_constraints, st.candidate_enum_sets, st.excluded_specs, st.required_soft_features, st.locked_keys, st.require_soft_strict, st.strict_null, st.selected_sku, tuple(sorted(fd.items(), key=lambda x: x[0])), st.fired_rules + (rid,), st.target_predicate, str(p["derive_val"]) if p.get("terminal") else st.terminal_outcome, d1, st.g_cost + cost), cost

        if at == "EVALUATE_DISPUTE_EVIDENCE":
            fd = st.facts_dict()
            arb = self.arbitrator.arbitrate(fd)
            fd["return_eligibility"], fd["hybrid_compensation"], fd["ds_conflict_k"] = arb.decision_code, arb.compensation_amount, arb.ds_conflict_k
            return SearchState(st.task_type, st.pending_scenes, st.expanded_scenes, st.pending_mechanisms, st.applied_mechanisms, st.pending_ambiguous, st.resolved_ambiguous, st.candidate_sub_categories, st.sub_category, st.excluded_sub_categories, st.max_price, st.initial_max_price, st.constraints, st.initial_constraints, st.candidate_enum_sets, st.excluded_specs, st.required_soft_features, st.locked_keys, st.require_soft_strict, st.strict_null, st.selected_sku, tuple(sorted(fd.items(), key=lambda x: x[0])), st.fired_rules + (p["rule_id"],), st.target_predicate, arb.decision_code, d1, st.g_cost + STEP_POLICY_COST), STEP_POLICY_COST

        raise ValueError(f"Unknown action type: {at!r}")

    def compute_heuristic_features(self, st: SearchState, problem: SearchProblem) -> Dict[str, float]:
        zero = {"f_pending_reasoning": 0.0, "f_needs_relax": 0.0, "f_constraint_tightness": 0.0, "f_enum_rigidity": 0.0, "f_budget_tightness": 0.0, "f_policy_dist": 0.0}
        if self.is_goal(st, problem):
            return zero
        if st.task_type == "aftersales":
            f, tp, rem = st.facts_dict(), st.target_predicate or "return_eligibility", 1.0
            if tp == "price_guarantee_eligibility":
                rem += 2.0 if f.get("fact_price_anchor") is None else (1.0 if f.get("fact_within_360h") is None else 0.0)
            elif str(f.get("order_status", "delivered")) == "delivered" and f.get("buyer_risk_level") != "HIGH_FRAUD_RISK":
                rem += 2.5 if f.get("fact_order_delivered") is not True else (1.5 if (f.get("fact_within_168h") is None and f.get("fact_marginal_overdue") is None and f.get("fact_exceed_240h") is None) else 0.0)
                if f.get("fact_item_unopened") is None and f.get("fact_opened_defect") is None and f.get("fact_opened_no_defect") is None:
                    rem += 1.0
                if tp == "aftersales_bundle" and f.get("return_eligibility") != "ELIGIBLE_7D_STANDARD":
                    rem += 1.0
                if f.get("dispute_status") == "UNCERTAIN_DISPUTE":
                    rem = 1.0
            zero["f_policy_dist"] = rem
            return zero

        n_pend = float(len(st.pending_scenes) * 2 + len(st.pending_mechanisms) + len(st.pending_ambiguous))
        has_match = bool(self._matching_sku_ids(st, fallback_all=True))
        if has_match and n_pend == 0:
            return zero
        sub_sc = st.sub_category or (st.candidate_sub_categories[0] if len(st.candidate_sub_categories) == 1 else None)
        tight, erigid = 0.0, 0.6 * len(st.candidate_enum_sets)
        for k, op, val in st.constraints:
            meta = self._get_spec_meta(sub_sc, k)
            if meta.get("type") == "number" and is_pure_number(val):
                lo, hi = meta.get("range", (0, 1))
                span = max(float(hi) - float(lo), 1e-9)
                if op in (">=", ">"):
                    tight += max(0.0, min(1.5, (float(val) - float(lo)) / span))
                elif op in ("<=", "<"):
                    tight += max(0.0, min(1.5, (float(hi) - float(val)) / span))
            elif meta.get("type") == "enum":
                erigid += 1.0
        btight = max(0.0, min(1.5, (self.kg.sub_price_bounds.get(sub_sc, (0.0, 500.0))[1] - float(st.max_price)) / max(self.kg.sub_price_bounds.get(sub_sc, (0.0, 500.0))[1] - self.kg.sub_price_bounds.get(sub_sc, (0.0, 500.0))[0], 50.0))) if (st.max_price is not None and sub_sc) else 0.0
        return {"f_pending_reasoning": n_pend, "f_needs_relax": 0.0 if (has_match and n_pend == 0) else 1.0, "f_constraint_tightness": round(tight, 6), "f_enum_rigidity": round(erigid, 6), "f_budget_tightness": round(btight, 6), "f_policy_dist": 0.0}

    def compute_heuristic(self, st: SearchState, problem: SearchProblem, cfg: HeuristicConfig) -> float:
        f = self.compute_heuristic_features(st, problem)
        return round(max(0.0, cfg.w_pending_reasoning * f["f_pending_reasoning"] + cfg.w_needs_relax * f["f_needs_relax"] + cfg.w_constraint_tightness * f["f_constraint_tightness"] + cfg.w_enum_rigidity * f["f_enum_rigidity"] + cfg.w_budget_tightness * f["f_budget_tightness"] + cfg.w_policy_dist * f["f_policy_dist"]), 6)


def _extract_answer(st: Optional[SearchState], problem: SearchProblem) -> Optional[str]:
    return None if st is None else (st.terminal_outcome if st.task_type == "aftersales" else st.selected_sku)


def _build_explanation(acts: Sequence[SearchAction], ans: Optional[str]) -> str:
    if not acts:
        return f"结论: {ans}" if ans else "未求得合法解"
    return " -> ".join([f"[{i + 1}] {a.description}" for i, a in enumerate(acts)] + ([f"=> 最终推理输出: {ans}"] if ans else []))


# ==============================================================================
# 3. 统一搜索基类与三大独立可切换搜索内核 (BFS / A* / MCTS)
# ==============================================================================
class BaseKGSearchKernel:
    kernel_name: str = "BASE"

    def __init__(self, space: Optional[KGSearchSpace] = None, max_expansions: int = 1500) -> None:
        self.space, self.max_expansions = space or KGSearchSpace(), max_expansions

    def solve(self, problem: SearchProblem) -> SearchResult:
        raise NotImplementedError

    def _init_trace(self, problem: SearchProblem, h0: float = 0.0, f0: float = 0.0) -> Tuple[SearchTreeTrace, Dict[str, SearchTreeNode]]:
        tr, rn = SearchTreeTrace(problem.problem_id, self.kernel_name), SearchTreeNode("N0", None, "INIT", "初始问题状态", 0, 0.0, h0, f0, "root")
        tr.nodes.append(rn)
        return tr, {"N0": rn}

    @staticmethod
    def _rec_trace(tr: SearchTreeTrace, nmap: Dict[str, SearchTreeNode], nid: str, pid: str, act: SearchAction, d: int, g: float, h: float, f: float, st: str, desc: Optional[str] = None) -> None:
        if len(tr.nodes) < 120:
            nd = SearchTreeNode(nid, pid, act.short_label(), desc if desc is not None else act.description, d, g, h, f, st, act.kg_triple)
            tr.nodes.append(nd)
            nmap[nid] = nd

    def _make_result(self, problem: SearchProblem, t0_ns: int, solved: bool, st: Optional[SearchState], path: List[SearchAction], tr: SearchTreeTrace, exp: int, gen: int, dup: int, dead: int, gp: int, fail: str, cost_ovr: Optional[float] = None) -> SearchResult:
        ans, steps = (_extract_answer(st, problem), len(path)) if solved else (None, 0)
        wasted = max(0, exp - steps) if solved else exp
        cost = (cost_ovr if cost_ovr is not None else (st.g_cost if st else 0.0)) if solved else 0.0
        return SearchResult(problem.problem_id, problem.task_type, self.kernel_name, solved, ans, path if solved else [], st if solved else None, SearchMetrics(self.kernel_name, solved, exp, gen, dup, dead, gp, steps, cost, round((dup + wasted) / max(exp + dup, 1), 4), (time.perf_counter_ns() - t0_ns) / 1e6), tr, _build_explanation(path, ans) if solved else fail)

    @staticmethod
    def _reconstruct_chain(parents: Dict[str, Tuple[Optional[str], Optional[SearchAction]]], cid: str) -> Tuple[List[SearchAction], List[str]]:
        acts, nids, cur = [], [], cid
        while cur is not None:
            nids.append(cur)
            pid, act = parents[cur]
            if act is not None:
                acts.append(act)
            cur = pid
        acts.reverse()
        nids.reverse()
        return acts, nids


class BFSSearchKernel(BaseKGSearchKernel):
    kernel_name: str = "BFS"

    def solve(self, problem: SearchProblem) -> SearchResult:
        t0, root = time.perf_counter_ns(), problem.initial_state
        tr, nmap = self._init_trace(problem)
        parents: Dict[str, Tuple[Optional[str], Optional[SearchAction]]] = {"N0": (None, None)}
        q, visited = deque([(root, "N0")]), {root.canonical_signature()}
        exp = dup = dead = 0
        gen = nid_c = 1
        while q and exp < self.max_expansions:
            st, cnid = q.popleft()
            exp += 1
            if self.space.is_goal(st, problem):
                if cnid in nmap:
                    nmap[cnid].status = "goal"
                path, tr.winning_node_ids = self._reconstruct_chain(parents, cnid)
                return self._make_result(problem, t0, True, st, path, tr, exp, gen, dup, dead, 0, "")
            legal = self.space.get_legal_actions(st, problem)
            if not legal:
                dead += 1
                continue
            for act in legal:
                nxt, _ = self.space.apply_action(st, act, problem)
                gen += 1
                sig, cn = nxt.canonical_signature(), f"N{nid_c}"
                nid_c += 1
                if sig in visited:
                    dup += 1
                    self._rec_trace(tr, nmap, cn, cnid, act, nxt.depth, nxt.g_cost, 0.0, nxt.g_cost, "pruned_duplicate")
                    continue
                visited.add(sig)
                parents[cn] = (cnid, act)
                self._rec_trace(tr, nmap, cn, cnid, act, nxt.depth, nxt.g_cost, 0.0, nxt.g_cost, "expanded")
                q.append((nxt, cn))
        return self._make_result(problem, t0, False, None, [], tr, exp, gen, dup, dead, 0, "BFS 达到最大节点预算，未求得满足条件的目标解。")


class AStarSearchKernel(BaseKGSearchKernel):
    kernel_name: str = "A_STAR"

    def __init__(self, space: Optional[KGSearchSpace] = None, heuristic_config: Optional[HeuristicConfig] = None, max_expansions: int = 1500, branch_guard: Optional[BranchGuardFn] = None, node_evaluator: Optional[NodeEvaluatorFn] = None, kernel_label: Optional[str] = None) -> None:
        super().__init__(space=space, max_expansions=max_expansions)
        self.heuristic_config, self.branch_guard, self.node_evaluator = heuristic_config or HeuristicConfig.default_manual(), branch_guard, node_evaluator
        if kernel_label:
            self.kernel_name = kernel_label

    def solve(self, problem: SearchProblem) -> SearchResult:
        t0, root, w_h = time.perf_counter_ns(), problem.initial_state, self.heuristic_config.heuristic_weight
        h0 = self.space.compute_heuristic(root, problem, self.heuristic_config)
        f0, rsig = root.g_cost + w_h * h0, root.canonical_signature()
        tr, nmap = self._init_trace(problem, h0, f0)
        parents: Dict[str, Tuple[Optional[str], Optional[SearchAction]]] = {"N0": (None, None)}
        seq, pq, best_g, closed, h_cache = 0, [(f0, h0, 0, 0, root, "N0")], {rsig: 0.0}, set(), {rsig: h0}
        exp = dup = dead = gp = 0
        gen = nid_c = 1
        while pq and exp < self.max_expansions:
            _, _, _, _, st, cnid = heapq.heappop(pq)
            sig = st.canonical_signature()
            if sig in closed:
                dup += 1
                continue
            closed.add(sig)
            exp += 1
            if self.space.is_goal(st, problem):
                if cnid in nmap:
                    nmap[cnid].status = "goal"
                path, tr.winning_node_ids = self._reconstruct_chain(parents, cnid)
                return self._make_result(problem, t0, True, st, path, tr, exp, gen, dup, dead, gp, "")
            legal = self.space.get_legal_actions(st, problem)
            if not legal:
                dead += 1
                continue
            for act in legal:
                if self.branch_guard is not None:
                    ok, reason = self.branch_guard(st, act, problem)
                    if not ok:
                        gp += 1
                        if len(tr.nodes) < 120:
                            self._rec_trace(tr, nmap, f"N{nid_c}", cnid, act, st.depth + 1, st.g_cost, 0.0, st.g_cost, "pruned_guard", f"[专家剪枝] {reason}")
                            nid_c += 1
                        continue
                nxt, _ = self.space.apply_action(st, act, problem)
                if self.node_evaluator is not None and (ec := float(self.node_evaluator(st, nxt, act, problem)[0])) != 0.0:
                    nxt = nxt._with_cost(nxt.depth, max(0.0, nxt.g_cost + ec))
                gen += 1
                nsig = nxt.canonical_signature()
                if (pg := best_g.get(nsig)) is not None and nxt.g_cost >= pg - 1e-9:
                    dup += 1
                    continue
                best_g[nsig] = nxt.g_cost
                closed.discard(nsig)
                if (hn := h_cache.get(nsig)) is None:
                    hn = self.space.compute_heuristic(nxt, problem, self.heuristic_config)
                    h_cache[nsig] = hn
                fn = nxt.g_cost + w_h * hn
                seq += 1
                cn = f"N{nid_c}"
                nid_c += 1
                parents[cn] = (cnid, act)
                self._rec_trace(tr, nmap, cn, cnid, act, nxt.depth, nxt.g_cost, hn, fn, "expanded")
                heapq.heappush(pq, (fn, hn, nxt.depth, seq, nxt, cn))
        return self._make_result(problem, t0, False, None, [], tr, exp, gen, dup, dead, gp, "A* 搜索达到节点预算，未求得满足约束的目标解。")


@dataclass(slots=True)
class _MCTSNode:
    node_id: str
    state: SearchState
    sig_id: int
    parent: Optional["_MCTSNode"] = None
    action_from_parent: Optional[SearchAction] = None
    children: List["_MCTSNode"] = field(default_factory=list)
    untried_actions: Optional[List[SearchAction]] = None
    visits: int = 0
    total_reward: float = 0.0
    prior_score: float = 0.5


class MCTSSearchKernel(BaseKGSearchKernel):
    kernel_name: str = "MCTS"

    def __init__(self, space: Optional[KGSearchSpace] = None, heuristic_config: Optional[HeuristicConfig] = None, num_simulations: int = 80, max_rollout_depth: int = 8, exploration_c: float = 1.414, seed: int = 42, branch_guard: Optional[BranchGuardFn] = None, prior_evaluator: Optional[NodeEvaluatorFn] = None, kernel_label: Optional[str] = None) -> None:
        super().__init__(space=space, max_expansions=num_simulations * max_rollout_depth)
        self.heuristic_config, self.num_simulations, self.max_rollout_depth = heuristic_config or HeuristicConfig.default_manual(), num_simulations, max_rollout_depth
        self.exploration_c, self.seed, self.branch_guard, self.prior_evaluator = exploration_c, seed, branch_guard, prior_evaluator
        if kernel_label:
            self.kernel_name = kernel_label

    def _uct_select(self, node: _MCTSNode) -> _MCTSNode:
        ln_n, ce = math.log(max(node.visits, 1)), self.exploration_c
        best_c, best_s = node.children[0], -1e18
        for ch in node.children:
            sc = (1e9 + ch.prior_score) if ch.visits == 0 else (ch.total_reward / ch.visits + 0.15 * ch.prior_score + ce * math.sqrt(ln_n / ch.visits))
            if sc > best_s:
                best_s, best_c = sc, ch
        return best_c

    def solve(self, problem: SearchProblem) -> SearchResult:
        t0, rng, gp = time.perf_counter_ns(), random.Random(self.seed), 0
        sig_to_id: Dict[Tuple[Any, ...], int] = {}
        id_to_sig: List[Tuple[Any, ...]] = []
        goal_by_id: List[Optional[bool]] = []
        h_by_id: List[Optional[float]] = []
        legal_by_id: Dict[int, List[SearchAction]] = {}
        trans_cache: Dict[Tuple[int, Tuple[Any, ...]], List[Tuple[SearchAction, int, float, float, SearchState]]] = {}
        step_cache: Dict[Tuple[int, Tuple[Any, ...], SearchAction], Tuple[int, float, float, SearchState]] = {}

        def _intern(st: SearchState) -> int:
            sig = st.canonical_signature()
            if (sid := sig_to_id.get(sig)) is None:
                sid = len(id_to_sig)
                sig_to_id[sig] = sid
                id_to_sig.append(sig)
                goal_by_id.append(None)
                h_by_id.append(None)
            return sid

        def _is_goal(sid: int, st: SearchState) -> bool:
            if (g := goal_by_id[sid]) is None:
                g = self.space.is_goal(st, problem)
                goal_by_id[sid] = g
            return g

        def _get_h(sid: int, st: SearchState) -> float:
            if (h := h_by_id[sid]) is None:
                h = self.space.compute_heuristic(st, problem, self.heuristic_config)
                h_by_id[sid] = h
            return h

        def _get_legal(sid: int, st: SearchState) -> List[SearchAction]:
            nonlocal gp
            if self.branch_guard is None:
                if (lg := legal_by_id.get(sid)) is None:
                    lg = self.space.get_legal_actions(st, problem)
                    legal_by_id[sid] = lg
                return lg
            out = []
            for a in self.space.get_legal_actions(st, problem):
                if self.branch_guard(st, a, problem)[0]:
                    out.append(a)
                else:
                    gp += 1
            return out

        def _step_one(sid: int, st: SearchState, act: SearchAction) -> Tuple[int, float, float, SearchState]:
            ck = (sid, st.initial_constraints, act)
            if (e := step_cache.get(ck)) is None:
                ns, sc = self.space.apply_action(st, act, problem)
                nsid = _intern(ns)
                e = (nsid, sc, _get_h(nsid, ns), ns)
                step_cache[ck] = e
            return e

        def _get_trans(sid: int, st: SearchState) -> List[Tuple[SearchAction, int, float, float, SearchState]]:
            if self.branch_guard is None:
                tk = (sid, st.initial_constraints)
                if (tr_l := trans_cache.get(tk)) is None:
                    tr_l = [(a, *_step_one(sid, st, a)) for a in _get_legal(sid, st)]
                    trans_cache[tk] = tr_l
                return tr_l
            return [(a, *_step_one(sid, st, a)) for a in _get_legal(sid, st)]

        def _mat(tmpl: SearchState, depth: int, g_cost: float, sid: int) -> SearchState:
            if tmpl.depth == depth and abs(tmpl.g_cost - g_cost) <= 1e-12:
                return tmpl
            ns = tmpl._with_cost(depth, g_cost)
            object.__setattr__(ns, "_sig", id_to_sig[sid])
            return ns

        root_st = problem.initial_state
        root_sid = _intern(root_st)
        root = _MCTSNode("M0", root_st, root_sid, untried_actions=list(_get_legal(root_sid, root_st)))
        best_cost, best_state, best_acts, best_nid = float("inf"), None, [], None
        if _is_goal(root_sid, root_st):
            best_cost, best_state, best_nid = 0.0, root_st, root.node_id

        seen_ids, exp, gen, nid_c, dup, dead = {root_sid}, 1, 1, 1, 0, 0
        for _ in range(self.num_simulations):
            node, branch_ids = root, {root_sid}
            while node.untried_actions is not None and not node.untried_actions and node.children:
                node = self._uct_select(node)
                branch_ids.add(node.sig_id)
            if node.untried_actions is None:
                node.untried_actions = list(_get_legal(node.sig_id, node.state))
            if node.untried_actions and not _is_goal(node.sig_id, node.state):
                act = node.untried_actions.pop(rng.randrange(len(node.untried_actions)))
                nsid, sc, hv, tmpl = _step_one(node.sig_id, node.state, act)
                nst = _mat(tmpl, node.state.depth + 1, node.state.g_cost + sc, nsid)
                gen += 1
                if nsid in seen_ids:
                    dup += 1
                else:
                    seen_ids.add(nsid)
                prior = math.exp(-0.4 * hv)
                if self.prior_evaluator is not None:
                    prior = max(0.05, min(1.0, prior - 0.3 * float(self.prior_evaluator(node.state, nst, act, problem)[0])))
                ch = _MCTSNode(f"M{nid_c}", nst, nsid, node, act, prior_score=prior)
                nid_c += 1
                exp += 1
                node.children.append(ch)
                node = ch
                branch_ids.add(nsid)

            r_sid, r_tmpl, r_depth, r_g, r_acts, r_steps, hit_dead = node.sig_id, node.state, node.state.depth, node.state.g_cost, [], 0, False
            while not _is_goal(r_sid, r_tmpl) and r_steps < self.max_rollout_depth:
                trans = _get_trans(r_sid, r_tmpl)
                if not trans:
                    hit_dead = True
                    dead += 1
                    break
                gen += len(trans)
                avail = [((r_g + sc) + nh, ca, nsid, sc, ntmpl) for ca, nsid, sc, nh, ntmpl in trans if nsid not in branch_ids]
                dup += len(trans) - len(avail)
                if not avail:
                    hit_dead = True
                    dead += 1
                    break
                avail.sort(key=lambda x: x[0])
                _, ca, r_sid, sc, r_tmpl = avail[0] if rng.random() < 0.80 else avail[rng.randrange(len(avail))]
                branch_ids.add(r_sid)
                r_acts.append(ca)
                r_depth += 1
                r_g += sc
                r_steps += 1

            if _is_goal(r_sid, r_tmpl):
                reward = 1.0 / (1.0 + 0.5 * r_g)
                if r_g < best_cost - 1e-9:
                    base_acts, cur = [], node
                    while cur is not None:
                        if cur.action_from_parent is not None:
                            base_acts.append(cur.action_from_parent)
                        cur = cur.parent
                    base_acts.reverse()
                    best_cost, best_state, best_acts, best_nid = r_g, _mat(r_tmpl, r_depth, r_g, r_sid), base_acts + r_acts, node.node_id
            elif hit_dead:
                reward = 0.05
            else:
                reward = 0.45 * math.exp(-0.5 * _get_h(r_sid, r_tmpl))

            bp: Optional[_MCTSNode] = node
            while bp is not None:
                bp.visits += 1
                bp.total_reward += reward
                bp = bp.parent

        tr, bfs_q = SearchTreeTrace(problem.problem_id, self.kernel_name), deque([root])
        while bfs_q and len(tr.nodes) < 120:
            cur = bfs_q.popleft()
            hc = _get_h(cur.sig_id, cur.state)
            st_lbl = "root" if cur.parent is None else ("goal" if _is_goal(cur.sig_id, cur.state) else "expanded")
            tr.nodes.append(SearchTreeNode(cur.node_id, cur.parent.node_id if cur.parent else None, cur.action_from_parent.short_label() if cur.action_from_parent else "INIT", cur.action_from_parent.description if cur.action_from_parent else "MCTS 根节点", cur.state.depth, cur.state.g_cost, hc, cur.state.g_cost + hc, st_lbl, cur.action_from_parent.kg_triple if cur.action_from_parent else None, cur.visits, cur.total_reward / max(cur.visits, 1)))
            bfs_q.extend(sorted(cur.children, key=lambda c: -c.visits))
        if best_nid:
            pmap, cid, wchain = {n.node_id: n.parent_id for n in tr.nodes}, best_nid, []
            while cid is not None and cid in pmap:
                wchain.append(cid)
                cid = pmap[cid]
            wchain.reverse()
            tr.winning_node_ids = wchain
        return self._make_result(problem, t0, best_state is not None, best_state, best_acts, tr, exp, gen, dup, dead, gp, "MCTS 在模拟次数内未触达合法终止态。", cost_ovr=best_cost)


# ==============================================================================
# 4. 便捷工厂函数：从基准样例字典/自然语言构建 SearchProblem
# ==============================================================================
def build_search_problem_from_case(case: Dict[str, Any], kg: Optional[HuigouDomainKG] = None) -> SearchProblem:
    domain_kg = kg or get_domain_kg()
    pid, tt, q = str(case.get("id", "PROB-UNKNOWN")), case["task_type"], str(case.get("query", ""))
    if tt == "aftersales":
        facts, tp = dict(case.get("facts") or {}), str(case.get("target_predicate", "return_eligibility"))
        return SearchProblem(pid, "aftersales", q, SearchState("aftersales", facts=tuple(sorted(facts.items(), key=lambda x: x[0])), target_predicate=tp), int(case.get("hops", 2)), f"Prove {tp}", {"order_id": facts.get("order_id")})
    inp = dict(case.get("initial_input") or {})
    sub_cat = inp.get("sub_category")
    cands = tuple(inp.get("candidate_sub_categories") or ([sub_cat] if sub_cat else ()))
    scenes = list(inp.get("scenes") or ()) or (domain_kg.extract_scene_hits(q, sub_category=sub_cat) if inp.get("auto_extract_scenes", True) else [])
    ambs = list(inp.get("ambiguous_terms") or ()) or (domain_kg.detect_ambiguous_hits(q) if inp.get("auto_extract_ambiguous", False) else [])
    init_c, max_price = {}, inp.get("max_price")
    for hc in inp.get("hard_constraints", ()):
        if hc["key"] == "final_price":
            if max_price is None:
                max_price = float(hc["value"])
        else:
            init_c[hc["key"]] = (hc["op"], hc["value"])
    fc, mp = _freeze_constraints(init_c), float(max_price) if max_price is not None else None
    st = SearchState(tt, tuple(scenes), (), (), (), tuple(ambs), (), cands, sub_cat, tuple(inp.get("excluded_sub_categories") or ()), mp, mp, fc, fc, _freeze_dict_of_seqs(inp.get("candidate_enum_sets") or {}), _freeze_dict_of_seqs(inp.get("excluded_specs") or {}), tuple(inp.get("soft_features") or ()), tuple(inp.get("locked_keys") or ()), bool(inp.get("require_soft_strict", True)), bool(inp.get("strict_null", True)))
    return SearchProblem(pid, tt, q, st, int(case.get("hops", 2)), str(case.get("goal_desc", "")), {"locked_keys": list(st.locked_keys)})
