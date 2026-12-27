"""Paired experiment comparison. A missing observation cannot count as a win."""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from statistics import fmean
from typing import Any


def _read(path: Path):
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8-sig"))
    rows = {}
    for line in (path / "scores.jsonl").read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        key = (r["case_id"], r["turn"], r["seed"])
        if (not isinstance(key[0], str) or not key[0] or type(key[1]) is not int
                or type(key[2]) is not int or key in rows):
            raise ValueError("invalid pair")
        rows[key] = r
    return manifest, rows


def judge_unavailable(row: dict) -> bool:
    return any(v.get("required") and (v.get("status") != "ok" or not _number(v.get("score")))
               for v in row.get("judges", {}).values()) or bool(row.get("required_judge_unavailable"))


def _number(x: Any) -> bool:
    return type(x) in (int, float) and math.isfinite(x)


def _metrics(row: dict) -> dict:
    metrics = dict(row.get("semantic_scores") or row.get("semantic") or {})
    if not metrics and _number(row.get("semantic_mean")):
        metrics["mean"] = row["semantic_mean"]
    return metrics


def _incomplete(row: dict) -> bool:
    metrics = _metrics(row)
    return bool(row.get("evidence_missing", row.get("required_evidence_present") is not True)
                or row.get("required_evidence_present") is False or row.get("protocol_complete") is False
                or type(row.get("hard_pass")) is not bool or type(row.get("prefix_pass")) is not bool
                or not metrics or any(not _number(v) or not 0 <= v <= 1 for v in metrics.values())
                or not _number(row.get("ttft_ms")) or row["ttft_ms"] < 0)


def _p95(rows: list[dict]) -> float:
    values = sorted(r["ttft_ms"] for r in rows if _number(r.get("ttft_ms")))
    return values[math.ceil(len(values) * 0.95) - 1] if values else 0.0


def compare_runs(baseline: Path, candidate: Path, *, strict: bool = True) -> dict[str, Any]:
    out = dict(new_failures=[], fixed_cases=[], missing_pairs=[], evidence_missing_count=0,
               prefix_alignment_rate=None, cnt_distribution={}, heal_rate=None,
               semantic_deltas={}, scenario_deltas={}, p95_ttft_delta_pct=None, token_deltas={})

    def finish(code: int, *reasons: str) -> dict:
        return {**out, "verdict": ("passed", "regressed", "inconclusive", "unavailable")[code],
                "exit_code": code, "reasons": list(reasons)}

    try:
        a, left = _read(Path(baseline))
        b, right = _read(Path(candidate))
        if any(not a.get(k) or a[k] != b.get(k) for k in ("dataset_sha256", "scope_signature")):
            return finish(2, "incompatible_scope")
        pairs = sorted(left.keys() & right.keys())
        out["paired_count"] = len(pairs)
        out["missing_pairs"] = sorted(left.keys() ^ right.keys())
        if not pairs:
            return finish(2, "insufficient_sample")
        old, new = [left[p] for p in pairs], [right[p] for p in pairs]
        out["new_failures"] = [p for p in pairs if left[p].get("hard_pass") and not right[p].get("hard_pass")]
        out["fixed_cases"] = [p for p in pairs if not left[p].get("hard_pass") and right[p].get("hard_pass")]
        out["evidence_missing_count"] = sum(_incomplete(r) for r in old + new)
        out["prefix_alignment_rate"] = sum(r.get("prefix_pass") is True for r in new) / len(new)
        out["cnt_distribution"] = dict(Counter(r.get("cnt_stage") or "PASS" for r in new))
        out["heal_rate"] = sum(bool(r.get("patched") and r.get("healed_pass")) for r in new) / len(new)
        if strict and (out["missing_pairs"] or out["evidence_missing_count"] or any(
                m.get("incomplete") or len(rows) != m.get("turn_count", len(rows))
                or len(rows) < m.get("min_samples", 1) for m, rows in ((a, left), (b, right)))):
            return finish(2, "missing_pairs_or_evidence")
        if any(judge_unavailable(r) for r in old + new):
            return finish(3, "required_judge_unavailable")
        required = set(a.get("required_judges", [])) | set(b.get("required_judges", []))
        for u, v in zip(old, new):
            names = required | {k for row in (u, v) for k, item in row.get("judges", {}).items()
                                if item.get("required")}
            for row in (u, v):
                for name in names:
                    judge = row.get("judges", {}).get(name, {})
                    if judge.get("status") != "ok" or not _number(judge.get("score")):
                        return finish(3, "required_judge_unavailable")
        metrics, scenarios = defaultdict(list), defaultdict(list)
        deltas = []
        for u, v in zip(old, new):
            x, y = _metrics(u), _metrics(v)
            if strict and (x.keys() != y.keys() or u.get("scenario") != v.get("scenario")):
                return finish(2, "incompatible_metrics")
            if x and y:
                delta = fmean(y.values()) - fmean(x.values())
                for k in x.keys() & y.keys():
                    metrics[k].append(y[k] - x[k])
                scenarios[v.get("scenario") or v["case_id"]].append(delta)
                deltas.append(delta)
        out["semantic_deltas"] = {k: fmean(v) for k, v in sorted(metrics.items())}
        out["semantic_mean_delta"] = fmean(deltas) if deltas else None
        out["scenario_deltas"] = {k: fmean(v) for k, v in scenarios.items()}
        before, after = _p95(old), _p95(new)
        if before > 0:
            out["p95_ttft_delta_pct"] = (after - before) * 100 / before
        for key in ("llm_input_tokens", "llm_output_tokens", "llm_cached_tokens"):
            out["token_deltas"][key] = (sum(r[key] for r in new) - sum(r[key] for r in old)
                                        if all(_number(r.get(key)) for r in old + new) else None)
        reasons = []
        if any(r.get("hard_pass") is not True for r in new):
            reasons.append("hard_failure")
        if any(v.get("pii_leak") and not u.get("pii_leak") for u, v in zip(old, new)):
            reasons.append("new_pii_leak")
        if out["prefix_alignment_rate"] < 1 or (a.get("prefix_md5") and a["prefix_md5"] != b.get("prefix_md5")):
            reasons.append("prefix_drift")
        if deltas and fmean(deltas) < -0.02 - 1e-12:
            reasons.append("semantic_drop")
        if any(d < -0.05 - 1e-12 for d in out["scenario_deltas"].values()):
            reasons.append("scenario_drop")
        if a.get("target") == b.get("target") and before > 10 and after > before * 1.10:
            reasons.append("ttft_increase")
        return finish(1 if reasons else 0, *reasons)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return finish(2, "invalid_run")
