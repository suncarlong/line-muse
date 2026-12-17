"""美股熱門板塊 + 代表股（owner 2026-12-12）.

「美國科技股新聞去重複說重點像是熱門板塊，上漲或下跌代表股」
判定：板塊新聞密度（去重後美股新聞則數）+ 對應類股 ETF 漲跌幅，
兩者至少一項達門檻且新聞 >=1 則才算熱門。每個熱門板塊給上漲/
下跌代表股（Yahoo Finance 日K 真實漲跌幅+日期印證，查不到不寫）。
"""
from __future__ import annotations

# 板塊：關鍵字、代表股代號、對應類股 ETF
US_CLUSTERS = [
    ("半導體", ("半導體", "晶片", "chip", "semiconductor", "Nvidia", "輝達"),
     ("NVDA", "AMD", "AVGO", "TSM", "MU", "INTC"), "SMH"),
    ("AI", ("AI", "人工智慧", "OpenAI", "Anthropic", "算力"),
     ("NVDA", "MSFT", "GOOGL", "META", "PLTR"), "XLK"),
    ("軟體", ("軟體", "software", "SaaS", "雲端軟體"),
     ("MSFT", "CRM", "ADBE", "ORCL", "NOW"), "IGV"),
    ("雲端", ("雲端", "cloud", "資料中心", "data center"),
     ("AMZN", "MSFT", "GOOGL", "CRM"), "SKYY"),
    ("電動車", ("電動車", "Tesla", "特斯拉", "EV"),
     ("TSLA", "RIVN", "LCID"), "XLY"),
    ("金融科技", ("金融科技", "fintech", "支付", "比特幣", "Bitcoin"),
     ("PYPL", "COIN", "XYZ", "HOOD"), "XLF"),
]


def _has(text, word):
    import re
    if word.isascii() and word.isalpha():
        return re.search(rf"\b{re.escape(word)}\b", text, re.I) is not None
    return word in text


def _daily_ma_position(symbol: str) -> dict:
    """代表股日K均線位置 {20:'上',40:'下',200:'上'}（完整日K算）。"""
    from .stocks import _daily_closes, ma_structure
    closes, _when, _stamps = _daily_closes(symbol)
    return ma_structure(closes)["position"]


def detect_us_hot_sectors(tagged: list, quote_fn=None, *,
                          min_news: int = 2,
                          etf_move_pct: float = 1.0,
                          ma_fn=None) -> list:
    """tagged=[(NewsItem,tags)]（已去重）；quote_fn(symbol)->dict
    {close,pct,timestamp}，預設 Yahoo Finance。回傳熱門板塊清單，
    每個含 news_count、etf_pct、gainer/decliner 代表股（真實資料，
    含日K 20/40/200MA 上下位置，owner 2026-12-13 補均線）。"""
    real = quote_fn is None
    if real:
        from .sources import _yahoo_quote
        quote_fn = _yahoo_quote
    if ma_fn is None and real:
        ma_fn = _daily_ma_position
    us_items = [i for i, _t in tagged if i.market == "US"]
    hot = []
    for name, words, tickers, etf in US_CLUSTERS:
        members = [i for i in us_items if any(_has(i.title, w) for w in words)]
        if not members:
            continue
        try:
            etf_q = quote_fn(etf)
            etf_pct = etf_q["pct"]
        except Exception:
            etf_pct = None
        if len(members) < min_news and not (
                etf_pct is not None and abs(etf_pct) >= etf_move_pct):
            continue
        quotes = []
        for sym in tickers:
            try:
                q = quote_fn(sym)
                quotes.append({"symbol": sym, "close": q["close"],
                               "pct": q["pct"], "timestamp": q["timestamp"]})
            except Exception:
                continue  # 查不到不寫
        if not quotes:
            continue
        quotes.sort(key=lambda q: q["pct"], reverse=True)
        if ma_fn is not None:
            for q in (quotes[0], quotes[-1]):
                try:
                    q["ma_position"] = ma_fn(q["symbol"])
                except Exception:
                    pass  # 均線查不到就不寫，不擋代表股
        hot.append({
            "sector": name, "news_count": len(members),
            "etf": etf, "etf_pct": etf_pct,
            "gainer": quotes[0], "decliner": quotes[-1],
            "titles": [i.title for i in members[:3]],
            "latest": max(i.published_at for i in members),
        })
    hot.sort(key=lambda h: -h["news_count"])
    return hot


def format_hot_sector(h: dict) -> str:
    def rep(q, label):
        ma = ""
        pos = q.get("ma_position") or {}
        parts = [f"{w}MA{'✓' if pos[w] == '上' else '✗'}{pos[w]}" for w in (20, 40, 200) if pos.get(w)]
        if parts:
            ma = "，日K均線" + "／".join(parts)
        return (f"{label} {q['symbol']} {q['pct']:+.2f}%"
                f"（收 {q['close']:,.2f}，{q['timestamp'][:10]}{ma}）")
    etf = f"，{h['etf']} {h['etf_pct']:+.2f}%" if h["etf_pct"] is not None else ""
    return (f"熱門產業 {h['sector']}（相關新聞 {h['news_count']} 則{etf}）："
            f"{rep(h['gainer'], '上漲代表')}；{rep(h['decliner'], '下跌代表')}")
