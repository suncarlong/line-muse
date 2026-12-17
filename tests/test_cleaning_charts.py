import unittest

from backend.charts import (bar_chart, count_chart, funnel_chart, line_chart,
                            overlay_chart)
from backend.cleaning import (check_quote, clean_items, clean_text,
                              cross_check, cross_check_dated, fmt_taipei)
from backend.filters import (apply_filters, classify_stream, numeric_tags,
                             tag_item)
from backend.news import NewsItem, dedupe_news
from backend.trends import detect_tw_industry_trends

SINCE = "2026-12-11T00:00:00+08:00"


def item(title, authority=2, when="2026-12-12T01:00:00+00:00",
         market="TW", summary="", source="測試媒體"):
    return NewsItem(title=title, source=source, published_at=when,
                    market=market, authority=authority, summary=summary)


class CleaningTest(unittest.TestCase):
    def test_entity_and_whitespace(self):
        out, flags = clean_text("晶芯半導體（&#40644;石）有限公\r\n司  S&amp;P")
        self.assertNotIn("&#", out)
        self.assertNotIn("&amp;", out)
        self.assertNotIn("\r", out)
        self.assertTrue(flags["entity"])

    def test_time_to_taipei(self):
        cleaned, stats = clean_items([item("台積電營收創新高")])
        self.assertTrue(cleaned[0].published_at.endswith("+08:00"))
        self.assertEqual(stats.time_normalized, 1)
        self.assertEqual(fmt_taipei("2026-12-12T01:00:00+00:00"),
                         "2026-12-12 09:00（台北）")

    def test_quote_sanity(self):
        self.assertTrue(check_quote("S&P", 7066, 0, 0.28))      # 0點配%
        self.assertTrue(check_quote("X", 100, 5, 1.0))          # 不吻合
        self.assertTrue(check_quote("Y", 100, 20, 25.0))        # 異常幅度
        self.assertEqual(check_quote("加權", 36814, -2065, -5.31), [])
        self.assertTrue(cross_check("加權", 36814, 35000))
        self.assertEqual(cross_check("加權", 36814, 36820), [])

    def test_cross_check_dated_aligns_by_trade_date(self):
        # 證交所 2026-12-14 收 37,028.17（+0.58%）
        close, trade_date = 37028.17, "2026-12-14"
        # 同日一致：不警告
        self.assertEqual(cross_check_dated(
            "加權指數", close, trade_date,
            [("2026-12-11", 36814.39), ("2026-12-14", 37020.0)]), [])
        # 同日真的不一致（差 > 0.5%）：警告保留
        warnings = cross_check_dated(
            "加權指數", close, trade_date,
            [("2026-12-11", 36814.39), ("2026-12-14", 36000.0)])
        self.assertEqual(len(warnings), 1)
        self.assertIn("雙來源收盤不一致", warnings[0])
        # Yahoo 落後一個交易日（缺該日）：不拿前一交易日收盤誤報
        # （2026-12-15 簡報假警告回歸：37,028.17 vs 36,814.39 差 0.58%）
        self.assertEqual(cross_check_dated(
            "加權指數", close, trade_date,
            [("2026-12-10", 36500.0), ("2026-12-11", 36814.39)]), [])
        # 空序列也不警告、不炸
        self.assertEqual(cross_check_dated(
            "加權指數", close, trade_date, []), [])


class FilterFixTest(unittest.TestCase):
    def test_routine_announcements_dropped(self):
        kept, report = apply_filters([
            item("某公司(1234)重大訊息：本公司受邀參加法人說明會", authority=3),
            item("某公司(1234)重大訊息：公告召開股東臨時會", authority=3),
            item("某公司(1234)重大訊息：董事會決議捐贈事宜", authority=3),
            item("聯準會升息 通膨數據公布", market="US", authority=3),
        ], since=SINCE)
        titles = [k[0].title for k in kept]
        self.assertEqual(len(kept), 1)
        self.assertIn("聯準會", titles[0])
        routine = next(l for l in report.layers if l["layer"] == "routine")
        self.assertEqual(len(routine["dropped"]), 3)

    def test_classify_weighted_not_summary(self):
        # OpenAI 新聞不該因摘要有制裁字眼進地緣政治
        it = item("OpenAI announces GPT-6.3 Astra", market="US",
                  summary="chip export sanction debate continues")
        self.assertEqual(classify_stream(it), "資訊科技")
        # 法說會不進重要會議
        self.assertEqual(classify_stream(
            item("某公司召開法人說明會", authority=3)), "")

    def test_tag_no_misjudge(self):
        tag = tag_item(item("王道銀行(2897)重大訊息：澄清媒體報導",
                            authority=3, summary="1.事實發生日:115/12/11 獲利成長"))
        self.assertNotIn("財報", tag["tags"])
        self.assertIn("中性待觀察", tag["tags"])
        self.assertNotIn("1.事實", tag["highlight"])

    def test_numeric_tags_sane(self):
        tags = numeric_tags([item("目標價000元 漲26% 投資300億 指數跌2065點")])
        self.assertIn("26%", tags)
        self.assertIn("300億", tags)
        self.assertNotIn("000元", tags)
        self.assertNotIn("2065點", tags)

    def test_near_duplicate_merge(self):
        kept = dedupe_news([
            item("輝達AI晶片「只租不賣」代價浮現 美券商砍目標價"),
            item("輝達AI晶片「只租不賣」韓國好緊張 憂記憶體訂單"),
            item("台積電營收創新高"),
        ])
        self.assertEqual(len(kept), 2)


class TrendTest(unittest.TestCase):
    def _tagged(self, titles):
        return [(item(t), tag_item(item(t))) for t in titles]

    def test_trend成立_by_news_count(self):
        tagged = self._tagged([
            "甲公司(1111) PCB載板擴產", "乙公司(2222) PCB訂單大增",
            "丙公司(3333) 印刷電路板需求強勁"])
        trends = detect_tw_industry_trends(tagged, [])
        self.assertEqual([t["industry"] for t in trends], ["PCB"])
        self.assertIn("3 則", trends[0]["evidence"])

    def test_single_company_no_trend(self):
        tagged = self._tagged(["甲公司(1111) 散熱液冷新品發表"])
        self.assertEqual(detect_tw_industry_trends(
            tagged, [("電子零組件類指數", 100, -8.0)]), [])

    def test_trend_by_sector_corroboration_and_config(self):
        tagged = self._tagged([
            "甲公司(1111) 散熱訂單大增", "乙公司(2222) 液冷需求爆發"])
        sectors = [("電子零組件類指數", 100, -8.88)]
        trends = detect_tw_industry_trends(tagged, sectors)
        self.assertEqual(trends[0]["industry"], "散熱")
        # 門檻拉高後不成立（可設定）
        self.assertEqual(detect_tw_industry_trends(
            tagged, sectors, sector_move_pct=10.0), [])


class ChartTest(unittest.TestCase):
    def test_line_chart_svg_and_note(self):
        series = [(f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}",
                   100.0 + i) for i in range(250)]
        svg, note = line_chart(series, title="加權指數日K")
        self.assertIn("<svg", svg)
        self.assertIn("20MA", svg)
        self.assertIn("200MA之", note)

    def test_overlay_chart_checkboxes_and_missing(self):
        def series(start, step):
            return [(f"2026-10-{(i % 28) + 1:02d}", start + step * i)
                    for i in range(70)]
        block, note = overlay_chart([
            {"key": "TW", "label": "台股 加權指數", "series": series(30000, 10)},
            {"key": "US", "label": "美股 S&P 500", "series": series(6000, -5)},
            {"key": "JP", "label": "日股 日經225", "series": None},
            {"key": "KR", "label": "韓股 KOSPI", "series": series(2500, 2)},
        ])
        self.assertIn("<svg", block)
        self.assertEqual(block.count('class="mkt-check"'), 3)
        self.assertEqual(block.count('class="mkt-line"'), 3)
        self.assertIn("日股 日經225 資料不足", block)
        self.assertIn("disabled", block)
        self.assertIn("起點 = 100", block)
        self.assertIn("台股 加權指數", note)
        self.assertIn("日股 日經225 資料不足", note)
        # 全部缺資料不畫假圖
        block2, note2 = overlay_chart(
            [{"key": "TW", "label": "台股", "series": None}])
        self.assertEqual(block2, "")
        self.assertIn("資料不足", note2)

    def test_bar_funnel_count(self):
        svg, note = bar_chart([("食品", -0.8), ("塑膠", -8.89)],
                              title="台股類股漲跌幅")
        self.assertIn("<svg", svg)
        self.assertIn("塑膠", note)
        svg, note = funnel_chart(
            [{"layer": "routine", "kept": 100, "dropped": [{}] * 50},
             {"layer": "dedupe", "kept": 90, "dropped": [{}] * 10}],
            total_in=150)
        self.assertIn("例行公告", svg)
        self.assertIn("150 則進來 → 90 則", note)
        svg, note = count_chart([("資訊科技", 17)], title="事件流")
        self.assertIn("資訊科技 17 則", note)


if __name__ == "__main__":
    unittest.main()


class InternationalPriorityTest(unittest.TestCase):
    def test_speaker_tag_and_category(self):
        from backend.filters import importance_score, speaker_of
        trump = item("川普：將對中國晶片祭新管制令", market="US")
        self.assertEqual(speaker_of(trump), "川普")
        self.assertEqual(classify_stream(trump), "重要發言")
        self.assertIn("發言者：川普", tag_item(trump)["tags"])
        bessent = item("美國財政部長貝森特：美元政策不變", market="US")
        self.assertEqual(speaker_of(bessent), "美國財政部長")
        # 國際重點權重高於一般台股公司消息
        tw = item("某公司(1234)重大訊息：董事會決議增資", authority=3)
        self.assertGreater(importance_score(trump), importance_score(tw))

    def test_war_and_commodity_boost(self):
        from backend.filters import importance_score
        war = item("俄烏戰爭升級 飛彈襲擊能源設施", market="US")
        oil = item("原油價格大漲 OPEC 減產", market="US")
        plain = item("某美股公司營收公布", market="US")
        self.assertEqual(classify_stream(war), "地緣政治")
        self.assertGreater(importance_score(war), importance_score(plain))
        self.assertGreater(importance_score(oil), importance_score(plain))


class UsHotSectorTest(unittest.TestCase):
    def test_hot_sector_with_representatives(self):
        from backend.us_trends import detect_us_hot_sectors, format_hot_sector
        tagged = [(item(t, market="US"), tag_item(item(t, market="US")))
                  for t in ("Nvidia chip demand surges", "半導體晶片供不應求",
                            "AI 算力需求大增")]
        quotes = {"SMH": 3.0, "XLK": 1.2, "NVDA": 5.0, "AMD": -2.0,
                  "AVGO": 1.0, "TSM": 2.0, "MU": -1.0, "INTC": -3.0,
                  "MSFT": 0.5, "GOOGL": 0.8, "META": -0.4, "PLTR": 4.0}

        def fake(sym):
            if sym not in quotes:
                raise Exception("no data")
            return {"close": 100.0, "pct": quotes[sym],
                    "timestamp": "2026-12-11T21:00:00+00:00"}

        hot = detect_us_hot_sectors(tagged, quote_fn=fake)
        semi = next(h for h in hot if h["sector"] == "半導體")
        self.assertEqual(semi["gainer"]["symbol"], "NVDA")
        self.assertEqual(semi["decliner"]["symbol"], "INTC")
        text = format_hot_sector(semi)
        self.assertIn("上漲代表 NVDA +5.00%", text)
        self.assertIn("下跌代表 INTC -3.00%", text)

    def test_no_news_no_hot_sector(self):
        from backend.us_trends import detect_us_hot_sectors
        self.assertEqual(detect_us_hot_sectors(
            [], quote_fn=lambda s: {"close": 1, "pct": 9.0,
                                    "timestamp": "2026-12-11"}), [])


class MarketMapTest(unittest.TestCase):
    def test_sector_level_mapping(self):
        from backend.market_map import format_mapped_sector, map_sector
        table = {"半導體": {"TW": [["2330.TW", "台積電"], ["2454.TW", "聯發科"]],
                            "JP": [["8035.T", "東京威力科創"]],
                            "KR": [["005930.KS", "三星電子"],
                                   ["000660.KS", "SK海力士"]]}}
        pcts = {"2330.TW": -2.0, "2454.TW": 1.0, "8035.T": 3.0,
                "005930.KS": 2.0, "000660.KS": 4.0}
        mapped = map_sector("半導體", market_map=table, quote_fn=lambda s: {
            "close": 100.0, "pct": pcts[s],
            "timestamp": "2026-12-11T06:30:00+00:00"})
        self.assertEqual(mapped["TW"]["avg_pct"], -0.5)   # 板塊平均
        self.assertEqual(mapped["TW"]["up"], 1)           # 上漲家數
        self.assertEqual(mapped["KR"]["strongest"]["name"], "SK海力士")
        text = format_mapped_sector("半導體", mapped)
        self.assertIn("台股平均 -0.50%", text)
        self.assertIn("韓股平均 +3.00%", text)

    def test_missing_data_marked(self):
        from backend.market_map import format_mapped_sector, map_sector
        table = {"AI": {"TW": [["2382.TW", "廣達"]], "JP": [], "KR": []}}

        def boom(_s):
            raise Exception("no data")
        mapped = map_sector("AI", market_map=table, quote_fn=boom)
        self.assertIn("台股資料不足", format_mapped_sector("AI", mapped))
        self.assertEqual(map_sector("不存在", market_map=table), {})
