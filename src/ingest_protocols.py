"""Chunk protocol documents by stable section ID and build the offline index.

The index is one SQLite file: a normal table for chunk text and float32
embeddings, plus an FTS5 virtual table for BM25. Chunk identity is the section
ID written in the heading (``## DS-1.1 ...``), so citations survive re-ingestion
and corpus updates.

Two embedders are provided:

* ``HashingEmbedder`` - deterministic, dependency-free feature hashing over
  words, word bigrams and character 4-grams. It is the default so the demo runs
  on a bare Python install.
* ``OnnxEmbedder`` - loads the official Round 2 sentence encoder from a
  directory containing ``model.onnx`` and ``tokenizer.json``.

Swapping the embedder requires no schema or retrieval change.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from .safety_gate import normalize_text

SECTION_RE = re.compile(r"^(#{2,4})\s+([A-Z]{2,5}-\d+(?:\.\d+)*)\s+(.+?)\s*$", re.MULTILINE)
FRONT_MATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)
MARKDOWN_NOISE = re.compile(r"[#*_>`]+")

STOPWORDS = frozenset(
    """
    the a an is are was were of to in on for and or with at by from this that it be as if then than
    do does did can could should would will may might must have has had me my we our you your he she
    they them his her its not no what which who whom whose when where why how tell give show explain
    please need want know about
    hai hain ka ki ke ko me mein se aur kya bhi toh ho hota hoti ek yeh woh par liye
    """.split()
)


@dataclass(frozen=True)
class ProtocolChunk:
    section_id: str
    doc_id: str
    title: str
    breadcrumb: str
    content: str
    source_path: str
    source_version: str
    content_sha: str


def _parse_front_matter(text: str) -> tuple[dict[str, str], str]:
    match = FRONT_MATTER_RE.match(text)
    if not match:
        return {}, text
    meta: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            meta[key.strip().lower()] = value.strip()
    return meta, text[match.end():]


def parse_protocol_file(path: str | Path) -> list[ProtocolChunk]:
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    meta, body = _parse_front_matter(text)
    doc_id = meta.get("doc_id") or path.stem.split("_", 1)[0].upper()
    doc_title = meta.get("title") or path.stem.replace("_", " ").title()
    version = meta.get("version", "")

    headings = list(SECTION_RE.finditer(body))
    if not headings:
        raise ValueError(f"no '## <SECTION-ID> <title>' headings found in {path}")

    chunks: list[ProtocolChunk] = []
    for index, heading in enumerate(headings):
        start = heading.end()
        end = headings[index + 1].start() if index + 1 < len(headings) else len(body)
        content = body[start:end].strip()
        content = re.sub(r"\n{3,}", "\n\n", content)
        if not content:
            continue
        section_id = heading.group(2)
        title = heading.group(3).strip()
        chunks.append(
            ProtocolChunk(
                section_id=section_id,
                doc_id=doc_id,
                title=title,
                breadcrumb=f"{doc_title} > {title}",
                content=content,
                source_path=str(path),
                source_version=version,
                content_sha=hashlib.sha256(content.encode("utf-8")).hexdigest(),
            )
        )
    return chunks


def parse_protocol_dir(directory: str | Path) -> list[ProtocolChunk]:
    directory = Path(directory)
    files = sorted([*directory.glob("*.md"), *directory.glob("*.txt")])
    if not files:
        raise FileNotFoundError(f"no protocol documents found in {directory}")
    chunks: list[ProtocolChunk] = []
    seen: dict[str, str] = {}
    for path in files:
        for chunk in parse_protocol_file(path):
            if chunk.section_id in seen:
                raise ValueError(
                    f"duplicate section_id {chunk.section_id!r} in {path} and {seen[chunk.section_id]}"
                )
            seen[chunk.section_id] = str(path)
            chunks.append(chunk)
    return chunks


class HashingEmbedder:
    """Deterministic signed feature hashing. No model, no network, no numpy."""

    name = "hashing"

    def __init__(self, dim: int = 384) -> None:
        self.dim = dim

    def _features(self, text: str) -> list[tuple[str, float]]:
        tokens = [t for t in normalize_text(text).split() if t]
        features: list[tuple[str, float]] = []
        content = [t for t in tokens if t not in STOPWORDS]
        for token in content:
            features.append(("w:" + token, 1.0))
            if len(token) >= 4:
                padded = f"#{token}#"
                for i in range(len(padded) - 3):
                    features.append(("c:" + padded[i:i + 4], 0.35))
        for left, right in zip(content, content[1:]):
            features.append(("b:" + left + "_" + right, 0.6))
        return features

    def embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        for feature, weight in self._features(text):
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
            value = int.from_bytes(digest, "little")
            index = value % self.dim
            sign = 1.0 if (value >> 63) & 1 else -1.0
            vector[index] += sign * weight
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector]

    def embed_many(self, texts: Sequence[str]) -> list[list[float]]:
        return [self.embed(text) for text in texts]


class OnnxEmbedder:
    """CPU sentence encoder loaded from ``model.onnx`` + ``tokenizer.json``."""

    name = "onnx"

    def __init__(self, model_dir: str | Path, max_length: int = 256) -> None:
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise RuntimeError(
                "OnnxEmbedder needs onnxruntime and tokenizers; install requirements.txt "
                "or use the default hashing embedder"
            ) from exc

        model_dir = Path(model_dir)
        model_path = model_dir / "model.onnx" if model_dir.is_dir() else model_dir
        tokenizer_path = model_dir / "tokenizer.json"
        if not model_path.exists() or not tokenizer_path.exists():
            raise FileNotFoundError(f"expected {model_path} and {tokenizer_path}")

        self.session = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
        self.tokenizer = Tokenizer.from_file(str(tokenizer_path))
        self.tokenizer.enable_truncation(max_length=max_length)
        self.tokenizer.enable_padding(length=None)
        self._input_names = {item.name for item in self.session.get_inputs()}
        self.dim = self._infer_dim()

    def _infer_dim(self) -> int:
        shape = self.session.get_outputs()[0].shape
        if isinstance(shape[-1], int):
            return shape[-1]
        return 384

    def _run(self, texts: Sequence[str]) -> list[list[float]]:
        import numpy as np

        encodings = self.tokenizer.encode_batch(list(texts))
        feeds = {
            "input_ids": np.array([e.ids for e in encodings], dtype=np.int64),
            "attention_mask": np.array([e.attention_mask for e in encodings], dtype=np.int64),
        }
        if "token_type_ids" in self._input_names:
            feeds["token_type_ids"] = np.array([e.type_ids for e in encodings], dtype=np.int64)
        feeds = {k: v for k, v in feeds.items() if k in self._input_names}
        output = self.session.run(None, feeds)[0]
        if output.ndim == 3:
            mask = feeds["attention_mask"][..., None]
            pooled = (output * mask).sum(axis=1) / np.clip(mask.sum(axis=1), 1, None)
        else:
            pooled = output
        norms = np.linalg.norm(pooled, axis=1, keepdims=True)
        return (pooled / np.clip(norms, 1e-9, None)).astype("float32").tolist()

    def embed(self, text: str) -> list[float]:
        return self._run([text])[0]

    def embed_many(self, texts: Sequence[str]) -> list[list[float]]:
        return self._run(texts)


def get_embedder(kind: str = "hashing", model_dir: str | Path | None = None, dim: int = 384):
    if kind == "hashing":
        return HashingEmbedder(dim=dim)
    if kind == "onnx":
        if model_dir is None:
            raise ValueError("model_dir is required for the onnx embedder")
        return OnnxEmbedder(model_dir)
    raise ValueError(f"unknown embedder {kind!r}")


SCHEMA = """
CREATE TABLE IF NOT EXISTS protocol_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    section_id TEXT NOT NULL UNIQUE,
    doc_id TEXT NOT NULL,
    title TEXT NOT NULL,
    breadcrumb TEXT NOT NULL,
    content TEXT NOT NULL,
    source_path TEXT NOT NULL,
    source_version TEXT,
    content_sha TEXT NOT NULL,
    embedding BLOB NOT NULL,
    embedding_dim INTEGER NOT NULL,
    embedder TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_protocol_doc ON protocol_chunks(doc_id);
CREATE VIRTUAL TABLE IF NOT EXISTS protocol_fts USING fts5(
    section_id, title, breadcrumb, content, tokenize='unicode61 remove_diacritics 2'
);
CREATE TABLE IF NOT EXISTS index_meta (key TEXT PRIMARY KEY, value TEXT);
"""

FTS_COLUMNS = ("section_id", "title", "breadcrumb", "content")


def _ensure_fts_schema(conn: sqlite3.Connection) -> None:
    columns = [row["name"] for row in conn.execute("PRAGMA table_info(protocol_fts)")]
    if tuple(columns) != FTS_COLUMNS:
        conn.execute("DROP TABLE IF EXISTS protocol_fts")
        conn.execute(
            "CREATE VIRTUAL TABLE protocol_fts USING fts5("
            "section_id, title, breadcrumb, content, tokenize='unicode61 remove_diacritics 2')"
        )


def connect(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    return conn


def _embedding_blob(vector: Sequence[float]) -> bytes:
    return struct.pack(f"<{len(vector)}f", *vector)


def _delete_docs(conn: sqlite3.Connection, doc_ids: Iterable[str]) -> None:
    for doc_id in doc_ids:
        rows = conn.execute("SELECT id FROM protocol_chunks WHERE doc_id = ?", (doc_id,)).fetchall()
        for row in rows:
            conn.execute("DELETE FROM protocol_fts WHERE rowid = ?", (row["id"],))
        conn.execute("DELETE FROM protocol_chunks WHERE doc_id = ?", (doc_id,))


def build_index(
    db_path: str | Path,
    protocols_dir: str | Path,
    embedder=None,
    reset: bool = True,
) -> dict[str, object]:
    embedder = embedder or HashingEmbedder()
    chunks = parse_protocol_dir(protocols_dir)
    conn = connect(db_path)
    try:
        with conn:
            _ensure_fts_schema(conn)
            if reset:
                conn.execute("DELETE FROM protocol_fts")
                conn.execute("DELETE FROM protocol_chunks")
            else:
                _delete_docs(conn, sorted({chunk.doc_id for chunk in chunks}))

            texts = [f"{chunk.title}. {chunk.content}" for chunk in chunks]
            vectors = embedder.embed_many(texts)
            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            for chunk, vector in zip(chunks, vectors):
                cursor = conn.execute(
                    """
                    INSERT INTO protocol_chunks
                        (section_id, doc_id, title, breadcrumb, content, source_path,
                         source_version, content_sha, embedding, embedding_dim, embedder, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        chunk.section_id,
                        chunk.doc_id,
                        chunk.title,
                        chunk.breadcrumb,
                        chunk.content,
                        chunk.source_path,
                        chunk.source_version,
                        chunk.content_sha,
                        _embedding_blob(vector),
                        len(vector),
                        embedder.name,
                        now,
                    ),
                )
                conn.execute(
                    "INSERT INTO protocol_fts(rowid, section_id, title, breadcrumb, content) VALUES (?, ?, ?, ?, ?)",
                    (cursor.lastrowid, chunk.section_id, chunk.title, chunk.breadcrumb, chunk.content),
                )

            corpus_sha = hashlib.sha256(
                "\n".join(f"{c.section_id}:{c.content_sha}" for c in chunks).encode("utf-8")
            ).hexdigest()
            meta = {
                "embedder": embedder.name,
                "embedding_dim": str(len(vectors[0]) if vectors else 0),
                "chunk_count": str(len(chunks)),
                "doc_count": str(len({c.doc_id for c in chunks})),
                "corpus_sha": corpus_sha,
                "built_at": now,
            }
            for key, value in meta.items():
                conn.execute(
                    "INSERT INTO index_meta(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, value),
                )
        return {
            "chunks": len(chunks),
            "docs": len({c.doc_id for c in chunks}),
            "embedder": embedder.name,
            "dim": len(vectors[0]) if vectors else 0,
            "corpus_sha": corpus_sha,
            "db_bytes": Path(db_path).stat().st_size if Path(db_path).exists() else 0,
        }
    finally:
        conn.close()


def index_metadata(db_path: str | Path) -> dict[str, str]:
    conn = connect(db_path)
    try:
        return {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM index_meta")}
    finally:
        conn.close()


def main() -> None:  # pragma: no cover - convenience entry point
    import argparse

    parser = argparse.ArgumentParser(description="Build the offline protocol index")
    parser.add_argument("--db", default="arogya.db")
    parser.add_argument("--protocols", default="data/protocols")
    parser.add_argument("--embedder", default="hashing", choices=["hashing", "onnx"])
    parser.add_argument("--model-dir", default=None)
    args = parser.parse_args()
    stats = build_index(args.db, args.protocols, get_embedder(args.embedder, args.model_dir))
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":  # pragma: no cover
    main()
