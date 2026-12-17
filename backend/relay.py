"""Relay-queue clients: LINE webhook -> Cloudflare Worker -> D1 -> VM pull.

owner approved the Cloudflare relay design (LINE-接入方案.md, 2026-12-12).
The Worker lives in relay-worker/; it is implemented and unit-tested but
NOT deployed yet (no Cloudflare account connected, no real credentials).

The VM has no public inbound入口, so it only ever pulls outbound:
heartbeat tick -> HttpRelayClient.pull(cursor) -> local ingest (second
dedupe layer) -> commit -> ack. StubRelayClient simulates the D1 queue
in memory for local tests.
"""
from __future__ import annotations

import http.client
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Protocol


class RelayClient(Protocol):
    def pull(self, cursor: str | None, limit: int) -> dict:
        """Return {"events": [{"cursor": str, "event": dict}, ...],
        "next_cursor": str | None}. Events after `cursor`, oldest first."""
        ...

    def ack(self, cursor: str) -> dict:
        """Confirm events up to `cursor` are committed locally; the
        relay may then delete them. Called only after local commit."""
        ...


class StubRelayClient:
    """In-memory simulation of the Worker+D1 relay queue.

    push_event simulates the Worker: signature already verified there,
    webhookEventId is the primary key so LINE redelivery dedupes at
    the relay layer (first layer; the VM dedupes again on ingest).
    """

    def __init__(self):
        self._rows: list[dict] = []      # [{cursor, event}] in order
        self._seen_ids: set = set()
        self._seq = 0
        self.acked_cursor: str | None = None

    def push_event(self, event: dict) -> dict:
        event_id = event.get("webhookEventId") or (event.get("message") or {}).get("id")
        if event_id in self._seen_ids:
            return {"stored": False, "reason": "duplicate_at_relay"}
        self._seen_ids.add(event_id)
        self._seq += 1
        cursor = str(self._seq)
        self._rows.append({"cursor": cursor, "event": event})
        return {"stored": True, "cursor": cursor}

    def pull(self, cursor: str | None, limit: int) -> dict:
        after = int(cursor) if cursor else 0
        batch = [r for r in self._rows if int(r["cursor"]) > after][:limit]
        return {
            "events": batch,
            "next_cursor": batch[-1]["cursor"] if batch else cursor,
        }

    def ack(self, cursor: str) -> dict:
        upto = int(cursor)
        before = len(self._rows)
        self._rows = [r for r in self._rows if int(r["cursor"]) > upto]
        self.acked_cursor = cursor
        return {"acked_cursor": cursor, "deleted": before - len(self._rows)}

    @property
    def depth(self) -> int:
        return len(self._rows)


class RelayError(RuntimeError):
    """Relay HTTP failure. Raised so the heartbeat records it and backs
    off; events stay unacked in D1 and redeliver next tick (no loss)."""


class HttpRelayClient:
    """Real client for the relay Worker (relay-worker/src/worker.js).

    GET  /pull?cursor=N&limit=M   Bearer <poll token>
    POST /ack  {"ids": [...], "cursor": N}
    GET  /health

    base_url / poll_token come from arguments or env RELAY_BASE_URL /
    RELAY_POLL_TOKEN (secure storage at runtime) — never hard-coded,
    never logged. Without them, pull/ack raise RelayError and connect
    nowhere (fail-closed), so local runs stay offline by default.
    """

    def __init__(self, base_url: str | None = None,
                 poll_token: str | None = None,
                 timeout: float = 10.0):
        self.base_url = (base_url or os.environ.get("RELAY_BASE_URL") or "").rstrip("/")
        self._poll_token = poll_token or os.environ.get("RELAY_POLL_TOKEN")
        self.timeout = timeout
        # (seq, webhook_event_id) pulled but not yet acked, so ack(cursor)
        # can send explicit ids; cursor is also sent as the restart-safe
        # fallback (Worker acks seq <= cursor).
        self._pending: list[tuple[int, str]] = []

    @classmethod
    def from_env(cls) -> "HttpRelayClient | None":
        """Client if RELAY_BASE_URL + RELAY_POLL_TOKEN are set, else None
        (heartbeat then runs local-only, as before)."""
        if os.environ.get("RELAY_BASE_URL") and os.environ.get("RELAY_POLL_TOKEN"):
            return cls()
        return None

    def _require_config(self):
        if not self.base_url or not self._poll_token:
            raise RelayError(
                "relay not configured: set RELAY_BASE_URL and "
                "RELAY_POLL_TOKEN (Worker not deployed yet; see DEPLOY.md)")

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        self._require_config()
        data = json.dumps(body).encode() if body is not None else None
        # Cloudflare edge intermittently closes Python urllib connections
        # without a response (RemoteDisconnected, ~1 in 5 pulls on
        # 2026-12-12 while curl was fine). Force a fresh connection per
        # request (Connection: close) and retry transient drops; pull and
        # ack are both idempotent, so retrying is safe.
        last_exc: Exception | None = None
        for attempt in range(4):
            req = urllib.request.Request(
                self.base_url + path, data=data, method=method,
                headers={"Authorization": f"Bearer {self._poll_token}",
                         "Accept": "application/json",
                         "Connection": "close",
                         # Cloudflare edge 403s (error 1010) the default Python UA
                         "User-Agent": "line-investment-assistant-relay-heartbeat/1.0",
                         **({"Content-Type": "application/json"} if data else {})})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as e:
                raise RelayError(f"relay {method} {path} -> HTTP {e.code}") from e
            except (http.client.RemoteDisconnected,
                    http.client.IncompleteRead, http.client.HTTPException,
                    ConnectionResetError,
                    urllib.error.URLError, TimeoutError, OSError) as e:
                last_exc = e
                if attempt < 3:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                raise RelayError(f"relay {method} {path} failed: {e}") from e
            except (ValueError, UnicodeDecodeError) as e:
                raise RelayError(
                    f"relay {method} {path} returned invalid JSON") from e
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            raise RelayError(f"relay {method} {path} returned not-ok payload")
        return payload

    def pull(self, cursor: str | None, limit: int) -> dict:
        after = int(cursor) if cursor else 0
        qs = urllib.parse.urlencode({"cursor": after, "limit": int(limit)})
        payload = self._request("GET", f"/pull?{qs}")
        events = []
        for row in payload.get("events", []):
            seq = int(row.get("seq", row.get("cursor")))
            event = row.get("event") or row.get("payload") or {}
            event_id = row.get("webhook_event_id") or event.get("webhookEventId")
            if event_id:
                self._pending.append((seq, str(event_id)))
            events.append({"cursor": str(seq), "event": event})
        next_cursor = payload.get("next_cursor")
        return {"events": events,
                "next_cursor": str(next_cursor) if next_cursor is not None else cursor}

    def ack(self, cursor: str) -> dict:
        upto = int(cursor)
        ids = [eid for seq, eid in self._pending if seq <= upto]
        payload = self._request("POST", "/ack", {"ids": ids, "cursor": upto})
        self._pending = [(s, e) for s, e in self._pending if s > upto]
        return {"acked_cursor": cursor, "acked": payload.get("acked", 0)}

    def health(self) -> dict:
        return self._request("GET", "/health")
