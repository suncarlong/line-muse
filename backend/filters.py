"""多層濾網 + 標籤重點 (owner 2026-12-12 追加指令).

新聞進簡報前依序過五層，每層濾除都記錄（則數+原因+標題），可稽核：
  1 credibility 來源可信度：authority < 1（轉載以下/未知）直接擋
  2 timeliness  時效：published_at 早於 since（過期）濾除
  3 relevance   相關性：娛樂/體育/生活等與投資無關濾除；
                須含投資相關關鍵詞或為官方重大訊息/公告
  4 importance  重要性：關鍵字+影響範圍評分，低於門檻濾除
  5 dedupe      去重：同事件合併（news.dedupe_news）
通過者自動標籤：市場/產業/類型/影響（影響只在標題有明確
利多/利空措辭時標，否則「中性待觀察」，不亂標）+ 一句重點。
標籤是確定性關鍵字規則，不做語意臆測；角色發言引用時仍附來源。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from .news import NewsItem, dedupe_news

BLOCK_TOPICS = ("娛樂", "藝人", "演唱會", "電影", "影集", "體育", "棒球",
                "籃球", "足球", "網球", "奧運", "美食", "旅遊", "星座",
                "天氣", "颱風假", "彩券", "樂透", "寵物", "八卦", "緋聞")
INVEST_HINTS = ("股", "指數", "台積", "半導體", "AI", "晶片", "營收", "財報",
                "法說", "利率", "央行", "Fed", "聯準會", "通膨", "CPI",
                "GDP", "出口", "外資", "法人", "融資", "ETF", "債",
                "匯率", "美元", "新台幣", "油價", "金價", "比特幣",
                "重大訊息", "公告", "併購", "增資", "股利", "配息",
                "stock", "market", "Fed", "inflation", "earnings",
                "tariff", "chip", "semiconductor", "index", "rate",
                "SEC", "8-K", "Treasury", "jobs", "GDP")
# 重要性評分：重大訊息/總經/政策/大型公司權重高
IMPORTANCE = [
    (3, ("重大訊息", "央行", "聯準會", "Federal Reserve", "升息", "降息",
         "通膨", "CPI", "GDP", "關稅", "tariff", "制裁", "併購",
         "台積電", "TSMC", "輝達", "Nvidia", "NVIDIA")),
    (2, ("財報", "法說", "營收", "指數", "外資", "出口", "利率", "匯率",
         "半導體", "AI", "晶片", "earnings", "inflation", "jobs report")),
    (1, ("股", "ETF", "法人", "配息", "股利", "stock", "market", "SEC", "8-K")),
]
INDUSTRIES = [
    ("半導體", ("半導體", "晶片", "台積", "聯電", "封測", "semiconductor", "chip")),
    ("AI", ("AI", "人工智慧", "輝達", "Nvidia", "伺服器", "算力")),
    ("金融", ("銀行", "金控", "保險", "證券", "金融", "bank", "Treasury")),
    ("航運", ("航運", "貨櫃", "長榮", "陽明", "萬海", "shipping")),
    ("電子零組件", ("電子零組件", "被動元件", "PCB", "載板")),
    ("光電", ("面板", "光電", "友達", "群創")),
    ("能源", ("油價", "原油", "能源", "天然氣", "oil", "energy")),
    ("生技醫療", ("生技", "醫療", "藥", "biotech", "pharma")),
    ("汽車", ("汽車", "電動車", "特斯拉", "Tesla", "EV")),
    ("營建", ("營建", "房市", "房地產", "建商")),
]
TYPES = [
    ("公司重大訊息", ("重大訊息", "8-K", "公告")),
    ("財報", ("財報", "營收", "earnings", "EPS", "獲利")),
    ("法說", ("法說", "展望", "guidance")),
    ("政策", ("央行", "聯準會", "Federal Reserve", "政策", "關稅", "tariff", "制裁")),
    ("總經數據", ("CPI", "GDP", "通膨", "失業", "出口", "inflation", "jobs")),
]
POSITIVE = ("利多", "大漲", "上漲", "創新高", "優於預期", "成長", "擴產",
            "接單", "買超", "surge", "rally", "beat", "record high")
NEGATIVE = ("利空", "大跌", "下跌", "下修", "衰退", "虧損", "賣超", "裁員",
            "違約", "plunge", "fall", "miss", "layoff", "downgrade")


@dataclass
class FilterReport:
    total_in: int = 0
    layers: list = field(default_factory=list)  # [{layer, kept, dropped:[{title,reason}]}]

    def record(self, layer: str, kept: int, dropped: list):
        self.layers.append({"layer": layer, "kept": kept, "dropped": dropped})

    def summary(self) -> str:
        parts = [f"進來 {self.total_in} 則"]
        for layer in self.layers:
            parts.append(f"{layer['layer']} 濾掉 {len(layer['dropped'])} 則"
                         f"（剩 {layer['kept']}）")
        return " → ".join(parts)


ROUTINE = ("法說會", "法人說明會", "股東會", "股東臨時會", "主管異動",
           "董事異動", "捐贈", "公司治理主管", "澄清媒體", "澄清報導",
           "取得存款理財", "存儲專戶", "代收價款", "繳款期間",
           "競業禁止", "財務主管", "會計主管", "受邀參加")
# 真正會動市場的措辭（標題出現才加權）
MARKET_MOVING = ("崩跌", "大跌", "大漲", "重挫", "暴跌", "熔斷", "升息",
                 "降息", "制裁", "關稅", "戰爭", "停火", "違約", "下市")
# owner 國際重點：川普/美國財政部長/美聯儲官員發言、戰爭、原物料——權重最高
SPEAKERS = [
    ("川普", ("川普", "特朗普", "Trump")),
    ("美國財政部長", ("財政部長", "貝森特", "Bessent", "Treasury Secretary")),
    ("美聯儲官員", ("鮑爾", "Powell", "聯準會主席", "美聯儲理事",
                    "聯準會理事", "Fed Chair", "Federal Reserve Chair",
                    "Goolsbee", "Waller", "Bowman", "Cook", "Jefferson",
                    "Fed's")),
    ("美國總統", ("美國總統",)),
]
WAR_WORDS = ("戰爭", "軍事衝突", "飛彈", "空襲", "入侵", "停火", "war",
             "missile", "airstrike", "invasion")
# owner 2026-12-14 定案：重大新聞市場影響優先，政治民調排後面。
# 民調/支持度類降權且不吃發言者加分；但重要人物「政策發言」
# （宣布/警告/威脅＋關稅/制裁/管制/利率等）維持高權重，不誤傷。
POLL_WORDS = ("民調", "支持度", "支持率", "滿意度", "民意調查", "選民",
              "approval rating", "approval numbers", "poll", "voters")
POLICY_WORDS = ("關稅", "制裁", "出口管制", "晶片管制", "行政命令",
                "降息", "升息", "利率", "tariff", "sanction",
                "export control", "executive order", "rate cut",
                "rate hike")
SPEECH_VERBS = ("宣布", "表示", "警告", "威脅", "下令", "簽署", "放話",
                "says", "warns", "threatens", "orders", "signs",
                "announces")
# 指數大漲大跌＝直接市場影響，權重拉到與重要發言同級
INDEX_WORDS = ("加權", "櫃買", "台股", "美股", "指數", "道瓊", "那斯達克",
               "Nasdaq", "S&P", "標普", "日經", "KOSPI", "韓股", "恆生",
               "Dow")
INDEX_MOVE_WORDS = ("大跌", "重挫", "崩跌", "暴跌", "跌逾", "大漲",
                    "飆漲", "漲逾", "創新高", "熔斷", "plunge", "surge",
                    "tumble", "rout")
COMMODITY_WORDS = ("原油", "油價", "黃金", "金價", "銅價", "天然氣",
                   "oil", "gold", "copper", "OPEC")


def speaker_of(item: NewsItem) -> str:
    for name, words in SPEAKERS:
        if any(w in item.title for w in words):
            return name
    return ""

def _has(text: str, word: str) -> bool:
    """英文詞用 word boundary（避免 war 誤中 Forward），中文用包含。"""
    if word.isascii() and word.isalpha():
        return re.search(rf"\b{re.escape(word)}\b", text, re.I) is not None
    return word in text


def is_poll_news(item: NewsItem) -> bool:
    return any(_has(item.title, w) for w in POLL_WORDS)


def is_policy_speech(item: NewsItem) -> bool:
    """重要人物政策發言：有發言者＋政策詞＋發言/行動動詞。"""
    return bool(speaker_of(item)
                and any(_has(item.title, w) for w in POLICY_WORDS)
                and any(_has(item.title, w) for w in SPEECH_VERBS))


def is_index_move(item: NewsItem) -> bool:
    return (any(_has(item.title, w) for w in INDEX_WORDS)
            and any(_has(item.title, w) for w in INDEX_MOVE_WORDS))


def intl_priority(item: NewsItem) -> int:
    """國際重點優先級：發言者/戰爭/原物料/美聯儲 > 一般國際 > 台股。

    owner 2026-12-14：政治民調排最後（-1）；指數大漲大跌拉到最高級，
    市場影響優先於政治聲量。"""
    if is_poll_news(item) and not is_policy_speech(item):
        return -1
    if (speaker_of(item) or is_index_move(item)
            or any(_has(item.title, w) for w in WAR_WORDS)):
        return 3
    if any(_has(item.title, w) for w in COMMODITY_WORDS):
        return 2
    if item.market in ("US", ""):
        return 1
    return 0


def importance_score(item: NewsItem) -> int:
    # 清洗後評分：標題權重高、摘要只算一半訊號；官方身分只給小加分，
    # 例行公告（法說/股東會/澄清/捐贈/人事）強降權，不灌重大新聞。
    score = 1 if item.authority >= 3 else 0
    for weight, words in IMPORTANCE:
        if any(w in item.title for w in words):
            score += weight
        elif any(w in item.summary for w in words):
            score += max(weight - 1, 0)
    if any(w in item.title for w in MARKET_MOVING):
        score += 3
    # owner：主要以國際為主——國際總經/地緣/美聯儲/美股優先，
    # 台股只留重大訊息與產業級事件（公司級公告降權）
    if item.market in ("US", ""):
        score += 2
    # 國際重點最高權重：重要發言者/戰爭/原物料
    # 民調類不吃發言者加分（川普民調不是川普政策發言）
    poll = is_poll_news(item) and not is_policy_speech(item)
    if speaker_of(item) and not poll:
        score += 4
    if poll:
        score -= 7  # 政治民調/支持度降權，排市場影響之後
    if is_index_move(item):
        score += 5  # 指數大漲大跌直接市場影響
    if any(w in item.title for w in WAR_WORDS) and "凍漲" not in item.title:
        score += 4  # 「戰爭後油價連凍」是國內例行調價，不是戰爭消息
    if any(w in item.title for w in COMMODITY_WORDS):
        score += 3
    if item.market == "TW" and "重大訊息" in item.title:
        score -= 1
    if any(w in item.title for w in ROUTINE):
        score -= 6
    if item.source == "金十快訊" and item.summary.startswith("重要快訊"):
        score += 3  # 金十標記的重要快訊加權（濾網門檻見 apply_filters）
    if item.source == "SEC EDGAR":
        score -= 4  # 只有公司名、無事件內容的例行申報，不進重大新聞
    if "enforcement action" in item.title:
        score -= 3  # Fed 例行執法公告非貨幣政策
    return score


def industry_cluster_counts(items: list) -> dict:
    """同產業新聞群集計數：多則同產業＝產業級事件，不是單一公司消息。"""
    counts: dict = {}
    for item in items:
        for name in _weighted_names(item, INDUSTRIES):
            counts[name] = counts.get(name, 0) + 1
    return counts


def market_rank_score(item: NewsItem, cluster_counts: dict | None = None) -> int:
    """重大新聞排序分（owner 2026-12-14 市場影響優先）：
    重要性 + 國際優先級×3 + 產業群集加分（同產業 ≥3 則起跳、上限 +5）。
    指數大跌與產業群集（如 9 則晶片管制/輝達）因此排在政治民調之前，
    政策發言靠發言者加分與最高優先級維持前段。"""
    score = importance_score(item) + 3 * intl_priority(item)
    if cluster_counts:
        # 「AI」標籤太寬（購物/生活科技也中），不給群集加分；
        # 半導體等實體產業群集才是產業級事件訊號
        best = max((cluster_counts.get(n, 0)
                    for n in _weighted_names(item, INDUSTRIES)
                    if n != "AI"), default=0)
        if best >= 3:
            score += min(best - 2, 5)
    return score


def rank_major_news(tagged: list) -> list:
    """tagged=[(item,tag)] 依市場影響排序（新到舊為同分 tie-break）。"""
    from .cleaning import parse_dt
    counts = industry_cluster_counts([p[0] for p in tagged])
    epoch = parse_dt("1970-01-01T00:00:00+00:00")
    return sorted(
        tagged,
        key=lambda p: (market_rank_score(p[0], counts),
                       parse_dt(p[0].published_at) or epoch),
        reverse=True)


def _weighted_names(item, table, limit=2):
    """標題命中優先；標題全無命中才看摘要（避免摘要表單字誤判產業）。"""
    by_title = [n for n, words in table if any(w in item.title for w in words)]
    if by_title:
        return by_title[:limit]
    return [n for n, words in table
            if any(w in item.summary for w in words)][:1]


def tag_item(item: NewsItem) -> dict:
    market = {"TW": "台股", "US": "美股"}.get(item.market, "全球")
    industries = _weighted_names(item, INDUSTRIES)
    types = _weighted_names(item, TYPES)
    if "澄清" in item.title:  # 澄清公告不是財報、也不是利多
        types = [t for t in types if t != "財報"]
    # 影響只看標題明確措辭，摘要表單文字不算
    pos = any(w in item.title for w in POSITIVE) and "澄清" not in item.title
    neg = any(w in item.title for w in NEGATIVE)
    impact = "利多" if pos and not neg else "利空" if neg and not pos else "中性待觀察"
    speaker = speaker_of(item)
    if speaker:
        market = "全球"  # 國際發言者不因來源是台媒就標台股
    tags = [market] + ([f"發言者：{speaker}"] if speaker else []) \
        + industries + types + [impact]
    if item.source == "金十快訊":
        level = "高" if importance_score(item) >= 8 else "中"
        tags.append(f"影響程度：{level}")
    highlight = _highlight(item)
    return {"tags": tags, "highlight": highlight}


def _highlight(item: NewsItem) -> str:
    """一句重點：取摘要首句（截 60 字），無摘要用標題。不改寫臆測。"""
    text = re.sub(r"\s+", " ", (item.summary or "")).strip()
    if re.match(r"^1\s*[.、:：]", text):
        # MOPS 表單式說明（1.事實發生日:…）不是重點，用標題主旨
        subject = item.title.split("重大訊息：")[-1].strip()
        return subject[:60]
    if text:
        first = re.split(r"[。！？\n]", text)[0].strip()
        if len(first) >= 6:
            return first[:60] + ("…" if len(first) > 60 else "")
    return item.title[:60]


def apply_filters(items: list, *, since: str, min_importance: int = 3,
                  min_authority: int = 1) -> tuple:
    """回傳 (通過濾網並附標籤的 [(item, tags_dict)], FilterReport)。"""
    from .cleaning import clean_items
    current, cleaning = clean_items(list(items))
    report = FilterReport(total_in=len(items))
    report.cleaning = cleaning

    def layer(name, keep_fn):
        nonlocal current
        kept, dropped = [], []
        for item in current:
            ok, reason = keep_fn(item)
            (kept if ok else dropped).append(
                item if ok else {"title": item.title, "reason": reason})
        current = kept
        report.record(name, len(kept), dropped)

    layer("credibility", lambda i: (i.authority >= min_authority,
          f"來源可信度不足 authority={i.authority}"))
    layer("timeliness", lambda i: (i.published_at >= since,
          f"過期 {i.published_at} < {since}"))
    def relevant(i):
        if i.source == "金十快訊":
            return True, ""  # 快訊由後面 flash_threshold 權重門檻把關
        text = i.title + " " + i.summary
        if any(w in text for w in BLOCK_TOPICS) and i.authority < 3:
            return False, "娛樂/體育/生活等與投資無關"
        if i.authority >= 3 or any(w in text for w in INVEST_HINTS):
            return True, ""
        return False, "無投資相關關鍵詞"
    layer("relevance", relevant)
    # owner：法說會那種不用，太雜了——例行公司訊息直接濾除不進簡報
    layer("routine", lambda i: (
        not any(w in i.title for w in ROUTINE),
        "法說/股東會/例行公告/人事異動（owner：不用太雜）"))
    layer("importance", lambda i: (importance_score(i) >= min_importance,
          f"重要性分數 {importance_score(i)} < {min_importance}"))
    # owner 定調：快訊當濾網——金十等快訊先去重標權重，只有高影響力
    # （權重達門檻）才進簡報顯示，其餘只進背景不顯示。門檻可調：
    # 環境變數 BRIEFING_FLASH_MIN_IMPORTANCE，預設 6（重要發言/戰爭
    # 地緣約 6 分起、原物料約 5-6 分、一般快訊約 2 分）。
    flash_min = int(os.environ.get("BRIEFING_FLASH_MIN_IMPORTANCE", "6"))
    layer("flash_threshold", lambda i: (
        i.source != "金十快訊" or importance_score(i) >= flash_min,
        f"快訊影響力 {importance_score(i)} < 門檻 {flash_min}，只進背景"))
    before = len(current)
    current = dedupe_news(current)
    merged = before - len(current)
    report.record("dedupe", len(current),
                  [{"title": "同事件合併", "reason": "去重"}] * merged)
    return [(item, tag_item(item)) for item in current], report


# ------------------------------------------------ 事件流分類層（owner 參考截圖模式）
STREAM_CATEGORIES = ["資訊科技", "地緣政治", "重要會議", "原物料", "重要發言"]
_CATEGORY_WORDS = [
    ("地緣政治", ("地緣", "戰爭", "衝突", "制裁", "關稅", "tariff", "軍事",
                  "飛彈", "烏克蘭", "中東", "台海", "war", "sanction")),
    ("重要會議", ("會議", "峰會", "央行會議", "FOMC", "法說會", "股東會",
                  "summit", "meeting")),
    ("原物料", ("原油", "油價", "黃金", "金價", "銅", "天然氣", "原物料",
                "oil", "gold", "commodity")),
    ("重要發言", ("表示", "指出", "警告", "發言", "演說", "鮑爾", "Powell",
                  "官員", "主席", "says", "warns")),
    ("資訊科技", ("AI", "OpenAI", "GPT", "半導體", "晶片", "科技", "軟體",
                  "雲端", "伺服器", "tech", "chip", "semiconductor",
                  "software")),
]
INSTRUMENT_WORDS = [
    ("TXF", ("台指", "加權指數", "台股")), ("TXO", ("選擇權",)),
    ("NQ", ("那斯達克", "Nasdaq", "NASDAQ")), ("ES", ("S&P", "標普")),
    ("N225", ("日經", "Nikkei")), ("US10Y", ("美債", "殖利率", "Treasury")),
    ("黃金", ("黃金", "金價", "gold")), ("原油", ("原油", "油價", "oil")),
    ("美元", ("美元", "DXY")), ("台幣", ("新台幣", "台幣")),
    ("比特幣", ("比特幣", "Bitcoin", "BTC")),
]
REASON_WORDS = [
    ("地緣政治衝突升級", ("戰爭", "衝突", "制裁", "軍事", "飛彈", "war")),
    ("美聯儲加息與融資風險", ("升息", "聯準會", "Federal Reserve", "利率", "融資")),
    ("AI產業監管與科技", ("AI", "監管", "半導體", "晶片", "科技")),
    ("通膨與總經數據", ("通膨", "CPI", "GDP", "失業", "inflation")),
    ("政策與關稅", ("關稅", "tariff", "政策")),
    ("公司財報與營運", ("財報", "營收", "earnings", "重大訊息")),
]
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:兆|億|萬|%|倍|個基點|基點|點|美元|元)")


def classify_stream(item: NewsItem) -> str:
    # 例行公告不進事件流（法說/股東會不是「重要會議」、捐贈不是「重要發言」）
    if any(w in item.title for w in ROUTINE):
        return ""
    if (speaker_of(item) and not is_poll_news(item)
            and not any(w in item.title for w in WAR_WORDS)):
        return "重要發言"
    best, best_score = "", 0
    for name, words in _CATEGORY_WORDS:
        score = sum(3 for w in words if _has(item.title, w))
        score += sum(1 for w in words if _has(item.summary, w))
        if name == "資訊科技" and item.source == "SEC EDGAR":
            score = 0  # 公司名含 AI 不代表資訊科技事件
        if score > best_score:
            best, best_score = name, score
    return best if best_score >= 3 else ""


def affected_instruments(items: list) -> list:
    found = []
    for name, words in INSTRUMENT_WORDS:
        if any(any(_has(i.title, w) for w in words) for i in items):
            found.append(name)
    return found


def reason_tags(items: list) -> list:
    found = []
    for name, words in REASON_WORDS:
        if any(any(w in (i.title + i.summary) for w in words) for i in items):
            found.append(name)
    return found


def _sane_number(tag: str) -> bool:
    m = re.match(r"^(\d+(?:\.\d+)?)(兆|億|萬|%|倍|個基點|基點|點|美元|元)$", tag)
    if not m:
        return False
    value, unit = float(m.group(1)), m.group(2)
    if re.match(r"^0\d", tag):        # 000元 這種截斷殘留
        return False
    if unit == "%" and not (0 < value <= 100):
        return False
    if unit == "元" and value < 100:   # 小額無意義
        return False
    if unit == "點":                   # 指數點數歧義大，不做標籤
        return False
    if unit in ("兆", "億", "萬") and value == 0:
        return False
    return True


def numeric_tags(items: list, limit: int = 8) -> list:
    seen = []
    for i in items:  # 只從標題抽，摘要表單數字多為噪音
        for m in _NUMBER_RE.findall(i.title):
            tag = m.replace(" ", "")
            if _sane_number(tag) and tag not in seen:
                seen.append(tag)
    return seen[:limit]


def severity(item: NewsItem) -> str:
    score = importance_score(item)
    return "high" if score >= 7 else "medium" if score >= 4 else "low"


def build_event_stream(tagged: list) -> list:
    """tagged=[(item,tag)] → 五分類事件流（新到舊、整合計數、數字標籤）。"""
    stream = []
    for category in STREAM_CATEGORIES:
        members = [p for p in tagged if classify_stream(p[0]) == category]
        from .cleaning import parse_dt
        members.sort(key=lambda p: parse_dt(p[0].published_at)
                     or parse_dt("1970-01-01T00:00:00+00:00"), reverse=True)
        if not members:
            continue
        stream.append({
            "category": category,
            "count": len(members),
            "latest": members[0][0].published_at,
            "numeric_tags": numeric_tags([m[0] for m in members]),
            "items": [{"title": m[0].title, "published_at": m[0].published_at,
                       "source": m[0].source, "url": m[0].url,
                       "tags": m[1]["tags"]} for m in members],
        })
    return stream


def event_summary(tagged: list, stream: list) -> dict:
    """事件摘要區：確定性彙整（計數/標籤），不臆測敘事。"""
    items = [p[0] for p in tagged]
    if not items:
        return {"text": "資料不足", "instruments": [], "severity": "low",
                "reasons": []}
    counts = industry_cluster_counts(items)
    top = max(items, key=lambda i: market_rank_score(i, counts))
    cats = "、".join(f"{s['category']} {s['count']} 則" for s in stream) or "未歸類"
    text = (f"今日整理 {len(items)} 則重要新聞（{cats}）。"
            f"最值得注意：{top.title}（{top.source}）")
    return {"text": text, "instruments": affected_instruments(items),
            "severity": severity(top), "reasons": reason_tags(items)}
