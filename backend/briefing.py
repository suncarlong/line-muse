"""每日簡報產生器：真實管線 → 多層濾網 → 標籤重點 → 四區塊模板。

用法：python3 -m backend.briefing [--out-dir templates]
產出 sample-briefing-<date>.html/.txt 與 filter-stats-<date>.json。
Sender 不在此模組；簡報經 擁有者批准後才由 sender 發送（目前 DryRun）。
任一來源失敗：該區塊顯示資料不足並記錄錯誤，不用舊資料冒充。
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timedelta, timezone

from .data_adapters import DataUnavailable
from .filters import (apply_filters, build_event_stream, event_summary,
                      rank_major_news)
from .news import BriefingEntry, DailyBriefing, NewsUnavailable
from .charts import bar_chart, line_chart, overlay_chart
from .cleaning import check_quote, cross_check_dated
from .sources import (RealNewsSource, macro_quotes, tw_indices,
                      tx_futures, us_indices)
from .trends import detect_tw_industry_trends, trend_config
from .us_trends import detect_us_hot_sectors, format_hot_sector

TPE = timezone(timedelta(hours=8))


def _twii_highlight() -> str:
    """台指日K均線結構（Yahoo ^TWII）；失敗標資料不足不編造。"""
    try:
        from .stocks import query_twii
        r = query_twii()
        pos = "／".join(f"{w}MA之{r['position'][w]}" for w in (20, 40, 200)
                        if r["position"][w])
        return f"日K結構：{r['alignment']}，指數在{pos}"
    except Exception:
        return "日K均線結構資料不足"


def build_briefing(now: datetime | None = None) -> tuple:
    now = now or datetime.now(TPE)
    since = (now - timedelta(hours=48)).astimezone(timezone.utc).isoformat()
    errors: list = []
    sections = {"major_news": [], "tw_industry": [],
                "index_trend": [], "us_industry": [], "cross_market": []}
    report = None
    tagged = []
    source = RealNewsSource()
    try:
        items = source.fetch(since=since)
        errors.extend(source.errors)
        tagged, report = apply_filters(items, since=since)
    except NewsUnavailable as exc:
        errors.append(str(exc))
    # 今日重大新聞：市場影響優先排序取前 10，附標籤重點
    # owner 2026-12-14：指數大跌＋產業新聞群集 > 政治民調；
    # 重要人物政策發言維持高權重（見 filters.market_rank_score）
    ranked = rank_major_news(tagged)[:10]
    used_titles = {p[0].title for p in ranked}
    from .translate import translate_titles
    _translated = translate_titles([p[0].title for p in ranked])
    _major_items = []
    for (item, tag), (zh_title, was_translated) in zip(ranked, _translated):
        _major_items.append((item, tag))
        text = zh_title
        if was_translated:
            text += f"（原文：{item.title}）"
        if item.duplicate_count:
            others = "、".join(m["source"] for m in item.merged_sources)
            text += f"（另有 {item.duplicate_count} 則相同新聞已合併：{others}）"
        sections["major_news"].append(BriefingEntry(
            text=text, source=item.source, timestamp=item.published_at,
            url=item.url, tags=tag["tags"], highlight=tag["highlight"]))
    warnings: list = []
    chart_data: dict = {}
    macro_panel = []
    # 指數趨勢 + 台股產業（類股）/ 美股產業（類股 ETF）
    try:
        tw = tw_indices()
        warnings += tw.get("warnings", [])
        t = tw["taiex"]
        ts = t.get("datetime") or f"{tw['trade_date']}T13:30:00+08:00"
        warnings += check_quote("加權指數", t["close"], t["points"], t["pct"])
        chart_data["tw_sectors"] = [(n.replace("類指數", ""), pct)
                                    for n, _, pct in tw["sectors"]]
        chart_data["tw_sectors_full"] = tw["sectors"]
        chart_data["tw_sectors_date"] = tw.get("sectors_date")
        try:
            from .stocks import daily_series
            series = daily_series("%5ETWII")
            chart_data["twii_series"] = series
            # 只跟 Yahoo 序列中與證交所交易日同日的那根比；Yahoo
            # 落後一天時不拿舊收盤冒充比對（2026-12-15 假警告根因）
            warnings += cross_check_dated(
                "加權指數", t["close"], tw["trade_date"], series)
        except Exception as exc:
            errors.append(f"台指日K序列: {exc}")
        sections["index_trend"].append(BriefingEntry(
            text=f"加權指數{'盤中' if tw.get('source')=='twse-mis' else '收'} "
                 f"{t['close']:,.2f}，{t['points']:+,.2f} 點"
                 f"（{t['pct']:+.2f}%），資料 {ts[:16].replace('T',' ')}",
            source={"twse-mis": "臺灣證券交易所基本市況（盤中即時）",
                    "yahoo-fallback": "Yahoo Finance 公開行情（證交所備援）"
                    }.get(tw.get("source"), "臺灣證券交易所 MI_INDEX"),
            timestamp=ts,
            tags=["台股", "指數", "日K"], highlight=_twii_highlight()))
        if tw["tpex"]:
            p = tw["tpex"]
            sections["index_trend"].append(BriefingEntry(
                text=f"櫃買指數{'盤中' if p.get('source')=='twse-mis' else '收'} "
                     f"{p['close']:,.2f}，{p['points']:+,.2f} 點"
                     f"（{p['pct']:+.2f}%），資料 "
                     f"{p.get('datetime', p['date'])[:16].replace('T',' ')}",
                source=("臺灣證券交易所基本市況（盤中即時）"
                        if p.get("source") == "twse-mis"
                        else "證券櫃檯買賣中心"),
                timestamp=p.get("datetime") or f"{p['date']}T13:30:00+08:00",
                tags=["台股", "指數"],
                highlight=(f"櫃買{'盤中' if p.get('source')=='twse-mis' else '收盤'}"
                           f"{p['pct']:+.2f}%，"
                           + ("跌幅小於加權，中小型股相對抗跌"
                              if p['pct'] > t['pct'] else
                              "跌幅大於加權，中小型股賣壓較重"
                              if p['pct'] < t['pct'] else "與加權同步"))))
        if tw.get("fallback_error"):
            errors.append(tw["fallback_error"] + "（已切 Yahoo 備援）")
        top, bottom = tw["sectors"][:3], tw["sectors"][-3:][::-1]
        if tw["sectors"]:
            sections["tw_industry"].append(BriefingEntry(
            text="類股漲幅前三：" + "、".join(f"{n} {pct:+.2f}%" for n, _, pct in top)
                 + "；跌幅前三：" + "、".join(f"{n} {pct:+.2f}%" for n, _, pct in bottom)
                 + f"（類股資料 {tw.get('sectors_date') or tw['trade_date']}）",
            source="臺灣證券交易所 MI_INDEX 類股指數",
            timestamp=f"{tw.get('sectors_date') or tw['trade_date']}T13:30:00+08:00",
            tags=["台股", "類股輪動"], highlight="資金比較偏向哪些產業"))
    except DataUnavailable as exc:
        errors.append(str(exc))
    # 台指期全日盤（owner 2026-12-15 定案）：日盤＋夜盤整合連續
    # 報價、標最新成交時段；與加權指數（現貨）分開列不混。
    try:
        tx = tx_futures()
        warnings += tx.get("warnings", [])
        lat = tx["latest"]
        # 全日盤順序：夜盤（前一營業日 15:00 起、歸屬本交易日）
        # →日盤。兩列齊全時最新是日盤收盤，夜盤是前段走勢。
        parts = [f"台指期近月（{tx['contract_month']}）全日盤最新 "
                 f"{lat['last']:,.0f}，{lat['change']:+,.0f} 點"
                 f"（{lat['pct']:+.2f}%），{tx['latest_session']}"]
        other = tx["night"] if tx["latest_session"] == "日盤" else tx["day"]
        if other:
            oname = "夜盤" if tx["latest_session"] == "日盤" else "日盤"
            parts.append(f"{oname} {other['last']:,.0f}，"
                         f"{other['change']:+,.0f} 點（{other['pct']:+.2f}%）")
        if lat.get("time"):
            parts.append(f"報價 {lat['date']} {lat['time']}")
            end = f"{lat['date']}T{lat['time']}:00+08:00"
        else:
            parts.append(f"交易日 {tx['date']}（每日行情彙總）")
            end = (f"{tx['date']}T05:00:00+08:00"
                   if tx["latest_session"] == "夜盤"
                   else f"{tx['date']}T13:45:00+08:00")
        sections["index_trend"].append(BriefingEntry(
            text="；".join(parts),
            source={"mis": "臺灣期貨交易所行情資訊網（即時）",
                    "cnyes": "鉅亨網公開行情（備援）"}.get(
                        tx.get("source"), "臺灣期貨交易所每日行情"),
            timestamp=end,
            tags=["台股", "台指期", "期貨", tx["latest_session"]],
            highlight="加權指數是現貨指數、台指期是期貨，分開看"))
        macro_panel.append({
            "label": f"台指期（{tx['latest_session']}）",
            "value": f"{lat['last']:,.0f}", "pct": lat["pct"],
            "_entry_id": id(sections["index_trend"][-1])})
    except DataUnavailable as exc:
        errors.append(str(exc))
        sections["index_trend"].append(BriefingEntry(
            text="台指期（近月全日盤）：資料不足",
            source="臺灣期貨交易所每日行情",
            timestamp=now.isoformat(),
            tags=["台股", "台指期", "期貨"],
            highlight="目前抓不到，不推測"))
        macro_panel.append({"label": "台指期", "value": "資料不足",
                            "pct": None})
    try:
        us = us_indices()
        errors.extend(us["errors"])
        chart_data["us_indices"] = [(i["name"], i["pct"]) for i in us["indices"]]
        chart_data["us_indices_ts"] = min((i["timestamp"] for i in us["indices"]), default=None)
        chart_data["us_sectors"] = [(n, pct) for n, _, pct, *_ in us["sectors"]]
        chart_data["us_sectors_ts"] = min((x[3] for x in us["sectors"] if len(x) > 3), default=None)
        for idx in us["indices"]:
            warnings += check_quote(idx["name"], idx["close"],
                                    idx["points"], idx["pct"])
            sections["index_trend"].append(BriefingEntry(
                text=f"{idx['name']} {idx['close']:,.2f}，{idx['points']:+,.2f} 點"
                     f"（{idx['pct']:+.2f}%），美股交易日 {idx.get('trade_date') or idx['timestamp'][:10]}",
                source="Yahoo Finance 公開行情", timestamp=idx["timestamp"],
                tags=["美股", "指數", "日K"],
                highlight=f"{idx['name']}單日{idx['pct']:+.2f}%，日K趨勢為準"))
        if us["sectors"]:
            top, bottom = us["sectors"][:3], us["sectors"][-3:][::-1]
            stamp = min(x[3] for x in us["sectors"])  # 最舊 ETF 時間，不借用指數時間
            sections["us_industry"].append(BriefingEntry(
                text="類股 ETF 漲幅前三：" + "、".join(f"{n} {pct:+.2f}%" for n, _, pct, *_ in top)
                     + "；跌幅前三：" + "、".join(f"{n} {pct:+.2f}%" for n, _, pct, *_ in bottom)
                     + f"（資料日 {stamp[:10]}）",
                source="Yahoo Finance 公開行情（SPDR 類股 ETF）", timestamp=stamp,
                tags=["美股", "類股輪動"], highlight="美股資金比較偏向哪些產業"))
    except DataUnavailable as exc:
        errors.append(str(exc))
    # 美元/利率/匯率（owner 2026-12-13）：進指數趨勢區＋面板頂部指標；
    # 單項抓不到顯示資料不足，不造假、不用舊值冒充。
    _macro_meta = {
        "美元指數": (["美元", "匯率"], "美元對一籃子主要貨幣的強弱"),
        "十年期美債殖利率": (["美債", "利率"],
                             "美國政府借錢十年的利率，上升代表資金成本變高"),
        "美元兌日圓": (["匯率", "日圓"],
                       "1 美元可換多少日圓，數字上升代表日圓較弱"),
        "美元兌台幣": (["匯率", "台幣"],
                       "1 美元可換多少台幣，數字上升代表台幣較弱"),
    }
    for q in macro_quotes():
        tags, highlight = _macro_meta[q["name"]]
        if q.get("error"):
            errors.append(f"{q['name']}: {q['error']}")
            sections["index_trend"].append(BriefingEntry(
                text=f"{q['name']}：資料不足",
                source="Yahoo Finance 公開行情",
                timestamp=now.isoformat(), tags=tags,
                highlight="目前抓不到，不推測"))
            macro_panel.append({"label": q["name"], "value": "資料不足",
                                "pct": None})
            continue
        warnings += check_quote(q["name"], q["close"], q["points"],
                                q["pct"])
        if q["kind"] == "yield":
            value = f"{q['close']:.3f}%"
            text = (f"{q['name']} {value}，較前一交易日 "
                    f"{q['points']:+.3f} 個百分點（{q['pct']:+.2f}%）")
        elif q["name"] == "美元兌台幣":
            value = f"{q['close']:,.3f}"
            text = (f"{q['name']} {value}，{q['points']:+,.3f}"
                    f"（{q['pct']:+.2f}%）")
        elif q["kind"] == "fx":
            value = f"{q['close']:,.2f}"
            text = (f"{q['name']} {value}，{q['points']:+,.2f}"
                    f"（{q['pct']:+.2f}%）")
        else:
            value = f"{q['close']:,.2f}"
            text = (f"{q['name']} {value}，{q['points']:+,.2f} 點"
                    f"（{q['pct']:+.2f}%）")
        text += f"，資料日 {q.get('trade_date') or q['timestamp'][:10]}"
        sections["index_trend"].append(BriefingEntry(
            text=text, source="Yahoo Finance 公開行情",
            timestamp=q["timestamp"], tags=tags, highlight=highlight))
        macro_panel.append({"label": q["name"], "value": value,
                            "pct": q["pct"],
                            "_entry_id": id(sections["index_trend"][-1])})
    # 台股產業趨勢：成立才寫（多則印證/類股異動），單一公司不硬湊
    cfg = trend_config()
    trends = detect_tw_industry_trends(
        tagged, chart_data.get("tw_sectors_full") or [], **cfg)
    for t in trends:
        sections["tw_industry"].append(BriefingEntry(
            text=(f"{t['industry']}趨勢成立：{t['evidence']}"
                  f"（類股資料 {chart_data.get('tw_sectors_date') or '最近交易日'}）"),
            source="相關新聞＋證交所類股指數", timestamp=t["latest"],
            tags=["台股", t["industry"], "產業趨勢"],
            highlight="；".join(t["titles"][:2])[:80]))
    if not trends:
        sections["tw_industry"].append(BriefingEntry(
            text="今日沒有明確成立的產業趨勢（相關新聞數量不足："
                 f"需要至少 {cfg['min_news']} 則相關新聞，或至少 "
                 f"{cfg['min_news_with_sector']} 則新聞加上類股漲跌達 "
                 f"{cfg['sector_move_pct']}%）",
            source="產業趨勢整理", timestamp=now.isoformat(),
            tags=["台股", "產業趨勢"], highlight="只有單一公司消息時，不會寫成產業趨勢"))
    # 美股：熱門板塊（新聞密度+ETF）+ 代表股；科技新聞去重後只說重點
    hot_sectors = []
    try:
        hot_sectors = detect_us_hot_sectors(tagged)[:3]
        for h in hot_sectors:
            sections["us_industry"].append(BriefingEntry(
                text=format_hot_sector(h),
                source="相關新聞＋Yahoo Finance 日K", timestamp=h["latest"],
                tags=["美股", h["sector"], "熱門產業"],
                highlight="；".join(h["titles"][:2])[:80]))
    except Exception as exc:
        errors.append(f"美股熱門產業: {exc}")
    for item, tag in rank_major_news(
            [p for p in tagged if p[0].market == "US"
             and p[0].title not in used_titles
             and p[0].source != "SEC EDGAR"])[:3]:
        sections["us_industry"].append(BriefingEntry(
            text=item.title, source=item.source,
            timestamp=item.published_at, url=item.url,
            tags=tag["tags"], highlight=tag["highlight"]))
    # 跨市場映射：熱門板塊（美股熱門+台股成立趨勢）→ 台/日/韓板塊強弱
    try:
        from .market_map import format_mapped_sector, map_sector
        sectors_to_map = [h["sector"] for h in hot_sectors]
        for t in trends:
            if t["industry"] not in sectors_to_map:
                sectors_to_map.append(t["industry"])
        for sector in sectors_to_map[:4]:
            mapped = map_sector(sector)
            if mapped:
                sections["cross_market"].append(BriefingEntry(
                    text=format_mapped_sector(sector, mapped),
                    source="Yahoo Finance 日K（台.TW/日.T/韓.KS）",
                    timestamp=min((q["timestamp"] for st in mapped.values()
                                   for q in st.get("quotes", [])),
                                  default=now.isoformat()),
                    tags=["跨市場", sector, "產業強弱"],
                    highlight="看同一產業在各市場的平均漲跌與上漲家數"))
        if not sections["cross_market"]:
            sections["cross_market"].append(BriefingEntry(
                text="今日沒有可對照的熱門產業",
                source="跨市場對照整理", timestamp=now.isoformat(),
                tags=["跨市場"], highlight="先確認熱門產業，再看其他市場表現"))
    except Exception as exc:
        errors.append(f"跨市場對照: {exc}")
    charts = []
    # 圖表資料先過濾：異常漲跌/工程標籤/過期序列不畫
    from .gate import _ENG_ERROR as _eng
    for _k in ("tw_sectors", "us_sectors", "us_indices"):
        if chart_data.get(_k):
            chart_data[_k] = [(n, pct) for n, pct in chart_data[_k]
                              if abs(pct) <= 15 and not _eng.search(str(n))]
    def _series_fresh(series):
        if not series:
            return False
        last = str(series[-1][0])[:10]
        try:
            d = datetime.strptime(last, "%Y-%m-%d").replace(tzinfo=TPE)
        except ValueError:
            return False
        return timedelta(hours=-2) <= now - d <= timedelta(hours=120)
    if chart_data.get("twii_series") and not _series_fresh(
            chart_data["twii_series"]):
        chart_data["twii_series"] = None
    # 四市場走勢對照（owner 建議）：台/美/日/韓指數近60日重疊、可勾選
    from .stocks import daily_series as _daily_series
    markets = []
    for key, label, symbol in (
            ("TW", "台股 加權指數", "%5ETWII"),
            ("US", "美股 S&P 500", "%5EGSPC"),
            ("JP", "日股 日經225", "%5EN225"),
            ("KR", "韓股 KOSPI", "%5EKS11")):
        series = chart_data.get("twii_series") if key == "TW" else None
        if not series:
            try:
                series = _daily_series(symbol)
            except Exception as exc:
                errors.append(f"{label}日K序列: {exc}")
                series = None
        if series and not _series_fresh(series):
            series = None
        markets.append({"key": key, "label": label, "series": series})
    block, note = overlay_chart(markets)
    if block:
        charts.append(("四市場走勢對照（可勾選顯示）", block, note))
    if chart_data.get("twii_series"):
        svg, note = line_chart(chart_data["twii_series"],
                               title="加權指數日K趨勢（近60日＋20/40/200MA）")
        charts.append(("加權指數日K趨勢圖", svg, note))
    if chart_data.get("tw_sectors"):
        svg, note = bar_chart(chart_data["tw_sectors"],
                              title="台股各產業漲跌幅")
        charts.append(("台股類股漲跌橫條圖", svg, note))
    if chart_data.get("us_indices") or chart_data.get("us_sectors"):
        svg, note = bar_chart(
            (chart_data.get("us_indices") or []) +
            (chart_data.get("us_sectors") or []),
            title="美股指數與產業 ETF 漲跌幅")
        charts.append(("美股指數與產業漲跌圖", svg, note))
    # 濾網漏斗圖與事件流分類計數條依 owner 指示收掉；
    # 濾網統計保留在 filter-stats JSON，簡報內只留一行小字。
    from .gate import gate_sections, sanitize_external
    warnings = [sanitize_external(w) for w in warnings]
    warnings = [w for w in warnings if w]
    if warnings:  # 數值異常標記進簡報，不默默相信（平實中文，不露工程錯誤）
        sections["index_trend"].append(BriefingEntry(
            text="⚠ 數字需要再確認：" + "；".join(warnings),
            source="資料檢查", timestamp=now.isoformat(),
            tags=["待查證"], highlight="異常數字已標示，請勿直接採用"))
    # 整合前濾網（owner 定案）：不合格不進整合與專家，丟棄記錄進 stats
    _major_entries_pre_gate = list(sections["major_news"])
    _index_entries_pre_gate = list(sections["index_trend"])
    sections, gate_dropped = gate_sections(sections, now)
    # summary/事件流只用過濾後重大新聞，不讓被丟棄標題繞回整合
    _kept_ids = {id(e) for e in sections["major_news"]}
    _pre_gate_major = _major_entries_pre_gate
    gated_tagged = [pair for entry_obj, pair in
                    zip(_pre_gate_major, _major_items)
                    if id(entry_obj) in _kept_ids]
    stream = build_event_stream(gated_tagged)
    summary = event_summary(gated_tagged, stream)
    # macro 面板與圖表比照過濾：對應條目被丟棄就顯示資料不足
    _kept_index_ids = {id(e) for e in sections["index_trend"]}
    for panel in macro_panel:
        label = panel["label"].split("（")[0]
        if panel["value"] != "資料不足" and \
                panel.pop("_entry_id", None) not in _kept_index_ids:
            panel["value"], panel["pct"] = "資料不足", None
            panel.pop("_entry_id", None)
            gate_dropped.append({"section": "macro_panel",
                                 "reason": "對應條目未過濾網",
                                 "text": label, "source": "",
                                 "timestamp": ""})
    def _fresh(ts, hours=96):
        if not ts:
            return False
        try:
            d = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        except ValueError:
            return False
        if d.tzinfo is None:
            d = d.replace(tzinfo=TPE)
        return now - d <= timedelta(hours=hours)
    charts = [c for c in charts
              if not (c[0] == "台股類股漲跌橫條圖"
                      and not _fresh(chart_data.get("tw_sectors_date")))
              and not (c[0] == "美股指數與產業漲跌圖"
                       and not (_fresh(chart_data.get("us_sectors_ts"))
                                and _fresh(chart_data.get("us_indices_ts"))))]
    # 專家只看真缺口：備援成功/單源失敗但資料齊全不報缺口
    expert_errors = []
    for _d in gate_dropped:
        if _d["section"] == "index_trend":
            _name = _d["text"].split(" ")[0].split("（")[0][:10]
            expert_errors.append(f"{_name}：資料未通過檢查")
    for _n in ("S&P", "Nasdaq", "道瓊"):
        if not any(_n in e.text for e in sections["index_trend"]):
            expert_errors.append(f"{_n}：資料不足")
    if not any("櫃買" in e.text for e in sections["index_trend"]):
        expert_errors.append("櫃買指數：資料不足")
    if not sections["major_news"]:
        expert_errors.append("重大新聞：資料不足")
    if not any("台指期" in e.text and "資料不足" not in e.text
               for e in sections["index_trend"]):
        expert_errors.append("台指期：資料不足")
    for qname in ("美元指數", "十年期美債殖利率", "美元兌日圓", "美元兌台幣"):
        if any(qname in e.text and "資料不足" in e.text
               for e in sections["index_trend"]):
            expert_errors.append(f"{qname}：資料不足")
    from .experts import chairman_conclusion, run_experts
    expert_errors = list(dict.fromkeys(expert_errors))
    experts = run_experts(sections, expert_errors, warnings)
    briefing = DailyBriefing(date=now.strftime("%Y-%m-%d"), sections=sections,
                             experts=experts,
                             conclusion=chairman_conclusion(
                                 sections, experts, summary),
                             generated_at=now.isoformat(),
                             summary=summary,
                             stream=stream, charts=charts,
                             macro=macro_panel,
                             filter_note=(f"今日共整理 {len(tagged)} 則重要新聞，"
                             "相同新聞已合併。" if report else ""))
    cleaning = getattr(report, "cleaning", None) if report else None
    routine_dropped = next((len(l["dropped"]) for l in report.layers
                            if l["layer"] == "routine"), 0) if report else 0
    stats = {"generated_at": now.isoformat(), "since": since,
             "filter_summary": report.summary() if report else "新聞來源全數失敗",
             "cleaning": cleaning.as_dict() if cleaning else {},
             "cleaning_summary": cleaning.summary() if cleaning else "",
             "routine_dropped": routine_dropped,
             "tw_trends": [t["industry"] for t in trends],
             "warnings": warnings, "gate_dropped": gate_dropped,
             "layers": report.layers if report else [],
             "errors": errors,
             "section_counts": {k: len(v) for k, v in sections.items()}}
    return briefing, stats


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", default="templates")
    args = parser.parse_args()
    briefing, stats = build_briefing()
    os.makedirs(args.out_dir, exist_ok=True)
    base = os.path.join(args.out_dir, f"sample-briefing-{briefing.date}")
    with open(base + ".html", "w", encoding="utf-8") as fh:
        fh.write(briefing.render_html())
    with open(base + ".txt", "w", encoding="utf-8") as fh:
        fh.write(briefing.render_text())
    with open(os.path.join(args.out_dir, f"filter-stats-{briefing.date}.json"),
              "w", encoding="utf-8") as fh:
        json.dump(stats, fh, ensure_ascii=False, indent=2)
    print(stats["cleaning_summary"])
    print(stats["filter_summary"], "| 法說/例行濾除:", stats["routine_dropped"])
    print("warnings:", stats["warnings"] or "none")
    print("section_counts:", stats["section_counts"])
    print("errors:", stats["errors"] or "none")
    print("written:", base + ".html/.txt")


if __name__ == "__main__":
    main()
