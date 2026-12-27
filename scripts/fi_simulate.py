"""Run the built-in suite or a JSON/JSONL dataset against an isolated target."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.future_agi.contracts import RunSpec
from app.future_agi.simulation import run_suite


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=("orchestrator", "http"), default="orchestrator")
    parser.add_argument("--isolated-server", action="store_true", help="Start a private uvicorn server (automatic for http)")
    parser.add_argument("--mode", choices=("fsm", "llm"), default="fsm")
    network = parser.add_mutually_exclusive_group()
    network.add_argument("--offline", action="store_true", default=True)
    network.add_argument("--online", action="store_false", dest="offline")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--suite", choices=("core8",), default="core8")
    source.add_argument("--dataset", type=Path)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--max-turns", type=int, choices=range(1, 9), default=8)
    parser.add_argument("--variant-id", default="baseline")
    parser.add_argument("--patch-file", type=Path, default=None, help="JSON patch file for StrategyInjector (orchestrator only)")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.isolated_server and args.target != "http":
        parser.error("--isolated-server requires --target http")
    if args.patch_file is not None and args.target != "orchestrator":
        parser.error("--patch-file requires --target orchestrator")
    injector = None
    if args.patch_file is not None:
        from app.services.strategy_injector import StrategyInjector
        from app.future_agi.optimizer import compile_variant
        patch_data = json.loads(args.patch_file.read_text(encoding="utf-8"))
        injector = compile_variant(StrategyInjector(), patch_data)
    spec = RunSpec(run_id=uuid.uuid4().hex, dataset_path=args.dataset or Path(args.suite),
                   output_dir=args.out, seed=args.seed, target=args.target, mode=args.mode,
                   offline=args.offline, max_turns=args.max_turns, variant_id=args.variant_id)
    try:
        result = asyncio.run(run_suite(spec, strategy_injector=injector))
    except (OSError, ValueError, RuntimeError, ImportError, KeyError) as exc:
        print(json.dumps({"exit_code": 2, "error": type(exc).__name__}))
        return 2
    print(json.dumps({"run_id": result.run_id, "hard_pass": result.hard_pass,
                      "exit_code": result.exit_code, "manifest": str(result.manifest_path)}))
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
