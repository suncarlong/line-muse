"""個股線圖 PNG（owner 2026-12-12「個股呼叫加上線圖，均線疊加」）。

近 60 日日K收盤價線 + 20/40/200MA 三條均線同一張圖重疊比較
（與四市場重疊圖同一種呈現），深色底、不同顏色圖例、標最新收盤。
PNG 上傳到既有 relay Worker（POST /chart，Bearer POLL_TOKEN），
LINE Flex 卡片 hero image 引用固定網址 /chart/<name>.png。
同股同日只產一次（本機快取標記）；relay 端圖檔 7 天自動清理。
任何一步失敗回 None，呼叫端退回無圖卡片，不擋回覆。
"""
from __future__ import annotations

import base64
import io
import json
import os
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RELAY_BASE_URL = os.environ.get(
    "RELAY_BASE_URL",
    "https://your-relay.example.workers.dev")
CACHE_DIR = ROOT / "data" / "cache" / "charts"

BG = (28, 28, 30)
GRID = (51, 51, 51)
TEXT = (238, 238, 238)
MUTED = (153, 153, 153)
GOLD = (232, 193, 90)
COLORS = {"close": TEXT, 20: GOLD, 40: (88, 166, 255),
          200: (188, 140, 255)}
FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


def _date_label(ts) -> str:
    from datetime import datetime, timezone
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
    except Exception:
        return ""


def _font(size: int, bold: bool = False):
    from PIL import ImageFont
    path = FONT_CANDIDATES[1 if bold else 0]
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.load_default()


def render_stock_chart_png(series: list, *, code: str,
                           width: int = 1000, height: int = 560) -> bytes:
    """series: [(YYYY-MM-DD, close)] 完整日K；只畫最後 60 日，
    MA 用完整序列算（200MA 需要更長歷史）。"""
    from PIL import Image, ImageDraw

    closes = [c for _, c in series]
    if len(closes) < 20:
        raise ValueError("日K資料不足，無法繪圖")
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
    left, right, top, bottom = 16, width - 180, 64, height - 64

    def x(i):
        return left + i * (right - left) / max(len(view) - 1, 1)

    def y(v):
        return top + (hi - v) * (bottom - top) / (hi - lo)

    img = Image.new("RGB", (width, height), BG)
    d = ImageDraw.Draw(img)
    d.text((left, 14), f"{code}  60D Close + MA", fill=GOLD,
           font=_font(30, bold=True))
    for frac in (0, 0.5, 1):
        v = lo + (hi - lo) * frac
        d.line([(left, y(v)), (right, y(v))], fill=GRID, width=1)
        d.text((right + 10, y(v) - 12), f"{v:,.0f}", fill=MUTED,
               font=_font(22))

    def polyline(vals, color, width_px, dashed=False):
        pts = [(x(i), y(v)) for i, v in enumerate(vals)]
        if not dashed:
            d.line(pts, fill=color, width=width_px, joint="curve")
            return
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            # 虛線：每段只畫前 60%
            d.line([(x1, y1), (x1 + (x2 - x1) * 0.6,
                               y1 + (y2 - y1) * 0.6)],
                   fill=color, width=width_px)

    for w, vals in mas.items():
        polyline(vals, COLORS[w], 3, dashed=True)
    polyline(view_closes, COLORS["close"], 4)
    last = view_closes[-1]
    lx, ly = x(len(view) - 1), y(last)
    d.ellipse([lx - 7, ly - 7, lx + 7, ly + 7], fill=GOLD)
    d.text((right + 10, ly - 34), f"{last:,.2f}", fill=GOLD,
           font=_font(26, bold=True))
    # 圖例（重疊比較、不同顏色）
    legend = [("Close", COLORS["close"])] + [
        (f"{w}MA", COLORS[w]) for w in mas]
    lx0 = left
    for label, color in legend:
        d.line([(lx0, height - 34), (lx0 + 36, height - 34)],
               fill=color, width=4)
        d.text((lx0 + 44, height - 46), label, fill=color,
               font=_font(24))
        lx0 += 44 + int(d.textlength(label, font=_font(24))) + 36
    date_label = f"{view[0][0]} ~ {view[-1][0]}"
    d.text((width - 16 - d.textlength(date_label, font=_font(22)),
            height - 46), date_label, fill=MUTED, font=_font(22))
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _poll_token() -> str:
    return os.environ.get("RELAY_POLL_TOKEN") or (
        ROOT / ".secrets" / "poll_token").read_text().strip()


def upload_chart_png(name: str, png: bytes) -> str:
    """POST /chart 到 relay；回傳公開圖檔網址。
    Cloudflare 邊緣偶發斷連，每次新連線重試 4 次（同名覆寫，冪等）。"""
    payload = json.dumps({
        "name": name,
        "png_base64": base64.b64encode(png).decode("ascii"),
    }).encode("utf-8")
    last = None
    for _ in range(4):
        req = urllib.request.Request(
            RELAY_BASE_URL + "/chart", data=payload, method="POST",
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {_poll_token()}",
                     "User-Agent": "example-advisory/1.0",
                     "Connection": "close"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"chart upload HTTP {resp.status}")
            return f"{RELAY_BASE_URL}/chart/{name}.png"
        except urllib.error.HTTPError:
            raise  # 4xx 是真錯誤（如檔名不合規），不重試
        except Exception as exc:
            last = exc
    raise last


def render_tw_stock_chart_png(result: dict, *, width: int = 1000,
                              height: int = 700) -> bytes:
    """台股雙週期線圖：60分（上）+ 日K（下），收盤+20/40/200MA 真實曲線。

    均線用 ma_series（完整序列算、最後 120 根）；舊資料無 ma_series 時
    只畫期數足夠的尾段，不補零不用負索引。y 軸只取價格與均線實際範圍。
    圖內文字英文（字型無中文，避免豆腐字）；右側標均線數值與打勾打叉。
    """
    from PIL import Image, ImageDraw

    panels = [("60m", "60m"), ("1d", "Daily")]
    panels = [(k, lab) for k, lab in panels
              if len(result["timeframes"][k].get("series") or []) >= 20]
    if not panels:
        raise ValueError("雙週期資料不足，無法繪圖")
    img = Image.new("RGB", (width, height), BG)
    d = ImageDraw.Draw(img)
    d.text((16, 12), f"{result['code']}  60m / Daily", fill=GOLD,
           font=_font(30, bold=True))
    top0 = 58
    panel_h = (height - top0 - 40) // len(panels)
    for idx, (key, panel_label) in enumerate(panels):
        tf = result["timeframes"][key]
        view = tf["series"][-120:]
        mas = {w: vs[-len(view):]
               for w, vs in (tf.get("ma_series") or {}).items() if vs}
        if not mas:
            for w in (20, 40):
                if len(view) >= w:
                    mas[w] = [sum(view[i - w + 1:i + 1]) / w
                              for i in range(w - 1, len(view))]
        vals = view + [v for vs in mas.values() for v in vs]
        lo, hi = min(vals), max(vals)
        pad = (hi - lo) * 0.08 or 1
        lo, hi = lo - pad, hi + pad
        left, right = 16, width - 210
        top = top0 + idx * panel_h + 30
        bottom = top0 + (idx + 1) * panel_h - 12

        def x(i, left=left, right=right, n=len(view)):
            return left + i * (right - left) / max(n - 1, 1)

        def y(v, top=top, bottom=bottom, lo=lo, hi=hi):
            return top + (hi - v) * (bottom - top) / (hi - lo)

        align_en = {"多頭排列": "Bullish", "空頭排列": "Bearish"}.get(
            tf["alignment"], "Flat")
        d.text((left, top - 28),
               f"{panel_label}  {align_en}  (last {len(view)} bars)",
               fill=TEXT, font=_font(24, bold=True))
        for frac in (0, 0.5, 1):
            v = lo + (hi - lo) * frac
            d.line([(left, y(v)), (right, y(v))], fill=GRID, width=1)
            if frac > 0:  # 下緣列給日期標籤，避免重疊
                d.text((left + 4, y(v) + 4), f"{v:,.0f}", fill=MUTED,
                       font=_font(18))
        stamps = tf.get("stamps") or []
        if len(stamps) >= 2:
            d.text((left, bottom - 20), _date_label(stamps[0]),
                   fill=MUTED, font=_font(17))
            end_label = _date_label(stamps[-1])
            d.text((right - d.textlength(end_label, font=_font(17)),
                    bottom - 20), end_label, fill=MUTED, font=_font(17))
        for w, vs in mas.items():
            # 標準畫法：SMA 逐根移動、實線、與收盤同時間軸右對齊，
            # 期數不足的左段不畫（不補零、不延伸）
            offset = len(view) - len(vs)
            pts = [(x(offset + i), y(v)) for i, v in enumerate(vs)]
            if len(pts) > 1:
                d.line(pts, fill=COLORS[w], width=3, joint="curve")
        d.line([(x(i), y(v)) for i, v in enumerate(view)],
               fill=COLORS["close"], width=4, joint="curve")
        last = view[-1]
        d.ellipse([x(len(view) - 1) - 6, y(last) - 6,
                   x(len(view) - 1) + 6, y(last) + 6], fill=GOLD)
        price_text = f"{last:,.2f}"
        d.text((right - 12 - d.textlength(price_text,
                                          font=_font(24, bold=True)),
                y(last) - 36), price_text, fill=GOLD,
               font=_font(24, bold=True))
        label_y = top + 2
        for w in (20, 40, 200):
            if tf["mas"].get(w):
                mark = "✓" if last >= tf["mas"][w] else "✗"
                d.text((right + 10, label_y),
                       f"{w}MA {tf['mas'][w]:,.2f} {mark}",
                       fill=COLORS[w], font=_font(19))
                label_y += 24
    legend = [("Close", COLORS["close"]), ("20MA", COLORS[20]),
              ("40MA", COLORS[40]), ("200MA", COLORS[200])]
    lx0 = 16
    for legend_label, color in legend:
        d.line([(lx0, height - 24), (lx0 + 36, height - 24)],
               fill=color, width=4)
        d.text((lx0 + 44, height - 36), legend_label, fill=color,
               font=_font(22))
        lx0 += 44 + int(d.textlength(legend_label, font=_font(22))) + 36
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def stock_chart_url(result: dict) -> str | None:
    """個股線圖網址；同股同日快取，失敗回 None（退回無圖卡片）。"""
    try:
        code = result["code"]
        day = str(result["timestamp"])[:10].replace("-", "")
        dual = bool(result.get("timeframes"))
        # relay 圖檔名規則 <英數>-<yyyymmdd>；雙週期版加 M 區分舊日K圖
        name = f"{code}M3-{day}" if dual else f"{code}-{day}"  # M2 修圖換名避舊快取
        marker = CACHE_DIR / f"{name}.url"
        if marker.exists():
            return marker.read_text().strip() or None
        if dual:
            png = render_tw_stock_chart_png(result)
        else:
            from .stocks import daily_series
            series = daily_series(result["symbol"])
            png = render_stock_chart_png(series, code=code)
        url = upload_chart_png(name, png)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        marker.write_text(url)
        # 本機標記只留近 7 天，避免累積
        import time
        cutoff = time.time() - 7 * 24 * 3600
        for old in CACHE_DIR.glob("*.url"):
            if old.stat().st_mtime < cutoff:
                old.unlink(missing_ok=True)
        return url
    except Exception:
        return None


def render_us_stock_chart_png(result: dict, *, width: int = 1000,
                              height: int = 900) -> bytes:
    """美股三週期線圖：1h/4h/日K 三格，每格收盤+20/40/200MA 疊加。"""
    from PIL import Image, ImageDraw

    panels = [("1h", "1H"), ("4h", "4H"), ("1d", "Daily")]
    img = Image.new("RGB", (width, height), BG)
    d = ImageDraw.Draw(img)
    title = result["code"] + (f"  {result['name']}" if result.get("name")
                              else "")
    d.text((16, 12), title[:48], fill=GOLD, font=_font(30, bold=True))
    top0, panel_h = 58, (height - 58 - 40) // 3
    for idx, (key, label) in enumerate(panels):
        tf = result["timeframes"][key]
        closes_all = tf["series"]
        if len(closes_all) < 20:
            raise ValueError(f"{label} 資料不足，無法繪圖")
        view = closes_all[-120:]
        # 均線曲線用完整序列算好的 ma_series（20/40/200 都是真實曲線）；
        # 舊資料沒有 ma_series 時退回以 120 根自算 20/40。
        mas = {w: vs[-len(view):]
               for w, vs in (tf.get("ma_series") or {}).items() if vs}
        if not mas:
            for w in (20, 40):
                if len(closes_all) >= w:
                    mas[w] = [sum(closes_all[i - w + 1:i + 1]) / w
                              for i in range(len(closes_all) - len(view),
                                             len(closes_all))]
        vals = view + [v for vs in mas.values() for v in vs]
        lo, hi = min(vals), max(vals)
        pad = (hi - lo) * 0.08 or 1
        lo, hi = lo - pad, hi + pad
        left, right = 16, width - 180
        top = top0 + idx * panel_h + 30
        bottom = top0 + (idx + 1) * panel_h - 12

        def x(i, left=left, right=right, n=len(view)):
            return left + i * (right - left) / max(n - 1, 1)

        def y(v, top=top, bottom=bottom, lo=lo, hi=hi):
            return top + (hi - v) * (bottom - top) / (hi - lo)

        align_en = {"多頭排列": "Bullish", "空頭排列": "Bearish"}.get(
            tf["alignment"], "Flat")  # 圖字型無中文，避免豆腐字
        d.text((left, top - 28), f"{label}  {align_en}",
               fill=TEXT, font=_font(24, bold=True))
        for frac in (0, 0.5, 1):
            v = lo + (hi - lo) * frac
            d.line([(left, y(v)), (right, y(v))], fill=GRID, width=1)
            if frac > 0:  # 下緣列給日期標籤，避免重疊
                d.text((left + 4, y(v) + 4), f"{v:,.0f}", fill=MUTED,
                       font=_font(18))
        stamps = tf.get("stamps") or []
        if len(stamps) >= 2:
            d.text((left, bottom - 20), _date_label(stamps[0]),
                   fill=MUTED, font=_font(17))
            end_label = _date_label(stamps[-1])
            d.text((right - d.textlength(end_label, font=_font(17)),
                    bottom - 20), end_label, fill=MUTED, font=_font(17))
        for w, vs in mas.items():
            offset = len(view) - len(vs)  # 期數不足靠右對齊，左段不畫
            pts = [(x(offset + i), y(v)) for i, v in enumerate(vs)]
            if len(pts) > 1:
                d.line(pts, fill=COLORS[w], width=3, joint="curve")
        d.line([(x(i), y(v)) for i, v in enumerate(view)],
               fill=COLORS["close"], width=4, joint="curve")
        last = view[-1]
        d.ellipse([x(len(view) - 1) - 6, y(last) - 6,
                   x(len(view) - 1) + 6, y(last) + 6], fill=GOLD)
        # 最新價標在圖內點左側，避免與右側均線數值欄重疊
        price_text = f"{last:,.2f}"
        d.text((right - 12 - d.textlength(price_text, font=_font(24, bold=True)),
                y(last) - 36), price_text, fill=GOLD,
               font=_font(24, bold=True))
        # 右側標每條均線最新數值，與圖例顏色對應
        label_y = top + 2
        for w in (20, 40, 200):
            if tf["mas"].get(w):
                d.text((right + 10, label_y),
                       f"{w}MA {tf['mas'][w]:,.2f}",
                       fill=COLORS[w], font=_font(19))
                label_y += 24
    legend = [("Close", COLORS["close"]), ("20MA", COLORS[20]),
              ("40MA", COLORS[40]), ("200MA", COLORS[200])]
    lx0 = 16
    for label, color in legend:
        d.line([(lx0, height - 24), (lx0 + 36, height - 24)],
               fill=color, width=4)
        d.text((lx0 + 44, height - 36), label, fill=color,
               font=_font(22))
        lx0 += 44 + int(d.textlength(label, font=_font(22))) + 36
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def us_stock_chart_url(result: dict) -> str | None:
    """美股三週期線圖網址；同股同日快取，失敗回 None 退回無圖卡片。"""
    try:
        day = str(result["timestamp"])[:10].replace("-", "")
        # relay 檔名規則 ^[A-Za-z0-9]{1,12}-\d{8}$：舊名 US-AAPL-日期
        # 不合規、圖一直上傳失敗（2026-12-13 實查 400），改代號+US
        code = "".join(c for c in result["code"] if c.isalnum())
        name = f"{code}US2-{day}"
        marker = CACHE_DIR / f"{name}.url"
        if marker.exists():
            return marker.read_text().strip() or None
        png = render_us_stock_chart_png(result)
        url = upload_chart_png(name, png)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        marker.write_text(url)
        return url
    except Exception:
        return None
