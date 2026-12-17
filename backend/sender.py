"""Outbound sender interface. Dry-run only: nothing reaches LINE.

Two reserved paths (LINE-接入方案.md 額度設計, pending owner's approval):
- reply: free (0 quota units) but replyToken is single-use and must be
  used within reply_window_seconds (default 60) of the webhook event.
  Investment analysis + approval usually exceeds that, so formal
  feedback defaults to push; reply suits fast low-risk responses.
- push: quota counts per recipient (5-person group = 5 units per
  message). Monthly cap + warn threshold live in core.Config; the
  ledger is core.send_log. Over-cap pushes are blocked fail-closed.

Production sender (future, needs owner's approval + Channel Access
Token via a secret manager, VM-side only) would call LINE reply/push
APIs directly from the VM. It must only send tasks whose
decision == 'approved' (enforced by Store.mark_sent) -- the reply
path does not bypass the approval gate in this skeleton.
"""
from __future__ import annotations

import time

from .core import GateError, Store


class DryRunSender:
    def __init__(self, store: Store):
        self.store = store
        self.sent: list[dict] = []

    def plan_channel(self, task: dict, now: float | None = None) -> str:
        """reply if a fresh single-use replyToken exists, else push."""
        now = time.time() if now is None else now
        event_at = task.get("event_at")
        if (task.get("reply_token") and event_at
                and 0 <= now - event_at <= self.store.config.reply_window_seconds):
            return "reply"
        return "push"

    def send_task_result(self, task_id: str, text: str,
                         recipient_count: int = 1,
                         now: float | None = None) -> dict:
        now = time.time() if now is None else now
        task = self.store.get_task(task_id)
        if task is None:
            raise GateError("task_not_found", task_id)
        if recipient_count < 1:
            raise GateError("bad_recipient_count", str(recipient_count))
        channel = self.plan_channel(task, now)
        quota_units = 0 if channel == "reply" else recipient_count
        quota = self.store.send_quota_status(now)
        if channel == "push" and quota_units > quota["push_remaining"]:
            # Fail-closed: never silently overspend the monthly quota.
            raise GateError(
                "push_quota_exceeded",
                f"push needs {quota_units} units, "
                f"{quota['push_remaining']} left this month; blocked")
        # mark_sent enforces the human-approval gate (fail-closed).
        updated = self.store.mark_sent(task_id, actor="dry_run_sender")
        ledger = self.store.record_send(
            task_id, channel, recipient_count, quota_units,
            dry_run=True, now=now)
        record = {
            "task_id": task_id,
            "group_id": task["group_id"],
            "text": text,
            "dry_run": True,
            "status": updated["status"],
            "channel": channel,
            "recipient_count": recipient_count,
            "quota_units": quota_units,
            "quota_after": self.store.send_quota_status(now),
            "send_id": ledger["send_id"],
        }
        self.sent.append(record)
        return record
