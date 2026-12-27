"""Validate a private spool or replay confirmed batches to an explicit collector."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.future_agi.settings import get_settings
from app.future_agi.spool import replay_spool_file, validate_spool_file


def main(argv: list[str] | None = None) -> int:
    defaults = get_settings()
    parser = argparse.ArgumentParser()
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument("--validate-only", action="store_true")
    operation.add_argument("--replay", action="store_true")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--traces-url")
    parser.add_argument("--api-key", default=defaults.api_key)
    parser.add_argument("--secret-key", default=defaults.secret_key)
    parser.add_argument("--checkpoint", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.validate_only:
            print("validated", validate_spool_file(args.input))
        else:
            if not args.traces_url:
                parser.error("--replay requires --traces-url")
            print("replayed", replay_spool_file(
                args.input, traces_url=args.traces_url, api_key=args.api_key,
                secret_key=args.secret_key, checkpoint_path=args.checkpoint,
                project_name=defaults.project_name, timeout_sec=defaults.timeout_sec,
            ))
        return 0
    except Exception:
        print("SPOOL_VALIDATION_OR_REPLAY_ERROR", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
