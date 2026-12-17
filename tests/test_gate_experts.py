"""整合前濾網＋專家專業分析＋台北時間（owner 2026-12-15 截圖修正）。"""
import unittest
from datetime import datetime, timedelta, timezone

from backend.experts import run_experts
from backend.gate import gate_sections, sanitize_external
from backend.line_format import short_datetime
from backend.news import BriefingEntry

TPE = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 15, 11, 0, tzinfo=TPE)


def entry(text, ts, source="來源", tags=None, highlight=""):
    return BriefingEntry(text=text, source=source, timestamp=ts,
                         tags=tags or [], highlight=highlight)


class GateTest(unittest.TestCase):
    def test_stale_and_eng_error_dropped_with_reason(self):
        sections = {"index_trend": [
            entry("加權指數盤中 36,213，-2.20%", "2026-12-15T10:56:00+08:00"),
            entry("舊資料 12/6", "2026-12-06T13:30:00+08:00"),
            entry("⚠ TAIFEX DailyMarketReportFut failed: IncompleteRead",
                  "2026-12-15T10:55:00+08:00"),
        ]}
        out, dropped = gate_sections(sections, NOW)
        self.assertEqual(len(out["index_trend"]), 1)
        self.assertEqual(len(dropped), 2)
        self.assertTrue(all(d["reason"] for d in dropped))

    def test_sanitize_external_no_eng(self):
        t = sanitize_external("期交所每日行情抓不到：TAIFEX failed: IncompleteRead(1 bytes read)")
        self.assertNotIn("IncompleteRead", t)
        self.assertNotIn("failed", t)

    def test_taipei_time_conversion(self):
        # Yahoo UTC 21:53 = 台北隔日 05:53，不可原樣顯示
        self.assertEqual(short_datetime("2026-12-14T21:53:31+00:00"),
                         "12/15 05:53")
        self.assertEqual(short_datetime("2026-12-15T10:50:00+08:00"),
                         "12/15 10:50")


class ExpertsProfessionalTest(unittest.TestCase):
    def _sections(self):
        return {
            "major_news": [entry("費半重挫逾3%", "2026-12-15T06:39:00+08:00")],
            "index_trend": [
                entry("加權指數盤中 36,213，-814 點（-2.20%）",
                      "2026-12-15T10:56:00+08:00", tags=["台股", "指數"],
                      highlight="日K結構：空頭排列，指數在20MA之下／40MA之下／200MA之下"),
                entry("櫃買指數盤中 282，-1.65%",
                      "2026-12-15T10:56:00+08:00", tags=["台股", "指數"]),
                entry("台指期近月全日盤最新 36,260，-2.27%，日盤",
                      "2026-12-15T10:56:00+08:00", tags=["台股", "台指期"]),
                entry("S&P 500 6,985，-1.15%", "2026-12-14T21:53:00+00:00",
                      tags=["美股", "指數"]),
                entry("Nasdaq 綜合 23,309，-1.18%", "2026-12-14T22:15:00+00:00",
                      tags=["美股", "指數"]),
                entry("道瓊工業 48,500，-1.01%", "2026-12-14T21:53:00+00:00",
                      tags=["美股", "指數"]),
                entry("美元指數 105.96，+0.03%", "2026-12-15T02:46:00+00:00",
                      tags=["美元", "匯率"]),
                entry("美元兌台幣 33.09，+0.15%", "2026-12-15T02:56:00+00:00",
                      tags=["匯率", "台幣"]),
            ],
            "tw_industry": [entry("半導體趨勢成立", "2026-12-15T10:09:00+08:00")],
            "us_industry": [entry("熱門產業 AI（XLK -1.85%）",
                                  "2026-12-15T08:30:00+08:00")],
            "cross_market": [entry("AI跨市場對照：台股平均 -2.44%",
                                   "2026-12-15T10:55:00+08:00")],
        }

    def test_experts_use_numbers_not_platitudes(self):
        out = {e["role"]: e for e in run_experts(self._sections(), [], [])}
        self.assertIn("-2.20%", out["tw_industry"]["summary"])
        self.assertIn("不接刀", out["tw_industry"]["advice"])
        self.assertIn("外資匯出", out["news_macro"]["summary"])
        self.assertIn("20MA", out["technical"]["advice"])
        self.assertIn("恐慌", out["risk"]["summary"])
        for e in out.values():
            self.assertNotIn("先看重要發言是否改變", e["advice"])
            self.assertNotIn("分開看，夜盤方向只當開盤參考", e["advice"])


if __name__ == "__main__":
    unittest.main()
