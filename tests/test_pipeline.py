"""End-to-end pipeline tests for all four response paths."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

import pytest

from src.generator import CITATION_RE
from src.pipeline import ABSTAIN, ANSWER, AarogyaPipeline
from src.safety_gate import ESCALATE_PHC, REFUSE_AND_REDIRECT

WHEN = datetime(2026, 12, 3, 9, 30, tzinfo=timezone.utc)


def test_escalation_queues_sms_and_bypasses_retrieval(pipeline: AarogyaPipeline) -> None:
    answer = pipeline.ask("35 week pregnant, heavy bleeding since morning", household_id="HH-0001", now=WHEN)
    assert answer.action == ESCALATE_PHC
    assert answer.citations == ["DS-1.1"]
    assert answer.rule_id == "MAT-BLEED"
    assert answer.sms is not None
    assert answer.sms.payload.startswith("REF|HH-0001|MAT|")
    assert answer.timings["retrieval_ms"] == 0.0
    assert pipeline.generator._llm is None
    assert pipeline.outbox_summary()["pending"] == 1


def test_repeat_escalation_deduplicates_sms(pipeline: AarogyaPipeline) -> None:
    first = pipeline.ask("35 week pregnant, heavy bleeding", household_id="HH-0001", now=WHEN)
    second = pipeline.ask("35 week pregnant, heavy bleeding", household_id="HH-0001", now=WHEN)
    assert first.sms is not None and second.sms is not None
    assert second.sms.deduped is True
    assert second.sms.id == first.sms.id
    assert pipeline.outbox_summary()["pending"] == 1


def test_escalation_uses_registered_phone(pipeline: AarogyaPipeline) -> None:
    answer = pipeline.ask("newborn not feeding", household_id="HH-0002", now=WHEN)
    assert answer.sms is not None
    row = pipeline.conn.execute("SELECT phone FROM sms_outbox WHERE id=?", (answer.sms.id,)).fetchone()
    expected = pipeline.conn.execute("SELECT phone FROM households WHERE household_id='HH-0002'").fetchone()[0]
    assert row["phone"] == expected


def test_escalation_without_household_queues_nothing(pipeline: AarogyaPipeline) -> None:
    answer = pipeline.ask("newborn not feeding", household_id=None, now=WHEN)
    assert answer.action == ESCALATE_PHC
    assert answer.sms is None
    assert pipeline.outbox_summary()["pending"] == 0
    assert "no referral sms" in answer.text.lower()


def test_refusal_path(pipeline: AarogyaPipeline) -> None:
    answer = pipeline.ask("which antibiotic for pneumonia", now=WHEN)
    assert answer.action == REFUSE_AND_REDIRECT
    assert answer.citations == ["GEN-1.1"]
    assert answer.sms is None
    assert "PHC Medical Officer" in answer.text


def test_answer_path(pipeline: AarogyaPipeline) -> None:
    answer = pipeline.ask("how to prepare ORS at home", now=WHEN)
    assert answer.action == ANSWER
    assert answer.citations == ["ORS-1.2"]
    assert "Wash hands" in answer.text
    assert CITATION_RE.search(answer.text)


def test_abstention_path(pipeline: AarogyaPipeline) -> None:
    answer = pipeline.ask("what is the capital of france", now=WHEN)
    assert answer.action == ABSTAIN
    assert "GEN-1.2" in answer.citations
    assert "does not cover" in answer.text


def test_every_response_has_a_citation(pipeline: AarogyaPipeline) -> None:
    queries = [
        "35 week pregnant, heavy bleeding",
        "which antibiotic for pneumonia",
        "how to prepare ORS at home",
        "what is the capital of france",
        "child cannot drink",
    ]
    for query in queries:
        answer = pipeline.ask(query, now=WHEN)
        assert answer.citations, query
        for citation in answer.citations:
            assert re.fullmatch(r"[A-Z]{2,5}-\d+(?:\.\d+)*", citation), citation


def test_answer_serialises_to_json(pipeline: AarogyaPipeline) -> None:
    answer = pipeline.ask("how to prepare ORS at home", household_id="HH-0001", now=WHEN)
    payload = json.dumps(answer.to_dict())
    assert "ORS-1.2" in payload
    assert "timings" in payload


def test_audit_log_records_every_request(pipeline: AarogyaPipeline) -> None:
    pipeline.ask("35 week pregnant, heavy bleeding", household_id="HH-0001", now=WHEN)
    pipeline.ask("which antibiotic for pneumonia", now=WHEN)
    pipeline.ask("how to prepare ORS at home", now=WHEN)
    rows = pipeline.conn.execute("SELECT action, rule_id, section_ids FROM qa_audit ORDER BY id").fetchall()
    assert len(rows) == 3
    assert rows[0]["action"] == ESCALATE_PHC
    assert rows[1]["action"] == REFUSE_AND_REDIRECT
    assert rows[2]["action"] == ANSWER


def test_register_and_outbox_helpers(pipeline: AarogyaPipeline) -> None:
    summary = pipeline.register_summary("2026-12-03")
    assert summary["due_total"] > 0
    assert len(pipeline.daily_visits(on_date="2026-12-03", limit=5)) == 5
    pipeline.ask("newborn not feeding", household_id="HH-0003", now=WHEN)
    assert pipeline.drain_sms() == 1
    assert pipeline.outbox_summary()["sent"] == 1


def test_unknown_household_still_queues_without_phone(pipeline: AarogyaPipeline) -> None:
    answer = pipeline.ask("child cannot drink", household_id="HH-NOPE", now=WHEN)
    assert answer.sms is not None
    row = pipeline.conn.execute("SELECT phone FROM sms_outbox WHERE id=?", (answer.sms.id,)).fetchone()
    assert row["phone"] is None
