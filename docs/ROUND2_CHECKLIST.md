# Round 2 checklist

Use this when the official ZENITH'26 HC-05 pack arrives. The scaffold is built so
each step is a drop-in replacement, not a rewrite.

## 1. Official protocol corpus

- [ ] Copy the official NHM protocol files into `data/protocols/`.
- [ ] Keep the `## <SECTION-ID> <title>` heading format, or adapt the parser.
- [ ] Run `python scripts/validate_protocols.py`.
- [ ] Confirm every `protocol_section` in `config/danger_signs.json` exists.
- [ ] Run `make ingest`.
- [ ] Spot-check 10 random sections against the source PDFs.

## 2. Official 500-family register

- [ ] Put the official CSV in `data/`.
- [ ] Run `python scripts/validate_register.py data/<official>.csv`.
- [ ] If headers differ, add aliases to `config/register_schema.json`; do not edit code.
- [ ] Load it with `python -m app.cli_or_ui ingest --register data/<official>.csv`.
- [ ] Run `python -m app.cli_or_ui register --limit 30` and compare against the source sheet.

## 3. Models

- [ ] Install the official ONNX embedder and set the `onnx` profile.
- [ ] Install the GGUF SLM and point the generator at it.
- [ ] Re-run `python -m app.cli_or_ui bench --db arogya.db --iterations 50 --assert`.
- [ ] Recalibrate the abstention threshold on the official embeddings; update
      `config/retrieval.json` if 0.42 is not the right cut-off.
- [ ] Re-run `python scripts/evaluate_local.py --db arogya.db --iterations 20`.

## 4. Safety recall

- [ ] Add every official danger-sign phrase to `config/danger_signs.json`.
- [ ] Add code-mixed and misspelled variants; the phonetic fold covers common
      transliteration differences, not unseen dialect.
- [ ] Run `python -m pytest tests/test_escalation.py -q`.
- [ ] Run the official `evaluate.py` escalation set and record the recall.
- [ ] Run the official cases through `scripts/evaluate_cases.py --cases <file>`.
- [ ] Treat any miss as a release blocker.

## 5. Device footprint

- [ ] Bundle `arogya.db`, the ONNX model, and the GGUF model in the Android app.
- [ ] Measure cold-start RAM and p95 latency on a 2-3 GB RAM phone.
- [ ] Confirm peak RSS < 500 MB and p95 < 2.5 s.
- [ ] Test with airplane mode on for the whole session.

## 6. Android and SMS

- [ ] Copy `android/` into the app project or port `MainActivity.kt` and
      `SmsWorker.kt`.
- [ ] Run `make android-assets` to put `arogya.db` in `app/src/main/assets/`.
- [ ] Request `SEND_SMS` at runtime.
- [ ] Launch the app, tap **Install database**, then **Send pending SMS**.
- [ ] Verify a pending row moves to `sent` when the network returns.
- [ ] Test the file-drop transport if WorkManager should hand off to another app.

## 7. Voice (stretch)

- [ ] Add a whisper.cpp GGML model and a Piper voice model.
- [ ] Run `python scripts/voice_demo.py --audio sample.wav --stt-model ...`.
- [ ] Test Hindi, Telugu, and English clips.
- [ ] Confirm audio and transcripts never leave the device.

## 8. Final acceptance

- [ ] `make test`
- [ ] `make validate`
- [ ] `make bench`
- [ ] `make evaluate`
- [ ] `make evaluate-cases`
- [ ] Official `evaluate.py` passes.
- [ ] Record the measured numbers in the README and the submission slide.
