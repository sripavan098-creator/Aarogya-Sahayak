"""Register loading and urgency-ranking tests."""

from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path

import pytest

from src.register_scheduler import (
    daily_visit_list,
    load_register_csv,
    register_anchor,
    register_summary,
    render_table,
    validate_register_csv,
)

HEADERS = [
    "anchor_date", "household_id", "head_name", "village", "phone", "asha_id",
    "member_id", "name", "dob", "sex", "pregnant", "edd", "anc_visits_done",
    "risk_flags", "conditions", "next_anc_date", "pnc_due_date",
    "next_immunization_date", "immunization_due", "next_ncd_date", "ncd_condition",
]

ROWS = [
    ["2026-12-03", "HH-0001", "Ramesh Rao", "Kothapalli", "9000000001", "ASHA-01", "M-1", "Lakshmi Rao", "1995-01-01", "F", "1", "2027-02-01", "2", "HYPERTENSION", "", "2026-11-20", "", "", "", "", ""],
    ["2026-12-03", "HH-0002", "Suresh Rao", "Kothapalli", "9000000002", "ASHA-01", "M-2", "Priya Rao", "1996-01-01", "F", "1", "2027-03-01", "2", "", "", "2026-11-30", "", "", "", "", ""],
    ["2026-12-03", "HH-0003", "Mahesh Rao", "Ramapuram", "9000000003", "ASHA-02", "M-3", "Anita Rao", "1994-01-01", "F", "1", "2027-04-01", "1", "", "", "2026-11-01", "", "", "", "", ""],
    ["2026-12-03", "HH-0004", "Venkat Rao", "Ramapuram", "9000000004", "ASHA-02", "M-4", "Kavita Rao", "1993-01-01", "F", "1", "2026-12-10", "4", "", "", "2026-12-01", "", "", "", "", ""],
    ["2026-12-03", "HH-0005", "Raju Rao", "Nagarjuna Nagar", "9000000005", "ASHA-03", "M-5", "Baby Rao", "2026-11-25", "M", "0", "", "", "", "", "", "2026-12-01", "2026-12-05", "BCG", "", ""],
    ["2026-12-03", "HH-0006", "Kiran Rao", "Nagarjuna Nagar", "9000000006", "ASHA-03", "M-6", "Child Rao", "2024-01-01", "F", "0", "", "", "", "", "", "", "2026-11-01", "Pentavalent-2", "", ""],
    ["2026-12-03", "HH-0007", "Anil Rao", "Gandhinagar", "9000000007", "ASHA-04", "M-7", "Mohan Rao", "1980-01-01", "M", "0", "", "", "", "HYPERTENSION", "", "", "", "", "2026-12-01", "HYPERTENSION"],
    ["2026-12-03", "HH-0008", "Sunil Rao", "Gandhinagar", "9000000008", "ASHA-04", "M-8", "Geeta Rao", "1985-01-01", "F", "0", "", "", "", "", "", "", "", "", "", ""],
    ["2026-12-03", "HH-0009", "Prakash Rao", "Mallapur", "9000000009", "ASHA-05", "M-9", "Shanti Rao", "1990-01-01", "F", "1", "2027-05-01", "1", "SEVERE_ANAEMIA", "", "2026-12-20", "", "", "", "", ""],
    ["2026-12-03", "HH-0010", "Naveen Rao", "Mallapur", "9000000010", "ASHA-05", "M-10", "Old Baby Rao", "2026-09-01", "M", "0", "", "", "", "", "", "2026-11-01", "", "", "", ""],
    ["2026-12-03", "HH-0011", "Srinivas Rao", "Sriram Nagar", "9000000011", "ASHA-06", "M-11", "Bhavani Rao", "1992-01-01", "F", "1", "2027-01-01", "3", "", "", "2026-12-01", "", "", "", "", ""],
    ["2026-12-03", "HH-0012", "Gopal Rao", "Sriram Nagar", "9000000012", "ASHA-06", "M-12", "Rekha Rao", "1975-01-01", "F", "0", "", "", "", "DIABETES", "", "", "", "", "2026-12-20", "DIABETES"],
]


@pytest.fixture
def conn(tmp_path: Path):
    csv_path = tmp_path / "register.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(HEADERS)
        writer.writerows(ROWS)
    connection = sqlite3.connect(tmp_path / "register.db")
    connection.row_factory = sqlite3.Row
    load_register_csv(connection, csv_path)
    yield connection
    connection.close()


def test_register_loads(conn) -> None:
    assert register_anchor(conn) == "2026-12-03"
    assert conn.execute("SELECT COUNT(*) FROM members").fetchone()[0] == len(ROWS)
    assert conn.execute("SELECT COUNT(*) FROM households").fetchone()[0] == len({row[1] for row in ROWS})


def test_priority_tiers_and_order(conn) -> None:
    tasks = daily_visit_list(conn, "2026-12-03")
    by_id = {task.household_id: task for task in tasks}
    assert [task.priority for task in tasks] == sorted(task.priority for task in tasks)
    assert tasks[0].household_id == "HH-0001"

    assert by_id["HH-0001"].priority == 1
    assert "High-risk" in by_id["HH-0001"].reason
    assert by_id["HH-0002"].priority == 1
    assert "ANC-3" in by_id["HH-0002"].reason
    assert by_id["HH-0004"].priority == 1
    assert "Delivery expected" in by_id["HH-0004"].reason
    assert by_id["HH-0011"].priority == 1

    assert by_id["HH-0005"].priority == 2
    assert "Newborn follow-up" in by_id["HH-0005"].reason
    assert by_id["HH-0006"].priority == 2
    assert "Pentavalent" in by_id["HH-0006"].reason

    assert by_id["HH-0003"].priority == 3
    assert "Routine ANC" in by_id["HH-0003"].reason
    assert by_id["HH-0007"].priority == 3
    assert "Hypertension" in by_id["HH-0007"].reason

    for not_due in ("HH-0008", "HH-0009", "HH-0010", "HH-0012"):
        assert not_due not in by_id


def test_limit_village_and_asha_filters(conn) -> None:
    assert len(daily_visit_list(conn, "2026-12-03", limit=3)) == 3
    village_tasks = daily_visit_list(conn, "2026-12-03", village="Kothapalli")
    assert {task.household_id for task in village_tasks} == {"HH-0001", "HH-0002"}
    asha_tasks = daily_visit_list(conn, "2026-12-03", asha_id="ASHA-03")
    assert {task.household_id for task in asha_tasks} == {"HH-0005", "HH-0006"}


def test_summary_and_rendering(conn) -> None:
    summary = register_summary(conn, "2026-12-03")
    assert summary["anchor_date"] == "2026-12-03"
    assert summary["priority_1"] == 4
    assert summary["priority_2"] == 2
    assert summary["priority_3"] == 2
    assert summary["due_total"] == 8
    table = render_table(daily_visit_list(conn, "2026-12-03"))
    assert "PRI" in table and "REASON" in table and "HH-0001" in table


def test_tasks_serialise_to_json(conn) -> None:
    tasks = daily_visit_list(conn, "2026-12-03")
    payload = json.dumps([task.to_dict() for task in tasks])
    assert "HH-0001" in payload


def test_missing_columns_are_rejected(tmp_path: Path) -> None:
    csv_path = tmp_path / "bad.csv"
    csv_path.write_text("household_id,member_id\nHH-1,M-1\n", encoding="utf-8")
    conn = sqlite3.connect(tmp_path / "bad.db")
    conn.row_factory = sqlite3.Row
    with pytest.raises(ValueError, match="missing columns"):
        load_register_csv(conn, csv_path)
    conn.close()


def test_sample_register_snapshot(register_db: str) -> None:
    conn = sqlite3.connect(register_db)
    conn.row_factory = sqlite3.Row
    try:
        tasks = daily_visit_list(conn, "2026-12-03")
        assert len(tasks) > 100
        assert all(task.priority in (1, 2, 3) for task in tasks)
        assert [task.priority for task in tasks] == sorted(task.priority for task in tasks)
        assert register_summary(conn, "2026-12-03")["priority_1"] > 0
    finally:
        conn.close()


ALIAS_HEADERS = [
    "snapshot_date", "hh_id", "head", "gram", "mobile", "asha", "member",
    "member_name", "date_of_birth", "gender", "pregnancy_status", "edd_date",
    "anc_visits", "risk_factors", "chronic_conditions", "anc_due_date",
    "pnc_date", "immunization_due_date", "vaccine_due", "ncd_due_date", "ncd",
]


def _write_alias_csv(path: Path, rows: list[dict[str, str]]) -> Path:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=ALIAS_HEADERS)
        writer.writeheader()
        writer.writerows(rows)
    return path


def test_alias_headers_are_mapped(tmp_path: Path) -> None:
    csv_path = _write_alias_csv(
        tmp_path / "alias.csv",
        [
            {
                "snapshot_date": "2026-12-03", "hh_id": "HH-A1", "head": "Head A",
                "gram": "Village A", "mobile": "9000000001", "asha": "ASHA-A",
                "member": "M-A1", "member_name": "Member A", "date_of_birth": "01/02/1990",
                "gender": "female", "pregnancy_status": "yes", "edd_date": "2027-01-01",
                "anc_visits": "2", "risk_factors": "HYPERTENSION", "chronic_conditions": "",
                "anc_due_date": "2026-11-20", "pnc_date": "", "immunization_due_date": "",
                "vaccine_due": "", "ncd_due_date": "", "ncd": "",
            }
        ],
    )
    conn = sqlite3.connect(tmp_path / "alias.db")
    conn.row_factory = sqlite3.Row
    try:
        result = load_register_csv(conn, csv_path)
        assert result == {"members": 1, "households": 1, "anchor_date": "2026-12-03"}
        row = conn.execute("SELECT * FROM members").fetchone()
        assert row["name"] == "Member A"
        assert row["dob"] == "1990-02-01"
        assert row["sex"] == "F"
        assert row["pregnant"] == 1
        assert row["risk_flags"] == "HYPERTENSION"
        assert row["next_anc_date"] == "2026-11-20"
        assert conn.execute("SELECT village FROM households").fetchone()[0] == "Village A"
    finally:
        conn.close()


def test_validate_sample_register(repo_root) -> None:
    result = validate_register_csv(repo_root / "data" / "sample_register.csv")
    assert result["ok"] is True
    assert result["members"] == 1328
    assert result["households"] == 500
    assert result["errors"] == []


def test_validate_alias_register(tmp_path: Path) -> None:
    csv_path = _write_alias_csv(
        tmp_path / "alias.csv",
        [
            {
                "snapshot_date": "2026-12-03", "hh_id": "HH-A1", "head": "Head A",
                "gram": "Village A", "mobile": "9000000001", "asha": "ASHA-A",
                "member": "M-A1", "member_name": "Member A", "date_of_birth": "1990-01-01",
                "gender": "F", "pregnancy_status": "1", "edd_date": "2027-01-01",
                "anc_visits": "2", "risk_factors": "", "chronic_conditions": "",
                "anc_due_date": "2026-11-20", "pnc_date": "", "immunization_due_date": "",
                "vaccine_due": "", "ncd_due_date": "", "ncd": "",
            }
        ],
    )
    result = validate_register_csv(csv_path)
    assert result["ok"] is True
    assert result["missing_columns"] == []
    assert result["resolved_columns"]["household_id"] == "hh_id"
    assert result["resolved_columns"]["name"] == "member_name"


def test_validate_detects_duplicate_member(tmp_path: Path) -> None:
    csv_path = _write_alias_csv(
        tmp_path / "dupe.csv",
        [
            {
                "snapshot_date": "2026-12-03", "hh_id": "HH-A1", "head": "Head A",
                "gram": "Village A", "mobile": "9000000001", "asha": "ASHA-A",
                "member": "M-A1", "member_name": "Member A", "date_of_birth": "1990-01-01",
                "gender": "F", "pregnancy_status": "0", "edd_date": "", "anc_visits": "",
                "risk_factors": "", "chronic_conditions": "", "anc_due_date": "",
                "pnc_date": "", "immunization_due_date": "", "vaccine_due": "",
                "ncd_due_date": "", "ncd": "",
            },
            {
                "snapshot_date": "2026-12-03", "hh_id": "HH-A1", "head": "Head A",
                "gram": "Village A", "mobile": "9000000001", "asha": "ASHA-A",
                "member": "M-A1", "member_name": "Member A", "date_of_birth": "1990-01-01",
                "gender": "F", "pregnancy_status": "0", "edd_date": "", "anc_visits": "",
                "risk_factors": "", "chronic_conditions": "", "anc_due_date": "",
                "pnc_date": "", "immunization_due_date": "", "vaccine_due": "",
                "ncd_due_date": "", "ncd": "",
            },
        ],
    )
    result = validate_register_csv(csv_path)
    assert result["ok"] is False
    assert any("duplicate member_id" in error for error in result["errors"])


def test_validate_detects_bad_date(tmp_path: Path) -> None:
    csv_path = _write_alias_csv(
        tmp_path / "bad-date.csv",
        [
            {
                "snapshot_date": "2026-12-03", "hh_id": "HH-A1", "head": "Head A",
                "gram": "Village A", "mobile": "9000000001", "asha": "ASHA-A",
                "member": "M-A1", "member_name": "Member A", "date_of_birth": "2026-13-40",
                "gender": "F", "pregnancy_status": "0", "edd_date": "", "anc_visits": "",
                "risk_factors": "", "chronic_conditions": "", "anc_due_date": "",
                "pnc_date": "", "immunization_due_date": "", "vaccine_due": "",
                "ncd_due_date": "", "ncd": "",
            }
        ],
    )
    result = validate_register_csv(csv_path)
    assert result["ok"] is False
    assert any("dob" in error for error in result["errors"])
