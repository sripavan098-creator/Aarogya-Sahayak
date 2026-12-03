"""Hybrid retrieval tests: expected sections, acronyms, abstention, rebuild."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest

from src.ingest_protocols import build_index, index_metadata, parse_protocol_dir
from src.retriever import Retriever
from src.safety_gate import SafetyGate

ROOT = Path(__file__).resolve().parents[1]
CITATION_RE = re.compile(r"\[Protocol \u00a7([A-Z]{2,5}-\d+(?:\.\d+)*)\]")

EXPECTED = [
    ("how to prepare ORS at home", {"ORS-1.2"}),
    ("ORS kaise banate hain", {"ORS-1.2"}),
    ("ANC visit schedule", {"ANC-1.2"}),
    ("danger signs in pregnancy", {"ANC-2.1"}),
    ("high risk pregnancy", {"ANC-4.1"}),
    ("immunization schedule", {"IMM-1.1"}),
    ("how to measure blood pressure", {"NCD-1.1"}),
    ("heart attack symptoms", {"NCD-2.2"}),
    ("what to do for newborn not feeding", {"DS-2.1"}),
    ("zinc for diarrhoea", {"ORS-1.3"}),
    ("severe dehydration", {"ORS-1.1", "DS-3.3"}),
    ("newborn danger signs", {"NB-3.1", "DS-2.1"}),
]

OOV = [
    "what is the capital of france",
    "quantum chromodynamics lattice",
    "gibberish xyzzy plugh",
    "who won the football world cup",
]


@pytest.fixture(scope="module")
def retriever(protocol_db_module, config_dir_module):
    return Retriever(protocol_db_module, normalizer=SafetyGate(config_dir_module))


@pytest.fixture(scope="module")
def protocol_db_module(tmp_path_factory):
    db = tmp_path_factory.mktemp("retrieval") / "arogya.db"
    build_index(db, ROOT / "data" / "protocols")
    return str(db)


@pytest.fixture(scope="module")
def config_dir_module():
    return ROOT / "config"


def test_index_metadata(protocol_db_module, protocols_dir) -> None:
    meta = index_metadata(protocol_db_module)
    assert meta["chunk_count"] == str(len(parse_protocol_dir(protocols_dir)))
    assert meta["doc_count"] == "7"
    assert meta["embedder"] == "hashing"


@pytest.mark.parametrize("query,expected", EXPECTED)
def test_expected_section_is_retrieved(retriever: Retriever, query: str, expected: set[str]) -> None:
    result = retriever.search(query)
    assert not result.abstained, f"unexpected abstention for {query!r}"
    assert result.best is not None
    assert result.best.section_id in expected, f"{query!r} -> {result.best.section_id}"


@pytest.mark.parametrize("query", OOV)
def test_out_of_vocabulary_queries_abstain(retriever: Retriever, query: str) -> None:
    result = retriever.search(query)
    assert result.abstained, f"should abstain: {query!r} -> {result.top_score:.3f}"


def test_acronym_search_hits_the_right_document(retriever: Retriever) -> None:
    assert retriever.search("ORS packet").best.doc_id == "ORS"
    assert retriever.search("ANC checkup").best.doc_id == "ANC"
    assert retriever.search("BCG vaccine").best.section_id == "IMM-1.2"


def test_citations_have_protocol_format(retriever: Retriever) -> None:
    result = retriever.search("how to prepare ORS")
    citations = result.citations()
    assert citations
    for citation in citations:
        assert CITATION_RE.fullmatch(citation), citation


def test_every_returned_section_exists(retriever: Retriever, protocols_dir) -> None:
    sections = {chunk.section_id for chunk in parse_protocol_dir(protocols_dir)}
    for query in [item[0] for item in EXPECTED]:
        for hit in retriever.search(query).hits:
            assert hit.section_id in sections


def test_rebuild_is_idempotent(tmp_path, protocols_dir) -> None:
    db = tmp_path / "rebuild.db"
    expected = len(parse_protocol_dir(protocols_dir))
    build_index(db, protocols_dir)
    first = index_metadata(db)
    build_index(db, protocols_dir)
    second = index_metadata(db)
    assert first["corpus_sha"] == second["corpus_sha"]
    assert second["chunk_count"] == str(expected)
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM protocol_chunks").fetchone()[0] == expected
        assert conn.execute("SELECT COUNT(*) FROM protocol_fts").fetchone()[0] == expected
    finally:
        conn.close()


def test_explain_reports_both_signals(retriever: Retriever) -> None:
    explanation = retriever.explain("how to prepare ORS at home")
    assert explanation["abstained"] is False
    assert explanation["hits"]
    top = explanation["hits"][0]
    assert top["bm25_norm"] > 0
    assert top["cosine"] > 0
    assert top["section_id"] == "ORS-1.2"


def test_get_by_section(retriever: Retriever) -> None:
    hit = retriever.get_by_section("DS-1.1")
    assert hit is not None
    assert "bleeding" in hit.content.lower()
    assert retriever.get_by_section("NOPE-9.9") is None


def test_onnx_profile_uses_the_042_threshold(protocol_db_module, config_dir_module) -> None:
    retriever = Retriever(
        protocol_db_module,
        config_path=config_dir_module / "retrieval.json",
        profile="onnx",
        normalizer=SafetyGate(config_dir_module),
    )
    assert retriever.threshold == pytest.approx(0.42)
    assert retriever.require_overlap is False
