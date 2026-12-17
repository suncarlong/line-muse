"""台股 60 分K + 日K 雙週期（owner 2026-12-13）。"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from backend import stocks
from backend.data_adapters import DataUnavailable
from backend.flex import stock_flex
from backend.stock_chart import render_tw_stock_chart_png
from backend.stocks import format_stock_query, query_tw_stock

DAILY = [2000.0 - i for i in range(260)]
HOURLY = [1800.0 + i * 0.1 for i in range(2416)]
WHEN = "2026-12-11T05:30:00+00:00"


def fake_closes(symbol, interval):
    if symbol != "2330.TW":
        raise DataUnavailable("no")
    stamps=[1765497600-i*3600 for i in range(2416)][::-1]
    return (HOURLY, WHEN, stamps) if interval == "60m" else (DAILY, WHEN, stamps[-260:])


class TestTw60m(unittest.TestCase):
    def test_dual_timeframes(self):
        with mock.patch.object(stocks, "_closes", side_effect=fake_closes):
            r = query_tw_stock("2330")
        self.assertEqual(r["market"], "上市")
        self.assertEqual(r["timeframes"]["60m"]["bars"], 2416)
        self.assertEqual(r["timeframes"]["60m"]["alignment"], "多頭排列")
        self.assertEqual(r["timeframes"]["1d"]["alignment"], "空頭排列")
        for key in ("60m", "1d"):
            for w in (20, 40, 200):
                self.assertIsNotNone(r["timeframes"][key]["mas"][w])
        self.assertEqual(r["alignment"], "空頭排列")
        text = format_stock_query(r)
        self.assertIn("【60分】多頭排列", text)
        self.assertIn("【日K】空頭排列", text)
        self.assertIn("60分K＋日K", text)
        card = json.dumps(stock_flex(r, chart_url="https://x/c.png"),
                          ensure_ascii=False)
        self.assertIn("60分：多頭排列", card)
        self.assertIn("日K：空頭排列", card)
        self.assertIn("60分／日K", card)
        png = render_tw_stock_chart_png(r)
        self.assertTrue(png.startswith(b"\x89PNG"))
        from PIL import Image
        import io
        self.assertEqual(Image.open(io.BytesIO(png)).size, (1000, 700))

    def test_60m_insufficient_daily_still_returns(self):
        def fake(symbol, interval):
            if interval == "60m":
                raise DataUnavailable("60m 資料不足")
            return fake_closes(symbol, interval)
        with mock.patch.object(stocks, "_closes", side_effect=fake):
            r = query_tw_stock("2330")
        self.assertEqual(r["timeframes"]["60m"]["alignment"], "資料不足")
        self.assertIsNone(r["timeframes"]["60m"]["mas"][200])
        self.assertEqual(r["timeframes"]["1d"]["alignment"], "空頭排列")
        self.assertIn("【60分】資料不足", format_stock_query(r))
        self.assertTrue(render_tw_stock_chart_png(r)
                        .startswith(b"\x89PNG"))


if __name__ == "__main__":
    unittest.main()


class TestTwChartMaSeries(unittest.TestCase):
    def test_ma_series_aligned_no_fake_zero(self):
        with mock.patch.object(stocks, "_closes", side_effect=fake_closes):
            r = query_tw_stock("2330")
        for key in ("60m", "1d"):
            tf = r["timeframes"][key]
            for w in (20, 40, 200):
                series = tf["ma_series"][w]
                self.assertLessEqual(len(series), 120)
                self.assertAlmostEqual(series[-1], tf["mas"][w])
                self.assertGreater(min(series), 0)
        self.assertIn("✗在下", format_stock_query(r))
