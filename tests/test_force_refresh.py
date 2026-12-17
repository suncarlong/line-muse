"""日期強制刷新＋以新的為主（owner 2026-12-15）：舊資料丟棄、
同日不一致警告、查詢強制重建。"""
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from backend import sources
from backend.data_adapters import DataUnavailable
from backend.responder import BriefingCache

TPE = timezone(timedelta(hours=8))


def _q(date, dt, last, session_month="202612"):
    return {"date": date, "time": dt[11:16], "datetime": dt,
            "last": last, "change": 0.0, "pct": 0.0, "volume": None,
            "contract_month": session_month}


class NewestWinsTest(unittest.TestCase):
    def test_tx_newest_wins_old_discarded(self):
        today = datetime.now(TPE).strftime("%Y-%m-%d")
        night = _q(today, f"{today}T04:59:00", 36630.0)
        daily = {"contract_month": "202612",
                 "day": _q("2026-12-14", "2026-12-14T13:45:00", 37066.0),
                 "night": _q("2026-12-14", "2026-12-14T05:00:00", 37301.0),
                 "latest_session": "日盤", "date": "2026-12-14",
                 "source": "daily"}
        daily["latest"] = daily["day"]
        with patch.object(sources, "_tx_mis_quote",
                          side_effect=[None, night]), \
                patch.object(sources, "_tx_cnyes_quote", return_value=None), \
                patch.object(sources, "_tx_futures_daily",
                             return_value=daily):
            tx = sources.tx_futures()
        self.assertEqual(tx["latest"]["last"], 36630.0)
        self.assertEqual(tx["latest_session"], "夜盤")
        self.assertIsNone(tx["day"])  # 前一日日盤過期丟棄

    def test_tx_stale_only_raises_not_shown(self):
        daily = {"contract_month": "202612",
                 "day": _q("2020-01-02", "2020-01-02T13:45:00", 12000.0),
                 "night": None, "latest_session": "日盤",
                 "date": "2020-01-02", "source": "daily"}
        daily["latest"] = daily["day"]
        with patch.object(sources, "_tx_mis_quote", return_value=None), \
                patch.object(sources, "_tx_cnyes_quote", return_value=None), \
                patch.object(sources, "_tx_futures_daily",
                             return_value=daily):
            with self.assertRaises(DataUnavailable):
                sources.tx_futures()

    def test_newest_wins_same_day_mismatch_warns(self):
        warnings = []
        a = {"name": "加權指數", "close": 37028.17, "date": "2026-12-15",
             "datetime": "2026-12-15T10:30:00+08:00", "source": "x"}
        b = {"name": "加權指數", "close": 36174.95, "date": "2026-12-15",
             "datetime": "2026-12-15T10:18:00+08:00", "source": "y"}
        got = sources._newest_wins([b, a], "加權指數", warnings)
        self.assertEqual(got["close"], 37028.17)
        self.assertTrue(warnings)

    def test_tw_indices_intraday_newest(self):
        today = datetime.now(TPE).strftime("%Y-%m-%d")
        mis = {"加權指數": {"name": "加權指數", "close": 36174.95,
                            "points": -853.22, "pct": -2.3,
                            "date": today,
                            "datetime": f"{today}T10:18:00+08:00",
                            "source": "twse-mis"},
               "櫃買指數": {"name": "櫃買指數", "close": 279.74,
                            "points": -7.24, "pct": -2.52,
                            "date": today,
                            "datetime": f"{today}T10:18:00+08:00",
                            "source": "twse-mis"}}
        with patch.object(sources, "_fetch",
                          side_effect=OSError("mi down")), \
                patch.object(sources, "_tw_mis_indices",
                             return_value=mis), \
                patch.object(sources, "_yahoo_quote",
                             side_effect=OSError("y down")):
            tw = sources.tw_indices()
        self.assertEqual(tw["taiex"]["close"], 36174.95)
        self.assertEqual(tw["trade_date"], today)
        self.assertEqual(tw["source"], "twse-mis")


class CacheForceTest(unittest.TestCase):
    def test_stale_date_not_fresh(self):
        c = BriefingCache(upload_fn=lambda html: None)
        c._data = {"built_at": time.time(), "date": "2020-01-01"}
        self.assertFalse(c.fresh())

    def test_force_rebuilds_old_briefing(self):
        c = BriefingCache(upload_fn=lambda html: None)
        today = datetime.now(TPE).strftime("%Y-%m-%d")
        c._data = {"built_at": time.time() - 600, "date": today,
                   "sections": {}}
        fake_sections = {}
        fake = type("B", (), {"date": today, "summary": {},
                              "sections": fake_sections,
                              "filter_note": "", "experts": [],
                              "conclusion": {},
                              "render_html": lambda self: "<html/>"})()
        with patch("backend.briefing.build_briefing",
                   return_value=(fake, {"errors": []})):
            data = c.get(force=True)
        self.assertGreater(data["built_at"], time.time() - 60)

    def test_stale_today_returns_immediately_not_block_on_rebuild(self):
        # 2026-12-16 回歸：「指數」同步等重建 94 秒 replyToken 過期。
        # 今日可用但過期 -> 立即回現有、背景刷新，不同步 build。
        c = BriefingCache(upload_fn=lambda html: None)
        today = datetime.now(TPE).strftime("%Y-%m-%d")
        c._data = {"version": 2, "built_at": time.time() - 3600,
                   "date": today,
                   "sections": {"index_trend": [{"text": "加權"}]}}
        with patch.object(c, "refresh_async") as refresh, \
                patch("backend.briefing.build_briefing",
                      side_effect=AssertionError("must not sync build")):
            started = time.time()
            data = c.get(force=True)
            self.assertLess(time.time() - started, 1.0)
        self.assertEqual(data["date"], today)
        refresh.assert_called_once_with(force=True)


if __name__ == "__main__":
    unittest.main()
