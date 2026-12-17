"""跨市場產業板塊映射（owner 2026-12-12）.

以「相關產業板塊」為單位：先判定熱門產業板塊（美股新聞密度+ETF，
或台股趨勢成立），再映射四市場（美/台/日/韓）該板塊的代表股與
板塊強弱（代表股平均漲跌 + 上漲家數），不做單一股票對單一股票。
映射表在 market_map.json 可維護；價格 Yahoo Finance 日K 驗證，
查不到標資料不足。
"""
from __future__ import annotations

import json
import os

_MAP_PATH = os.path.join(os.path.dirname(__file__), "market_map.json")
MARKET_NAMES = {"US": "美股", "TW": "台股", "JP": "日股", "KR": "韓股"}


def load_market_map(path: str = _MAP_PATH) -> dict:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return {k: v for k, v in data.items() if not k.startswith("_")}


def sector_strength(reps: list, quote_fn) -> dict:
    """reps=[[symbol,name]] → 板塊強弱（平均漲跌/上漲家數/最強最弱）。"""
    quotes = []
    for symbol, name in reps:
        try:
            q = quote_fn(symbol)
            quotes.append({"symbol": symbol, "name": name,
                           "close": q["close"], "pct": q["pct"],
                           "timestamp": q["timestamp"]})
        except Exception:
            continue
    if not quotes:
        return {"quotes": [], "avg_pct": None, "up": 0, "total": 0}
    quotes.sort(key=lambda q: q["pct"], reverse=True)
    return {"quotes": quotes,
            "avg_pct": round(sum(q["pct"] for q in quotes) / len(quotes), 2),
            "up": sum(1 for q in quotes if q["pct"] > 0),
            "total": len(quotes),
            "strongest": quotes[0], "weakest": quotes[-1]}


def map_sector(sector: str, quote_fn=None, market_map: dict | None = None) -> dict:
    """單一產業板塊 → 台/日/韓板塊強弱。無映射回傳空 dict。"""
    if quote_fn is None:
        from .sources import _yahoo_quote
        quote_fn = _yahoo_quote
    table = market_map if market_map is not None else load_market_map()
    entry = table.get(sector)
    if not entry:
        return {}
    return {market: sector_strength(reps, quote_fn)
            for market, reps in entry.items()}


def format_mapped_sector(sector: str, mapped: dict) -> str:
    parts = []
    for market in ("TW", "JP", "KR"):
        st = mapped.get(market)
        if not st or st["avg_pct"] is None:
            parts.append(f"{MARKET_NAMES[market]}資料不足")
            continue
        s = st["strongest"]
        parts.append(
            f"{MARKET_NAMES[market]}平均 {st['avg_pct']:+.2f}%"
            f"（漲 {st['up']}/{st['total']}，最強 {s['name']} "
            f"{s['pct']:+.2f}% {s['timestamp'][:10]}）")
    return f"{sector}產業跨市場對照：" + "；".join(parts)
