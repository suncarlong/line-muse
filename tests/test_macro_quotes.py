"""美元指數/十年期美債/美元兌日圓/美元兌台幣（owner 2026-12-13）。"""
import unittest
from unittest.mock import patch

from backend import sources
from backend.flex import briefing_flex, section_flex
from backend.news import DailyBriefing


def _fake_quote(symbol):
    data = {
        "DX-Y.NYB": {"close": 105.493, "pct": -0.17, "points": -0.177,
                     "timestamp": "2026-12-11T21:59:59+00:00"},
        "%5ETNX": {"close": 4.883, "pct": -0.93, "points": -0.046,
                   "timestamp": "2026-12-11T19:59:55+00:00"},
        "JPY=X": {"close": 161.37, "pct": 0.17, "points": 0.276,
                  "timestamp": "2026-12-11T21:59:47+00:00"},
    }
    if symbol not in data:
        raise RuntimeError("boom")
    return data[symbol]


class MacroQuotesTest(unittest.TestCase):
    def test_four_items_with_plain_labels_and_per_item_failure(self):
        with patch.object(sources, "_yahoo_quote", _fake_quote):
            out = sources.macro_quotes()
        self.assertEqual([q["name"] for q in out],
                         ["美元指數", "十年期美債殖利率",
                          "美元兌日圓", "美元兌台幣"])
        self.assertEqual(out[0]["close"], 105.493)
        self.assertEqual(out[1]["kind"], "yield")
        self.assertIn("error", out[3])  # 單項失敗不整批掛

    def test_panel_top_metrics_red_green_and_no_data(self):
        b = DailyBriefing(date="2026-12-13", macro=[
            {"label": "美元指數", "value": "105.49", "pct": -0.17},
            {"label": "美元兌日圓", "value": "161.37", "pct": 0.17},
            {"label": "美元兌台幣", "value": "資料不足", "pct": None}])
        html = b.render_html()
        self.assertIn('<b class="down">105.49</b>', html)
        self.assertIn('<b class="up">161.37</b>', html)
        self.assertIn("美元兌台幣", html)
        self.assertIn("資料不足", html)

    def test_index_card_shows_macro_entries_colored(self):
        entries = [{"text": f"指數{i} 100，+1.00 點（+1.00%）",
                    "source": "s", "timestamp": "2026-12-11T00:00:00+00:00",
                    "tags": [], "highlight": ""} for i in range(5)]
        entries.append({
            "text": "美元兌台幣 33.043，+0.044（+0.13%）",
            "source": "Yahoo Finance 公開行情",
            "timestamp": "2026-12-11T22:21:25+00:00",
            "tags": ["匯率", "台幣"], "highlight": "台幣強弱"})
        data = {"date": "2026-12-13",
                "sections": {"index_trend": entries}}
        card = section_flex(data, "index_trend", "指數趨勢", limit=12)
        texts = str(card)
        self.assertIn("美元兌台幣", texts)
        self.assertIn("#e5534b", texts)  # 紅漲

    def test_briefing_card_macro_line(self):
        data = {"date": "2026-12-13", "summary": {"text": "重點"},
                "sections": {"major_news": [], "index_trend": [
                    {"text": "加權指數收 36,814.39，-2,065.73 點（-5.31%）",
                     "tags": ["台股"]},
                    {"text": "美元指數 105.49，-0.18 點（-0.17%）",
                     "tags": ["美元", "匯率"]},
                    {"text": "十年期美債殖利率 4.883%，較前一交易日 "
                             "-0.046 個百分點（-0.93%）",
                     "tags": ["美債", "利率"]}]}}
        texts = str(briefing_flex(data))
        self.assertIn("美元指數 105.49（-0.17%）", texts)
        self.assertIn("十年期美債殖利率 4.883%（-0.93%）", texts)


if __name__ == "__main__":
    unittest.main()
