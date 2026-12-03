"""Measure the offline footprint: peak RSS and CPU latency percentiles.

Run directly:
    python tests/benchmark_footprint.py --db arogya.db --iterations 100 --assert

The measurement covers the deterministic gate and the full local pipeline
(gate -> retrieval -> generation -> SMS queue). It does not load the optional
quantised SLM, so the RSS figure is the baseline the model budget is added to.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.perf import percentile, rss_mb
from src.pipeline import AarogyaPipeline

QUERIES = [
    "35 week pregnant, heavy bleeding since morning",
    "bacche ko saans lene me dikkat, pasli chal rahi",
    "newborn not feeding",
    "which antibiotic for pneumonia",
    "amoxicillin dose for a 2 year old",
    "how to prepare ORS at home",
    "ANC visit schedule",
    "immunization schedule",
    "danger signs in pregnancy",
    "what is the capital of france",
]

THRESHOLDS = {"gate_p95_ms": 5.0, "e2e_p95_ms": 2500.0, "peak_rss_mb": 500.0}


def _household(pipeline: AarogyaPipeline) -> str | None:
    try:
        row = pipeline.conn.execute("SELECT household_id FROM households LIMIT 1").fetchone()
    except Exception:  # noqa: BLE001 - register is optional for the benchmark
        return None
    return row["household_id"] if row else None


def run_benchmark(pipeline: AarogyaPipeline, iterations: int = 100, warmup: int = 10) -> dict:
    household = _household(pipeline)
    for index in range(warmup):
        query = QUERIES[index % len(QUERIES)]
        pipeline.gate.evaluate(query)
        pipeline.ask(query, household_id=household if index % 3 == 0 else None)

    gate_times: list[float] = []
    e2e_times: list[float] = []
    peak_rss = rss_mb()
    for index in range(iterations):
        for query in QUERIES:
            gate_times.append(pipeline.gate.evaluate(query).latency_ms)
            answer = pipeline.ask(query, household_id=household if query.startswith("35 week") else None)
            e2e_times.append(answer.latency_ms)
            peak_rss = max(peak_rss, rss_mb())

    results = {
        "iterations": iterations,
        "queries_per_iteration": len(QUERIES),
        "total_requests": iterations * len(QUERIES),
        "gate_p50_ms": round(percentile(gate_times, 50), 3),
        "gate_p95_ms": round(percentile(gate_times, 95), 3),
        "gate_p99_ms": round(percentile(gate_times, 99), 3),
        "gate_max_ms": round(max(gate_times), 3),
        "e2e_p50_ms": round(percentile(e2e_times, 50), 3),
        "e2e_p95_ms": round(percentile(e2e_times, 95), 3),
        "e2e_p99_ms": round(percentile(e2e_times, 99), 3),
        "e2e_max_ms": round(max(e2e_times), 3),
        "peak_rss_mb": round(peak_rss, 1),
        "rss_after_mb": round(rss_mb(), 1),
        "thresholds": THRESHOLDS,
    }
    results["passed"] = (
        results["gate_p95_ms"] <= THRESHOLDS["gate_p95_ms"]
        and results["e2e_p95_ms"] <= THRESHOLDS["e2e_p95_ms"]
        and results["peak_rss_mb"] <= THRESHOLDS["peak_rss_mb"]
    )
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure offline RAM and latency")
    parser.add_argument("--db", default="arogya.db")
    parser.add_argument("--config", default="config")
    parser.add_argument("--iterations", type=int, default=100)
    parser.add_argument("--assert", dest="assert_thresholds", action="store_true")
    args = parser.parse_args()

    pipeline = AarogyaPipeline(args.db, config_dir=args.config)
    results = run_benchmark(pipeline, iterations=args.iterations)
    pipeline.close()
    print(json.dumps(results, indent=2))
    if args.assert_thresholds and not results["passed"]:
        print("Footprint thresholds failed.", file=sys.stderr)
        return 1
    if args.assert_thresholds:
        print("All footprint thresholds passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
