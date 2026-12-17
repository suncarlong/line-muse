"""無記憶審查修復（2026-12-13）：夏令分日、毒事件隔離、價格基準。"""
import os
import sys
import unittest
from datetime import datetime, timezone
from unittest import mock
import json

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from backend.core import Config, Store
from backend.us_stocks import aggregate_4h, query_us_stock


class TestDstAggregate(unittest.TestCase):
    def test_summer_edt_day_boundary(self):
        # 夏令 EDT=UTC-4：2026-07-01 20:30 ET = 2026-07-02 00:30 UTC。
        # 固定 UTC-5 會把這根算成 19:30 前一日（其實同日）；
        # 關鍵差異在 00:30 UTC 這根：EDT 屬 7/1、EST 屬 7/1 19:30 同日，
        # 用 04:30 UTC（EDT 00:30 7/2 / EST 23:30 7/1）驗分日。
        def ts(y, mo, d, h):
            return int(datetime(y, mo, d, h, 30,
                                tzinfo=timezone.utc).timestamp())
        # 7/1 交易時段 13:30-20:30 UTC（09:30-16:30 EDT）7 根
        stamps = [ts(2026, 7, 1, 13 + h) for h in range(7)]
        closes = [float(i + 1) for i in range(7)]
        # 次日凌晨 04:30 UTC = EDT 7/2 00:30，應屬新的一天（尾段單根）
        stamps.append(ts(2026, 7, 2, 4))
        closes.append(99.0)
        # 7/1 -> [4,7]；7/2 單根尾段 -> [99]
        self.assertEqual(aggregate_4h(closes, stamps), [4.0, 7.0, 99.0])


class _FakeRelay:
    def __init__(self, rows):
        self.rows, self.acked = rows, None

    def pull(self, cursor, limit):
        return {"events": self.rows, "next_cursor": "cur2"}

    def ack(self, cursor):
        self.acked = cursor


def _ev(eid, text="幫助"):
    return {"event": {"type": "message", "webhookEventId": eid,
                      "source": {"type": "group", "groupId": "G1",
                                 "userId": "U1"},
                      "message": {"id": eid, "type": "text", "text": text}}}


class TestPoisonEvent(unittest.TestCase):
    def test_poison_isolated_cursor_advances(self):
        cfg = Config(allowed_group_ids={"G1"}, allowed_user_ids={"U1"},
                     approver_user_ids={"U1"})
        store = Store(":memory:", cfg)
        relay = _FakeRelay([_ev("e1"), _ev("poison"), _ev("e2")])
        orig = store.ingest_event

        def flaky(event):
            if event.get("webhookEventId") == "poison":
                raise ValueError("boom")
            return orig(event)

        store.ingest_event = flaky
        out = store.poll_relay(relay)
        self.assertEqual(out["pulled"], 3)
        self.assertEqual(out["dispositions"].get("dead_letter"), 1)
        self.assertEqual(relay.acked, "cur2")
        self.assertEqual(store.relay_status()["cursor"], "cur2")
        rows = store.conn.execute(
            "SELECT event_id,error FROM dead_letter").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["event_id"], "poison")
        self.assertIn("boom", rows[0]["error"])


class TestPriceBasis(unittest.TestCase):
    def test_display_price_is_last_close(self):
        hourly = [100.0] * 1000
        daily = [100.0 + i for i in range(300)]  # 最後收盤 399

        def payload(closes):
            return json.dumps({"chart": {"result": [{
                "meta": {"regularMarketPrice": 9999.0,  # 即時價不同邊
                         "regularMarketTime": 1765497600,
                         "longName": "Apple Inc.", "currency": "USD"},
                "timestamp": [1765497600 - (len(closes) - i) * 86400
                              for i in range(len(closes))],
                "indicators": {"quote": [{"close": closes}]}}]}}).encode()

        def fake_fetch(url, ua=""):
            return payload(hourly if "60m" in url else daily)

        with mock.patch("backend.us_stocks._fetch", fake_fetch):
            r = query_us_stock("AAPL")
        self.assertEqual(r["price"], 399.0)
        self.assertEqual(r["price"], r["timeframes"]["1d"]["price"])


if __name__ == "__main__":
    unittest.main()
