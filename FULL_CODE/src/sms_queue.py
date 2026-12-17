"""Offline 160-char token-packed 2G SMS protocol with checksum and idempotent queue."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone

from sqlite_store import SQLiteProtocolStore


def _checksum_2char(payload_body: str) -> str:
    return hashlib.sha1(payload_body.encode("utf-8")).hexdigest()[:2].upper()


def pack_2g_sms(
    household_id: str,
    section_id: str,
    risk_tags: str,
    age_or_gest: str = "",
    max_len: int = 160,
) -> str:
    """Pack urgent referral into <=160-char pipe-delimited packet with 2-char checksum."""
    hh = (household_id or "HH000").strip().upper()[:12]
    sec = (section_id or "ESC-1.1").strip().upper()[:10]
    age = (age_or_gest or "NA").strip().upper()[:10]
    clean_tags = "+".join(risk_tags.upper().split())[:90]
    body = f"R|{hh}|{age}|{sec}|{clean_tags}"
    chk = _checksum_2char(body)
    pkt = f"{body}|{chk}"
    if len(pkt) > max_len:
        trim_len = max_len - len(f"R|{hh}|{age}|{sec}||{chk}")
        body = f"R|{hh}|{age}|{sec}|{clean_tags[:max(4, trim_len)]}"
        pkt = f"{body}|{ _checksum_2char(body) }"
    return pkt


def verify_2g_sms(packet: str) -> bool:
    """Verify 2-char checksum on a received 2G SMS packet."""
    if "|" not in packet:
        return False
    body, chk = packet.rsplit("|", 1)
    return len(chk) == 2 and _checksum_2char(body) == chk


def format_referral_sms(section_id: str, summary_tags: str, urgency: str = "URGENT", max_len: int = 160) -> str:
    return pack_2g_sms("HH-GEN", section_id, summary_tags, urgency, max_len=max_len)


class OfflineSMSQueue:
    """Idempotent SQLite-backed queue for <=160-char 2G referral SMS packets."""

    def __init__(self, store: SQLiteProtocolStore):
        self.store = store

    def enqueue(
        self,
        recipient: str,
        section_id: str,
        summary_tags: str,
        household_id: str = "HH-GEN",
        age_or_gest: str = "URGENT",
    ) -> dict:
        payload = pack_2g_sms(household_id, section_id, summary_tags, age_or_gest)
        existing = self.store.conn.execute(
            "SELECT id, recipient, payload, status FROM sync_sms_queue WHERE payload = ? AND status IN ('QUEUED', 'SYNCED')",
            (payload,),
        ).fetchone()
        if existing:
            return dict(existing)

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

    def acknowledge(self, sms_id: int) -> bool:
        cur = self.store.conn.execute("UPDATE sync_sms_queue SET status='ACKED' WHERE id=? AND status!='ACKED'", (sms_id,))
        self.store.conn.commit()
        return cur.rowcount > 0

    def flush_when_connected(self) -> int:
        cur = self.store.conn.execute("UPDATE sync_sms_queue SET status='SYNCED' WHERE status='QUEUED'")
        self.store.conn.commit()
        return cur.rowcount
