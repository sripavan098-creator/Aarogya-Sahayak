"""Referral SMS payload and offline outbox tests."""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone

import pytest

from src.sms_queue import (
    build_referral_payload,
    drain,
    enqueue_referral,
    outbox_summary,
    pending,
    sms_length,
)

WHEN = datetime(2026, 12, 3, 9, 30, tzinfo=timezone.utc)
PAYLOAD_RE = re.compile(r"^REF\|HH-0447\|MAT\|[A-Z0-9 ]+\|20261203T0930Z$")


def test_payload_format_and_length() -> None:
    payload = build_referral_payload(
        "HH-0447", "maternal", "Vaginal bleeding during pregnancy", WHEN
    )
    assert PAYLOAD_RE.match(payload.payload), payload.payload
    assert len(payload.payload) <= 160
    assert payload.encoding == "GSM-7"
    assert payload.segments == 1


def test_long_symptoms_are_truncated_but_timestamp_survives() -> None:
    symptoms = "severe chest indrawing grunting inability to feed lethargy high fever convulsions " * 5
    payload = build_referral_payload("HH-9999", "newborn", symptoms, WHEN)
    assert len(payload.payload) <= 160
    assert payload.payload.endswith("|20261203T0930Z")
    assert payload.payload.startswith("REF|HH-9999|NEO|")


def test_hindi_symptoms_use_ucs2_and_are_preserved() -> None:
    payload = build_referral_payload("HH-0001", "maternal", "गंभीर सिरदर्द और धुंधला दिखना", WHEN)
    assert payload.encoding == "UCS-2"
    assert "सिरदर्द" in payload.payload
    assert len(payload.payload) <= 160


def test_sms_length_boundaries() -> None:
    assert sms_length("a" * 160) == ("GSM-7", 160, 1)
    assert sms_length("a" * 161) == ("GSM-7", 161, 2)
    assert sms_length("{" * 80) == ("GSM-7", 160, 1)
    assert sms_length("अ" * 70) == ("UCS-2", 70, 1)
    assert sms_length("अ" * 71) == ("UCS-2", 71, 2)


def test_category_codes() -> None:
    assert build_referral_payload("HH-1", "newborn", "x", WHEN).payload.split("|")[2] == "NEO"
    assert build_referral_payload("HH-1", "child", "x", WHEN).payload.split("|")[2] == "CHILD"
    assert build_referral_payload("HH-1", "general", "x", WHEN).payload.split("|")[2] == "GEN"


def test_max_len_too_small_is_rejected() -> None:
    with pytest.raises(ValueError):
        build_referral_payload("HH-0001", "maternal", "bleeding", WHEN, max_len=30)


@pytest.fixture
def conn(tmp_path):
    connection = sqlite3.connect(tmp_path / "outbox.db")
    connection.row_factory = sqlite3.Row
    yield connection
    connection.close()


def test_same_day_duplicate_is_deduplicated(conn) -> None:
    first = enqueue_referral(conn, "HH-0447", "maternal", "Vaginal bleeding", WHEN, phone="9000000001")
    second = enqueue_referral(conn, "HH-0447", "maternal", "Vaginal bleeding", WHEN, phone="9000000001")
    assert first.deduped is False
    assert second.deduped is True
    assert second.id == first.id
    assert len(pending(conn)) == 1


def test_different_day_is_not_deduplicated(conn) -> None:
    later = datetime(2026, 12, 4, 9, 30, tzinfo=timezone.utc)
    enqueue_referral(conn, "HH-0447", "maternal", "Vaginal bleeding", WHEN)
    enqueue_referral(conn, "HH-0447", "maternal", "Vaginal bleeding", later)
    assert len(pending(conn)) == 2


def test_drain_marks_sent(conn) -> None:
    enqueue_referral(conn, "HH-1", "maternal", "Bleeding", WHEN)
    enqueue_referral(conn, "HH-2", "newborn", "Not feeding", WHEN)
    assert outbox_summary(conn)["pending"] == 2
    assert drain(conn) == 2
    assert outbox_summary(conn) == {"pending": 0, "sent": 2, "oldest_pending": None}
    assert drain(conn) == 0


def test_failed_send_stays_queued_for_retry(conn) -> None:
    enqueue_referral(conn, "HH-1", "maternal", "Bleeding", WHEN)

    def no_signal(payload: str, phone: str | None) -> None:
        raise RuntimeError("no signal")

    assert drain(conn, sender=no_signal) == 0
    row = conn.execute("SELECT status, attempts, last_error FROM sms_outbox").fetchone()
    assert row["status"] == "pending"
    assert row["attempts"] == 1
    assert "no signal" in row["last_error"]
    assert drain(conn, sender=lambda payload, phone: None) == 1
    row = conn.execute("SELECT status, attempts FROM sms_outbox").fetchone()
    assert row["status"] == "sent"
    assert row["attempts"] == 2
