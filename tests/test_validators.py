"""Corpus and register validator tests."""

from __future__ import annotations

import json
from pathlib import Path

from scripts.validate_protocols import validate_protocols

ROOT = Path(__file__).resolve().parents[1]


def _write_protocol(directory: Path, name: str, section: str, content: str = "Enough protocol content for validation.") -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(
        "---\n"
        "doc_id: TST\n"
        "title: Test protocol\n"
        "version: 1.0\n"
        "---\n\n"
        "# Test protocol\n\n"
        f"## {section} Test section\n\n"
        f"{content}\n",
        encoding="utf-8",
    )


def test_bundled_protocols_are_valid() -> None:
    result = validate_protocols(ROOT / "data" / "protocols", ROOT / "config")
    assert result["ok"] is True
    assert result["chunks"] == 66
    assert result["documents"] == ["ANC", "DS", "GEN", "IMM", "NB", "NCD", "ORS"]
    assert result["errors"] == []


def test_duplicate_section_is_detected(tmp_path: Path) -> None:
    protocols = tmp_path / "protocols"
    _write_protocol(protocols, "a.md", "TST-1.1")
    _write_protocol(protocols, "b.md", "TST-1.1")
    config = tmp_path / "config"
    config.mkdir()
    (config / "danger_signs.json").write_text('{"rules": []}', encoding="utf-8")
    result = validate_protocols(protocols, config)
    assert result["ok"] is False
    assert any("duplicate section" in error for error in result["errors"])


def test_missing_rule_section_is_detected(tmp_path: Path) -> None:
    protocols = tmp_path / "protocols"
    _write_protocol(protocols, "a.md", "TST-1.1")
    config = tmp_path / "config"
    config.mkdir()
    (config / "danger_signs.json").write_text(
        json.dumps(
            {
                "rules": [
                    {
                        "id": "TST-RULE",
                        "category": "general",
                        "label": "Test",
                        "protocol_section": "TST-9.9",
                        "severity": "emergency",
                        "groups": [],
                        "patterns": ["test"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result = validate_protocols(protocols, config)
    assert result["ok"] is False
    assert any("TST-9.9" in error for error in result["errors"])


def test_bad_section_id_is_detected(tmp_path: Path) -> None:
    protocols = tmp_path / "protocols"
    _write_protocol(protocols, "a.md", "BAD SECTION")
    config = tmp_path / "config"
    config.mkdir()
    (config / "danger_signs.json").write_text('{"rules": []}', encoding="utf-8")
    result = validate_protocols(protocols, config)
    assert result["ok"] is False
    assert any(
        "parse failed" in error or "bad section id" in error or "no protocol sections" in error
        for error in result["errors"]
    )
