"""Optional local quantized SLM (llama.cpp GGUF) wrapper with graceful deterministic fallback."""

from __future__ import annotations

from pathlib import Path


def verify_grounded_citations(answer_text: str, valid_section_ids: set[str]) -> tuple[bool, list[str]]:
    """Zero-hallucination citation lock: verify cited [Sec] tags exist in 01..09 protocols."""
    import re
    found = re.findall(r"\b([A-Z]{2,4}-\d+\.\d+)\b", answer_text.upper())
    valid = [s for s in found if s in valid_section_ids]
    return (len(valid) > 0 and len(valid) == len(found)), valid


class LocalSLMClient:
    """Loads a local GGUF model (e.g. Qwen2.5-0.5B-Instruct q4_k_m) if present, else returns None."""

    def __init__(self, model_path: Path | None = None, n_ctx: int = 2048):
        self.model_path = Path(model_path) if model_path else None
        self.llm = None
        if self.model_path and self.model_path.exists():
            try:
                from llama_cpp import Llama
                self.llm = Llama(model_path=str(self.model_path), n_ctx=n_ctx, verbose=False)
            except Exception:
                self.llm = None

    @property
    def is_loaded(self) -> bool:
        return self.llm is not None

    def rewrite_grounded(self, question: str, retrieved_excerpt: str, section_id: str) -> str | None:
        if self.llm is None:
            return None
        prompt = (
            f"Answer the health worker concisely (<380 chars) using ONLY the protocol excerpt below. "
            f"Keep all numbers exact and cite ({section_id}).\n"
            f"Protocol ({section_id}): {retrieved_excerpt}\nQuestion: {question}\nAnswer:"
        )
        out = self.llm(prompt, max_tokens=120, temperature=0.1, stop=["\n\n"])
        txt = out["choices"][0]["text"].strip()
        if section_id not in txt:
            txt = f"{txt} ({section_id})"
        return txt[:400]
