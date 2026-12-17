"""Offline SQLite FTS5 protocol index and 500-household register store."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd

from retriever import ProtocolSection


class SQLiteProtocolStore:
    """Single-file SQLite + FTS5 store for low-RAM offline phones."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS protocol_sections (
                section_id TEXT PRIMARY KEY,
                doc_code TEXT NOT NULL,
                title TEXT NOT NULL,
                body TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS protocol_fts USING fts5(
                section_id,
                title,
                body,
                tokenize='porter unicode61'
            );
            CREATE TABLE IF NOT EXISTS sync_sms_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                recipient TEXT NOT NULL,
                payload TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'QUEUED'
            );
            """
        )
        self.conn.commit()

    def index_sections(self, sections: dict[str, ProtocolSection]) -> int:
        self.conn.execute("DELETE FROM protocol_sections")
        self.conn.execute("DELETE FROM protocol_fts")
        for sid, sec in sections.items():
            self.conn.execute(
                "INSERT INTO protocol_sections(section_id, doc_code, title, body) VALUES (?, ?, ?, ?)",
                (sid, sec.doc_code, sec.title, sec.body),
            )
            self.conn.execute(
                "INSERT INTO protocol_fts(section_id, title, body) VALUES (?, ?, ?)",
                (sid, sec.title, sec.body),
            )
        self.conn.commit()
        return len(sections)

    def fts_search(self, query_tokens: list[str], limit: int = 5) -> list[tuple[str, float]]:
        clean = [t for t in query_tokens if t.isalnum() and len(t) >= 2]
        if not clean:
            return []
        fts_query = " OR ".join(clean[:12])
        rows = self.conn.execute(
            "SELECT section_id, bm25(protocol_fts) AS rank FROM protocol_fts WHERE protocol_fts MATCH ? ORDER BY rank LIMIT ?",
            (fts_query, limit),
        ).fetchall()
        return [(r["section_id"], float(-r["rank"])) for r in rows]

    def load_register_table(self, register_csv: Path) -> int:
        df = pd.read_csv(register_csv, dtype=str, keep_default_na=False)
        df.to_sql("household_register", self.conn, if_exists="replace", index=False)
        return len(df)

    def close(self) -> None:
        self.conn.close()
