"""Open-heartbeat loop: resident listening, one agent at a time.

Unlike the MCP council workspace there is no meeting to open, no
start confirmation and no waiting for everyone to arrive. The bot
sits in the allowlist group; this loop ticks, and each tick either
dispatches exactly one agent (single-dispatch lease in core.Store)
or is an idle no-op with backoff. Delay is acceptable, loss is not:
tasks stay queued until dispatched, leases expire and reclaim.

The loop itself never runs an agent -- dispatch means the task is
claimed for one role (with RAG context attached); the agent works
through MCP and ends its turn with complete_dispatch, after which
the next tick may dispatch the next role/task.

Run locally (not connected to real LINE):
  ADVISORY_DB=data/advisory.db python3 -m backend.heartbeat
"""
from __future__ import annotations

import json
import os
import threading
import time

from .core import Config, Store
from .relay import HttpRelayClient


def run_heartbeat(store: Store, stop_event: threading.Event | None = None,
                  sleep_fn=time.sleep, max_ticks: int | None = None,
                  on_tick=None) -> list[dict]:
    """Tick until stopped (or max_ticks, for tests). Each tick is a
    short request; a failed tick is recorded by the store and the
    loop retries after the interval instead of dying."""
    stop_event = stop_event or threading.Event()
    results = []
    while not stop_event.is_set():
        tick = store.heartbeat_tick()
        results.append(tick)
        if on_tick:
            on_tick(tick)
        if max_ticks is not None and len(results) >= max_ticks:
            break
        # Busy/idle interval comes from the tick (idle backoff inside).
        sleep_fn(tick["next_interval_seconds"])
    return results


def main():
    db = os.environ.get("ADVISORY_DB", "data/advisory.db")
    config = Config(
        allowed_group_ids=set(filter(None, os.environ.get("ALLOWED_GROUP_IDS", "").split(","))),
        allowed_user_ids=set(filter(None, os.environ.get("ALLOWED_USER_IDS", "").split(","))),
        approver_user_ids=set(filter(None, os.environ.get("APPROVER_USER_IDS", "").split(","))),
        heartbeat_interval_seconds=float(os.environ.get("HEARTBEAT_INTERVAL_SECONDS", "5")),
        lease_seconds=float(os.environ.get("LEASE_SECONDS", "300")),
    )
    # Relay client only when RELAY_BASE_URL + RELAY_POLL_TOKEN are set
    # (Worker deployed; see DEPLOY.md). Otherwise local-only, as before.
    relay_client = HttpRelayClient.from_env()
    store = Store(db, config, relay_client=relay_client)

    def log(tick):
        print(json.dumps({
            "tick": tick["tick_count"], "status": tick["status"],
            "reason": tick["reason"], "queue_depth": tick["queue_depth"],
            "role": (tick["current_dispatch"] or {}).get("role"),
            "next_interval_seconds": tick["next_interval_seconds"],
        }, ensure_ascii=False), flush=True)

    mode = "relay polling enabled" if relay_client else "local only, not connected to LINE"
    print(f"open heartbeat running ({mode}); Ctrl-C to stop")
    try:
        run_heartbeat(store, on_tick=log)
    except KeyboardInterrupt:
        print("heartbeat stopped", json.dumps(store.heartbeat_status(),
                                              ensure_ascii=False))


if __name__ == "__main__":
    main()
