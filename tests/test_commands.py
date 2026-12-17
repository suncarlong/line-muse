import unittest

from backend.router import RouteInput, RuleRouter, help_text, load_routing_config


class CommandSetTest(unittest.TestCase):
    def setUp(self):
        self.router = RuleRouter(load_routing_config("routing.json"))

    def route(self, text, mentioned=False):
        return self.router.route(RouteInput(
            text=text, group_id="G1", user_id="U1", mentioned=mentioned))

    def test_all_commands_route_and_approval(self):
        cases = {
            "/簡報": ("daily_briefing",
                      ["news_editor", "fundamental", "technical", "macro"], True),
            "/新聞": ("news_digest", ["news_editor"], False),
            "/台股": ("tw_trend", ["fundamental", "technical"], False),
            "/美股": ("us_trend", ["macro", "fundamental"], False),
            "/對照": ("cross_market", ["macro", "technical"], False),
            "/指數": ("index_trend", ["technical"], False),
            "/摘要": ("group_summary", ["news_editor", "chairman"], True),
            "/風險": ("risk_review", ["risk", "devils_advocate"], True),
            "/幫助": ("command_help", ["chairman"], False),
            "/批准": ("approve_pending", ["chairman"], False),
            "/拒絕": ("reject_pending", ["chairman"], False),
        }
        for text, (intent, roles, approval) in cases.items():
            d = self.route(text)
            self.assertEqual(d.intent, intent, text)
            self.assertEqual(d.roles, roles, text)
            self.assertEqual(d.needs_approval, approval, text)

    def test_stock_query_command_and_bare_code(self):
        for text in ("/查 2330", "2330"):
            d = self.route(text)
            self.assertEqual(d.intent, "stock_query:2330", text)
            self.assertEqual(d.roles, ["technical"], text)
            self.assertFalse(d.needs_approval, text)

    def test_stock_query_missing_code_returns_usage(self):
        d = self.route("/查")
        self.assertEqual(d.intent, "command_help")
        self.assertIn("/查 <股號或代號>", d.reply_text)
        self.assertFalse(d.needs_approval)

    def test_unknown_command_returns_help_not_guess(self):
        d = self.route("/下單 2330")
        self.assertEqual(d.intent, "command_help")
        self.assertIn("/簡報", d.reply_text)
        self.assertIn("/幫助", d.reply_text)
        self.assertFalse(d.needs_approval)

    def test_help_lists_all_ten_commands(self):
        text = help_text()
        for cmd in ("/簡報", "/新聞", "/查", "/台股", "/美股",
                    "/對照", "/指數", "/摘要", "/風險", "/幫助"):
            self.assertIn(cmd, text)
        d = self.route("/幫助")
        self.assertEqual(d.reply_text, text)

    def test_bare_commands_without_slash(self):
        cases = {
            "簡報": "daily_briefing", "新聞": "news_digest",
            "台股": "tw_trend", "美股": "us_trend",
            "對照": "cross_market", "映射": "cross_market",
            "指數": "index_trend", "摘要": "group_summary",
            "風險": "risk_review", "幫助": "command_help",
            "新聞一下": "news_digest", "簡報一下": "daily_briefing",
        }
        for text, intent in cases.items():
            self.assertEqual(self.route(text).intent, intent, text)
        for text in ("查 2330", "查2330", "查台積電"):
            self.assertEqual(self.route(text).intent,
                             "stock_query:2330", text)
        for text in ("查 AAPL", "AAPL"):
            self.assertEqual(self.route(text).intent,
                             "us_stock_query:AAPL", text)

    def test_bare_approve_reject_not_triggered(self):
        # 批准/拒絕維持斜線明確格式，避免閒聊誤觸。
        for text in ("批准", "拒絕"):
            self.assertNotIn(self.route(text).intent,
                             ("approve_pending", "reject_pending"), text)
        self.assertEqual(self.route("/批准").intent, "approve_pending")
        self.assertEqual(self.route("/拒絕").intent, "reject_pending")

    def test_chatter_mentioning_command_not_triggered(self):
        command_intents = {"daily_briefing", "news_digest", "tw_trend",
                           "us_trend", "cross_market", "index_trend",
                           "group_summary", "risk_review", "command_help"}
        for text in ("我看完簡報了", "他說台股不錯", "查天氣",
                     "這則新聞我看過了", "午餐吃什麼"):
            self.assertNotIn(self.route(text).intent,
                             command_intents, text)

    def test_help_shows_bare_and_slash_forms(self):
        text = help_text()
        self.assertIn("不用斜線", text)
        self.assertIn("簡報（或 /簡報）", text)
        self.assertIn("/批准", text)

    def test_natural_language_triggers_retained(self):
        self.assertEqual(self.route("給我簡報").intent, "daily_briefing")
        self.assertEqual(self.route("今日新聞").intent, "daily_briefing")
        self.assertTrue(self.route("簡報").needs_approval)


if __name__ == "__main__":
    unittest.main()
