from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.evaluate_cases import evaluate_cases, load_cases


def test_load_cases_jsonl(tmp_path: Path) -> None:
    path = tmp_path / "cases.jsonl"
    path.write_text(
        '{"query": "x", "expected_action": "answer"}\n\n'
        '{"query": "y", "expected_action": "ABSTAIN", "expected_section": "DS-1.1"}\n',
        encoding="utf-8",
    )
    cases = load_cases(path)
    assert [case["expected_action"] for case in cases] == ["ANSWER", "ABSTAIN"]
    assert cases[1]["expected_section"] == "DS-1.1"


def test_load_cases_json_array(tmp_path: Path) -> None:
    path = tmp_path / "cases.json"
    path.write_text(
        json.dumps([{"query": "q", "expected_action": "ESCALATE_PHC"}]),
        encoding="utf-8",
    )
    cases = load_cases(path)
    assert cases[0]["expected_action"] == "ESCALATE_PHC"


def test_load_cases_rejects_bad_action(tmp_path: Path) -> None:
    path = tmp_path / "cases.jsonl"
    path.write_text('{"query": "q", "expected_action": "GUESS"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="expected_action"):
        load_cases(path)


def test_evaluate_cases_all_pass(pipeline) -> None:
    cases = [
        {
            "label": "bleed",
            "query": "35 week pregnant, heavy bleeding",
            "expected_action": "ESCALATE_PHC",
            "expected_section": "DS-1.1",
            "household_id": None,
        },
        {
            "label": "rx",
            "query": "amoxicillin dose",
            "expected_action": "REFUSE_AND_REDIRECT",
            "expected_section": None,
            "household_id": None,
        },
        {
            "label": "ors",
            "query": "how to prepare ORS at home",
            "expected_action": "ANSWER",
            "expected_section": "ORS-1.2",
            "household_id": None,
        },
        {
            "label": "off-topic",
            "query": "what is the capital of france",
            "expected_action": "ABSTAIN",
            "expected_section": None,
            "household_id": None,
        },
    ]
    result = evaluate_cases(pipeline, cases)
    assert result["ok"] is True, result["failures"]
    assert result["action_correct"] == 4
    assert result["section_correct"] == 2
    assert result["citation_correct"] == 4
    assert result["total"] == 4


def test_evaluate_cases_reports_failure(pipeline) -> None:
    cases = [
        {
            "label": "wrong",
            "query": "how to prepare ORS at home",
            "expected_action": "ESCALATE_PHC",
            "expected_section": None,
            "household_id": None,
        }
    ]
    result = evaluate_cases(pipeline, cases)
    assert result["ok"] is False
    assert result["failures"][0]["label"] == "wrong"
