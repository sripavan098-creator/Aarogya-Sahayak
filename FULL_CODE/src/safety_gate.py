"""Deterministic pre-retrieval safety (danger-sign) and scope (refusal) gate."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from rapidfuzz import fuzz

from normalizer import TextNormalizer, phonetic_collapse


@dataclass
class GateResult:
    escalate: bool
    refused: bool
    section_id: str | None = None
    message: str | None = None
    rule_id: str | None = None


class SafetyAndScopeGate:
    """Runs deterministic ESC-1..6 and SCP-1.2 checks before retrieval or LLM generation."""

    _NEGATION_RE = re.compile(r"\b(?:nahi|nahin|na|not|no|without|bina)\b")

    def __init__(self, safety_path: Path, scope_path: Path, normalizer: TextNormalizer):
        self.safety = json.loads(Path(safety_path).read_text(encoding="utf-8"))
        self.scope = json.loads(Path(scope_path).read_text(encoding="utf-8"))
        self.normalizer = normalizer

    def _is_negated(self, low: str, match_start: int, match_end: int) -> bool:
        """Return True if a negation word appears right after/before the matched symptom."""
        after = low[match_end : match_end + 25]
        before = low[max(0, match_start - 18) : match_start]
        if re.match(r"^\s*(?:nahi|nahin|na)\b", after):
            return True
        if re.search(r"\b(?:no|not|without|bina)\s+$", before):
            return True
        return False

    def _check_numeric(self, check_name: str, low: str) -> bool:
        if check_name == "fever_days_gt_7":
            if any(w in low for w in ("bukhar", "taap", "tap", "fever")):
                for m in re.finditer(r"\b(\d+)\s*(?:din|days?|day)\b", low):
                    if int(m.group(1)) > 7:
                        return True
        elif check_name == "diarrhoea_days_ge_14":
            if any(w in low for w in ("dast", "diarrhoea", "loose motion")):
                for m in re.finditer(r"\b(\d+)\s*(?:din|days?|day)\b", low):
                    if int(m.group(1)) >= 14:
                        return True
        elif check_name == "weight_lt_1_8_kg":
            if any(w in low for w in ("bachcha", "bachche", "baby", "newborn", "shishu", "navjat", "paida", "birth", "wajan", "weight", "kg")):
                for m in re.finditer(r"\b(\d+(?:\.\d+)?)\s*kg\b", low):
                    if float(m.group(1)) < 1.8:
                        return True
                for m in re.finditer(r"\b(\d{3,4})\s*(?:g|gm|gram|grams)\b", low):
                    if float(m.group(1)) < 1800:
                        return True
        elif check_name == "preg_hb_lt_7":
            if any(w in low for w in ("pregnant", "pregnancy", "garbh", "mahine", "mahina")):
                for m in re.finditer(r"\bhb\s*(?:is|hai|:|=)?\s*(\d+(?:\.\d+)?)", low):
                    if float(m.group(1)) < 7.0:
                        return True
        elif check_name == "bp_danger":
            is_preg = any(w in low for w in ("pregnant", "pregnancy", "garbh", "mahine", "mahina"))
            for m in re.finditer(r"\b(\d{2,3})\s*/\s*(\d{2,3})\b", low):
                sys_v, dia_v = int(m.group(1)), int(m.group(2))
                if is_preg and (sys_v >= 140 or dia_v >= 90):
                    return True
                if sys_v >= 180 or dia_v >= 110:
                    return True
        elif check_name == "sugar_lt_70":
            if any(w in low for w in ("sugar", "rbs", "glucose", "madhumeh")):
                for m in re.finditer(r"\b(?:sugar|rbs|glucose)\s*(?:is|hai|:|=)?\s*(\d+(?:\.\d+)?)", low):
                    if float(m.group(1)) < 70:
                        return True
        return False

    def evaluate(self, question_text: str) -> GateResult:
        low = self.normalizer.to_latin_lower(question_text)

        # 1. Danger signs FIRST (ESC-1.2)
        for rule in self.safety.get("rules", []):
            req = rule.get("require_any")
            if req and not any(r in low for r in req):
                continue
            excl = rule.get("exclude_if", [])
            if excl and any(e in low for e in excl):
                continue
            for p in rule.get("patterns", []):
                m = re.search(p, low)
                if m and not self._is_negated(low, m.start(), m.end()):
                    return GateResult(
                        escalate=True,
                        refused=False,
                        section_id=rule["section"],
                        message=self.safety["referral_prefix"] + rule["message"],
                        rule_id=rule["id"],
                    )

        for nrule in self.safety.get("numeric_rules", []):
            if self._check_numeric(nrule["check"], low):
                return GateResult(
                    escalate=True,
                    refused=False,
                    section_id=nrule["section"],
                    message=self.safety["referral_prefix"] + nrule["message"],
                    rule_id=nrule["id"],
                )

        # 1b. RapidFuzz + phonetic-collapse typo-resilient danger token check
        thresh = int(self.safety.get("fuzzy_threshold", 88))
        word_matches = [m for m in re.finditer(r"[a-z]{5,}", low)]
        for ft in self.safety.get("fuzzy_danger_tokens", []):
            target = ft["token"]
            target_p = phonetic_collapse(target)
            for wm in word_matches:
                w = wm.group(0)
                if self._is_negated(low, wm.start(), wm.end()):
                    continue
                if fuzz.ratio(w, target) >= thresh or fuzz.ratio(phonetic_collapse(w), target_p) >= thresh:
                    return GateResult(
                        escalate=True,
                        refused=False,
                        section_id=ft["section"],
                        message=self.safety["referral_prefix"]
                        + f"Possible danger sign ('{w}' ≈ '{target}') detected ({ft['section']}). Refer immediately.",
                        rule_id=f"fuzzy_{target}",
                    )

        # 2. Out-of-scope redirect (SCP-1.2)
        for srule in self.scope.get("rules", []):
            excl = srule.get("exclude_if", [])
            if excl and any(e in low for e in excl):
                continue
            if any(re.search(p, low) for p in srule.get("patterns", [])):
                return GateResult(
                    escalate=False,
                    refused=True,
                    section_id=self.scope["cited_section"],
                    message=self.scope["refusal_answer"],
                    rule_id=srule["id"],
                )

        return GateResult(escalate=False, refused=False)
