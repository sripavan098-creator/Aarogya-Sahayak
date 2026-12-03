# Protocol corpus format

`data/protocols/` currently contains synthetic placeholder documents written to
exercise the pipeline. Replace them with the official Round 2 corpus before any
clinical use.

The ingester reads every `*.md` and `*.txt` file in `data/protocols/`, sorted by
filename. Do not put notes or README files in that directory: every file is
parsed as a protocol.

## Document structure

```markdown
---
doc_id: DS
title: Danger Signs and Referral (DS)
version: 2.0
---

## DS-1.1 Vaginal bleeding in pregnancy or after delivery

Content for this section.

### When to refer

Sub-headings stay inside the parent section; they do not create a new chunk.

## DS-1.2 Severe headache, blurred vision or convulsions

Content for the next section.
```

- `doc_id` becomes the citation prefix and is used for filtering.
- `title` becomes part of the breadcrumb (`Danger Signs ... > DS-1.1 ...`).
- `version` is stored with each chunk for audit.
- Section headings must match `^#{2,4}\s+<ID>\s+<title>$`, where `<ID>` is
  `[A-Z]{2,5}-\d+(\.\d+)*` (for example `ANC-4.1`, `ORS-1.2`, `GEN-1.3`).
- Section IDs must be unique across the whole corpus; a duplicate raises an
  error during ingestion.
- Text before the first section heading is ignored.

## Citation contract

Every answer sentence cites the section it came from:

```
[Protocol §DS-1.1]
```

The generator only accepts citations that exist in the retrieved context, and
`tests/test_escalation.py::test_rule_sections_exist_in_corpus` fails if any rule
in `config/danger_signs.json` or `config/scope_guard.json` points at a section
that is not present.

## Re-ingest after editing

```bash
python -m app.cli_or_ui ingest --db arogya.db --register data/sample_register.csv
```

The command rebuilds the FTS5 table and all embeddings from scratch and records
a corpus SHA, so a stale index is easy to detect.

## Validate before ingesting

Run `python scripts/validate_protocols.py` after editing the corpus. It checks:

- every heading uses the `SECTION-ID Title` form;
- section IDs are unique;
- every `protocol_section` in `config/danger_signs.json` exists in the corpus;
- no section is empty.

The command exits non-zero on an error, so it can run in CI before `make ingest`.
