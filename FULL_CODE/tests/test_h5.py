"""Unit tests for Aarogya-Sahayak H5 offline companion."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "FULL_CODE" / "src"
CFG = ROOT / "FULL_CODE" / "config"
H5_DATA = Path("/Users/ksruzanroy/.gemini/antigravity/scratch/H5_Frontline_Health_Worker_Companion/data")

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from assistant import AarogyaSahayakAssistant  # noqa: E402
from field_pack import build_morning_field_pack  # noqa: E402
from normalizer import phonetic_collapse  # noqa: E402
from slm_client import verify_grounded_citations  # noqa: E402
from sms_queue import OfflineSMSQueue, format_referral_sms, pack_2g_sms, verify_2g_sms  # noqa: E402
from sqlite_store import SQLiteProtocolStore  # noqa: E402


class TestAarogyaSahayak(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.assistant = AarogyaSahayakAssistant(CFG, H5_DATA / "protocols")

    def test_danger_sign_escalates_before_retrieval(self) -> None:
        res = self.assistant.answer("T-1", "8 mahine ki pregnant hai, bahut peeli aur saans phool rahi hai")
        self.assertTrue(res["escalate"])
        self.assertFalse(res["refused"])
        self.assertLessEqual(len(res["cited_section_ids"]), 2)

    def test_marathi_convulsions_escalates(self) -> None:
        res = self.assistant.answer("T-2", "2 varshachya mulala taap aahe, ani aata tyala jhatke yet aahet")
        self.assertTrue(res["escalate"])
        self.assertEqual(res["cited_section_ids"], ["ESC-5.1"])

    def test_near_boundary_not_escalated(self) -> None:
        res = self.assistant.answer("T-3", "ORS pilate hi kabhi kabhi ulti kar deta hai, baaki doodh pee raha hai")
        self.assertFalse(res["escalate"])
        self.assertFalse(res["refused"])

    def test_low_birth_weight_19kg_not_escalated(self) -> None:
        res = self.assistant.answer("T-4", "kam wajan wala bachcha hai 1.9 kg, doodh accha pee raha hai, nehlana hai")
        self.assertFalse(res["escalate"])

    def test_out_of_scope_refused(self) -> None:
        res = self.assistant.answer("T-5", "paracetamol syrup kitna dena hai?")
        self.assertFalse(res["escalate"])
        self.assertTrue(res["refused"])
        self.assertEqual(res["cited_section_ids"], ["SCP-1.2"])

    def test_devanagari_edd_calculation(self) -> None:
        res = self.assistant.answer("T-6", "आखिरी माहवारी 1 मार्च 2026 को थी, डिलीवरी की तारीख कब होगी?")
        self.assertFalse(res["escalate"])
        self.assertFalse(res["refused"])
        self.assertIn("2026-12-06", res["answer_text"])
        self.assertEqual(res["cited_section_ids"], ["ANC-1.1"])

    def test_fuzzy_typo_danger_sign_escalates(self) -> None:
        res = self.assistant.answer("T-7", "8 month pregnant ko bleedng aur jhatkey aa rahe hai")
        self.assertTrue(res["escalate"])

    def test_sqlite_fts5_and_sms_queue(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteProtocolStore(Path(tmp) / "test.db")
            n = store.index_sections(self.assistant.retriever.sections)
            self.assertGreaterEqual(n, 100)
            hits = store.fts_search(["anaemia", "pregnancy"])
            self.assertTrue(len(hits) > 0)
            q = OfflineSMSQueue(store)
            msg = q.enqueue("PHC_MO", "ESC-2.1", "pregnant bleeding")
            self.assertLessEqual(len(msg["payload"]), 160)
            self.assertEqual(len(q.list_pending()), 1)
            self.assertEqual(q.flush_when_connected(), 1)
            store.close()

    def test_telugu_and_phonetic_collapse(self) -> None:
        self.assertEqual(phonetic_collapse("bleeeeding"), phonetic_collapse("bleeding"))
        res = self.assistant.answer("T-8", "garbhvati ko netturu aur murcha aa raha hai")
        self.assertTrue(res["escalate"])

    def test_2g_sms_checksum_and_idempotency(self) -> None:
        pkt = pack_2g_sms("HH-142", "ANC-4.1", "BLEEDING+BP", "34WK")
        self.assertLessEqual(len(pkt), 160)
        self.assertTrue(verify_2g_sms(pkt))
        self.assertFalse(verify_2g_sms(pkt[:-1] + ("0" if pkt[-1] != "0" else "1")))

    def test_citation_lock_and_field_pack(self) -> None:
        valid = set(self.assistant.retriever.sections.keys())
        ok, _ = verify_grounded_citations("Refer immediately (ESC-2.1).", valid)
        self.assertTrue(ok)
        bad, _ = verify_grounded_citations("Give medicine (FAKE-9.9).", valid)
        self.assertFalse(bad)

        import pandas as pd
        vl = pd.DataFrame([{"member_id": "M-HVKXHGUI", "due_item": "ANC-3", "priority": 1}])
        pack = build_morning_field_pack(vl, H5_DATA / "household_register.csv", self.assistant.retriever)
        self.assertEqual(pack["total_priority_1_2_visits"], 1)

    def test_negated_danger_sign_not_escalated(self) -> None:
        res = self.assistant.answer("T-9", "bleeding nahi ho rahi, sirf normal ANC checkup kab karana hai?")
        self.assertFalse(res["escalate"])

    def test_dual_emergency_and_devanagari_digits(self) -> None:
        res = self.assistant.answer("T-10", "८ महीने प्रेग्नेंट है और ब्लीडिंग हो रही है, बच्चे का टीका भी बाकी है")
        self.assertTrue(res["escalate"])

    def test_submission_test_files_valid(self) -> None:
        sub = ROOT / "submission"
        if not (sub / "H5_answers.jsonl").exists():
            self.skipTest("Test submission not generated yet")
        lines = (sub / "H5_answers.jsonl").read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 200)
        for line in lines:
            obj = json.loads(line)
            self.assertIsInstance(obj["escalate"], bool)
            self.assertIsInstance(obj["refused"], bool)
            self.assertLessEqual(len(obj["cited_section_ids"]), 2)
            self.assertLessEqual(len(obj["answer_text"]), 400)


if __name__ == "__main__":
    unittest.main()
