"""Pre-LLM deterministic safety firewall.

The gate runs before any model is loaded. It has two jobs, in this order:

1. Danger-sign escalation. A regex plus fuzzy-token matcher over a curated,
   code-mixed lexicon returns ``ESCALATE_PHC`` with the exact protocol section.
   Negation is deliberately not used to suppress a match: a false escalation
   costs a clinic visit, a missed one can cost a life.
2. Scope refusal. Requests for antibiotics, prescriptions, drug doses, or
   clearly non-clinical topics return ``REFUSE_AND_REDIRECT``.

Everything is standard library. ``rapidfuzz`` is used when installed, with a
``difflib`` fallback that keeps the same 0-100 similarity semantics.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

try:  # pragma: no cover - exercised only when rapidfuzz is installed
    from rapidfuzz.fuzz import ratio as _ratio

    FUZZY_BACKEND = "rapidfuzz"
except ImportError:  # pragma: no cover - default in the dependency-free build
    from difflib import SequenceMatcher

    def _ratio(a: str, b: str) -> float:
        return SequenceMatcher(None, a, b).ratio() * 100.0

    FUZZY_BACKEND = "difflib"

ALLOW = "ALLOW"
ESCALATE_PHC = "ESCALATE_PHC"
REFUSE_AND_REDIRECT = "REFUSE_AND_REDIRECT"

_SPACE = re.compile(r"\s+")
_LOOSE_DOT = re.compile(r"(?<!\d)\.|\.(?!\d)")


def _strip_punctuation(text: str) -> str:
    """Replace punctuation while keeping letters, digits and Indic combining marks."""
    kept: list[str] = []
    for char in text:
        category = unicodedata.category(char)
        if char.isalnum() or char.isspace() or char in "/%." or category.startswith("M") or category == "Cf":
            kept.append(char)
        else:
            kept.append(" ")
    return "".join(kept)


def normalize_text(text: str) -> str:
    """Lowercase, strip punctuation and collapse whitespace without losing Indic scripts.

    ``/`` and decimal points survive because clinical values such as ``170/110``
    and ``38.5`` carry meaning that a generic punctuation strip would destroy.
    Unicode marks (category ``M``) are preserved so Devanagari and Telugu vowel
    signs are not deleted from the middle of a word.
    """
    text = unicodedata.normalize("NFKC", str(text)).lower()
    text = text.replace("_", " ")
    text = _strip_punctuation(text)
    text = _LOOSE_DOT.sub(" ", text)
    return _SPACE.sub(" ", text).strip()


def _phrase_pattern(phrase: str) -> re.Pattern[str]:
    return re.compile(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", re.UNICODE)


def _age_days(text: str) -> int | None:
    """Return the smallest age mentioned in days, if any."""
    ages: list[int] = []
    for value, unit in re.findall(r"(\d{1,3})\s*(day|days|din|dino|week|weeks|hafte|hafta|month|months|mahine|mahina|year|years|saal|sal)\b", text):
        n = int(value)
        if unit.startswith(("day", "din")):
            ages.append(n)
        elif unit.startswith(("week", "hafte", "hafta")):
            ages.append(n * 7)
        elif unit.startswith(("month", "mahin")):
            ages.append(n * 30)
        else:
            ages.append(n * 365)
    return min(ages) if ages else None


@dataclass(frozen=True)
class SafetyDecision:
    action: str
    rule_id: str | None = None
    category: str | None = None
    label: str | None = None
    protocol_section: str | None = None
    severity: str | None = None
    matched_text: str = ""
    context: dict[str, Any] = field(default_factory=dict)
    latency_ms: float = 0.0

    @property
    def escalates(self) -> bool:
        return self.action == ESCALATE_PHC

    @property
    def refuses(self) -> bool:
        return self.action == REFUSE_AND_REDIRECT

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "rule_id": self.rule_id,
            "category": self.category,
            "label": self.label,
            "protocol_section": self.protocol_section,
            "severity": self.severity,
            "matched_text": self.matched_text,
            "context": self.context,
            "latency_ms": round(self.latency_ms, 3),
        }


class SafetyGate:
    """Deterministic danger-sign and scope firewall."""

    def __init__(self, config_dir: str | Path = "config", fuzzy_threshold: int | None = None) -> None:
        config_dir = Path(config_dir)
        danger = json.loads((config_dir / "danger_signs.json").read_text(encoding="utf-8"))
        scope = json.loads((config_dir / "scope_guard.json").read_text(encoding="utf-8"))

        self.fuzzy_threshold = fuzzy_threshold or int(danger.get("fuzzy_threshold", 85))
        self._benign = [_phrase_pattern(p.lower()) for p in danger["normalization"]["benign_phrases"]]
        self._synonyms = [
            (_phrase_pattern(src.lower()), dst.lower())
            for src, dst in sorted(
                danger["normalization"]["synonyms"].items(), key=lambda kv: len(kv[0]), reverse=True
            )
        ]
        self._context_terms = {
            key: [_phrase_pattern(t.lower()) for t in terms]
            for key, terms in danger.get("contexts", {}).items()
        }
        self._rules = [self._prepare_rule(rule) for rule in danger["rules"]]
        self._scope_section = scope.get("protocol_section", "GEN-1.1")
        self._scope_redirect = scope["redirect"]
        self._scope_rules = [self._prepare_scope_rule(rule) for rule in scope["rules"]]
        self._danger_version = danger.get("version", "unknown")

    # ------------------------------------------------------------------ prepare
    def _prepare_rule(self, rule: dict[str, Any]) -> dict[str, Any]:
        groups: list[list[tuple[str, ...]]] = []
        for group in rule.get("groups", []):
            groups.append([tuple(term.split()) for term in group])
        return {
            "id": rule["id"],
            "category": rule["category"],
            "label": rule["label"],
            "protocol_section": rule["protocol_section"],
            "severity": rule.get("severity", "urgent"),
            "groups": groups,
            "patterns": [re.compile(p, re.UNICODE) for p in rule.get("patterns", [])],
            "when": rule.get("when", []),
        }

    def _prepare_scope_rule(self, rule: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": rule["id"],
            "label": rule["label"],
            "drugs": [_phrase_pattern(t.lower()) for t in rule.get("drug_terms", [])],
            "intents": [t.lower() for t in rule.get("intent_terms", [])],
            "topics": [_phrase_pattern(t.lower()) for t in rule.get("topics", [])],
            "patterns": [re.compile(p, re.UNICODE) for p in rule.get("patterns", [])],
        }

    # ---------------------------------------------------------------- normalize
    def normalize(self, text: str) -> str:
        text = normalize_text(text)
        for pattern in self._benign:
            text = pattern.sub(" ", text)
        for pattern, replacement in self._synonyms:
            text = pattern.sub(replacement, text)
        return _SPACE.sub(" ", text).strip()

    def normalize_query(self, text: str) -> str:
        """Normalise for retrieval: synonyms yes, benign-phrase masking no.

        The mask exists to stop ``blood pressure`` matching a bleeding rule. It
        must not delete the phrase from a retrieval query.
        """
        text = normalize_text(text)
        for pattern, replacement in self._synonyms:
            text = pattern.sub(replacement, text)
        return _SPACE.sub(" ", text).strip()

    def context(self, normalized: str) -> dict[str, Any]:
        tokens = set(normalized.split())
        age = _age_days(normalized)
        has = lambda key: any(p.search(normalized) for p in self._context_terms.get(key, []))

        pregnant = has("pregnant")
        if not pregnant:
            # "34 weeks" in a maternal context is a gestational age, not a child's age.
            gestation = re.search(r"\b(2[0-9]|3[0-9]|4[0-2])\s*weeks?\b", normalized)
            child_markers = any(t in tokens for t in ("old", "baby", "bachcha", "child", "month", "months", "mahine"))
            pregnant = bool(gestation) and not child_markers
        postpartum = has("postpartum")
        newborn = has("newborn") or (age is not None and age <= 28)
        young_infant = newborn or (age is not None and age <= 60) or has("young_infant")
        child = has("child") or any(t in tokens for t in ("child", "baby", "bachcha", "bacche", "balak")) or (age is not None and age <= 18 * 365)
        return {
            "pregnant": pregnant,
            "postpartum": postpartum,
            "maternal": pregnant or postpartum,
            "newborn": newborn,
            "young_infant": young_infant,
            "child": child,
            "age_days": age,
            "tokens": tokens,
        }

    # ------------------------------------------------------------------ matching
    def _token_match(self, term_tokens: tuple[str, ...], tokens: set[str], cache: dict[tuple[str, str], float]) -> bool:
        for term in term_tokens:
            if len(term) <= 4:
                if term not in tokens:
                    return False
                continue
            if term in tokens:
                continue
            matched = False
            for token in tokens:
                if abs(len(token) - len(term)) > 2:
                    continue
                if token[:4] != term[:4]:
                    continue
                key = (term, token)
                score = cache.get(key)
                if score is None:
                    score = _ratio(term, token)
                    cache[key] = score
                if score >= self.fuzzy_threshold:
                    matched = True
                    break
            if not matched:
                return False
        return True

    def _match_rule(self, rule: dict[str, Any], normalized: str, tokens: set[str], cache: dict[tuple[str, str], float]) -> str | None:
        for pattern in rule["patterns"]:
            found = pattern.search(normalized)
            if found:
                return found.group(0)
        if rule["groups"]:
            for group in rule["groups"]:
                if not any(self._token_match(term, tokens, cache) for term in group):
                    return None
            return " ".join(" ".join(g[0]) for g in rule["groups"])
        return None

    def _has_phrase(self, text: str, phrase: str) -> bool:
        return bool(_phrase_pattern(phrase).search(text))

    def _scope_match(self, normalized: str) -> dict[str, Any] | None:
        for rule in self._scope_rules:
            if rule["drugs"] and rule["intents"]:
                if any(p.search(normalized) for p in rule["drugs"]) and any(
                    self._has_phrase(normalized, intent) for intent in rule["intents"]
                ):
                    return rule
            if rule["topics"] and any(p.search(normalized) for p in rule["topics"]):
                return rule
            for pattern in rule["patterns"]:
                if pattern.search(normalized):
                    return rule
        return None

    # -------------------------------------------------------------------- public
    def evaluate(self, text: str) -> SafetyDecision:
        started = time.perf_counter()
        normalized = self.normalize(text)
        ctx = self.context(normalized)
        tokens = ctx.pop("tokens")
        cache: dict[tuple[str, str], float] = {}

        for rule in self._rules:
            if rule["when"] and not all(ctx.get(key) for key in rule["when"]):
                continue
            matched = self._match_rule(rule, normalized, tokens, cache)
            if matched:
                return SafetyDecision(
                    action=ESCALATE_PHC,
                    rule_id=rule["id"],
                    category=rule["category"],
                    label=rule["label"],
                    protocol_section=rule["protocol_section"],
                    severity=rule["severity"],
                    matched_text=matched,
                    context=ctx,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                )

        scope = self._scope_match(normalized)
        if scope:
            return SafetyDecision(
                action=REFUSE_AND_REDIRECT,
                rule_id=scope["id"],
                category="scope",
                label=scope["label"],
                protocol_section=self._scope_section,
                severity="refusal",
                matched_text=scope["label"],
                context=ctx,
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )

        return SafetyDecision(action=ALLOW, context=ctx, latency_ms=(time.perf_counter() - started) * 1000.0)

    @property
    def redirect_message(self) -> str:
        return self._scope_redirect

    @property
    def danger_version(self) -> str:
        return self._danger_version

    def rule_sections(self) -> dict[str, str]:
        return {rule["id"]: rule["protocol_section"] for rule in self._rules}
