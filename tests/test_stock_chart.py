"""個股線圖：PNG 產生（收盤+均線疊加）、卡片 hero、失敗退回。"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from backend import stock_chart
from backend.flex import stock_flex
from backend.stock_chart import render_stock_chart_png, stock_chart_url

SERIES = [(f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}",
           1000.0 + i) for i in range(260)]
RESULT = {"code": "2330", "market": "上市", "symbol": "2330.TW",
          "price": 1259.0, "timestamp": "2026-12-11T00:00:00+00:00",
          "alignment": "多頭排列",
          "mas": {20: 1250.0, 40: 1240.0, 200: 1160.0},
          "position": {20: "上", 40: "上", 200: "上"}}


class TestStockChart(unittest.TestCase):
    def test_png_rendered_with_ma_overlay(self):
        png = render_stock_chart_png(SERIES, code="2330")
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertGreater(len(png), 5000)
        from PIL import Image
        import io
        img = Image.open(io.BytesIO(png))
        self.assertEqual(img.size, (1000, 560))
        colors = img.convert("RGB").getcolors(maxcolors=1000000)
        present = {c for _, c in colors}
        # 收盤白 + 20MA 金 + 40MA 藍 + 200MA 紫 都在圖上（疊加）
        for expected in [(238, 238, 238), (232, 193, 90),
                         (88, 166, 255), (188, 140, 255)]:
            self.assertIn(expected, present)

    def test_png_insufficient_data_raises(self):
        with self.assertRaises(ValueError):
            render_stock_chart_png(SERIES[:10], code="2330")

    def test_card_with_and_without_chart(self):
        with_chart = stock_flex(
            RESULT, chart_url="https://your-relay.example.workers.dev/chart/2330-20261211.png")
        hero = with_chart["contents"]["hero"]
        self.assertEqual(hero["type"], "image")
        self.assertTrue(hero["url"].endswith(".png"))
        self.assertIn("近60日走勢", json.dumps(with_chart,
                                                ensure_ascii=False))
        without = stock_flex(RESULT)
        self.assertNotIn("hero", without["contents"])

    def test_chart_url_failure_falls_back_none(self):
        with mock.patch.object(stock_chart, "CACHE_DIR",
                               stock_chart.CACHE_DIR / "nope-test"), \
             mock.patch("backend.stocks.daily_series",
                        side_effect=RuntimeError("fetch failed")):
            self.assertIsNone(stock_chart_url(RESULT))

    def test_chart_url_uploads_and_caches(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(stock_chart, "CACHE_DIR", Path(tmp)), \
             mock.patch("backend.stocks.daily_series",
                        return_value=SERIES), \
             mock.patch.object(stock_chart, "upload_chart_png",
                               return_value="https://x/chart/2330-20261211.png") as up:
            url = stock_chart_url(RESULT)
            self.assertEqual(url, "https://x/chart/2330-20261211.png")
            # 同股同日第二次走快取，不重複上傳
            self.assertEqual(stock_chart_url(RESULT), url)
            self.assertEqual(up.call_count, 1)


if __name__ == "__main__":
    unittest.main()
