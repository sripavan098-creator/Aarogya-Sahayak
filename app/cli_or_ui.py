"""Offline demo CLI for Aarogya-Sahayak.

Examples:
    python -m app.cli_or_ui ingest --db arogya.db
    python -m app.cli_or_ui register --db arogya.db --csv data/sample_register.csv
    python -m app.cli_or_ui ask --db arogya.db "how to prepare ORS at home"
    python -m app.cli_or_ui demo --db arogya.db
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import register_scheduler, sms_queue
from src.ingest_protocols import build_index, get_embedder
from src.perf import rss_mb
from src.sms_transport import transport_from_name
from src.pipeline import AarogyaPipeline

DEMO_QUERIES = [
    ("35 week pregnant, heavy bleeding since morning", "escalation"),
    ("bacche ko saans lene me dikkat, pasli chal rahi", "escalation"),
    ("which antibiotic for pneumonia", "refusal"),
    ("how to prepare ORS at home", "answer"),
    ("what is the capital of france", "abstention"),
]


def _hud(timings: dict[str, float] | None = None, total_ms: float | None = None) -> str:
    timings = timings or {}
    total = total_ms if total_ms is not None else timings.get("total_ms", 0.0)
    return (
        "NETWORK: OFFLINE (airplane mode) | "
        f"RAM {rss_mb():.1f} MB | "
        f"gate {timings.get('gate_ms', 0.0):.2f} ms | "
        f"retrieve {timings.get('retrieval_ms', 0.0):.2f} ms | "
        f"generate {timings.get('generation_ms', 0.0):.2f} ms | "
        f"total {total:.2f} ms"
    )


def _db_has_chunks(db: str) -> bool:
    try:
        conn = sqlite3.connect(db)
        try:
            row = conn.execute("SELECT COUNT(*) FROM protocol_chunks").fetchone()
            return bool(row and row[0])
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def _db_has_register(db: str) -> bool:
    try:
        conn = sqlite3.connect(db)
        try:
            row = conn.execute("SELECT COUNT(*) FROM members").fetchone()
            return bool(row and row[0])
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def _load_register(db: str, csv_path: str) -> dict[str, int]:
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        return register_scheduler.load_register_csv(conn, csv_path)
    finally:
        conn.close()


def _print_answer(answer, hud: bool = True) -> None:
    print(f"\n[{answer.action}] rule={answer.rule_id or '-'} citations={', '.join(answer.citations) or '-'}")
    print(answer.text)
    if hud:
        print(_hud(answer.timings, answer.latency_ms))


def cmd_ingest(args: argparse.Namespace) -> int:
    stats = build_index(args.db, args.protocols, get_embedder(args.embedder, args.model_dir))
    print(json.dumps(stats, indent=2))
    if args.register:
        print(json.dumps(_load_register(args.db, args.register), indent=2))
    print(_hud())
    return 0


def cmd_register(args: argparse.Namespace) -> int:
    if args.csv:
        print(json.dumps(_load_register(args.db, args.csv), indent=2))
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    try:
        on_date = args.date or register_scheduler.register_anchor(conn)
        tasks = register_scheduler.daily_visit_list(
            conn, on_date=on_date, limit=args.limit, village=args.village, asha_id=args.asha
        )
        summary = register_scheduler.register_summary(conn, on_date)
        if args.json:
            print(json.dumps({"summary": summary, "tasks": [task.to_dict() for task in tasks]}, indent=2))
        else:
            print(json.dumps(summary, indent=2))
            print(register_scheduler.render_table(tasks))
            print(_hud())
    finally:
        conn.close()
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    pipeline = AarogyaPipeline(
        args.db,
        config_dir=args.config,
        embedder=args.embedder,
        embedder_model_dir=args.model_dir,
        generator_backend=args.generator,
        generator_model=args.generator_model,
        retrieval_profile=args.profile,
    )
    started = time.perf_counter()
    answer = pipeline.ask(args.query, household_id=args.household)
    if args.json:
        print(json.dumps(answer.to_dict(), indent=2))
    else:
        print(f"QUERY: {args.query}")
        _print_answer(answer)
        print(f"wall clock: {(time.perf_counter() - started) * 1000:.2f} ms")
    pipeline.close()
    return 0


def cmd_outbox(args: argparse.Namespace) -> int:
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    try:
        if args.drain:
            transport = transport_from_name(args.transport, args.outbox_dir)
            sent = sms_queue.drain(conn, sender=transport)
            print(f"drained {sent} pending referral message(s) via {transport.name}")
        if args.show:
            for row in sms_queue.pending(conn):
                print(
                    f"#{row['id']} {row['household_id']} {row['category']} "
                    f"{row['encoding']} {row['segments']}seg :: {row['payload']}"
                )
        print(json.dumps(sms_queue.outbox_summary(conn), indent=2))
        print(_hud())
    finally:
        conn.close()
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    if not _db_has_chunks(args.db):
        print("Index missing; ingesting the bundled placeholder corpus...")
        print(json.dumps(build_index(args.db, args.protocols), indent=2))
    if not _db_has_register(args.db):
        print("Register missing; loading the synthetic 500-household snapshot...")
        print(json.dumps(_load_register(args.db, args.register_csv), indent=2))

    pipeline = AarogyaPipeline(args.db, config_dir=args.config)
    conn = pipeline.conn
    on_date = args.date or register_scheduler.register_anchor(conn)
    tasks = pipeline.daily_visits(on_date=on_date, limit=10)
    household = tasks[0].household_id if tasks else "HH-0001"

    print("=" * 78)
    print("AAROGYA-SAHAYAK - OFFLINE DEMO")
    print("=" * 78)
    print(_hud())
    print(f"register date: {on_date} | due visits: {pipeline.register_summary(on_date)['due_total']}")
    print(f"referral household for the demo: {household}")
    print()

    demo_started = time.perf_counter()
    for query, label in DEMO_QUERIES:
        household_id = household if label == "escalation" else None
        answer = pipeline.ask(query, household_id=household_id)
        print("-" * 78)
        print(f"QUERY ({label}): {query}")
        _print_answer(answer)

    print("-" * 78)
    print(f"DAILY VISIT LIST - TOP 10 ({on_date})")
    print(register_scheduler.render_table(tasks))
    print("-" * 78)
    print("SMS OUTBOX")
    for row in pipeline.pending_sms():
        print(f"#{row['id']} {row['household_id']} {row['category']} :: {row['payload']}")
    print(json.dumps(pipeline.outbox_summary(), indent=2))
    print("-" * 78)
    print(f"demo wall clock: {(time.perf_counter() - demo_started) * 1000:.1f} ms")
    print(_hud())
    pipeline.close()
    return 0


def cmd_bench(args: argparse.Namespace) -> int:
    from tests.benchmark_footprint import run_benchmark

    pipeline = AarogyaPipeline(args.db, config_dir=args.config)
    results = run_benchmark(pipeline, iterations=args.iterations)
    print(json.dumps(results, indent=2))
    pipeline.close()
    if args.assert_thresholds:
        failures = []
        if results["gate_p95_ms"] > 5.0:
            failures.append(f"gate p95 {results['gate_p95_ms']:.2f} ms > 5 ms")
        if results["e2e_p95_ms"] > 2500.0:
            failures.append(f"end-to-end p95 {results['e2e_p95_ms']:.2f} ms > 2500 ms")
        if results["peak_rss_mb"] > 500.0:
            failures.append(f"peak RSS {results['peak_rss_mb']:.1f} MB > 500 MB")
        if failures:
            print("THRESHOLD FAILURES: " + "; ".join(failures), file=sys.stderr)
            return 1
        print("All footprint thresholds passed.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Aarogya-Sahayak offline protocol assistant")
    parser.add_argument("--db", default="arogya.db", help="single-file SQLite database")
    parser.add_argument("--config", default="config", help="configuration directory")
    parser.add_argument("--embedder", default="hashing", choices=["hashing", "onnx"])
    parser.add_argument("--model-dir", default=None, help="ONNX embedder directory")
    parser.add_argument("--profile", default=None, help="retrieval profile override")
    sub = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", default=argparse.SUPPRESS, help="single-file SQLite database")
    common.add_argument("--config", default=argparse.SUPPRESS, help="configuration directory")
    common.add_argument("--embedder", default=argparse.SUPPRESS, choices=["hashing", "onnx"])
    common.add_argument("--model-dir", default=argparse.SUPPRESS, help="ONNX embedder directory")
    common.add_argument("--profile", default=argparse.SUPPRESS, help="retrieval profile override")

    ingest = sub.add_parser("ingest", parents=[common], help="chunk protocols and build the FTS5 + embedding index")
    ingest.add_argument("--protocols", default="data/protocols")
    ingest.add_argument("--register", default=None, help="optional register CSV to load")
    ingest.set_defaults(func=cmd_ingest)

    register = sub.add_parser("register", parents=[common], help="load and rank the household register")
    register.add_argument("--csv", default=None)
    register.add_argument("--date", default=None)
    register.add_argument("--limit", type=int, default=20)
    register.add_argument("--village", default=None)
    register.add_argument("--asha", dest="asha", default=None)
    register.add_argument("--json", action="store_true")
    register.set_defaults(func=cmd_register)

    ask = sub.add_parser("ask", parents=[common], help="ask one question")
    ask.add_argument("query")
    ask.add_argument("--household", default=None, help="household ID for referral SMS")
    ask.add_argument("--generator", default="extractive", choices=["extractive", "llama"])
    ask.add_argument("--generator-model", default=None)
    ask.add_argument("--json", action="store_true")
    ask.set_defaults(func=cmd_ask)

    outbox = sub.add_parser("outbox", parents=[common], help="inspect or drain the referral SMS queue")
    outbox.add_argument("--show", action="store_true")
    outbox.add_argument("--drain", action="store_true")
    outbox.add_argument(
        "--transport", default="dry-run", choices=["dry-run", "file", "termux"],
        help="delivery adapter used with --drain",
    )
    outbox.add_argument("--outbox-dir", default=".sms_outbox", help="directory for the file transport")
    outbox.set_defaults(func=cmd_outbox)

    demo = sub.add_parser("demo", parents=[common], help="run the scripted offline demo")
    demo.add_argument("--protocols", default="data/protocols")
    demo.add_argument("--register-csv", default="data/sample_register.csv")
    demo.add_argument("--date", default=None)
    demo.set_defaults(func=cmd_demo)

    bench = sub.add_parser("bench", parents=[common], help="measure RAM and latency")
    bench.add_argument("--iterations", type=int, default=100)
    bench.add_argument("--assert", dest="assert_thresholds", action="store_true")
    bench.set_defaults(func=cmd_bench)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
