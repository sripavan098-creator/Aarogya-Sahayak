# Security and privacy

## Design

- **Offline by default.** The request path makes no network calls. Models, the
  protocol index, and the register live on the device.
- **Safety before generation.** The deterministic danger-sign firewall runs
  before any model. A matched red flag bypasses the LLM entirely.
- **Strict scope.** Prescription, antibiotic, and dose requests are refused and
  redirected to the PHC Medical Officer. Non-protocol questions abstain.
- **Grounded answers.** Every answer bullet carries a protocol section citation.
  The generator rejects uncited output.
- **No secrets in the repository.** Seed credentials come from environment
  variables; model files and databases are git-ignored.

## Data handling

- The household register contains personal health information. Keep `arogya.db`
  in the app's private storage, never in a shared or served directory.
- Referral SMS payloads contain a household ID, a category, a short symptom
  summary, and a timestamp. Do not add names, full addresses, or clinical notes.
- The audit log is local. It is not uploaded.
- Voice audio and transcripts stay on the device. The whisper wrapper deletes its
  temporary transcript directory after each call.

## SQL and input handling

- All queries use SQLite parameters, not string interpolation.
- FTS5 queries are built from tokenized, quoted terms.
- Input normalization preserves Indic combining marks and does not evaluate
  user text as code.

## Failure modes

- A failed SMS stays in the outbox with an error and is retried.
- A missing model or protocol section produces a refusal or abstention, not a
  guess.
- A low-confidence retrieval never falls back to model memory.

## Reporting

If you find a safety, privacy, or security issue, open a private security report
with the repository maintainers rather than a public issue. Include the input,
the observed action, and the expected action.
