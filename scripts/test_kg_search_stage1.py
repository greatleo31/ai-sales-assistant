# -*- coding: utf-8 -*-
"""
阶段一验证与单元测试套件 (scripts/test_kg_search_stage1.py)
验证内容：
  1. 领域知识图谱自动编译：从四大 SSOT + 物理/护肤公理编译节点与三元组，支持动态目录增删热重编（零人工枚举补丁）；
  2. Nullable 规格安全防护与 RELAXES_TO 阶梯自动生成；
  3. 形式化状态空间 (S, A, T, C, G)、规范签名去重及无答案泄漏保障；
  4. BFS / A* / MCTS 三大搜索内核在 2~4 跳基准数据集 (val=15, test=21) 上的对比与正确性验证；
  5. 搜索树白盒轨迹 (JSON / Mermaid / ASCII) 导出验证。
"""

from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from app.config import settings
from app.reasoning.domain_kg import (
    HuigouDomainKGCompiler,
    get_domain_kg,
)
from app.reasoning.kg_search_engine import (
    AStarSearchKernel,
    BFSSearchKernel,
    HeuristicConfig,
    KGSearchSpace,
    MCTSSearchKernel,
    build_search_problem_from_case,
)


class TestDomainKGAutoCompilation(unittest.TestCase):
    """验证领域知识图谱全自动编译、Nullable 防护及动态商品目录自适应能力。"""

    def setUp(self) -> None:
        self.kg = get_domain_kg()

    def test_kg_compiles_from_all_ssot_sources(self) -> None:
        stats = self.kg.get_stats()
        self.assertGreaterEqual(stats["sku_count"], 110)
        self.assertGreaterEqual(stats["sub_category_count"], 22)
        self.assertGreaterEqual(stats["total_nodes"], 450)
        self.assertGreaterEqual(stats["total_triples"], 750)
        self.assertGreaterEqual(stats["scene_count"], 15)
        self.assertIn("RELAXES_TO", stats["relation_types"])
        self.assertIn("REQUIRES_MECHANISM", stats["relation_types"])
        self.assertIn("DERIVES_OUTCOME", stats["relation_types"])

        # 验证 BELONGS_TO_CATEGORY 精确去重等于子类目数（22 个子类目）
        self.assertEqual(stats["relation_types"]["BELONGS_TO_CATEGORY"], stats["sub_category_count"])

    def test_nullable_spec_safety_in_kg(self) -> None:
        missing_edges = [t.tail for t in self.kg.neighbors("sku:SKU-3C-030", "MISSING_SPEC")]
        self.assertIn("dim:bone_conduction_earphone:battery_mp3_h", missing_edges)
        self.assertIn("dim:bone_conduction_earphone:weight_g", missing_edges)

        # 当硬要求 MP3 续航 >= 6.0 且 strict_null=True 时，SKU-3C-030 不得放行
        sku_030 = self.kg.sku_by_id["SKU-3C-030"]
        self.assertFalse(
            self.kg.check_sku_satisfies(
                sku=sku_030,
                sub_category="bone_conduction_earphone",
                constraints={"battery_mp3_h": (">=", 6.0)},
                strict_null=True,
            )
        )

    def test_dynamic_catalog_update_without_manual_enum_patches(self) -> None:
        """向目录动态插入一个全新虚构平替 SKU 并重新编译，验证 KG 与 A* 自动发现该新商品。"""
        spec_reg = json.loads(settings.spec_registry_path.read_text(encoding="utf-8"))
        catalog = json.loads(settings.catalog_path.read_text(encoding="utf-8"))
        plat_rules = json.loads((settings.spec_registry_path.parent / "platform_rules.json").read_text(encoding="utf-8"))

        mod_catalog = copy.deepcopy(catalog)
        mod_catalog.append(
            {
                "sku_id": "SKU-TEST-DYNAMIC-999",
                "category": "beauty",
                "sub_category": "facial_cream",
                "brand": "TestLab",
                "title": "动态注入神经酰胺NP修护面霜 50ml 敏感测试版",
                "original_price": 59.0,
                "final_price": 39.0,
                "specs": {
                    "key_ingredient": "ceramide_np",
                    "skin_type": "dry_sensitive",
                    "volume_ml": 50,
                },
                "highlights": ["修护屏障", "温和无香精"],
            }
        )

        dyn_kg = HuigouDomainKGCompiler.compile_from_sources(
            spec_registry=spec_reg,
            catalog=mod_catalog,
            platform_rules=plat_rules,
        )
        self.assertIn("sku:SKU-TEST-DYNAMIC-999", dyn_kg.nodes)
        self.assertIn(39.0, dyn_kg.sub_price_ladder["facial_cream"])

        # A* 在同一刷酸泛红场景+<=50元下应自动检出动态新增 SKU，无需修改任何枚举表
        case = {
            "id": "DYN-TEST-01",
            "task_type": "deduction",
            "hops": 3,
            "query": "刷酸翻车脸颊泛红刺痛想修护皮肤屏障，预算50元以内",
            "initial_input": {
                "scenes": ["scene:post_acid_barrier_repair"],
                "hard_constraints": [{"key": "final_price", "op": "<=", "value": 50}],
                "require_soft_strict": True,
            },
        }
        dyn_space = KGSearchSpace(dyn_kg)
        prob = build_search_problem_from_case(case, dyn_kg)
        res = AStarSearchKernel(dyn_space, HeuristicConfig.conservative_admissible()).solve(prob)
        self.assertTrue(res.solved)
        self.assertEqual(res.answer, "SKU-TEST-DYNAMIC-999")


class TestKGSearchKernelsStage1(unittest.TestCase):
    """验证 BFS / A* / MCTS 三大内核在 2~4 跳多跳评测基准上严格达标。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.kg = get_domain_kg()
        cls.space = KGSearchSpace(cls.kg)
        bench_path = ROOT_DIR / "data" / "kg_multihop_benchmark.json"
        cls.benchmark = json.loads(bench_path.read_text(encoding="utf-8"))
        cls.cases = cls.benchmark["cases"]

    def test_benchmark_split_and_coverage_integrity(self) -> None:
        val_cases = [c for c in self.cases if c["split"] == "val"]
        test_cases = [c for c in self.cases if c["split"] == "test"]
        self.assertGreaterEqual(len(val_cases), 15)
        self.assertGreaterEqual(len(test_cases), 21)

        val_ids = {c["id"] for c in val_cases}
        test_ids = {c["id"] for c in test_cases}
        self.assertEqual(len(val_ids & test_ids), 0)

        for subset in (val_cases, test_cases):
            types = {c["task_type"] for c in subset}
            hops = {c["hops"] for c in subset}
            self.assertEqual(types, {"deduction", "relaxation", "aftersales"})
            self.assertTrue({2, 3, 4}.issubset(hops))

    def test_bfs_vs_astar_vs_mcts_metrics_and_efficiency(self) -> None:
        bfs = BFSSearchKernel(self.space, max_expansions=1200)
        astar_manual = AStarSearchKernel(self.space, HeuristicConfig.default_manual(), max_expansions=1200)
        astar_cons = AStarSearchKernel(self.space, HeuristicConfig.conservative_admissible(), max_expansions=1200)
        mcts = MCTSSearchKernel(self.space, HeuristicConfig.default_manual(), num_simulations=90, max_rollout_depth=10, seed=42)

        def eval_kernel(kernel):
            ok_opt = 0
            ok_val = 0
            exp_list = []
            red_list = []
            for c in self.cases:
                prob = build_search_problem_from_case(c, self.kg)
                res = kernel.solve(prob)
                self.assertGreaterEqual(res.metrics.redundant_path_ratio, 0.0)
                self.assertLessEqual(res.metrics.redundant_path_ratio, 1.0)
                if res.answer in c["optimal_answers"]:
                    ok_opt += 1
                if res.answer in c["valid_answers"]:
                    ok_val += 1
                exp_list.append(res.metrics.expanded_nodes)
                red_list.append(res.metrics.redundant_path_ratio)
            n = len(self.cases)
            return ok_opt / n, ok_val / n, sum(exp_list) / n, sum(red_list) / n

        bfs_opt, _, bfs_exp, bfs_red = eval_kernel(bfs)
        man_opt, man_val, man_exp, man_red = eval_kernel(astar_manual)
        con_opt, _, con_exp, con_red = eval_kernel(astar_cons)
        mcts_opt, mcts_val, mcts_exp, _ = eval_kernel(mcts)

        # 准确率与求解完整性断言
        self.assertGreaterEqual(bfs_opt, 0.90)
        self.assertGreaterEqual(man_opt, 0.94)
        self.assertGreaterEqual(con_opt, 0.99)
        self.assertGreaterEqual(mcts_opt, 0.99)
        self.assertEqual(mcts_val, 1.0)

        # 启发式搜索显著减少扩展节点数与冗余路径占比（对比盲目 BFS）
        self.assertLess(man_exp, bfs_exp * 0.55)
        self.assertLess(con_exp, bfs_exp * 0.55)
        self.assertLess(man_red, bfs_red * 0.65)
        self.assertLess(con_red, bfs_red * 0.65)
        self.assertGreater(mcts_exp, man_exp)

    def test_search_tree_trace_exports(self) -> None:
        sample = next(c for c in self.cases if c["id"] == "VAL-DED-01")
        prob = build_search_problem_from_case(sample, self.kg)
        res = AStarSearchKernel(self.space, HeuristicConfig.conservative_admissible()).solve(prob)
        self.assertTrue(res.solved)
        self.assertEqual(res.answer, "SKU-3C-026")
        self.assertGreaterEqual(len(res.path_actions), 3)

        tdict = res.trace.to_dict()
        self.assertEqual(tdict["problem_id"], "VAL-DED-01")
        self.assertGreater(len(tdict["nodes"]), 2)
        self.assertGreater(len(tdict["winning_node_ids"]), 2)

        mermaid_src = res.trace.to_mermaid()
        self.assertIn("flowchart TD", mermaid_src)
        self.assertIn("-->", mermaid_src)

        ascii_src = res.trace.render_ascii()
        self.assertIn("VAL-DED-01", ascii_src)
        self.assertIn("goal", ascii_src)


if __name__ == "__main__":
    unittest.main()
