"""Real data pipelines (owner 2026-12-12「你管線自己找」).

Free official / public sources only, no API keys. Every source below
was live-verified on 2026-12-12 (real titles/timestamps returned):
  TW news : 自由時報財經 RSS (authority 2)
            TWSE/MOPS 上市公司重大訊息 openapi t187ap04_L (authority 3)
  US news : CNBC Top News + Finance RSS (authority 2)
            Federal Reserve press releases RSS (authority 3)
            SEC EDGAR latest 8-K atom (authority 3, declared UA per SEC policy)
  Indices : TWSE MI_INDEX openapi （加權 + 類股指數）, TPEx tpex_index （櫃買）,
            Yahoo Finance public chart API (^GSPC/^IXIC/^DJI + sector ETFs)
Dropped after probing: CNA RSS (404/feedburner timeout), 經濟日報 RSS
(channel only, 0 items), Stooq/FRED csv (timeout from this VM).
Fail-closed: any fetch/parse failure raises NewsUnavailable /
DataUnavailable with the error recorded by the caller; stale data is
never presented as today's. Fetching is on-demand per briefing with a
10-minute on-disk cache to respect source rate limits.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from .news import NewsItem, NewsUnavailable
from .data_adapters import DataUnavailable

UA = "example-advisory/1.0 (personal investment briefing, LINE OA @your-line-oa)"
SEC_UA = "example-advisory owner contact@example.com"  # SEC fair-access policy
TIMEOUT = 20
CACHE_DIR = os.path.join(os.path.dirname(__file__), "..", "data", "cache")
CACHE_TTL = 1200  # 新聞/指數 20 分鐘快取（低頻，owner：不用很高頻）


def _fetch(url: str, ua: str = UA, accept: str | None = None,
           force: bool = False) -> bytes:
    # force=True：日期強制刷新（owner 2026-12-15）——指數/行情每次
    # 查詢繞過快取抓最新，舊快取不冒充；抓到的新資料仍寫回快取。
    os.makedirs(CACHE_DIR, exist_ok=True)
    key = "".join(c if c.isalnum() else "_" for c in url)[-120:]
    path = os.path.join(CACHE_DIR, key)
    if not force and os.path.exists(path) and \
            time.time() - os.path.getmtime(path) < CACHE_TTL:
        with open(path, "rb") as fh:
            cached = fh.read()
        # 期交所偶回 Swagger HTML 且曾被快取毒化：JSON 需求時不吃壞快取
        if accept != "application/json" or cached[:1] in (b"[", b"{"):
            return cached
    headers = {"User-Agent": ua}
    if accept:
        headers["Accept"] = accept
    # 備援路徑：Yahoo query1 失敗自動切 query2（2026-12-15 實查兩主機皆可）
    urls = [url]
    if "query1.finance.yahoo.com" in url:
        urls.append(url.replace("query1.finance.yahoo.com",
                                "query2.finance.yahoo.com"))
    data = b""
    last_exc = None
    for attempt_url in urls:
        for _ in range(4 if accept == "application/json" else 3):
            try:
                req = urllib.request.Request(attempt_url, headers=headers)
                with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                    data = resp.read()
            except Exception as exc:
                last_exc = exc
                continue
            if accept != "application/json" or data[:1] in (b"[", b"{"):
                break
        if data and (accept != "application/json"
                     or data[:1] in (b"[", b"{")):
            break
    if not data and last_exc is not None:
        raise last_exc
    if accept == "application/json" and data[:1] not in (b"[", b"{"):
        return data  # 不快取壞回應，讓上層 fail-closed
    with open(path, "wb") as fh:
        fh.write(data)
    return data


def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _parse_rss(data: bytes, source: str, market: str, authority: int) -> list:
    root = ET.fromstring(data)
    items = []
    for el in root.iter("item"):
        title = (el.findtext("title") or "").strip()
        pub = (el.findtext("pubDate") or "").strip()
        if not title or not pub:
            continue
        try:
            when = parsedate_to_datetime(pub)
        except (TypeError, ValueError):
            continue
        desc = (el.findtext("description") or "").strip()
        items.append(NewsItem(
            title=title, source=source, published_at=_iso(when),
            url=(el.findtext("link") or "").strip(),
            summary=desc[:200], market=market, authority=authority))
    return items


RSS_FEEDS = [
    # (url, source name, market, authority)；多來源互備，單一斷線其餘照跑
    ("https://news.ltn.com.tw/rss/business.xml", "自由時報財經", "TW", 2),
    ("https://feeds.feedburner.com/rsscna/finance", "中央社財經", "TW", 2),
    ("https://feeds.feedburner.com/ettoday/finance", "ETtoday財經", "TW", 1),
    ("https://feeds.content.dowjones.io/public/rss/mw_topstories",
     "MarketWatch", "US", 2),
    ("https://www.cnbc.com/id/100003114/device/rss/rss.html", "CNBC Top News", "US", 2),
    ("https://www.cnbc.com/id/10000664/device/rss/rss.html", "CNBC Finance", "US", 2),
    ("https://www.federalreserve.gov/feeds/press_all.xml", "Federal Reserve", "US", 3),
]


def _twse_major_announcements() -> list:
    """MOPS 重大訊息 via TWSE openapi (latest disclosure batch)."""
    data = _fetch("https://openapi.twse.com.tw/v1/opendata/t187ap04_L")
    rows = json.loads(data.decode("utf-8"))
    items = []
    for r in rows:
        date = (r.get("發言日期") or "").strip()      # ROC yyyMMdd e.g. 1151211
        clock = (r.get("發言時間") or "").strip().zfill(6)
        title = (r.get("主旨 ") or r.get("主旨") or "").strip()
        company = (r.get("公司名稱") or "").strip()
        code = (r.get("公司代號") or "").strip()
        if len(date) != 7 or not title:
            continue
        try:
            dt = datetime(int(date[:3]) + 1911, int(date[3:5]), int(date[5:7]),
                          int(clock[:2]), int(clock[2:4]), int(clock[4:6]),
                          tzinfo=timezone(timedelta(hours=8)))
        except ValueError:
            continue
        items.append(NewsItem(
            title=f"{company}({code})重大訊息：{title}",
            source="公開資訊觀測站重大訊息", published_at=_iso(dt),
            summary=(r.get("說明") or "").strip()[:200],
            market="TW", authority=3))
    return items


def _sec_8k() -> list:
    url = ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent"
           "&type=8-K&owner=include&count=40&output=atom")
    root = ET.fromstring(_fetch(url, ua=SEC_UA))
    ns = {"a": "http://www.w3.org/2005/Atom"}
    items = []
    for entry in root.findall("a:entry", ns):
        title = (entry.findtext("a:title", default="", namespaces=ns) or "").strip()
        updated = (entry.findtext("a:updated", default="", namespaces=ns) or "").strip()
        link = entry.find("a:link", ns)
        if not title or not updated:
            continue
        items.append(NewsItem(
            title=f"SEC 8-K：{title}", source="SEC EDGAR",
            published_at=_iso(datetime.fromisoformat(updated)),
            url=link.get("href", "") if link is not None else "",
            market="US", authority=3))
    return items


def _jin10_flash() -> list:
    """金十快訊（owner 2026-12-13：當濾網，有影響力的才顯示）。

    公開檔案 https://www.jin10.com/flash_newest.js，免申請免 key，
    2026-12-13 實測回最新 50 則快訊（北京時間）。非官方公開 API
    文件、無 RSS；VIP 為付費會員（App 內購）。authority=1（快訊
    聚合、非官方），進管線後由 filters 快訊門檻把關：去重標權重，
    只有高影響力（重要發言/戰爭地緣/原物料/重大數據政策）才顯示，
    其餘只進背景。英文版同則快訊直接略過，避免中英重複。
    20 分鐘快取（_fetch），低頻抓取。
    """
    raw = _fetch("https://www.jin10.com/flash_newest.js",
                 ua="Mozilla/5.0").decode("utf-8", "replace")
    rows = json.loads(raw.split("=", 1)[1].strip().rstrip(";"))
    items = []
    for r in rows:
        content = re.sub(r"<[^>]+>", "",
                         ((r.get("data") or {}).get("content") or "")).strip()
        clock = (r.get("time") or "").strip()
        if not content or not clock:
            continue
        letters = [c for c in content if c.isalpha()]
        if letters and sum(c.isascii() for c in letters) / len(letters) > 0.8:
            continue  # 英文版同則快訊，中文版已收，避免重複
        try:
            dt = datetime.strptime(clock, "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=timezone(timedelta(hours=8)))
        except ValueError:
            continue
        summary = ("重要快訊。" + content) if r.get("important") else content
        items.append(NewsItem(
            title=content[:80], source="金十快訊",
            published_at=_iso(dt), summary=summary[:300],
            market="", authority=1))
    return items


class RealNewsSource:
    """NewsSource.fetch() over the verified free sources above.

    Per-source failures are collected in self.errors and skipped; if
    every source fails, raise NewsUnavailable (fail-closed)."""

    def __init__(self):
        self.errors: list = []

    def fetch(self, *, since: str, markets: tuple = ("TW", "US")) -> list:
        self.errors = []
        items: list = []
        jobs = []
        for url, name, market, authority in RSS_FEEDS:
            if market in markets:
                jobs.append((name, lambda u=url, n=name, m=market, a=authority:
                             _parse_rss(_fetch(u), n, m, a)))
        if "TW" in markets:
            jobs.append(("公開資訊觀測站重大訊息", _twse_major_announcements))
        if "US" in markets:
            jobs.append(("SEC EDGAR", _sec_8k))
            jobs.append(("金十快訊", _jin10_flash))
        for name, job in jobs:
            try:
                items.extend(job())
            except Exception as exc:  # recorded, never silently invented
                self.errors.append(f"{name}: {type(exc).__name__}: {exc}")
        if not items and self.errors:
            raise NewsUnavailable("all news sources failed: " + "; ".join(self.errors))
        return [i for i in items if i.published_at >= since]


# ------------------------------------------------------------------ indices
def _roc_date(s: str) -> str:
    return f"{int(s[:3]) + 1911:04d}-{s[3:5]}-{s[5:7]}"


def _tw_mis_indices() -> dict:
    """證交所基本市況（mis.twse.com.tw）加權/櫃買盤中即時。

    2026-12-15 實查：tse_t00.tw / otc_o00.tw 回當日盤中價與
    時間（10:18 加權 36,174.95、櫃買 279.74），y=昨收。
    MI_INDEX openapi 只有前一交易日收盤，盤中必須用這個才新。
    """
    data = json.loads(_fetch(
        "https://mis.twse.com.tw/stock/api/getStockInfo.jsp"
        "?ex_ch=tse_t00.tw|otc_o00.tw&json=1&delay=0",
        ua="Mozilla/5.0", force=True).decode("utf-8", "ignore")
        .strip() or "{}")
    out = {}
    for row in data.get("msgArray") or []:
        try:
            close, prev = float(row["z"]), float(row["y"])
            date = f"{row['d'][:4]}-{row['d'][4:6]}-{row['d'][6:8]}"
            when = f"{date}T{row['t']}+08:00"
        except (KeyError, TypeError, ValueError):
            continue
        name = "加權指數" if row.get("c") == "t00" else "櫃買指數"
        out[name] = {"name": name, "close": close,
                     "points": round(close - prev, 2),
                     "pct": round((close - prev) / prev * 100, 2)
                     if prev else 0.0,
                     "date": date, "datetime": when,
                     "source": "twse-mis"}
    if not out:
        raise DataUnavailable("TWSE MIS indices empty")
    return out


def _newest_wins(candidates: list, label: str, warnings: list) -> dict:
    """以新的為主（owner 2026-12-15）：比對各來源日期時間，最新
    者顯示、舊資料丟棄；同日期不一致標警告。未來時間候選剔除，
    不讓壞資料勝出後整條被 gate 丟掉。"""
    now = datetime.now(timezone(timedelta(hours=8)))
    def _dt(c):
        try:
            d = datetime.fromisoformat(c["datetime"])
        except (KeyError, TypeError, ValueError):
            return None
        return d if d.tzinfo else d.replace(
            tzinfo=timezone(timedelta(hours=8)))
    cands = [c for c in candidates if c and _dt(c)
             and _dt(c) <= now + timedelta(hours=2)]
    if not cands:
        cands = [c for c in candidates if c]
    newest = max(cands, key=_dt)
    for c in cands:
        if c is newest or c["date"] != newest["date"]:
            continue
        if newest["close"] and abs(c["close"] - newest["close"]) \
                / newest["close"] > 0.005:
            warnings.append(
                f"{label}同日來源不一致：最新 {newest['close']:,.2f}"
                f"（{newest['datetime'][:16]}）vs {c['close']:,.2f}"
                f"（{c['datetime'][:16]}），以新的為主")
    return newest


def tw_indices() -> dict:
    """加權/櫃買/類股：強制刷新多來源比對，以最新日期時間為主。

    來源：證交所 MI_INDEX（前一交易日收盤＋類股）、證交所基本
    市況 MIS（當日盤中）、Yahoo ^TWII（比對/備援）、櫃買中心
    openapi。舊資料丟棄不用；同日不一致進 warnings。
    """
    warnings: list = []
    sectors, trade_date, mi_taiex, tpex_old = [], None, None, None
    mi_error = None
    try:
        rows = json.loads(_fetch(
            "https://openapi.twse.com.tw/v1/exchangeReport/MI_INDEX",
            force=True).decode("utf-8"))
        if not rows:
            raise DataUnavailable("TWSE MI_INDEX empty")
        trade_date = _roc_date(rows[0]["日期"])
        sector_rows = []
        for r in rows:
            name = r["指數"]
            pct = float(r["漲跌百分比"])
            if name == "發行量加權股價指數":
                mi_taiex = {
                    "name": "加權指數",
                    "close": float(r["收盤指數"].replace(",", "")),
                    "pct": pct,
                    "points": float(r["漲跌點數"].replace(",", ""))
                    * (-1 if r["漲跌"] == "-" else 1),
                    "date": trade_date,
                    "datetime": f"{trade_date}T13:30:00+08:00",
                    "source": "twse-mi-index"}
            elif name.endswith("類指數") and "槓桿" not in name \
                    and "反向" not in name:
                sector_rows.append(
                    (name, float(r["收盤指數"].replace(",", "")), pct))
        sector_rows.sort(key=lambda x: x[2], reverse=True)
        sectors = sector_rows
    except Exception as exc:
        mi_error = exc
    try:
        trows = json.loads(_fetch(
            "https://www.tpex.org.tw/openapi/v1/tpex_index",
            force=True).decode("utf-8"))
        last = trows[-1]
        close, change = float(last["Close"]), float(last["Change"])
        d = f"{last['Date'][:4]}-{last['Date'][4:6]}-{last['Date'][6:8]}"
        tpex_old = {"name": "櫃買指數", "close": close,
                    "pct": round(change / (close - change) * 100, 2)
                    if close != change else 0.0,
                    "points": change, "date": d,
                    "datetime": f"{d}T13:30:00+08:00",
                    "source": "tpex-openapi"}
    except Exception:
        tpex_old = None
    mis = {}
    try:
        mis = _tw_mis_indices()
    except Exception as exc:
        warnings.append("__MIS_DOWN__")
    yahoo = None
    try:
        q = _yahoo_quote("%5ETWII")
        ydt = datetime.fromisoformat(q["timestamp"]).astimezone(
            timezone(timedelta(hours=8)))
        yahoo = {"name": "加權指數", "close": q["close"],
                 "pct": q["pct"], "points": q["points"],
                 "date": ydt.strftime("%Y-%m-%d"),
                 "datetime": ydt.isoformat(), "source": "yahoo"}
    except Exception:
        yahoo = None
    taiex_cands = [mi_taiex, mis.get("加權指數"), yahoo]
    if not any(taiex_cands):
        raise DataUnavailable(f"TWSE MI_INDEX failed: {mi_error}")
    taiex = _newest_wins(taiex_cands, "加權指數", warnings)
    tpex = None
    if mis.get("櫃買指數") or tpex_old:
        tpex = _newest_wins([tpex_old, mis.get("櫃買指數")],
                            "櫃買指數", warnings)
    warnings = [w for w in warnings if w != "__MIS_DOWN__"]
    source = taiex["source"]
    if source == "yahoo":
        source = "yahoo-fallback"
    return {"trade_date": taiex["date"], "taiex": taiex, "tpex": tpex,
            "sectors": sectors, "sectors_date": trade_date,
            "source": source, "warnings": warnings,
            "fallback_error": (f"TWSE MI_INDEX failed: {mi_error}"
                               if mi_error and source == "yahoo-fallback"
                               else None)}


US_INDEX_SYMBOLS = [("^GSPC", "S&P 500"), ("^IXIC", "Nasdaq 綜合"),
                    ("^DJI", "道瓊工業")]
US_SECTOR_ETFS = [("XLK", "科技"), ("XLF", "金融"), ("XLE", "能源"),
                  ("XLV", "醫療"), ("XLY", "非必需消費"), ("XLI", "工業"),
                  ("XLC", "通訊"), ("XLP", "必需消費"), ("XLU", "公用事業"),
                  ("XLRE", "房地產"), ("XLB", "原物料")]


def _yahoo_quote(symbol: str) -> dict:
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           "?range=5d&interval=1d")
    data = json.loads(_fetch(url, ua="Mozilla/5.0",
                             force=True).decode("utf-8"))
    result = data["chart"]["result"][0]
    meta = result["meta"]
    when = datetime.fromtimestamp(meta["regularMarketTime"], tz=timezone.utc)
    close = float(meta["regularMarketPrice"])
    # 清洗：meta 常缺 regularMarketChange（曾出現 +0.00 點配 +1.09%），
    # 改用日K收盤序列自算點數/漲跌幅，互相吻合才可信
    stamps = result.get("timestamp") or []
    raw = result["indicators"]["quote"][0]["close"]
    pairs = [(t, c) for t, c in zip(stamps, raw) if c]
    # 昨收以現價交易日（交易所時區）為錨：該日之前最後一根收盤
    try:
        from zoneinfo import ZoneInfo
        _tz = ZoneInfo(meta.get("exchangeTimezoneName") or "UTC")
    except Exception:
        _tz = timezone.utc
    market_day = when.astimezone(_tz).date()
    earlier = sorted(
        (datetime.fromtimestamp(t, tz=_tz).date(), c)
        for t, c in pairs
        if datetime.fromtimestamp(t, tz=_tz).date() < market_day)
    prev = None
    if earlier and (market_day - earlier[-1][0]).days <= 5:
        prev = earlier[-1][1]
    if prev is None:
        prev = meta.get("previousClose")
    if not isinstance(prev, (int, float)) or prev <= 0 or close <= 0:
        raise DataUnavailable(f"Yahoo {symbol} 無有效昨收，不編造漲跌")
    points = close - float(prev)
    pct = points / float(prev) * 100
    # 交易日以交易所時區計（美股 12/14 收盤台北已 12/15，標示不混）
    try:
        from zoneinfo import ZoneInfo
        trade_date = when.astimezone(
            ZoneInfo(meta.get("exchangeTimezoneName") or "UTC")
        ).strftime("%Y-%m-%d")
    except Exception:
        trade_date = when.strftime("%Y-%m-%d")
    return {"close": close, "pct": round(pct, 2),
            "points": round(points, 3), "timestamp": _iso(when),
            "trade_date": trade_date}


def us_indices() -> dict:
    # 強制刷新但平行抓，避免查詢等太久（replyToken 約 1 分鐘）
    from concurrent.futures import ThreadPoolExecutor
    jobs = [(sym, name, "index") for sym, name in US_INDEX_SYMBOLS] + \
           [(sym, f"{name}({sym})", "sector")
            for sym, name in US_SECTOR_ETFS]
    def one(job):
        sym, name, kind = job
        try:
            return kind, name, _yahoo_quote(sym), None
        except Exception as exc:
            return kind, name, None, str(exc)
    out = {"indices": [], "sectors": [], "errors": []}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for kind, name, q, err in pool.map(one, jobs):
            if err:
                out["errors"].append(f"{name}: {err}")
            elif kind == "index":
                out["indices"].append({"name": name, **q})
            else:
                out["sectors"].append((name, q["close"], round(q["pct"], 2),
                                       q["timestamp"]))
    out["indices"].sort(key=lambda i: [n for _, n in US_INDEX_SYMBOLS]
                        .index(i["name"]))
    out["sectors"].sort(key=lambda x: x[2], reverse=True)
    if not out["indices"]:
        raise DataUnavailable("US indices unavailable: " + "; ".join(out["errors"]))
    return out


# 美元/利率/匯率（owner 2026-12-13）：Yahoo 公開行情，2026-12-13 實查四代號皆可抓。
MACRO_SYMBOLS = [("DX-Y.NYB", "美元指數", "index"),
                 ("%5ETNX", "十年期美債殖利率", "yield"),
                 ("JPY=X", "美元兌日圓", "fx"),
                 ("TWD=X", "美元兌台幣", "fx")]


def _tx_mis_quote(market_type: str) -> dict | None:
    """期交所行情資訊網（mis.taifex.com.tw）近月台指期即時報價。

    MarketType 0=一般（日盤）、1=盤後（夜盤）。2026-12-15 實查：
    夜盤 TXFL6-M 36,630 -474（-1.28%）CDate 20261214 CTime
    045958，與 owner 截圖一致；CDate 為夜盤起始日，凌晨成交實際
    日期為次日。每日行情彙總太慢（舊夜盤會被當最新），故即時
    來源優先。偶回 520，重試 3 次。
    """
    payload = json.dumps({
        "MarketType": market_type, "SymbolType": "F", "KindID": "1",
        "CID": "TXF", "ExpireMonth": "", "RowSize": "全部",
        "PageNo": "", "SortColumn": "", "AscDesc": "A"}).encode()
    last_exc = None
    for _ in range(2):  # 查詢強制刷新要在 replyToken 視窗內完成
        try:
            req = urllib.request.Request(
                "https://mis.taifex.com.tw/futures/api/getQuoteList",
                data=payload,
                headers={"Content-Type": "application/json",
                         "User-Agent": "Mozilla/5.0",
                         "Referer": "https://mis.taifex.com.tw/futures/"})
            with urllib.request.urlopen(req, timeout=6) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            quotes = (data.get("RtData") or {}).get("QuoteList") or []
            for q in quotes:
                if not re.fullmatch(r"TXF[A-L]\d-[FM]",
                                    q.get("SymbolID") or ""):
                    continue
                last = float(q["CLastPrice"] or 0)
                if last <= 0:
                    return None  # 近月該時段尚無成交（盤前）
                cdate, ctime = q["CDate"], (q["CTime"] or "000000")
                dt = datetime.strptime(cdate + ctime, "%Y%m%d%H%M%S")
                if market_type == "1" and dt.hour < 15:
                    dt += timedelta(days=1)  # 夜盤凌晨屬次日
                name = q.get("DispCName") or ""
                m = re.search(r"(\d{2})(\d)$", name)
                month = (f"202{m.group(2)}{m.group(1)}" if m else "")
                return {"date": dt.strftime("%Y-%m-%d"),
                        "time": dt.strftime("%H:%M"),
                        "datetime": dt.isoformat(),
                        "last": last,
                        "change": float(q["CDiff"] or 0),
                        "pct": float(q["CDiffRate"] or 0),
                        "volume": None, "contract_month": month}
            return None
        except Exception as exc:  # 520 等暫時錯誤重試
            last_exc = exc
            time.sleep(0.5)
    raise DataUnavailable(f"TAIFEX MIS failed: {last_exc}")


def _tx_session_name(dt: datetime) -> str:
    """依 Asia/Taipei 時間判時段：日盤 08:45–13:45、夜盤
    15:00–次日 05:00；其餘（盤前/午休後）歸最近已收時段。"""
    mins = dt.hour * 60 + dt.minute
    if 8 * 60 + 45 <= mins <= 13 * 60 + 45:
        return "日盤"
    if mins >= 15 * 60 or mins <= 5 * 60:
        return "夜盤"
    return "日盤" if mins > 13 * 60 + 45 else "夜盤"


def _tx_cnyes_quote() -> tuple[str, dict] | None:
    """鉅亨網公開行情台指期近月（備援，owner 2026-12-15 找替代來源）。

    2026-12-15 實查：ws.api.cnyes.com TWF:TXF:FUTURES 免 key，
    欄位 6=最新價、11=漲跌、56=漲跌%、200007=報價時間
    （epoch 秒，換算 Asia/Taipei 顯示與比對）；實測台北
    10:46 報 36,243 -861（-2.32%），與盤中加權 -2.3% 一致。
    TradingView TXF1! 只有日線延遲（12/14 15:00 台北）、SGX
    403、Wantgoo/Goodinfo/Investing 403、Stooq 逾時，皆不用。
    """
    try:
        req = urllib.request.Request(
            "https://ws.api.cnyes.com/ws/api/v1/quote/quotes/"
            "TWF:TXF:FUTURES",
            headers={"User-Agent": "Mozilla/5.0",
                     "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        rows = data.get("data") or []
        if not rows:
            return None
        q = rows[0]
        last = float(q["6"] or 0)
        if last <= 0:
            return None
        tz = timezone(timedelta(hours=8))
        dt = datetime.fromtimestamp(float(q["200007"]), tz)
        return _tx_session_name(dt), {
            "date": dt.strftime("%Y-%m-%d"),
            "time": dt.strftime("%H:%M"),
            "datetime": dt.replace(tzinfo=None).isoformat(),
            "last": last,
            "change": float(q["11"] or 0),
            "pct": float(q["56"] or 0),
            "volume": None, "contract_month": ""}
    except Exception as exc:
        raise DataUnavailable(f"CNYES TX failed: {exc}") from exc


def _tx_near_month(now: datetime | None = None) -> str:
    """近月推算（Asia/Taipei）：結算日為每月第三個星期三，
    結算日後換次月。每日彙總抓不到時補合約月份顯示。"""
    now = now or datetime.now(timezone(timedelta(hours=8)))
    y, m = now.year, now.month
    first = datetime(y, m, 1)
    settle_day = 1 + (2 - first.weekday()) % 7 + 14  # 第三個星期三
    if now.day > settle_day:
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return f"{y}{m:02d}"


def _tx_stale(latest: dict, now: datetime | None = None) -> bool:
    """平日已過夜盤結束（05:00）卻只有前一日以前的報價＝過期，
    舊資料丟棄不用（owner 2026-12-15 以新的為主）。週末不判過期。"""
    now = now or datetime.now(timezone(timedelta(hours=8)))
    return (now.weekday() < 5 and now.hour >= 5
            and latest["date"] < now.strftime("%Y-%m-%d"))


def tx_futures() -> dict:
    """台指期近月全日盤：強制刷新即時＋每日彙總比對，以新的為主。

    即時（mis）與每日行情都抓，依報價日期時間取最新；同日數字
    不一致標 warnings；最新仍是前一日舊資料（即時中斷）則丟棄
    回 DataUnavailable，不拿舊夜盤/日盤冒充最新。
    """
    def _safe(mt):
        try:
            return _tx_mis_quote(mt)
        except DataUnavailable:
            return None
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as pool:
        day, night = pool.map(_safe, ("0", "1"))
    warnings = []
    daily = None
    try:
        daily = _tx_futures_daily()
    except DataUnavailable:
        warnings.append("期交所每日行情暫時抓不到")
    cnyes = None
    try:
        cnyes = _tx_cnyes_quote()
    except DataUnavailable:
        warnings.append("鉅亨網台指期暫時抓不到")
    # 候選：(時段, 報價, 來源)；每日彙總的夜盤歸屬其 Date 05:00。
    # 期交所即時主、鉅亨備援、每日彙總最後，依台北時間取最新。
    cands = []
    if day:
        cands.append(("日盤", day, "mis"))
    if night:
        cands.append(("夜盤", night, "mis"))
    if cnyes:
        cands.append((cnyes[0], cnyes[1], "cnyes"))
    if daily:
        if daily.get("day"):
            cands.append(("日盤", daily["day"], "daily"))
        if daily.get("night"):
            cands.append(("夜盤", daily["night"], "daily"))
    if not cands:
        raise DataUnavailable("TAIFEX TX quotes unavailable")
    latest_name, latest, source = max(cands, key=lambda x: x[1]["datetime"])
    for name, q, src in cands:
        if q is latest or q["date"] != latest["date"] or name != latest_name:
            continue
        if latest["last"] and abs(q["last"] - latest["last"]) \
                / latest["last"] > 0.005:
            warnings.append(
                f"台指期{latest_name}同日來源不一致：最新 "
                f"{latest['last']:,.0f}（{latest['datetime'][:16]}）vs "
                f"{q['last']:,.0f}（{q['datetime'][:16]}），以新的為主")
    # 備援已接上（有新鮮報價）就不對外警告來源失敗，避免工程訊息外露
    warnings = [w for w in warnings if "抓不到" not in w]
    if _tx_stale(latest):
        raise DataUnavailable(
            f"台指期即時來源中斷，僅剩 {latest['date']} 舊資料，"
            "已丟棄不用（不冒充最新）")
    # 另一時段也以新的為主、過期丟棄
    other_name = "夜盤" if latest_name == "日盤" else "日盤"
    others = [(q, src) for n, q, src in cands if n == other_name]
    other = max(others, key=lambda x: x[0]["datetime"])[0] if others else None
    if other and _tx_stale(other):
        other = None
    month = latest.get("contract_month") or \
        (daily or {}).get("contract_month", "") or _tx_near_month()
    return {"contract_month": month,
            "day": latest if latest_name == "日盤" else other,
            "night": latest if latest_name == "夜盤" else other,
            "latest_session": latest_name, "latest": latest,
            "date": latest["date"], "source": source,
            "warnings": warnings}


def _tx_futures_daily() -> dict:
    """台指期近月全日盤（期交所 openapi DailyMarketReportFut，官方免費）。

    2026-12-15 實查：Yahoo 無台指期代號（TX=F 等皆 404）；期交所
    每日行情含 TradingSession 一般（日盤 08:45–13:45）與盤後
    （夜盤 15:00–次日 05:00）兩列。近月＝最小的 6 碼合約月份
    （排除跨月價差列）。歸屬原則（期交所盤後交易制度）：盤後
    時段交易屬於次一一般交易時段，即 Date=X 的盤後列是前一
    營業日 15:00 起的夜盤、在 X 日盤之前，不是 X 日盤之後。
    故全日盤順序夜盤→日盤；同 Date 兩列齊全時最新是日盤，
    只有盤後列時（日盤尚未公布）最新才是夜盤。此為每日行情
    彙總、非即時逐筆，日期以期交所 Date 為準。
    """
    try:
        rows = json.loads(_fetch(
            "https://openapi.taifex.com.tw/v1/DailyMarketReportFut",
            ua="Mozilla/5.0", accept="application/json",
            force=True).decode("utf-8"))
    except Exception as exc:
        raise DataUnavailable(f"TAIFEX DailyMarketReportFut failed: {exc}") from exc
    tx = [r for r in rows if r.get("Contract") == "TX"
          and re.fullmatch(r"\d{6}", r.get("ContractMonth(Week)") or "")]
    if not tx:
        raise DataUnavailable("TAIFEX TX rows missing")
    month = min(r["ContractMonth(Week)"] for r in tx)
    sessions = {}
    for r in tx:
        if r["ContractMonth(Week)"] != month:
            continue
        try:
            _d = f"{r['Date'][:4]}-{r['Date'][4:6]}-{r['Date'][6:8]}"
            sessions[r["TradingSession"]] = {
                "date": _d,
                "datetime": _d + ("T05:00:00" if r["TradingSession"] == "盤後"
                                  else "T13:45:00"),
                "last": float(r["Last"]),
                "change": float(r["Change"]),
                "pct": float(str(r["%"]).rstrip("%")),
                "volume": int(float(r["Volume"])) if str(
                    r.get("Volume", "")).replace(".", "").isdigit() else None,
            }
        except (KeyError, TypeError, ValueError):
            continue
    day, night = sessions.get("一般"), sessions.get("盤後")
    if not day and not night:
        raise DataUnavailable("TAIFEX TX near-month sessions unparseable")
    # 盤後歸屬次一交易日：同 Date 夜盤在日盤之前，日盤齊全時
    # 最新是日盤；只有盤後列（日盤未公布）最新才是夜盤。
    latest_name = "日盤" if day else "夜盤"
    return {"contract_month": month, "day": day, "night": night,
            "latest_session": latest_name,
            "latest": day or night,
            "date": (day or night)["date"], "source": "daily"}


def macro_quotes() -> list:
    """逐項抓取（平行），單項失敗回 error 顯示資料不足，不整批失敗。"""
    from concurrent.futures import ThreadPoolExecutor
    def one(item):
        symbol, name, kind = item
        try:
            return {"name": name, "kind": kind, **_yahoo_quote(symbol)}
        except Exception as exc:
            return {"name": name, "kind": kind, "error": str(exc)}
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(one, MACRO_SYMBOLS))
