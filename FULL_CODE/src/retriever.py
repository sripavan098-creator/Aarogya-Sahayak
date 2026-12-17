"""Offline BM25 + keyword-boosted protocol retriever and extractive answer synthesizer."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from normalizer import TextNormalizer


@dataclass
class ProtocolSection:
    section_id: str
    doc_code: str
    title: str
    body: str
    full_text: str


class ProtocolRetriever:
    """Indexes 01_*.md..09_*.md leaf sections and extracts concise <=400-char grounded answers."""

    def __init__(self, protocols_dir: Path, normalizer: TextNormalizer, k1: float = 1.5, b: float = 0.75):
        self.normalizer = normalizer
        self.k1 = k1
        self.b = b
        self.sections: dict[str, ProtocolSection] = {}
        self._load(protocols_dir)
        self._build_index()

    def _load(self, protocols_dir: Path) -> None:
        sec_re = re.compile(r"^###\s+([A-Z]{2,4}-\d+\.\d+)\s+(.*)$")
        cur_id: str | None = None
        cur_title = ""
        cur_lines: list[str] = []

        def flush() -> None:
            if cur_id is not None:
                body = "\n".join(cur_lines).strip()
                full = f"{cur_title}\n{body}".strip()
                self.sections[cur_id] = ProtocolSection(
                    section_id=cur_id,
                    doc_code=cur_id.split("-")[0],
                    title=cur_title.strip(),
                    body=body,
                    full_text=full,
                )

        for path in sorted(Path(protocols_dir).glob("*.md")):
            for line in path.read_text(encoding="utf-8").splitlines():
                m = sec_re.match(line)
                if m:
                    flush()
                    cur_id = m.group(1)
                    cur_title = m.group(2)
                    cur_lines = []
                elif line.startswith("#"):
                    flush()
                    cur_id = None
                    cur_title = ""
                    cur_lines = []
                elif cur_id is not None:
                    cur_lines.append(line)
        flush()

    def _build_index(self) -> None:
        self.ids = list(self.sections.keys())
        self.toks = [self.normalizer.tokenize(self.sections[sid].full_text) for sid in self.ids]
        self.title_toks = [set(self.normalizer.tokenize(self.sections[sid].title)) for sid in self.ids]
        self.avg_len = sum(len(t) for t in self.toks) / max(1, len(self.toks))
        self.df = Counter(t for doc in self.toks for t in set(doc))
        self.tf = [Counter(doc) for doc in self.toks]
        self.n_docs = len(self.ids)

    def search(self, query: str, k: int = 3, exclude_doc_codes: set[str] | None = None) -> list[tuple[float, str]]:
        q_toks = self.normalizer.tokenize(query)
        q_set = set(q_toks)
        scores: list[tuple[float, str]] = []
        for i, tf in enumerate(self.tf):
            sid = self.ids[i]
            if exclude_doc_codes and self.sections[sid].doc_code in exclude_doc_codes:
                continue
            dl = len(self.toks[i])
            s = 0.0
            for t in q_toks:
                if t not in tf:
                    continue
                idf = math.log(1.0 + (self.n_docs - self.df[t] + 0.5) / (self.df[t] + 0.5))
                s += idf * tf[t] * (self.k1 + 1.0) / (tf[t] + self.k1 * (1.0 - self.b + self.b * dl / self.avg_len))
            # Title overlap boost
            title_overlap = len(q_set & self.title_toks[i])
            if title_overlap:
                s += 1.5 * title_overlap
            # Deprioritize VIS operational rules unless query asks about visit list / overdue / due / priority
            if self.sections[sid].doc_code == "VIS" and not (q_set & {"list", "overdue", "priority", "due", "register"}):
                s *= 0.65
            scores.append((s, sid))
        scores.sort(reverse=True)
        return scores[:k]

    @staticmethod
    def _clean_markdown(text: str) -> str:
        t = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
        t = re.sub(r"\*([^*]+)\*", r"\1", t)
        t = re.sub(r"^[-•]\s*", "", t, flags=re.MULTILINE)
        t = re.sub(r"[|`#>]", " ", t)
        return re.sub(r"\s+", " ", t).strip()

    def synthesize_answer(self, query: str, top_k: int = 2, max_chars: int = 400) -> tuple[str, list[str]]:
        # For non-escalation queries, prefer non-ESC/non-SCP sections unless nothing else matches well
        hits = self.search(query, k=top_k, exclude_doc_codes={"ESC", "SCP"})
        if not hits or hits[0][0] <= 0.0:
            hits = self.search(query, k=top_k)
        primary_sid = hits[0][1]
        cited = [primary_sid]
        if len(hits) > 1 and hits[1][0] >= 0.85 * hits[0][0] and hits[1][1] != primary_sid:
            cited.append(hits[1][1])

        sec = self.sections[primary_sid]
        q_toks = set(self.normalizer.tokenize(query))
        raw_lines = [ln.strip() for ln in sec.body.splitlines() if ln.strip() and not ln.strip().startswith("|---")]
        scored_lines: list[tuple[float, int, str]] = []
        for idx, ln in enumerate(raw_lines):
            cleaned = self._clean_markdown(ln)
            if not cleaned:
                continue
            ltoks = set(self.normalizer.tokenize(cleaned))
            overlap = len(q_toks & ltoks)
            has_num = 1.0 if re.search(r"\d", cleaned) else 0.0
            scored_lines.append((overlap + 0.3 * has_num, idx, cleaned))

        scored_lines.sort(key=lambda x: (-x[0], x[1]))
        chosen: list[tuple[int, str]] = []
        cur_len = len(f"({primary_sid}) ")
        for _, idx, txt in scored_lines:
            if cur_len + len(txt) + 1 <= max_chars or not chosen:
                chosen.append((idx, txt))
                cur_len += len(txt) + 1
            if cur_len >= max_chars - 40:
                break
        chosen.sort(key=lambda x: x[0])
        body_text = " ".join(txt for _, txt in chosen)
        ans = f"{body_text} ({', '.join(cited)})"
        return ans[:max_chars], cited[:2]
