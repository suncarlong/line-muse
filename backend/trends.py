"""台股產業趨勢成立判定（owner 2026-12-12）.

「如果台股有趨勢產業可以成立像是 PCB 或是散熱，也就是有影響力的資訊」
規則：只有產業趨勢成立才寫成趨勢條目——
  (a) 同產業相關新聞 >= min_news 則互相印證，或
  (b) >= min_news_with_sector 則新聞 + 對應類股指數異動
      >= sector_move_pct% 互相印證。
單一公司消息不成立趨勢，不硬湊；無成立趨勢時區塊明說。
門檻可設定（參數或環境變數 BRIEFING_TREND_*）。
"""
from __future__ import annotations

import os

# 產業簇：關鍵字 + 對應 TWSE 類股指數名稱片段（印證用）
INDUSTRY_CLUSTERS = [
    ("PCB", ("PCB", "印刷電路板", "載板", "ABF"), "電子零組件"),
    ("散熱", ("散熱", "液冷", "水冷", "均熱板", "熱管"), "電子零組件"),
    ("AI伺服器", ("AI伺服器", "伺服器", "AIDC", "資料中心"), "電腦及週邊"),
    ("半導體", ("半導體", "晶片", "台積", "封測", "晶圓"), "半導體"),
    ("記憶體", ("記憶體", "DRAM", "NAND", "HBM"), "半導體"),
    ("重電", ("重電", "變壓器", "電網", "電力設備"), "電機機械"),
    ("軍工", ("軍工", "國防", "無人機", "飛彈"), "其他"),
    ("航運", ("航運", "貨櫃", "散裝", "運價"), "航運"),
    ("金融", ("金控", "銀行", "保險", "壽險"), "金融保險"),
    ("生技醫療", ("生技", "新藥", "醫療", "藥證"), "生技醫療"),
    ("光電", ("面板", "光電", "顯示器"), "光電"),
    ("電動車", ("電動車", "車用", "充電樁"), "汽車"),
]


def trend_config() -> dict:
    return {
        "min_news": int(os.environ.get("BRIEFING_TREND_MIN_NEWS", "3")),
        "min_news_with_sector": int(
            os.environ.get("BRIEFING_TREND_MIN_NEWS_WITH_SECTOR", "2")),
        "sector_move_pct": float(
            os.environ.get("BRIEFING_TREND_SECTOR_MOVE_PCT", "2.0")),
    }


def detect_tw_industry_trends(tagged: list, sectors: list,
                              *, min_news: int = 3,
                              min_news_with_sector: int = 2,
                              sector_move_pct: float = 2.0) -> list:
    """tagged=[(NewsItem,tags)]、sectors=[(name,close,pct)]。

    回傳成立趨勢清單 [{industry, news_count, sector_name, sector_pct,
    titles, evidence}]，依新聞則數排序。未成立回傳空清單。"""
    sector_pct = {}
    for name, _close, pct in sectors or []:
        sector_pct[name] = pct
    trends = []
    tw_items = [item for item, _tag in tagged if item.market == "TW"]
    for industry, words, sector_key in INDUSTRY_CLUSTERS:
        members = [i for i in tw_items
                   if any(w in i.title for w in words)
                   and not i.title.startswith(("美股收盤", "美股盤"))]
        # 同一公司多則公告只算一則印證（避免單一公司灌水成立）
        companies = {i.title.split("(")[0] for i in members}
        count = len(companies)
        matched = next((n for n in sector_pct if sector_key in n), None)
        pct = sector_pct.get(matched) if matched else None
        has_media = any(i.authority < 3 for i in members)
        by_news = count >= min_news and has_media
        by_sector = (count >= min_news_with_sector and has_media
                     and pct is not None and abs(pct) >= sector_move_pct)
        if not (by_news or by_sector):
            continue
        evidence = f"有 {count} 則相關新聞支持"
        if pct is not None:
            evidence += f"；{matched} {pct:+.2f}%"
        trends.append({
            "industry": industry, "news_count": count,
            "sector_name": matched, "sector_pct": pct,
            "titles": [i.title for i in members[:3]],
            "evidence": evidence,
            "latest": max(i.published_at for i in members),
        })
    trends.sort(key=lambda t: -t["news_count"])
    return trends
