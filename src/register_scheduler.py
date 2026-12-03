"""Daily household visit prioritisation for the 500-family register.

Ranking is done in SQLite so the phone never loads the whole register into
memory. Priority tiers follow the HC-05 brief:

1. High-risk pregnancy, overdue ANC-3/ANC-4, or delivery within two weeks.
2. Newborn follow-up or overdue primary immunisation.
3. Routine ANC or monthly hypertension/diabetes follow-up.
"""

from __future__ import annotations

import csv
import json
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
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

DEFAULT_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "config" / "register_schema.json"
FALLBACK_REQUIRED = {"household_id", "member_id", "name", "dob", "sex"}
CANONICAL_FIELDS = [
    "anchor_date", "household_id", "head_name", "village", "phone", "asha_id",
    "member_id", "name", "dob", "sex", "pregnant", "edd", "anc_visits_done",
    "risk_flags", "conditions", "next_anc_date", "pnc_due_date",
    "next_immunization_date", "immunization_due", "next_ncd_date", "ncd_condition",
]
_DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%d.%m.%Y")
PREGNANT_TRUE = {"1", "true", "yes", "y", "pregnant", "haan", "ha", "p"}
PREGNANT_FALSE = {"0", "false", "no", "n", "not pregnant", "", "np"}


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


def _normalise_header(value: str) -> str:
    return value.strip().lower().replace("-", "_").replace(" ", "_")


def _load_schema(schema_path: str | Path | None = None) -> dict[str, Any]:
    path = Path(schema_path) if schema_path else DEFAULT_SCHEMA_PATH
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"required": sorted(FALLBACK_REQUIRED), "aliases": {}}


def _resolve_columns(headers: list[str], schema: dict[str, Any]) -> tuple[dict[str, str], list[str]]:
    normalised = {_normalise_header(header): header for header in headers if header}
    aliases = schema.get("aliases", {})
    resolved: dict[str, str] = {}
    for canonical in CANONICAL_FIELDS:
        candidates = [canonical, *aliases.get(canonical, [])]
        for candidate in candidates:
            header = normalised.get(_normalise_header(candidate))
            if header:
                resolved[canonical] = header
                break
    required = schema.get("required") or sorted(FALLBACK_REQUIRED)
    missing = [field for field in required if field not in resolved]
    return resolved, missing


def _read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        headers = list(reader.fieldnames or [])
        rows = list(reader)
    return headers, rows


def _value(row: dict[str, str], resolved: dict[str, str], key: str, default: str = "") -> str:
    header = resolved.get(key)
    if not header:
        return default
    value = row.get(header)
    return default if value is None else str(value).strip()


def _date(value: str | None) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        pass
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"invalid date: {value!r}")


def _int(value: str | None) -> int | None:
    if value is None or not str(value).strip():
        return None
    return int(float(str(value).strip()))


def _pregnant(value: str | None) -> int:
    token = (value or "").strip().lower()
    if token in PREGNANT_TRUE:
        return 1
    if token in PREGNANT_FALSE:
        return 0
    raise ValueError(f"invalid pregnant value: {value!r}")


def _sex(value: str | None) -> str:
    token = (value or "").strip()
    lowered = token.lower()
    if lowered in {"m", "male", "1"}:
        return "M"
    if lowered in {"f", "female", "2"}:
        return "F"
    return token


def validate_register_csv(csv_path: str | Path, schema_path: str | Path | None = None) -> dict[str, Any]:
    """Validate a register export without touching the database."""
    path = Path(csv_path)
    schema = _load_schema(schema_path)
    headers, rows = _read_csv(path)
    resolved, missing = _resolve_columns(headers, schema)
    errors: list[str] = []
    warnings: list[str] = []
    if missing:
        errors.append(f"missing columns: {', '.join(sorted(missing))}")
    if not rows:
        errors.append("register CSV is empty")

    seen_members: set[str] = set()
    households: dict[str, set[tuple[str, str, str]]] = {}
    for line, row in enumerate(rows, start=2):
        household_id = _value(row, resolved, "household_id")
        member_id = _value(row, resolved, "member_id")
        if not household_id:
            errors.append(f"row {line}: missing household_id")
        if not member_id:
            errors.append(f"row {line}: missing member_id")
        elif member_id in seen_members:
            errors.append(f"row {line}: duplicate member_id {member_id!r}")
        seen_members.add(member_id)

        for field in ("name", "dob", "sex"):
            if not _value(row, resolved, field):
                errors.append(f"row {line}: missing {field}")

        for field in ("dob", "edd", "next_anc_date", "pnc_due_date", "next_immunization_date", "next_ncd_date"):
            raw = _value(row, resolved, field)
            if raw:
                try:
                    _date(raw)
                except ValueError as exc:
                    errors.append(f"row {line}: {field}: {exc}")

        try:
            pregnant = _pregnant(_value(row, resolved, "pregnant"))
        except ValueError as exc:
            errors.append(f"row {line}: {exc}")
            pregnant = 0
        if pregnant and not _value(row, resolved, "edd"):
            warnings.append(f"row {line}: pregnant member has no EDD")

        if household_id:
            households.setdefault(household_id, set()).add(
                (
                    _value(row, resolved, "head_name"),
                    _value(row, resolved, "village"),
                    _value(row, resolved, "phone"),
                )
            )

    for household_id, values in households.items():
        if len(values) > 1:
            warnings.append(f"household {household_id}: conflicting head/village/phone across rows")

    anchor = None
    if rows:
        raw_anchor = _value(rows[0], resolved, "anchor_date")
        if raw_anchor:
            try:
                anchor = _date(raw_anchor)
            except ValueError as exc:
                errors.append(f"anchor_date: {exc}")

    return {
        "ok": not errors,
        "errors": errors[:100],
        "warnings": warnings[:100],
        "members": len(rows),
        "households": len(households),
        "anchor_date": anchor,
        "resolved_columns": resolved,
        "missing_columns": missing,
    }


def load_register_csv(
    conn: sqlite3.Connection,
    csv_path: str | Path,
    replace: bool = True,
    schema_path: str | Path | None = None,
) -> dict[str, int]:
    path = Path(csv_path)
    schema = _load_schema(schema_path)
    headers, rows = _read_csv(path)
    resolved, missing = _resolve_columns(headers, schema)
    if missing:
        raise ValueError(f"register CSV missing columns: {sorted(missing)}")
    if not rows:
        raise ValueError(f"register CSV is empty: {path}")

    anchor = _date(_value(rows[0], resolved, "anchor_date")) or date.today().isoformat()
    init_register_schema(conn)
    households: dict[str, tuple] = {}
    members: list[tuple] = []
    for line, row in enumerate(rows, start=2):
        try:
            household_id = _value(row, resolved, "household_id")
            if not household_id:
                raise ValueError("missing household_id")
            households[household_id] = (
                household_id,
                _value(row, resolved, "head_name"),
                _value(row, resolved, "village"),
                _value(row, resolved, "phone"),
                _value(row, resolved, "asha_id"),
            )
            members.append(
                (
                    _value(row, resolved, "member_id"),
                    household_id,
                    _value(row, resolved, "name"),
                    _date(_value(row, resolved, "dob")),
                    _sex(_value(row, resolved, "sex")),
                    _pregnant(_value(row, resolved, "pregnant")),
                    _date(_value(row, resolved, "edd")),
                    _int(_value(row, resolved, "anc_visits_done")),
                    _value(row, resolved, "risk_flags"),
                    _value(row, resolved, "conditions"),
                    _date(_value(row, resolved, "next_anc_date")),
                    _date(_value(row, resolved, "pnc_due_date")),
                    _date(_value(row, resolved, "next_immunization_date")),
                    _value(row, resolved, "immunization_due"),
                    _date(_value(row, resolved, "next_ncd_date")),
                    _value(row, resolved, "ncd_condition"),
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
