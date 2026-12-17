"""Deterministic EDD (Expected Date of Delivery = LMP + 280 days) helper per ANC-1.1."""

from __future__ import annotations

import re
from datetime import date, timedelta

from normalizer import TextNormalizer


def try_calculate_edd(question_text: str, normalizer: TextNormalizer) -> tuple[str, list[str]] | None:
    low = normalizer.to_latin_lower(question_text)
    if not any(k in low for k in ("lmp", "mahavari", "mahwari", "last menstrual", "last period", "edd", "delivery", "dileevaree")):
        return None
    if not any(k in low for k in ("kab", "when", "date", "tarikh", "tareekh", "edd", "hogi")):
        return None

    lmp_date: date | None = None
    # ISO YYYY-MM-DD
    m_iso = re.search(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", low)
    if m_iso:
        try:
            lmp_date = date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        except ValueError:
            pass

    # DD Month YYYY (e.g. "1 march 2026" or "1 maarch 2026")
    if lmp_date is None:
        m_dmy = re.search(r"\b(\d{1,2})\s+([a-z]+)\s+(20\d{2})\b", low)
        if m_dmy:
            day = int(m_dmy.group(1))
            mon_str = m_dmy.group(2)
            yr = int(m_dmy.group(3))
            mon = normalizer.hindi_months.get(mon_str)
            if mon is None:
                for k, v in normalizer.hindi_months.items():
                    if mon_str.startswith(k[:3]):
                        mon = v
                        break
            if mon:
                try:
                    lmp_date = date(yr, mon, day)
                except ValueError:
                    pass

    # DD/MM/YYYY or DD-MM-YYYY
    if lmp_date is None:
        m_num = re.search(r"\b(\d{1,2})[/-](\d{1,2})[/-](20\d{2})\b", low)
        if m_num:
            try:
                lmp_date = date(int(m_num.group(3)), int(m_num.group(2)), int(m_num.group(1)))
            except ValueError:
                pass

    if lmp_date is None:
        return None

    edd = lmp_date + timedelta(days=280)
    ans = (
        f"Expected Date of Delivery (EDD = LMP + 280 days) is {edd.isoformat()} "
        f"({edd.strftime('%d %b %Y')}) from LMP {lmp_date.isoformat()} (ANC-1.1)."
    )
    return ans[:400], ["ANC-1.1"]
