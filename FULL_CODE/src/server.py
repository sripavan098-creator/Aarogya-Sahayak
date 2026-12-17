#!/usr/bin/env python3
"""Offline local HTTP server & demo UI for Aarogya-Sahayak (H5)."""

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
<style>body{font-family:system-ui,sans-serif;max-width:760px;margin:2rem auto;padding:0 1rem}
textarea{width:100%;height:80px;padding:.5rem}button{padding:.5rem 1rem;margin-top:.5rem}
pre{background:#f4f4f4;padding:1rem;border-radius:6px;white-space:pre-wrap}</style></head>
<body><h2>Aarogya-Sahayak — Offline ASHA Companion</h2>
<textarea id="q" placeholder="Ask in English, Hinglish, or Devanagari..."></textarea><br>
<button onclick="ask()">Ask Protocol Assistant</button>
<pre id="out"></pre>
<script>
async function ask(){
  const r = await fetch('/api/ask',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({question_text:document.getElementById('q').value})});
  document.getElementById('out').textContent = JSON.stringify(await r.json(), null, 2);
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
            if self.path != "/api/ask":
                self.send_error(404)
                return
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            res = assistant.answer(payload.get("question_id", "WEB-1"), payload.get("question_text", ""))
            if res["escalate"]:
                res["queued_sms"] = sms_queue.enqueue("PHC_MO", res["cited_section_ids"][0], payload.get("question_text", ""))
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
