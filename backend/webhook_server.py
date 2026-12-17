"""Local webhook receiver (stdlib http.server).

NOT connected to real LINE. In production this sits behind a public
HTTPS relay that forwards short requests; the relay + queue absorb
retries so a tunnel drop delays but never loses an event.

Run locally:
    LINE_CHANNEL_SECRET=test-secret python3 -m backend.webhook_server
Secret is read from env at runtime only; never commit a real one.
"""
from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .core import Config, Store, verify_signature


def make_handler(store: Store, channel_secret: str):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep test output clean
            pass

        def _reply(self, code: int, obj: dict):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/health":
                self._reply(200, {"ok": True, "stats": store.stats()})
            else:
                self._reply(404, {"error": "not_found"})

        def do_POST(self):
            if self.path != "/webhook":
                return self._reply(404, {"error": "not_found"})
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            signature = self.headers.get("x-line-signature")
            if not verify_signature(channel_secret, body, signature):
                # Fail-closed: unverified payloads never reach the queue.
                return self._reply(401, {"error": "bad_signature"})
            try:
                payload = json.loads(body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return self._reply(400, {"error": "bad_json"})
            results = store.ingest_webhook(payload)
            self._reply(200, {"results": results})

    return Handler


def main():
    secret = os.environ.get("LINE_CHANNEL_SECRET", "")
    if not secret:
        raise SystemExit("LINE_CHANNEL_SECRET env var required (use a test value locally)")
    db = os.environ.get("ADVISORY_DB", "data/advisory.db")
    # Allowlists come from env for local runs; empty = fail-closed.
    config = Config(
        allowed_group_ids=set(filter(None, os.environ.get("ALLOWED_GROUP_IDS", "").split(","))),
        allowed_user_ids=set(filter(None, os.environ.get("ALLOWED_USER_IDS", "").split(","))),
        approver_user_ids=set(filter(None, os.environ.get("APPROVER_USER_IDS", "").split(","))),
    )
    store = Store(db, config)
    port = int(os.environ.get("PORT", "8787"))
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(store, secret))
    print(f"webhook receiver on http://127.0.0.1:{port}/webhook (local only, not LINE)")
    server.serve_forever()


if __name__ == "__main__":
    main()
