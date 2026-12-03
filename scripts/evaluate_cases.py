"""Run a JSON or JSONL case file through the offline pipeline.

This is a Round-2-ready adapter, not the official ``evaluate.py``. It accepts
the official case set once it is available and checks action, section and
citation behaviour without changing the pipeline.

    python scripts/evaluate_cases.py --cases data/sample_cases.jsonl --db arogya.db
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.ingest_protocols import build_index
from src.perf import percentile, rss_mb
from src.pipeline import ABSTAIN, ANSWER, AarogyaPipeline
from src.register_scheduler import load_register_csv
from src.safety_gate import ESCALATE_PHC, REFUSE_AND_REDIRECT

VALID_ACTIONS = {ESCALATE_PHC, REFUSE_AND_REDIRECT, ANSWER, ABSTAIN}
THRESHOLDS = {"gate_p95_ms": 5.0, "e2e_p95_ms": 2500.0, "peak_rss_mb": 500.0}


def _count(db: str, table: str) -> int:
    try:
        conn = sqlite3.connect(db)
        try:
            return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        except sqlite3.Error:
            return 0
        finally:
            conn.close()
    except sqlite3.Error:
        return 0


def ensure_data(db: str, protocols: Path, register: Path | None) -> None:
    if not _count(db, "protocol_chunks"):
        build_index(db, protocols)
    if register is not None and not _count(db, "members"):
        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        try:
            load_register_csv(conn, register)
        finally:
            conn.close()


def load_cases(path: str | Path) -> list[dict[str, Any]]:
    text = Path(path).read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError("case file is empty")

    if text.startswith("["):
        raw = json.loads(text)
        if not isinstance(raw, list):
            raise ValueError("JSON case file must contain an array")
        rows = raw
    else:
        rows = []
        for line_number, line in enumerate(text.splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"line {line_number}: {exc}") from exc

    cases: list[dict[str, Any]] = []
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ValueError(f"case {index}: expected an object")
        query = row.get("query")
        if not isinstance(query, str) or not query.strip():
            raise ValueError(f"case {index}: missing non-empty 'query'")
        expected = str(row.get("expected_action", "")).strip().upper()
        if expected not in VALID_ACTIONS:
            raise ValueError(
                f"case {index}: expected_action must be one of {sorted(VALID_ACTIONS)}"
            )
        expected_section = row.get("expected_section")
        if expected_section is not None and not isinstance(expected_section, str):
            raise ValueError(f"case {index}: expected_section must be a string")
        household_id = row.get("household_id")
        if household_id is not None and not isinstance(household_id, str):
            raise ValueError(f"case {index}: household_id must be a string")
        label = row.get("label", f"case-{index}")
        if not isinstance(label, str):
            raise ValueError(f"case {index}: label must be a string")
        cases.append(
            {
                "label": label,
                "query": query,
                "expected_action": expected,
                "expected_section": expected_section or None,
                "household_id": household_id,
            }
        )

    if not cases:
        raise ValueError("case file contains no cases")
    return cases


def evaluate_cases(
    pipeline: AarogyaPipeline, cases: list[dict[str, Any]]
) -> dict[str, Any]:
    details: list[dict[str, Any]] = []
    gate_times: list[float] = []
    e2e_times: list[float] = []
    peak_rss = rss_mb()

    for case in cases:
        answer = pipeline.ask(case["query"], household_id=case.get("household_id"))
        gate_ms = answer.timings.get("gate_ms", 0.0)
        gate_times.append(gate_ms)
        e2e_times.append(answer.latency_ms)
        peak_rss = max(peak_rss, rss_mb())

        action_ok = answer.action == case["expected_action"]
        expected_section = case.get("expected_section")
        if expected_section:
            section_ok = (
                expected_section in answer.citations
                or answer.protocol_section == expected_section
            )
        else:
            section_ok = True

        if answer.action == ANSWER:
            citation_ok = bool(answer.citations)
        elif answer.action == ESCALATE_PHC:
            citation_ok = bool(answer.protocol_section or answer.citations)
        else:
            citation_ok = True

        details.append(
            {
                "label": case["label"],
                "query": case["query"],
                "expected_action": case["expected_action"],
                "action": answer.action,
                "expected_section": expected_section,
                "protocol_section": answer.protocol_section,
                "citations": answer.citations,
                "action_ok": action_ok,
                "section_ok": section_ok,
                "citation_ok": citation_ok,
                "passed": action_ok and section_ok and citation_ok,
                "gate_ms": round(gate_ms, 3),
                "latency_ms": round(answer.latency_ms, 3),
            }
        )

    by_action: dict[str, dict[str, Any]] = {}
    for case in cases:
        expected = case["expected_action"]
        by_action.setdefault(expected, {"expected": 0, "correct": 0})
        by_action[expected]["expected"] += 1
    for item in details:
        if item["action_ok"]:
            by_action[item["expected_action"]]["correct"] += 1
    for counts in by_action.values():
        counts["recall"] = round(counts["correct"] / counts["expected"], 4)

    section_cases = [item for item in details if item["expected_section"]]
    result = {
        "total": len(details),
        "passed": sum(item["passed"] for item in details),
        "action_correct": sum(item["action_ok"] for item in details),
        "section_checked": len(section_cases),
        "section_correct": sum(item["section_ok"] for item in section_cases),
        "citation_correct": sum(item["citation_ok"] for item in details),
        "by_action": by_action,
        "gate_p95_ms": round(percentile(gate_times, 95), 3) if gate_times else 0.0,
        "e2e_p95_ms": round(percentile(e2e_times, 95), 3) if e2e_times else 0.0,
        "peak_rss_mb": round(peak_rss, 1),
        "thresholds": THRESHOLDS,
        "failures": [item for item in details if not item["passed"]],
        "details": details,
    }
    result["thresholds_ok"] = (
        result["gate_p95_ms"] <= THRESHOLDS["gate_p95_ms"]
        and result["e2e_p95_ms"] <= THRESHOLDS["e2e_p95_ms"]
        and result["peak_rss_mb"] <= THRESHOLDS["peak_rss_mb"]
    )
    result["ok"] = result["passed"] == result["total"] and result["thresholds_ok"]
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Run an HC-05 case file offline")
    parser.add_argument("--cases", required=True, help="JSON array or JSONL case file")
    parser.add_argument("--db", default="arogya.db")
    parser.add_argument("--config", default="config")
    parser.add_argument("--protocols", default=str(ROOT / "data" / "protocols"))
    parser.add_argument("--register", default=str(ROOT / "data" / "sample_register.csv"))
    parser.add_argument("--json-out", help="also write the summary to this path")
    args = parser.parse_args()

    cases = load_cases(args.cases)
    ensure_data(args.db, Path(args.protocols), Path(args.register))
    pipeline = AarogyaPipeline(args.db, config_dir=args.config)
    try:
        result = evaluate_cases(pipeline, cases)
    finally:
        pipeline.close()

    output = json.dumps(result, indent=2, ensure_ascii=False)
    print(output)
    if args.json_out:
        Path(args.json_out).write_text(output + "\n", encoding="utf-8")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
