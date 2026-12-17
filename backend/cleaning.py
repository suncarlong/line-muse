"""資料清洗層（owner 2026-12-12「你這資料沒洗過」）.

進濾網前先洗：HTML entity 解碼、標籤去除、空白/換行正規化、
全形標點統一、時間統一轉台北時間 ISO、來源名稱正規化。
每項修正都計數（CleaningStats），清洗前後差異可稽核。
數值合理性檢查也在這裡：漲跌幅/點數互相矛盾或異常幅度標記待查證，
不直接刪資料、也不默默相信。
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .news import NewsItem

TPE = timezone(timedelta(hours=8))

_TAG_RE = re.compile(r"<[^>]+>")
_ENTITY_RE = re.compile(r"&(?:#\d+|#x[0-9a-fA-F]+|[a-zA-Z]+);")
_ZW_RE = re.compile(r"[​-‏﻿]")
_WS_RE = re.compile(r"\s+")
_SPACE_BEFORE_PUNCT = re.compile(r"\s+([，。！？；：、％%）」』])")
_SPACE_AFTER_OPEN = re.compile(r"([（「『])\s+")
_FULLWIDTH = str.maketrans({"％": "%", "　": " ", "：": "："})


@dataclass
class CleaningStats:
    total: int = 0
    entity_fixed: int = 0        # HTML entity 解碼（&#40644; &amp; 等）
    tag_stripped: int = 0        # HTML 標籤去除
    whitespace_fixed: int = 0    # 換行/多餘空白正規化
    title_changed: int = 0
    summary_changed: int = 0
    time_normalized: int = 0     # 非台北時區 → 台北時間
    time_unparseable: int = 0
    dropped_empty: int = 0       # 清洗後標題空白丟棄
    examples: list = field(default_factory=list)

    def summary(self) -> str:
        return (f"清洗 {self.total} 則：entity 解碼 {self.entity_fixed}、"
                f"標籤去除 {self.tag_stripped}、空白正規化 "
                f"{self.whitespace_fixed}、標題修正 {self.title_changed}、"
                f"摘要修正 {self.summary_changed}、時間轉台北 "
                f"{self.time_normalized}、空標題丟棄 {self.dropped_empty}")

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}


def clean_text(text: str) -> tuple:
    """回傳 (清洗後文字, {entity, tag, whitespace} 是否有修正)。"""
    raw = text or ""
    flags = {"entity": bool(_ENTITY_RE.search(raw)),
             "tag": bool(_TAG_RE.search(raw)), "whitespace": False}
    out = raw
    for _ in range(3):  # 雙重編碼 &amp;#40644; 也解得掉
        decoded = html.unescape(out)
        if decoded == out:
            break
        out = decoded
    out = _TAG_RE.sub(" ", out)
    out = _ZW_RE.sub("", out)
    out = out.translate(_FULLWIDTH)
    collapsed = _WS_RE.sub(" ", out).strip()
    collapsed = _SPACE_BEFORE_PUNCT.sub(r"\1", collapsed)
    collapsed = _SPACE_AFTER_OPEN.sub(r"\1", collapsed)
    # 截斷殘留：結尾孤立的開括號/引號去掉，不臆測補字
    collapsed = re.sub(r"[（「『【\[]\s*$", "", collapsed).strip()
    flags["whitespace"] = collapsed != out.strip()
    return collapsed, flags


def parse_dt(iso: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat((iso or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def to_taipei_iso(iso: str) -> str:
    dt = parse_dt(iso)
    return dt.astimezone(TPE).isoformat() if dt else iso


def fmt_taipei(iso: str) -> str:
    """顯示用統一格式：2026-12-12 13:20（台北）。"""
    dt = parse_dt(iso)
    if not dt:
        return iso
    return dt.astimezone(TPE).strftime("%Y-%m-%d %H:%M") + "（台北）"


def clean_item(item: NewsItem, stats: CleaningStats) -> NewsItem | None:
    title, tf = clean_text(item.title)
    summary, sf = clean_text(item.summary)
    source, _ = clean_text(item.source)
    stats.total += 1
    if tf["entity"] or sf["entity"]:
        stats.entity_fixed += 1
    if tf["tag"] or sf["tag"]:
        stats.tag_stripped += 1
    if tf["whitespace"] or sf["whitespace"]:
        stats.whitespace_fixed += 1
    if title != item.title:
        stats.title_changed += 1
        if len(stats.examples) < 5:
            stats.examples.append({"before": item.title[:80],
                                   "after": title[:80]})
    if summary != item.summary:
        stats.summary_changed += 1
    dt = parse_dt(item.published_at)
    if dt is None:
        stats.time_unparseable += 1
        published = item.published_at
    else:
        published = dt.astimezone(TPE).isoformat()
        if dt.utcoffset() != timedelta(hours=8):
            stats.time_normalized += 1
    if not title:
        stats.dropped_empty += 1
        return None
    return NewsItem(title=title, source=source or item.source,
                    published_at=published, url=(item.url or "").strip(),
                    summary=summary, market=item.market,
                    authority=item.authority,
                    merged_sources=list(item.merged_sources),
                    duplicate_count=item.duplicate_count)


def clean_items(items: list) -> tuple:
    stats = CleaningStats()
    cleaned = [c for c in (clean_item(i, stats) for i in items) if c]
    return cleaned, stats


# ------------------------------------------------------------ 數值合理性
def check_quote(name: str, close: float, points: float, pct: float,
                *, max_pct: float = 12.0) -> list:
    """指數/股價合理性：點數與百分比須互相吻合、幅度異常標記。

    回傳警示清單（空=正常）。異常只標記待查證，不刪資料。"""
    warnings = []
    if close <= 0:
        warnings.append(f"{name} 收盤價異常（{close}）待查證")
        return warnings
    prev = close - points
    if prev > 0 and points != 0:
        implied = points / prev * 100
        if abs(implied - pct) > 0.35:
            warnings.append(
                f"{name} 點數與漲跌幅不一致（{points:+,.2f} 點推得 "
                f"{implied:+.2f}%，來源標 {pct:+.2f}%）待查證")
    if points == 0 and abs(pct) >= 0.05:
        warnings.append(f"{name} 漲跌點數為 0 但漲跌幅 {pct:+.2f}% 待查證")
    if abs(pct) > max_pct:
        warnings.append(f"{name} 單日漲跌幅 {pct:+.2f}% 超過 {max_pct}% 待查證")
    return warnings


def cross_check(name: str, close_a: float, close_b: float,
                *, tol_pct: float = 0.5) -> list:
    """雙來源收盤價交叉比對（例：TWSE 加權 vs Yahoo ^TWII）。"""
    if close_a <= 0 or close_b <= 0:
        return [f"{name} 交叉比對缺一來源待查證"]
    diff = abs(close_a - close_b) / close_a * 100
    if diff > tol_pct:
        return [f"{name} 雙來源收盤不一致（{close_a:,.2f} vs "
                f"{close_b:,.2f}，差 {diff:.2f}%）待查證"]
    return []


def cross_check_dated(name: str, close_a: float, trade_date: str,
                      series: list, *, tol_pct: float = 0.5) -> list:
    """日期對齊的雙來源比對：只跟序列中與 trade_date 同日的那根比。

    series 為 [(YYYY-MM-DD, close)]（例：Yahoo ^TWII 日K）。第二來源
    落後、還沒有該交易日資料時不比對、不警告——拿前一交易日收盤跟
    今日收盤比，漲跌幅本身就會超過門檻，製造假警告（2026-12-15
    簡報誤報：證交所 12/14 收 37,028.17 vs Yahoo 尚停在前一交易日
    36,814.39）。同日真的差超過門檻時警告照常保留。"""
    same_day = [close for date, close in series if date == trade_date]
    if not same_day:
        return []
    return cross_check(name, close_a, same_day[-1], tol_pct=tol_pct)
