"""Flex 卡片結構 + 對外文字平實化（無工程術語）。"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from backend.flex import briefing_flex, help_flex, section_flex, stock_flex
from backend.responder import briefing_summary_text, format_section
from backend.router import DEFAULT_ROUTING, help_text

BANNED = ["去重", "事件流", "映射", "管線", "快取", "路由", "RAG", "MCP",
          "心跳", "佇列", "濾網", "判定", "彙整", "權杖", "板塊"]

DATA = {
    "date": "2026-12-12",
    "summary": {"text": "今日整理 65 則重要新聞。最值得注意：Fed 發言",
                "instruments": ["TXF", "黃金"], "severity": "high"},
    "sections": {
        "major_news": [{"text": "重大新聞一（另有 1 則相同新聞已合併：CNBC）",
                        "source": "CNBC",
                        "timestamp": "2026-12-12T18:00:00+08:00",
                        "highlight": "重點"}],
        "index_trend": [{"text": "加權指數收 36,814.39，-2,065.73 點"
                                 "（-5.31%），最近交易日 2026-12-11",
                         "source": "TWSE",
                         "timestamp": "2026-12-11T13:30:00+08:00",
                         "highlight": ""}],
    },
    "url": "https://your-relay.example.workers.dev/briefing",
}


def assert_bubble(case, message):
    case.assertEqual(message["type"], "flex")
    case.assertTrue(message["altText"])
    case.assertLessEqual(len(message["altText"]), 400)
    contents = message["contents"]
    case.assertEqual(contents["type"], "bubble")
    case.assertIn("header", contents)
    case.assertIn("body", contents)
    json.dumps(message, ensure_ascii=False)  # 可序列化


class TestFlex(unittest.TestCase):
    def test_briefing_card_button_and_color(self):
        message = briefing_flex(DATA)
        assert_bubble(self, message)
        payload = json.dumps(message, ensure_ascii=False)
        self.assertIn("查看完整簡報", payload)
        self.assertIn("https://your-relay.example.workers.dev/briefing", payload)
        self.assertIn("#3fb950", payload)  # 指數下跌綠色（台股慣例）
        self.assertIn("36814", payload)
        self.assertNotIn("36,814.39", payload)
        self.assertNotIn("2026-12-11", payload)

    def test_briefing_link_double_insurance_without_url(self):
        # 上傳斷連曾讓 url 被清空，卡片按鈕與文字網址一起消失；
        # 固定網址雙保險：data 沒帶 url 也要有按鈕＋獨立一行網址。
        data = dict(DATA, url="")
        for message in (briefing_flex(data),
                        section_flex(data, "major_news", "今日重大新聞")):
            payload = json.dumps(message, ensure_ascii=False)
            self.assertIn("查看完整簡報", payload)
            self.assertIn("your-relay.example.workers.dev/briefing", payload)
        summary, _ = briefing_summary_text(data)
        section, _ = format_section(data, "major_news")
        for text in (summary, section):
            self.assertIn("■ 完整簡報\nhttps://your-relay.example"
                          ".workers.dev/briefing", text)

    def test_section_stock_help_cards(self):
        assert_bubble(self, section_flex(DATA, "major_news", "今日重大新聞"))
        stock = stock_flex({
            "code": "2330", "market": "上市", "price": 2010.0,
            "timestamp": "2026-12-11T00:00:00+00:00",
            "alignment": "空頭排列",
            "mas": {20: 2167.5, 40: 2256.5, 200: 2258.88},
            "position": {20: "下", 40: "下", 200: "下"}})
        assert_bubble(self, stock)
        self.assertIn("✗在下", json.dumps(stock, ensure_ascii=False))
        help_card = help_flex(DEFAULT_ROUTING["commands"])
        assert_bubble(self, help_card)
        self.assertIn("對照", json.dumps(help_card, ensure_ascii=False))

    def test_external_text_no_engineering_terms(self):
        summary, _ = briefing_summary_text(DATA)
        section, _ = format_section(DATA, "major_news")
        for text in (summary, section, help_text(),
                     json.dumps(briefing_flex(DATA), ensure_ascii=False),
                     json.dumps(help_flex(DEFAULT_ROUTING["commands"]),
                                ensure_ascii=False)):
            for word in BANNED:
                self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()
