"""視覺化：inline SVG 圖表（owner 2026-12-12「你做視覺化可以嗎」）.

不用外部資源、不用 JS，手機可讀，深色風格照 owner 參考
（深底、金色標籤、紅漲綠跌——台股慣例）。
每張圖附一句結論 note，LINE 純文字版用同一句。
"""
from __future__ import annotations

import html

BG = "#1c1c1e"
GRID = "#333"
TEXT = "#eee"
MUTED = "#999"
GOLD = "#e8c15a"
UP = "#e5534b"      # 台股紅漲
DOWN = "#3fb950"    # 台股綠跌
LINE_COLORS = {"close": "#eee", 20: "#e8c15a", 40: "#58a6ff", 200: "#bc8cff"}


def _esc(s) -> str:
    return html.escape(str(s))


def _svg(width: int, height: int, body: str, title: str) -> str:
    return (f'<svg viewBox="0 0 {width} {height}" width="100%" '
            f'style="max-width:{width}px;display:block" role="img" '
            f'aria-label="{_esc(title)}">'
            f'<rect width="{width}" height="{height}" fill="{BG}" rx="8"/>'
            f"{body}</svg>")


def line_chart(series: list, *, title: str, width: int = 640,
               height: int = 240) -> tuple:
    """series: [(date_label, close)] 日K收盤 + 20/40/200MA（資料夠才畫）。

    回傳 (svg, note)。MA 用完整序列算、只畫最後 60 日。"""
    closes = [c for _, c in series]
    if len(closes) < 5:
        return "", "日K資料不足，無法繪圖"
    view = series[-60:]
    view_closes = [c for _, c in view]
    mas = {}
    for w in (20, 40, 200):
        if len(closes) >= w:
            mas[w] = [sum(closes[i - w + 1:i + 1]) / w
                      for i in range(len(closes) - len(view), len(closes))]
    all_vals = view_closes + [v for vals in mas.values() for v in vals]
    lo, hi = min(all_vals), max(all_vals)
    pad = (hi - lo) * 0.08 or 1
    lo, hi = lo - pad, hi + pad
    left, right, top, bottom = 8, width - 70, 26, height - 24

    def x(i):
        return left + i * (right - left) / max(len(view) - 1, 1)

    def y(v):
        return top + (hi - v) * (bottom - top) / (hi - lo)

    parts = [f'<text x="{left}" y="16" fill="{GOLD}" font-size="13" '
             f'font-weight="600">{_esc(title)}</text>']
    for frac in (0, 0.5, 1):
        v = lo + (hi - lo) * frac
        parts.append(f'<line x1="{left}" x2="{right}" y1="{y(v):.1f}" '
                     f'y2="{y(v):.1f}" stroke="{GRID}"/>'
                     f'<text x="{right + 4}" y="{y(v) + 4:.1f}" fill="{MUTED}" '
                     f'font-size="10">{v:,.0f}</text>')
    for w, vals in mas.items():
        pts = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(vals))
        parts.append(f'<polyline points="{pts}" fill="none" '
                     f'stroke="{LINE_COLORS[w]}" stroke-width="1.2" '
                     f'stroke-dasharray="4 2"/>')
    pts = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(view_closes))
    parts.append(f'<polyline points="{pts}" fill="none" '
                 f'stroke="{LINE_COLORS["close"]}" stroke-width="1.8"/>')
    last = view_closes[-1]
    parts.append(f'<circle cx="{x(len(view) - 1):.1f}" cy="{y(last):.1f}" '
                 f'r="3.5" fill="{GOLD}"/>'
                 f'<text x="{right + 4}" y="{y(last) - 6:.1f}" fill="{GOLD}" '
                 f'font-size="11" font-weight="600">{last:,.0f}</text>')
    legend = "　".join([f'<tspan fill="{LINE_COLORS["close"]}">— 收盤</tspan>'] +
                       [f'<tspan fill="{LINE_COLORS[w]}">-- {w}MA</tspan>'
                        for w in mas])
    parts.append(f'<text x="{left}" y="{height - 6}" font-size="10">{legend}'
                 f'<tspan fill="{MUTED}">　{view[0][0]} ~ {view[-1][0]}</tspan></text>')
    pos = []
    for w, vals in mas.items():
        pos.append(f"{w}MA之{'上' if last >= vals[-1] else '下'}")
    chg = (view_closes[-1] / view_closes[0] - 1) * 100
    note = (f"近 {len(view)} 日 {chg:+.1f}%，現價 {last:,.2f}，"
            f"位於{'／'.join(pos) if pos else '均線資料不足'}")
    return _svg(width, height, "".join(parts), title), note


MARKET_COLORS = {"TW": GOLD, "US": "#58a6ff", "JP": "#bc8cff",
                 "KR": "#3fb9a8"}


def overlay_chart(markets: list, *, title: str = "四市場走勢對照",
                  width: int = 640, height: int = 280) -> tuple:
    """markets: [{key, label, series:[(date, close)] 或 None}]

    近 60 個交易日收盤重疊折線，每市場起點設為 100 方便比較
    漲跌幅度；附勾選框可顯示/隱藏各市場（純前端、無外部資源）。
    抓不到的市場標資料不足、不畫線。回傳 (html, note)。"""
    prepared = []
    for m in markets:
        series = (m.get("series") or [])[-60:]
        if len(series) < 5 or not series[0][1]:
            prepared.append({**m, "norm": None})
            continue
        base = series[0][1]
        norm = [c / base * 100 for _, c in series]
        day_pct = (series[-1][1] / series[-2][1] - 1) * 100
        prepared.append({**m, "norm": norm, "series": series,
                         "day_pct": day_pct, "period_pct": norm[-1] - 100})
    drawn = [m for m in prepared if m["norm"]]
    if not drawn:
        return "", "四市場走勢對照：資料不足"
    all_vals = [v for m in drawn for v in m["norm"]] + [100]
    lo, hi = min(all_vals), max(all_vals)
    pad = (hi - lo) * 0.08 or 1
    lo, hi = lo - pad, hi + pad
    left, right, top, bottom = 8, width - 56, 26, height - 24
    max_len = max(len(m["norm"]) for m in drawn)

    def x(i, n):
        # 各市場交易日不同，以近 60 日位置對齊，右端（最新）切齊
        return left + (i + (max_len - n)) * (right - left) / max(max_len - 1, 1)

    def y(v):
        return top + (hi - v) * (bottom - top) / (hi - lo)

    parts = [f'<text x="{left}" y="16" fill="{GOLD}" font-size="13" '
             f'font-weight="600">{_esc(title)}（起點 = 100）</text>']
    for frac in (0, 0.5, 1):
        v = lo + (hi - lo) * frac
        parts.append(f'<line x1="{left}" x2="{right}" y1="{y(v):.1f}" '
                     f'y2="{y(v):.1f}" stroke="{GRID}"/>'
                     f'<text x="{right + 4}" y="{y(v) + 4:.1f}" fill="{MUTED}" '
                     f'font-size="10">{v:.0f}</text>')
    parts.append(f'<line x1="{left}" x2="{right}" y1="{y(100):.1f}" '
                 f'y2="{y(100):.1f}" stroke="{MUTED}" stroke-dasharray="3 3"/>')
    for m in drawn:
        color = MARKET_COLORS.get(m["key"], TEXT)
        norm = m["norm"]
        pts = " ".join(f"{x(i, len(norm)):.1f},{y(v):.1f}"
                       for i, v in enumerate(norm))
        parts.append(
            f'<g class="mkt-line" data-market="{_esc(m["key"])}">'
            f'<polyline points="{pts}" fill="none" stroke="{color}" '
            f'stroke-width="1.8"/>'
            f'<circle cx="{x(len(norm) - 1, len(norm)):.1f}" '
            f'cy="{y(norm[-1]):.1f}" r="3.5" fill="{color}"/></g>')
    first = min(m["series"][0][0] for m in drawn)
    last = max(m["series"][-1][0] for m in drawn)
    parts.append(f'<text x="{left}" y="{height - 6}" fill="{MUTED}" '
                 f'font-size="10">近 60 個交易日　{first} ~ {last}</text>')
    svg = _svg(width, height, "".join(parts), title)
    boxes = []
    for m in prepared:
        color = MARKET_COLORS.get(m["key"], TEXT)
        if m["norm"]:
            label = (f'{m["label"]} {m["day_pct"]:+.2f}%'
                     f'（近60日 {m["period_pct"]:+.1f}%）')
            boxes.append(
                f'<label class="mkt-toggle"><input type="checkbox" '
                f'class="mkt-check" data-market="{_esc(m["key"])}" checked> '
                f'<span style="color:{color}">—</span> {_esc(label)}</label>')
        else:
            boxes.append(
                f'<label class="mkt-toggle" style="color:{MUTED}">'
                f'<input type="checkbox" disabled> '
                f'{_esc(m["label"])} 資料不足</label>')
    script = ("<script>(function(){"
              "document.querySelectorAll('.mkt-check').forEach(function(cb){"
              "cb.addEventListener('change',function(){"
              "document.querySelectorAll('.mkt-line[data-market=\"'"
              "+cb.dataset.market+'\"]').forEach(function(g){"
              "g.style.display=cb.checked?'':'none';});});});})();</script>")
    html_block = ('<div class="mkt-toggles">' + "".join(boxes) + "</div>"
                  + svg + script)
    note = "四市場近60日：" + "、".join(
        f'{m["label"]} {m["period_pct"]:+.1f}%' if m["norm"]
        else f'{m["label"]} 資料不足' for m in prepared)
    return html_block, note


def bar_chart(rows: list, *, title: str, unit: str = "%",
              width: int = 640, row_h: int = 20) -> tuple:
    """rows: [(label, value)] 已排序；紅漲綠跌、零軸置中偏左。"""
    rows = [(str(n), float(v)) for n, v in rows if v is not None]
    if not rows:
        return "", f"{title}：資料不足"
    height = 30 + row_h * len(rows) + 8
    label_w, val_w = 150, 70
    plot_l, plot_r = label_w, width - val_w
    vmax = max(abs(v) for _, v in rows) or 1
    zero_x = plot_l + (plot_r - plot_l) / 2
    scale = (plot_r - plot_l) / 2 / vmax
    parts = [f'<text x="8" y="16" fill="{GOLD}" font-size="13" '
             f'font-weight="600">{_esc(title)}</text>',
             f'<line x1="{zero_x}" x2="{zero_x}" y1="22" y2="{height - 6}" '
             f'stroke="{GRID}"/>']
    for i, (name, v) in enumerate(rows):
        cy = 30 + i * row_h
        color = UP if v > 0 else DOWN if v < 0 else MUTED
        bw = abs(v) * scale
        bx = zero_x if v >= 0 else zero_x - bw
        parts.append(
            f'<text x="{label_w - 6}" y="{cy + 12}" fill="{TEXT}" '
            f'font-size="11" text-anchor="end">{_esc(name)}</text>'
            f'<rect x="{bx:.1f}" y="{cy + 2}" width="{max(bw, 1):.1f}" '
            f'height="{row_h - 6}" fill="{color}" rx="2"/>'
            f'<text x="{plot_r + 6}" y="{cy + 12}" fill="{color}" '
            f'font-size="11">{v:+.2f}{unit}</text>')
    top = max(rows, key=lambda r: r[1]); bottom = min(rows, key=lambda r: r[1])
    note = (f"{title}：最強 {top[0]} {top[1]:+.2f}{unit}，"
            f"最弱 {bottom[0]} {bottom[1]:+.2f}{unit}，"
            f"上漲 {sum(1 for _, v in rows if v > 0)}/{len(rows)}")
    return _svg(width, height, "".join(parts), title), note


def funnel_chart(layers: list, *, total_in: int, title: str = "濾網漏斗",
                 width: int = 640) -> tuple:
    """layers: [{layer, kept, dropped:[...]}] 各層剩餘橫條。"""
    if not layers:
        return "", "濾網統計資料不足"
    names = {"credibility": "來源可信度", "timeliness": "時效",
             "relevance": "相關性", "routine": "例行公告",
             "importance": "重要性", "dedupe": "去重"}
    rows = [("進來", total_in)] + [(names.get(l["layer"], l["layer"]),
                                     l["kept"]) for l in layers]
    height = 30 + 22 * len(rows) + 8
    label_w, val_w = 110, 110
    plot_r = width - val_w
    vmax = max(v for _, v in rows) or 1
    parts = [f'<text x="8" y="16" fill="{GOLD}" font-size="13" '
             f'font-weight="600">{_esc(title)}</text>']
    for i, (name, v) in enumerate(rows):
        cy = 26 + i * 22
        bw = (plot_r - label_w) * v / vmax
        dropped = "" if i == 0 else f"（濾掉 {rows[i - 1][1] - v}）"
        parts.append(
            f'<text x="{label_w - 6}" y="{cy + 13}" fill="{TEXT}" '
            f'font-size="11" text-anchor="end">{_esc(name)}</text>'
            f'<rect x="{label_w}" y="{cy + 2}" width="{max(bw, 1):.1f}" '
            f'height="15" fill="{GOLD if i == len(rows) - 1 else "#8a6d2f"}" '
            f'rx="2"/>'
            f'<text x="{plot_r + 6}" y="{cy + 13}" fill="{MUTED}" '
            f'font-size="11">{v} 則{dropped}</text>')
    note = (f"濾網：{total_in} 則進來 → {rows[-1][1]} 則通過"
            f"（" + "、".join(
                f"{rows[i + 1][0]}濾掉{rows[i][1] - rows[i + 1][1]}"
                for i in range(len(rows) - 1)
                if rows[i][1] != rows[i + 1][1]) + "）")
    return _svg(width, height, "".join(parts), title), note


def count_chart(rows: list, *, title: str, width: int = 640) -> tuple:
    """rows: [(label, count)] 計數橫條（事件流分類）。"""
    rows = [(str(n), int(v)) for n, v in rows]
    if not rows:
        return "", f"{title}：資料不足"
    height = 30 + 22 * len(rows) + 8
    label_w, val_w = 110, 80
    plot_r = width - val_w
    vmax = max(v for _, v in rows) or 1
    parts = [f'<text x="8" y="16" fill="{GOLD}" font-size="13" '
             f'font-weight="600">{_esc(title)}</text>']
    for i, (name, v) in enumerate(rows):
        cy = 26 + i * 22
        bw = (plot_r - label_w) * v / vmax
        parts.append(
            f'<text x="{label_w - 6}" y="{cy + 13}" fill="{TEXT}" '
            f'font-size="11" text-anchor="end">{_esc(name)}</text>'
            f'<rect x="{label_w}" y="{cy + 2}" width="{max(bw, 1):.1f}" '
            f'height="15" fill="#8a6d2f" rx="2"/>'
            f'<text x="{plot_r + 6}" y="{cy + 13}" fill="{MUTED}" '
            f'font-size="11">整合 {v} 則</text>')
    note = f"{title}：" + "、".join(f"{n} {v} 則" for n, v in rows)
    return _svg(width, height, "".join(parts), title), note
