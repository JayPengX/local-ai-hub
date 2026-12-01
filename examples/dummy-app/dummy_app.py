"""Dummy hub app (standard library only).

GET  /health         -> {"ok": true}
GET  /               -> small page with buttons
POST /api/lease      -> asks the arbiter for a 512 MB GPU lease for 30 s, returns it
POST /api/complete   -> one background-priority chat completion through the arbiter
POST /api/shutdown   -> "saves" and exits
"""

from __future__ import annotations

import argparse
import json
import os
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ARBITER = os.environ.get("HUB_ARBITER_BASE", "http://127.0.0.1:8600")
KEY = os.environ.get("HUB_ARBITER_API_KEY", "")
NAME = os.environ.get("HUB_APP_NAME", "dummy-app")

PAGE = b"""<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>Dummy App</title><body style="font-family:system-ui;max-width:640px;margin:2rem auto;padding:0 16px">
<h1>Dummy App</h1><p>Registered with the hub by <code>hub-app.yaml</code>.</p>
<button onclick="go('/api/lease')">Take a GPU lease</button>
<button onclick="go('/api/complete')">Ask the arbiter</button>
<pre id=o style="white-space:pre-wrap"></pre>
<script>async function go(p){o.textContent='...';const r=await fetch(p,{method:'POST'});
o.textContent=JSON.stringify(await r.json(),null,2)}</script>"""


def call(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(ARBITER + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Client", NAME)
    req.add_header("X-Priority", "background")
    if KEY:
        req.add_header("Authorization", f"Bearer {KEY}")
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return {"status": r.status, "body": json.loads(r.read() or b"{}")}
    except urllib.error.HTTPError as e:
        return {"status": e.code, "body": json.loads(e.read() or b"{}")}


class Handler(BaseHTTPRequestHandler):
    server_version = "dummy-app"

    def _json(self, obj, status=200):
        raw = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/health":
            return self._json({"ok": True})
        if self.path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(PAGE)
            return
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        if self.path == "/api/lease":
            lease = call("POST", "/arbiter/lease", {"client": NAME, "vram_mb": 512,
                                                    "priority": "background",
                                                    "max_seconds": 30, "wait_s": 30})
            return self._json(lease)
        if self.path == "/api/complete":
            res = call("POST", "/v1/chat/completions", {
                "model": "default", "max_tokens": 40, "reasoning_effort": "none",
                "messages": [{"role": "user",
                              "content": "Say hello from the dummy app in 5 words. /no_think"}],
            })
            return self._json(res)
        if self.path == "/api/shutdown":
            self._json({"ok": True, "saved": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        self._json({"error": "not found"}, 404)

    def log_message(self, fmt, *args):
        print(fmt % args, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8790)
    args = ap.parse_args()
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
