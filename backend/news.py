"""News dedupe + daily briefing template (owner 2026-12-12 第一版架構指令).

新聞整理官（news_editor）的確定性工具層：
  - NewsSource 可插拔介面：目前只有 StubNewsSource（fail-closed，
    明說無來源，不編造新聞）；之後接真實來源（官方公告/RSS 等）
    只需實作 fetch()，去重與模板不動。
  - dedupe_news：同一事件多來源只留一則。判定：標題正規化後相同，
    或標題 token（CJK bigram + latin 詞）Jaccard 相似度 >= 門檻。
    保留規則：來源權威度高者優先（authority 越大越權威，
    例如官方公告 > 主流媒體 > 轉載），同權威保留最早發布者；
    被合併的來源全部記錄在 merged_sources，不遺失出處。
  - summarize_speech：發言整理——把群組討論依發言者歸納重點句，
    供新聞整理官把討論與新聞對齊（誰說了什麼重點）。
  - DailyBriefing：固定四區塊模板（今日重大新聞／台股產業趨勢／
    指數趨勢／美股產業趨勢），render_html() 預覽版 +
    render_text() LINE 純文字版，結構一致；每則附來源與時間戳，
    缺資料的區塊顯示「資料不足」，不編造。
"""
from __future__ import annotations

from .stock_names import annotate_codes

import html
import re
from dataclasses import dataclass, field
from typing import Protocol

from .rag import tokenize


class NewsUnavailable(Exception):
    """No real news source connected / fetch failed: fail closed."""


@dataclass
class NewsItem:
    title: str
    source: str                      # 來源名稱（必填，不可空白）
    published_at: str                # ISO 8601 with timezone（必填）
    url: str = ""
    summary: str = ""
    market: str = ""                 # "TW" | "US" | ""（全球/未分類）
    authority: int = 0               # 越大越權威：官方公告 3、主流媒體 2、轉載 1
    merged_sources: list = field(default_factory=list)  # 去重合併掉的出處
    duplicate_count: int = 0

    def __post_init__(self):
        if not self.source.strip() or not self.published_at.strip():
            raise ValueError("news item requires source and published_at "
                             "(fail-closed: no source/timestamp, no item)")


class NewsSource(Protocol):
    """Pluggable news source. Real sources plug in here later."""

    def fetch(self, *, since: str, markets: tuple = ("TW", "US")) -> list:
        """Return list[NewsItem] published at/after `since` (ISO 8601)."""
        ...


class StubNewsSource:
    """No real source wired yet. Raises instead of inventing news."""

    def fetch(self, *, since: str, markets: tuple = ("TW", "US")) -> list:
        raise NewsUnavailable(
            "news source is a stub; no real source connected yet "
            "(planned: official announcements / RSS, pending owner approval)")


# ---------------------------------------------------------------- dedupe
_PUNCT = re.compile(r"[\s\W_]+", re.UNICODE)


def _normalize_title(title: str) -> str:
    return _PUNCT.sub("", (title or "").lower())


_TEMPLATE_TOKENS = {"重大", "訊息", "公告", "本公", "公司", "董事", "事會",
                    "決議", "sec", "8-k", "filer", "重大訊息"}


def _title_tokens(title: str) -> set:
    return set(tokenize(title)) - _TEMPLATE_TOKENS


_QUOTED = re.compile(r"[「『]([^「」『』]{4,})[」』]")


def _similar(a: NewsItem, b: NewsItem, threshold: float) -> bool:
    if _normalize_title(a.title) == _normalize_title(b.title):
        return True
    ta, tb = _title_tokens(a.title), _title_tokens(b.title)
    if not ta or not tb:
        return False
    if len(ta & tb) / len(ta | tb) >= threshold:
        return True
    # 近似重複（同事件不同措辭）：token 覆蓋率夠高視為同事件
    if len(ta & tb) / min(len(ta), len(tb)) >= 0.65:
        return True
    # 同一引號關鍵句 + 共同主體詞（例：輝達「只租不賣」多角度報導）
    qa, qb = set(_QUOTED.findall(a.title)), set(_QUOTED.findall(b.title))
    if qa & qb and len(ta & tb) >= 3:
        return True
    # 同事件不同措辭（owner 2026-12-15 收斂）：共同主體＋共同事件詞
    # ＋標題覆蓋率達 0.25 才合併；只有主體相同、事件不同不合併。
    entities = ("輝達", "NVIDIA", "台積電", "TSMC", "川普", "Trump",
                "聯準會", "Fed", "蘋果", "Apple", "特斯拉", "Tesla",
                "微軟", "Microsoft", "谷歌", "Google", "亞馬遜",
                "Amazon", "Meta", "博通", "Broadcom", "超微", "AMD",
                "美光", "Micron", "艾司摩爾", "ASML")
    events = ("管制", "制裁", "關稅", "禁令", "出口限制", "晶片限制",
              "降息", "升息", "利率決策", "財報", "裁員", "收購",
              "併購", "訂單", "漲價", "暴跌", "大漲", "停產", "下修",
              "上修")
    shared_entity = any(e in a.title and e in b.title for e in entities)
    shared_event = any(e in a.title and e in b.title for e in events)
    if shared_entity and shared_event and \
            len(ta & tb) / min(len(ta), len(tb)) >= 0.25:
        return True
    return False


def _keeper_key(item: NewsItem):
    from .cleaning import parse_dt
    dt = parse_dt(item.published_at)
    return (-item.authority, dt.timestamp() if dt else 0)


def dedupe_news(items: list, *, threshold: float = 0.6) -> list:
    """同一事件多來源合併成一則，保留最權威（同權威最早）那則。

    回傳依發布時間排序的去重清單；被合併者的出處記在
    keeper.merged_sources（source/published_at/url），duplicate_count
    為合併掉的則數。輸入不被修改（回傳新物件）。"""
    groups: list[list] = []
    for item in items:
        for group in groups:
            if any(_similar(item, member, threshold) for member in group):
                group.append(item)
                break
        else:
            groups.append([item])

    deduped = []
    for group in groups:
        keeper = min(group, key=_keeper_key)
        merged = [m for m in group if m is not keeper]
        deduped.append(NewsItem(
            title=keeper.title, source=keeper.source,
            published_at=keeper.published_at, url=keeper.url,
            summary=keeper.summary, market=keeper.market,
            authority=keeper.authority,
            merged_sources=[{"source": m.source,
                             "published_at": m.published_at,
                             "url": m.url} for m in merged],
            duplicate_count=len(merged),
        ))
    from .cleaning import parse_dt as _pdt
    deduped.sort(key=lambda i: (_pdt(i.published_at).timestamp()
                                if _pdt(i.published_at) else 0))
    return deduped


# ------------------------------------------------------- 發言整理（討論對齊）
_INVESTMENT_HINTS = ("股", "指數", "新聞", "Fed", "央行", "財報", "營收",
                     "利率", "台積", "半導體", "AI", "美股", "台股", "風險")


def summarize_speech(messages: list) -> list:
    """把群組討論依發言者整理重點。

    messages: [{"user_id":..., "text":..., "created_at":...}, ...]
    回傳 [{"user_id", "message_count", "key_points":[重點句...]}]，
    重點句 = 含投資相關關鍵詞的發言（去重、保序、每人上限 5 句）。
    這是確定性整理，不做語意改寫；新聞整理官再拿它與新聞對齊。"""
    by_user: dict[str, dict] = {}
    for msg in messages:
        uid = msg.get("user_id") or "unknown"
        text = (msg.get("text") or "").strip()
        entry = by_user.setdefault(uid, {"user_id": uid, "message_count": 0,
                                         "key_points": []})
        entry["message_count"] += 1
        if text and any(h in text for h in _INVESTMENT_HINTS):
            if text not in entry["key_points"] and len(entry["key_points"]) < 5:
                entry["key_points"].append(text)
    return list(by_user.values())


# ------------------------------------------------------------ 每日簡報模板
SECTIONS = [
    ("major_news", "今日重大新聞"),
    ("tw_industry", "台股產業趨勢"),
    ("index_trend", "指數趨勢"),
    ("us_industry", "美股產業趨勢"),
    ("cross_market", "跨市場對照（台/日/韓產業強弱）"),
]
SECTION_KEYS = [k for k, _ in SECTIONS]
NO_DATA = "資料不足"

# 指數區模組化分區（owner 2026-12-15）：面板/卡片/文字版同分區
INDEX_GROUPS = ["台股現貨", "台指期全日盤", "美股指數",
                "美元／利率／匯率", "其他"]


def index_group(text: str, tags: list) -> str:
    tags = set(tags or [])
    if "台指期" in tags or "台指期" in text:
        return "台指期全日盤"
    if "加權指數" in text or "櫃買指數" in text:
        return "台股現貨"
    if "美股" in tags:
        return "美股指數"
    if tags & {"匯率", "利率", "美元", "美債", "日圓", "台幣"}:
        return "美元／利率／匯率"
    return "其他"


@dataclass
class BriefingEntry:
    text: str
    source: str = ""
    timestamp: str = ""              # ISO 8601 with timezone
    url: str = ""
    tags: list = field(default_factory=list)   # 標籤重點（filters.tag_item）
    highlight: str = ""                        # 一句重點摘要

    def __post_init__(self):
        if not self.source.strip() or not self.timestamp.strip():
            raise ValueError("briefing entry requires source and timestamp "
                             "(fail-closed)")


@dataclass
class DailyBriefing:
    date: str                        # YYYY-MM-DD（Asia/Taipei）
    sections: dict = field(default_factory=dict)  # key -> list[BriefingEntry]
    generated_at: str = ""           # ISO 8601 with timezone
    summary: dict = field(default_factory=dict)   # 事件摘要區（filters.event_summary）
    stream: list = field(default_factory=list)    # 事件流五分類（filters.build_event_stream）
    charts: list = field(default_factory=list)    # [(標題, svg, 結論一句話)]
    macro: list = field(default_factory=list)     # 面板頂部指標 [{label,value,pct}]
    filter_note: str = ""
    experts: list = field(default_factory=list)  # 五專家隔離路由摘要
    conclusion: dict = field(default_factory=dict)  # 主席收斂：一句話＋三重點＋一風險

    def _tpe_hm(self, iso: str) -> str:
        from .cleaning import parse_dt, TPE
        dt = parse_dt(iso)
        return dt.astimezone(TPE).strftime("%H:%M") if dt else iso[11:16]

    def _tpe_full(self, iso: str) -> str:
        from .cleaning import fmt_taipei
        return fmt_taipei(iso)

    def _severity_label(self) -> str:
        return {"high": "高", "medium": "中", "low": "低"}.get(
            self.summary.get("severity", "low"), "低")

    def _entries(self, key: str) -> list:
        return self.sections.get(key) or []

    def _conclusion(self) -> dict:
        if self.conclusion:
            return self.conclusion
        if self.experts or self.summary:
            from .experts import chairman_conclusion
            return chairman_conclusion(self.sections, self.experts,
                                       self.summary)
        return {}

    # LINE 群組推送用：純文字，結構與 HTML 版一致
    def render_text(self) -> str:
        lines = [f"【胖橘小幫手｜每日簡報 {self.date}】"]
        conclusion = self._conclusion()
        if conclusion:
            lines += ["", "■ 主席收斂結論",
                      f"今日一句話：{annotate_codes(conclusion['headline'])}",
                      "三個重點："]
            lines += [f"・{annotate_codes(p)}"
                      for p in conclusion.get("points", [])]
            lines.append(f"一個風險：{annotate_codes(conclusion.get('risk', ''))}")
        if self.experts:
            lines += ["", "■ 五專家一句建議（細節見完整簡報）"]
            for ex in self.experts:
                lines.append(f"【{ex['name']}】{ex['advice']}")
        if self.summary:
            lines += ["", "■ 今日重點",
                      f"・{annotate_codes(self.summary.get('text', NO_DATA))}",
                      f"　重要程度：{self._severity_label()}"]
        if self.stream:
            lines += ["", "■ 新聞分類（明細見完整簡報）"]
            for cat in self.stream:
                hour = self._tpe_hm(cat["latest"])[:2]
                lines.append(f"・{hour}時 {cat['category']}（共 {cat['count']} 則）")
        if self.charts:
            lines += ["", "■ 圖表結論"]
            for title, _svg, note in self.charts:
                if note:
                    lines.append(f"・{title}：{note}")
        for key, title in SECTIONS:
            lines.append("")
            lines.append(f"■ {title}")
            entries = self._entries(key)
            if not entries:
                lines.append(f"・{NO_DATA}")
            shown = entries if key == "index_trend" else entries[:5]
            if key == "index_trend":
                shown = [e for g in INDEX_GROUPS for e in entries
                         if index_group(e.text, e.tags) == g]
            elif len(entries) > 5:
                lines.append(f"（前 5 則，其餘 {len(entries) - 5} 則見完整簡報）")
            last_group = None
            for e in shown:
                if key == "index_trend":
                    g = index_group(e.text, e.tags)
                    if g != last_group:
                        lines.append(f"【{g}】")
                        last_group = g
                lines.append(f"・{annotate_codes(e.text)}")
                if e.highlight:
                    lines.append(f"　重點：{e.highlight}")
                lines.append(f"　來源：{e.source}｜{self._tpe_full(e.timestamp)}"
                             + (f"｜{e.url}" if e.url else ""))
        if self.filter_note:
            lines += ["", f"（{self.filter_note}）"]
        lines.append("")
        lines.append("（資料來源與時間如上；資料不足時不推測。"
                      "本簡報為資訊整理，非投資建議。）")
        return "\n".join(lines)

    # 預覽用 HTML：手機可讀、乾淨版面、無外部資源
    def render_html(self) -> str:
        # 圖併入對應區塊（指數趨勢含圖），全部收折式、右側箭頭
        chart_by_section = {}
        for t, svg, note in self.charts:
            if not svg:
                continue
            key = ("index_trend" if ("加權" in t or "四市場" in t) else
                   "tw_industry" if "台股類股" in t else
                   "us_industry" if "美股" in t else None)
            if key:
                chart_by_section.setdefault(key, []).append((t, svg, note))

        def fold(title, count_label, body, *, open_=False):
            return (f'<details class="fold"{" open" if open_ else ""}>'
                    f'<summary><span class="fold-title">{html.escape(title)}</span>'
                    f'<span class="fold-count">{html.escape(count_label)}</span>'
                    f'<span class="arrow" aria-hidden="true">▸</span></summary>'
                    f'<div class="fold-body">{body}</div></details>')

        blocks = []
        for key, title in SECTIONS:
            entries = self._entries(key)
            if entries:
                def _item(e):
                    return ("<li><p class=\"t\">{}</p>{}"
                            "<p class=\"meta\">來源：{}{}｜{}</p></li>").format(
                        html.escape(annotate_codes(e.text)),
                        ("<p class=\"tags\">標籤：" + html.escape("／".join(e.tags))
                         + (f"｜重點：{html.escape(e.highlight)}"
                            if e.highlight else "") + "</p>"
                         if e.tags or e.highlight else ""),
                        html.escape(e.source),
                        (f'｜<a href="{html.escape(e.url, quote=True)}">連結</a>'
                         if e.url else ""),
                        html.escape(self._tpe_full(e.timestamp)))
                if key == "index_trend":
                    body = "".join(
                        f'<div class="group"><h3>{g}</h3><ul>'
                        + "".join(_item(e) for e in entries
                                  if index_group(e.text, e.tags) == g)
                        + "</ul></div>"
                        for g in INDEX_GROUPS
                        if any(index_group(e.text, e.tags) == g
                               for e in entries))
                else:
                    # 收斂：前 5 則展開，其餘次要降到巢狀收折區
                    body = "<ul>" + "".join(
                        _item(e) for e in entries[:5]) + "</ul>"
                    if len(entries) > 5:
                        body += fold(
                            "其餘次要資訊", f"{len(entries) - 5} 則",
                            "<ul>" + "".join(_item(e)
                                              for e in entries[5:])
                            + "</ul>")
            else:
                body = f'<p class="nodata">{NO_DATA}</p>'
            for t, svg, note in chart_by_section.get(key, []):
                body += (f'<div class="chart"><p class="chart-title">'
                         f'{html.escape(t)}</p>{svg}'
                         f'<p class="meta">{html.escape(note)}</p></div>')
            count_label = f"{len(entries)} 則" if entries else NO_DATA
            blocks.append(fold(title, count_label, body))
        summary_html = ""
        if self.summary:
            caps = "".join(f'<span class="capsule">{html.escape(x)}</span>'
                           for x in self.summary.get("instruments", []))
            reasons = "".join(f'<span class="capsule">{html.escape(x)}</span>'
                              for x in self.summary.get("reasons", []))
            summary_html = fold(
                "今日重點",
                f"重要程度 {self._severity_label()}",
                f"<p class=\"t\">{html.escape(annotate_codes(self.summary.get('text', NO_DATA)))}</p>"
                f"<p>影響商品：{caps or NO_DATA}</p>"
                f"<p>重要程度：<span class=\"capsule\">"
                f"{html.escape(self._severity_label())}</span></p>"
                f"<p>原因：{reasons or NO_DATA}</p>")
        conclusion = self._conclusion()
        conclusion_html = ""
        if conclusion:
            points = "".join(
                f"<li>{html.escape(annotate_codes(p))}</li>"
                for p in conclusion.get("points", []))
            conclusion_html = (
                '<section class="conclusion"><h2>主席收斂結論</h2>'
                f'<p class="t"><b>今日一句話：</b>'
                f'{html.escape(annotate_codes(conclusion["headline"]))}</p>'
                f'<p class="meta">三個重點</p><ul>{points}</ul>'
                f'<p class="risk"><b>一個風險：</b>'
                f'{html.escape(annotate_codes(conclusion.get("risk", "")))}</p>'
                '</section>')
        experts_html = ""
        if self.experts:
            # 每人只留一句建議露在外面，細節收折（owner 2026-12-15）
            rows = "".join(
                f"<li><b>【{html.escape(ex['name'])}】</b>"
                f"{html.escape(ex['advice'])}"
                + fold("細節", ex.get("duty", ""),
                       f"<p class=\"t\">{html.escape(ex['summary'])}</p>")
                + "</li>"
                for ex in self.experts)
            experts_html = (
                '<section><h2>五專家一句建議</h2>'
                f"<ul>{rows}</ul></section>")
        stream_html = ""
        if self.stream:
            blocks_stream = []
            for cat in self.stream:
                hour = self._tpe_hm(cat["latest"])[:2]
                nums = "".join(f'<span class="capsule">{html.escape(x)}</span>'
                               for x in cat.get("numeric_tags", []))
                rows = "".join(
                    f"<li><span class=\"hour\">{html.escape(self._tpe_hm(it['published_at']))}</span> "
                    f"{html.escape(annotate_codes(it['title']))}</li>" for it in cat["items"])
                blocks_stream.append(fold(
                    f"{hour}時 {cat['category']}",
                    f"共 {cat['count']} 則",
                    f"<p>{nums}</p><p>相關新聞（{cat['count']} 則，由新到舊）</p>"
                    f"<ul>{rows}</ul>"))
            total_stream = sum(c["count"] for c in self.stream)
            stream_html = fold("新聞分類", f"共 {total_stream} 則",
                               "".join(blocks_stream))
        charts_html = ""  # 圖已併入對應收折區塊
        gen = (f'<p class="gen">更新時間：{html.escape(self._tpe_full(self.generated_at))}</p>'
               if self.generated_at else "")
        news_count = len(self._entries("major_news"))
        kpis = ('<div class="kpis">'
                f'<div class="kpi"><b>{news_count}</b><span>重大新聞</span></div>'
                f'<div class="kpi"><b>{html.escape(self._severity_label())}</b>'
                '<span>重要程度</span></div>'
                f'<div class="kpi"><b>{len(self.charts)}</b><span>圖表</span></div>'
                '</div>')
        macro_html = ""
        if self.macro:
            grouped = {}
            for m in self.macro:
                g = ("台指期全日盤" if "台指期" in str(m.get("label", ""))
                     else "美元／利率／匯率")
                grouped.setdefault(g, []).append(m)
            parts = []
            for g in INDEX_GROUPS:
                if g not in grouped:
                    continue
                cells = []
                for m in grouped[g]:
                    pct = m.get("pct")
                    cls = ("up" if pct and pct > 0 else
                           "down" if pct and pct < 0 else "")
                    pct_label = (f" {pct:+.2f}%" if pct is not None else "")
                    cells.append(
                        f'<div class="kpi"><b class="{cls}">'
                        f'{html.escape(str(m.get("value", NO_DATA)))}</b>'
                        f'<span>{html.escape(str(m.get("label", "")))}'
                        f'{pct_label}</span></div>')
                parts.append(f'<div class="group"><h3>{g}</h3>'
                             '<div class="kpis">' + "".join(cells)
                             + '</div></div>')
            macro_html = "".join(parts)
        sections_html = "".join(blocks)
        return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>胖橘小幫手｜每日簡報 {html.escape(self.date)}</title>
<style>
*{{box-sizing:border-box}}
html,body{{max-width:100%;overflow-x:hidden}}
body{{font-family:-apple-system,"Noto Sans TC",sans-serif;margin:0;
background:#121212;color:#eee;overflow-wrap:anywhere;word-break:break-word}}
main{{width:100%;max-width:720px;margin:0 auto;padding:20px 16px 40px}}
h1{{font-size:22px;margin:8px 0 4px}}
.gen{{color:#777;font-size:13px;margin:0 0 16px}}
section{{background:#1c1c1e;border:1px solid #333;border-radius:12px;
padding:14px 18px;margin:0 0 14px;max-width:100%;min-width:0}}
h2{{font-size:17px;margin:0 0 10px;color:#e8c15a}}
ul{{margin:0;padding-left:18px;max-width:100%}}
li{{margin:0 0 10px;min-width:0;overflow-wrap:anywhere}}
p{{overflow-wrap:anywhere}}
a{{overflow-wrap:anywhere}}
.t{{margin:0;line-height:1.55}}
.meta{{margin:2px 0 0;color:#777;font-size:13px}}
.tags{{margin:2px 0 0;color:#e8c15a;font-size:13px}}
.capsule{{display:inline-block;max-width:100%;white-space:normal;overflow-wrap:anywhere;background:#2a2410;color:#e8c15a;border:1px solid #e8c15a;border-radius:999px;padding:2px 10px;margin:2px 4px 2px 0;font-size:13px}}
details{{background:#1c1c1e;border:1px solid #333;border-radius:12px;padding:12px 18px;margin:0 0 10px;max-width:100%;min-width:0}}
summary{{cursor:pointer;font-size:16px;list-style:none;display:flex;align-items:center;gap:10px;padding:4px 0;max-width:100%;min-width:0}}
summary::-webkit-details-marker{{display:none}}
.fold-title{{color:#e8c15a;font-weight:700;font-size:17px;flex:1 1 auto;min-width:0;overflow-wrap:anywhere}}
.fold-count{{color:#999;font-size:13px;flex:0 1 auto;min-width:0;text-align:right;overflow-wrap:anywhere}}
.arrow{{display:inline-flex;align-items:center;justify-content:center;width:30px;height:30px;border:1px solid #555;border-radius:8px;color:#eee;font-size:15px;transition:transform .18s ease;flex:none}}
details[open]>summary .arrow{{transform:rotate(90deg)}}
.fold-body{{padding-top:10px;max-width:100%;min-width:0}}
.fold-body .fold{{background:#161617;padding:10px 12px}}
li>details{{margin-top:6px;padding:8px 12px}}
.chart{{margin:14px 0 4px;background:#161617;border:1px solid #2c2c2e;border-radius:10px;padding:12px;max-width:100%;overflow-x:auto}}
.kpis{{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 14px;max-width:100%}}
.kpi{{flex:1 1 96px;min-width:0;background:#1c1c1e;border:1px solid #333;border-radius:12px;padding:10px 12px;overflow-wrap:anywhere}}
.kpi b{{display:block;color:#e8c15a;font-size:18px;overflow-wrap:anywhere}}
.kpi b.up{{color:#e5534b}}
.kpi b.down{{color:#3fb950}}
.kpi span{{color:#999;font-size:12px}}
.chart-title{{color:#e8c15a;font-weight:600;margin:0 0 6px}}
.chart svg,img,svg{{max-width:100%;height:auto;display:block}}
table{{display:block;max-width:100%;overflow-x:auto}}
pre,code{{max-width:100%;overflow-x:auto;white-space:pre-wrap;overflow-wrap:anywhere}}
.hour{{color:#e8c15a;font-weight:600}}
.mkt-toggles{{display:flex;flex-wrap:wrap;gap:8px 16px;margin:0 0 8px}}
.mkt-toggle{{font-size:13px;cursor:pointer;display:inline-flex;align-items:center;gap:5px;min-width:0}}
.mkt-toggle input{{width:16px;height:16px;accent-color:#e8c15a;flex:none}}
.nodata{{color:#999;margin:0}}
.group{{margin:0 0 14px;min-width:0}}
.group h3{{color:#e8c15a;font-size:14px;margin:0 0 8px;letter-spacing:1px}}
.group .kpis{{margin:0}}
footer{{color:#888;font-size:13px;line-height:1.6}}
.conclusion{{border-color:#e8c15a}}
.conclusion .risk{{color:#e5534b;line-height:1.55}}
@media (max-width:480px){{
main{{padding:14px 12px 32px}}
section{{padding:12px}}
details{{padding:10px 12px}}
.fold-body .fold,li>details{{padding:8px 10px}}
ul{{padding-left:16px}}
summary{{gap:8px}}
.fold-title{{font-size:16px}}
.chart{{padding:8px}}
.kpi{{flex-basis:calc(50% - 4px);padding:8px 10px}}
.kpi b{{font-size:16px}}
}}
</style>
</head>
<body>
<main>
<h1>🐱 胖橘小幫手｜每日簡報 {html.escape(self.date)}</h1>
{gen}
{conclusion_html}
{experts_html}
{fold("指標總覽", "次要資訊", kpis + macro_html)}
{summary_html}
{stream_html}
{charts_html}
{sections_html}
{f'<p class="meta">{html.escape(self.filter_note)}</p>' if self.filter_note else ''}
<footer>資料來源與時間如上；資料不足時不推測。本簡報為資訊整理，非投資建議。</footer>
</main>
</body>
</html>
"""


def briefing_from_news(date: str, news_items: list, *,
                       tw_industry: list = (), index_trend: list = (),
                       us_industry: list = (),
                       generated_at: str = "") -> DailyBriefing:
    """去重後新聞進「今日重大新聞」；其餘三區塊由對應角色補
    BriefingEntry（台股產業=fundamental、指數=technical、
    美股產業=macro/fundamental）。沒補的區塊 render 時顯示資料不足。"""
    major = []
    for item in dedupe_news(list(news_items)):
        text = item.title + (f"——{item.summary}" if item.summary else "")
        if item.duplicate_count:
            others = "、".join(m["source"] for m in item.merged_sources)
            text += f"（另有 {item.duplicate_count} 則相同新聞已合併：{others}）"
        major.append(BriefingEntry(text=text, source=item.source,
                                   timestamp=item.published_at, url=item.url))
    return DailyBriefing(
        date=date, generated_at=generated_at,
        sections={"major_news": major,
                  "tw_industry": list(tw_industry),
                  "index_trend": list(index_trend),
                  "us_industry": list(us_industry)})
