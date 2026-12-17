"""專家指令＋資訊收斂（owner 2026-12-15）。"""
import unittest

from backend.experts import chairman_conclusion, run_experts
from backend.flex import briefing_flex, experts_flex
from backend.news import BriefingEntry, DailyBriefing, NewsItem, dedupe_news
from backend.responder import briefing_summary_text, format_experts
from backend.router import RouteInput, RuleRouter, help_text, load_routing_config

TS = "2026-12-15T08:00:00+08:00"


def entry(text, tags=None, highlight=""):
    return BriefingEntry(text=text, source="測試來源", timestamp=TS,
                         tags=tags or [], highlight=highlight)


def sample_sections():
    return {
        "major_news": [entry("輝達晶片出口管制擴大，半導體股承壓",
                             ["美股", "半導體"])],
        "tw_industry": [entry("半導體趨勢成立：多則新聞印證", ["台股"])],
        "index_trend": [
            entry("加權指數收 37,028.17，+213.78 點（+0.58%）",
                  ["台股", "指數"], "日K結構：糾結"),
            entry("美元指數 105.49，-0.18 點（-0.17%）",
                  ["美元", "匯率"])],
        "us_industry": [entry("AI 熱門板塊上漲，代表股同向", ["美股"])],
        "cross_market": [entry("半導體跨市場對照：台股平均 -1%", ["跨市場"])],
    }


def sample_data():
    sections = sample_sections()
    experts = run_experts(sections, [], [])
    dict_sections = {k: [{"text": e.text, "source": e.source,
                          "timestamp": e.timestamp, "tags": e.tags,
                          "highlight": e.highlight} for e in v]
                     for k, v in sections.items()}
    return {"date": "2026-12-15", "summary": {"text": "今日整理 10 則",
            "severity": "high", "instruments": ["TXF"], "reasons": []},
            "sections": dict_sections, "experts": experts,
            "conclusion": chairman_conclusion(sections, experts, {}),
            "url": "https://your-relay.example.workers.dev/briefing"}


class ExpertsCommandTest(unittest.TestCase):
    def setUp(self):
        self.router = RuleRouter(load_routing_config("routing.json"))

    def route(self, text):
        return self.router.route(RouteInput(
            text=text, group_id="G1", user_id="U1"))

    def test_bare_and_slash_all_experts(self):
        for text in ("專家", "/專家", "專家一下"):
            d = self.route(text)
            self.assertEqual(d.intent, "experts_view", text)
            self.assertFalse(d.needs_approval, text)

    def test_single_expert(self):
        cases = {"專家 台股": "experts_view:tw_industry",
                 "專家 風險": "experts_view:risk",
                 "/專家 美股": "experts_view:us_industry",
                 "專家技術均線": "experts_view:technical",
                 "專家 新聞宏觀": "experts_view:news_macro"}
        for text, intent in cases.items():
            self.assertEqual(self.route(text).intent, intent, text)

    def test_unknown_expert_and_chatter_not_guessed(self):
        self.assertEqual(self.route("/專家 天氣").intent, "command_help")
        self.assertNotEqual(self.route("專家說台股會漲").intent,
                            "experts_view")
        self.assertNotIn("experts_view",
                         self.route("我問過專家了").intent)

    def test_help_lists_experts(self):
        self.assertIn("專家（或 /專家）", help_text())
        self.assertIn("專家 台股", help_text())

    def test_experts_text_and_card(self):
        data = sample_data()
        text, _ = format_experts(data)
        self.assertIn("五專家觀點", text)
        for name in ("新聞宏觀專家", "台股產業專家", "美股產業專家",
                     "技術均線專家", "風險專家"):
            self.assertIn(name, text)
        single, _ = format_experts(data, "risk")
        self.assertIn("風險專家", single)
        self.assertNotIn("台股產業專家", single)
        self.assertIn("風險專家", str(experts_flex(data, "risk")))


class ConvergenceTest(unittest.TestCase):
    def test_chairman_conclusion_shape(self):
        sections = sample_sections()
        experts = run_experts(sections, [], [])
        c = chairman_conclusion(sections, experts, {})
        self.assertIn("輝達", c["headline"])
        self.assertEqual(len(c["points"]), 3)
        self.assertTrue(c["risk"])

    def test_html_conclusion_top_experts_one_line_secondary_folded(self):
        sections = sample_sections()
        sections["major_news"] += [
            entry(f"次要新聞{i}", ["全球"]) for i in range(7)]
        experts = run_experts(sections, [], [])
        b = DailyBriefing(
            date="2026-12-15", sections=sections, experts=experts,
            conclusion=chairman_conclusion(sections, experts, {}),
            summary={"text": "今日整理 10 則", "severity": "high",
                     "instruments": ["TXF"], "reasons": ["政策"]},
            macro=[{"label": "美元指數", "value": "105.49", "pct": -0.17}],
            generated_at=TS)
        html = b.render_html()
        self.assertLess(html.index("主席收斂結論"),
                        html.index("五專家一句建議"))
        self.assertLess(html.index("五專家一句建議"),
                        html.index("指標總覽"))
        self.assertIn("今日一句話", html)
        self.assertIn("三個重點", html)
        self.assertIn("一個風險", html)
        self.assertIn("細節", html)          # 專家細節收折
        self.assertIn("其餘次要資訊", html)  # 次要新聞收折
        self.assertNotIn('<details class="fold" open>', html)

    def test_text_and_card_converged(self):
        data = sample_data()
        text, _ = briefing_summary_text(data)
        self.assertIn("主席收斂結論", text)
        self.assertIn("五專家一句建議", text)
        self.assertNotIn("■ 重大新聞", text)
        card = str(briefing_flex(data))
        self.assertIn("主席收斂結論", card)
        self.assertIn("五專家一句建議", card)
        self.assertIn("一個風險", card)

    def test_same_event_merged_different_event_kept(self):
        items = [
            NewsItem(title="輝達晶片出口管制擴大至中國市場",
                     source="A", published_at=TS, authority=2),
            NewsItem(title="美國擴大輝達晶片出口限制，管制再升級",
                     source="B", published_at=TS, authority=2),
            NewsItem(title="輝達財報優於預期，營收創新高",
                     source="C", published_at=TS, authority=2),
        ]
        out = dedupe_news(items)
        self.assertEqual(len(out), 2)
        self.assertEqual(max(i.duplicate_count for i in out), 1)


if __name__ == "__main__":
    unittest.main()
