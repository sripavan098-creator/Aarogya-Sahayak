"""Transport adapter tests using real files and a real subprocess."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app import cli_or_ui
from src import sms_queue
from src.sms_transport import (
    DryRunTransport,
    FileDropTransport,
    TermuxSmsTransport,
    transport_from_name,
)

WHEN = datetime(2026, 12, 3, 9, 30, tzinfo=timezone.utc)
PAYLOAD = "REF|HH-0001|MAT|VAG BLEEDING|20261203T0930Z"


def _conn(tmp_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(tmp_path / "outbox.db")
    conn.row_factory = sqlite3.Row
    return conn


def test_dry_run_records_messages() -> None:
    transport = DryRunTransport()
    assert transport.send(PAYLOAD, "9000000001").ok
    assert transport.send(PAYLOAD, None).ok
    assert transport.sent == [("9000000001", PAYLOAD), (None, PAYLOAD)]


def test_file_drop_writes_one_json_file(tmp_path: Path) -> None:
    transport = FileDropTransport(tmp_path / "drop")
    result = transport.send(PAYLOAD, "9000000001")
    assert result.ok
    files = list((tmp_path / "drop").glob("*.json"))
    assert len(files) == 1
    data = json.loads(files[0].read_text(encoding="utf-8"))
    assert data["phone"] == "9000000001"
    assert data["payload"] == PAYLOAD
    assert data["created_at"]


def test_termux_success_with_fake_binary(tmp_path: Path) -> None:
    captured = tmp_path / "sent.txt"
    script = tmp_path / "termux-sms-send"
    script.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {captured}\nexit 0\n', encoding="utf-8")
    script.chmod(0o755)

    transport = TermuxSmsTransport(binary=str(script))
    result = transport.send(PAYLOAD, "9000000001")
    assert result.ok
    lines = captured.read_text(encoding="utf-8").splitlines()
    assert lines == ["-n", "9000000001", PAYLOAD]


def test_termux_failure_keeps_message_pending(tmp_path: Path) -> None:
    script = tmp_path / "termux-sms-send"
    script.write_text('#!/bin/sh\necho "no signal" >&2\nexit 1\n', encoding="utf-8")
    script.chmod(0o755)
    transport = TermuxSmsTransport(binary=str(script))

    conn = _conn(tmp_path)
    try:
        sms_queue.enqueue_referral(
            conn, "HH-0001", "maternal", "Vaginal bleeding", WHEN, phone="9000000001"
        )
        assert sms_queue.drain(conn, sender=transport) == 0
        row = conn.execute("SELECT status, attempts, last_error FROM sms_outbox").fetchone()
        assert row["status"] == "pending"
        assert row["attempts"] == 1
        assert "no signal" in row["last_error"]
    finally:
        conn.close()


def test_termux_missing_phone_is_a_failure() -> None:
    result = TermuxSmsTransport().send(PAYLOAD, None)
    assert result.ok is False
    assert "phone" in result.detail.lower()


def test_transport_factory(tmp_path: Path) -> None:
    assert transport_from_name("dry-run").name == "dry-run"
    assert transport_from_name("file", tmp_path).name == "file-drop"
    assert transport_from_name("termux").name == "termux"
    with pytest.raises(ValueError):
        transport_from_name("carrier-pigeon")


def test_cli_outbox_file_transport(tmp_path: Path) -> None:
    db = tmp_path / "cli.db"
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        sms_queue.enqueue_referral(conn, "HH-0001", "maternal", "Vaginal bleeding", WHEN)
    finally:
        conn.close()

    outbox_dir = tmp_path / "drop"
    code = cli_or_ui.main(
        [
            "--db", str(db),
            "outbox",
            "--drain",
            "--transport", "file",
            "--outbox-dir", str(outbox_dir),
        ]
    )
    assert code == 0
    files = list(outbox_dir.glob("*.json"))
    assert len(files) == 1
    assert json.loads(files[0].read_text(encoding="utf-8"))["payload"].startswith("REF|HH-0001|MAT|")
