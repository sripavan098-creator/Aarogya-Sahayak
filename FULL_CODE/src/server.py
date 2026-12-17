#!/usr/bin/env python3
"""Offline local HTTP server & ASHA/Judge demo UI for Aarogya-Sahayak (H5)."""

from __future__ import annotations

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from assistant import AarogyaSahayakAssistant  # noqa: E402
from sms_queue import OfflineSMSQueue  # noqa: E402
from sqlite_store import SQLiteProtocolStore  # noqa: E402

_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>Aarogya-Sahayak (H5 Offline)</title>
<style>
body{font-family:system-ui,sans-serif;max-width:840px;margin:1.5rem auto;padding:0 1rem;background:#111827;color:#f3f4f6}
.chips{display:flex;flex-wrap:wrap;gap:.5rem;margin:.75rem 0}
.chip{padding:.6rem .9rem;border:none;border-radius:8px;font-weight:700;cursor:pointer;color:#fff}
.c-red{background:#dc2626}.c-amb{background:#d97706}.c-blue{background:#2563eb}.c-gray{background:#374151}
textarea{width:100%;height:70px;padding:.6rem;background:#1f2937;color:#fff;border:1px solid #374151;border-radius:6px}
.card{background:#1f2937;border:1px solid #374151;border-radius:8px;padding:1rem;margin-top:1rem}
.badge{display:inline-block;padding:.2rem .5rem;border-radius:4px;font-size:.8rem;font-weight:700;margin-right:.4rem}
.b-ok{background:#065f46;color:#6ee7b7}.b-esc{background:#991b1b;color:#fecaca}
pre{background:#0f172a;padding:.8rem;border-radius:6px;white-space:pre-wrap;font-size:.85rem}
</style></head>
<body>
<h2>Aarogya-Sahayak — Offline ASHA Companion (Low-Battery Mode)</h2>
<div class="chips">
  <button class="chip c-red" onclick="quickAsk('8 month pregnant ko bleeding ho rahi hai')">[Bleeding]</button>
  <button class="chip c-red" onclick="quickAsk('2 saal ke bachche ko jhatke aa rahe hai')">[Fits / Jhatke]</button>
  <button class="chip c-amb" onclick="quickAsk('4 saal ki bachchi ko 9 din se roz bukhar hai')">[High Fever &gt;7d]</button>
  <button class="chip c-red" onclick="quickAsk('navjat shishu ki pasli chal rahi hai, saans nahi le raha')">[No Breathing]</button>
  <button class="chip c-gray" onclick="toggleTTS()" id="ttsBtn">TTS: OFF</button>
  <button class="chip c-blue" onclick="reloadCfg()">Hot-Reload Rules</button>
</div>
<textarea id="q" placeholder="Type or tap a symptom chip (English, Hinglish, Devanagari)..."></textarea><br>
<button class="chip c-blue" onclick="ask()">Ask Protocol Assistant</button>
<div id="result" class="card" style="display:none"></div>
<details class="card"><summary><b>Judge Red-Team / Pipeline Trace Drawer</b></summary><pre id="trace"></pre></details>
<script>
let tts = false;
function toggleTTS(){ tts = !tts; document.getElementById('ttsBtn').textContent = 'TTS: ' + (tts?'ON':'OFF'); }
function quickAsk(t){ document.getElementById('q').value = t; ask(); }
async function reloadCfg(){ await fetch('/api/reload',{method:'POST'}); alert('Config & protocols reloaded!'); }
async function ackSms(id){ await fetch('/api/sms-ack',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})}); ask(); }
async function ask(){
  const r = await fetch('/api/ask',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({question_text:document.getElementById('q').value,household_id:'HH-142'})});
  const d = await r.json();
  const resDiv = document.getElementById('result');
  resDiv.style.display = 'block';
  const badge = d.escalate ? '<span class="badge b-esc">ESCALATE 108/102</span>' : '<span class="badge b-ok">PROTOCOL GROUNDED</span>';
  const llmBadge = d.pipeline_trace.llm_bypassed ? '<span class="badge b-ok">LLM: SKIPPED (0 Hallucination Risk)</span>' : '';
  let html = badge + llmBadge + '<p><b>Answer (' + d.cited_section_ids.join(', ') + '):</b> ' + d.answer_text + '</p>';
  if (d.family_script) html += '<p><b>What to Say to Family:</b> ' + d.family_script + '</p>';
  if (d.wait_time_steps && d.wait_time_steps.length) html += '<ul>' + d.wait_time_steps.map(s=>'<li>'+s+'</li>').join('') + '</ul>';
  if (d.queued_sms) html += '<p><b>2G SMS ('+d.queued_sms.payload.length+'/160 chars):</b> <code>'+d.queued_sms.payload+'</code> <button onclick="ackSms('+d.queued_sms.id+')">PHC Called / Lock</button></p>';
  resDiv.innerHTML = html;
  document.getElementById('trace').textContent = JSON.stringify(d.pipeline_trace, null, 2);
  if (tts && 'speechSynthesis' in window) { speechSynthesis.cancel(); speechSynthesis.speak(new SpeechSynthesisUtterance(d.answer_text)); }
}
</script></body></html>"""


def run_server(data_dir: Path, port: int = 8085) -> None:
    cfg = SRC_DIR.parent / "config"
    assistant = AarogyaSahayakAssistant(cfg, data_dir / "protocols")
    store = SQLiteProtocolStore(SRC_DIR.parent / "aarogya_sahayak.db")
    store.index_sections(assistant.retriever.sections)
    sms_queue = OfflineSMSQueue(store)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/api/sms-queue":
                body = json.dumps(sms_queue.list_pending()).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(_HTML.encode("utf-8"))

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            if self.path == "/api/reload":
                assistant.reload_config()
                store.index_sections(assistant.retriever.sections)
                res = {"status": "reloaded", "sections": len(assistant.retriever.sections)}
            elif self.path == "/api/sms-ack":
                ok = sms_queue.acknowledge(int(payload.get("id", 0)))
                res = {"acknowledged": ok}
            elif self.path == "/api/ask":
                res = assistant.answer_with_trace(payload.get("question_id", "WEB-1"), payload.get("question_text", ""))
                if res["escalate"]:
                    res["queued_sms"] = sms_queue.enqueue(
                        "PHC_MO",
                        res["cited_section_ids"][0],
                        payload.get("question_text", ""),
                        household_id=payload.get("household_id", "HH-142"),
                    )
            else:
                self.send_error(404)
                return
            body = json.dumps(res, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

    print(f"Aarogya-Sahayak offline server running on http://127.0.0.1:{port}")
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--port", type=int, default=8085)
    a = ap.parse_args()
    run_server(a.data_dir, a.port)
