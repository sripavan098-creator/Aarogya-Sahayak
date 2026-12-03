"""Daily household visit prioritisation for the 500-family register.

Ranking is done in SQLite so the phone never loads the whole register into
memory. Priority tiers follow the HC-05 brief:

1. High-risk pregnancy, overdue ANC-3/ANC-4, or delivery within two weeks.
2. Newborn follow-up or overdue primary immunisation.
3. Routine ANC or monthly hypertension/diabetes follow-up.
"""

from __future__ import annotations

import csv
import sqlite3
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS households (
    household_id TEXT PRIMARY KEY,
    head_name TEXT,
    village TEXT,
    phone TEXT,
    asha_id TEXT
);
CREATE TABLE IF NOT EXISTS members (
    member_id TEXT PRIMARY KEY,
    household_id TEXT NOT NULL REFERENCES households(household_id),
    name TEXT,
    dob TEXT,
    sex TEXT,
    pregnant INTEGER NOT NULL DEFAULT 0,
    edd TEXT,
    anc_visits_done INTEGER,
    risk_flags TEXT,
    conditions TEXT,
    next_anc_date TEXT,
    pnc_due_date TEXT,
    next_immunization_date TEXT,
    immunization_due TEXT,
    next_ncd_date TEXT,
    ncd_condition TEXT
);
CREATE INDEX IF NOT EXISTS idx_members_household ON members(household_id);
CREATE INDEX IF NOT EXISTS idx_members_anc ON members(next_anc_date);
CREATE INDEX IF NOT EXISTS idx_members_pnc ON members(pnc_due_date);
CREATE INDEX IF NOT EXISTS idx_members_imm ON members(next_immunization_date);
CREATE INDEX IF NOT EXISTS idx_members_ncd ON members(next_ncd_date);
CREATE TABLE IF NOT EXISTS register_meta (key TEXT PRIMARY KEY, value TEXT);
"""

REQUIRED_COLUMNS = {
    "household_id", "head_name", "village", "phone", "asha_id", "member_id", "name",
    "dob", "sex", "pregnant", "edd", "anc_visits_done", "risk_flags", "conditions",
    "next_anc_date", "pnc_due_date", "next_immunization_date", "immunization_due",
    "next_ncd_date", "ncd_condition",
}


@dataclass(frozen=True)
class VisitTask:
    member_id: str
    household_id: str
    head_name: str
    member_name: str
    village: str
    phone: str
    asha_id: str
    priority: int
    category: str
    reason: str
    due_date: str
    days_overdue: int
    score: float
    risk_flags: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "member_id": self.member_id,
            "household_id": self.household_id,
            "head_name": self.head_name,
            "member_name": self.member_name,
            "village": self.village,
            "phone": self.phone,
            "asha_id": self.asha_id,
            "priority": self.priority,
            "category": self.category,
            "reason": self.reason,
            "due_date": self.due_date,
            "days_overdue": self.days_overdue,
            "score": round(self.score, 1),
            "risk_flags": self.risk_flags,
        }


def init_register_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def _date(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    date.fromisoformat(value)
    return value


def _int(value: str | None) -> int | None:
    if value is None or not str(value).strip():
        return None
    return int(value)


def load_register_csv(conn: sqlite3.Connection, csv_path: str | Path, replace: bool = True) -> dict[str, int]:
    path = Path(csv_path)
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        headers = set(reader.fieldnames or [])
        missing = REQUIRED_COLUMNS - headers
        if missing:
            raise ValueError(f"register CSV missing columns: {sorted(missing)}")
        rows = list(reader)
    if not rows:
        raise ValueError(f"register CSV is empty: {path}")

    anchor = _date(rows[0].get("anchor_date")) or date.today().isoformat()
    init_register_schema(conn)
    households: dict[str, tuple] = {}
    members: list[tuple] = []
    for line, row in enumerate(rows, start=2):
        try:
            household_id = row["household_id"].strip()
            households[household_id] = (
                household_id,
                row["head_name"].strip(),
                row["village"].strip(),
                row["phone"].strip(),
                row["asha_id"].strip(),
            )
            members.append(
                (
                    row["member_id"].strip(),
                    household_id,
                    row["name"].strip(),
                    _date(row["dob"]),
                    row["sex"].strip(),
                    1 if str(row["pregnant"]).strip() in {"1", "true", "yes"} else 0,
                    _date(row["edd"]),
                    _int(row["anc_visits_done"]),
                    row["risk_flags"].strip(),
                    row["conditions"].strip(),
                    _date(row["next_anc_date"]),
                    _date(row["pnc_due_date"]),
                    _date(row["next_immunization_date"]),
                    row["immunization_due"].strip(),
                    _date(row["next_ncd_date"]),
                    row["ncd_condition"].strip(),
                )
            )
        except (KeyError, ValueError) as exc:
            raise ValueError(f"bad register row {line}: {exc}") from exc

    with conn:
        if replace:
            conn.execute("DELETE FROM members")
            conn.execute("DELETE FROM households")
            conn.execute("DELETE FROM register_meta")
        conn.executemany(
            "INSERT OR REPLACE INTO households(household_id, head_name, village, phone, asha_id) VALUES (?, ?, ?, ?, ?)",
            households.values(),
        )
        conn.executemany(
            """
            INSERT OR REPLACE INTO members(
                member_id, household_id, name, dob, sex, pregnant, edd, anc_visits_done,
                risk_flags, conditions, next_anc_date, pnc_due_date, next_immunization_date,
                immunization_due, next_ncd_date, ncd_condition
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            members,
        )
        meta = {
            "anchor_date": anchor,
            "source_csv": str(path),
            "member_count": str(len(members)),
            "household_count": str(len(households)),
            "loaded_at": date.today().isoformat(),
        }
        conn.executemany(
            "INSERT OR REPLACE INTO register_meta(key, value) VALUES(?, ?)", meta.items()
        )
    return {"members": len(members), "households": len(households), "anchor_date": anchor}


def register_anchor(conn: sqlite3.Connection) -> str | None:
    init_register_schema(conn)
    row = conn.execute("SELECT value FROM register_meta WHERE key='anchor_date'").fetchone()
    return row[0] if row else None


def _overdue_text(days: int) -> str:
    if days > 0:
        return f"overdue by {days} day{'s' if days != 1 else ''}"
    if days == 0:
        return "due today"
    return f"due in {abs(days)} day{'s' if abs(days) != 1 else ''}"


def _reason(row: sqlite3.Row) -> tuple[str, str, str, int, str]:
    priority = int(row["priority"])
    risk = row["risk_flags"] or ""
    anc_overdue = row["anc_overdue"] if row["anc_overdue"] is not None else 0
    pnc_overdue = row["pnc_overdue"] if row["pnc_overdue"] is not None else 0
    imm_overdue = row["imm_overdue"] if row["imm_overdue"] is not None else 0
    ncd_overdue = row["ncd_overdue"] if row["ncd_overdue"] is not None else 0
    days_to_edd = row["days_to_edd"]

    if priority == 1:
        if risk and row["next_anc_date"]:
            return "maternal", risk, f"High-risk pregnancy ({risk.replace('|', ', ')}) - ANC {_overdue_text(anc_overdue)}", anc_overdue, row["next_anc_date"]
        if row["anc_visits_done"] is not None and 2 <= row["anc_visits_done"] <= 3 and row["next_anc_date"]:
            visit = int(row["anc_visits_done"]) + 1
            return "maternal", risk, f"ANC-{visit} checkup {_overdue_text(anc_overdue)}", anc_overdue, row["next_anc_date"]
        if days_to_edd is not None:
            if days_to_edd >= 0:
                reason = f"Delivery expected in {days_to_edd} days - confirm facility birth plan"
            else:
                reason = f"Delivery date passed {abs(days_to_edd)} days ago - confirm birth plan today"
            return "maternal", risk, reason, 0, row["edd"] or ""
    if priority == 2:
        parts: list[str] = []
        overdue = 0
        if row["pnc_due_date"]:
            parts.append(f"Newborn follow-up {_overdue_text(pnc_overdue)}")
            overdue = max(overdue, pnc_overdue)
        if row["next_immunization_date"]:
            vaccine = row["immunization_due"] or "Immunization"
            parts.append(f"{vaccine} {_overdue_text(imm_overdue)}")
            overdue = max(overdue, imm_overdue)
        category = "newborn" if row["pnc_due_date"] else "immunization"
        due = row["pnc_due_date"] or row["next_immunization_date"] or ""
        return category, risk, "; ".join(parts), overdue, due
    if priority == 3:
        if row["pregnant"] and row["next_anc_date"]:
            return "maternal", risk, f"Routine ANC visit {_overdue_text(anc_overdue)}", anc_overdue, row["next_anc_date"]
        condition = (row["ncd_condition"] or "NCD").replace("_", " ").title()
        return "ncd", risk, f"{condition} monthly follow-up {_overdue_text(ncd_overdue)}", ncd_overdue, row["next_ncd_date"] or ""
    return "routine", risk, "Routine visit", 0, ""


QUERY = """
WITH scored AS (
    SELECT
        m.member_id, m.household_id, h.head_name, h.village, h.phone, h.asha_id,
        m.name AS member_name, m.dob, m.pregnant, m.edd, m.anc_visits_done, m.risk_flags,
        m.next_anc_date, m.pnc_due_date, m.next_immunization_date, m.immunization_due,
        m.next_ncd_date, m.ncd_condition,
        CAST(julianday(:today) - julianday(m.next_anc_date) AS INTEGER) AS anc_overdue,
        CAST(julianday(:today) - julianday(m.pnc_due_date) AS INTEGER) AS pnc_overdue,
        CAST(julianday(:today) - julianday(m.next_immunization_date) AS INTEGER) AS imm_overdue,
        CAST(julianday(:today) - julianday(m.next_ncd_date) AS INTEGER) AS ncd_overdue,
        CAST(julianday(m.edd) - julianday(:today) AS INTEGER) AS days_to_edd
    FROM members m
    JOIN households h ON h.household_id = m.household_id
),
ranked AS (
    SELECT *,
        CASE
            WHEN pregnant = 1 AND risk_flags <> '' AND next_anc_date IS NOT NULL
                 AND julianday(next_anc_date) <= julianday(:today, '+3 day') THEN 1
            WHEN pregnant = 1 AND anc_visits_done BETWEEN 2 AND 3 AND next_anc_date IS NOT NULL
                 AND julianday(next_anc_date) <= julianday(:today) THEN 1
            WHEN pregnant = 1 AND edd IS NOT NULL
                 AND julianday(edd) - julianday(:today) BETWEEN -14 AND 14 THEN 1
            WHEN pnc_due_date IS NOT NULL AND julianday(pnc_due_date) <= julianday(:today)
                 AND julianday(:today) - julianday(dob) <= 42 THEN 2
            WHEN next_immunization_date IS NOT NULL AND julianday(next_immunization_date) <= julianday(:today)
                 AND julianday(:today) - julianday(dob) <= 1825 THEN 2
            WHEN pregnant = 1 AND next_anc_date IS NOT NULL
                 AND julianday(next_anc_date) <= julianday(:today) THEN 3
            WHEN next_ncd_date IS NOT NULL AND julianday(next_ncd_date) <= julianday(:today)
                 AND julianday(:today) - julianday(dob) >= 30 * 365 THEN 3
            ELSE 9
        END AS priority
    FROM scored
)
SELECT *,
    (4 - priority) * 1000
    + 10 * MAX(COALESCE(anc_overdue, 0), COALESCE(pnc_overdue, 0),
               COALESCE(imm_overdue, 0), COALESCE(ncd_overdue, 0))
    + CASE WHEN risk_flags <> '' THEN 60 ELSE 0 END
    + CASE WHEN pnc_due_date IS NOT NULL THEN 250 ELSE 0 END AS score
FROM ranked
WHERE priority < 9
{filters}
ORDER BY priority ASC, score DESC, household_id ASC, member_id ASC
{limit}
"""


def daily_visit_list(
    conn: sqlite3.Connection,
    on_date: str | date | None = None,
    limit: int | None = None,
    village: str | None = None,
    asha_id: str | None = None,
) -> list[VisitTask]:
    init_register_schema(conn)
    today = on_date.isoformat() if isinstance(on_date, date) else (on_date or date.today().isoformat())
    params: dict[str, Any] = {"today": today}
    filters: list[str] = []
    if village:
        filters.append("AND village = :village")
        params["village"] = village
    if asha_id:
        filters.append("AND asha_id = :asha")
        params["asha"] = asha_id
    limit_sql = ""
    if limit:
        limit_sql = "LIMIT :limit"
        params["limit"] = limit
    sql = QUERY.format(filters="\n".join(filters), limit=limit_sql)
    rows = conn.execute(sql, params).fetchall()

    tasks: list[VisitTask] = []
    for row in rows:
        category, risk, reason, overdue, due = _reason(row)
        tasks.append(
            VisitTask(
                member_id=row["member_id"],
                household_id=row["household_id"],
                head_name=row["head_name"] or "",
                member_name=row["member_name"] or "",
                village=row["village"] or "",
                phone=row["phone"] or "",
                asha_id=row["asha_id"] or "",
                priority=int(row["priority"]),
                category=category,
                reason=reason,
                due_date=due or "",
                days_overdue=int(overdue),
                score=float(row["score"]),
                risk_flags=risk,
            )
        )
    return tasks


def register_summary(conn: sqlite3.Connection, on_date: str | None = None) -> dict[str, Any]:
    tasks = daily_visit_list(conn, on_date)
    by_priority = {1: 0, 2: 0, 3: 0}
    for task in tasks:
        by_priority[task.priority] = by_priority.get(task.priority, 0) + 1
    return {
        "date": on_date or date.today().isoformat(),
        "anchor_date": register_anchor(conn),
        "due_total": len(tasks),
        "priority_1": by_priority.get(1, 0),
        "priority_2": by_priority.get(2, 0),
        "priority_3": by_priority.get(3, 0),
    }


def render_table(tasks: Iterable[VisitTask]) -> str:
    header = f"{'PRI':<4}{'DUE':<12}{'LATE':<6}{'HOUSEHOLD':<12}{'MEMBER':<22}{'VILLAGE':<20}REASON"
    lines = [header, "-" * len(header)]
    for task in tasks:
        member = task.member_name[:20]
        village = task.village[:18]
        late = f"{task.days_overdue}d" if task.days_overdue > 0 else "-"
        lines.append(
            f"{task.priority:<4}{task.due_date:<12}{late:<6}{task.household_id:<12}{member:<22}{village:<20}{task.reason}"
        )
    if len(lines) == 2:
        lines.append("No visits due on this date.")
    return "\n".join(lines)
