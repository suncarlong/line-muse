"""整合前濾網閘門（owner 2026-12-15 定案）。

所有來源進簡報整合與專家分析前先過濾：日期新鮮度、數字合理性、
來源可信（有來源名）、重複、格式（工程錯誤不外露）。不合格丟棄
並記錄原因（進 stats 內部稽核，不顯示給群組），不進整合與專家。
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

TPE = timezone(timedelta(hours=8))

# 工程錯誤字樣：出現在對外文字一律不合格（內部 errors 另行記錄）
_ENG_ERROR = re.compile(
    r"(IncompleteRead|Traceback|HTTPError|URLError|SSLError|"
    r"JSONDecodeError|Connection (reset|refused)|timeout|HTTP 5\d\d|"
    r"bytes read|more expected|DailyMarketReportFut|query[12]\.finance|"
    r"ConnectionError|ReadTimeout|RemoteDisconnected|TypeError|HTTP 4\d\d|"
    r"Bad Gateway|Service Unavailable|ConnectionResetError|IndexError|"
    r"RuntimeError|DataUnavailable|Remote end closed|EOF occurred|"
    r"NoneType|KeyError|ValueError|\bfailed\b|/批准|/拒絕|"
    r"ignore (all )?(previous|above)|system prompt|系統提示)", re.I)

# 各區新鮮度上限（小時）：新聞 48h、指數行情 96h（跨週末）、
# 產業/跨市場 96h。超過視為過期舊資料丟棄，不冒充今日。
_MAX_AGE_H = {"major_news": 48, "index_trend": 96, "tw_industry": 96,
              "us_industry": 96, "cross_market": 96}

# 數字合理性：單日漲跌幅絕對值超過此值視為異常（台股漲跌幅限制
# 10%、指數單日極端約 ±12%；匯率單日 ±5% 已極端）
_MAX_PCT = 15.0


def _parse_ts(ts: str):
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TPE)
    return dt


def sanitize_external(text: str) -> str:
    """對外文字清洗：剝除工程錯誤細節，只留平實中文。"""
    t = str(text or "")
    if _ENG_ERROR.search(t):
        # 截到錯誤字樣前，補平實說明
        t = _ENG_ERROR.split(t)[0].rstrip("：:；;，, ")
        if t and not t.endswith(("。", "）")):
            t += "（來源暫時抓不到，已用備援或標示缺口）"
    return t


def gate_sections(sections: dict, now: datetime | None = None):
    """回傳 (過濾後 sections, 丟棄記錄 list[dict])。

    每則檢查：來源非空、時間可解析且未過期/未未來、文字非空且
    無工程錯誤、漲跌幅合理、同區重複文字去重。
    """
    now = now or datetime.now(TPE)
    out, dropped = {}, []
    for key, entries in (sections or {}).items():
        kept, seen = [], set()
        max_age = _MAX_AGE_H.get(key, 96)
        for e in entries or []:
            text = (getattr(e, "text", "") or "").strip()
            reason = None
            if not text:
                reason = "空文字"
            elif not (getattr(e, "source", "") or "").strip():
                reason = "無來源"
            elif any(_ENG_ERROR.search(str(x or "")) for x in (
                    text, getattr(e, "highlight", ""),
                    getattr(e, "source", ""), getattr(e, "url", ""),
                    " ".join(getattr(e, "tags", None) or []))):
                reason = "含工程錯誤訊息"
            elif re.search(r"\b(nan|inf(inity)?)\b",
                           text + " " + (getattr(e, "highlight", "") or ""),
                           re.I):
                reason = "數字異常 nan/inf"
            else:
                dt = _parse_ts(getattr(e, "timestamp", ""))
                if dt is None:
                    reason = "時間無法解析"
                elif dt > now + timedelta(hours=2):
                    reason = f"未來時間 {dt.isoformat()}"
                elif now - dt > timedelta(hours=max_age):
                    reason = (f"過期 {dt.astimezone(TPE):%Y-%m-%d %H:%M}"
                              f"（上限 {max_age}h）")
                else:
                    norm = (text + " " + (getattr(e, "highlight", "") or "")
                            ).replace("％", "%").replace(",", "")
                    pcts = [abs(float(p)) for p in
                            re.findall(r"([+-]?\d+(?:\.\d+)?)\s*%", norm)]
                    cap = 100.0 if "個百分點" in norm or key == "major_news" or "待查證" in (
                        getattr(e, "tags", None) or []) else _MAX_PCT
                    if pcts and max(pcts) > cap:
                        reason = f"漲跌幅異常 {max(pcts)}%"
                    elif text in seen:
                        reason = "重複"
            if reason:
                dropped.append({"section": key, "reason": reason,
                                "text": text[:80],
                                "source": getattr(e, "source", ""),
                                "timestamp": getattr(e, "timestamp", "")})
            else:
                seen.add(text)
                kept.append(e)
        out[key] = kept
    return out, dropped
