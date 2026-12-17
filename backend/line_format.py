"""LINE 純文字排版工具。

LINE 會把逗號小數、ISO 日期與長數字串誤判成電話連結，因此所有
送進 LINE 的文字先經這裡清洗；HTML 簡報仍保留原始精度。URL 不清洗，
避免破壞連結本身。
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

_TPE = timezone(timedelta(hours=8))

_URL_RE = re.compile(r"https?://\S+")
_ISO_DATETIME_RE = re.compile(
    r"\b(\d{4})-(\d{1,2})-(\d{1,2})[T ](\d{1,2}):(\d{2})"
    r"(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?")
_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")
_SLASH_DATE_RE = re.compile(r"(?<!\d)(\d{4})/(\d{1,2})/(\d{1,2})(?!\d)")
_COMMA_NUMBER_RE = re.compile(r"(?<![\d.])-?\d{1,3}(?:,\d{3})+(?:\.\d+)?")
_LONG_DECIMAL_RE = re.compile(r"(?<![\d.])-?\d{5,}\.\d+")
_HYPHEN_DIGITS_RE = re.compile(r"(?<![\d-])\d+(?:-\d+){1,}(?![\d-])")
_LONG_DIGITS_RE = re.compile(r"(?<![\d.])\d{8,}(?![\d.])")


def _to_taipei(text: str):
    """ISO timestamp -> 台北時間 datetime；無時區視為台北時間。
    Yahoo 等 UTC 時間必須換算，否則顯示差 8 小時（2026-12-15 截圖）。"""
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})[T ](\d{1,2}):(\d{2})"
                  r"(?::(\d{2}))?(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?", text)
    if not m:
        return None
    tz = _TPE
    z = m.group(7)
    if z == "Z":
        tz = timezone.utc
    elif z:
        sign = 1 if z[0] == "+" else -1
        zz = z[1:].replace(":", "")
        oh, om = int(zz[:2]), int(zz[2:4])
        if oh > 14 or om > 59:
            return None
        tz = timezone(sign * timedelta(hours=oh, minutes=om))
    try:
        dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                      int(m.group(4)), int(m.group(5)),
                      int(m.group(6) or 0), tzinfo=tz)
    except ValueError:
        return None
    return dt.astimezone(_TPE)


def short_date(value: object) -> str:
    """2026-12-11 / ISO timestamp -> 12/11（台北日期）。"""
    text = str(value or "").strip()
    dt = _to_taipei(text)
    if dt:
        return f"{dt.month}/{dt.day}"
    match = _ISO_DATE_RE.search(text) or _SLASH_DATE_RE.search(text)
    if match:
        return f"{int(match.group(2))}/{int(match.group(3))}"
    return text


def short_datetime(value: object) -> str:
    """ISO timestamp -> 台北時間 12/11 18:30；只有日期時回 12/11。"""
    text = str(value or "").strip()
    dt = _to_taipei(text)
    if dt:
        return f"{dt.month}/{dt.day} {dt:%H:%M}"
    return short_date(text)


def _format_large_number(raw: str) -> str:
    value = float(raw.replace(",", ""))
    sign = "-" if value < 0 else ""
    magnitude = abs(value)
    if magnitude >= 10000:
        return f"{sign}{magnitude:.0f}"
    if magnitude >= 1000:
        text = f"{magnitude:.1f}".rstrip("0").rstrip(".")
        return sign + text
    text = f"{magnitude:.2f}".rstrip("0").rstrip(".")
    return sign + text


def _clean_segment(text: str) -> str:
    text = _ISO_DATETIME_RE.sub(lambda m: short_datetime(m.group(0)), text)
    text = _ISO_DATE_RE.sub(
        lambda m: f"{int(m.group(2))}/{int(m.group(3))}", text)
    text = _SLASH_DATE_RE.sub(
        lambda m: f"{int(m.group(2))}/{int(m.group(3))}", text)
    text = _COMMA_NUMBER_RE.sub(
        lambda m: _format_large_number(m.group(0)), text)
    text = _LONG_DECIMAL_RE.sub(
        lambda m: _format_large_number(m.group(0)), text)

    def break_hyphens(match: re.Match) -> str:
        raw = match.group(0)
        # 短的區間/比例保留；電話式長串以空格斷開。
        if len(raw.replace("-", "")) < 7:
            return raw
        return raw.replace("-", " ")

    text = _HYPHEN_DIGITS_RE.sub(break_hyphens, text)

    def break_long(match: re.Match) -> str:
        raw = match.group(0)
        return " ".join(raw[i:i + 4] for i in range(0, len(raw), 4))

    return _LONG_DIGITS_RE.sub(break_long, text)


def sanitize_line_text(value: object) -> str:
    """清洗 LINE 易誤判連結的數字/日期，URL 原樣保留。"""
    text = str(value or "")
    parts: list[str] = []
    cursor = 0
    for match in _URL_RE.finditer(text):
        parts.append(_clean_segment(text[cursor:match.start()]))
        parts.append(match.group(0))
        cursor = match.end()
    parts.append(_clean_segment(text[cursor:]))
    return "".join(parts)


def truncate_line(text: object, limit: int) -> str:
    clean = " ".join(sanitize_line_text(text).split())
    if len(clean) <= limit:
        return clean
    return clean[:max(0, limit - 1)].rstrip() + "…"


def format_number(value: float, *, digits: int = 2) -> str:
    """查詢回覆用數字：不加千分位逗號，避免 LINE 誤判電話。"""
    text = f"{abs(value):.{digits}f}".rstrip("0").rstrip(".")
    return ("-" if value < 0 else "") + text
