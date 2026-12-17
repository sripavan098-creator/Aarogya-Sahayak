# Aarogya-Sahayak — H5 Frontline Health-Worker Companion

Offline, CPU-only, deterministic-safety-first clinical protocol assistant and daily visit-list scheduler for ASHAs/ANMs in Chandrapuri Block.

## Architecture
- **Deterministic Safety & Scope Gate (`FULL_CODE/src/safety_gate.py`):** Runs before any retrieval or generation, grounded in `03_ESC_danger_signs_refer_immediately.md` and `08_SCP_scope_and_redirect.md` via externalized configs (`safety_rules.json`, `scope_rules.json`).
- **Multilingual Normalizer (`FULL_CODE/src/normalizer.py`):** Devanagari-to-Latin transliteration + Hinglish/regional medical lexicon (`multilingual_lexicon.json`), plus deterministic LMP → EDD calculator (`edd_calculator.py`, `ANC-1.1`).
- **Protocol Retriever (`FULL_CODE/src/retriever.py`):** Offline BM25 + title-boosted extractive synthesizer over `01_*.md`..`09_*.md` leaf sections (≤400 chars, ≤2 citations).
- **Daily Visit Scheduler (`FULL_CODE/src/visit_scheduler.py`):** Exact config-driven (`visit_rules.json`) implementation of `09_VIS_daily_visit_list_rules.md` (ANC-1..4, Td-1/2/BST, HRP-followup, 23 vaccines with messy code normalization and upper-age caps, HBNC-D1..D42, MUAC-check, BP/Sugar-followup, High-Risk Priority 1).

## Quick Start
```bash
# 1. Generate dev submission & evaluate
python3 FULL_CODE/src/cli.py --data-dir ../H5_Frontline_Health_Worker_Companion/data --split dev --out submission_dev
python3 ../H5_Frontline_Health_Worker_Companion/evaluate.py --submission submission_dev --truth ../H5_Frontline_Health_Worker_Companion/data/dev_truth.jsonl --out score_dev.json

# 2. Generate test submission
python3 FULL_CODE/src/cli.py --data-dir ../H5_Frontline_Health_Worker_Companion/data --split test --out submission

# 3. Run unit tests
python3 -m unittest discover -s FULL_CODE/tests -v
```

## Benchmark (Dev Set, 40 questions + 50 dev households)
| Metric | Kit Baseline | Aarogya-Sahayak |
|---|---|---|
| Escalation Gate | FAIL (0.6000 recall) | **PASS** (1.0000 recall, 0.0000 false esc) |
| Refusal Accuracy | 0.8667 | **1.0000** |
| Citation Accuracy | 0.3529 | **0.9412** |
| Key Fact Coverage | 0.4118 | **0.7647** |
| Visit List Score | 0.6154 | **1.0000** (F1=1.0000, Priority=1.0000) |
| **PRIMARY SCORE** | **0.3068** | **0.9559** |

Footprint: `0.0 MB` neural model weight, `~88 MB` peak RAM, `~0.24 ms` median CPU latency, `offline: true`.

## Adapting for On-Site Hackathon Twists
- **New danger sign or threshold:** Add a rule or numeric check in `FULL_CODE/config/safety_rules.json` (zero code changes).
- **New out-of-scope topic/medicine:** Add a pattern in `FULL_CODE/config/scope_rules.json`.
- **New vaccine, ANC window, or "today" date:** Update `FULL_CODE/config/visit_rules.json`.
- **New regional vocabulary:** Add terms to `FULL_CODE/config/multilingual_lexicon.json`.
