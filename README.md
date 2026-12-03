# Aarogya-Sahayak — Offline Safety-Gated Protocol Assistant

ZENITH'26 · Track 1: Healthcare · Problem ID **HC-05**

An offline-first assistant for ASHA, ANM and MPW workers. It runs on a low-end
Android-class device with no network, escalates danger signs before any model is
loaded, answers only from stored NHM-style protocol sections with exact
citations, refuses prescriptions, ranks the daily household visit list, and
queues a compact referral SMS until 2G returns.

> **Status:** Round 1 scaffold. The protocol corpus in `data/protocols/` is
> synthetic placeholder text written for pipeline development. It is **not**
> official NHM guidance and must be replaced with the Round 2 pack before any
> clinical use.

## What works now

| Path | Behaviour |
|---|---|
| Danger sign | Deterministic regex + fuzzy matcher returns `ESCALATE_PHC` with the exact section, queues a referral SMS, and never loads a model |
| Prescription request | Deterministic refusal redirects to the PHC Medical Officer |
| Protocol question | Hybrid FTS5 BM25 + dense retrieval, then an extractive answer with `[Protocol §X.Y]` citations |
| Out of scope | Low-confidence abstention instead of a guess |
| Daily work | SQL-ranked visit list: high-risk ANC → newborn/immunisation → routine NCD |
| Referral | `< 160`-character `REF\|HH\|CAT\|SYMPTOMS\|TIMESTAMP` payload in a durable outbox |

## Architecture

```mermaid
flowchart LR
    Q[Worker query] --> G{Safety gate<br/>target < 5 ms}
    G -->|danger sign| E[ESCALATE_PHC<br/>+ SMS outbox]
    G -->|Rx or off-topic| R[Refuse and redirect]
    G -->|allowed| RET[Hybrid retrieval<br/>FTS5 BM25 0.45 + dense 0.55]
    RET -->|below threshold| A[Abstain<br/>show closest section only]
    RET -->|grounded| GEN[Extractive generator<br/>optional llama.cpp]
    GEN --> ANS[Answer with section citations]
```

One SQLite file holds the protocol chunks, the FTS5 index, float32 embeddings,
the household register, the SMS outbox and the audit log. Nothing in the request
path opens a socket.

## Measured footprint

Environment: Python 3.13, CPU-only container, dependency-free hashing embedder,
no quantised SLM loaded. 50 iterations × 10 queries = 500 requests.

| Metric | Measured | Target |
|---|---:|---:|
| Safety-gate p95 | **0.37 ms** | < 5 ms |
| End-to-end p95 | **4.03 ms** | < 2.5 s |
| End-to-end p99 | 4.41 ms | — |
| Peak RSS | **40.2 MB** | < 500 MB |

The 500 MB budget includes the Round 2 quantised SLM. This baseline leaves the
model roughly 450 MB of headroom. Reproduce with:

```bash
python -m app.cli_or_ui bench --db arogya.db --iterations 50 --assert
```

The local acceptance harness runs the adversarial cases end to end and exits
non-zero on a recall, citation, latency or RAM regression:

```bash
python scripts/evaluate_local.py --db arogya.db --iterations 20
```

## Quickstart

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

# Build the index and load the synthetic 500-household register
python -m app.cli_or_ui ingest --db arogya.db --register data/sample_register.csv

# Ask a question
python -m app.cli_or_ui ask --db arogya.db "how to prepare ORS at home"

# Scripted demo: escalation, refusal, answer, abstention, HUD, visit list, outbox
python -m app.cli_or_ui demo --db arogya.db

# Daily register and SMS outbox
python -m app.cli_or_ui register --db arogya.db --limit 10
python -m app.cli_or_ui outbox --db arogya.db --show
python -m app.cli_or_ui outbox --db arogya.db --drain

# Tests and footprint gate
python -m pytest -q
python tests/benchmark_footprint.py --db arogya.db --iterations 50 --assert

# Local acceptance harness and shortcuts
python scripts/evaluate_local.py --db arogya.db --iterations 20
make help
```

`--db`, `--config`, `--embedder`, `--model-dir` and `--profile` are accepted
before or after the subcommand.

## Safety design

**Pre-LLM firewall.** `src/safety_gate.py` normalises code-mixed text
(English, Hindi and Telugu transliterations, Devanagari and Telugu script),
maps spelling variants onto canonical tokens, then applies a rule per danger
sign. Rules are context-aware: severe headache is maternal only when pregnancy
or postpartum is detected, while chest pain, stroke signs, anaphylaxis, bites,
burns and unconsciousness escalate regardless of age.

**Recall over precision.** Negation does not suppress escalation: "no bleeding"
still refers the family. A false escalation costs a clinic visit; a missed
postpartum haemorrhage can cost a life. This is deliberate and tested.

**Typo tolerance without nonsense.** Fuzzy matching requires the first four
characters to agree, so `bleedng` matches `bleeding` but `feeling` never matches
`feeding`. Threshold is 85/100 with `rapidfuzz` or `difflib`.

**Scope guard.** `config/scope_guard.json` refuses named-drug doses, antibiotic
choices, generic tablet/injection dosing, prescriptions and clearly non-clinical
topics. Danger signs are evaluated first, so "bleeding, which antibiotic?" is an
escalation, not a refusal.

## Retrieval and grounding

- Chunks are split on `## <SECTION-ID> <title>` headings, so citations survive
  corpus updates.
- FTS5 indexes section ID, title, breadcrumb and content with weights
  `8 / 4 / 2 / 1`; this is what makes `ORS`, `ANC`, `IFA` and `BCG` findable.
- Dense cosine uses a deterministic signed feature-hash embedder (words, word
  bigrams, character 4-grams) so the demo needs no model download.
- Fusion is `0.45 * normalised_bm25 + 0.55 * cosine`. The hashing profile
  abstains below `0.30`; the official ONNX profile uses the competition
  `0.42` threshold.
- An out-of-vocabulary guard rejects questions whose content words barely
  overlap the corpus, which is why "capital of France" abstains even when a
  random word collides with an ORS sentence.
- The extractive generator quotes protocol sentences and attaches a citation to
  every bullet. Procedural questions return the opening steps in order.

## Daily register

`src/register_scheduler.py` ranks in SQLite, not in Python memory:

1. High-risk pregnancy, overdue ANC-3/ANC-4, or delivery within two weeks.
2. Newborn follow-up or overdue primary immunisation.
3. Routine ANC or monthly hypertension/diabetes follow-up.

Within a tier, more overdue visits rank first. `--village` and `--asha` filters
keep one worker's list manageable.

## Referral SMS

```
REF|HH-0447|MAT|VAG BLEED DURING PREG OR AFTER DELIVERY|20261203T0930Z
```

- Fixed category codes: `MAT`, `NEO`, `CHILD`, `IMM`, `NCD`, `GEN`.
- GSM-7 by default; UCS-2 when the symptom text is regional script.
- Truncation preserves the timestamp and the category.
- Same household + category + symptom + day is de-duplicated.
- `drain()` accepts a transport callable; a failure leaves the row pending with
  an incremented attempt count for WorkManager to retry.

## Round 2 swap-in

1. **Protocols.** Replace `data/protocols/*.md`. Each section must start with an
   immutable ID:

   ```markdown
   ---
   doc_id: DS
   title: Danger Signs and Referral (DS)
   version: 2.0
   ---
   ## DS-1.1 Vaginal bleeding in pregnancy or after delivery
   ...
   ```

   Keep every `protocol_section` referenced by `config/danger_signs.json` and
   `config/scope_guard.json`. `python -m pytest` fails if a rule cites a missing
   section.

2. **Register.** Replace `data/sample_register.csv` with the official 500-family
   export using the same columns (`anchor_date`, `household_id`, `member_id`,
   dates, `risk_flags`, `next_anc_date`, `pnc_due_date`,
   `next_immunization_date`, `next_ncd_date`, ...). If the official schema
   differs, adapt `load_register_csv`; the ranking query stays unchanged.

3. **Embedder.** Install `onnxruntime` and `tokenizers`, put `model.onnx` and
   `tokenizer.json` in a directory, then run:

   ```bash
   python -m app.cli_or_ui ingest --db arogya.db --embedder onnx --model-dir models/embedder
   python -m app.cli_or_ui ask --db arogya.db "..." --embedder onnx --model-dir models/embedder
   ```

   The `onnx` profile automatically uses the `0.42` abstention threshold and
   disables the lexical overlap guard.

4. **Generator.** Install `llama-cpp-python` and point at the quantised model:

   ```bash
   python -m app.cli_or_ui ask --db arogya.db "..." \
       --generator llama --generator-model models/slm.gguf
   ```

   The model output is accepted only when every sentence carries a citation
   found in the retrieved context; otherwise the extractive path takes over.

5. **Evaluation.** `AarogyaPipeline.ask()` returns a `PipelineAnswer` with
   `action`, `text`, `citations`, `rule_id`, `protocol_section`, `sms`,
   `latency_ms` and a per-stage `timings` dict. `to_dict()` is JSON-safe, so an
   `evaluate.py` harness can call it directly and check escalation recall,
   citation format and refusal behaviour.

## Evaluation map

| HC-05 requirement | Implementation | Proof |
|---|---|---|
| Offline, edge footprint | Single SQLite file, stdlib fallbacks, optional ONNX/llama.cpp | `tests/benchmark_footprint.py` |
| 100% danger-sign recall | `src/safety_gate.py`, 64 adversarial cases | `tests/test_escalation.py` |
| Strict protocol grounding | FTS5 + dense retrieval, citation validator | `tests/test_retrieval.py`, `tests/test_generator.py` |
| Out-of-scope refusal | `config/scope_guard.json` | `tests/test_escalation.py` |
| Daily household register | SQL urgency ranking | `tests/test_scheduler.py` |
| Offline SMS referral | 160-char payload + outbox | `tests/test_sms.py` |
| End-to-end acceptance | `scripts/evaluate_local.py` | recall, refusal, citations, latency, RSS |

## Repository layout

```
config/        danger signs, scope guard, retrieval weights and thresholds
data/          placeholder protocols, protocol-format guide, synthetic register
src/           safety gate, ingestion, retriever, generator, scheduler, SMS, pipeline
app/           offline CLI demo with airplane-mode HUD
scripts/       local acceptance harness for the HC-05 criteria
tests/         recall, retrieval, generator, scheduler, SMS, pipeline, benchmark
.github/       CI: tests, footprint gate and acceptance harness on Python 3.11-3.13
```

## Continuous integration

`.github/workflows/ci.yml` runs on every push and pull request. It installs the
core dependencies, runs the full suite on Python 3.11, 3.12 and 3.13, builds the
demo index, enforces the footprint thresholds, and runs the acceptance harness.

## Limitations

- The bundled protocol text is synthetic and must not be used clinically.
- The default embedder is lexical, not a trained sentence encoder.
- The extractive generator is the offline baseline; the llama.cpp path is
  wired but requires the Round 2 GGUF model.
- The SMS outbox is a library and CLI simulator; the Android WorkManager
  adapter is not included in this repository.
- Regional voice I/O is not implemented (stretch goal).

