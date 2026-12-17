"""台指期近月全日盤（owner 2026-12-15 定案）：日盤+夜盤整合、標最新
時段、與加權分開列。來源期交所 openapi DailyMarketReportFut。"""
import json
import unittest
from unittest.mock import patch

from backend import sources
from backend.data_adapters import DataUnavailable
from backend.flex import briefing_flex

ROWS = [
    {"Date": "20261214", "Contract": "TX", "ContractMonth(Week)": "202612",
     "Last": "37066", "Change": "544", "%": "1.49%", "Volume": "116120",
     "TradingSession": "一般"},
    {"Date": "20261214", "Contract": "TX", "ContractMonth(Week)": "202612",
     "Last": "37301", "Change": "779", "%": "2.13%", "Volume": "45089",
     "TradingSession": "盤後"},
    {"Date": "20261214", "Contract": "TX", "ContractMonth(Week)": "202701",
     "Last": "37491", "Change": "818", "%": "2.23%", "Volume": "823",
     "TradingSession": "盤後"},
    {"Date": "20261214", "Contract": "TX",
     "ContractMonth(Week)": "202612/202701",
     "Last": "150", "Change": "-", "%": "-", "Volume": "41",
     "TradingSession": "盤後"},
]


class TxFuturesTest(unittest.TestCase):
    def test_daily_attribution_night_before_day(self):
        # 盤後歸屬次一交易日：Date 12/14 盤後是 12/11 夜盤，
        # 在 12/14 日盤之前，最新是日盤 37066 不是夜盤 37301
        with patch.object(sources, "_fetch",
                          return_value=json.dumps(ROWS).encode()):
            tx = sources._tx_futures_daily()
        self.assertEqual(tx["contract_month"], "202612")
        self.assertEqual(tx["latest_session"], "日盤")
        self.assertEqual(tx["latest"]["last"], 37066)
        self.assertEqual(tx["night"]["last"], 37301)
        self.assertEqual(tx["date"], "2026-12-14")

    def test_mis_latest_night_quote(self):
        # owner 截圖 12/15 07:22 夜盤 36630 -474 為最新
        day = None
        night = {"date": "2026-12-15", "time": "04:59",
                 "datetime": "2026-12-15T04:59:58", "last": 36630.0,
                 "change": -474.0, "pct": -1.28, "volume": None,
                 "contract_month": "202612"}
        with patch.object(sources, "_tx_mis_quote",
                          side_effect=[day, night]), \
                patch.object(sources, "_tx_cnyes_quote",
                             return_value=None), \
                patch.object(sources, "_tx_futures_daily",
                             side_effect=DataUnavailable("daily down")):
            tx = sources.tx_futures()
        self.assertEqual(tx["latest_session"], "夜盤")
        self.assertEqual(tx["latest"]["last"], 36630)
        self.assertEqual(tx["source"], "mis")

    def test_cnyes_backup_taipei_time_and_session(self):
        # 鉅亨備援：epoch 換 Asia/Taipei，10:46 屬日盤
        import datetime as _dt
        tz = _dt.timezone(_dt.timedelta(hours=8))
        epoch = _dt.datetime(2026, 12, 15, 10, 46, 46, tzinfo=tz).timestamp()
        payload = {"data": [{"6": 36243.0, "11": -861.0, "56": -2.32,
                             "200007": epoch}]}
        class Resp:
            def read(self):
                return json.dumps(payload).encode()
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
        with patch.object(sources.urllib.request, "urlopen",
                          return_value=Resp()):
            name, q = sources._tx_cnyes_quote()
        self.assertEqual(name, "日盤")
        self.assertEqual((q["date"], q["time"]), ("2026-12-15", "10:46"))
        self.assertEqual(q["last"], 36243)
        # 夜盤時段歸屬（台北時間）
        for hh, expect in [(16, "夜盤"), (2, "夜盤"), (10, "日盤")]:
            self.assertEqual(
                sources._tx_session_name(_dt.datetime(2026, 12, 15, hh)),
                expect)

    def test_cnyes_used_when_mis_down_newest_wins(self):
        # mis 520 全掛、每日彙總舊資料，鉅亨今日報價為最新
        cnyes = ("日盤", {"date": "2026-12-15", "time": "10:46",
                           "datetime": "2026-12-15T10:46:46",
                           "last": 36243.0, "change": -861.0,
                           "pct": -2.32, "volume": None,
                           "contract_month": ""})
        daily = {"contract_month": "202612",
                 "day": {"date": "2026-12-14",
                         "datetime": "2026-12-14T13:45:00",
                         "last": 37066.0, "change": 544.0, "pct": 1.49},
                 "night": None}
        with patch.object(sources, "_tx_mis_quote",
                          side_effect=DataUnavailable("520")), \
                patch.object(sources, "_tx_cnyes_quote",
                             return_value=cnyes), \
                patch.object(sources, "_tx_futures_daily",
                             return_value=daily):
            tx = sources.tx_futures()
        self.assertEqual(tx["source"], "cnyes")
        self.assertEqual(tx["latest"]["last"], 36243)
        self.assertEqual(tx["contract_month"], "202612")

    def test_day_only_and_failure(self):
        rows = [r for r in ROWS if r["TradingSession"] == "一般"]
        with patch.object(sources, "_fetch",
                          return_value=json.dumps(rows).encode()):
            tx = sources._tx_futures_daily()
        self.assertEqual(tx["latest_session"], "日盤")
        with patch.object(sources, "_fetch", side_effect=RuntimeError("x")):
            with self.assertRaises(DataUnavailable):
                sources._tx_futures_daily()

    def test_briefing_card_tx_line_separate_from_taiex(self):
        data = {"date": "2026-12-15", "summary": {"text": "重點"},
                "sections": {"major_news": [], "index_trend": [
                    {"text": "加權指數收 37,000，+500 點（+1.37%）",
                     "tags": ["台股", "指數"]},
                    {"text": "台指期近月（202612）全日盤最新 37,301，"
                             "+779 點（+2.13%），夜盤；日盤 37,066",
                     "tags": ["台股", "台指期", "期貨", "夜盤"]}]}}
        texts = str(briefing_flex(data))
        self.assertIn("台指期近月", texts)
        self.assertIn("夜盤", texts)


if __name__ == "__main__":
    unittest.main()
