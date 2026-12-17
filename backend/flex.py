"""LINE Flex Message 卡片（群組回覆圖形化，owner 2026-12-12）。

卡片仍走 reply，不扣額度。文字一律平實說法、數字先清洗，
避免 LINE 把數字誤判成電話連結。altText 給通知列與舊版 LINE 用。
"""
from __future__ import annotations

import os
import re

from .news import INDEX_GROUPS, index_group
from .stock_names import label
from .line_format import (format_number, sanitize_line_text, short_date,
                          short_datetime, truncate_line)

DARK = "#1c1c1e"
GOLD = "#e8c15a"
TEXT = "#eeeeee"
MUTED = "#aaaaaa"
UP = "#e5534b"      # 台股紅漲
DOWN = "#3fb950"    # 台股綠跌
SEVERITY = {"high": "高", "medium": "中", "low": "低"}
# 完整簡報固定網址：data 沒帶 url 時卡片按鈕也要在（雙保險）。
BRIEFING_URL = os.environ.get(
    "BRIEFING_URL", "https://your-relay.example.workers.dev/briefing")


def _t(text, *, size="sm", color=TEXT, weight=None, wrap=True,
       margin=None, flex=None, align=None):
    comp = {"type": "text", "text": sanitize_line_text(text),
            "size": size, "color": color, "wrap": wrap}
    if weight:
        comp["weight"] = weight
    if margin:
        comp["margin"] = margin
    if flex is not None:
        comp["flex"] = flex
    if align:
        comp["align"] = align
    return comp


def _sep(margin="md"):
    return {"type": "separator", "margin": margin, "color": "#333333"}


def _bubble(title: str, subtitle: str, body: list, *,
            button_label: str = "", button_url: str = "",
            alt_text: str = "", hero_url: str = "",
            hero_aspect: str = "1000:560") -> dict:
    contents = {
        "type": "bubble",
        "size": "mega",
        "header": {
            "type": "box", "layout": "vertical",
            "backgroundColor": DARK, "paddingAll": "16px",
            "contents": [
                _t(title, size="lg", color=GOLD, weight="bold"),
                _t(subtitle, size="xs", color=MUTED, margin="sm"),
            ],
        },
        "body": {
            "type": "box", "layout": "vertical",
            "backgroundColor": DARK, "paddingAll": "16px",
            "contents": body,
        },
        "styles": {"header": {"backgroundColor": DARK},
                   "body": {"backgroundColor": DARK},
                   "footer": {"backgroundColor": DARK}},
    }
    if hero_url:
        contents["hero"] = {
            "type": "image", "url": hero_url, "size": "full",
            "aspectRatio": hero_aspect, "aspectMode": "cover",
            "backgroundColor": DARK,
        }
    if button_label and button_url:
        contents["footer"] = {
            "type": "box", "layout": "vertical",
            "backgroundColor": DARK, "paddingAll": "16px",
            "contents": [{
                "type": "button", "style": "primary", "color": GOLD,
                "height": "sm",
                "action": {"type": "uri", "label": button_label,
                           "uri": button_url},
            }],
        }
    return {"type": "flex",
            "altText": truncate_line(alt_text or title, 400),
            "contents": contents}


def _pct_color(text: str) -> str:
    match = re.search(r"([+-]\d+(?:\.\d+)?)%", text or "")
    if not match:
        return TEXT
    return UP if float(match.group(1)) > 0 else DOWN


def briefing_flex(data: dict) -> dict:
    # 收斂卡片（owner 2026-12-15）：主席結論＋專家一句建議＋匯率一行，
    # 新聞/指數明細收進完整簡報按鈕，不在卡片重複堆。
    summary = data.get("summary") or {}
    sections = data.get("sections") or {}
    idx = sections.get("index_trend") or []
    conclusion = data.get("conclusion")
    if not conclusion:
        from .experts import chairman_conclusion
        conclusion = chairman_conclusion(
            sections, data.get("experts") or [], summary)
    body = [_t("主席收斂結論", color=GOLD, weight="bold"),
            _t("今日一句話：" + truncate_line(conclusion["headline"], 110),
               margin="sm"),
            _t("三個重點", size="xs", color=GOLD, weight="bold",
               margin="md")]
    body += [_t("・" + truncate_line(p, 80), size="xs", margin="sm")
             for p in conclusion.get("points", [])]
    body.append(_t("一個風險：" + truncate_line(conclusion.get("risk", ""), 90),
                   size="xs", color=UP, margin="md"))
    for gname in ("台股現貨", "台指期全日盤"):
        grp = [e for e in idx
               if index_group(e["text"], e.get("tags")) == gname]
        if grp:
            body.append(_t(f"【{gname}】" +
                           truncate_line(grp[0]["text"], 90),
                           size="xs", color=_pct_color(grp[0]["text"]),
                           margin="sm"))
    macro = [e for e in idx
             if {"匯率", "利率"} & set(e.get("tags") or [])]
    if macro:
        parts = []
        for e in macro:
            head = e["text"].split("，")[0]
            m = re.search(r"([+-]\d+(?:\.\d+)?)%", e["text"])
            parts.append(head + (f"（{m.group(1)}%）" if m else ""))
        body.append(_t("【美元／利率／匯率】" + "｜".join(parts),
                       size="xs", color=MUTED, margin="md"))
    experts = data.get("experts") or []
    if experts:
        body += [_sep(), _t("五專家一句建議", color=GOLD, weight="bold",
                            margin="md")]
        for ex in experts:
            body.append(_t(f"【{ex['name']}】" +
                           truncate_line(ex["advice"], 70),
                           size="xs", margin="sm"))
    body.append(_t("資訊整理，非投資建議", size="xxs", color=MUTED,
                   margin="lg"))
    return _bubble(
        "胖橘小幫手｜每日簡報",
        short_date(data.get("date", "")),
        body,
        button_label="查看完整簡報",
        button_url=data.get("url") or BRIEFING_URL,
        alt_text="每日簡報：" + truncate_line(conclusion["headline"], 200))


def section_flex(data: dict, key: str, title: str, limit: int = 5) -> dict:
    entries = (data.get("sections") or {}).get(key) or []
    body = []
    if not entries:
        body.append(_t("目前資料不足，稍後再試。", color=MUTED))
    shown = entries[:limit]
    if key == "index_trend":
        shown = [e for g in INDEX_GROUPS for e in shown
                 if index_group(e["text"], e.get("tags")) == g]
    last_group = None
    for i, entry in enumerate(shown):
        if key == "index_trend":
            g = index_group(entry["text"], entry.get("tags"))
            if g != last_group:
                if i:
                    body.append(_sep())
                body.append(_t(f"【{g}】", size="xs", color=GOLD,
                               weight="bold",
                               margin="md" if i else None))
                last_group = g
        elif i:
            body.append(_sep())
        body.append(_t(truncate_line(entry["text"], 160),
                       color=_pct_color(entry["text"]),
                       margin="md" if i else None))
        if entry.get("highlight"):
            body.append(_t("重點：" + truncate_line(entry["highlight"], 80),
                           size="xs", color=GOLD, margin="sm"))
        body.append(_t(
            f"{entry['source']}｜{short_datetime(entry['timestamp'])}",
            size="xxs", color=MUTED, margin="sm"))
    experts = data.get("experts") or []
    if experts:
        body += [_sep(), _t("五專家一句建議", color=GOLD, weight="bold",
                            margin="md")]
        for ex in experts:
            body.append(_t(f"【{ex['name']}】" +
                           truncate_line(ex["advice"], 70),
                           size="xs", margin="sm"))
    body.append(_t("資訊整理，非投資建議", size="xxs", color=MUTED,
                   margin="lg"))
    return _bubble(
        title, short_date(data.get("date", "")), body,
        button_label="查看完整簡報",
        button_url=data.get("url") or BRIEFING_URL,
        alt_text=title + "：" + truncate_line(
            entries[0]["text"] if entries else "資料不足", 200))


def experts_flex(data: dict, role_id: str = "") -> dict:
    """五專家分區卡片（owner 2026-12-15「專家」指令）；
    role_id 有值時單看一位。各自短摘要＋建議，分區標明。"""
    experts = data.get("experts") or []
    if role_id:
        experts = [e for e in experts if e.get("role") == role_id]
    body = []
    if not experts:
        body.append(_t("目前資料不足，稍後再試。", color=MUTED))
    for i, ex in enumerate(experts):
        if i:
            body.append(_sep())
        body.append(_t(f"【{ex['name']}】", color=GOLD, weight="bold",
                       margin="md" if i else None))
        if ex.get("duty"):
            body.append(_t(ex["duty"], size="xxs", color=MUTED,
                           margin="sm"))
        body.append(_t(truncate_line(ex.get("summary", ""), 220),
                       margin="sm"))
        if ex.get("advice"):
            body.append(_t("建議：" + truncate_line(ex["advice"], 140),
                           size="xs", color=GOLD, margin="sm"))
    body.append(_t("資訊整理，非投資建議", size="xxs", color=MUTED,
                   margin="lg"))
    title = experts[0]["name"] if role_id and experts else "五專家觀點"
    return _bubble(
        title, short_date(data.get("date", "")), body,
        button_label="查看完整簡報",
        button_url=data.get("url") or BRIEFING_URL,
        alt_text=title + "：" + truncate_line(
            experts[0].get("summary", "") if experts else "資料不足", 200))


def stock_flex(result: dict, chart_url: str = "") -> dict:
    """台股卡片：60分＋日K 雙週期（舊格式無 timeframes 時只日K）。"""
    timeframes = result.get("timeframes")
    body = [
        _t(f"收盤 {format_number(result['price'])}", size="xl",
           weight="bold"),
        _t(f"{short_date(result['timestamp'])}｜日K{result['alignment']}",
           size="xs", color=MUTED, margin="sm"),
        _sep(),
    ]
    if timeframes:
        sections = [(tf_label, timeframes[key])
                    for key, tf_label in (("60m", "60分"), ("1d", "日K"))]
    else:
        sections = [("日K", result)]
    for tf_label, tf in sections:
        body.append(_t(f"{tf_label}：{tf['alignment']}", color=GOLD,
                       weight="bold", margin="md"))
        for window in (20, 40, 200):
            ma, pos = tf["mas"][window], tf["position"][window]
            if ma:
                color = UP if pos == "上" else DOWN
                body.append({"type": "box", "layout": "horizontal",
                             "margin": "sm", "contents": [
                                 _t(f"{window} 均線", size="xs", flex=3),
                                 _t(format_number(ma), size="xs", flex=2,
                                    align="end"),
                                 _t(f"{'✓' if pos == '上' else '✗'}在{pos}", size="xs", flex=2,
                                    align="end", color=color,
                                    weight="bold")]})
            else:
                body.append(_t(f"{window} 均線：資料不足", size="xs",
                               color=MUTED, margin="sm"))
    body.append(_t("來源：Yahoo Finance 公開行情（60分K＋日K）"
                   if timeframes else
                   "來源：Yahoo Finance 公開行情（日K）",
                   size="xxs", color=MUTED, margin="lg"))
    subtitle = ("60分／日K 走勢與均線位置" if timeframes and chart_url
                else "近60日走勢與均線位置" if chart_url
                else "60分／日K 均線位置" if timeframes
                else "股價與均線位置")
    return _bubble(
        f"{label(result['code'])}（{result['market']}）",
        subtitle, body, hero_url=chart_url,
        hero_aspect="1000:700" if timeframes and chart_url else "1000:560",
        alt_text=(f"{label(result['code'])} 收盤 "
                  f"{format_number(result['price'])}，"
                  f"日K{result['alignment']}"))


def help_flex(commands: dict) -> dict:
    body = []
    for i, spec in enumerate(commands.values()):
        if i:
            body.append(_sep("sm"))
        body.append({"type": "box", "layout": "horizontal",
                     "margin": "sm", "contents": [
                         _t(spec["usage"] if spec["usage"] in
                            ("/批准", "/拒絕")
                            else spec["usage"].lstrip("/"), color=GOLD,
                            weight="bold",
                            flex=2, wrap=False),
                         _t(spec["desc"], size="xs", flex=5),
                     ]})
    body.append(_t("直接打指令就好，不用斜線；批准與拒絕請打 /批准、/拒絕。",
                   size="xs", color=MUTED, margin="lg"))
    return _bubble("胖橘小幫手", "指令清單", body,
                   alt_text="胖橘小幫手指令清單")


def us_stock_flex(result: dict, chart_url: str = "") -> dict:
    """美股卡片：1小時/4小時/日K 三週期趨勢與均線位置。"""
    from .us_stocks import us_display
    title = result.get("display") or us_display(
        result["code"], result.get("name") or "")
    body = [
        _t(f"{format_number(result['price'])} 美元", size="xl",
           weight="bold"),
        _t(f"{short_date(result['timestamp'])} 收盤｜美股（均線位置以收盤價為準）",
           size="xs", color=MUTED, margin="sm"),
        _sep(),
    ]
    for key, label in (("1h", "1小時"), ("4h", "4小時"), ("1d", "日K")):
        tf = result["timeframes"][key]
        body.append(_t(f"{label}：{tf['alignment']}", color=GOLD,
                       weight="bold", margin="md"))
        for window in (20, 40, 200):
            ma, pos = tf["mas"][window], tf["position"][window]
            if ma:
                color = UP if pos == "上" else DOWN
                body.append({"type": "box", "layout": "horizontal",
                             "margin": "sm", "contents": [
                                 _t(f"{window}MA", size="xs", flex=3),
                                 _t(f"{ma:.2f}", size="xs", flex=2,
                                    align="end"),
                                 _t(f"{'✓' if pos == '上' else '✗'}在{pos}", size="xs", flex=2,
                                    align="end", color=color,
                                    weight="bold")]})
            else:
                body.append(_t(f"{window}MA：資料不足", size="xs",
                               color=MUTED, margin="sm"))
    body.append(_t("來源：Yahoo Finance 公開行情", size="xxs",
                   color=MUTED, margin="lg"))
    return _bubble(
        title, "1小時／4小時／日K 趨勢與均線位置", body,
        hero_url=chart_url, hero_aspect="1000:900",
        alt_text=(f"{title} {format_number(result['price'])} 美元，"
                  f"日K{result['alignment']}"))
