"""Validate the protocol corpus and its danger-sign section references."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.ingest_protocols import parse_protocol_dir

SECTION_RE = re.compile(r"^[A-Z]{2,4}-\d+\.\d+$")


def validate_protocols(
    protocol_dir: str | Path, config_dir: str | Path
) -> dict[str, object]:
    errors: list[str] = []
    warnings: list[str] = []
    try:
        chunks = parse_protocol_dir(protocol_dir)
    except Exception as exc:  # noqa: BLE001 - report a parse failure as validation output
        return {"ok": False, "errors": [f"parse failed: {exc}"], "warnings": [], "chunks": 0}

    seen: dict[str, str] = {}
    if not chunks:
        errors.append("no protocol sections found")
    for chunk in chunks:
        if not SECTION_RE.match(chunk.section_id):
            errors.append(f"bad section id {chunk.section_id!r} in {chunk.source_path}")
        if chunk.section_id in seen:
            errors.append(
                f"duplicate section {chunk.section_id} in {chunk.source_path} and {seen[chunk.section_id]}"
            )
        else:
            seen[chunk.section_id] = chunk.source_path
        if not chunk.title.strip():
            errors.append(f"empty title for {chunk.section_id}")
        if len(chunk.content.strip()) < 20:
            warnings.append(f"short content for {chunk.section_id}")

    danger_path = Path(config_dir) / "danger_signs.json"
    if danger_path.exists():
        danger = json.loads(danger_path.read_text(encoding="utf-8"))
        for rule in danger.get("rules", []):
            section = rule.get("protocol_section")
            if section and section not in seen:
                errors.append(f"rule {rule.get('id')} cites missing section {section}")

    documents = sorted({chunk.doc_id for chunk in chunks})
    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "chunks": len(chunks),
        "documents": documents,
        "sections": sorted(seen),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate the protocol corpus")
    parser.add_argument("--protocol-dir", default=str(ROOT / "data" / "protocols"))
    parser.add_argument("--config", default=str(ROOT / "config"))
    args = parser.parse_args()
    result = validate_protocols(args.protocol_dir, args.config)
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
