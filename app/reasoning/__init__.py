# -*- coding: utf-8 -*-
"""
人工智能导论推理技术创新核心模块 (app/reasoning)
涵盖三大核心能力：
  1. 确定性推理：产生式规则正反向链推导引擎与支持集启发式剪枝 (deterministic_engine.py)
  2. 不确定性推理 A：D-S 证据理论多源冲突融合与 Murphy 修正 (ds_evidence.py)
  3. 不确定性推理 B：Mamdani 模糊推理系统与重心法解模糊 (fuzzy_engine.py)
  4. 创新拔高：双轨神经-符号混合推理仲裁器 (hybrid_arbitrator.py)
  5. 图谱多跳路径搜索：领域知识图谱自动编译与 BFS / A* / MCTS 搜索引擎 (domain_kg.py, kg_search_engine.py)
"""

from app.reasoning.deterministic_engine import (
    DeterministicInferenceEngine,
    Rule,
    Fact,
    ProofTree,
    ProofStep,
)
from app.reasoning.ds_evidence import (
    DSEvidenceEngine,
    MassFunction,
    MurphyEvidenceCombiner,
)
from app.reasoning.fuzzy_engine import (
    FuzzyInferenceEngine,
    TriangularMF,
    TrapezoidalMF,
)
from app.reasoning.hybrid_arbitrator import (
    HybridArbitrator,
    ArbitrationDecision,
)
from app.reasoning.domain_kg import (
    HuigouDomainKG,
    HuigouDomainKGCompiler,
    KGNode,
    KGTriple,
    get_domain_kg,
)
from app.reasoning.kg_search_engine import (
    AStarSearchKernel,
    BFSSearchKernel,
    HeuristicConfig,
    KGSearchSpace,
    MCTSSearchKernel,
    SearchAction,
    SearchMetrics,
    SearchProblem,
    SearchResult,
    SearchState,
    SearchTreeTrace,
    build_search_problem_from_case,
)

__all__ = [
    "DeterministicInferenceEngine",
    "Rule",
    "Fact",
    "ProofTree",
    "ProofStep",
    "DSEvidenceEngine",
    "MassFunction",
    "MurphyEvidenceCombiner",
    "FuzzyInferenceEngine",
    "TriangularMF",
    "TrapezoidalMF",
    "HybridArbitrator",
    "ArbitrationDecision",
    "HuigouDomainKG",
    "HuigouDomainKGCompiler",
    "KGNode",
    "KGTriple",
    "get_domain_kg",
    "AStarSearchKernel",
    "BFSSearchKernel",
    "HeuristicConfig",
    "KGSearchSpace",
    "MCTSSearchKernel",
    "SearchAction",
    "SearchMetrics",
    "SearchProblem",
    "SearchResult",
    "SearchState",
    "SearchTreeTrace",
    "build_search_problem_from_case",
]
