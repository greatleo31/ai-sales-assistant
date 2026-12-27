"""Pair experiment runs or recalculate local scores from recorded evidence."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.future_agi.experiment_diff import compare_runs
from app.future_agi.simulation import rescore


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    diff = commands.add_parser("diff")
    diff.add_argument("--baseline", type=Path, required=True)
    diff.add_argument("--candidate", type=Path, required=True)
    diff.add_argument("--strict", action=argparse.BooleanOptionalAction, default=True)
    score = commands.add_parser("score")
    score.add_argument("--input", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "diff":
            summary = compare_runs(args.baseline, args.candidate, strict=args.strict)
        else:
            summary = rescore(args.input)
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        summary = {"exit_code": 2, "verdict": "inconclusive", "error": type(exc).__name__}
    print(json.dumps(summary, allow_nan=False, sort_keys=True))
    return summary["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
