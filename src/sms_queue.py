"""Offline referral SMS: compact GSM-7 payloads and a durable outbox.

The payload format is fixed by the HC-05 brief::

    REF|<HH_ID>|<CATEGORY>|<SYMPTOMS>|<TIMESTAMP>

The queue is a SQLite table. Android WorkManager (or any sender) drains it when
connectivity returns. A same-day duplicate for the same household and category
is de-duplicated so a repeated tap cannot spam the PHC.
"""

from __future__ import annotations

import hashlib
import math
import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

GSM7_BASIC = set(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?¡"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)
GSM7_EXTENSION = set("^{}\\[~]|€")
CATEGORY_CODES = {
    "maternal": "MAT",
    "newborn": "NEO",
    "child": "CHILD",
    "immunization": "IMM",
    "general": "GEN",
    "ncd": "NCD",
}
ABBREVIATIONS = {
    "CONVULSIONS": "CONVUL",
    "CONVULSION": "CONVUL",
    "UNRESPONSIVE": "UNRESP",
    "UNCONSCIOUS": "UNCONS",
    "HYPERTENSION": "HTN",
    "HYPOTHERMIA": "HYPOTHERM",
    "MALNUTRITION": "MALNUT",
    "DEHYDRATION": "DEHYD",
    "IMMUNIZATION": "IMM",
    "RESPIRATORY": "RESP",
    "DIFFICULTY": "DIFF",
    "BREATHING": "BREATH",
    "ABDOMINAL": "ABDO",
    "EXCESSIVE": "EXCESS",
    "PREGNANCY": "PREG",
    "PREGNANT": "PREG",
    "BLEEDING": "BLEED",
    "VAGINAL": "VAG",
    "SEVERE": "SEV",
    "NEWBORN": "NEO",
    "JAUNDICE": "JAUND",
    "UMBILICAL": "UMBIL",
    "MOVEMENT": "MOVE",
    "INFECTION": "INFECT",
    "FEEDING": "FEED",
    "DIABETES": "DM",
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS sms_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    household_id TEXT NOT NULL,
    phone TEXT,
    category TEXT NOT NULL,
    payload TEXT NOT NULL,
    encoding TEXT NOT NULL,
    segments INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    dedupe_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    sent_at TEXT,
    last_error TEXT
);
CREATE INDEX IF NOT EXISTS idx_sms_status ON sms_outbox(status, id);
"""


@dataclass(frozen=True)
class SmsPayload:
    payload: str
    encoding: str
    length: int
    segments: int


@dataclass(frozen=True)
class QueuedSms:
    id: int
    payload: str
    encoding: str
    segments: int
    deduped: bool


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def sms_length(text: str) -> tuple[str, int, int]:
    """Return (encoding, encoded length, segment count)."""
    if all(char in GSM7_BASIC or char in GSM7_EXTENSION for char in text):
        length = sum(2 if char in GSM7_EXTENSION else 1 for char in text)
        segments = 1 if length <= 160 else math.ceil(length / 153)
        return "GSM-7", length, segments
    length = len(text)
    segments = 1 if length <= 70 else math.ceil(length / 67)
    return "UCS-2", length, segments


def _ascii(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


def compact_symptoms(text: str, budget: int) -> str:
    folded = _ascii(text)
    if not re.search(r"[A-Za-z0-9]", folded) and text.strip():
        native = re.sub(r"\s+", " ", text).strip()
        return native[:budget].rstrip() if len(native) > budget else native
    text = folded.upper()
    text = re.sub(r"[^A-Z0-9 ]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    for full, short in sorted(ABBREVIATIONS.items(), key=lambda item: len(item[0]), reverse=True):
        text = re.sub(rf"\b{full}\b", short, text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= budget:
        return text
    cut = text[:budget]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" |") or text[:budget].rstrip(" |")


def build_referral_payload(
    household_id: str,
    category: str,
    symptoms: str,
    timestamp: datetime | None = None,
    max_len: int = 160,
) -> SmsPayload:
    timestamp = timestamp or datetime.now(timezone.utc)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    stamp = timestamp.astimezone(timezone.utc).strftime("%Y%m%dT%H%MZ")
    hh = re.sub(r"[^A-Za-z0-9_-]", "-", household_id)[:16] or "HH-UNKNOWN"
    cat = CATEGORY_CODES.get(category.lower(), "GEN")
    prefix = f"REF|{hh}|{cat}|"
    suffix = f"|{stamp}"
    budget = max_len - len(prefix) - len(suffix)
    if budget < 8:
        raise ValueError("max_len is too small for the referral payload")
    body = compact_symptoms(symptoms, budget) or "UNSPECIFIED"
    payload = f"{prefix}{body}{suffix}"
    if len(payload) > max_len:
        payload = payload[: max_len - 1] + "Z"
    encoding, length, segments = sms_length(payload)
    return SmsPayload(payload=payload, encoding=encoding, length=length, segments=segments)


def enqueue_referral(
    conn: sqlite3.Connection,
    household_id: str,
    category: str,
    symptoms: str,
    timestamp: datetime | None = None,
    phone: str | None = None,
    max_len: int = 160,
) -> QueuedSms:
    payload = build_referral_payload(household_id, category, symptoms, timestamp, max_len)
    timestamp = timestamp or datetime.now(timezone.utc)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    day = timestamp.astimezone(timezone.utc).date().isoformat()
    dedupe_key = hashlib.sha1(
        f"{household_id}|{category}|{payload.payload.split('|')[3]}|{day}".encode("utf-8")
    ).hexdigest()[:20]

    ensure_schema(conn)
    with conn:
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO sms_outbox
                (household_id, phone, category, payload, encoding, segments, status, dedupe_key, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)
            """,
            (
                household_id,
                phone,
                category,
                payload.payload,
                payload.encoding,
                payload.segments,
                dedupe_key,
                timestamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            ),
        )
        if cursor.rowcount == 0:
            row = conn.execute(
                "SELECT id, payload, encoding, segments FROM sms_outbox WHERE dedupe_key = ?",
                (dedupe_key,),
            ).fetchone()
            return QueuedSms(
                id=row["id"], payload=row["payload"], encoding=row["encoding"], segments=row["segments"], deduped=True
            )
        return QueuedSms(
            id=cursor.lastrowid,
            payload=payload.payload,
            encoding=payload.encoding,
            segments=payload.segments,
            deduped=False,
        )


def pending(conn: sqlite3.Connection, limit: int | None = None) -> list[sqlite3.Row]:
    ensure_schema(conn)
    sql = "SELECT * FROM sms_outbox WHERE status = 'pending' ORDER BY id"
    params: tuple = ()
    if limit:
        sql += " LIMIT ?"
        params = (limit,)
    return conn.execute(sql, params).fetchall()


def mark_sent(conn: sqlite3.Connection, sms_id: int) -> None:
    with conn:
        conn.execute(
            "UPDATE sms_outbox SET status='sent', sent_at=?, attempts=attempts+1, last_error=NULL WHERE id=?",
            (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), sms_id),
        )


def _deliver(sender: Any, payload: str, phone: str | None) -> None:
    if hasattr(sender, "send"):
        result = sender.send(payload, phone)
        if not getattr(result, "ok", True):
            raise RuntimeError(getattr(result, "detail", "SMS transport failed"))
        return
    sender(payload, phone)


def drain(
    conn: sqlite3.Connection,
    sender: Any | None = None,
    limit: int | None = None,
) -> int:
    """Send pending messages; return the number sent.

    ``sender`` is the transport adapter (WorkManager, HTTP, serial modem). When
    it is omitted the call simulates a successful send, which is useful in the
    offline demo and tests.
    """
    sent = 0
    for row in pending(conn, limit=limit):
        try:
            if sender is not None:
                _deliver(sender, row["payload"], row["phone"])
            mark_sent(conn, row["id"])
            sent += 1
        except Exception as exc:  # noqa: BLE001 - keep the message queued for retry
            with conn:
                conn.execute(
                    "UPDATE sms_outbox SET attempts=attempts+1, last_error=? WHERE id=?",
                    (str(exc)[:200], row["id"]),
                )
    return sent


def outbox_summary(conn: sqlite3.Connection) -> dict[str, object]:
    ensure_schema(conn)
    rows = conn.execute(
        "SELECT status, COUNT(*) AS count FROM sms_outbox GROUP BY status"
    ).fetchall()
    counts = {row["status"]: row["count"] for row in rows}
    oldest = conn.execute(
        "SELECT MIN(created_at) FROM sms_outbox WHERE status='pending'"
    ).fetchone()[0]
    return {
        "pending": counts.get("pending", 0),
        "sent": counts.get("sent", 0),
        "oldest_pending": oldest,
    }
