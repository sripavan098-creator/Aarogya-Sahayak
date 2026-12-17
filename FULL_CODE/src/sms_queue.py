"""Offline 160-char 2G SMS referral formatter and sync-when-connected queue."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlite_store import SQLiteProtocolStore


def format_referral_sms(
    section_id: str,
    summary_tags: str,
    urgency: str = "URGENT",
    max_len: int = 160,
) -> str:
    clean_tags = "+".join(summary_tags.upper().split())[:80]
    msg = f"REF|{section_id}|{clean_tags}|{urgency}|CALL_108_102"
    return msg[:max_len]


class OfflineSMSQueue:
    """Queues <=160-char referral SMS payloads in SQLite for 2G sync."""

    def __init__(self, store: SQLiteProtocolStore):
        self.store = store

    def enqueue(self, recipient: str, section_id: str, summary_tags: str) -> dict:
        payload = format_referral_sms(section_id, summary_tags)
        now = datetime.now(timezone.utc).isoformat()
        cur = self.store.conn.execute(
            "INSERT INTO sync_sms_queue(created_at, recipient, payload, status) VALUES (?, ?, ?, 'QUEUED')",
            (now, recipient, payload),
        )
        self.store.conn.commit()
        return {"id": cur.lastrowid, "recipient": recipient, "payload": payload, "status": "QUEUED"}

    def list_pending(self) -> list[dict]:
        rows = self.store.conn.execute(
            "SELECT id, created_at, recipient, payload, status FROM sync_sms_queue WHERE status='QUEUED' ORDER BY id"
        ).fetchall()
        return [dict(r) for r in rows]

    def flush_when_connected(self) -> int:
        cur = self.store.conn.execute("UPDATE sync_sms_queue SET status='SYNCED' WHERE status='QUEUED'")
        self.store.conn.commit()
        return cur.rowcount
