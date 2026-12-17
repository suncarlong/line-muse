"""台股股號↔中文名稱對照表（owner 2026-12-13）。"""
import json
import os
import unittest

from backend.router import RouteInput, RuleRouter
from backend.stock_names import (annotate_codes, find_by_name,
                                 find_by_prefix, label, name_of)
from backend.stocks import format_stock_query


class StockNamesTest(unittest.TestCase):
    def test_known_codes(self):
        self.assertEqual(name_of("2330"), "台積電")
        self.assertEqual(label("2330"), "2330 台積電")
        self.assertTrue(name_of("6488"))  # 上櫃：環球晶

    def test_unknown_code_falls_back(self):
        self.assertEqual(name_of("9999"), "")
        self.assertEqual(label("9999"), "9999")

    def test_table_size_and_meta(self):
        path = os.path.join(os.path.dirname(__file__), "..",
                            "backend", "stock_names.json")
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertGreater(data["meta"]["total"], 1500)
        self.assertIn("上市", data["meta"]["counts"])
        self.assertIn("上櫃", data["meta"]["counts"])

    def test_reverse_lookup(self):
        self.assertEqual(find_by_name("台積電"), [("2330", "台積電")])
        self.assertEqual(find_by_name("不存在的公司"), [])
        self.assertGreater(len(find_by_name("台")), 1)

    def test_router_name_query(self):
        r = RuleRouter()
        for text in ("台積電", "/查 台積電", "查台積電"):
            d = r.route(RouteInput(text=text, group_id="g", user_id="u"))
            self.assertEqual(d.intent, "stock_query:2330", text)
        d = r.route(RouteInput(text="/查 台", group_id="g", user_id="u"))
        self.assertEqual(d.intent, "stock_candidates")
        d = r.route(RouteInput(text="今天天氣不錯", group_id="g",
                               user_id="u"))
        self.assertNotEqual(d.intent, "stock_candidates")

    def test_bare_short_name_unique_prefix(self):
        # owner 2026-12-16：期貨群裸打「訊達」沒回覆——對照表是
        # 「訊達電腦」，舊邏輯裸打只認完全相同，判無意圖不建任務。
        self.assertEqual(find_by_prefix("訊達"), [("6140", "訊達電腦")])
        self.assertEqual(find_by_prefix("電腦"), [])  # 通用詞尾不算
        r = RuleRouter()
        cases = {"訊達": "stock_query:6140",   # 簡稱唯一前綴
                 "訊達電腦": "stock_query:6140",  # 完全相同
                 "國泰": "stock_query:2882",   # 國泰金
                 "台積": "stock_query:2330",   # 台股優先於 ADR
                 "查訊達": "stock_query:6140"}
        for text, intent in cases.items():
            d = r.route(RouteInput(text=text, group_id="g", user_id="u"))
            self.assertEqual(d.intent, intent, text)
            self.assertFalse(d.needs_approval, text)
        # 閒聊不誤觸：通用詞、多筆對應不猜、句子不觸發
        for text in ("電腦", "永豐", "第一", "謝謝", "今天天氣不錯",
                     "訊達電腦壞了", "台"):
            d = r.route(RouteInput(text=text, group_id="g", user_id="u"))
            self.assertNotIn("stock", d.intent, text)
        # 帶「查」的多筆仍回候選不猜
        d = r.route(RouteInput(text="查永豐", group_id="g", user_id="u"))
        self.assertEqual(d.intent, "stock_candidates")

    def test_format_title_has_name(self):
        result = {"code": "2330", "market": "上市", "price": 2010.0,
                  "timestamp": "2026-12-11T05:30:00+00:00",
                  "alignment": "空頭排列",
                  "mas": {20: 2167.5, 40: 2256.5, 200: 2258.88},
                  "position": {20: "下", 40: "下", 200: "下"}}
        self.assertIn("■ 2330 台積電（上市）日K",
                      format_stock_query(result))

    def test_annotate_briefing_codes(self):
        out = annotate_codes("2330 漲停，2454跟漲，2026年展望，9999 無名")
        self.assertIn("2330 台積電", out)
        self.assertIn("2454 聯發科", out)
        self.assertIn("2026年", out)
        self.assertNotIn("9999 ", out.replace("9999 無名", ""))
        # 已有名稱不重複補
        self.assertEqual(annotate_codes("2330 台積電"), "2330 台積電")


if __name__ == "__main__":
    unittest.main()
