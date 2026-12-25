"""Validation-only genetic search and paired, label-blind A* fault injection."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from random import Random
from statistics import fmean

from app.reasoning.kg_search_engine import (
    AStarSearchKernel, HeuristicConfig, KGSearchSpace, build_search_problem_from_case,
)

BOUNDS = ((0.0, 2.5),) * 6 + ((0.3, 2.2),)
_INPUT_KEYS = ("id", "task_type", "hops", "query", "initial_input", "facts", "target_predicate")


def blind_problem(case, space):
    """Keep answers, rationales and free-form goal descriptions out of search."""
    return build_search_problem_from_case({k: case[k] for k in _INPUT_KEYS if k in case}, space.kg)


def _check_split(cases, split):
    cases = list(cases)
    if not cases or any(c.get("split") != split or not c["id"].startswith(split.upper() + "-")
                        for c in cases):
        raise ValueError(f"Expected a non-empty {split}-only split")
    if len({c["id"] for c in cases}) != len(cases):
        raise ValueError("Repeated benchmark ID")
    return cases


@dataclass
class GAOptimizationResult:
    best_config: dict
    history: list[dict]
    val_baseline_metrics: dict
    val_best_metrics: dict

    def to_dict(self):
        return asdict(self)


class GAHeuristicOptimizer:
    def __init__(self, space: KGSearchSpace, population_size=24, generations=18,
                 seed=42, max_expansions=1200):
        if population_size < 2 or generations < 1 or max_expansions < 1:
            raise ValueError("Need two seeds, one generation and a positive search budget")
        self.space = space
        self.population_size = population_size
        self.generations = generations
        self.seed = seed
        self.max_expansions = max_expansions

    def optimize(self, val_cases) -> GAOptimizationResult:
        cases = _check_split(val_cases, "val")
        problems = [blind_problem(c, self.space) for c in cases]
        rng = Random(self.seed)
        cache = {}

        def evaluate(genes):
            if genes not in cache:
                kernel = AStarSearchKernel(self.space, HeuristicConfig.from_vector(genes),
                                           max_expansions=self.max_expansions)
                results = [kernel.solve(p) for p in problems]
                optimal = sum(r.answer in c["optimal_answers"] for r, c in zip(results, cases))
                valid = sum(r.answer in c["valid_answers"] for r, c in zip(results, cases))
                expanded = fmean(r.metrics.expanded_nodes for r in results)
                redundant = fmean(r.metrics.redundant_path_ratio for r in results)
                # Even the entire efficiency penalty is smaller than one validation miss.
                penalty = expanded / (expanded + 10) + 0.25 * redundant
                cache[genes] = dict(
                    fitness=10 * ((len(cases) + 1) * optimal + valid) - penalty,
                    optimal_accuracy=optimal / len(cases), valid_accuracy=valid / len(cases),
                    avg_expanded_nodes=expanded, avg_redundant_ratio=redundant,
                )
            return cache[genes]

        def fitness(genes):
            return evaluate(genes)["fitness"]

        def tournament():
            return max(rng.sample(pop, min(3, len(pop))), key=fitness)

        seeds = [tuple(cfg.to_vector()) for cfg in
                 (HeuristicConfig.default_manual(), HeuristicConfig.conservative_admissible())]
        pop = seeds + [tuple(rng.uniform(lo, hi) for lo, hi in BOUNDS)
                       for _ in range(self.population_size - 2)]
        history = []
        stalled = 0
        for generation in range(1, self.generations + 1):
            pop.sort(key=fitness, reverse=True)
            best = evaluate(pop[0])
            if history:
                stalled = stalled + 1 if best["fitness"] <= history[-1]["best_fitness"] else 0
            history.append(dict(generation=generation, best_fitness=best["fitness"],
                                val_opt_acc=best["optimal_accuracy"],
                                val_valid_acc=best["valid_accuracy"],
                                val_avg_expanded=best["avg_expanded_nodes"],
                                val_avg_redundant=best["avg_redundant_ratio"],
                                mean_fitness=fmean(map(fitness, pop)), evaluated=len(cache)))
            if generation == self.generations:
                break
            sigma = 0.04 + 0.12 * (1 - generation / self.generations) + min(stalled, 5) * 0.02
            children = pop[:2]
            while len(children) < self.population_size:
                child = []
                for x, y, (lo, hi) in zip(tournament(), tournament(), BOUNDS):
                    v = x + rng.uniform(-0.25, 1.25) * (y - x)
                    if rng.random() < 0.25:
                        v += rng.gauss(0, sigma * (hi - lo))
                    child.append(min(hi, max(lo, v)))
                children.append(tuple(child))
            pop = children

        return GAOptimizationResult(
            asdict(HeuristicConfig.from_vector(pop[0])), history,
            dict(manual=evaluate(seeds[0]), conservative=evaluate(seeds[1])), best,
        )


def optimize_heuristic_config(space, val_cases, population_size=24, generations=18,
                              seed=42, max_expansions=1200) -> GAOptimizationResult:
    return GAHeuristicOptimizer(space, population_size, generations, seed, max_expansions).optimize(val_cases)


def _guard_reason(space, state, action, problem):
    params = action.param_dict()
    if state.task_type == "aftersales":
        price = state.target_predicate == "price_guarantee_eligibility"
        rid = params["rule_id"]
        if price != rid.startswith("RULE_PRICE"):
            return "unrelated_policy"
        if not price and state.facts_dict().get("buyer_risk_level") == "HIGH_FRAUD_RISK":
            if rid != "RULE_FRAUD_GATE":
                return "fraud_veto"
    elif action.action_type == "RELAX_CONSTRAINT":
        key = params["key"].removeprefix("enum_set:")
        if state.task_type != "relaxation" or key in state.locked_keys:
            return "hard_constraint"
        if any(a.action_type == "SELECT_SKU" for a in space.get_legal_actions(state, problem)):
            return "redundant_relaxation"
    elif action.action_type == "SELECT_SKU":
        sku = space.kg.sku_by_id.get(action.target)
        if not sku or not space.kg.check_sku_satisfies(
            sku, state.sub_category, state.candidate_sub_categories, state.excluded_sub_categories,
            state.max_price, state.constraints_dict(), state.candidate_enum_dict(),
            state.excluded_specs_dict(), state.required_soft_features, state.require_soft_strict,
            state.strict_null,
        ):
            return "excluded_or_invalid_sku"
    return ""


def evaluate_fault_injection_guard(space, test_cases, cfg, seed=42):
    cases = _check_split(test_cases, "test")
    if isinstance(cfg, dict):
        cfg = HeuristicConfig(**cfg)
    problems = [blind_problem(c, space) for c in cases]

    def mislead(state, nxt, action, problem):
        # Paired corruption uses identical noise per transition regardless of traversal order.
        step = nxt.g_cost - state.g_cost
        noise = Random(f"{seed}/{state.canonical_signature()}/{action.short_label()}").random()
        if action.action_type == "RELAX_CONSTRAINT" or step > 0.25:
            return -step * (1.5 + noise), {}
        if action.action_type == "SELECT_SKU":
            return -step * (0.6 + 0.3 * noise), {}
        return 0.0, {}

    def run(guarded):
        counts = {}

        def guard(state, action, problem):
            reason = _guard_reason(space, state, action, problem)
            if reason:
                counts[reason] = counts.get(reason, 0) + 1
            return not reason, reason

        kernel = AStarSearchKernel(space, cfg, max_expansions=1200,
                                   branch_guard=guard if guarded else None, node_evaluator=mislead)
        results = [kernel.solve(p) for p in problems]
        unsupported = []
        for p, r in zip(problems, results):
            if r.answer is None:
                continue
            # Replay without injected costs and check the selected fact against the requested goal.
            state = p.initial_state
            for action in r.path_actions:
                if action not in space.get_legal_actions(state, p):
                    unsupported.append(p.problem_id)
                    break
                state, _ = space.apply_action(state, action, p)
            else:
                fact = state.selected_sku
                if state.task_type == "aftersales":
                    facts = state.facts_dict()
                    fact = facts.get(state.target_predicate)
                    if state.target_predicate == "aftersales_bundle" and fact is None:
                        fact = facts.get("return_eligibility")
                if not space.is_goal(state, p) or r.answer != fact:
                    unsupported.append(p.problem_id)
        return dict(total=len(cases), solved=sum(r.solved for r in results),
                    opt_acc=fmean(r.answer in c["optimal_answers"] for c, r in zip(cases, results)),
                    valid_acc=fmean(r.answer in c["valid_answers"] for c, r in zip(cases, results)),
                    avg_expanded=fmean(r.metrics.expanded_nodes for r in results),
                    guard_pruned=sum(r.metrics.guard_pruned for r in results), reasons=counts,
                    unsupported_ids=unsupported, has_unsupported_answers=bool(unsupported),
                    invalid_ids=[c["id"] for c, r in zip(cases, results) if r.answer not in c["valid_answers"]])

    raw, guarded = run(False), run(True)
    return dict(seed=seed, without_guard=raw, with_guard=guarded,
                delta={k: guarded[k] - raw[k] for k in ("opt_acc", "valid_acc", "avg_expanded")})
