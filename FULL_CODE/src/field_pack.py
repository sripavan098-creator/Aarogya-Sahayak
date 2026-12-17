"""Smart Morning Route + Dead-Zone Batcher: groups due visits by village/hamlet with pre-staged protocols."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

import pandas as pd

from retriever import ProtocolRetriever
from sms_queue import pack_2g_sms


def build_morning_field_pack(
    visit_df: pd.DataFrame,
    register_csv: Path,
    retriever: ProtocolRetriever,
    out_json: Path | None = None,
) -> dict:
    """Group priority 1 & 2 visits by village/asha and pre-stage protocol snippets + 2G SMS drafts."""
    reg = pd.read_csv(register_csv, dtype=str, keep_default_na=False)
    meta = reg.set_index("member_id")[["household_id", "village", "asha_id", "name"]].to_dict("index")

    villages: dict[str, list[dict]] = defaultdict(list)
    for _, row in visit_df.iterrows():
        prio = int(row["priority"])
        if prio > 2:
            continue
        mid = str(row["member_id"])
        item = str(row["due_item"])
        m = meta.get(mid, {})
        village = m.get("village", "Unknown")
        ans_text, cited = retriever.synthesize_answer(f"{item} protocol schedule", top_k=1, max_chars=220)
        villages[village].append({
            "member_id": mid,
            "name": m.get("name", ""),
            "household_id": m.get("household_id", ""),
            "asha_id": m.get("asha_id", ""),
            "due_item": item,
            "priority": prio,
            "protocol_snippet": ans_text,
            "cited_section_ids": cited,
            "sms_draft_2g": pack_2g_sms(m.get("household_id", "HH"), cited[0] if cited else "VIS-1.1", item, f"P{prio}"),
        })

    for v in villages:
        villages[v].sort(key=lambda x: (x["priority"], x["household_id"], x["due_item"]))

    pack = {
        "n_villages": len(villages),
        "total_priority_1_2_visits": sum(len(v) for v in villages.values()),
        "routes_by_village": dict(sorted(villages.items())),
    }
    if out_json is not None:
        out_json.write_text(json.dumps(pack, indent=2, ensure_ascii=False), encoding="utf-8")
    return pack
