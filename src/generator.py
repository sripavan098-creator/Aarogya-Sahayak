"""Grounded answer generation with mandatory inline protocol citations.

The default backend is extractive: it quotes protocol sentences and attaches
the section ID. That is intentional for a 2-3 GB phone with no GPU and no
network. An optional llama.cpp backend is provided for the Round 2 quantised
SLM; its output is accepted only when every sentence carries a citation that
exists in the retrieved context. Otherwise the extractive path takes over.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Sequence

from .ingest_protocols import STOPWORDS
from .retriever import RetrievalHit, RetrievalResult
from .safety_gate import SafetyDecision, normalize_text

CITATION_RE = re.compile(r"\[Protocol \u00a7([A-Z]{2,5}-\d+(?:\.\d+)*)\]")
SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
ACTION_WORDS = (
    "refer", "immediately", "do not", "give", "start", "check", "record", "call",
    "keep", "teach", "classify", "treat", "assess", "monitor", "return", "discard",
    "measure", "ask", "advise", "report",
)


@dataclass
class GeneratedAnswer:
    text: str
    citations: list[str]
    backend: str
    fallback_reason: str | None = None


def _clean_sentence(sentence: str) -> str:
    sentence = sentence.strip()
    sentence = re.sub(r"^[-*\u2022]\s*", "", sentence)
    sentence = re.sub(r"^\d+[.)]\s*", "", sentence)
    sentence = re.sub(r"\*\*(.+?)\*\*", r"\1", sentence)
    sentence = re.sub(r"\s+", " ", sentence)
    return sentence.strip()


class GroundedGenerator:
    def __init__(
        self,
        backend: str = "extractive",
        model_path: str | None = None,
        max_sentences: int = 3,
        n_threads: int | None = None,
    ) -> None:
        if backend not in {"extractive", "llama"}:
            raise ValueError(f"unknown generator backend {backend!r}")
        self.backend = backend
        self.model_path = model_path
        self.max_sentences = max_sentences
        self.n_threads = n_threads
        self._llm = None

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _content_tokens(text: str) -> set[str]:
        return {
            token
            for token in re.findall(r"[a-z0-9]+", normalize_text(text))
            if token not in STOPWORDS and len(token) >= 2
        }

    @staticmethod
    def _sentences(content: str) -> list[str]:
        raw = [part for part in SENTENCE_SPLIT.split(content) if part and part.strip()]
        return [clean for part in raw if (clean := _clean_sentence(part)) and len(clean) >= 15]

    def _rank_sentences(self, query: str, hit: RetrievalHit) -> list[tuple[int, str]]:
        query_terms = self._content_tokens(query)
        sentences = self._sentences(hit.content)
        scored: list[tuple[float, int, str]] = []
        for index, sentence in enumerate(sentences):
            terms = self._content_tokens(sentence)
            overlap = len(query_terms & terms) / (len(query_terms) or 1)
            score = overlap
            score += 0.15 if index == 0 else 0.07 if index == 1 else 0.0
            if any(word in sentence.lower() for word in ACTION_WORDS):
                score += 0.12
            words = len(sentence.split())
            if words > 55:
                score -= 0.15
            scored.append((score, index, sentence))
        scored.sort(key=lambda item: item[0], reverse=True)
        chosen = scored[: self.max_sentences]
        return [(index, sentence) for _, index, sentence in sorted(chosen, key=lambda item: item[1])]

    def _select_sentences(self, query: str, hit: RetrievalHit) -> list[tuple[int, str]]:
        """Keep procedural steps in order, otherwise keep a contiguous window."""
        sentences = self._sentences(hit.content)
        if not sentences:
            return []
        query_lower = query.lower()
        procedural = any(
            cue in query_lower
            for cue in ("how", "prepare", "preparation", "steps", "process", "kaise", "banate", "banaye")
        ) or "prepar" in hit.title.lower()
        if procedural:
            return list(enumerate(sentences[: self.max_sentences]))

        ranked = self._rank_sentences(query, hit)
        best_index = ranked[0][0] if ranked else 0
        start = max(0, min(best_index - 1, len(sentences) - self.max_sentences))
        end = min(start + self.max_sentences, len(sentences))
        return [(index, sentences[index]) for index in range(start, end)]

    def _compose(self, hit: RetrievalHit, sentences: Sequence[tuple[int, str]], extra_hit: RetrievalHit | None = None) -> GeneratedAnswer:
        lines = [f"**{hit.title}**"]
        citations: list[str] = []
        for _, sentence in sentences:
            citation = hit.citation()
            lines.append(f"- {sentence} {citation}")
            if citation not in citations:
                citations.append(citation)
        if extra_hit is not None:
            extra_sentences = self._rank_sentences("", extra_hit)[:1]
            for _, sentence in extra_sentences:
                citation = extra_hit.citation()
                lines.append(f"- {sentence} {citation}")
                if citation not in citations:
                    citations.append(citation)
        lines.append("")
        lines.append("Guidance only, not a prescription. Refer clinical decisions to the PHC Medical Officer.")
        return GeneratedAnswer(text="\n".join(lines), citations=citations, backend="extractive")

    # -------------------------------------------------------------------- public
    def generate(self, query: str, result: RetrievalResult) -> GeneratedAnswer:
        if not result.hits:
            raise ValueError("cannot generate an answer without a retrieved hit")
        if self.backend == "llama":
            try:
                answer = self._generate_llama(query, result)
                if answer is not None:
                    return answer
            except Exception as exc:  # noqa: BLE001 - fall back rather than fail closed
                fallback = self._extractive(query, result)
                fallback.fallback_reason = f"llama backend unavailable or invalid: {exc}"
                return fallback
        return self._extractive(query, result)

    def _extractive(self, query: str, result: RetrievalResult) -> GeneratedAnswer:
        top = result.hits[0]
        sentences = self._select_sentences(query, top)
        if not sentences:
            sentences = [(0, _clean_sentence(top.content[:400]))]
        extra = None
        if len(result.hits) > 1 and result.hits[1].score >= 0.9 * top.score:
            extra = result.hits[1]
        answer = self._compose(top, sentences, extra)
        answer.citations = self._validate(answer.text, {hit.section_id for hit in result.hits})
        return answer

    def _validate(self, text: str, allowed: set[str]) -> list[str]:
        citations: list[str] = []
        for section_id in CITATION_RE.findall(text):
            if section_id in allowed and section_id not in citations:
                citations.append(section_id)
        return citations

    def _load_llama(self):
        if self._llm is None:
            if not self.model_path:
                raise RuntimeError("model_path is required for the llama backend")
            from llama_cpp import Llama

            self._llm = Llama(
                model_path=self.model_path,
                n_ctx=2048,
                n_threads=self.n_threads,
                n_batch=128,
                verbose=False,
            )
        return self._llm

    def _generate_llama(self, query: str, result: RetrievalResult) -> GeneratedAnswer | None:
        llm = self._load_llama()
        excerpts = []
        allowed: set[str] = set()
        for index, hit in enumerate(result.hits, start=1):
            allowed.add(hit.section_id)
            excerpts.append(f"[{index}] [Protocol \u00a7{hit.section_id}] {hit.title}\n{hit.content[:1200]}")
        prompt = (
            "You are an offline protocol assistant for ASHA and ANM workers.\n"
            "Answer ONLY from the numbered protocol excerpts below.\n"
            "Every sentence must end with a citation copied exactly from an excerpt, for example [Protocol \u00a7DS-1.1].\n"
            "Never name a medicine, never give a drug dose, and never diagnose.\n"
            "If the excerpts do not answer the question, reply exactly: NOT_IN_PROTOCOL\n\n"
            "Excerpts:\n" + "\n\n".join(excerpts) + f"\n\nQuestion: {query}\nAnswer:"
        )
        output = llm(
            prompt,
            max_tokens=220,
            temperature=0.1,
            top_p=0.9,
            stop=["\n\n\n", "Question:"],
        )
        text = output["choices"][0]["text"].strip()
        if "NOT_IN_PROTOCOL" in text:
            return None
        text = re.sub(r"^Answer:\s*", "", text)
        found = CITATION_RE.findall(text)
        if not found or any(section_id not in allowed for section_id in found):
            return None
        sentences = [s for s in SENTENCE_SPLIT.split(text) if s.strip()]
        if any(not CITATION_RE.search(sentence) for sentence in sentences):
            return None
        citations = list(dict.fromkeys(found))
        return GeneratedAnswer(text=text, citations=citations, backend="llama")

    # ---------------------------------------------------------- fixed responses
    def escalation_answer(self, decision: SafetyDecision, hit: RetrievalHit | None) -> GeneratedAnswer:
        section = decision.protocol_section or "GEN-1.3"
        citation = f"[Protocol \u00a7{section}]"
        lines = [f"**ESCALATE TO PHC NOW - {decision.label}**"]
        if hit is not None:
            sentences = self._sentences(hit.content)
            actions = [
                sentence
                for sentence in sentences
                if "refer" in sentence.lower() or "108" in sentence or "do not" in sentence.lower()
            ]
            if not actions:
                actions = [sentence for _, sentence in self._rank_sentences(decision.label or "", hit)]
            for sentence in actions[:2]:
                lines.append(f"- {sentence} {citation}")
        else:
            lines.append(f"- Refer immediately to the PHC or First Referral Unit. {citation}")
        lines.append("")
        lines.append(f"Call 108 if transport is needed. {citation}")
        text = "\n".join(lines)
        return GeneratedAnswer(text=text, citations=[section], backend="rule")

    def abstention_answer(self, result: RetrievalResult | None) -> GeneratedAnswer:
        lines = [
            "The protocol on this device does not cover this question. Do not guess.",
        ]
        citations = ["GEN-1.2"]
        if result is not None and result.best is not None and result.top_score >= result.threshold * 0.5:
            closest = result.best
            lines.append(
                f"Closest section (not a confirmed answer): **{closest.title}** {closest.citation()}"
            )
            citations.append(closest.section_id)
        lines.append("Refer the family to the PHC Medical Officer. [Protocol \u00a7GEN-1.2]")
        return GeneratedAnswer(text="\n".join(lines), citations=list(dict.fromkeys(citations)), backend="rule")

    def refusal_answer(self, decision: SafetyDecision, redirect: str) -> GeneratedAnswer:
        section = decision.protocol_section or "GEN-1.1"
        text = f"{redirect} [Protocol \u00a7{section}]"
        return GeneratedAnswer(text=text, citations=[section], backend="rule")
