"""Real LINE sender.

Credential: LINE Channel Access Token from the
LINE_CHANNEL_ACCESS_TOKEN environment variable (inject it from your
secret manager; never commit it to the repo or write it to logs).

Quota (TW light plan, 200 push units/month):
- reply: free, single-use replyToken, use within ~1 minute of event.
- push: quota_units = recipient_count * message_chunks. A 45-person
  group push of one message = 45 units; a 3-chunk briefing = 135.
  Over-cap pushes are blocked fail-closed before any API call.
Approval gate: Store.mark_sent enforces approved-or-direct-query.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
import uuid

from .core import GateError, Store

API_BASE = "https://api.line.me/v2/bot/message"
MAX_CHARS = 4500          # LINE limit 5000/message; leave headroom
MAX_MESSAGES = 5          # LINE limit per request
REPLY_SAFE_SECONDS = 50   # replyToken usable ~60s; stay inside


def split_text(text: str, limit: int = MAX_CHARS) -> list[str]:
    """Split on line boundaries into <=limit-char chunks (max 5)."""
    chunks, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if cur and len(cur) + 1 + len(line) > limit:
            chunks.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        chunks.append(cur)
    if len(chunks) > MAX_MESSAGES:
        chunks = chunks[:MAX_MESSAGES]
        chunks[-1] = chunks[-1][:limit - 20] + "\n（內容過長，已截斷）"
    return chunks or [""]


class LineApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"LINE API HTTP {status}: {message}")
        self.status = status
        self.message = message


def _env_token_transport(method: str, path: str, payload: dict,
                         retry_key: str | None = None):
    """POST to api.line.me with the Channel Access Token from env."""
    token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")
    if not token:
        raise LineApiError(0, "LINE_CHANNEL_ACCESS_TOKEN not set")

    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        API_BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json",
                 "User-Agent": "example-advisory/1.0"})
    if retry_key:
        req.add_header("X-Line-Retry-Key", retry_key)
    req.add_header("Authorization", f"Bearer {token}")

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            raise LineApiError(0, "redirect refused")

    opener = urllib.request.build_opener(NoRedirect())
    try:
        with opener.open(req, timeout=30) as resp:
            body = resp.read().decode("utf-8", "replace")
            return resp.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            message = json.loads(body).get("message", body)
        except Exception:
            message = body
        raise LineApiError(e.code, str(message)[:300]) from None


class LineSender:
    """transport(method, path, payload, retry_key) -> (status, dict);
    injectable for tests. Default = env-token transport to api.line.me."""

    def __init__(self, store: Store, transport=None):
        self.store = store
        self.transport = transport or _env_token_transport

    # ---------------------------------------------------------- planning
    def plan_channel(self, task: dict, now: float | None = None) -> str:
        now = time.time() if now is None else now
        event_at = task.get("event_at")
        window = min(self.store.config.reply_window_seconds,
                     REPLY_SAFE_SECONDS)
        if (task.get("reply_token") and event_at
                and 0 <= now - event_at <= window):
            return "reply"
        return "push"

    def _check_quota(self, units: int, now: float,
                     emergency: bool = False) -> dict:
        quota = self.store.send_quota_status(now)
        # Near the monthly cap, non-emergency push stops entirely;
        # only free replyToken replies go out (owner quota design).
        if quota["warn"] and not emergency:
            raise GateError(
                "push_quota_warn_stop",
                f"push used {quota['push_used']}/{quota['push_cap']} "
                f"(>=80%); non-emergency push stopped, reply only")
        if units > quota["push_remaining"]:
            raise GateError(
                "push_quota_exceeded",
                f"push needs {units} units, {quota['push_remaining']} "
                f"left this month; blocked fail-closed")
        return quota

    # ------------------------------------------------------------- sends
    def send_task_result(self, task_id: str, text: str,
                         recipient_count: int | None = None,
                         now: float | None = None,
                         reply_token_override: str | None = None,
                         event_at_override: float | None = None,
                         allow_push: bool = False,
                         emergency: bool = False,
                         flex: dict | None = None) -> dict:
        """Send a task's result to its group. Reply (free) when the
        replyToken is fresh, else push with quota accounting.
        reply_token_override: use a newer trigger's token (e.g. owner's
        /批准 message) to deliver an approved briefing for free."""
        now = time.time() if now is None else now
        task = self.store.get_task(task_id)
        if task is None:
            raise GateError("task_not_found", task_id)
        if task["decision"] != "approved" and task["needs_approval"]:
            raise GateError("not_approved",
                            "human approval required before sending")
        if recipient_count is None:
            recipient_count = self.store.config.group_member_count
        chunks = split_text(text)
        # Flex 卡片取代純文字牆；仍走 reply，不扣額度。
        messages = [flex] if flex else [
            {"type": "text", "text": c} for c in chunks]

        probe = dict(task)
        if reply_token_override:
            probe["reply_token"] = reply_token_override
            probe["event_at"] = event_at_override or now
        channel = self.plan_channel(probe, now)
        quota_units = 0
        if channel == "reply":
            payload = {"replyToken": probe["reply_token"],
                       "messages": messages,
                       "notificationDisabled": False}
            try:
                self.transport("POST", "/reply", payload, None)
            except LineApiError as e:
                if e.status != 400 or "reply" not in e.message.lower():
                    raise
                channel = "push"  # token expired/invalid: fall through
        if channel == "push":
            if not allow_push and not emergency:
                # Quota-saving default: never group-push a normal reply
                # (45 units/message). Answer stays on the blackboard.
                raise GateError(
                    "reply_expired_quota_saved",
                    "replyToken expired; group push skipped to save quota")
            quota_units = recipient_count * len(messages)
            self._check_quota(quota_units, now, emergency=emergency)
            retry_key = str(uuid.uuid5(uuid.NAMESPACE_URL,
                                       f"line-task-{task_id}"))
            self.transport("POST", "/push",
                           {"to": task["group_id"], "messages": messages},
                           retry_key)
        updated = self.store.mark_sent(task_id, actor="line_sender")
        ledger = self.store.record_send(
            task_id, channel, recipient_count, quota_units,
            dry_run=False, now=now)
        return {"task_id": task_id, "group_id": task["group_id"],
                "dry_run": False, "status": updated["status"],
                "channel": channel, "chunks": len(messages),
                "recipient_count": recipient_count,
                "quota_units": quota_units,
                "quota_after": self.store.send_quota_status(now),
                "send_id": ledger["send_id"]}

    def send_dm(self, task_id: str, user_id: str, text: str,
                now: float | None = None,
                emergency: bool = False) -> dict:
        """Push a private message (approval preview to owner). 1 recipient
        per chunk; recorded in the same quota ledger."""
        now = time.time() if now is None else now
        chunks = split_text(text)
        units = len(chunks)
        self._check_quota(units, now, emergency=emergency)
        retry_key = str(uuid.uuid5(uuid.NAMESPACE_URL,
                                   f"line-dm-{task_id}-{int(now // 3600)}"))
        self.transport("POST", "/push",
                       {"to": user_id,
                        "messages": [{"type": "text", "text": c}
                                     for c in chunks]},
                       retry_key)
        ledger = self.store.record_send(task_id, "push", 1, units,
                                        dry_run=False, now=now)
        return {"channel": "push_dm", "quota_units": units,
                "send_id": ledger["send_id"],
                "quota_after": self.store.send_quota_status(now)}

    def reply_short(self, task: dict, text: str,
                    now: float | None = None) -> dict | None:
        """Free short reply on a task's fresh replyToken (ack messages).
        Returns None when the token is stale -- never push an ack."""
        now = time.time() if now is None else now
        if self.plan_channel(task, now) != "reply":
            return None
        self.transport("POST", "/reply",
                       {"replyToken": task["reply_token"],
                        "messages": [{"type": "text",
                                      "text": text[:MAX_CHARS]}]}, None)
        self.store.record_send(task["id"], "reply", 1, 0,
                               dry_run=False, now=now)
        return {"channel": "reply", "quota_units": 0}
