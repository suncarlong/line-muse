"""Tests: open heartbeat, single dispatch lease, role switching,
layered RAG with isolation, relay poll (cursor+ack), sender quota.

Run from project root:  python3 -m unittest discover -s tests -v
"""
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.core import Config, GateError, Store
from backend.heartbeat import run_heartbeat
from backend.mcp_server import McpServer
from backend.relay import HttpRelayClient, StubRelayClient
from backend.sender import DryRunSender

GROUP, USER, OWNER = "Cgroup1", "Uuser1", "Uowner1"


def event(eid, text, reply_token=None, ts_ms=None):
    e = {
        "type": "message",
        "webhookEventId": eid,
        "source": {"type": "group", "groupId": GROUP, "userId": USER},
        "message": {"id": f"m-{eid}", "type": "text", "text": text},
    }
    if reply_token:
        e["replyToken"] = reply_token
    if ts_ms:
        e["timestamp"] = ts_ms
    return e


def fresh_source():
    return [{"source": "TWSE official (simulated)",
             "timestamp": datetime.now(timezone.utc).isoformat()}]


class HeartbeatRagBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        # Private memory fixtures with unique terms per role.
        for role, text in {
            "macro": "總經私有筆記：紫色獨角獸利率模型，Fed 路徑判斷。",
            "fundamental": "基本面私有筆記：綠色海龜財報模型，營收拆解。",
            "chairman": "主席私有筆記：彙整格式與分歧呈現方式。",
        }.items():
            d = base / "agents" / "memory" / role
            d.mkdir(parents=True)
            (d / "MEMORY.md").write_text(text, encoding="utf-8")
        (base / "knowledge").mkdir()
        (base / "knowledge" / "投資原則.md").write_text(
            "投資原則：單一標的曝險上限，停損紀律，台股美股分開計算幣別。",
            encoding="utf-8")
        (base / "knowledge" / "README.md").write_text(
            "紫色獨角獸說明檔不應被索引", encoding="utf-8")
        self.base = base

    def tearDown(self):
        self.tmp.cleanup()

    def make_store(self, **over):
        cfg = Config(
            allowed_group_ids={GROUP},
            allowed_user_ids={USER, OWNER},
            approver_user_ids={OWNER},
            bot_mention_names={"@胖橘"},
            retry_base_seconds=0,
            base_dir=str(self.base),
            **over,
        )
        return Store(":memory:", cfg)


class TestOpenHeartbeat(HeartbeatRagBase):
    def test_idle_tick_is_noop_with_backoff(self):
        store = self.make_store()
        t1 = store.heartbeat_tick()
        self.assertEqual(t1["reason"], "idle")
        self.assertEqual(t1["status"], "idle")
        self.assertFalse(t1["dispatched"])
        self.assertEqual(t1["queue_depth"], 0)
        self.assertEqual(store.stats()["tasks"], {})  # no task created
        self.assertEqual(t1["next_interval_seconds"], 5.0)
        t2 = store.heartbeat_tick()
        self.assertEqual(t2["next_interval_seconds"], 10.0)  # idle backoff
        self.assertEqual(t2["consecutive_idle"], 2)
        status = store.heartbeat_status()
        self.assertEqual(status["tick_count"], 2)
        self.assertIsNotNone(status["last_tick_at"])
        # Chatter alone does not wake an agent (context only).
        store.ingest_event(event("chat", "今天午餐吃什麼"))
        t3 = store.heartbeat_tick()
        self.assertEqual(t3["reason"], "idle")
        self.assertEqual(store.stats()["tasks"], {})

    def test_tick_dispatches_one_then_busy(self):
        store = self.make_store()
        store.ingest_event(event("h1", "Fed 利率通膨怎麼看"))
        store.ingest_event(event("h2", "財報營收 EPS 如何"))
        t1 = store.heartbeat_tick()
        self.assertTrue(t1["dispatched"])
        self.assertEqual(t1["status"], "busy")
        self.assertEqual(t1["task"]["dispatched_role"], "macro")
        self.assertEqual(t1["queue_depth"], 1)
        # Second tick while agent running: no second dispatch.
        t2 = store.heartbeat_tick()
        self.assertFalse(t2["dispatched"])
        self.assertEqual(t2["reason"], "agent_busy")
        self.assertEqual(t2["current_dispatch"]["role"], "macro")
        # Direct claim is locked too (single dispatch everywhere).
        self.assertIsNone(store.claim_task("other-worker"))
        self.assertEqual(store.stats()["tasks"],
                         {"processing": 1, "queued": 1})

    def test_complete_dispatch_releases_for_next_role(self):
        store = self.make_store()
        store.ingest_event(event("c1", "Fed 利率通膨怎麼看"))
        tick = store.heartbeat_tick()
        task = tick["task"]
        store.submit_report("cr1", task["id"], "macro", "US",
                            "總經分析（模擬）", fresh_source())
        out = store.complete_dispatch(task["id"], task["dispatch_id"])
        # Specialist done -> requeued for chairman synthesis turn.
        self.assertEqual(out["status"], "queued")
        self.assertEqual(out["next_role"], "chairman")
        tick2 = store.heartbeat_tick()
        self.assertEqual(tick2["task"]["dispatched_role"], "chairman")
        self.assertEqual(tick2["task"]["id"], task["id"])
        history = store.dispatch_history(task["id"])
        self.assertEqual([h["role"] for h in history], ["macro", "chairman"])
        self.assertEqual(history[0]["outcome"], "completed")
        self.assertIsNotNone(history[0]["finished_at"])

    def test_lease_expiry_reclaims_and_redispatches(self):
        store = self.make_store(lease_seconds=60)
        store.ingest_event(event("lx1", "停損回檔風險多大"))
        now = time.time()
        t1 = store.heartbeat_tick(now=now)
        self.assertEqual(t1["task"]["dispatched_role"], "risk")
        # Agent dies silently; after lease expiry the task is reclaimed
        # and redispatched instead of being lost.
        t2 = store.heartbeat_tick(now=now + 61)
        self.assertEqual(len(t2["reclaimed"]), 1)
        self.assertEqual(t2["reclaimed"][0]["outcome"], "queued")
        self.assertTrue(t2["dispatched"])
        self.assertEqual(t2["task"]["id"], t1["task"]["id"])
        history = store.dispatch_history(t1["task"]["id"])
        self.assertEqual(history[0]["outcome"], "lease_expired")

    def test_role_switching_by_discussion_content(self):
        store = self.make_store()
        store.ingest_event(event("s1", "Fed 升息利率與匯率"))
        store.ingest_event(event("s2", "這家公司財報毛利與 EPS"))
        seen_roles = []
        for _ in range(4):  # macro -> chairman -> fundamental -> chairman
            tick = store.heartbeat_tick()
            self.assertTrue(tick["dispatched"])
            task = tick["task"]
            seen_roles.append(task["dispatched_role"])
            store.submit_report(f"sr-{len(seen_roles)}", task["id"],
                                task["dispatched_role"], "TW",
                                "報告（模擬）", fresh_source())
            store.complete_dispatch(task["id"], task["dispatch_id"])
        self.assertEqual(seen_roles,
                         ["macro", "chairman", "fundamental", "chairman"])

    def test_fifo_order(self):
        store = self.make_store()
        ids = []
        for i in range(3):
            out = store.ingest_event(event(f"fifo{i}", "/摘要 台股"))
            ids.append(out["task_id"])
        claimed = []
        for _ in range(3):
            tick = store.heartbeat_tick()
            claimed.append(tick["task"]["id"])
            store.release_dispatch(tick["task"]["id"])
        self.assertEqual(claimed, ids)

    def test_heartbeat_loop_runner(self):
        store = self.make_store()
        sleeps = []
        results = run_heartbeat(store, sleep_fn=sleeps.append, max_ticks=3)
        self.assertEqual(len(results), 3)
        self.assertEqual(sleeps, [5.0, 10.0])  # idle backoff between ticks

    def test_heartbeat_stress_serial_no_loss_no_dup(self):
        store = self.make_store()
        for i in range(60):
            store.ingest_event(event(f"hs{i}", f"/摘要 台股 {i}"))
            store.ingest_event(event(f"hs{i}", f"/摘要 台股 {i}"))  # dup
        done = set()
        ticks = 0
        while len(done) < 60 and ticks < 500:
            ticks += 1
            tick = store.heartbeat_tick()
            if not tick["dispatched"]:
                continue
            task = tick["task"]
            # /摘要 派 news_editor -> chairman，同一 task 兩次派工不算重複
            store.submit_report(
                f"hsr-{task['id']}-{task['dispatched_role']}", task["id"],
                task["dispatched_role"], "TW", "摘要（模擬）", fresh_source())
            store.complete_dispatch(task["id"], task["dispatch_id"])
            if task["dispatched_role"] == "chairman":
                self.assertNotIn(task["id"], done)
                done.add(task["id"])
        self.assertEqual(len(done), 60)
        self.assertEqual(store.stats()["dispatches"], 120)


class TestRag(HeartbeatRagBase):
    def test_rag_hits_private_and_knowledge(self):
        store = self.make_store()
        hits = store.rag_search("macro", "紫色獨角獸利率")
        self.assertTrue(hits)
        self.assertEqual(hits[0]["layer"], "private")
        self.assertEqual(hits[0]["owner_role"], "macro")
        self.assertIn("紫色獨角獸", hits[0]["snippet"])
        hits = store.rag_search("risk", "曝險上限停損紀律")
        self.assertTrue(any(h["layer"] == "knowledge" for h in hits))
        # knowledge/README.md is the guide, never indexed.
        hits = store.rag_search("macro", "說明檔不應被索引")
        self.assertFalse(any("README" in h["source_id"] for h in hits))

    def test_rag_role_isolation(self):
        store = self.make_store()
        # Fundamental cannot read macro's private memory, and vice versa.
        # (Hits on one's OWN private memory via shared words are fine.)
        hits = store.rag_search("fundamental", "紫色獨角獸利率模型")
        self.assertFalse(any(h["owner_role"] == "macro" for h in hits))
        self.assertFalse(any("紫色獨角獸" in h["snippet"] for h in hits))
        hits = store.rag_search("macro", "綠色海龜財報模型")
        self.assertFalse(any(h["owner_role"] == "fundamental" for h in hits))
        self.assertFalse(any("綠色海龜" in h["snippet"] for h in hits))
        # Chairman cannot read specialists' private memory either.
        hits = store.rag_search("chairman", "紫色獨角獸")
        self.assertFalse(any(h["owner_role"] == "macro" for h in hits))
        with self.assertRaises(GateError):
            store.rag_search("intruder", "利率")
        with self.assertRaises(GateError):
            store.rag_search("macro", "  ")

    def test_rag_shared_reports_and_untrusted_group(self):
        store = self.make_store()
        store.ingest_event(event("g1", "大家覺得台積電晶圓代工前景如何，財報營收"))
        tick = store.heartbeat_tick()
        task = tick["task"]
        # Dispatch carries RAG context; group-derived hits are untrusted.
        self.assertIn("rag_results", task)
        store.submit_report("gr1", task["id"], "fundamental", "TW",
                            "晶圓代工營收分析（模擬）", fresh_source())
        store.complete_dispatch(task["id"], task["dispatch_id"])
        # Another role can retrieve the submitted report via shared layer.
        hits = store.rag_search("risk", "晶圓代工營收分析")
        report_hits = [h for h in hits if h["layer"] == "shared"
                       and h["trust_label"] == "agent_report"]
        self.assertTrue(report_hits)
        # Group messages only when group_id given, marked untrusted.
        hits = store.rag_search("macro", "台積電晶圓代工前景", group_id=GROUP)
        msg_hits = [h for h in hits if h["source_id"].startswith("shared:message:")]
        self.assertTrue(msg_hits)
        self.assertTrue(all(h["untrusted"] for h in msg_hits))
        self.assertTrue(all(h["warning"] for h in msg_hits))
        hits = store.rag_search("macro", "台積電晶圓代工前景")
        self.assertFalse(any(h["source_id"].startswith("shared:message:")
                             for h in hits))

    def test_rag_mcp_tool(self):
        store = self.make_store()
        mcp = McpServer(store)
        reply = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                            "params": {"name": "rag_search", "arguments": {
                                "role": "macro", "query": "紫色獨角獸",
                                "top_k": 3}}})
        result = reply["result"]
        self.assertFalse(result["isError"])
        self.assertTrue(result["structuredContent"])
        bad = mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                          "params": {"name": "rag_search", "arguments": {
                              "role": "intruder", "query": "x"}}})
        self.assertTrue(bad["result"]["isError"])
        self.assertEqual(bad["result"]["structuredContent"]["error"], "bad_role")


class TestRelayPoll(HeartbeatRagBase):
    def test_poll_cursor_ack_double_dedupe(self):
        relay = StubRelayClient()
        store = self.make_store()
        store.relay_client = relay
        e1 = event("rp1", "Fed 利率怎麼看")
        self.assertTrue(relay.push_event(e1)["stored"])
        # LINE redelivery dedupes at relay layer (first layer).
        self.assertFalse(relay.push_event(e1)["stored"])
        relay.push_event(event("rp2", "閒聊午餐"))
        tick = store.heartbeat_tick()
        self.assertEqual(tick["relay"]["pulled"], 2)
        self.assertEqual(tick["relay"]["acked"], 2)
        self.assertEqual(relay.depth, 0)          # acked rows deleted
        self.assertEqual(tick["task"]["dispatched_role"], "macro")
        # Second tick: cursor advanced, nothing redelivered.
        store.release_dispatch(tick["task"]["id"])
        tick2 = store.heartbeat_tick()
        self.assertEqual(tick2["relay"]["pulled"], 0)
        self.assertEqual(store.stats()["tasks"], {"processing": 1})
        status = store.relay_status()
        self.assertEqual(status["pulled_total"], 2)
        self.assertEqual(status["acked_total"], 2)

    def test_poll_failure_does_not_block_dispatch(self):
        store = self.make_store()
        store.ingest_event(event("pf1", "財報營收如何"))
        store.relay_client = HttpRelayClient()  # stub: raises, no connection
        tick = store.heartbeat_tick()
        self.assertIn("error", tick["relay"])
        self.assertTrue(tick["dispatched"])  # local work still dispatched


class TestSenderQuota(HeartbeatRagBase):
    def _approved_task(self, store, eid, reply_token=None, ts_ms=None):
        store.ingest_event(event(eid, "/摘要 台股", reply_token, ts_ms))
        tick = store.heartbeat_tick()
        task = tick["task"]
        store.submit_report(f"{eid}-r1", task["id"], "chairman", "TW",
                            "彙整（模擬）", fresh_source())
        store.submit_report(f"{eid}-r2", task["id"], "macro", "TW",
                            "總經（模擬）", fresh_source())
        store.request_approval(task["id"], "chairman")
        store.record_decision(task["id"], "approved", OWNER)
        return task

    def test_reply_within_window_free_push_counts_recipients(self):
        store = self.make_store()
        now_ms = int(time.time() * 1000)
        task = self._approved_task(store, "q1", reply_token="tok-1",
                                   ts_ms=now_ms)
        out = DryRunSender(store).send_task_result(
            task["id"], "快速回覆", recipient_count=5)
        self.assertEqual(out["channel"], "reply")
        self.assertEqual(out["quota_units"], 0)
        # Stale reply token (>60s): falls back to push, counts recipients.
        task2 = self._approved_task(store, "q2", reply_token="tok-2",
                                    ts_ms=now_ms - 120_000)
        out2 = DryRunSender(store).send_task_result(
            task2["id"], "正式回饋", recipient_count=5)
        self.assertEqual(out2["channel"], "push")
        self.assertEqual(out2["quota_units"], 5)
        self.assertEqual(out2["quota_after"]["push_used"], 5)
        self.assertEqual(out2["quota_after"]["push_remaining"], 195)

    def test_push_quota_cap_blocks(self):
        store = self.make_store(push_quota_monthly=4)
        task = self._approved_task(store, "q3")
        with self.assertRaises(GateError) as cm:
            DryRunSender(store).send_task_result(
                task["id"], "回饋", recipient_count=5)
        self.assertEqual(cm.exception.code, "push_quota_exceeded")
        # Blocked send leaves the task unsent (fail-closed).
        self.assertEqual(store.get_task(task["id"])["status"],
                         "awaiting_approval")


if __name__ == "__main__":
    unittest.main()
