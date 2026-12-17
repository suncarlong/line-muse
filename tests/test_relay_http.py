"""HttpRelayClient round-trip against a local fake Worker HTTP server.

The fake implements the relay-worker API (GET /pull, POST /ack,
GET /health, Bearer auth) in memory. No external network, no real
credentials: token below is a test fake.
"""
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import urlparse, parse_qs

from backend.relay import HttpRelayClient, RelayError

FAKE_TOKEN = "fake-test-poll-token"


class FakeWorker:
    def __init__(self):
        self.rows = []          # {seq, webhook_event_id, received_at, event, acked}
        self.ack_bodies = []
        self.fail_next_pull = False

    def add(self, event):
        self.rows.append({
            "seq": len(self.rows) + 1,
            "webhook_event_id": event["webhookEventId"],
            "received_at": 1765000000000,
            "event": event,
            "acked": False,
        })


def make_handler(worker: FakeWorker):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authed(self):
            return self.headers.get("Authorization") == f"Bearer {FAKE_TOKEN}"

        def do_GET(self):
            url = urlparse(self.path)
            if not self._authed():
                return self._send(401, {"ok": False, "error": "unauthorized"})
            if url.path == "/health":
                return self._send(200, {"ok": True, "unacked":
                                        sum(1 for r in worker.rows if not r["acked"])})
            if url.path == "/pull":
                if worker.fail_next_pull:
                    worker.fail_next_pull = False
                    return self._send(500, {"ok": False, "error": "boom"})
                qs = parse_qs(url.query)
                cursor = int(qs.get("cursor", ["0"])[0])
                limit = int(qs.get("limit", ["50"])[0])
                batch = [r for r in worker.rows
                         if r["seq"] > cursor and not r["acked"]][:limit]
                return self._send(200, {
                    "ok": True,
                    "events": [{"seq": r["seq"], "cursor": str(r["seq"]),
                                "webhook_event_id": r["webhook_event_id"],
                                "received_at": r["received_at"],
                                "event": r["event"]} for r in batch],
                    "next_cursor": str(batch[-1]["seq"]) if batch else str(cursor),
                })
            return self._send(404, {"ok": False, "error": "not found"})

        def do_POST(self):
            url = urlparse(self.path)
            if not self._authed():
                return self._send(401, {"ok": False, "error": "unauthorized"})
            if url.path != "/ack":
                return self._send(404, {"ok": False, "error": "not found"})
            body = json.loads(self.rfile.read(
                int(self.headers.get("Content-Length", 0))) or b"{}")
            worker.ack_bodies.append(body)
            ids = set(body.get("ids") or [])
            cursor = body.get("cursor")
            acked = 0
            for r in worker.rows:
                if not r["acked"] and (r["webhook_event_id"] in ids
                                       or (cursor is not None and r["seq"] <= cursor)):
                    r["acked"] = True
                    acked += 1
            return self._send(200, {"ok": True, "acked": acked})

    return Handler


def line_event(eid, text="Fed 利率怎麼看"):
    return {"type": "message", "webhookEventId": eid,
            "source": {"type": "group", "groupId": "Cgroup1", "userId": "Uuser1"},
            "message": {"id": f"m-{eid}", "type": "text", "text": text}}


class TestHttpRelayClient(unittest.TestCase):
    def setUp(self):
        self.worker = FakeWorker()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.worker))
        self.thread = threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.05), daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def client(self, token=FAKE_TOKEN):
        return HttpRelayClient(base_url=self.base_url, poll_token=token, timeout=5)

    def test_pull_ack_roundtrip_maps_to_existing_interface(self):
        self.worker.add(line_event("e1"))
        self.worker.add(line_event("e2", "財報營收如何"))
        client = self.client()

        batch = client.pull(None, 50)
        self.assertEqual([r["cursor"] for r in batch["events"]], ["1", "2"])
        self.assertEqual(batch["events"][0]["event"]["webhookEventId"], "e1")
        self.assertEqual(batch["next_cursor"], "2")

        out = client.ack(batch["next_cursor"])
        self.assertEqual(out["acked"], 2)
        # ack sent explicit ids (tracked from pull) plus cursor fallback
        self.assertEqual(self.worker.ack_bodies[-1]["ids"], ["e1", "e2"])
        self.assertEqual(self.worker.ack_bodies[-1]["cursor"], 2)

        again = client.pull(batch["next_cursor"], 50)
        self.assertEqual(again["events"], [])
        self.assertEqual(again["next_cursor"], "2")

    def test_pull_limit_and_cursor(self):
        for i in range(3):
            self.worker.add(line_event(f"e{i + 1}"))
        client = self.client()
        batch = client.pull("0", 2)
        self.assertEqual(len(batch["events"]), 2)
        self.assertEqual(batch["next_cursor"], "2")
        batch2 = client.pull(batch["next_cursor"], 50)
        self.assertEqual([r["event"]["webhookEventId"] for r in batch2["events"]], ["e3"])

    def test_wrong_token_raises_relay_error(self):
        self.worker.add(line_event("e1"))
        with self.assertRaises(RelayError):
            self.client(token="wrong").pull(None, 50)
        with self.assertRaises(RelayError):
            self.client(token="wrong").health()

    def test_server_error_raises_so_heartbeat_can_backoff(self):
        self.worker.add(line_event("e1"))
        self.worker.fail_next_pull = True
        client = self.client()
        with self.assertRaises(RelayError):
            client.pull(None, 50)
        # Next pull succeeds; event was never acked, so it redelivers.
        self.assertEqual(len(client.pull(None, 50)["events"]), 1)

    def test_unconfigured_client_connects_nowhere(self):
        with mock.patch.dict(os.environ,
                             {"RELAY_BASE_URL": "", "RELAY_POLL_TOKEN": ""}):
            client = HttpRelayClient()
            with self.assertRaises(RelayError):
                client.pull(None, 50)
            self.assertIsNone(HttpRelayClient.from_env())

    def test_incomplete_read_retried(self):
        # Cloudflare edge 瞬斷回 IncompleteRead，須在 client 內重試，
        # 不可冒泡到 responder 迴圈延誤 poll（2026-12-16）。
        import http.client
        import io
        ok_body = json.dumps({"ok": True, "unacked": 0}).encode()

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()

        calls = {"n": 0}

        def flaky(req, timeout=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise http.client.IncompleteRead(b"", 43)
            return Resp(ok_body)

        with mock.patch("backend.relay.urllib.request.urlopen", flaky), \
                mock.patch("backend.relay.time.sleep", lambda s: None):
            self.assertEqual(self.client().health()["unacked"], 0)
        self.assertEqual(calls["n"], 2)

    def test_from_env_and_health(self):
        self.worker.add(line_event("e1"))
        env = {"RELAY_BASE_URL": self.base_url, "RELAY_POLL_TOKEN": FAKE_TOKEN}
        with mock.patch.dict(os.environ, env):
            client = HttpRelayClient.from_env()
            self.assertIsNotNone(client)
            self.assertEqual(client.health()["unacked"], 1)


if __name__ == "__main__":
    unittest.main()
