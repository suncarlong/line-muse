"""Real sender + responder: reply-first quota design (owner 2026-12-12)."""
import json
import os
import sys
import time
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from backend.core import Config, GateError, Store
from backend.line_sender import LineSender, split_text
from backend.responder import BriefingCache, Responder

GROUP = "Cgroup"
OWNER = "Uowner1"
MEMBER = "Umember"


def make_store(**kw):
    cfg = Config(allowed_group_ids={GROUP}, allowed_user_ids={OWNER},
                 approver_user_ids={OWNER}, group_member_count=45, **kw)
    return Store(":memory:", cfg)


def event(eid, text, user=OWNER, token="tok", age_s=0):
    return {"type": "message", "webhookEventId": eid,
            "timestamp": int((time.time() - age_s) * 1000),
            "replyToken": token,
            "source": {"type": "group", "groupId": GROUP, "userId": user},
            "message": {"type": "text", "id": eid, "text": text}}


class FakeTransport:
    def __init__(self, fail_reply=False):
        self.calls = []
        self.fail_reply = fail_reply

    def __call__(self, method, path, payload, retry_key=None):
        self.calls.append((path, payload, retry_key))
        if path == "/reply" and self.fail_reply:
            from backend.line_sender import LineApiError
            raise LineApiError(400, "Invalid reply token")
        return 200, {}


class FakeCache(BriefingCache):
    def __init__(self):
        self._data = {
            "built_at": time.time(), "date": "2026-12-12",
            "summary": {"text": "事件摘要測試", "instruments": ["TXF"],
                        "severity": "high", "reasons": ["測試"]},
            "sections": {
                "major_news": [{"text": "重大新聞一", "source": "CNBC",
                                "timestamp": datetime.now(timezone.utc).isoformat(),
                                "tags": [], "highlight": "重點"}],
                "index_trend": [{"text": "加權指數收 100", "source": "TWSE",
                                 "timestamp": datetime.now(timezone.utc).isoformat(),
                                 "tags": [], "highlight": ""}],
                "tw_industry": [], "us_industry": [], "cross_market": [],
            },
            "url": "https://your-relay.example.workers.dev/briefing",
            "filter_note": "", "errors": [],
        }

    def get(self, force=False):
        return self._data

    def refresh_async(self):
        pass


def make_responder(store, transport=None):
    transport = transport or FakeTransport()
    sender = LineSender(store, transport=transport)
    return Responder(store, sender=sender, cache=FakeCache()), transport


class TestSenderQuota(unittest.TestCase):
    def test_split_text(self):
        chunks = split_text("\n".join(["x" * 100] * 200))
        self.assertLessEqual(len(chunks), 5)
        self.assertTrue(all(len(c) <= 4500 for c in chunks))

    def test_reply_free_and_format(self):
        store = make_store()
        store.ingest_event(event("e1", "/幫助"))
        task = store.claim_task("r")
        transport = FakeTransport()
        out = LineSender(store, transport=transport).send_task_result(
            task["id"], "指令清單")
        self.assertEqual(out["channel"], "reply")
        self.assertEqual(out["quota_units"], 0)
        path, payload, _ = transport.calls[0]
        self.assertEqual(path, "/reply")
        self.assertEqual(payload["replyToken"], "tok")
        self.assertEqual(payload["messages"][0]["type"], "text")
        self.assertEqual(store.get_task(task["id"])["status"], "sent")

    def test_expired_reply_no_group_push_by_default(self):
        store = make_store()
        store.ingest_event(event("e2", "/幫助", age_s=300))
        task = store.claim_task("r")
        transport = FakeTransport()
        with self.assertRaises(GateError) as cm:
            LineSender(store, transport=transport).send_task_result(
                task["id"], "x")
        self.assertEqual(cm.exception.code, "reply_expired_quota_saved")
        self.assertEqual(transport.calls, [])  # nothing pushed, quota saved

    def test_emergency_push_counts_45_per_chunk(self):
        store = make_store()
        store.ingest_event(event("e3", "/幫助", age_s=300))
        task = store.claim_task("r")
        transport = FakeTransport()
        out = LineSender(store, transport=transport).send_task_result(
            task["id"], "緊急警示", emergency=True)
        self.assertEqual(out["channel"], "push")
        self.assertEqual(out["quota_units"], 45)
        self.assertEqual(transport.calls[0][1]["to"], GROUP)
        self.assertIsNotNone(transport.calls[0][2])  # retry key

    def test_warn_stop_blocks_non_emergency_push(self):
        store = make_store(push_quota_monthly=50)
        store.record_send("seed", "push", 45, 45, dry_run=False)
        with self.assertRaises(GateError) as cm:
            LineSender(store, transport=FakeTransport()).send_dm(
                "t", OWNER, "預覽")
        self.assertEqual(cm.exception.code, "push_quota_warn_stop")


class TestResponderFlow(unittest.TestCase):
    def test_help_direct_reply(self):
        store = make_store()
        store.ingest_event(event("h1", "/幫助"))
        responder, transport = make_responder(store)
        out = responder.step()
        self.assertEqual(out["action"], "sent")
        self.assertEqual(out["channel"], "reply")
        message = transport.calls[0][1]["messages"][0]
        self.assertEqual(message["type"], "flex")
        self.assertIn("簡報", json.dumps(message, ensure_ascii=False))

    def test_sun_briefing_auto_approved_summary_link_reply(self):
        store = make_store()
        store.ingest_event(event("b1", "/簡報"))
        responder, transport = make_responder(store)
        out = responder.step()
        self.assertEqual(out["action"], "sent")
        self.assertEqual(out["quota_units"], 0)
        message = transport.calls[0][1]["messages"][0]
        self.assertEqual(message["type"], "flex")
        payload = json.dumps(message, ensure_ascii=False)
        self.assertIn("https://your-relay.example.workers.dev/briefing", payload)
        self.assertIn("主席收斂結論", payload)  # 收斂卡片
        task = store.list_tasks(["sent"])[0]
        self.assertEqual(task["decision"], "approved")
        self.assertEqual(task["decision_by"], OWNER)

    def test_same_command_twice_different_events_both_reply(self):
        # Dedupe is by webhookEventId only: repeating /簡報 minutes
        # later (different event) must reply again, never cancel.
        store = make_store()
        store.ingest_event(event("b2", "/簡報", token="<redacted>"))
        store.ingest_event(event("b3", "/簡報", token="<redacted>"))
        responder, transport = make_responder(store)
        first = responder.step()
        second = responder.step()
        self.assertEqual(first["action"], "sent")
        self.assertEqual(second["action"], "sent")
        self.assertEqual(len(transport.calls), 2)

    def test_same_event_redelivery_replies_once(self):
        store = make_store()
        e = event("b4", "/簡報")
        self.assertEqual(store.ingest_event(e)["disposition"], "queued")
        self.assertEqual(store.ingest_event(dict(e))["disposition"],
                         "duplicate")
        responder, transport = make_responder(store)
        self.assertEqual(responder.step()["action"], "sent")
        self.assertIsNone(responder.step())
        self.assertEqual(len(transport.calls), 1)

    def test_member_query_allowed_briefing_needs_approval(self):
        store = make_store()
        # member query command: allowed, direct reply
        out = store.ingest_event(event("m1", "/指數", user=MEMBER))
        self.assertEqual(out["disposition"], "queued")
        responder, transport = make_responder(store)
        result = responder.step()
        self.assertEqual(result["action"], "sent")
        # member briefing: task created but held for owner approval + DM
        out = store.ingest_event(event("m2", "/簡報", user=MEMBER))
        self.assertEqual(out["disposition"], "queued")
        result = responder.step()
        self.assertEqual(result["action"], "awaiting_approval")
        dm_calls = [c for c in transport.calls if c[0] == "/push"]
        self.assertEqual(len(dm_calls), 1)
        self.assertEqual(dm_calls[0][1]["to"], OWNER)  # DM owner, 1 unit
        self.assertEqual(store.send_quota_status()["push_used"], 1)
        # owner approves in group: briefing out on /批准 replyToken, free
        store.ingest_event(event("m3", "/批准", user=OWNER, token="tok2"))
        result = responder.step()
        self.assertEqual(result["action"], "approved_and_sent")
        self.assertEqual(result["quota_units"], 0)
        reply = transport.calls[-1]
        self.assertEqual(reply[0], "/reply")
        self.assertEqual(reply[1]["replyToken"], "tok2")

    def test_member_general_discussion_not_stored(self):
        store = make_store()
        out = store.ingest_event(event("m4", "今天天氣不錯", user=MEMBER))
        self.assertEqual(out["disposition"], "rejected")
        self.assertEqual(store.stats()["context_messages"], 0)

    def test_member_cannot_approve(self):
        store = make_store()
        store.ingest_event(event("m5", "/批准", user=MEMBER))
        responder, transport = make_responder(store)
        out = responder.step()
        self.assertEqual(out["action"], "sent")
        self.assertIn("只有擁有者",
                      transport.calls[0][1]["messages"][0]["text"])


if __name__ == "__main__":
    unittest.main()
