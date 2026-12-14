#!/usr/bin/env python3
"""Offline QA stub for the release countdown / retention UI.

Serves the real `frontend/` files plus a fixed, fake JSON API so the Live API
code path (expires_at, `retention`, download links) can be exercised in a browser
without a backend, a model call, or a stored lab.

    .venv/bin/python tests/frontend/qa_stub_server.py --port 18765
    STUB_FULL=1 ...   # report a full shelf (total == max_labs) for the cap warning

Loopback only. Not part of the app; never imported by app/.
"""
import argparse
import datetime
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend"

TTL_SECONDS = 600
MAX_LABS = 50
FULL_SHELF = os.environ.get("STUB_FULL") == "1"

# id, title, minutes from now until expiry (negative = already expired)
LAB_ROWS = [
    ("stub-live-fresh", "Droop control and storage dispatch (stub ready lab)", 7.0),
    ("stub-live-urgent", "Lift, circulation and angle of attack (stub ready lab)", 1.2),
    ("stub-live-expired", "Ballistic re-entry corridor (stub ready lab)", -3.0),
]


def iso(seconds_from_now: float) -> str:
    moment = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(
        seconds=seconds_from_now
    )
    return moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def lab_payload(lab_id: str, minutes: float) -> dict:
    created = iso(minutes * 60 - TTL_SECONDS)
    return {
        "id": lab_id,
        "corpus_id": "stub-corpus-1",
        "corpus_display_name": "stub-corpus.md",
        "status": "ready",
        "title": lab_id.replace("stub-live-", "Stub lab "),
        "created_at": created,
        "expires_at": iso(minutes * 60),
        "equation_count": 2,
        "citation_count": 2,
        "verification_status": "passed",
        "demo": False,
    }


FRAME_HTML = b"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<title>Stub lab frame</title></head><body style="font-family:system-ui;background:#0d1016;color:#eef1f7">
<h1>Stub lab</h1><input id="angle" type="range" min="0" max="15" value="5">
<output id="angle-out">5</output>
<script>document.getElementById('angle').addEventListener('input',function(e){
document.getElementById('angle-out').textContent=e.target.value;});</script>
</body></html>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "TPLQAStub/1.0"

    def log_message(self, fmt, *args):  # keep the console quiet
        sys.stderr.write("stub %s\n" % (fmt % args))

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, payload: dict, status: int = 200) -> None:
        self._send(status, json.dumps(payload).encode(), "application/json")

    def _static(self, name: str, ctype: str) -> None:
        path = FRONTEND / name
        if not path.is_file():
            self._json({"error": {"code": "not_found", "message": name}}, 404)
            return
        self._send(200, path.read_bytes(), ctype)

    def do_GET(self):  # noqa: N802 - http.server API
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._static("index.html", "text/html; charset=utf-8")
        elif path == "/app.js":
            self._static("app.js", "text/javascript; charset=utf-8")
        elif path == "/styles.css":
            self._static("styles.css", "text/css; charset=utf-8")
        elif path == "/demo-lab.html":
            self._static("demo-lab.html", "text/html; charset=utf-8")
        elif path == "/health":
            self._json({"status": "ok", "service": "qa-stub", "version": "0.0.0"})
        elif path == "/api/labs":
            rows = [lab_payload(i, m) for i, t, m in LAB_ROWS]
            self._json(
                {
                    "labs": rows,
                    "pagination": {"limit": 12, "offset": 0, "total": len(rows), "returned": len(rows), "has_more": False},
                    "retention": {
                        "ttl_seconds": TTL_SECONDS,
                        "max_labs": MAX_LABS,
                        "total": MAX_LABS if FULL_SHELF else len(rows),
                    },
                }
            )
        elif path.startswith("/api/labs/") and path.endswith("/download"):
            lab_id = path[len("/api/labs/"): -len("/download")]
            if any(r[0] == lab_id for r in LAB_ROWS):
                self._send(200, b"<!DOCTYPE html><html><body>stub artifact</body></html>", "text/html; charset=utf-8")
            else:
                self._json({"error": {"code": "lab_not_found", "message": "gone"}}, 404)
        elif path.startswith("/api/labs/"):
            lab_id = path[len("/api/labs/"):]
            for row_id, _title, minutes in LAB_ROWS:
                if row_id == lab_id:
                    self._json({"lab": lab_payload(row_id, minutes)})
                    return
            self._json({"error": {"code": "lab_not_found", "message": "unknown"}}, 404)
        elif path.startswith("/lab/") and path.endswith("/frame"):
            self._send(200, FRAME_HTML, "text/html; charset=utf-8")
        elif path.startswith("/lab/"):
            self._send(200, b"<!DOCTYPE html><html><body>stub wrapper</body></html>", "text/html; charset=utf-8")
        else:
            self._json({"error": {"code": "not_found", "message": path}}, 404)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18765)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"stub on http://127.0.0.1:{args.port}  full_shelf={FULL_SHELF}", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
