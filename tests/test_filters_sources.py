import unittest

from backend.filters import apply_filters, importance_score, tag_item
from backend.news import NewsItem
from backend.sources import _parse_rss, _roc_date

SINCE = "2026-12-11T00:00:00+00:00"


def item(title, authority=2, when="2026-12-12T01:00:00+00:00",
         market="TW", summary="", source="測試媒體"):
    return NewsItem(title=title, source=source, published_at=when,
                    market=market, authority=authority, summary=summary)


class FilterLayersTest(unittest.TestCase):
    def test_credibility_layer_blocks_low_authority(self):
        kept, report = apply_filters(
            [item("台積電營收創新高", authority=0)], since=SINCE)
        self.assertEqual(kept, [])
        self.assertEqual(report.layers[0]["layer"], "credibility")
        self.assertEqual(len(report.layers[0]["dropped"]), 1)

    def test_timeliness_layer_blocks_expired(self):
        kept, report = apply_filters(
            [item("台積電營收創新高", when="2026-12-01T01:00:00+00:00")],
            since=SINCE)
        self.assertEqual(kept, [])
        self.assertEqual(len(report.layers[1]["dropped"]), 1)

    def test_relevance_layer_blocks_entertainment(self):
        kept, report = apply_filters(
            [item("藝人演唱會門票秒殺 股迷也瘋狂")], since=SINCE)
        self.assertEqual(kept, [])
        self.assertEqual(len(report.layers[2]["dropped"]), 1)

    def test_importance_layer_blocks_trivial(self):
        # 股東會類例行訊息在 routine 層直接濾除（owner：法說那種不用）
        kept, report = apply_filters(
            [item("某小股股東會紀念品公布", authority=1)], since=SINCE)
        self.assertEqual(kept, [])
        self.assertEqual(report.layers[3]["layer"], "routine")
        self.assertEqual(len(report.layers[3]["dropped"]), 1)

    def test_dedupe_layer_merges_same_event(self):
        kept, report = apply_filters([
            item("台積電營收創新高 法說展望樂觀", authority=2),
            item("台積電營收創新高 法說展望樂觀", authority=3,
                 source="公開資訊觀測站重大訊息"),
        ], since=SINCE)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0][0].authority, 3)
        self.assertIn("dedupe", report.summary())

    def test_report_records_every_layer(self):
        _, report = apply_filters(
            [item("聯準會升息 通膨數據公布", market="US")], since=SINCE)
        self.assertEqual([l["layer"] for l in report.layers],
                         ["credibility", "timeliness", "relevance",
                          "routine", "importance", "flash_threshold", "dedupe"])
        self.assertIn("進來 1 則", report.summary())


class TagTest(unittest.TestCase):
    def test_tags_market_industry_type_impact(self):
        tag = tag_item(item("台積電重大訊息：半導體擴產 營收創新高",
                            authority=3, summary="台積電宣布擴產。後續略。"))
        self.assertIn("台股", tag["tags"])
        self.assertIn("半導體", tag["tags"])
        self.assertIn("公司重大訊息", tag["tags"])
        self.assertIn("利多", tag["tags"])
        self.assertEqual(tag["highlight"], "台積電宣布擴產")

    def test_impact_neutral_without_explicit_wording(self):
        tag = tag_item(item("某公司召開股東會", market="US"))
        self.assertIn("美股", tag["tags"])
        self.assertIn("中性待觀察", tag["tags"])

    def test_importance_official_beats_repost(self):
        self.assertGreater(
            importance_score(item("重大訊息公告", authority=3)),
            importance_score(item("重大訊息公告", authority=1)))


class SourceParseTest(unittest.TestCase):
    def test_parse_rss(self):
        xml = b"""<?xml version="1.0"?><rss><channel>
        <item><title>Test headline</title><link>https://example.com/1</link>
        <pubDate>Sat, 12 Dec 2026 10:00:00 +0800</pubDate>
        <description>desc</description></item>
        <item><title>No date</title></item>
        </channel></rss>"""
        items = _parse_rss(xml, "測試來源", "TW", 2)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].published_at, "2026-12-12T02:00:00+00:00")

    def test_roc_date(self):
        self.assertEqual(_roc_date("1151211"), "2026-12-11")


if __name__ == "__main__":
    unittest.main()


class EventStreamTest(unittest.TestCase):
    def test_classify_and_stream_counts(self):
        from backend.filters import build_event_stream, classify_stream, tag_item
        items = [item("AI晶片需求大增 半導體擴產 投資2億美元"),
                 item("地緣政治衝突升級 關稅制裁擴大", market="US"),
                 item("原油價格上漲 黃金創新高", market="US")]
        self.assertEqual(classify_stream(items[0]), "資訊科技")
        self.assertEqual(classify_stream(items[1]), "地緣政治")
        stream = build_event_stream([(i, tag_item(i)) for i in items])
        cats = {s["category"]: s for s in stream}
        self.assertEqual(cats["資訊科技"]["count"], 1)
        self.assertIn("2億", cats["資訊科技"]["numeric_tags"])

    def test_summary_instruments_severity_reasons(self):
        from backend.filters import build_event_stream, event_summary, tag_item
        items = [item("聯準會升息25個基點 美債殖利率上揚 那斯達克大跌",
                      authority=3, market="US")]
        tagged = [(i, tag_item(i)) for i in items]
        summary = event_summary(tagged, build_event_stream(tagged))
        self.assertIn("US10Y", summary["instruments"])
        self.assertIn("NQ", summary["instruments"])
        self.assertIn(summary["severity"], ("high", "medium", "low"))
        self.assertTrue(summary["reasons"])

    def test_briefing_renders_summary_stream_dark(self):
        from backend.filters import build_event_stream, event_summary, tag_item
        from backend.news import DailyBriefing
        items = [item("AI晶片需求大增 半導體擴產")]
        tagged = [(i, tag_item(i)) for i in items]
        stream = build_event_stream(tagged)
        b = DailyBriefing(date="2026-12-12", sections={},
                          summary=event_summary(tagged, stream), stream=stream)
        html_out, text_out = b.render_html(), b.render_text()
        self.assertIn("今日重點", html_out)
        self.assertIn("capsule", html_out)
        self.assertIn("資訊科技", text_out)
        self.assertIn("共 1 則", text_out)


class StockMATest(unittest.TestCase):
    def test_moving_average_and_position(self):
        from backend.stocks import ma_structure, moving_average
        closes = [float(i) for i in range(1, 251)]  # 1..250
        self.assertEqual(moving_average(closes, 20), 240.5)
        self.assertEqual(moving_average(closes, 200), 150.5)
        st = ma_structure(closes)
        self.assertEqual(st["position"], {20: "上", 40: "上", 200: "上"})
        self.assertEqual(st["alignment"], "多頭排列")
        down = ma_structure(closes[::-1])
        self.assertEqual(down["alignment"], "空頭排列")
        self.assertEqual(down["position"][20], "下")

    def test_stock_code_extraction(self):
        from backend.stocks import extract_stock_code
        self.assertEqual(extract_stock_code("查 2330"), "2330")
        self.assertEqual(extract_stock_code("2330"), "2330")
        self.assertEqual(extract_stock_code("查詢6488均線"), "6488")
        self.assertIsNone(extract_stock_code("2026年會漲嗎"))
        self.assertIsNone(extract_stock_code("我有2330元"))
        self.assertIsNone(extract_stock_code("今天天氣好"))

    def test_router_stock_query(self):
        from backend.router import RuleRouter, RouteInput
        d = RuleRouter().route(RouteInput(text="查 2330", group_id="g",
                                          user_id="u"))
        self.assertEqual(d.intent, "stock_query:2330")
        self.assertEqual(d.roles, ["technical"])
