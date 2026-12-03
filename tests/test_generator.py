"""Grounded generation tests: citations, procedural answers, safe fallback."""

from __future__ import annotations

import re

import pytest

from src.generator import CITATION_RE, GroundedGenerator
from src.retriever import Retriever
from src.safety_gate import SafetyGate

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def retriever(tmp_path_factory):
    from src.ingest_protocols import build_index

    db = tmp_path_factory.mktemp("generator") / "arogya.db"
    build_index(db, ROOT / "data" / "protocols")
    return Retriever(db, normalizer=SafetyGate(ROOT / "config"))


@pytest.fixture(scope="module")
def generator():
    return GroundedGenerator(backend="extractive", max_sentences=3)


def test_extractive_answer_has_valid_citations(retriever: Retriever, generator: GroundedGenerator) -> None:
    result = retriever.search("how to prepare ORS at home")
    answer = generator.generate("how to prepare ORS at home", result)
    assert answer.citations == ["ORS-1.2"]
    assert "[Protocol \u00a7ORS-1.2]" in answer.text
    for section_id in CITATION_RE.findall(answer.text):
        assert section_id in {hit.section_id for hit in result.hits}


def test_procedural_query_returns_opening_steps(retriever: Retriever, generator: GroundedGenerator) -> None:
    result = retriever.search("how to prepare ORS at home")
    answer = generator.generate("how to prepare ORS at home", result)
    assert "Wash hands" in answer.text
    assert "boil" in answer.text.lower()
    assert "packet" in answer.text.lower()


def test_every_bullet_carries_a_citation(retriever: Retriever, generator: GroundedGenerator) -> None:
    for query in ["how to prepare ORS at home", "ANC visit schedule", "high risk pregnancy"]:
        answer = generator.generate(query, retriever.search(query))
        bullets = [line for line in answer.text.splitlines() if line.startswith("- ")]
        assert bullets
        for bullet in bullets:
            assert CITATION_RE.search(bullet), bullet


def test_escalation_answer_leads_with_referral(retriever: Retriever, generator: GroundedGenerator) -> None:
    decision = SafetyGate(ROOT / "config").evaluate("35 week pregnant, heavy bleeding")
    hit = retriever.get_by_section(decision.protocol_section)
    answer = generator.escalation_answer(decision, hit)
    assert answer.citations == ["DS-1.1"]
    assert "ESCALATE TO PHC" in answer.text
    assert "Refer immediately" in answer.text
    assert "[Protocol \u00a7DS-1.1]" in answer.text


def test_refusal_cites_scope_section(generator: GroundedGenerator) -> None:
    gate = SafetyGate(ROOT / "config")
    decision = gate.evaluate("which antibiotic for pneumonia")
    answer = generator.refusal_answer(decision, gate.redirect_message)
    assert answer.citations == ["GEN-1.1"]
    assert "PHC Medical Officer" in answer.text


def test_abstention_hides_a_very_low_confidence_closest_section(retriever: Retriever, generator: GroundedGenerator) -> None:
    result = retriever.search("what is the capital of france")
    assert result.abstained
    answer = generator.abstention_answer(result)
    assert "does not cover" in answer.text
    assert "GEN-1.2" in answer.citations
    assert "Closest section" not in answer.text


def test_llama_backend_falls_back_without_a_model(retriever: Retriever) -> None:
    generator = GroundedGenerator(backend="llama", model_path=None)
    result = retriever.search("how to prepare ORS at home")
    answer = generator.generate("how to prepare ORS at home", result)
    assert answer.backend == "extractive"
    assert answer.fallback_reason is not None
    assert "llama" in answer.fallback_reason.lower()
    assert answer.citations == ["ORS-1.2"]


def test_citation_regex_rejects_unknown_format() -> None:
    assert CITATION_RE.fullmatch("[Protocol \u00a7DS-1.1]")
    assert CITATION_RE.fullmatch("[Protocol \u00a7ANC-4.1]")
    assert CITATION_RE.fullmatch("[Protocol \u00a7GEN-1.2]")
    assert not CITATION_RE.fullmatch("[Protocol 1.1]")
    assert not CITATION_RE.fullmatch("[Section DS-1.1]")
