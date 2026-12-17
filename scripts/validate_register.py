"""Validate a household register CSV against the alias schema."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.register_scheduler import validate_register_csv


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate a household register CSV")
    parser.add_argument("csv", help="register CSV to validate")
    parser.add_argument("--schema", default=None, help="override config/register_schema.json")
    args = parser.parse_args()
    result = validate_register_csv(args.csv, args.schema)
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
