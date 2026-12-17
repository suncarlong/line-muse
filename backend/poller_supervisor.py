"""Resident poller supervisor: discovery -> allowlist -> heartbeat.

systemd user bus is unavailable on this VM, so this runs under nohup.

Phase 1 (discovery): peek the relay queue WITHOUT ack, so no event is
dropped by the empty-allowlist fail-closed ingest. Record event types
and source IDs only (no message text) to data/discovery.json.

Phase 2: when a group message arrives from the same userId that first
messaged the bot 1:1 (presumed owner, the account owner who added the
bot as friend and invited it to his private group), write that single
groupId + userId to .secrets/allowlist.env (allowed + approver) and
exec the heartbeat with the allowlist env. Sender stays DryRun:
heartbeat never sends LINE messages.

If .secrets/allowlist.env already exists, skip discovery entirely.
"""
from __future__ import annotations

import atexit
import faulthandler
import json
import os
import signal
import sys
import time
import traceback
from pathlib import Path

from .relay import HttpRelayClient, RelayError

ROOT = Path(__file__).resolve().parent.parent
SECRETS = ROOT / ".secrets"
ALLOWLIST_FILE = SECRETS / "allowlist.env"
DISCOVERY_FILE = ROOT / "data" / "discovery.json"
RELAY_BASE_URL = os.environ.get(
    "RELAY_BASE_URL", "https://your-relay.example.workers.dev")


def log(msg: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def load_allowlist() -> dict:
    env = {}
    if ALLOWLIST_FILE.exists():
        for line in ALLOWLIST_FILE.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def start_heartbeat(allow: dict) -> None:
    os.environ.update({
        "RELAY_BASE_URL": RELAY_BASE_URL,
        "RELAY_POLL_TOKEN": (SECRETS / "poll_token").read_text().strip(),
        "ADVISORY_DB": str(ROOT / "data" / "advisory.db"),
        "ALLOWED_GROUP_IDS": allow.get("ALLOWED_GROUP_IDS", ""),
        "ALLOWED_USER_IDS": allow.get("ALLOWED_USER_IDS", ""),
        "APPROVER_USER_IDS": allow.get("APPROVER_USER_IDS", ""),
    })
    os.chdir(ROOT)
    os.environ.setdefault("GROUP_MEMBER_COUNT", "45")
    log(f"starting responder allowlist groups={allow.get('ALLOWED_GROUP_IDS')} "
        f"users={allow.get('ALLOWED_USER_IDS')} approver={allow.get('APPROVER_USER_IDS')}")
    # Resident responder (2026-12-12): polls relay, answers commands
    # deterministically, replies on replyToken (free). Replaces the
    # dispatch-only heartbeat, which left tasks unanswered.
    from .core import Config, Store
    from .relay import HttpRelayClient
    from .responder import run_service
    config = Config(
        allowed_group_ids=set(filter(None, allow.get("ALLOWED_GROUP_IDS", "").split(","))),
        allowed_user_ids=set(filter(None, allow.get("ALLOWED_USER_IDS", "").split(","))),
        approver_user_ids=set(filter(None, allow.get("APPROVER_USER_IDS", "").split(","))),
        group_member_count=int(os.environ["GROUP_MEMBER_COUNT"]),
        # Approver command in a new group auto-joins it; persist back
        # to allowlist.env so the group survives restarts.
        allowlist_file=str(ALLOWLIST_FILE),
    )
    store = Store(str(ROOT / "data" / "advisory.db"), config,
                  relay_client=HttpRelayClient.from_env())
    run_service(store)


def discovery() -> dict:
    client = HttpRelayClient(RELAY_BASE_URL,
                             (SECRETS / "poll_token").read_text().strip())
    first_user_id = None
    seen = {}
    log("discovery phase: peeking relay queue (no ack) for group event")
    while True:
        allow = load_allowlist()
        if allow.get("ALLOWED_GROUP_IDS"):
            return allow
        try:
            batch = client.pull(cursor=0, limit=50)
        except RelayError as e:
            log(f"pull error (retry): {e}")
            time.sleep(10)
            continue
        for item in batch.get("events", []):
            ev = item.get("event") or item
            wid = ev.get("webhookEventId")
            source = ev.get("source") or {}
            if wid in seen:
                continue
            seen[wid] = {"type": ev.get("type"), "source": source,
                         "msg_type": (ev.get("message") or {}).get("type")}
            log(f"event type={ev.get('type')} source={source}")
            if source.get("type") == "user" and first_user_id is None:
                first_user_id = source.get("userId")
            group_id = source.get("groupId") or source.get("roomId")
            user_id = source.get("userId")
            if group_id and user_id and first_user_id and user_id == first_user_id:
                allow = {
                    "ALLOWED_GROUP_IDS": group_id,
                    "ALLOWED_USER_IDS": user_id,
                    "APPROVER_USER_IDS": user_id,
                }
                SECRETS.mkdir(mode=0o700, exist_ok=True)
                ALLOWLIST_FILE.write_text(
                    "# auto-discovered: group message from first 1:1 tester\n"
                    + "\n".join(f"{k}={v}" for k, v in allow.items()) + "\n")
                ALLOWLIST_FILE.chmod(0o600)
                log(f"allowlist written group={group_id} user/approver={user_id}")
                DISCOVERY_FILE.parent.mkdir(exist_ok=True)
                DISCOVERY_FILE.write_text(json.dumps(
                    {"events": list(seen.values()), "allowlist": allow},
                    ensure_ascii=False, indent=2))
                return allow
        DISCOVERY_FILE.parent.mkdir(exist_ok=True)
        DISCOVERY_FILE.write_text(json.dumps(
            {"events": list(seen.values()), "first_user_id": first_user_id,
             "allowlist": None}, ensure_ascii=False, indent=2))
        time.sleep(10)


def _install_exit_logging() -> None:
    """Record WHY the process ends. Deaths on 2026-12-13 left no
    traceback: the VM itself restarted (uptime reset), killing the
    nohup process. Signal/atexit logging distinguishes external
    kills from code crashes next time."""
    faulthandler.enable(file=sys.stderr)

    def _on_signal(signum, _frame):
        log(f"received signal {signum} ({signal.Signals(signum).name}), exiting")
        raise SystemExit(128 + signum)

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, _on_signal)
    atexit.register(lambda: log("process exiting (atexit)"))


def main() -> None:
    _install_exit_logging()
    log(f"supervisor start pid={os.getpid()}")
    backoff = 5
    while True:
        try:
            allow = load_allowlist()
            if not allow.get("ALLOWED_GROUP_IDS"):
                allow = discovery()
            start_heartbeat(allow)
            log("responder loop returned unexpectedly; restarting")
        except SystemExit:
            raise
        except BaseException:
            # Never die on a code/connection error: log full traceback
            # and restart the responder in-process with backoff.
            log("responder crashed, restarting:\n" + traceback.format_exc())
        time.sleep(backoff)
        backoff = min(backoff * 2, 60)


if __name__ == "__main__":
    main()
