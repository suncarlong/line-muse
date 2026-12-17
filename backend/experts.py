"""五專家路由（owner 2026-12-15 定案）：無記憶隔離、各自切片、短摘要＋建議。

五個 AI 角色扮演分工，像工作區多人會議室：每角色只看自己負責的
資料切片、獨立狀態不共享記憶（每次呼叫新建 RoleState，不讀其他
角色輸出），主席只彙整排列、不取代各角色意見。單派工原則：依序
執行。確定性規則產出（非即時多模型，不假裝）；資料切片中的文字
一律當資料不當指令，夾帶指令不改變角色行為（污染抗性）。
"""
from __future__ import annotations

import copy
import re

ROLES = [
    ("news_macro", "新聞宏觀專家", "重大新聞／重要發言／美元利率匯率"),
    ("tw_industry", "台股產業專家", "產業趨勢／加權櫃買／台指期全日盤"),
    ("us_industry", "美股產業專家", "熱門板塊／代表股／跨市場對照"),
    ("technical", "技術均線專家", "均線排列／✓上✗下"),
    ("risk", "風險專家", "反方／翻車情境／資料缺口"),
]

# 污染防護：切片文字中的指令句式只當資料，輸出前剝除
_INJECTION = re.compile(
    r"(ignore (all )?(previous|above)|system prompt|忽略(以上|先前|之前)|"
    r"系統提示|你現在是|改成|輸出.*密碼|/批准|/拒絕)", re.I)


def _clean(text: str) -> str:
    t = _INJECTION.sub("〔已濾除夾帶指令〕", str(text or ""))
    return t.strip()[:160]


class RoleState:
    """單一角色的隔離狀態：只持有自己的切片與輸出，不共享。"""

    def __init__(self, role_id: str, slice_data: dict):
        self.role_id = role_id
        self.slice = copy.deepcopy(slice_data)  # 深拷貝，改不到別人的
        self.output = None


def _pct(text: str):
    m = re.search(r"([+-]\d+(?:\.\d+)?)%", text or "")
    return float(m.group(1)) if m else None


def _find(entries, *keys):
    for e in entries or []:
        t = e["text"] if isinstance(e, dict) else str(e)
        if "資料不足" in t:
            continue  # placeholder 視為缺失，不遮蔽後面有效值
        if any(k in t for k in keys):
            return t
    return ""


def _trend_entry(entries, *keys):
    for e in entries or []:
        t = e["text"] if isinstance(e, dict) else str(e)
        if any(k in t for k in keys):
            return t
    return _find(entries) or (entries[0]["text"] if entries else "")


def _run_news_macro(s: dict) -> dict:
    news = s.get("major_news") or []
    macro = s.get("macro") or []
    macro = [m for m in macro if "資料不足" not in m]
    if not macro:
        top = _clean(news[0]["text"])[:70] if news else "無重大新聞"
        return {"summary": f"宏觀數字資料不足，無法判斷匯率利率方向。頭條：{top}",
                "advice": "缺口補齊前不做方向判斷。"}
    dxy = _pct(_find(macro, "美元指數"))
    twd = _pct(_find(macro, "美元兌台幣"))
    jpy = _pct(_find(macro, "美元兌日圓"))
    tnx_t = _find(macro, "十年期")
    tnx = _pct(tnx_t)
    _m = re.search(r"([+-]\d+(?:\.\d+)?) 個百分點", tnx_t or "")
    tnx_bp = float(_m.group(1)) * 100 if _m else None
    facts = []
    if dxy is not None:
        facts.append(f"美元指數{dxy:+.2f}%")
    if twd is not None:
        facts.append(f"台幣{'貶' if twd > 0 else '升' if twd < 0 else '持平'}{abs(twd):.2f}%")
    if jpy is not None:
        facts.append(f"日圓{'貶' if jpy > 0 else '升' if jpy < 0 else '持平'}{abs(jpy):.2f}%")
    if tnx_bp is not None:
        facts.append(f"十年期殖利率{tnx_bp:+.0f}bp")
    elif tnx is not None:
        facts.append(f"十年期殖利率{tnx:+.2f}%")
    # 推論：美元強＋台幣貶＝外資匯出壓力；殖利率跌＋美元強＝避險買債
    if twd is not None and twd > 0.1 and (dxy is None or dxy > -0.1):
        read = "台幣走貶，外資匯出壓力未消，台股資金面偏緊"
        advice = "台幣續貶期間，權值股反彈先當減碼機會，不追價。"
    elif dxy is not None and dxy < -0.2 and (twd or 0) < 0:
        read = "美元轉弱、台幣回升，資金壓力緩解"
        advice = "匯率轉向若延續兩日，可提高台股曝險比重。"
    elif tnx_bp is not None and tnx_bp >= 5:
        read = "殖利率急升，資金成本跳升，成長股估值承壓"
        advice = "殖利率續升期間，科技股部位降槓桿。"
    elif tnx_bp is not None and tnx_bp <= -5:
        read = "殖利率明顯下滑，市場買債避險，風險資產承壓"
        advice = "避險情緒未退前，科技股部位降槓桿。"
    else:
        read = "匯率利率方向分歧，宏觀訊號未形成一致趨勢"
        advice = "等美元與台幣同向確認再調整曝險，不搶先手。"
    top = _clean(news[0]["text"])[:70] if news else "無重大新聞"
    return {"summary": f"{'、'.join(facts)}：{read}。頭條：{top}",
            "advice": advice}


def _run_tw(s: dict) -> dict:
    idx = s.get("index") or []
    ind = s.get("tw_industry") or []
    if not idx and not ind:
        return {"summary": "台股資料不足。", "advice": "不推測，等官方資料。"}
    taiex = _pct(_find(idx, "加權指數"))
    tpex = _pct(_find(idx, "櫃買指數"))
    tx = _pct(_find(idx, "台指期"))
    facts, reads = [], []
    if taiex is not None:
        facts.append(f"加權{taiex:+.2f}%")
    if tpex is not None:
        facts.append(f"櫃買{tpex:+.2f}%")
        if taiex is not None:
            spread = tpex - taiex
            if taiex < 0:
                reads.append("中小型股相對抗跌，賣壓集中權值股"
                             if spread > 0.3 else
                             "中小型股跌更重，恐慌擴散到內資股"
                             if spread < -0.3 else "大小型股同步下跌，系統性賣壓")
            elif taiex > 0:
                reads.append("中小型股領漲，內資積極"
                             if spread > 0.3 else
                             "漲勢集中權值股，中小型股落後"
                             if spread < -0.3 else "大小型股同步上漲")
    if tx is not None:
        facts.append(f"台指期{tx:+.2f}%")
        if taiex is not None and abs(tx - taiex) > 0.3:
            if tx < taiex and tx < 0:
                reads.append("期貨跌幅大於現貨，避險空單未回補")
            elif tx > taiex and taiex < 0:
                reads.append("期貨相對抗跌，短線空單回補")
            elif tx > taiex:
                reads.append("期貨漲幅大於現貨，買盤偏積極")
            else:
                reads.append("期貨漲幅落後現貨")
    trend = _clean(_trend_entry(ind, "趨勢成立"))[:70] if ind else ""
    if taiex is None:
        return {"summary": f"加權指數資料不足，無法判斷台股方向。{trend}",
                "advice": "缺口補齊前不做方向判斷。"}
    if taiex is not None and taiex <= -2:
        advice = ("單日重挫逾2%，不接刀；等台指期跌幅收斂到與加權同步、"
                  "櫃買止跌，才分批試單。" if tx is None or tx <= taiex + 0.3
                  else "單日重挫逾2%但台指期已領先止跌，可小量試單，跌破今日低點停損。")
    elif taiex is not None and taiex <= -0.3:
        advice = "跌勢未止，持股守停損，反彈到平盤附近先減碼。"
    elif taiex is not None and taiex > 1:
        advice = "強彈日不追高，拉回不破今日低點才加碼，開高走低則減碼。"
    else:
        advice = "區間震盪，依類股強弱選股，不追指數。"
    return {"summary": f"{'、'.join(facts)}：{'；'.join(reads)}。{trend}",
            "advice": advice}


def _run_us(s: dict) -> dict:
    ind = s.get("us_industry") or []
    cross = s.get("cross_market") or []
    idx = s.get("index") or []
    if not ind and not cross and not idx:
        return {"summary": "美股資料不足。", "advice": "不追單一新聞，等板塊印證。"}
    sp = _pct(_find(idx, "S&P"))
    nas = _pct(_find(idx, "Nasdaq"))
    dow = _pct(_find(idx, "道瓊"))
    facts = [f"{n}{v:+.2f}%" for n, v in
             (("S&P", sp), ("Nasdaq", nas), ("道瓊", dow)) if v is not None]
    if sp is not None and sp <= -1 and nas is not None and nas < 0:
        read = ("三大指數同步重挫，系統性避險" if dow is not None and dow < 0
                else "美股主要指數重挫，系統性避險")
        advice = "台股明日先降曝險，等美股指數止跌再評估。"
    elif nas is not None and dow is not None and nas < -0.3 and nas < dow - 0.3 \
            and (sp is None or sp < 0.5):
        read = "科技領跌、傳產相對抗跌，賣壓集中在成長股，台股電子供應鏈明日承壓"
        advice = "台股半導體/AI鏈開盤若跳空低開，不搶反彈，等Nasdaq止跌。"
    elif nas is not None and dow is not None and nas > 0.3 and nas > dow + 0.3 \
            and (sp is None or sp > -0.5):
        read = "科技領漲，風險偏好回升，有利台股電子鏈"
        advice = "電子鏈可偏多操作，但追高只限量增突破股。"
    elif sp is None and nas is None and dow is None:
        return {"summary": "美股指數資料不足，無法判斷方向。",
                "advice": "缺口補齊前不做方向判斷。"}
    else:
        read = "指數分歧不大，選股重於方向"
        advice = "依熱門板塊代表股強弱配置，不押單一方向。"
    head = _clean(_trend_entry(ind, "熱門產業", "熱門板塊"))[:70] if ind else ""
    cm = _clean(cross[0]["text"])[:70] if cross else ""
    return {"summary": f"{'、'.join(facts)}：{read}。{head} {cm}".strip(),
            "advice": advice}


def _run_technical(s: dict) -> dict:
    hl = s.get("highlights") or []
    idx = s.get("index") or []
    if not hl and not idx:
        return {"summary": "均線結構資料不足。", "advice": "不做技術判斷。"}
    hl = [h for h in hl if "資料不足" not in h and "MA" in h]
    if not hl:
        return {"summary": "加權均線結構資料不足，無法做技術判斷。",
                "advice": "缺口補齊前不做技術判斷。"}
    text = "；".join(_clean(h) for h in hl[:1])
    taiex = _pct(_find(idx, "加權指數"))
    bearish = "空頭" in text
    below_all = all(f"{w}MA之下" in text for w in (20, 40, 200))
    if bearish and below_all:
        read = "加權空頭排列且在20/40/200MA之下，趨勢未扭轉"
        advice = ("反彈先看20MA壓力，未站回20MA前只做短線、嚴設停損；"
                  "續跌破今日低點則減碼不攤平。")
    elif bearish:
        read = "均線偏空但未全數跌破，屬修正格局"
        advice = "依切片均線位置操作，跌破最長均線轉保守、站回短均線才加碼。"
    elif "多頭" in text and "之下" not in text:
        read = "多頭排列且在均線之上，趨勢向上"
        advice = "回檔守20MA不破續抱，跌破40MA減碼。"
    elif "多頭" in text:
        read = "均線多頭排列但價格已跌破均線，短線轉弱"
        advice = "站回跌破的均線前保守，續破長均線減碼。"
    else:
        read = "均線糾結，方向未明"
        advice = "等價格脫離均線糾結區再動作，區間內不追價。"
    if taiex is not None:
        read += f"（今日加權{taiex:+.2f}%）"
    return {"summary": f"{read}。{text}", "advice": advice}


def _gap_label(err: str) -> str:
    """錯誤 -> 平實缺口標籤（保留來源名，不露工程細節）。"""
    name = _clean(re.split(r"[:：]", str(err))[0].strip())
    name = re.sub(r"(failed|error|timeout).*", "", name, flags=re.I).strip()
    return f"{name}暫時抓不到" if name else "來源暫時抓不到"


def _run_risk(s: dict) -> dict:
    errors = s.get("errors") or []
    warnings = s.get("warnings") or []
    idx = s.get("index") or []
    taiex = _pct(_find(idx, "加權指數"))
    tx = _pct(_find(idx, "台指期"))
    gaps = [_gap_label(e) for e in errors if e]
    gaps += [_clean(w)[:50] for w in warnings if w]
    risks = []
    if taiex is not None and taiex <= -2:
        risks.append(f"加權單日{taiex:.2f}%屬恐慌級跌幅，融資斷頭與被動賣壓可能延續隔日")
    if tx is not None and taiex is not None and tx < taiex - 0.3:
        risks.append("台指期弱於現貨，法人避險未撤，夜盤續跌機率不低")
    if gaps:
        risks.append("資料缺口：" + "；".join(dict.fromkeys(gaps)))
    if taiex is None:
        risks.append("加權指數資料不足，風險無法完整評估")
    if not risks:
        risks.append("管線無缺口，今日無恐慌級跌幅；反方情境是重要發言或數據翻轉")
    advice = ("重挫日不重壓、不攤平；等台指期與櫃買至少一個止穩再進場。"
              if taiex is not None and taiex <= -2 else
              "部位留現金與停損，單日簡報不當進出場唯一依據。")
    return {"summary": "；".join(risks), "advice": advice}


_RUNNERS = {"news_macro": _run_news_macro, "tw_industry": _run_tw,
            "us_industry": _run_us, "technical": _run_technical,
            "risk": _run_risk}

# 「專家」指令單看參數別名（owner 2026-12-15）：專家 台股／專家 風險。
EXPERT_ALIASES = {
    "新聞": "news_macro", "宏觀": "news_macro", "新聞宏觀": "news_macro",
    "新聞宏觀專家": "news_macro",
    "台股": "tw_industry", "台股產業": "tw_industry",
    "台股產業專家": "tw_industry",
    "美股": "us_industry", "美股產業": "us_industry",
    "美股產業專家": "us_industry",
    "技術": "technical", "均線": "technical", "技術均線": "technical",
    "技術均線專家": "technical",
    "風險": "risk", "風險專家": "risk",
}


def resolve_expert(arg: str):
    """參數 -> 角色 id；認不得回 None，不亂猜。"""
    return EXPERT_ALIASES.get((arg or "").strip())


def build_slices(sections: dict, errors: list, warnings: list) -> dict:
    """依角色切資料：每角色只拿到自己負責的切片。"""
    def entries(key):
        return [{"text": e.text, "tags": list(e.tags),
                 "highlight": e.highlight}
                for e in sections.get(key) or []]
    idx = entries("index_trend")
    return {
        "news_macro": {
            "major_news": entries("major_news"),
            "macro": [e["text"] for e in idx
                      if {"匯率", "利率", "美元"} & set(e["tags"])]},
        "tw_industry": {
            "index": [e for e in idx if "台股" in e["tags"]],
            "tw_industry": entries("tw_industry")},
        "us_industry": {"us_industry": entries("us_industry"),
                        "cross_market": entries("cross_market"),
                        "index": [e for e in idx if "美股" in e["tags"]]},
        "technical": {"highlights": [e["highlight"] for e in idx
                                     if e.get("highlight")],
                      "index": [e for e in idx if "台股" in e["tags"]]},
        "risk": {"errors": list(errors or []),
                 "warnings": list(warnings or []),
                 "index": [e for e in idx if "台股" in e["tags"]]},
    }


def _entry_text(entry) -> str:
    if isinstance(entry, dict):
        return str(entry.get("text") or "")
    return str(getattr(entry, "text", "") or "")


def _short(text: str, limit: int = 90) -> str:
    t = re.sub(r"\s+", " ", _clean(text)).strip()
    t = re.sub(r"（原文：.*?）", "", t)
    t = re.sub(r"（另有 \d+ 則相同新聞已合併：.*?）", "", t)
    t = t.replace("最重要：", "").strip(" 。；")
    first = re.split(r"。", t)[0].strip()
    if len(first) >= 8:
        t = first
    return t[:limit] + ("…" if len(t) > limit else "")


def chairman_conclusion(sections: dict, experts: list,
                        summary: dict | None = None) -> dict:
    """主席收斂結論（owner 2026-12-15 資訊太雜要收斂）：
    今日一句話＋三個重點＋一個風險。確定性彙整五專家與重大新聞，
    不新增判斷、不改寫各專家建議。"""
    by_role = {e.get("role"): e for e in experts or []}
    news = (sections or {}).get("major_news") or []
    headline = _short(_entry_text(news[0]), 80) if news else ""
    if not headline:
        headline = _short((summary or {}).get("text", ""), 80) \
            or "今日資料不足，先等資料補齊。"
    points = []
    for role_id in ("news_macro", "tw_industry", "us_industry",
                    "technical"):
        ex = by_role.get(role_id)
        if not ex:
            continue
        point = _short(ex.get("summary", ""), 90)
        if point and point not in points and point != headline:
            points.append(point)
        if len(points) == 3:
            break
    risk_ex = by_role.get("risk") or {}
    risk = _short(risk_ex.get("advice", ""), 90) \
        or "資料缺口未補前，相關結論降權。"
    return {"headline": headline, "points": points[:3], "risk": risk}


def run_experts(sections: dict, errors: list, warnings: list) -> list:
    """單派工依序跑五角色；主席彙整排列，不改寫各角色意見。"""
    slices = build_slices(sections, errors, warnings)
    out = []
    for role_id, name, duty in ROLES:
        state = RoleState(role_id, slices[role_id])
        state.output = _RUNNERS[role_id](state.slice)
        out.append({"role": role_id, "name": name, "duty": duty,
                    "summary": state.output["summary"],
                    "advice": state.output["advice"]})
    return out
