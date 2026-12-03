"""End-to-end offline orchestrator.

Safety gate first. If it escalates, the model is never loaded: the answer is a
deterministic referral, and a compact SMS is queued. If the gate refuses, the
request is redirected to the PHC Medical Officer. Only an allowed question
reaches retrieval and generation. Every response carries a protocol citation
and is written to a local audit table.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from . import register_scheduler, sms_queue
from .generator import GeneratedAnswer, GroundedGenerator
from .ingest_protocols import connect, get_embedder
from .retriever import RetrievalResult, Retriever
from .safety_gate import ESCALATE_PHC, REFUSE_AND_REDIRECT, SafetyDecision, SafetyGate

ANSWER = "ANSWER"
ABSTAIN = "ABSTAIN"

AUDIT_SCHEMA = """
CREATE TABLE IF NOT EXISTS qa_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    query TEXT NOT NULL,
    action TEXT NOT NULL,
    rule_id TEXT,
    section_ids TEXT,
    sms_id INTEGER,
    latency_ms REAL,
    timings TEXT
);
"""


@dataclass
class PipelineAnswer:
    action: str
    text: str
    citations: list[str]
    rule_id: str | None = None
    protocol_section: str | None = None
    household_id: str | None = None
    sms: sms_queue.QueuedSms | None = None
    latency_ms: float = 0.0
    timings: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "text": self.text,
            "citations": self.citations,
            "rule_id": self.rule_id,
            "protocol_section": self.protocol_section,
            "household_id": self.household_id,
            "sms": None
            if self.sms is None
            else {
                "id": self.sms.id,
                "payload": self.sms.payload,
                "encoding": self.sms.encoding,
                "segments": self.sms.segments,
                "deduped": self.sms.deduped,
            },
            "latency_ms": round(self.latency_ms, 3),
            "timings": {key: round(value, 3) for key, value in self.timings.items()},
        }


class AarogyaPipeline:
    def __init__(
        self,
        db_path: str | Path = "arogya.db",
        config_dir: str | Path = "config",
        embedder: str = "hashing",
        embedder_model_dir: str | Path | None = None,
        generator_backend: str = "extractive",
        generator_model: str | None = None,
        retrieval_profile: str | None = None,
        max_answer_sentences: int = 3,
    ) -> None:
        self.db_path = str(db_path)
        config_dir = Path(config_dir)
        self.gate = SafetyGate(config_dir)
        self.retriever = Retriever(
            self.db_path,
            embedder=get_embedder(embedder, embedder_model_dir),
            config_path=config_dir / "retrieval.json",
            profile=retrieval_profile,
            normalizer=self.gate,
        )
        self.generator = GroundedGenerator(
            backend=generator_backend,
            model_path=generator_model,
            max_sentences=max_answer_sentences,
        )
        self.conn = connect(self.db_path)
        register_scheduler.init_register_schema(self.conn)
        sms_queue.ensure_schema(self.conn)
        self.conn.executescript(AUDIT_SCHEMA)

    # -------------------------------------------------------------------- public
    def ask(
        self,
        query: str,
        household_id: str | None = None,
        now: datetime | None = None,
    ) -> PipelineAnswer:
        started = time.perf_counter()
        decision = self.gate.evaluate(query)
        gate_ms = (time.perf_counter() - started) * 1000.0
        retrieval: RetrievalResult | None = None
        sms: sms_queue.QueuedSms | None = None
        generation_started = time.perf_counter()

        if decision.escalates:
            hit = self.retriever.get_by_section(decision.protocol_section or "")
            generated = self.generator.escalation_answer(decision, hit)
            if household_id:
                phone = self._household_phone(household_id)
                sms = sms_queue.enqueue_referral(
                    self.conn,
                    household_id=household_id,
                    category=decision.category or "general",
                    symptoms=decision.label or "danger sign",
                    timestamp=now,
                    phone=phone,
                )
                state = "already queued" if sms.deduped else "queued"
                generated.text += (
                    f"\n\nReferral SMS {state} offline (id {sms.id}, {sms.encoding}, "
                    f"{sms.segments} segment(s)). It sends automatically when 2G returns."
                )
            else:
                generated.text += "\n\nNo household ID supplied, so no referral SMS was queued."
            action = ESCALATE_PHC
        elif decision.refuses:
            generated = self.generator.refusal_answer(decision, self.gate.redirect_message)
            action = REFUSE_AND_REDIRECT
        else:
            retrieval = self.retriever.search(query)
            if retrieval.abstained:
                generated = self.generator.abstention_answer(retrieval)
                action = ABSTAIN
            else:
                generated = self.generator.generate(query, retrieval)
                action = ANSWER

        generation_ms = (time.perf_counter() - generation_started) * 1000.0
        total_ms = (time.perf_counter() - started) * 1000.0
        timings = {
            "gate_ms": gate_ms,
            "retrieval_ms": retrieval.latency_ms if retrieval is not None else 0.0,
            "generation_ms": generation_ms,
            "total_ms": total_ms,
        }
        answer = PipelineAnswer(
            action=action,
            text=generated.text,
            citations=generated.citations,
            rule_id=decision.rule_id,
            protocol_section=decision.protocol_section,
            household_id=household_id,
            sms=sms,
            latency_ms=total_ms,
            timings=timings,
        )
        self._audit(query, decision, answer, generated)
        return answer

    def daily_visits(
        self,
        on_date: str | date | None = None,
        limit: int | None = None,
        village: str | None = None,
        asha_id: str | None = None,
    ) -> list[register_scheduler.VisitTask]:
        return register_scheduler.daily_visit_list(
            self.conn, on_date=on_date, limit=limit, village=village, asha_id=asha_id
        )

    def register_summary(self, on_date: str | None = None) -> dict[str, Any]:
        return register_scheduler.register_summary(self.conn, on_date)

    def pending_sms(self, limit: int | None = None) -> list[sqlite3.Row]:
        return sms_queue.pending(self.conn, limit=limit)

    def drain_sms(self, sender=None, limit: int | None = None) -> int:
        return sms_queue.drain(self.conn, sender=sender, limit=limit)

    def outbox_summary(self) -> dict[str, object]:
        return sms_queue.outbox_summary(self.conn)

    def stats(self) -> dict[str, Any]:
        return {
            "db_path": self.db_path,
            "retrieval": self.retriever.stats(),
            "generator": self.generator.backend,
            "danger_signs_version": self.gate.danger_version,
            "audit_rows": self.conn.execute("SELECT COUNT(*) FROM qa_audit").fetchone()[0],
        }

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------------- private
    def _household_phone(self, household_id: str) -> str | None:
        try:
            row = self.conn.execute(
                "SELECT phone FROM households WHERE household_id = ?", (household_id,)
            ).fetchone()
        except sqlite3.OperationalError:
            return None
        return row["phone"] if row else None

    def _audit(
        self,
        query: str,
        decision: SafetyDecision,
        answer: PipelineAnswer,
        generated: GeneratedAnswer,
    ) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO qa_audit(ts, query, action, rule_id, section_ids, sms_id, latency_ms, timings) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    query,
                    answer.action,
                    decision.rule_id,
                    json.dumps(answer.citations),
                    answer.sms.id if answer.sms else None,
                    answer.latency_ms,
                    json.dumps({key: round(value, 3) for key, value in answer.timings.items()}),
                ),
            )
