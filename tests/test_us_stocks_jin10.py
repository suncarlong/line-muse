"""美股三週期查詢 + 金十快訊濾網（owner 2026-12-13）。"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from backend import sources
from backend.filters import apply_filters
from backend.flex import us_stock_flex
from backend.news import NewsItem
from backend.router import RouteInput, RuleRouter
from backend.stock_chart import render_us_stock_chart_png
from backend.us_stocks import (aggregate_4h, extract_us_ticker,
                               format_us_stock_query, query_us_stock)


def _yahoo_payload(closes, name="Apple Inc."):
    return json.dumps({"chart": {"result": [{
        "meta": {"regularMarketPrice": closes[-1],
                 "regularMarketTime": 1765497600,
                 "longName": name, "currency": "USD"},
        "timestamp": [1765497600 - (len(closes) - i) * 3600
                      for i in range(len(closes))],
        "indicators": {"quote": [{"close": closes}]}}]}}).encode()


class TestUsTicker(unittest.TestCase):
    def test_extract(self):
        self.assertEqual(extract_us_ticker("AAPL"), "AAPL")
        self.assertEqual(extract_us_ticker("$NVDA"), "NVDA")
        self.assertEqual(extract_us_ticker("查 NVDA"), "NVDA")
        self.assertEqual(extract_us_ticker("/查 aapl"), "AAPL")
        self.assertEqual(extract_us_ticker("BRK.B"), "BRK-B")
        self.assertIsNone(extract_us_ticker("hello"))
        self.assertIsNone(extract_us_ticker("2330"))
        self.assertIsNone(extract_us_ticker("OK"))

    def test_router_intents(self):
        router = RuleRouter()
        for text, intent in [("AAPL", "us_stock_query:AAPL"),
                             ("/查 NVDA", "us_stock_query:NVDA"),
                             ("2330", "stock_query:2330")]:
            d = router.route(RouteInput(text=text, group_id="g",
                                        user_id="u"))
            self.assertEqual(d.intent, intent, text)
            self.assertFalse(d.needs_approval)

    def test_aggregate_4h_session_aligned(self):
        # 美東一日 7 根 -> 2 根 4h（第4根收盤+當日收盤），
        # 空值造成的根數差不影響對齊
        base = 1765463400  # 2025-12-11 14:30 UTC = 09:30 ET
        stamps, closes = [], []
        for day in range(3):
            for h in range(7):
                stamps.append(base + day * 86400 + h * 3600)
                closes.append(float(day * 7 + h + 1))
        self.assertEqual(aggregate_4h(closes, stamps),
                         [4.0, 7.0, 11.0, 14.0, 18.0, 21.0])

    def test_aggregate_4h_aligns_to_tail(self):
        self.assertEqual(aggregate_4h(list(range(1, 13))), [4, 8, 12])
        self.assertEqual(aggregate_4h(list(range(1, 14))), [5, 9, 13])
        self.assertEqual(aggregate_4h([1, 2]), [])


class TestUsStockQuery(unittest.TestCase):
    def _query(self):
        hourly = [100.0 + i * 0.1 for i in range(1000)]
        daily = [100.0 + i * 0.5 for i in range(300)]

        def fake_fetch(url, ua=""):
            return _yahoo_payload(hourly if "60m" in url else daily)

        with mock.patch("backend.us_stocks._fetch", fake_fetch):
            return query_us_stock("AAPL")

    def test_three_timeframes(self):
        result = self._query()
        self.assertEqual(result["name"], "Apple Inc.")
        self.assertEqual(result["timeframes"]["1h"]["bars"], 1000)
        self.assertEqual(result["timeframes"]["4h"]["bars"], 251)  # 交易日對齊合成
        self.assertEqual(result["timeframes"]["1d"]["bars"], 300)
        for tf in result["timeframes"].values():
            self.assertEqual(tf["alignment"], "多頭排列")
            self.assertEqual(tf["position"][200], "上")
        text = format_us_stock_query(result)
        for label in ("1小時", "4小時", "日K"):
            self.assertIn(label, text)

    def test_chart_and_card(self):
        result = self._query()
        png = render_us_stock_chart_png(result)
        self.assertTrue(png.startswith(b"\x89PNG"))
        card = us_stock_flex(
            result, chart_url="https://x/chart/US-AAPL-20261211.png")
        dumped = json.dumps(card, ensure_ascii=False)
        for label in ("1小時", "4小時", "日K", "AAPL"):
            self.assertIn(label, dumped)
        self.assertEqual(card["contents"]["hero"]["aspectRatio"],
                         "1000:900")


class TestJin10FlashFilter(unittest.TestCase):
    def _item(self, title, summary=None, source="金十快訊"):
        return NewsItem(title=title, source=source,
                        published_at="2026-12-13T00:00:00+00:00",
                        summary=summary or title, market="",
                        authority=1)

    def test_only_high_impact_shown(self):
        items = [
            self._item("美国总统特朗普：俄乌冲突必须停止，战争要结束。"),
            self._item("某公司发布新款手机，售价公布。"),
            self._item("原油价格小幅波動，市場觀望。"),
        ]
        kept, report = apply_filters(
            items, since="2026-12-12T00:00:00+00:00")
        titles = [i.title for i, _ in kept]
        self.assertTrue(any("特朗普" in t for t in titles))
        self.assertFalse(any("手機" in t for t in titles))
        layers = {layer["layer"] for layer in report.layers}
        self.assertIn("flash_threshold", layers)
        for _, tags in kept:
            self.assertTrue(any(t.startswith("影響程度")
                                for t in tags["tags"]))

    def test_threshold_env_adjustable(self):
        items = [self._item("美国总统特朗普：俄乌冲突必须停止。")]
        with mock.patch.dict(os.environ,
                             {"BRIEFING_FLASH_MIN_IMPORTANCE": "99"}):
            kept, _ = apply_filters(
                items, since="2026-12-12T00:00:00+00:00")
        self.assertEqual(kept, [])

    def test_parse_flash_newest(self):
        payload = json.dumps([
            {"time": "2026-12-13 02:07:13", "important": 1,
             "data": {"content": "【特朗普签署法案】<b>政府停摆危机暂解</b>"}},
            {"time": "2026-12-13 02:06:00", "important": 0,
             "data": {"content": "Trump signed the bill to end shutdown."}},
        ], ensure_ascii=False)
        raw = ("var newest = " + payload + ";").encode()
        with mock.patch.object(sources, "_fetch", return_value=raw):
            items = sources._jin10_flash()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].source, "金十快訊")
        self.assertNotIn("<b>", items[0].title)
        self.assertTrue(items[0].summary.startswith("重要快訊"))
        self.assertTrue(items[0].published_at.startswith(
            "2026-12-12T18:07"))


if __name__ == "__main__":
    unittest.main()


class TestUsNamesAndFuzzy(unittest.TestCase):
    """代號補中文名、大小寫不分、中文模糊（owner 2026-12-13）。"""

    def test_names_table_and_display(self):
        from backend.us_stocks import US_STOCK_NAMES, us_display
        self.assertGreaterEqual(len(US_STOCK_NAMES), 50)
        self.assertEqual(us_display("AAPL"), "AAPL 蘋果（Apple Inc.）")
        self.assertEqual(us_display("nvda"),
                         "NVDA 輝達（NVIDIA Corporation）")
        self.assertIn("台積電 ADR", us_display("TSM"))
        # 表外用 Yahoo 英文名，不造假中文
        self.assertEqual(us_display("ZZZZ", "Foo Corp"), "ZZZZ（Foo Corp）")

    def test_case_insensitive_ticker(self):
        for text in ("aapl", "Aapl", "AAPL", "查 nvda", "/查 tsla"):
            self.assertIsNotNone(extract_us_ticker(text), text)
        self.assertEqual(extract_us_ticker("aapl"), "AAPL")
        self.assertIsNone(extract_us_ticker("hello"))

    def test_chinese_reverse_and_fuzzy(self):
        router = RuleRouter()
        cases = {"輝達": "us_stock_query:NVDA",
                 "蘋果": "us_stock_query:AAPL",
                 "英偉達": "us_stock_query:NVDA",
                 "aapl": "us_stock_query:AAPL",
                 "查蘋": "us_stock_query:AAPL",
                 "查輝": "stock_candidates",
                 "台積電": "stock_query:2330",
                 "查台積電 ADR": "us_stock_query:TSM"}
        for text, intent in cases.items():
            d = router.route(RouteInput(text=text, group_id="g",
                                        user_id="u"))
            self.assertEqual(d.intent, intent, text)
        d = router.route(RouteInput(text="我吃蘋果了", group_id="g",
                                    user_id="u"))
        self.assertNotEqual(d.intent, "us_stock_query:AAPL")

    def test_card_and_text_show_chinese(self):
        hourly = [100.0 + i * 0.1 for i in range(1000)]
        daily = [100.0 + i * 0.5 for i in range(300)]

        def fake_fetch(url, ua=""):
            return _yahoo_payload(hourly if "60m" in url else daily)

        with mock.patch("backend.us_stocks._fetch", fake_fetch):
            result = query_us_stock("aapl")
        self.assertEqual(result["name_zh"], "蘋果")
        self.assertIn("AAPL 蘋果（Apple Inc.）",
                      format_us_stock_query(result))
        dumped = json.dumps(us_stock_flex(result), ensure_ascii=False)
        self.assertIn("AAPL 蘋果（Apple Inc.）", dumped)


class TestUsMaValues(unittest.TestCase):
    """owner 2026-12-13 補美股均線：每週期數值+位置、圖真實曲線、代表股位置。"""

    def _result(self):
        hourly = [100.0 + i * 0.1 for i in range(1000)]
        daily = [100.0 + i * 0.5 for i in range(300)]

        def fake_fetch(url, ua=""):
            return _yahoo_payload(hourly if "60m" in url else daily)

        with mock.patch("backend.us_stocks._fetch", fake_fetch):
            return query_us_stock("AAPL")

    def test_text_and_card_show_ma_values(self):
        result = self._result()
        text = format_us_stock_query(result)
        for key in ("1h", "4h", "1d"):
            tf = result["timeframes"][key]
            for w in (20, 40, 200):
                self.assertIn(f"{w}MA {tf['mas'][w]:.2f} 美元", text)
                self.assertEqual(len(tf["ma_series"][w]), 120)
                self.assertAlmostEqual(tf["ma_series"][w][-1],
                                       tf["mas"][w])
        dumped = json.dumps(us_stock_flex(result), ensure_ascii=False)
        self.assertIn("200MA", dumped)
        self.assertIn(f"{result['timeframes']['1d']['mas'][200]:.2f}",
                      dumped)

    def test_hot_sector_representative_ma_position(self):
        from backend.filters import tag_item
        from backend.news import NewsItem
        from backend.us_trends import detect_us_hot_sectors, format_hot_sector
        tagged = []
        for t in ("Nvidia chip demand surges", "半導體晶片供不應求"):
            it = NewsItem(title=t, source="test", market="US",
                          published_at="2026-12-11T00:00:00+00:00",
                          summary=t, authority=1)
            tagged.append((it, tag_item(it)))
        pcts = {"SMH": 3.0, "NVDA": 5.0, "AMD": -2.0, "AVGO": 1.0,
                "TSM": 2.0, "MU": -1.0, "INTC": -3.0}
        hot = detect_us_hot_sectors(
            tagged,
            quote_fn=lambda s: {"close": 100.0, "pct": pcts[s],
                                "timestamp": "2026-12-11T21:00:00+00:00"},
            ma_fn=lambda s: {20: "上", 40: "上", 200: "下"})
        text = format_hot_sector(hot[0])
        self.assertIn("日K均線20MA✓上／40MA✓上／200MA✗下", text)
