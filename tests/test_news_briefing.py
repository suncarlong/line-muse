"""新聞整理官 + 每日簡報模板測試（owner 2026-12-12 第一版架構指令）。"""
import unittest

from backend.news import (
    BriefingEntry, DailyBriefing, NewsItem, NewsUnavailable,
    StubNewsSource, briefing_from_news, dedupe_news, summarize_speech,
)
from backend.router import RuleRouter, RouteInput, load_routing_config

TS = "2026-12-12T09:00:00+08:00"


def item(title, source="媒體A", published_at=TS, authority=2, **kw):
    return NewsItem(title=title, source=source, published_at=published_at,
                    authority=authority, **kw)


class DedupeTest(unittest.TestCase):
    def test_same_title_different_source_merged(self):
        out = dedupe_news([
            item("台積電宣布擴產", source="媒體A"),
            item("台積電宣布擴產！", source="媒體B",
                 published_at="2026-12-12T09:05:00+08:00"),
        ])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].duplicate_count, 1)
        self.assertEqual(out[0].merged_sources[0]["source"], "媒體B")

    def test_same_event_similar_title_merged_keeps_authoritative(self):
        out = dedupe_news([
            item("Fed 維持利率不變，暗示明年降息", source="轉載站",
                 authority=1, published_at="2026-12-12T03:00:00+08:00"),
            item("Fed 維持利率不變 暗示明年降息", source="官方公告",
                 authority=3, published_at="2026-12-12T03:10:00+08:00"),
        ])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].source, "官方公告")  # 權威優先於最早
        self.assertEqual(out[0].merged_sources[0]["source"], "轉載站")

    def test_same_authority_keeps_earliest(self):
        out = dedupe_news([
            item("台股收盤上漲", source="媒體B",
                 published_at="2026-12-12T14:00:00+08:00"),
            item("台股收盤上漲", source="媒體A",
                 published_at="2026-12-12T13:40:00+08:00"),
        ])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].source, "媒體A")

    def test_different_events_not_merged(self):
        out = dedupe_news([
            item("台積電宣布擴產"),
            item("美國通膨數據低於預期", source="媒體B"),
        ])
        self.assertEqual(len(out), 2)
        self.assertTrue(all(i.duplicate_count == 0 for i in out))

    def test_input_not_mutated(self):
        items = [item("台股收盤上漲"), item("台股收盤上漲", source="媒體B")]
        dedupe_news(items)
        self.assertEqual(items[0].duplicate_count, 0)
        self.assertEqual(items[0].merged_sources, [])

    def test_item_requires_source_and_timestamp(self):
        with self.assertRaises(ValueError):
            NewsItem(title="x", source="", published_at=TS)
        with self.assertRaises(ValueError):
            NewsItem(title="x", source="媒體A", published_at="")


class StubSourceTest(unittest.TestCase):
    def test_stub_fails_closed(self):
        with self.assertRaises(NewsUnavailable):
            StubNewsSource().fetch(since=TS)


class SpeechSummaryTest(unittest.TestCase):
    def test_grouped_by_speaker_key_points_only(self):
        out = summarize_speech([
            {"user_id": "U1", "text": "台積電這波半導體很強"},
            {"user_id": "U1", "text": "午餐吃什麼"},
            {"user_id": "U1", "text": "台積電這波半導體很強"},  # 重複去重
            {"user_id": "U2", "text": "Fed 利率要看今晚"},
        ])
        by = {e["user_id"]: e for e in out}
        self.assertEqual(by["U1"]["message_count"], 3)
        self.assertEqual(by["U1"]["key_points"], ["台積電這波半導體很強"])
        self.assertEqual(by["U2"]["key_points"], ["Fed 利率要看今晚"])


class BriefingTemplateTest(unittest.TestCase):
    def test_four_sections_text_and_html_consistent(self):
        b = briefing_from_news("2026-12-12", [
            item("台積電宣布擴產", source="官方公告", authority=3),
            item("台積電宣布擴產", source="媒體B"),
        ], tw_industry=[BriefingEntry("半導體產能吃緊", "產業報告", TS)])
        text, page = b.render_text(), b.render_html()
        for title in ("今日重大新聞", "台股產業趨勢", "指數趨勢", "美股產業趨勢"):
            self.assertIn(title, text)
            self.assertIn(title, page)
        # 去重後只剩一則重大新聞，並註明合併出處
        self.assertEqual(text.count("台積電宣布擴產"), 1)
        self.assertIn("已合併：媒體B", text)
        self.assertIn("來源：官方公告", text)
        # 缺資料區塊不編造
        self.assertIn("資料不足", text)
        self.assertIn("資料不足", page)
        self.assertIn("非投資建議", text)

    def test_html_foldable_with_arrow_no_funnel_charts(self):
        b = DailyBriefing(
            date="2026-12-12",
            sections={"major_news": [BriefingEntry("重大事件", "媒體A", TS)]},
            summary={"text": "摘要", "severity": "high",
                     "instruments": ["TXF"], "reasons": ["地緣政治"]},
            charts=[("加權指數日K趨勢圖", "<svg></svg>", "三均線之下")],
            filter_note="濾網：194 則進來 → 65 則通過")
        page, text = b.render_html(), b.render_text()
        # 收折箭頭在標題右側；收斂版結論置頂展開、次要全收合
        self.assertIn('class="arrow"', page)
        self.assertIn("▸", page)
        self.assertIn("主席收斂結論", page)
        self.assertNotIn('<details class="fold" open>', page)
        self.assertIn("1 則", page)          # 標題列則數
        self.assertIn("加權指數日K趨勢圖", page)  # 圖併入指數趨勢區塊
        # 漏斗圖與計數條已收掉，濾網只剩一行小字
        for gone in ("濾網漏斗圖", "事件流分類計數條"):
            self.assertNotIn(gone, page)
            self.assertNotIn(gone, text)
        self.assertIn("濾網：194 則進來 → 65 則通過", page)
        self.assertIn("濾網：194 則進來 → 65 則通過", text)

    def test_entry_requires_source_and_timestamp(self):
        with self.assertRaises(ValueError):
            BriefingEntry("沒有來源的趨勢")

    def test_html_escapes_content(self):
        b = DailyBriefing(date="2026-12-12", sections={
            "major_news": [BriefingEntry("<script>x</script>", "媒體A", TS)]})
        page = b.render_html()
        self.assertNotIn("<script>x</script>", page)
        self.assertIn("&lt;script&gt;", page)


class BriefingRoutingTest(unittest.TestCase):
    def setUp(self):
        self.router = RuleRouter(load_routing_config("routing.json"))

    def route(self, text, mentioned=False):
        return self.router.route(RouteInput(
            text=text, group_id="G1", user_id="U1", mentioned=mentioned))

    def test_trigger_words_route_news_first_fixed_order(self):
        for text in ("給我今天的簡報", "今日新聞整理一下", "整理今天的重點"):
            d = self.route(text)
            self.assertEqual(d.intent, "daily_briefing", text)
            self.assertEqual(d.roles, ["news_editor", "fundamental",
                                       "technical", "macro"], text)
            self.assertTrue(d.needs_approval)

    def test_mention_plus_organize_triggers(self):
        d = self.route("@胖橘小幫手 幫我整理一下", mentioned=True)
        self.assertEqual(d.intent, "daily_briefing")
        self.assertEqual(d.roles[0], "news_editor")

    def test_command_briefing(self):
        d = self.route("/簡報")
        self.assertEqual(d.roles[0], "news_editor")

    def test_news_keyword_routes_to_news_editor(self):
        d = self.route("剛剛那則快訊是真的嗎")
        self.assertIn("news_editor", d.roles)

    def test_chatter_still_context_only(self):
        d = self.route("午餐吃什麼")
        self.assertEqual(d.roles, [])


if __name__ == "__main__":
    unittest.main()
