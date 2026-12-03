"""Footprint gate inside pytest, so CI fails on a latency or RAM regression."""

from __future__ import annotations

from src.pipeline import AarogyaPipeline
from tests.benchmark_footprint import run_benchmark


def test_footprint_thresholds(pipeline: AarogyaPipeline) -> None:
    results = run_benchmark(pipeline, iterations=2, warmup=1)
    assert results["gate_p95_ms"] <= 5.0
    assert results["e2e_p95_ms"] <= 2500.0
    assert results["peak_rss_mb"] <= 500.0
    assert results["passed"] is True


def test_benchmark_reports_expected_fields(pipeline: AarogyaPipeline) -> None:
    results = run_benchmark(pipeline, iterations=1, warmup=0)
    for key in (
        "gate_p50_ms",
        "gate_p95_ms",
        "e2e_p50_ms",
        "e2e_p95_ms",
        "peak_rss_mb",
        "total_requests",
        "passed",
    ):
        assert key in results
