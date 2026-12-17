"""Pluggable routing layer.

owner will supply his own MCP routing-mode spec later. To make that a
drop-in change, routing is isolated behind one interface:

    class Router(Protocol):
    
    def route(self, message: RouteInput) -> RouteDecision: ...

The queue, state machine and MCP tools only consume RouteDecision;
they never know how it was produced. Swapping in owner's mode means:
  1. write a new class implementing route() (or edit routing.json), and
  2. pass it to Store(db, config, router=YourRouter(...)).
Nothing else changes.

Default implementation: RuleRouter, driven by routing.json
(commands / keywords -> roles, confidence thresholds).
Fail-closed: low confidence or conflicting roles route to the
chairman for adjudication instead of guessing; no investment intent
at all means context-only (stored for context, no feedback task).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


@dataclass
class RouteInput:
    text: str
    group_id: str
    user_id: str
    mentioned: bool = False
    context_summary: str = ""
    recent_texts: list = field(default_factory=list)


@dataclass
class RouteDecision:
    intent: str                 # e.g. "research", "risk", "none", "ambiguous"
    roles: list                 # roles to engage; [] = context-only, no task
    confidence: float           # 0.0 - 1.0
    reason: str                 # human-readable audit trail (route_reason)
    matched_rules: list = field(default_factory=list)
    needs_approval: bool = True  # 簡報類需 擁有者批准；查詢類可直接回
    reply_text: str = ""         # 固定回覆（/幫助、未知指令），不經角色生成

    @property
    def creates_task(self) -> bool:
        return bool(self.roles)


class Router(Protocol):

    def _stock_by_name(self, query: str):
        """中文名反查：唯一命中回 stock_query；多筆回候選不猜。"""
        from .stock_names import find_by_name
        hits = find_by_name(query)
        if len(hits) == 1:
            code = hits[0][0]
            return RouteDecision(
                intent=f"stock_query:{code}", roles=["technical"],
                confidence=0.95,
                reason=f"stock name {query} -> {code} 日K均線查詢",
                matched_rules=[f"stock_name:{query}:{code}"],
                needs_approval=False)
        if len(hits) > 1:
            return RouteDecision(
                intent="stock_candidates", roles=["technical"],
                confidence=0.9,
                reason=f"stock name {query} -> {len(hits)} candidates",
                matched_rules=[f"stock_name:{query}:candidates"],
                needs_approval=False)
        return None

    def route(self, message: RouteInput) -> RouteDecision:
        ...


DEFAULT_ROUTING = {
    "confidence_threshold": 0.5,
    "chairman_on_low_confidence": True,
    "mention_boost": 0.3,
    # 群組指令集（owner 2026-12-12）：簡報類 needs_approval=True，
    # 查詢類（/查 /指數 /幫助）可直接回。未知指令回幫助清單不亂猜。
    "commands": {
        "/簡報": {"intent": "daily_briefing", "needs_approval": True,
                  "roles": ["news_editor", "fundamental", "technical", "macro"],
                  "usage": "/簡報", "desc": "今日簡報（重點新聞、產業與指數趨勢）"},
        "/新聞": {"intent": "news_digest", "needs_approval": False,
                  "roles": ["news_editor"],
                  "usage": "/新聞", "desc": "重要新聞整理（國際優先，相同新聞已合併）"},
        "/查": {"intent": "stock_query", "needs_approval": False,
                "roles": ["technical"], "arg": "stock_code",
                "usage": "/查 <股號或代號>", "desc": "台股看60分/日K均線；美股代號（如 AAPL）看1小時/4小時/日K"},
        "/台股": {"intent": "tw_trend", "needs_approval": False,
                  "roles": ["fundamental", "technical"],
                  "usage": "/台股", "desc": "台股產業趨勢（只列明確成立的趨勢）"},
        "/美股": {"intent": "us_trend", "needs_approval": False,
                  "roles": ["macro", "fundamental"],
                  "usage": "/美股", "desc": "美股熱門產業與代表股"},
        "/對照": {"intent": "cross_market", "needs_approval": False,
                  "roles": ["macro", "technical"],
                  "usage": "/對照", "desc": "跨市場產業對照（台美日韓）"},
        "/指數": {"intent": "index_trend", "needs_approval": False,
                  "roles": ["technical"],
                  "usage": "/指數", "desc": "指數趨勢（加權、櫃買、美股、美元與匯率）"},
        "/專家": {"intent": "experts_view", "needs_approval": False,
                  "roles": ["news_editor", "fundamental", "macro",
                            "technical", "risk"],
                  "arg": "expert_role",
                  "usage": "/專家",
                  "desc": "五專家觀點（可打「專家 台股」「專家 風險」單看一個）"},
        "/摘要": {"intent": "group_summary", "needs_approval": True,
                  "roles": ["news_editor", "chairman"],
                  "usage": "/摘要", "desc": "群組討論發言整理"},
        "/風險": {"intent": "risk_review", "needs_approval": True,
                  "roles": ["risk", "devils_advocate"],
                  "usage": "/風險", "desc": "風險提醒與指數結構"},
        "/幫助": {"intent": "command_help", "needs_approval": False,
                  "roles": ["chairman"],
                  "usage": "/幫助", "desc": "指令清單"},
        "/批准": {"intent": "approve_pending", "needs_approval": False,
                  "roles": ["chairman"],
                  "usage": "/批准", "desc": "批准待發簡報並發到群組"},
        "/拒絕": {"intent": "reject_pending", "needs_approval": False,
                  "roles": ["chairman"],
                  "usage": "/拒絕", "desc": "拒絕待發簡報"},
    },
    # 每日簡報觸發（owner 2026-12-12）：新聞整理官先去重整理，再依序
    # 補台股產業（fundamental）/指數趨勢（technical）/美股產業（macro），
    # 主席彙整成四區塊模板、經 擁有者批准才發送。
    "briefing_triggers": ["簡報", "今日新聞", "整理今天", "今日重大新聞",
                          "每日簡報"],
    "briefing_roles": ["news_editor", "fundamental", "technical", "macro"],
    "keyword_rules": [
        {"role": "macro", "weight": 0.6,
         "keywords": ["利率", "通膨", "央行", "Fed", "匯率", "景氣", "GDP", "升息", "降息"]},
        {"role": "fundamental", "weight": 0.6,
         "keywords": ["財報", "營收", "EPS", "毛利", "法說", "本益比", "股利", "10-K", "10-Q"]},
        {"role": "technical", "weight": 0.6,
         "keywords": ["均線", "支撐", "壓力", "量價", "籌碼", "法人", "融資", "K線", "突破"]},
        {"role": "risk", "weight": 0.6,
         "keywords": ["風險", "停損", "回檔", "波動", "曝險", "最壞", "虧損"]},
        {"role": "news_editor", "weight": 0.6,
         "keywords": ["新聞", "快訊", "重大消息", "頭條"]},
        {"role": "devils_advocate", "weight": 0.6,
         "keywords": ["反方", "唱反調", "漏洞", "太樂觀", "共識錯"]},
    ],
    # Weak signals: investment-ish but not enough to pick a role.
    "weak_keywords": ["股票", "台股", "美股", "買", "賣", "投資", "股價"],
    "weak_weight": 0.25,
}


def load_routing_config(path: str | Path | None = None) -> dict:
    if path is None:
        return json.loads(json.dumps(DEFAULT_ROUTING))
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    merged = json.loads(json.dumps(DEFAULT_ROUTING))
    merged.update(data)
    return merged


def help_text(commands: dict | None = None) -> str:
    cmds = commands or DEFAULT_ROUTING["commands"]
    lines = ["■ 胖橘小幫手指令集", "",
             "直接打指令就好，不用斜線（加斜線也可以）。", ""]
    for spec in cmds.values():
        usage = spec["usage"]
        bare = usage[1:] if usage.startswith("/") else usage
        lines.append(f"・{bare}（或 {usage}）　{spec['desc']}")
    lines.extend(["", "也可以直接說「今日新聞」，或打股號（例 2330）、"
                      "中文名稱（例 台積電、輝達）、美股代號大小寫皆可（例 aapl）。",
                  "批准與拒絕請保留斜線：/批准、/拒絕。"])
    return "\n".join(lines)


class RuleRouter:
    """Rule-based default router. Replaceable via the Router protocol."""

    def __init__(self, config: dict | None = None):
        self.cfg = config or load_routing_config()


    def _stock_by_name(self, query: str):
        """中文名反查：唯一命中回 stock_query；多筆回候選不猜。"""
        from .stock_names import find_by_name
        hits = find_by_name(query)
        if len(hits) == 1:
            code = hits[0][0]
            return RouteDecision(
                intent=f"stock_query:{code}", roles=["technical"],
                confidence=0.95,
                reason=f"stock name {query} -> {code} 日K均線查詢",
                matched_rules=[f"stock_name:{query}:{code}"],
                needs_approval=False)
        if len(hits) > 1:
            return RouteDecision(
                intent="stock_candidates", roles=["technical"],
                confidence=0.9,
                reason=f"stock name {query} -> {len(hits)} candidates",
                matched_rules=[f"stock_name:{query}:candidates"],
                needs_approval=False)
        return None

    def _name_decision(self, query: str, fuzzy: bool = True):
        """台股+美股中文名反查（模糊比對，owner 2026-12-13）。
        完全相同優先（台股優先，如台積電查 2330；台積電 ADR 查 TSM）；
        模糊唯一命中直接查，多筆回候選不猜。
        fuzzy=False（裸打股名，owner 2026-12-16）：完全相同，或簡稱
        唯一前綴對應（訊達→訊達電腦、國泰→國泰金）才直接查；
        多筆對應（永豐）與通用詞（電腦）不觸發，閒聊不誤觸。"""
        from .stock_names import find_by_name, find_by_prefix
        from .us_stocks import US_NAME_ALIASES, find_us_by_name
        tw = find_by_name(query)
        us = find_us_by_name(query)
        tw_exact = [h for h in tw if h[1] == query]
        us_exact = [h for h in us if h[1] == query
                    or query.lower() == h[2].lower()
                    or query in US_NAME_ALIASES
                    or query.replace(" ", "").lower() in US_NAME_ALIASES]
        if tw_exact and len(tw_exact) == 1:
            return self._stock_by_name(query)
        if us_exact:
            # GOOGL/GOOG 同名取主要股別 GOOGL
            tickers = [h[0] for h in us_exact]
            ticker = "GOOGL" if "GOOGL" in tickers else tickers[0]
            if len(set(tickers)) == 1 or ticker == "GOOGL":
                return RouteDecision(
                    intent=f"us_stock_query:{ticker}", roles=["technical"],
                    confidence=0.95,
                    reason=f"us stock name {query} -> {ticker} 三週期查詢",
                    matched_rules=[f"us_stock_name:{query}:{ticker}"],
                    needs_approval=False)
        if not fuzzy:
            # 裸打簡稱：唯一前綴對應才查（台股優先，如台積→2330
            # 而非 ADR；要查 ADR 打「台積電 ADR」）。多筆不猜、
            # 不回候選，避免閒聊單詞被當查股。
            prefix = find_by_prefix(query)
            if len(prefix) == 1:
                code, name = prefix[0]
                return RouteDecision(
                    intent=f"stock_query:{code}", roles=["technical"],
                    confidence=0.95,
                    reason=f"stock short name {query} -> {code} {name} "
                           f"唯一前綴對應，日K均線查詢",
                    matched_rules=[f"stock_name:{query}:{code}"],
                    needs_approval=False)
            if not prefix and len(query) >= 2:
                us_prefix = [h for h in us
                             if h[1].startswith(query) and h[1] != query]
                if len(us_prefix) == 1:
                    ticker = us_prefix[0][0]
                    return RouteDecision(
                        intent=f"us_stock_query:{ticker}",
                        roles=["technical"], confidence=0.9,
                        reason=f"us stock short name {query} -> {ticker} "
                               f"唯一前綴對應，三週期查詢",
                        matched_rules=[f"us_stock_name:{query}:{ticker}"],
                        needs_approval=False)
            return None
        if len(tw) == 1 and not us:
            return self._stock_by_name(query)
        if len(us) == 1 and not tw:
            ticker = us[0][0]
            return RouteDecision(
                intent=f"us_stock_query:{ticker}", roles=["technical"],
                confidence=0.9,
                reason=f"us stock fuzzy name {query} -> {ticker}",
                matched_rules=[f"us_stock_name:{query}:{ticker}"],
                needs_approval=False)
        if tw or us:
            return RouteDecision(
                intent="stock_candidates", roles=["technical"],
                confidence=0.9,
                reason=f"stock name {query} -> candidates",
                matched_rules=[f"stock_name:{query}:candidates"],
                needs_approval=False)
        return None

    # 無斜線指令（owner 2026-12-13）：單獨打指令詞、或指令詞開頭
    # 後接空白/語助詞才觸發；句子中間提到不觸發，避免閒聊誤觸。
    # 批准/拒絕不開放無斜線，維持 /批准、/拒絕 明確格式防誤觸。
    _BARE_SUFFIXES = {"", "一下", "一下謝謝", "一下看看", "看看", "呢",
                      "嗎", "嘛", "啦", "喔", "哦", "請", "謝謝", "給我",
                      "來", "一下給我"}
    _BARE_ALIASES = {"映射": "/對照"}  # 舊指令相容

    @classmethod
    def _is_command_form(cls, text: str, word: str) -> bool:
        """text 是否為 word 單獨出現或 word 開頭的指令形式。"""
        cleaned = text.rstrip("。！？!?~～ ")
        if cleaned == word:
            return True
        if not cleaned.startswith(word):
            return False
        rest = cleaned[len(word):]
        return (rest in cls._BARE_SUFFIXES
                or rest.startswith(("整理", "的重點", "重點"))
                or rest[:1].isspace() or rest[:1] in "：:，,")

    def _command_decision(self, token: str, arg: str, commands: dict):
        spec = commands.get(token)
        if spec is None:
            return RouteDecision(
                intent="command_help", roles=["chairman"], confidence=0.95,
                reason=f"unknown command {token} -> help list",
                matched_rules=[f"command:unknown:{token}"],
                needs_approval=False, reply_text=help_text(commands))
        if spec.get("arg") == "expert_role":
            # 專家（五位全看）／專家 台股／專家 風險（單看一位）；
            # 認不得的參數回用法，不亂猜。
            from .experts import resolve_expert
            arg = (arg or "").strip()
            if arg in ("", "一下", "一下看看", "看看"):
                return RouteDecision(
                    intent="experts_view", roles=list(spec["roles"]),
                    confidence=0.95,
                    reason=f"command {token} -> 五專家觀點",
                    matched_rules=[f"command:{token}"],
                    needs_approval=spec["needs_approval"])
            role_id = resolve_expert(arg)
            if role_id is None:
                return RouteDecision(
                    intent="command_help", roles=["chairman"],
                    confidence=0.95,
                    reason=f"{token} unknown expert {arg} -> usage help",
                    matched_rules=[f"command:{token}:unknown_expert"],
                    needs_approval=False,
                    reply_text=("用法：專家（五位全看），或單看一位："
                                "專家 新聞宏觀／專家 台股／專家 美股／"
                                "專家 技術均線／專家 風險\n\n"
                                + help_text(commands)))
            store_role = {"news_macro": "news_editor",
                          "tw_industry": "fundamental",
                          "us_industry": "macro",
                          "technical": "technical",
                          "risk": "risk"}[role_id]
            return RouteDecision(
                intent=f"experts_view:{role_id}", roles=[store_role],
                confidence=0.95,
                reason=f"command {token} {arg} -> {role_id} 單看",
                matched_rules=[f"command:{token}", f"expert:{role_id}"],
                needs_approval=spec["needs_approval"])
        if spec.get("arg") == "stock_code":
            from .stocks import extract_stock_code
            code = extract_stock_code(arg)
            if not code and arg:
                from .us_stocks import extract_us_ticker
                ticker = extract_us_ticker("/查 " + arg)
                if ticker:
                    return RouteDecision(
                        intent=f"us_stock_query:{ticker}",
                        roles=list(spec["roles"]), confidence=0.95,
                        reason=f"command {token} {ticker} -> 美股三週期查詢",
                        matched_rules=[f"command:{token}",
                                       f"us_stock:{ticker}"],
                        needs_approval=spec["needs_approval"])
                by_name = self._name_decision(arg)
                if by_name:
                    return by_name
            if not code:
                return RouteDecision(
                    intent="command_help", roles=["chairman"],
                    confidence=0.95,
                    reason=f"{token} missing stock code -> usage help",
                    matched_rules=[f"command:{token}:missing_arg"],
                    needs_approval=False,
                    reply_text=("用法：查 <股號或代號>"
                                "（例 查 2330、查台積電、查 AAPL）\n\n"
                                + help_text(commands)))
            return RouteDecision(
                intent=f"stock_query:{code}", roles=list(spec["roles"]),
                confidence=0.95,
                reason=f"command {token} {code} -> technical 日K均線查詢",
                matched_rules=[f"command:{token}", f"stock:{code}"],
                needs_approval=spec["needs_approval"])
        return RouteDecision(
            intent=spec["intent"], roles=list(spec["roles"]),
            confidence=0.95,
            reason=f"command {token} -> {spec['roles']}",
            matched_rules=[f"command:{token}"],
            needs_approval=spec["needs_approval"],
            reply_text=(help_text(commands)
                        if spec["intent"] == "command_help" else ""))

    def _bare_command(self, text: str, commands: dict):
        """無斜線指令解析；非指令形式回 None 交給後續路由。"""
        # 查 <股號/名稱/代號>、查2330、查台積電、查一下 AAPL
        if text == "查" or text.startswith("查"):
            arg = text[1:].strip()
            if arg.startswith("一下"):
                arg = arg[2:].strip()
            if not arg:
                return self._command_decision("/查", "", commands)
            # 只在參數確實是股號/代號/公司名時觸發，
            # 「查天氣」「查證一下」等閒聊不誤觸。
            from .stocks import extract_stock_code
            from .us_stocks import extract_us_ticker
            if (extract_stock_code(arg)
                    or extract_us_ticker("/查 " + arg)
                    or self._name_decision(arg)):
                return self._command_decision("/查", arg, commands)
            return None
        # 專家／專家 台股／專家風險（owner 2026-12-15）：參數要帶過去，
        # 不能走通用無斜線路徑把參數吃掉；「專家說…」閒聊不觸發。
        if text.startswith("專家"):
            from .experts import EXPERT_ALIASES
            rest = text[2:].strip().lstrip("：:，,").strip()
            if rest in ("", "一下", "一下看看", "看看") \
                    or rest in EXPERT_ALIASES:
                return self._command_decision("/專家", rest, commands)
            return None
        words = {token[1:]: token for token in commands
                 if token not in ("/批准", "/拒絕", "/查", "/專家")}
        words.update(self._BARE_ALIASES)
        for word in sorted(words, key=len, reverse=True):
            if self._is_command_form(text, word):
                return self._command_decision(words[word], "", commands)
        return None

    def route(self, message: RouteInput) -> RouteDecision:
        text = message.text.strip()
        threshold = self.cfg["confidence_threshold"]
        commands = self.cfg.get("commands") or DEFAULT_ROUTING["commands"]

        # 1. Explicit command: highest confidence. 未知指令回幫助不亂猜。
        if text.startswith("/"):
            token = text.split()[0]
            canonical = {"/映射": "/對照"}.get(token, token)  # 舊指令相容
            arg = text[len(token):].strip()
            return self._command_decision(canonical, arg, commands)

        # 1a. 無斜線指令（owner 2026-12-13）。
        bare = self._bare_command(text, commands)
        if bare is not None:
            return bare

        # 1b. Daily-briefing trigger: fixed role order, news first.
        # 只認單獨出現/開頭/明確請求句式，句子中間提到不觸發。
        triggers = self.cfg.get("briefing_triggers", [])
        hit = None
        for trigger in triggers:
            forms = [trigger] + [
                prefix + mid + trigger
                for prefix in ("給我", "我要", "來一份", "來份", "請給我")
                for mid in ("", "今天的", "今日")]
            if any(self._is_command_form(text, form) for form in forms):
                hit = trigger
                break
        if hit or (message.mentioned and "整理" in text):
            roles = list(self.cfg.get(
                "briefing_roles",
                ["news_editor", "fundamental", "technical", "macro"]))
            why = f"trigger '{hit}'" if hit else "mention + 整理"
            return RouteDecision(
                intent="daily_briefing", roles=roles, confidence=0.95,
                reason=f"daily briefing ({why}) -> {roles} "
                       f"(news dedupe first, chairman synthesis last, "
                       f"approval required)",
                matched_rules=[f"briefing:{hit or 'mention整理'}"],
            )

        # 1c. 台股股號查詢（owner 2026-12-12）：日K 20/40/200MA 上下，
        # technical 角色回答；股號辨識避免誤觸發年份/金額。
        from .stocks import extract_stock_code
        code = extract_stock_code(text)
        if code:
            return RouteDecision(
                intent=f"stock_query:{code}", roles=["technical"],
                confidence=0.95,
                reason=f"stock code {code} -> technical 日K均線查詢",
                matched_rules=[f"stock:{code}"], needs_approval=False,
            )

        # 1c2. 美股代號查詢（owner 2026-12-13）：裸代號 AAPL/NVDA
        # 或「查 AAPL」，三週期 1h/4h/日K。
        from .us_stocks import extract_us_ticker
        ticker = extract_us_ticker(text)
        if ticker:
            return RouteDecision(
                intent=f"us_stock_query:{ticker}", roles=["technical"],
                confidence=0.95,
                reason=f"us ticker {ticker} -> 三週期均線查詢",
                matched_rules=[f"us_stock:{ticker}"],
                needs_approval=False)

        # 1d. 中文名稱反查（owner 2026-12-13）：打「台積電」查股號；
        # 完全相同才直接查，模糊/重名列候選不猜。
        name_query = text
        for prefix in ("查詢", "查", "股號", "股票"):
            if name_query.startswith(prefix):
                name_query = name_query[len(prefix):].strip()
                break
        if name_query and len(name_query) <= 12:
            # 裸名稱需完全相同或簡稱唯一前綴對應才觸發
            # （訊達→訊達電腦），避免一般聊天誤觸發；
            # 帶「查」前綴已在 _bare_command 以模糊比對處理。
            by_name = self._name_decision(
                name_query, fuzzy=(name_query != text))
            if by_name:
                return by_name

        # 2. Keyword scoring per role.
        scores: dict[str, float] = {}
        matched: list[str] = []
        for rule in self.cfg["keyword_rules"]:
            hits = [k for k in rule["keywords"] if k in text]
            if hits:
                scores[rule["role"]] = scores.get(rule["role"], 0) + rule["weight"] * len(hits)
                matched.append(f"{rule['role']}:{'/'.join(hits)}")
        weak_hits = [k for k in self.cfg["weak_keywords"] if k in text]
        weak_score = self.cfg["weak_weight"] * len(weak_hits)
        if weak_hits:
            matched.append(f"weak:{'/'.join(weak_hits)}")

        boost = self.cfg["mention_boost"] if message.mentioned else 0.0
        if message.mentioned:
            matched.append("mention")

        # 3. No investment intent at all: context-only, no feedback.
        if not scores and weak_score == 0 and not message.mentioned:
            return RouteDecision(
                intent="none", roles=[], confidence=0.0,
                reason="no investment intent; stored as context only",
                matched_rules=[], needs_approval=False,
            )

        # 4. Mentioned but no clear topic, weak-only signal, or a tie
        #    between roles: chairman adjudicates, never guess.
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])
        top = ranked[0][1] if ranked else 0.0
        tied = len(ranked) > 1 and ranked[0][1] == ranked[1][1]
        confidence = min(1.0, top + weak_score * 0.5 + boost)
        if not ranked or confidence < threshold or tied:
            if self.cfg["chairman_on_low_confidence"]:
                why = ("tie between roles" if tied else
                       "mentioned without clear topic" if not ranked else
                       f"confidence {confidence:.2f} < {threshold}")
                return RouteDecision(
                    intent="ambiguous", roles=["chairman"],
                    confidence=round(confidence, 3),
                    reason=f"low-confidence/conflict ({why}) -> chairman adjudication; "
                           f"matched={matched}",
                    matched_rules=matched,
                )

        roles = [role for role, s in ranked if s >= threshold * 0.8][:3]
        return RouteDecision(
            intent="investment", roles=roles,
            confidence=round(confidence, 3),
            reason=f"keyword routing -> {roles}; matched={matched}",
            matched_rules=matched,
        )
