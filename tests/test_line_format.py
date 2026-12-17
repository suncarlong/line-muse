"""LINE 排版：避免數字被誤判電話連結、區塊留白、連結獨立一行。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from backend.line_format import sanitize_line_text, short_date
from backend.responder import briefing_summary_text, format_section
from backend.stocks import format_stock_query


class TestLineFormat(unittest.TestCase):
    def test_index_numbers_and_date_not_phone_like(self):
        text = sanitize_line_text(
            "加權指數收 36,814.39，-2,065.73 點（-5.31%），"
            "最近交易日 2026-12-11")
        self.assertIn("36814", text)
        self.assertIn("-2065.7", text)
        self.assertIn("12/11", text)
        self.assertNotIn("36,814.39", text)
        self.assertNotIn("2,065.73", text)
        self.assertNotIn("2026-12-11", text)

    def test_url_preserved(self):
        url = "https://your-relay.example.workers.dev/briefing"
        self.assertEqual(sanitize_line_text(f"完整簡報\n{url}"),
                         f"完整簡報\n{url}")
        self.assertEqual(short_date("2026-12-11T13:30:00+08:00"), "12/11")

    def test_briefing_summary_layout_and_length(self):
        data = {
            "date": "2026-12-12",
            "summary": {"text": "重點" * 200, "instruments": ["TXF"],
                        "severity": "high"},
            "sections": {
                "major_news": [
                    {"text": "新聞" * 100, "source": "CNBC",
                     "timestamp": "2026-12-12T18:00:00+08:00"}
                    for _ in range(3)],
                "index_trend": [
                    {"text": "加權指數收 36,814.39，-2,065.73 點，"
                             "最近交易日 2026-12-11",
                     "source": "TWSE",
                     "timestamp": "2026-12-11T13:30:00+08:00"}],
            },
            "url": "https://your-relay.example.workers.dev/briefing",
        }
        text, _ = briefing_summary_text(data)
        self.assertIn("■ 主席收斂結論", text)  # 收斂版：明細收進完整簡報
        self.assertNotIn("■ 重大新聞", text)
        self.assertIn("■ 完整簡報\nhttps://your-relay.example.workers.dev/briefing",
                      text)
        self.assertIn("\n\n", text)
        self.assertNotIn("36,814.39", text)
        self.assertNotIn("2026-12-11", text)
        self.assertLess(len(text), 1100)

    def test_section_and_stock_layout(self):
        data = {
            "date": "2026-12-12",
            "sections": {"index_trend": [{
                "text": "櫃買指數收 300.25，-10.50 點，最近交易日 2026-12-11",
                "source": "TPEx", "timestamp": "2026-12-11T13:30:00+08:00",
                "highlight": "日K結構"}]},
            "url": "https://your-relay.example.workers.dev/briefing",
        }
        text, _ = format_section(data, "index_trend")
        self.assertTrue(text.startswith("■ 指數趨勢（日K）｜12/12\n\n"))
        self.assertIn("來源：TPEx｜12/11 13:30", text)
        self.assertIn("■ 完整簡報\nhttps://", text)

        stock = format_stock_query({
            "code": "2330", "market": "上市", "price": 2010.0,
            "timestamp": "2026-12-11T00:00:00+00:00",
            "alignment": "空頭排列",
            "mas": {20: 2167.5, 40: 2256.5, 200: 2258.88},
            "position": {20: "下", 40: "下", 200: "下"},
        })
        self.assertIn("■ 2330 台積電（上市）日K\n\n收盤：2010｜12/11", stock)
        self.assertNotIn("2,010", stock)
        self.assertNotIn("2026-12-11", stock)


if __name__ == "__main__":
    unittest.main()
