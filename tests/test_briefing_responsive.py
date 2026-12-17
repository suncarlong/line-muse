"""簡報頁收折爆版回歸測試（owner 2026-12-15）。

手機寬度下：專家細節 summary 的職責標籤過長、長英文/網址、
巢狀收折 padding 疊加、KPI 與圖表都不得把版面撐出畫面。
"""
import unittest

from backend.news import BriefingEntry, DailyBriefing


def _page():
    briefing = DailyBriefing(
        date="2026-12-15",
        sections={"major_news": [BriefingEntry(
            text="Supercalifragilisticexpialidocious" * 4
                 + " https://example.com/" + "a" * 80,
            source="來源", timestamp="2026-12-15T10:00:00+08:00")]},
        experts=[{"name": "新聞宏觀專家",
                  "duty": "重大新聞／重要發言／美元利率匯率",
                  "advice": "建議", "summary": "細節" * 50}],
        macro=[{"label": "十年期美債殖利率", "value": "4.859%",
                "pct": -0.49}],
        charts=[("加權指數日K趨勢圖",
                 '<svg viewBox="0 0 680 300" width="100%" '
                 'style="max-width:680px"></svg>', "註")])
    return briefing.render_html()


class ResponsiveCssTest(unittest.TestCase):
    def test_no_horizontal_overflow_rules(self):
        page = _page()
        for rule in ("box-sizing:border-box",
                     "overflow-x:hidden",
                     "overflow-wrap:anywhere",
                     "word-break:break-word",
                     "@media (max-width:480px)"):
            self.assertIn(rule, page)

    def test_fold_summary_can_shrink_and_wrap(self):
        page = _page()
        # 標題與右側標籤都可縮小換行，箭頭固定不被擠出
        self.assertIn(".fold-title{", page)
        self.assertIn("flex:1 1 auto;min-width:0", page)
        self.assertIn("flex:0 1 auto;min-width:0", page)
        self.assertNotIn("white-space:nowrap", page)

    def test_nested_fold_and_kpi_and_chart_adaptive(self):
        page = _page()
        self.assertIn(".fold-body .fold{", page)
        self.assertIn("li>details{", page)
        self.assertIn("flex:1 1 96px;min-width:0", page)
        self.assertIn(".chart svg,img,svg{max-width:100%", page)
        self.assertIn("overflow-x:auto", page)  # 圖表/表格容器


if __name__ == "__main__":
    unittest.main()
