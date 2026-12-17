#!/usr/bin/env python3
"""CLI entrypoint for Aarogya-Sahayak (H5 Frontline Health-Worker Companion)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from assistant import AarogyaSahayakAssistant  # noqa: E402


def main() -> int:
    full_code_dir = SRC_DIR.parent
    ap = argparse.ArgumentParser(description="Run Aarogya-Sahayak H5 offline companion.")
    ap.add_argument("--data-dir", type=Path, required=True, help="Path to H5 data/ directory")
    ap.add_argument("--split", choices=["dev", "test"], default="dev")
    ap.add_argument("--out", type=Path, default=full_code_dir.parent / "submission")
    ap.add_argument("--interactive", action="store_true", help="Run interactive Q&A mode")
    args = ap.parse_args()

    assistant = AarogyaSahayakAssistant(full_code_dir / "config", args.data_dir / "protocols")
    if args.interactive:
        print("Aarogya-Sahayak offline mode (type 'exit' to quit):")
        while True:
            q = input("ASHA> ").strip()
            if not q or q.lower() in {"exit", "quit"}:
                break
            res = assistant.answer("INTERACTIVE", q)
            print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    summary = assistant.run_batch(args.data_dir, args.split, args.out)
    print(f"Wrote {summary['n_answers']} answers, {summary['n_visit_rows']} visit-list rows to {args.out}/")
    print(f"Footprint: {json.dumps(summary['footprint'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
