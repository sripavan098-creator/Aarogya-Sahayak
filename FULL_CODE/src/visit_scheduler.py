"""Daily visit list scheduler implementing 09_VIS_daily_visit_list_rules.md."""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pandas as pd


def _norm_code(code: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(code).strip().lower())


def _parse_date(val: Any) -> date | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.lower() == "nan":
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _parse_float(val: Any) -> float | None:
    s = str(val or "").strip()
    if not s or s.lower() == "nan":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _parse_bp(val: Any) -> tuple[int, int] | None:
    s = str(val or "").strip()
    if not s or "/" not in s:
        return None
    parts = s.split("/", 1)
    try:
        sys_v = int(float(parts[0].strip()))
        dia_v = int(float(parts[1].strip()))
    except ValueError:
        return None
    if sys_v <= 0 or dia_v <= 0:
        return None
    return sys_v, dia_v


def _parse_dated_codes(cell: str) -> dict[str, date]:
    """Parse 'CODE:YYYY-MM-DD;...' keeping the earliest date for duplicate codes (VIS-1.4)."""
    out: dict[str, date] = {}
    for part in str(cell or "").split(";"):
        part = part.strip()
        if ":" not in part:
            continue
        code, dt_str = part.split(":", 1)
        nc = _norm_code(code)
        dt = _parse_date(dt_str)
        if nc and dt is not None:
            if nc not in out or dt < out[nc]:
                out[nc] = dt
    return out


class VisitScheduler:
    """Config-driven daily visit list generator following VIS-1 through VIS-6."""

    def __init__(self, rules_path: Path):
        self.rules = json.loads(Path(rules_path).read_text(encoding="utf-8"))
        self.today = date.fromisoformat(self.rules["today"])
        self.horizon = int(self.rules["upcoming_horizon_days"])
        self.grace = int(self.rules["grace_days"])
        self.followup_days = int(self.rules["followup_interval_days"])
        self.td2_gap = int(self.rules["td2_gap_days"])
        self.hr = self.rules["high_risk_thresholds"]

    def _is_high_risk(self, row: dict[str, str], age_days: int | None) -> tuple[bool, bool]:
        """Return (is_high_risk_for_all_items, is_hrp_followup_needed)."""
        hr_preg = False
        if row.get("pregnant", "").strip().upper() == "Y":
            hb = _parse_float(row.get("last_hb_gdl"))
            if hb is not None and hb < float(self.hr["pregnancy_hb_below_gdl"]):
                hr_preg = True
            bp = _parse_bp(row.get("last_anc_bp"))
            if bp is not None and (bp[0] >= int(self.hr["systolic_at_or_above"]) or bp[1] >= int(self.hr["diastolic_at_or_above"])):
                hr_preg = True

        hr_newborn = age_days is not None and 0 <= age_days <= int(self.hr["newborn_age_max_days"])

        hr_muac = False
        if age_days is not None and int(self.rules["muac_age_from_days"]) <= age_days <= int(self.rules["muac_age_to_days"]):
            muac = _parse_float(row.get("last_muac_cm"))
            oedema = row.get("bilateral_pitting_oedema", "").strip().upper() == "Y"
            if (muac is not None and muac < float(self.hr["muac_below_cm"])) or oedema:
                hr_muac = True

        hr_ncd = False
        ncd = row.get("ncd_condition", "").strip().upper()
        if ncd in {"HTN", "DM", "HTN+DM"}:
            bp = _parse_bp(row.get("last_bp_reading"))
            if bp is not None and (bp[0] >= int(self.hr["systolic_at_or_above"]) or bp[1] >= int(self.hr["diastolic_at_or_above"])):
                hr_ncd = True

        return (hr_preg or hr_newborn or hr_muac or hr_ncd), hr_preg

    def _status_from_due(self, due_date: date, overdue_after: date) -> str | None:
        if due_date > self.today + timedelta(days=self.horizon):
            return None
        if due_date > self.today:
            return "due_this_week"
        if self.today > overdue_after:
            return "overdue"
        return "due_today"

    def generate(self, register_df: pd.DataFrame) -> pd.DataFrame:
        rows: list[tuple[str, str, int, str, str]] = []
        for _, rec in register_df.iterrows():
            r = {k: str(v) if v is not None else "" for k, v in rec.to_dict().items()}
            mid = r["member_id"].strip()
            dob = _parse_date(r.get("dob"))
            age_days = (self.today - dob).days if dob is not None else None
            is_hr, is_hrp = self._is_high_risk(r, age_days)

            member_items: list[tuple[str, str, date | None]] = []

            # 1. Pregnant women: ANC, Td, HRP-followup (VIS-2)
            if r.get("pregnant", "").strip().upper() == "Y":
                lmp = _parse_date(r.get("lmp_date"))
                anc_dates = sorted([dt for x in r.get("anc_visit_dates", "").split(";") if (dt := _parse_date(x)) is not None])
                if lmp is not None:
                    k = len(anc_dates) + 1
                    if 1 <= k <= len(self.rules["anc_windows"]):
                        win = self.rules["anc_windows"][k - 1]
                        due_dt = lmp + timedelta(days=int(win["opens_days"]))
                        close_dt = lmp + timedelta(days=int(win["closes_days"]))
                        edd_dt = lmp + timedelta(days=280)
                        if self.today > edd_dt:
                            member_items.append((win["item"], "overdue", due_dt))
                        else:
                            st = self._status_from_due(due_dt, close_dt)
                            if st:
                                member_items.append((win["item"], st, due_dt))

                # VIS-2.2 Td in pregnancy (only once first ANC check-up is recorded)
                if anc_dates:
                    td_done = _parse_dated_codes(r.get("td_doses", ""))
                    first_anc = anc_dates[0]
                    if r.get("td_booster_eligible", "").strip().upper() == "Y":
                        if _norm_code("Td-BST") not in td_done:
                            st = self._status_from_due(first_anc, first_anc + timedelta(days=self.grace))
                            if st:
                                member_items.append(("Td-BST", st, first_anc))
                    else:
                        td1_key = _norm_code("Td-1")
                        td2_key = _norm_code("Td-2")
                        if td1_key not in td_done:
                            st = self._status_from_due(first_anc, first_anc + timedelta(days=self.grace))
                            if st:
                                member_items.append(("Td-1", st, first_anc))
                        elif td2_key not in td_done:
                            td2_due = td_done[td1_key] + timedelta(days=self.td2_gap)
                            st = self._status_from_due(td2_due, td2_due + timedelta(days=self.grace))
                            if st:
                                member_items.append(("Td-2", st, td2_due))

                if is_hrp:
                    member_items.append(("HRP-followup", "due_today", self.today))

            # 2. Children vaccines (VIS-3)
            if dob is not None and age_days is not None and 0 <= age_days <= int(self.rules["vaccine_list_age_to_days"]):
                got = _parse_dated_codes(r.get("child_vaccines", ""))
                for v in self.rules["vaccines"]:
                    code = v["item"]
                    nc = _norm_code(code)
                    if nc in got:
                        continue
                    prev = v["prev"]
                    if prev is not None and _norm_code(prev) not in got:
                        continue
                    not_after = int(v["not_after_days"])
                    if age_days > not_after:
                        continue
                    due_dt = dob + timedelta(days=int(v["due_days"]))
                    if prev is not None and v["min_gap_days"] is not None:
                        prev_due = got[_norm_code(prev)] + timedelta(days=int(v["min_gap_days"]))
                        if prev_due > due_dt:
                            due_dt = prev_due
                    not_after_dt = dob + timedelta(days=not_after)
                    if due_dt > not_after_dt:
                        continue
                    if due_dt > self.today + timedelta(days=self.horizon):
                        continue
                    if due_dt > self.today:
                        st = "due_this_week"
                    else:
                        overdue_dt = min(due_dt + timedelta(days=self.grace), not_after_dt)
                        # VIS-3.1: becomes overdue 28 days after due date, or on the day child reaches not_after_age
                        if self.today > due_dt + timedelta(days=self.grace) or self.today >= not_after_dt:
                            st = "overdue"
                        else:
                            st = "due_today"
                    member_items.append((code, st, due_dt))

            # 3. Newborns HBNC (VIS-4)
            if dob is not None and age_days is not None and 0 <= age_days <= int(self.rules["hbnc_age_to_days"]):
                place = "home" if r.get("place_of_delivery", "").strip().lower() == "home" else "institution"
                sched_days = [int(x) for x in self.rules["hbnc_days"][place]]
                done_days = {int(x.strip()) for x in r.get("hbnc_visits_done", "").split(";") if x.strip().isdigit()}
                past_or_today = [(d, dob + timedelta(days=d - 1)) for d in sched_days if dob + timedelta(days=d - 1) <= self.today]
                future = [(d, dob + timedelta(days=d - 1)) for d in sched_days if dob + timedelta(days=d - 1) > self.today]
                listed_hbnc = False
                if past_or_today:
                    latest_d, latest_dt = past_or_today[-1]
                    if latest_d not in done_days:
                        st = "due_today" if latest_dt == self.today else "overdue"
                        member_items.append((f"HBNC-D{latest_d}", st, latest_dt))
                        listed_hbnc = True
                if not listed_hbnc and future:
                    next_d, next_dt = future[0]
                    if next_dt <= self.today + timedelta(days=self.horizon) and next_d not in done_days:
                        member_items.append((f"HBNC-D{next_d}", "due_this_week", next_dt))

            # 4. MUAC check (VIS-5.2)
            if dob is not None and age_days is not None and int(self.rules["muac_age_consider_from_days"]) <= age_days <= int(self.rules["muac_age_to_days"]):
                last_muac = _parse_date(r.get("last_muac_date"))
                due_dt = (last_muac + timedelta(days=self.followup_days)) if last_muac else (dob + timedelta(days=int(self.rules["muac_age_from_days"])))
                st = self._status_from_due(due_dt, due_dt + timedelta(days=self.grace))
                if st:
                    member_items.append(("MUAC-check", st, due_dt))

            # 5. NCD follow-up (VIS-5.3)
            ncd = r.get("ncd_condition", "").strip().upper()
            if "HTN" in ncd:
                last_bp_dt = _parse_date(r.get("last_bp_check_date"))
                if last_bp_dt is None:
                    member_items.append(("BP-followup", "overdue", self.today))
                else:
                    due_dt = last_bp_dt + timedelta(days=self.followup_days)
                    st = self._status_from_due(due_dt, due_dt + timedelta(days=self.grace))
                    if st:
                        member_items.append(("BP-followup", st, due_dt))
            if "DM" in ncd:
                last_sug_dt = _parse_date(r.get("last_sugar_check_date"))
                if last_sug_dt is None:
                    member_items.append(("Sugar-followup", "overdue", self.today))
                else:
                    due_dt = last_sug_dt + timedelta(days=self.followup_days)
                    st = self._status_from_due(due_dt, due_dt + timedelta(days=self.grace))
                    if st:
                        member_items.append(("Sugar-followup", st, due_dt))

            # Assign priority (VIS-6.1)
            seen: set[str] = set()
            for item_code, st, due_dt in member_items:
                nk = _norm_code(item_code)
                if nk in seen:
                    continue
                seen.add(nk)
                if st == "due_this_week":
                    prio = 3
                elif is_hr or item_code == "HRP-followup":
                    prio = 1
                else:
                    prio = 2
                rows.append((mid, item_code, prio, st, due_dt.isoformat() if due_dt else ""))

        df = pd.DataFrame(rows, columns=["member_id", "due_item", "priority", "status", "due_date"])
        if not df.empty:
            df = df.sort_values(["priority", "member_id", "due_item"]).reset_index(drop=True)
        return df


def missed_critical_rollup(visit_df: pd.DataFrame, register_df: pd.DataFrame) -> pd.DataFrame:
    """End-of-day Priority 1 rollup for ANM supervisor."""
    if visit_df.empty:
        return visit_df
    p1 = visit_df[visit_df["priority"].astype(int) == 1].copy()
    if p1.empty:
        return p1
    meta = register_df[["member_id", "household_id", "village", "asha_id", "name"]].drop_duplicates("member_id")
    return p1.merge(meta, on="member_id", how="left").sort_values(["village", "asha_id", "household_id"])
