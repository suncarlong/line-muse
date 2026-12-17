"""owner 2026-12-14：重大新聞市場影響優先，政治民調排後面。"""
import unittest

from backend.filters import (importance_score, intl_priority, is_index_move,
                             is_policy_speech, rank_major_news, tag_item)
from backend.news import NewsItem


def item(title, market="US", authority=2,
         when="2026-12-14T01:00:00+00:00"):
    return NewsItem(title=title, source="測試媒體", published_at=when,
                    market=market, authority=authority)


def tagged(items):
    return [(i, tag_item(i)) for i in items]


class MarketImpactRankingTest(unittest.TestCase):
    def test_trump_poll_sinks_below_market_news(self):
        poll = item("川普民調支持度下滑 選民不滿經濟表現")
        plunge = item("台股加權指數大跌逾千點 半導體重挫", market="TW")
        chip = item("美國擴大晶片管制 輝達出口受限")
        ranked = rank_major_news(tagged([poll, chip, plunge]))
        titles = [p[0].title for p in ranked]
        self.assertEqual(titles[-1], poll.title)
        self.assertEqual(intl_priority(poll), -1)

    def test_policy_speech_keeps_high_weight(self):
        speech = item("川普警告將對晶片課徵新關稅 半導體股承壓")
        poll = item("川普民調支持度回升")
        self.assertTrue(is_policy_speech(speech))
        self.assertGreater(importance_score(speech),
                           importance_score(poll) + 8)
        ranked = rank_major_news(tagged([poll, speech]))
        self.assertEqual(ranked[0][0].title, speech.title)

    def test_poll_with_policy_topic_but_no_speech_still_sinks(self):
        poll = item("民調顯示選民支持川普關稅政策")
        self.assertFalse(is_policy_speech(poll))
        self.assertEqual(intl_priority(poll), -1)

    def test_index_plunge_top_tier(self):
        plunge = item("加權指數重挫5.31% 半導體類股大跌", market="TW")
        self.assertTrue(is_index_move(plunge))
        self.assertEqual(intl_priority(plunge), 3)

    def test_industry_cluster_boosts(self):
        chips = [item(f"晶片管制消息第{n}則 輝達半導體供應鏈受影響")
                 for n in range(9)]
        lone = item("某銀行金控獲利成長 金融股上漲", market="TW")
        ranked = rank_major_news(tagged([lone] + chips))
        self.assertIn("晶片管制", ranked[0][0].title)

    def test_fed_speech_not_hurt(self):
        fed = item("鮑爾表示利率政策將視通膨數據調整")
        poll = item("川普支持率民調創新低")
        ranked = rank_major_news(tagged([poll, fed]))
        self.assertEqual(ranked[0][0].title, fed.title)


if __name__ == "__main__":
    unittest.main()
