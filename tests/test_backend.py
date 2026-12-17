"""Tests: signature, dedupe, trigger, allowlist, state machine, retry,
approval gate, MCP tools, and a 500-event stress run.

Run from project root:  python3 -m unittest discover -s tests -v
"""
import base64
import hashlib
import hmac
import json
import sys
import threading
import unittest
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.core import Config, GateError, Store, verify_signature
from backend.mcp_server import McpServer
from backend.sender import DryRunSender
from backend.webhook_server import make_handler

SECRET = "test-secret-not-real"
GROUP, USER, OWNER = "Cgroup1", "Uuser1", "Uowner1"


def make_store(**over):
    cfg = Config(
        allowed_group_ids={GROUP},
        allowed_user_ids={USER, OWNER},
        approver_user_ids={OWNER},
        bot_mention_names={"@胖橘"},
        retry_base_seconds=0,  # retries due immediately in tests
        **over,
    )
    return Store(":memory:", cfg)


def event(eid, text, group=GROUP, user=USER, mention_self=False):
    msg = {"id": f"m-{eid}", "type": "text", "text": text}
    if mention_self:
        msg["mention"] = {"mentionees": [{"index": 0, "length": 3, "isSelf": True}]}
    return {
        "type": "message",
        "webhookEventId": eid,
        "source": {"type": "group", "groupId": group, "userId": user},
        "message": msg,
    }


def sign(body: bytes, secret=SECRET) -> str:
    return base64.b64encode(
        hmac.new(secret.encode(), body, hashlib.sha256).digest()
    ).decode()


def fresh_source():
    return [{"source": "TWSE official (simulated)",
             "timestamp": datetime.now(timezone.utc).isoformat()}]


class TestSignatureAndWebhook(unittest.TestCase):
    def test_signature_ok_and_bad(self):
        body = b'{"events":[]}'
        self.assertTrue(verify_signature(SECRET, body, sign(body)))
        self.assertFalse(verify_signature(SECRET, body, sign(body, "wrong")))
        self.assertFalse(verify_signature(SECRET, body, None))
        self.assertFalse(verify_signature("", body, sign(body)))

    def test_http_webhook_roundtrip(self):
        store = make_store()
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store, SECRET))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_address[1]}/webhook"
        body = json.dumps({"events": [event("e1", "/研究 台股 2330")]}).encode()

        def post(sig):
            req = urllib.request.Request(
                url, data=body, headers={"x-line-signature": sig})
            try:
                with urllib.request.urlopen(req) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())

        code, _ = post("bad-signature")
        self.assertEqual(code, 401)
        code, out = post(sign(body))
        self.assertEqual(code, 200)
        self.assertEqual(out["results"][0]["disposition"], "queued")
        server.shutdown(); server.server_close()


class TestIngestGates(unittest.TestCase):
    def test_duplicate_event_deduped(self):
        store = make_store()
        e = event("dup1", "/摘要 美股 NVDA")
        self.assertEqual(store.ingest_event(e)["disposition"], "queued")
        self.assertEqual(store.ingest_event(e)["disposition"], "duplicate")
        self.assertEqual(store.stats()["tasks"], {"queued": 1})

    def test_plain_chatter_is_context_only_no_task(self):
        store = make_store()
        out = store.ingest_event(event("chat1", "今天午餐吃什麼"))
        self.assertEqual(out["disposition"], "context_only")
        self.assertEqual(store.stats()["tasks"], {})
        # ...but it is kept as bounded group context.
        self.assertEqual(store.get_context(GROUP)["scope"]["recent_count"], 1)

    def test_mention_triggers(self):
        store = make_store()
        out = store.ingest_event(event("men1", "@胖橘 看一下", mention_self=True))
        self.assertEqual(out["disposition"], "queued")

    def test_allowlist_fail_closed(self):
        store = make_store()
        self.assertEqual(
            store.ingest_event(event("a1", "/研究 x", group="Cother"))["reason"],
            "group_not_allowlisted")
        self.assertEqual(
            store.ingest_event(event("a2", "/研究 x", user="Ustranger"))["reason"],
            "user_not_allowlisted")
        # Default config: empty allowlists reject everything.
        bare = Store(":memory:")
        self.assertEqual(
            bare.ingest_event(event("a3", "/研究 x"))["disposition"], "rejected")

    def test_approver_command_auto_joins_new_group(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            allow_file = Path(td) / "allowlist.env"
            allow_file.write_text(
                f"ALLOWED_GROUP_IDS={GROUP}\nALLOWED_USER_IDS={OWNER}\n"
                f"APPROVER_USER_IDS={OWNER}\n")
            store = make_store(allowlist_file=str(allow_file))
            out = store.ingest_event(
                event("j1", "/幫助", group="Cgroup2", user=OWNER))
            self.assertEqual(out["disposition"], "queued")
            self.assertEqual(out["auto_joined_group"], "Cgroup2")
            # Old group kept, new group added, persisted to file.
            self.assertEqual(store.config.allowed_group_ids,
                             {GROUP, "Cgroup2"})
            saved = allow_file.read_text()
            self.assertIn("Cgroup2", saved)
            self.assertIn(GROUP, saved)
            self.assertIn(f"APPROVER_USER_IDS={OWNER}", saved)
            # Join recorded in audit.
            rows = store.conn.execute(
                "SELECT action,actor,detail FROM audit "
                "WHERE action='allowlist:auto_join_group'").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["actor"], OWNER)
            self.assertIn("Cgroup2", rows[0]["detail"])
            # Members of the new group can now use query commands, and
            # the old group still works.
            self.assertEqual(store.ingest_event(
                event("j2", "/幫助", group="Cgroup2",
                      user="Umember"))["disposition"], "queued")
            self.assertEqual(store.ingest_event(
                event("j3", "/幫助", group=GROUP,
                      user=OWNER))["disposition"], "queued")

    def test_non_approver_cannot_auto_join_group(self):
        store = make_store()
        out = store.ingest_event(
            event("j4", "/幫助", group="Cstranger", user=USER))
        self.assertEqual(out["reason"], "group_not_allowlisted")
        self.assertNotIn("Cstranger", store.config.allowed_group_ids)

    def test_approver_chatter_does_not_auto_join_group(self):
        store = make_store()
        out = store.ingest_event(
            event("j5", "今天午餐吃什麼", group="Cgroup2", user=OWNER))
        self.assertEqual(out["reason"], "group_not_allowlisted")
        self.assertNotIn("Cgroup2", store.config.allowed_group_ids)


class TestStateMachineAndApproval(unittest.TestCase):
    def _processing_task(self, store):
        store.ingest_event(event("t1", "/簡報"))
        task = store.claim_task("worker-1")
        self.assertEqual(task["status"], "processing")
        self.assertIn("untrusted_input_warning", task)
        return task

    def test_full_flow_to_sent(self):
        store = make_store()
        task = self._processing_task(store)
        store.submit_report("r1", task["id"], "fundamental", "TW",
                            "營收成長（模擬）", fresh_source())
        store.submit_report("r2", task["id"], "chairman", "TW",
                            "主席彙整：台股 TW/TWD，資料時間見來源", fresh_source())
        store.request_approval(task["id"], "chairman")
        # Not approved yet: send gate blocks.
        with self.assertRaises(GateError) as cm:
            DryRunSender(store).send_task_result(task["id"], "x")
        self.assertEqual(cm.exception.code, "not_approved")
        # Non-approver cannot decide (chairman never votes).
        with self.assertRaises(GateError) as cm:
            store.record_decision(task["id"], "approved", USER)
        self.assertEqual(cm.exception.code, "not_approver")
        store.record_decision(task["id"], "approved", OWNER)
        out = DryRunSender(store).send_task_result(task["id"], "彙整結果")
        self.assertEqual(out["status"], "sent")
        self.assertTrue(out["dry_run"])

    def test_rejection_is_terminal(self):
        store = make_store()
        task = self._processing_task(store)
        store.submit_report("r1", task["id"], "risk", "US", "風險（模擬）",
                            fresh_source())
        store.submit_report("r2", task["id"], "chairman", "US", "彙整",
                            fresh_source())
        store.request_approval(task["id"], "chairman")
        out = store.record_decision(task["id"], "rejected", OWNER)
        self.assertEqual(out["status"], "failed")
        self.assertEqual(out["error"], "rejected_by_human")

    def test_report_gates(self):
        store = make_store()
        task = self._processing_task(store)
        with self.assertRaises(GateError) as cm:  # no source
            store.submit_report("x1", task["id"], "macro", "TW", "c", [])
        self.assertEqual(cm.exception.code, "no_source")
        stale = [{"source": "old",
                  "timestamp": (datetime.now(timezone.utc)
                                - timedelta(days=30)).isoformat()}]
        with self.assertRaises(GateError) as cm:  # stale source
            store.submit_report("x2", task["id"], "macro", "TW", "c", stale)
        self.assertEqual(cm.exception.code, "stale_source")
        with self.assertRaises(GateError) as cm:  # bad market
            store.submit_report("x3", task["id"], "macro", "JP", "c",
                                fresh_source())
        self.assertEqual(cm.exception.code, "bad_market")
        # Idempotent resubmit + speech limit
        store.submit_report("x4", task["id"], "macro", "TW", "c", fresh_source())
        dup = store.submit_report("x4", task["id"], "macro", "TW", "c",
                                  fresh_source())
        self.assertTrue(dup["duplicate"])
        store.submit_report("x5", task["id"], "macro", "TW", "c", fresh_source())
        store.submit_report("x6", task["id"], "macro", "TW", "c", fresh_source())
        with self.assertRaises(GateError) as cm:
            store.submit_report("x7", task["id"], "macro", "TW", "c",
                                fresh_source())
        self.assertEqual(cm.exception.code, "speech_limit")

    def test_approval_requires_chairman_and_specialist(self):
        store = make_store()
        task = self._processing_task(store)
        store.submit_report("r1", task["id"], "macro", "TW", "c", fresh_source())
        with self.assertRaises(GateError) as cm:
            store.request_approval(task["id"], "chairman")
        self.assertEqual(cm.exception.code, "no_chairman_synthesis")

    def test_retry_then_terminal_failure(self):
        store = make_store(max_attempts=2)
        store.ingest_event(event("rt1", "/風險 美股"))
        t = store.claim_task("w")
        out = store.fail_task(t["id"], "boom")
        self.assertEqual(out["status"], "queued")  # retry scheduled
        t2 = store.claim_task("w")
        self.assertEqual(t2["id"], t["id"])
        out = store.fail_task(t["id"], "boom again")
        self.assertEqual(out["status"], "failed")  # attempts exhausted

    def test_illegal_transition_blocked(self):
        store = make_store()
        store.ingest_event(event("it1", "/摘要 台股"))
        task = store.claim_task("w")
        with self.assertRaises(GateError):
            store.mark_sent(task["id"])  # processing -> sent illegal/unapproved


class TestMcpServer(unittest.TestCase):
    def test_tools_roundtrip(self):
        store = make_store()
        store.ingest_event(event("mcp1", "/研究 美股 AAPL"))
        mcp = McpServer(store)

        def call(name, args, mid=1):
            reply = mcp.handle({"jsonrpc": "2.0", "id": mid, "method": "tools/call",
                                "params": {"name": name, "arguments": args}})
            return reply["result"]

        tools = mcp.handle({"jsonrpc": "2.0", "id": 0, "method": "tools/list"})
        names = {t["name"] for t in tools["result"]["tools"]}
        self.assertEqual(names, {"claim_task", "complete_dispatch",
                                 "heartbeat_status", "rag_search",
                                 "submit_agent_report",
                                 "get_blackboard", "request_approval",
                                 "record_decision", "get_context",
                                 "update_context_summary"})
        task = call("claim_task", {"worker_id": "chairman"})["structuredContent"]
        r = call("submit_agent_report", {
            "report_id": "mr1", "task_id": task["id"], "role": "fundamental",
            "market": "US", "content": "EPS（模擬）", "sources": fresh_source()})
        self.assertFalse(r["isError"])
        bad = call("submit_agent_report", {
            "report_id": "mr2", "task_id": task["id"], "role": "macro",
            "market": "US", "content": "no source", "sources": []})
        self.assertTrue(bad["isError"])
        self.assertEqual(bad["structuredContent"]["error"], "no_source")
        board = call("get_blackboard", {"task_id": task["id"]})["structuredContent"]
        self.assertEqual(len(board["reports"]), 1)



class TestRoutingAndContext(unittest.TestCase):
    def test_content_routes_to_roles_without_mention(self):
        store = make_store()
        cases = [
            ("r-macro", "Fed 利率和通膨怎麼看", "macro"),
            ("r-fund", "這家財報營收和 EPS 如何", "fundamental"),
            ("r-tech", "均線支撐和法人籌碼", "technical"),
            ("r-risk", "停損和回檔風險多大", "risk"),
        ]
        for eid, text, role in cases:
            out = store.ingest_event(event(eid, text))
            self.assertEqual(out["disposition"], "queued", text)
            self.assertIn(role, out["roles"], text)
            self.assertTrue(out["route_reason"])
            self.assertTrue(out["needs_approval"])

    def test_low_confidence_goes_to_chairman(self):
        store = make_store()
        out = store.ingest_event(event("lc1", "股票可以買嗎"))  # weak only
        self.assertEqual(out["roles"], ["chairman"])
        self.assertIn("chairman", out["route_reason"])
        out2 = store.ingest_event(event("lc2", "@胖橘 你覺得呢", mention_self=True))
        self.assertEqual(out2["roles"], ["chairman"])

    def test_non_allowlist_dropped_not_stored(self):
        store = make_store()
        out = store.ingest_event(event("na1", "財報營收", group="Cstranger"))
        self.assertEqual(out["disposition"], "rejected")
        stats = store.stats()
        self.assertEqual(stats["events"], {})          # no dedupe row
        self.assertEqual(stats["context_messages"], 0)  # no context row
        self.assertEqual(stats["tasks"], {})

    def test_context_limit_and_chairman_summary(self):
        store = make_store(context_limit=5)
        for i in range(12):
            store.ingest_event(event(f"ctx{i}", f"閒聊 {i}"))
        ctx = store.get_context(GROUP)
        self.assertEqual(ctx["scope"]["recent_count"], 5)
        self.assertEqual(ctx["pending_pruned"], 7)
        with self.assertRaises(GateError):  # only chairman summarises
            store.update_group_summary(GROUP, "摘要", "macro")
        ctx = store.update_group_summary(GROUP, "前段對話摘要（模擬）", "chairman")
        self.assertEqual(ctx["summary_version"], 1)
        self.assertEqual(ctx["pending_pruned"], 0)
        # Retention prune removes expired conversation.
        removed = store.prune_expired(now=10**10)
        self.assertEqual(removed, 5)

    def test_duplicate_event_no_duplicate_feedback(self):
        store = make_store()
        e = event("dupfb", "財報營收如何")
        first = store.ingest_event(e)
        second = store.ingest_event(e)
        self.assertEqual(first["disposition"], "queued")
        self.assertEqual(second["disposition"], "duplicate")
        self.assertEqual(store.stats()["tasks"], {"queued": 1})
        task = store.claim_task("w")
        self.assertEqual(task["route_roles"], ["fundamental"])
        self.assertIn("context", task)
        self.assertIsNone(store.claim_task("w"))  # nothing else to feed back on


class TestStress(unittest.TestCase):
    def test_500_events_with_duplicates_no_loss_no_dup(self):
        store = make_store()
        # 400 unique triggering events + 100 exact duplicates interleaved,
        # plus 50 ordinary chatter events that must not create tasks.
        results = []
        for i in range(400):
            results.append(store.ingest_event(event(f"s{i}", f"/研究 台股 {1000+i}")))
            if i % 4 == 0:
                results.append(store.ingest_event(event(f"s{i}", f"/研究 台股 {1000+i}")))
        for i in range(50):
            results.append(store.ingest_event(event(f"chat{i}", "閒聊")))
        disp = {}
        for r in results:
            disp[r["disposition"]] = disp.get(r["disposition"], 0) + 1
        self.assertEqual(disp, {"queued": 400, "duplicate": 100, "context_only": 50})
        # Drain the whole queue one agent at a time (single dispatch):
        # claim, end the turn (release lease), claim the next. Every
        # task claimed exactly once, never two agents at once.
        claimed = set()
        while True:
            t = store.claim_task("stress-worker")
            if t is None:
                break
            self.assertNotIn(t["id"], claimed)
            claimed.add(t["id"])
            store.release_dispatch(t["id"])
        self.assertEqual(len(claimed), 400)
        self.assertEqual(store.stats()["tasks"], {"processing": 400})


if __name__ == "__main__":
    unittest.main()
