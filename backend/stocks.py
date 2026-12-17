"""台股個股 60 分K + 日K 雙週期均線查詢 + 台指。

owner 2026-12-12「查詢的時候看看股價在 20/40MA/200MA 日K上下與否」，
2026-12-13「台股如果有60分跟日k更好」。
資料：Yahoo Finance 公開 chart API（2330.TW 上市 / 6488.TWO 上櫃 /
^TWII 加權指數）。2026-12-13 實測 2330.TW interval=60m range=2y
有 2,416 根（台股 09:00-13:30 約每日 5 根）、6488.TWO 2,415 根，
200MA 樣本充足。60 分資料不足時該週期標資料不足，日K照常回，
不編造。低頻快取（sources._fetch 20 分鐘）。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from .data_adapters import DataUnavailable
from .line_format import format_number, short_date
from .stock_names import label
from .sources import _fetch

MA_WINDOWS = (20, 40, 200)
TIMEFRAMES = (("60m", "60分"), ("1d", "日K"))
# 股號辨識：查/查詢/股號 前綴，或訊息就是股號本身；避免誤觸發
# 年份（2026年）、金額（2330元）、百分比等一般數字。
_CODE_RE = re.compile(r"(?:查|查詢|股號|股票)\s*([0-9]{4,6}[A-Za-z]?)(?![0-9])")
_BARE_RE = re.compile(r"^([0-9]{4,6}[A-Za-z]?)$")


def extract_stock_code(text: str) -> str | None:
    text = (text or "").strip()
    m = _CODE_RE.search(text)
    if m:
        return m.group(1).upper()
    m = _BARE_RE.match(text)
    if m and not (len(m.group(1)) == 4 and m.group(1).startswith(("19", "20"))
                  and text == m.group(1) and int(m.group(1)) >= 1990):
        return m.group(1).upper()
    return None


def moving_average(closes: list, window: int) -> float | None:
    if len(closes) < window:
        return None
    return sum(closes[-window:]) / window


def ma_structure(closes: list) -> dict:
    """日K均線結構：現價在 20/40/200MA 上下 + 多空排列。"""
    price = closes[-1]
    mas = {w: moving_average(closes, w) for w in MA_WINDOWS}
    position = {w: (None if mas[w] is None else
                    "上" if price >= mas[w] else "下") for w in MA_WINDOWS}
    vals = [mas[w] for w in MA_WINDOWS if mas[w] is not None]
    if len(vals) == 3 and vals[0] > vals[1] > vals[2]:
        alignment = "多頭排列"
    elif len(vals) == 3 and vals[0] < vals[1] < vals[2]:
        alignment = "空頭排列"
    else:
        alignment = "均線糾結"
    return {"price": price, "mas": mas, "position": position,
            "alignment": alignment}


def _closes(symbol: str, interval: str) -> tuple:
    """(closes, last_timestamp_iso) from Yahoo chart。

    日K帶當日參數走當日快取；60 分走 sources._fetch 20 分鐘快取，
    盤中查詢不會拿到整天舊資料、也不高頻打來源。
    """
    extra = ""
    if interval == "1d":
        extra = "&_d=" + datetime.now(timezone.utc).strftime("%Y%m%d")
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           f"?range=2y&interval={interval}{extra}")
    data = json.loads(_fetch(url, ua="Mozilla/5.0").decode("utf-8"))
    result = (data.get("chart", {}).get("result") or [None])[0]
    if not result:
        raise DataUnavailable(f"{symbol} 無資料")
    quote = result["indicators"]["quote"][0]["close"]
    pairs = [(ts, c) for ts, c in zip(result.get("timestamp") or [],
                                      quote) if c]
    if len(pairs) < 20:
        raise DataUnavailable(f"{symbol} {interval}資料不足")
    when = datetime.fromtimestamp(pairs[-1][0],
                                  tz=timezone.utc).isoformat()
    return [c for _, c in pairs], when, [ts for ts, _ in pairs]


def _daily_closes(symbol: str) -> tuple:
    return _closes(symbol, "1d")


def query_tw_stock(code: str) -> dict:
    """上市 .TW 先試，失敗試上櫃 .TWO；都失敗 raise DataUnavailable。

    雙週期：60 分 + 日K，各看 20/40/200MA 排列與數值。
    日K決定上市/上櫃與收盤價；60 分抓不到只標該週期資料不足。
    頂層 price/mas/position/alignment 維持日K（相容既有呼叫端）。
    """
    errors = []
    for suffix, market in ((".TW", "上市"), (".TWO", "上櫃")):
        try:
            daily, when, d_stamps = _daily_closes(code + suffix)
        except Exception as exc:
            errors.append(f"{code}{suffix}: {exc}")
            continue
        def _ma_series(closes):
            # 圖表最後 120 根的均線真實曲線，用完整序列算；
            # 樣本不足 w+119 時只給可算的尾段（圖上靠右對齊），
            # 絕不用負索引切片（會算出近 0 的假均線，2026-12-13 圖畫錯根因）
            out = {}
            for w in MA_WINDOWS:
                start = max(w - 1, len(closes) - 120)
                if len(closes) >= w:
                    out[w] = [sum(closes[i - w + 1:i + 1]) / w
                              for i in range(start, len(closes))]
            return out

        timeframes = {}
        try:
            hourly, h_when, h_stamps = _closes(code + suffix, "60m")
            timeframes["60m"] = {"label": "60分", "bars": len(hourly),
                                 "series": hourly[-120:],
                                 "stamps": h_stamps[-120:],
                                 "ma_series": _ma_series(hourly),
                                 "timestamp": h_when,
                                 **ma_structure(hourly)}
        except Exception:
            timeframes["60m"] = {"label": "60分", "bars": 0,
                                 "series": [], "timestamp": "",
                                 "price": None, "alignment": "資料不足",
                                 "mas": {w: None for w in MA_WINDOWS},
                                 "position": {w: None
                                              for w in MA_WINDOWS}}
        timeframes["1d"] = {"label": "日K", "bars": len(daily),
                            "series": daily[-120:],
                            "stamps": d_stamps[-120:],
                            "ma_series": _ma_series(daily),
                            "timestamp": when,
                            **ma_structure(daily)}
        from .stock_names import name_of
        return {"code": code, "name": name_of(code),
                "market": market, "symbol": code + suffix,
                "timestamp": when, "timeframes": timeframes,
                **ma_structure(daily)}
    raise DataUnavailable("；".join(errors))


def daily_series(symbol: str) -> list:
    """[(YYYY-MM-DD, close)] 日K序列（視覺化用），當日快取。"""
    from datetime import timedelta
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           f"?range=2y&interval=1d&_d={today}")
    data = json.loads(_fetch(url, ua="Mozilla/5.0").decode("utf-8"))
    result = (data.get("chart", {}).get("result") or [None])[0]
    if not result:
        raise DataUnavailable(f"{symbol} 無資料")
    closes = result["indicators"]["quote"][0]["close"]
    stamps = result.get("timestamp") or []
    tpe = timezone(timedelta(hours=8))
    series = [(datetime.fromtimestamp(ts, tz=tpe).strftime("%Y-%m-%d"), c)
              for ts, c in zip(stamps, closes) if c]
    if len(series) < 20:
        raise DataUnavailable(f"{symbol} 日K資料不足")
    return series


def query_twii() -> dict:
    closes, when, _stamps = _daily_closes("%5ETWII")
    return {"code": "^TWII", "market": "加權指數", "timestamp": when,
            **ma_structure(closes)}


def format_stock_query(result: dict) -> str:
    timeframes = result.get("timeframes")
    if not timeframes:  # 舊格式相容：只有日K
        lines = [
            f"■ {label(result['code'])}（{result['market']}）日K",
            "",
            f"收盤：{format_number(result['price'])}"
            f"｜{short_date(result['timestamp'])}",
            f"排列：{result['alignment']}",
            "",
        ]
        for w in MA_WINDOWS:
            ma, pos = result["mas"][w], result["position"][w]
            lines.append(
                f"・{w}MA {format_number(ma)}（{'✓' if pos == '上' else '✗'}在{pos}）"
                if ma else f"・{w}MA 資料不足")
        lines.extend(["", "來源：Yahoo Finance 公開行情（日K）"])
        return "\n".join(lines)
    lines = [
        f"■ {label(result['code'])}（{result['market']}）",
        "",
        f"收盤：{format_number(result['price'])}"
        f"｜{short_date(result['timestamp'])}",
    ]
    for key, tf_label in TIMEFRAMES:
        tf = timeframes[key]
        lines.extend(["", f"【{tf_label}】{tf['alignment']}"])
        for w in MA_WINDOWS:
            ma, pos = tf["mas"][w], tf["position"][w]
            lines.append(
                f"・{w}MA {format_number(ma)}（{'✓' if pos == '上' else '✗'}在{pos}）"
                if ma else f"・{w}MA 資料不足")
    lines.extend(["", "來源：Yahoo Finance 公開行情（60分K＋日K）"])
    return "\n".join(lines)
