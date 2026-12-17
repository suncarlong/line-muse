"""美股個股查詢：1 小時 / 4 小時 / 日K 三週期（owner 2026-12-13）。

「不當沖，美股個股要看 1 小時、4 小時、日K 三種週期」
資料：Yahoo Finance 公開 chart API，免申請、免 key。
2026-12-13 實測 AAPL/NVDA：
  interval=60m range=2y -> 3484 根 1 小時K（HTTP 200）
  interval=1d  range=2y -> 501 根日K（HTTP 200）
4 小時K由 1 小時K每 4 根合成（取第 4 根收盤，從最新一根往回對齊）。
每週期看股價在 20/40/200 均線上下與多空排列（與台股同一套判定，
只是週期不同）。20 分鐘快取（sources._fetch），低頻不打爆來源。
查不到標資料不足，不編造。台股維持日K（backend/stocks.py）。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .data_adapters import DataUnavailable
from .line_format import format_number, short_date
from .sources import _fetch
from .stocks import MA_WINDOWS, ma_structure

TIMEFRAMES = (("1h", "1小時"), ("4h", "4小時"), ("1d", "日K"))
# 裸代號：全大寫 1-5 字母（可帶 .B / -B 類股別），避免一般聊天誤觸發；
# /查 或「查」前綴時大小寫皆可。
_BARE_RE = re.compile(r"^\$?([A-Z]{1,5}(?:[.-][A-Z])?)$")
_PREFIX_RE = re.compile(
    r"(?:查|查詢|股票|美股)\s*\$?([A-Za-z]{1,5}(?:[.-][A-Za-z])?)(?![A-Za-z0-9])")
# 不是代號的常見大寫詞（裸打時不觸發；/查 前綴仍可查）
_NOT_TICKER = {"OK", "NO", "YES", "HI", "USD", "TWD", "GDP", "EPS",
               "FED", "CEO", "IPO", "ETF", "MA", "KPI"}

# 主要美股中文名對照（owner 2026-12-13）：代號 -> (常用中文名, 英文正式名)
# 對照表外代號用 Yahoo 回傳英文名，不造假中文名。
US_STOCK_NAMES = {
    "AAPL": ("蘋果", "Apple Inc."), "NVDA": ("輝達", "NVIDIA Corporation"),
    "TSLA": ("特斯拉", "Tesla, Inc."), "MSFT": ("微軟", "Microsoft Corporation"),
    "GOOGL": ("谷歌", "Alphabet Inc."), "GOOG": ("谷歌", "Alphabet Inc."),
    "AMZN": ("亞馬遜", "Amazon.com, Inc."), "META": ("Meta", "Meta Platforms, Inc."),
    "AVGO": ("博通", "Broadcom Inc."), "TSM": ("台積電 ADR", "Taiwan Semiconductor Manufacturing Company Limited"),
    "BRK-B": ("波克夏", "Berkshire Hathaway Inc."), "JPM": ("摩根大通", "JPMorgan Chase & Co."),
    "V": ("Visa", "Visa Inc."), "MA": ("萬事達卡", "Mastercard Incorporated"),
    "WMT": ("沃爾瑪", "Walmart Inc."), "LLY": ("禮來", "Eli Lilly and Company"),
    "UNH": ("聯合健康", "UnitedHealth Group Incorporated"),
    "XOM": ("埃克森美孚", "Exxon Mobil Corporation"), "CVX": ("雪佛龍", "Chevron Corporation"),
    "HD": ("家得寶", "The Home Depot, Inc."), "PG": ("寶僑", "The Procter & Gamble Company"),
    "COST": ("好市多", "Costco Wholesale Corporation"), "NFLX": ("網飛", "Netflix, Inc."),
    "AMD": ("超微", "Advanced Micro Devices, Inc."), "INTC": ("英特爾", "Intel Corporation"),
    "QCOM": ("高通", "QUALCOMM Incorporated"), "TXN": ("德州儀器", "Texas Instruments Incorporated"),
    "AMAT": ("應用材料", "Applied Materials, Inc."), "MU": ("美光", "Micron Technology, Inc."),
    "LRCX": ("科林研發", "Lam Research Corporation"), "KLAC": ("科磊", "KLA Corporation"),
    "MRVL": ("邁威爾", "Marvell Technology, Inc."), "ARM": ("安謀", "Arm Holdings plc"),
    "SMCI": ("美超微", "Super Micro Computer, Inc."), "PLTR": ("Palantir", "Palantir Technologies Inc."),
    "COIN": ("Coinbase", "Coinbase Global, Inc."), "MSTR": ("微策略", "MicroStrategy Incorporated"),
    "CRM": ("Salesforce", "Salesforce, Inc."), "ORCL": ("甲骨文", "Oracle Corporation"),
    "ADBE": ("Adobe", "Adobe Inc."), "CSCO": ("思科", "Cisco Systems, Inc."),
    "IBM": ("IBM", "International Business Machines Corporation"),
    "NOW": ("ServiceNow", "ServiceNow, Inc."), "UBER": ("Uber", "Uber Technologies, Inc."),
    "ABNB": ("Airbnb", "Airbnb, Inc."), "SHOP": ("Shopify", "Shopify Inc."),
    "PYPL": ("PayPal", "PayPal Holdings, Inc."), "XYZ": ("Block", "Block, Inc."),  # 原 SQ 已改代號 XYZ，Yahoo SQ 回 404
    "DIS": ("迪士尼", "The Walt Disney Company"), "NKE": ("耐吉", "NIKE, Inc."),
    "SBUX": ("星巴克", "Starbucks Corporation"), "MCD": ("麥當勞", "McDonald's Corporation"),
    "KO": ("可口可樂", "The Coca-Cola Company"), "PEP": ("百事可樂", "PepsiCo, Inc."),
    "BAC": ("美國銀行", "Bank of America Corporation"), "GS": ("高盛", "The Goldman Sachs Group, Inc."),
    "MS": ("摩根士丹利", "Morgan Stanley"), "BLK": ("貝萊德", "BlackRock, Inc."),
    "GE": ("奇異", "GE Aerospace"), "CAT": ("卡特彼勒", "Caterpillar Inc."),
    "BA": ("波音", "The Boeing Company"), "F": ("福特", "Ford Motor Company"),
    "GM": ("通用汽車", "General Motors Company"), "PFE": ("輝瑞", "Pfizer Inc."),
    "MRK": ("默克", "Merck & Co., Inc."), "ABBV": ("艾伯維", "AbbVie Inc."),
    "ASML": ("艾司摩爾", "ASML Holding N.V."), "BABA": ("阿里巴巴 ADR", "Alibaba Group Holding Limited"),
    "PDD": ("拼多多 ADR", "PDD Holdings Inc."), "JD": ("京東 ADR", "JD.com, Inc."),
    "BIDU": ("百度 ADR", "Baidu, Inc."), "UMC": ("聯電 ADR", "United Microelectronics Corporation"),
    "ASX": ("日月光 ADR", "ASE Technology Holding Co., Ltd."),
}
# 中文別名 -> 代號（反查用）
US_NAME_ALIASES = {"英偉達": "NVDA", "臉書": "META", "字母": "GOOGL",
                   "蘋果公司": "AAPL", "特斯拉汽車": "TSLA",
                   "台積電adr": "TSM", "阿里巴巴": "BABA"}


def us_names(ticker: str, yahoo_name: str = "") -> tuple:
    """(中文名, 英文名)；表外中文名空字串、英文用 Yahoo 回傳。"""
    zh, en = US_STOCK_NAMES.get(ticker.upper().replace(".", "-"), ("", ""))
    return zh, (yahoo_name or en)


def us_display(ticker: str, yahoo_name: str = "") -> str:
    """「AAPL 蘋果（Apple Inc.）」；表外「XYZ（Yahoo英文名）」。"""
    code = ticker.upper().replace(".", "-")
    zh, en = us_names(code, yahoo_name)
    if zh and en:
        return f"{code} {zh}（{en}）"
    if zh:
        return f"{code} {zh}"
    return f"{code}（{en}）" if en else code


def find_us_by_name(query: str) -> list:
    """中文名/別名/英文名反查 -> [(ticker, 中文名, 英文名)]。
    完全相同優先；否則包含模糊比對（大小寫不分）。"""
    q = (query or "").strip()
    if not q:
        return []
    if q in US_NAME_ALIASES or q.lower() in US_NAME_ALIASES:
        t = US_NAME_ALIASES.get(q) or US_NAME_ALIASES[q.lower()]
        zh, en = US_STOCK_NAMES[t]
        return [(t, zh, en)]
    exact = [(t, zh, en) for t, (zh, en) in US_STOCK_NAMES.items()
             if q == zh or q.lower() == en.lower()]
    if exact:
        return sorted(exact)
    ql = q.lower()
    return sorted((t, zh, en) for t, (zh, en) in US_STOCK_NAMES.items()
                  if q in zh or ql in en.lower())


def extract_us_ticker(text: str) -> str | None:
    """美股代號辨識：AAPL / $NVDA / 查 AAPL / /查 aapl 皆可。"""
    text = (text or "").strip()
    if text.startswith("/"):
        text = text.split(None, 1)[1].strip() if " " in text else ""
        if not text:
            return None
        m = re.match(r"^\$?([A-Za-z]{1,5}(?:[.-][A-Za-z])?)$", text)
        return m.group(1).upper().replace(".", "-") if m else None
    m = _PREFIX_RE.search(text)
    if m:
        return m.group(1).upper().replace(".", "-")
    m = _BARE_RE.match(text)
    if m and m.group(1) not in _NOT_TICKER:
        return m.group(1).replace(".", "-")
    # 大小寫不分（owner 2026-12-13）：aapl/Aapl 裸打也可，
    # 但只認對照表內代號，避免一般英文聊天誤觸發。
    if re.match(r"^\$?[A-Za-z]{1,5}(?:[.-][A-Za-z])?$", text):
        cand = text.lstrip("$").upper().replace(".", "-")
        if cand in US_STOCK_NAMES:
            return cand
    return None


def aggregate_4h(closes: list, stamps: list | None = None) -> list:
    """1 小時收盤 -> 4 小時收盤，依美東交易日對齊（看盤軟體慣例）。

    每個交易日內每 4 根取最後一根收盤（美股一日 7 根 -> 2 根 4h，
    第二根為當日收盤）。用時間戳分日，不受 Yahoo 空值根數影響；
    舊版從尾端每 4 根切，空值數量一變對齊就漂移、4h 200MA 跟著跳
    （2026-12-13 驗算發現）。無時間戳時退回尾端對齊（測試相容）。
    """
    if stamps and len(stamps) == len(closes):
        # 美東含夏令（EDT UTC-4 / EST UTC-5）：固定 -5 會讓夏令期間
        # 晚間根被分到次日、4h 對齊漂移（無記憶審查 2026-12-13）。
        et = ZoneInfo("America/New_York")
        out, day, count = [], None, 0
        for ts, c in zip(stamps, closes):
            d = datetime.fromtimestamp(ts, tz=et).date()
            if d != day:
                if day is not None and count % 4:
                    out.append(prev)  # 前一日未滿 4 根的尾段收盤
                day, count = d, 0
            count += 1
            prev = c
            if count % 4 == 0:
                out.append(c)
        if day is not None and count % 4:
            out.append(prev)
        return out
    if len(closes) < 4:
        return []
    start = len(closes) % 4
    return [closes[i + 3] for i in range(start, len(closes) - 3, 4)]


def _yahoo_series(symbol: str, interval: str) -> tuple:
    """(closes, stamps, meta) from Yahoo chart；失敗 raise。"""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           f"?range=2y&interval={interval}")
    data = json.loads(_fetch(url, ua="Mozilla/5.0").decode("utf-8"))
    result = (data.get("chart", {}).get("result") or [None])[0]
    if not result:
        raise DataUnavailable(f"{symbol} 無資料")
    quote = result["indicators"]["quote"][0]
    pairs = [(ts, c) for ts, c in zip(result.get("timestamp") or [],
                                      quote.get("close") or []) if c]
    if len(pairs) < 200:
        raise DataUnavailable(f"{symbol} {interval} 資料不足")
    return [c for _, c in pairs], [ts for ts, _ in pairs], result.get("meta") or {}


def query_us_stock(ticker: str) -> dict:
    """美股三週期查詢；任一週期資料不足就整體標不足，不半套。"""
    symbol = ticker.upper().replace(".", "-")
    hourly, h_stamps, meta = _yahoo_series(symbol, "60m")
    daily, d_stamps, _ = _yahoo_series(symbol, "1d")
    four_h = aggregate_4h(hourly, h_stamps)
    if len(four_h) < 200:
        raise DataUnavailable(f"{symbol} 4小時資料不足")
    # 顯示價與均線位置同一基準：最後一根日K收盤（ma_structure 用
    # closes[-1]）。即時價 regularMarketPrice 可能與收盤不同邊，
    # 混用會出現「價在均線上、標示卻在下」（審查 2026-12-13）。
    price = float(daily[-1])
    when_ts = d_stamps[-1]
    when = datetime.fromtimestamp(when_ts, tz=timezone.utc).isoformat()
    name = meta.get("longName") or meta.get("shortName") or ""
    name_zh, name_en = us_names(symbol, name)
    series = {"1h": hourly, "4h": four_h, "1d": daily}
    timeframes = {}
    for key, label in TIMEFRAMES:
        closes = series[key]
        # 圖表只畫最後 120 根，均線用完整序列算（含 200MA 真實曲線，
        # 不是水平參考線；owner 2026-12-13 補美股均線）
        ma_series = {}
        for w in MA_WINDOWS:
            if len(closes) >= w:
                ma_series[w] = [
                    sum(closes[i - w + 1:i + 1]) / w
                    for i in range(len(closes) - 120, len(closes))]
        stamps = {"1h": h_stamps, "1d": d_stamps}.get(key, [])
        timeframes[key] = {"label": label, "bars": len(closes),
                           "series": closes[-120:],
                           "stamps": stamps[-120:],
                           "ma_series": ma_series,
                           **ma_structure(closes)}
    return {"code": symbol, "name": name_en, "name_zh": name_zh,
            "name_en": name_en, "display": us_display(symbol, name),
            "market": "美股",
            "symbol": symbol, "price": price,
            "currency": meta.get("currency") or "USD",
            "timestamp": when, "timeframes": timeframes,
            "alignment": timeframes["1d"]["alignment"],
            "mas": timeframes["1d"]["mas"],
            "position": timeframes["1d"]["position"]}


def format_us_stock_query(result: dict) -> str:
    title = result.get("display") or us_display(
        result["code"], result.get("name") or "")
    lines = [f"■ {title}（美股）", "",
             f"收盤價：{format_number(result['price'])} 美元（均線位置以此為準）"
             f"｜{short_date(result['timestamp'])}", ""]
    for key, label in TIMEFRAMES:
        tf = result["timeframes"][key]
        lines.append(f"・{label}：{tf['alignment']}")
        for w in MA_WINDOWS:
            ma, pos = tf["mas"][w], tf["position"][w]
            lines.append(
                f"　{w}MA {ma:.2f} 美元（{'✓' if pos == '上' else '✗'}在{pos}）"
                if ma else f"　{w}MA 資料不足")
    lines.extend(["", "來源：Yahoo Finance 公開行情（1小時K合成4小時）"])
    return "\n".join(lines)
