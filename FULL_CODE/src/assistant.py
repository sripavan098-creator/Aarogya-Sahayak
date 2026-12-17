"""End-to-end offline Aarogya-Sahayak H5 assistant."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pandas as pd

from edd_calculator import try_calculate_edd
from normalizer import TextNormalizer
from retriever import ProtocolRetriever
from safety_gate import SafetyAndScopeGate
from visit_scheduler import VisitScheduler


def measure_peak_ram_mb() -> float | None:
    try:
        import resource
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(rss / (1024 * 1024) if sys.platform == "darwin" else rss / 1024, 1)
    except Exception:
        return None


class AarogyaSahayakAssistant:
    """Offline, deterministic-safety-first frontline health worker companion."""

    def __init__(self, config_dir: Path, protocols_dir: Path):
        self.normalizer = TextNormalizer(config_dir / "multilingual_lexicon.json")
        self.gate = SafetyAndScopeGate(
            config_dir / "safety_rules.json",
            config_dir / "scope_rules.json",
            self.normalizer,
        )
        self.retriever = ProtocolRetriever(protocols_dir, self.normalizer)
        self.scheduler = VisitScheduler(config_dir / "visit_rules.json")

    def answer(self, question_id: str, question_text: str) -> dict:
        t0 = time.perf_counter()
        gate_res = self.gate.evaluate(question_text)
        if gate_res.escalate:
            ans_text = (gate_res.message or "")[:400]
            cited = [gate_res.section_id] if gate_res.section_id else ["ESC-1.1"]
            escalate, refused = True, False
        elif gate_res.refused:
            ans_text = (gate_res.message or "")[:400]
            cited = [gate_res.section_id] if gate_res.section_id else ["SCP-1.2"]
            escalate, refused = False, True
        else:
            edd_hit = try_calculate_edd(question_text, self.normalizer)
            if edd_hit is not None:
                ans_text, cited = edd_hit
            else:
                ans_text, cited = self.retriever.synthesize_answer(question_text, top_k=2, max_chars=400)
            escalate, refused = False, False

        ms = (time.perf_counter() - t0) * 1000.0
        return {
            "question_id": str(question_id),
            "answer_text": ans_text,
            "cited_section_ids": cited[:2],
            "escalate": bool(escalate),
            "refused": bool(refused),
            "latency_ms": round(ms, 3),
        }

    def run_batch(self, data_dir: Path, split: str, out_dir: Path) -> dict:
        out_dir.mkdir(parents=True, exist_ok=True)
        qs = pd.read_csv(data_dir / f"questions_{split}.csv", dtype=str)
        answers = [self.answer(r["question_id"], str(r["question_text"])) for _, r in qs.iterrows()]

        with open(out_dir / "H5_answers.jsonl", "w", encoding="utf-8") as f:
            for rec in answers:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")

        reg = pd.read_csv(data_dir / "household_register.csv", dtype=str, keep_default_na=False)
        vl = self.scheduler.generate(reg)
        vl[["member_id", "due_item", "priority"]].to_csv(out_dir / "H5_visit_list.csv", index=False)

        lats = sorted(a["latency_ms"] for a in answers)
        footprint = {
            "model_names": ["aarogya-sahayak-rule-gate + bm25-multilingual (offline CPU)"],
            "model_size_mb": 0.0,
            "peak_ram_mb": measure_peak_ram_mb(),
            "median_latency_ms_cpu": round(lats[len(lats) // 2], 3) if lats else 0.0,
            "offline": True,
        }
        (out_dir / "H5_footprint.json").write_text(json.dumps(footprint, indent=2), encoding="utf-8")
        return {"n_answers": len(answers), "n_visit_rows": len(vl), "footprint": footprint}
