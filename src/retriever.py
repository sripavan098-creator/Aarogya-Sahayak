"""Hybrid offline retrieval: SQLite FTS5 BM25 fused with dense cosine.

The fused score is ``0.45 * bm25_normalised + 0.55 * cosine``. BM25 is
normalised against the best lexical candidate for the query, while cosine is
used as an absolute similarity. If the best fused score falls below the
configured threshold, the caller must abstain instead of guessing.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from .ingest_protocols import STOPWORDS, connect, get_embedder
from .safety_gate import SafetyGate, normalize_text

TOKEN_RE = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class RetrievalHit:
    chunk_id: int
    section_id: str
    doc_id: str
    title: str
    breadcrumb: str
    content: str
    fts_raw: float
    fts_score: float
    dense_score: float
    score: float

    def citation(self, template: str = "[Protocol \u00a7{section_id}]") -> str:
        return template.format(section_id=self.section_id)


@dataclass
class RetrievalResult:
    query: str
    hits: list[RetrievalHit]
    top_score: float
    threshold: float
    abstained: bool
    latency_ms: float
    fts_terms: list[str] = field(default_factory=list)
    overlap_terms: list[str] = field(default_factory=list)

    @property
    def best(self) -> RetrievalHit | None:
        return self.hits[0] if self.hits else None

    def citations(self, template: str = "[Protocol \u00a7{section_id}]") -> list[str]:
        seen: list[str] = []
        for hit in self.hits:
            citation = hit.citation(template)
            if citation not in seen:
                seen.append(citation)
        return seen


class Retriever:
    def __init__(
        self,
        db_path: str | Path,
        embedder=None,
        config_path: str | Path = "config/retrieval.json",
        profile: str | None = None,
        normalizer: SafetyGate | None = None,
    ) -> None:
        self.db_path = str(db_path)
        self.config = json.loads(Path(config_path).read_text(encoding="utf-8"))
        self.embedder = embedder or get_embedder("hashing")
        self.normalizer = normalizer
        self.profile = profile or (self.embedder.name if self.embedder.name in self.config.get("profiles", {}) else None)
        profile_cfg = self.config.get("profiles", {}).get(self.profile, {}) if self.profile else {}
        self.bm25_weight = float(self.config.get("bm25_weight", 0.45))
        self.dense_weight = float(self.config.get("dense_weight", 0.55))
        self.threshold = float(profile_cfg.get("abstain_threshold", self.config.get("abstain_threshold", 0.42)))
        self.min_dense = float(profile_cfg.get("min_dense", self.config.get("min_dense", 0.0)))
        self.require_overlap = bool(
            profile_cfg.get("require_vocab_overlap", self.config.get("require_vocab_overlap", True))
        )
        self.expansions = {key.lower(): value for key, value in self.config.get("query_expansions", {}).items()}
        self.top_k = int(self.config.get("top_k", 5))
        self.candidate_pool = int(self.config.get("candidate_pool", 60))
        self.citation_template = self.config.get("citation_format", "[Protocol \u00a7{section_id}]")
        self._load()

    # ------------------------------------------------------------------ loading
    def _load(self) -> None:
        conn = connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT id, section_id, doc_id, title, breadcrumb, content, embedding, embedding_dim "
                "FROM protocol_chunks ORDER BY id"
            ).fetchall()
        finally:
            conn.close()
        if not rows:
            raise RuntimeError(f"no protocol chunks in {self.db_path}; run the ingest command first")
        self._rows = rows
        self._ids = [row["id"] for row in rows]
        self._vectors = [list(struct.unpack(f"<{row['embedding_dim']}f", row["embedding"])) for row in rows]
        self._norms = [math.sqrt(sum(v * v for v in vector)) or 1.0 for vector in self._vectors]
        self._vocab: set[str] = set()
        for row in rows:
            text = normalize_text(
                " ".join([row["section_id"], row["title"], row["breadcrumb"], row["content"]])
            )
            self._vocab.update(
                token for token in TOKEN_RE.findall(text) if token not in STOPWORDS and len(token) >= 2
            )
        try:  # optional acceleration, never required
            import numpy as np

            self._matrix = np.asarray(self._vectors, dtype="float32")
        except ImportError:  # pragma: no cover - dependency-free default
            self._matrix = None

    def refresh(self) -> None:
        self._load()

    # ------------------------------------------------------------------- helpers
    def _normalise(self, text: str) -> str:
        return self.normalizer.normalize_query(text) if self.normalizer else normalize_text(text)

    def _expand(self, normalized: str, terms: Sequence[str]) -> list[str]:
        extras: list[str] = []
        for term in terms:
            for extra in self.expansions.get(term, []):
                if extra not in extras:
                    extras.append(extra)
        for phrase, values in self.expansions.items():
            if " " in phrase and phrase in normalized:
                for value in values:
                    if value not in extras:
                        extras.append(value)
        return extras

    def _fts_terms(self, normalized: str) -> list[str]:
        terms: list[str] = []
        for token in TOKEN_RE.findall(normalized):
            if token in STOPWORDS or len(token) < 2:
                continue
            if token not in terms:
                terms.append(token)
        return terms

    def _fts_candidates(self, terms: Sequence[str]) -> dict[int, float]:
        if not terms:
            return {}
        match = " OR ".join(f"{term}*" if len(term) >= 4 else f'"{term}"' for term in terms)
        conn = connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT c.id AS id, bm25(protocol_fts, 8.0, 4.0, 2.0, 1.0) AS rank "
                "FROM protocol_fts JOIN protocol_chunks c ON c.id = protocol_fts.rowid "
                "WHERE protocol_fts MATCH ? ORDER BY rank LIMIT ?",
                (match, self.candidate_pool),
            ).fetchall()
        except sqlite3.OperationalError:
            return {}
        finally:
            conn.close()
        return {row["id"]: -float(row["rank"]) for row in rows}

    def _dense_scores(self, vector: Sequence[float]) -> list[float]:
        if self._matrix is not None:  # pragma: no cover - optional numpy path
            import numpy as np

            return (self._matrix @ np.asarray(vector, dtype="float32")).tolist()
        query_norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [
            sum(a * b for a, b in zip(vector, stored)) / (query_norm * norm)
            for stored, norm in zip(self._vectors, self._norms)
        ]

    # -------------------------------------------------------------------- public
    def search(self, query: str, top_k: int | None = None) -> RetrievalResult:
        started = time.perf_counter()
        normalized = self._normalise(query)
        base_terms = self._fts_terms(normalized)
        extras = self._expand(normalized, base_terms)
        extra_tokens: list[str] = []
        for extra in extras:
            for token in TOKEN_RE.findall(extra):
                if token not in STOPWORDS and token not in extra_tokens:
                    extra_tokens.append(token)
        terms = base_terms + [token for token in extra_tokens if token not in base_terms]
        fts_raw = self._fts_candidates(terms)
        best_raw = max(fts_raw.values(), default=0.0)
        fts_norm = {chunk_id: (raw / best_raw if best_raw > 0 else 0.0) for chunk_id, raw in fts_raw.items()}

        expanded_text = normalized + (" " + " ".join(extras) if extras else "")
        vector = self.embedder.embed(expanded_text)
        dense = self._dense_scores(vector)

        scored: list[tuple[float, int, float, float]] = []
        for index, chunk_id in enumerate(self._ids):
            lexical = fts_norm.get(chunk_id, 0.0)
            semantic = max(0.0, dense[index])
            fused = self.bm25_weight * lexical + self.dense_weight * semantic
            scored.append((fused, index, lexical, semantic))
        scored.sort(key=lambda item: item[0], reverse=True)

        limit = top_k or self.top_k
        hits: list[RetrievalHit] = []
        for fused, index, lexical, semantic in scored[:limit]:
            row = self._rows[index]
            hits.append(
                RetrievalHit(
                    chunk_id=row["id"],
                    section_id=row["section_id"],
                    doc_id=row["doc_id"],
                    title=row["title"],
                    breadcrumb=row["breadcrumb"],
                    content=row["content"],
                    fts_raw=fts_raw.get(row["id"], 0.0),
                    fts_score=lexical,
                    dense_score=semantic,
                    score=fused,
                )
            )

        query_terms = {token for token in TOKEN_RE.findall(normalized) if token not in STOPWORDS and len(token) >= 2}
        overlap = sorted(query_terms & self._vocab)
        top_score = hits[0].score if hits else 0.0
        abstained = top_score < self.threshold or not query_terms
        if self.require_overlap:
            # One incidental word ("cup" in an ORS sentence) must not rescue an
            # otherwise out-of-vocabulary question.
            if not overlap or (len(query_terms) >= 3 and len(overlap) / len(query_terms) <= 0.25):
                abstained = True
        if not abstained and hits and hits[0].fts_score == 0.0 and hits[0].dense_score < self.min_dense:
            abstained = True
        return RetrievalResult(
            query=query,
            hits=hits,
            top_score=top_score,
            threshold=self.threshold,
            abstained=abstained,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            fts_terms=terms,
            overlap_terms=overlap,
        )

    def get_by_section(self, section_id: str) -> RetrievalHit | None:
        for index, row in enumerate(self._rows):
            if row["section_id"] == section_id:
                return RetrievalHit(
                    chunk_id=row["id"],
                    section_id=row["section_id"],
                    doc_id=row["doc_id"],
                    title=row["title"],
                    breadcrumb=row["breadcrumb"],
                    content=row["content"],
                    fts_raw=0.0,
                    fts_score=0.0,
                    dense_score=0.0,
                    score=0.0,
                )
        return None

    def explain(self, query: str, top_k: int = 5) -> dict[str, Any]:
        result = self.search(query, top_k=top_k)
        return {
            "query": query,
            "normalised": self._normalise(query),
            "fts_terms": result.fts_terms,
            "threshold": result.threshold,
            "abstained": result.abstained,
            "top_score": round(result.top_score, 4),
            "latency_ms": round(result.latency_ms, 3),
            "hits": [
                {
                    "section_id": hit.section_id,
                    "title": hit.title,
                    "score": round(hit.score, 4),
                    "bm25_norm": round(hit.fts_score, 4),
                    "cosine": round(hit.dense_score, 4),
                }
                for hit in result.hits
            ],
        }

    def stats(self) -> dict[str, Any]:
        return {
            "chunks": len(self._rows),
            "embedder": self.embedder.name,
            "profile": self.profile,
            "threshold": self.threshold,
            "bm25_weight": self.bm25_weight,
            "dense_weight": self.dense_weight,
            "db_path": self.db_path,
        }
