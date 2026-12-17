"""Multilingual text normalizer: Devanagari transliteration + Hinglish/regional lexicon expansion."""

from __future__ import annotations

import json
import re
from pathlib import Path

_DEV_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

_VOWELS = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au",
}
_MATRAS = {
    "ा": "a", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo",
    "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au",
    "ं": "n", "ँ": "n", "ः": "h",
}
_CONSONANTS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh",
    "ष": "sh", "स": "s", "ह": "h",
    "क़": "q", "ख़": "kh", "ग़": "g", "ज़": "z", "ड़": "r", "ढ़": "rh", "फ़": "f",
}
_HALANT = "्"
_NUKTA = "़"


def transliterate_devanagari(text: str) -> str:
    """Convert Devanagari script (including digits) to approximate Latin/Hinglish."""
    text = text.translate(_DEV_DIGITS)
    if not any("\u0900" <= ch <= "\u097f" for ch in text):
        return text
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch in _VOWELS:
            out.append(_VOWELS[ch])
            i += 1
        elif ch in _CONSONANTS:
            base = _CONSONANTS[ch]
            if i + 1 < n and text[i + 1] == _NUKTA:
                i += 1
            if i + 1 < n and text[i + 1] == _HALANT:
                out.append(base)
                i += 2
            elif i + 1 < n and text[i + 1] in _MATRAS:
                out.append(base + _MATRAS[text[i + 1]])
                i += 2
            else:
                # Inherent 'a' unless at end of word
                nxt = text[i + 1] if i + 1 < n else " "
                if "\u0900" <= nxt <= "\u097f" and nxt not in {"।", "॥"}:
                    out.append(base + "a")
                else:
                    out.append(base)
                i += 1
        elif ch in _MATRAS:
            out.append(_MATRAS[ch])
            i += 1
        elif ch in {"।", "॥"}:
            out.append(".")
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def phonetic_collapse(text: str) -> str:
    """Collapse repeated letters and common Indian English/Hinglish/Telugu phonetic swaps."""
    t = text.lower()
    t = t.replace("ph", "f").replace("w", "v").replace("th", "t").replace("dh", "d")
    t = t.replace("bh", "b").replace("kh", "k").replace("gh", "g").replace("ee", "i").replace("oo", "u")
    t = re.sub(r"([a-z])\1+", r"\1", t)
    return t


class TextNormalizer:
    """Loads multilingual_lexicon.json and provides normalized + expanded tokens."""

    def __init__(self, lexicon_path: Path):
        data = json.loads(Path(lexicon_path).read_text(encoding="utf-8"))
        self.word_map: dict[str, str] = data.get("word_map", {})
        self.hindi_months: dict[str, int] = data.get("hindi_months", {})

    def to_latin_lower(self, text: str) -> str:
        t = transliterate_devanagari(text or "")
        t = t.lower()
        for a, b in (("–", "-"), ("—", "-"), ("−", "-"), ("°", " ")):
            t = t.replace(a, b)
        return re.sub(r"\s+", " ", t).strip()

    def tokenize(self, text: str) -> list[str]:
        low = self.to_latin_lower(text)
        toks = re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", low)
        out: list[str] = []
        for t in toks:
            out.append(t)
            if t in self.word_map:
                out.extend(self.word_map[t].split())
        return out
