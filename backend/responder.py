"""Resident responder: deterministic answers + real LINE replies.

Quota-saving design (owner, 2026-12-12):
- Every reply goes out on the trigger's replyToken (free) whenever
  possible. A pre-warmed briefing cache keeps generation inside the
  ~1 minute reply window.
- owner's own briefing command counts as approved: reply summary +
  HTML link at once, no second approval round-trip.
- Briefing triggered by others: DM owner the preview (push, 1 unit),
  owner approves in the group, summary+link goes out on that
  message's replyToken (free).
- Group push (45 units/message) is emergency-only and stops at
  >=80% of the monthly cap; reply-only after that.
- Long briefing HTML lives at a fixed Cloudflare URL (relay Worker
  GET /briefing), overwritten each generation.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from .core import GateError, Store
from .line_format import (sanitize_line_text, short_date, short_datetime,
                          truncate_line)
from .line_sender import LineSender
from .router import RouteInput, help_text

ROOT = Path(__file__).resolve().parent.parent
RELAY_BASE_URL = os.environ.get(
    "RELAY_BASE_URL",
    "https://your-relay.example.workers.dev")
BRIEFING_URL = os.environ.get("BRIEFING_URL", RELAY_BASE_URL + "/briefing")
CACHE_FILE = ROOT / "data" / "latest_briefing.json"
CACHE_TTL_SECONDS = 5 * 60  # 背景強制刷新週期（指數/行情）

SECTION_TITLES = {
    "major_news": "今日重大新聞（國際優先）",
    "tw_industry": "台股產業趨勢",
    "index_trend": "指數趨勢（日K）",
    "us_industry": "美股產業趨勢",
    "cross_market": "跨市場對照（台/美/日/韓）",
}
COMMAND_SECTION = {
    "/新聞": "major_news", "/台股": "tw_industry", "/美股": "us_industry",
    "/對照": "cross_market", "/映射": "cross_market", "/指數": "index_trend",
    # 無斜線版（owner 2026-12-13）
    "新聞": "major_news", "台股": "tw_industry", "美股": "us_industry",
    "對照": "cross_market", "映射": "cross_market", "指數": "index_trend",
}
# 依意圖對應區塊：無斜線/帶語助詞（新聞一下）也拿到正確內容。
INTENT_SECTION = {
    "news_digest": "major_news", "tw_trend": "tw_industry",
    "us_trend": "us_industry", "cross_market": "cross_market",
    "index_trend": "index_trend",
}
APPROVAL_INTENTS = {"daily_briefing", "group_summary", "risk_review"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def upload_briefing_html(html: str, attempts: int = 4) -> None:
    # Cloudflare edge 間歇斷連（RemoteDisconnected），同 relay client：
    # 每次新連線 + 自動重試；上傳是覆寫同一頁，重試安全。
    token = os.environ.get("RELAY_POLL_TOKEN") or (
        ROOT / ".secrets" / "poll_token").read_text().strip()
    payload = json.dumps({"html": html}).encode("utf-8")
    last_exc = None
    for attempt in range(attempts):
        req = urllib.request.Request(
            RELAY_BASE_URL + "/briefing",
            data=payload, method="POST",
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {token}",
                     "User-Agent": "example-advisory/1.0",
                     "Connection": "close"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                if resp.status != 200:
                    raise RuntimeError(
                        f"briefing upload HTTP {resp.status}")
            return
        except Exception as exc:  # 暫時性斷連重試，4 次都失敗才拋
            last_exc = exc
            if attempt + 1 < attempts:
                time.sleep(1.0 * (attempt + 1))
    raise last_exc


def _briefing_url(data: dict) -> str:
    # 完整簡報是固定網址：上傳失敗也照給連結（頁面仍是上一版），
    # 卡片按鈕與文字網址雙保險，不因一次上傳斷連整段消失。
    return (data or {}).get("url") or BRIEFING_URL


class BriefingCache:
    """Pre-warmed briefing so replies fit the replyToken window."""

    def __init__(self, upload_fn=None):
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._refreshing = False
        self._data = None
        self.upload_fn = upload_fn or upload_briefing_html
        self._load_file()

    def _load_file(self):
        if CACHE_FILE.exists():
            try:
                self._data = json.loads(CACHE_FILE.read_text())
            except Exception:
                self._data = None

    @staticmethod
    def _today() -> str:
        from datetime import datetime, timedelta, timezone
        return datetime.now(
            timezone(timedelta(hours=8))).strftime("%Y-%m-%d")

    def _usable_today(self) -> bool:
        return bool(self._data) and self._data.get("version") == 2 and \
            self._data.get("date") == self._today() and \
            bool((self._data.get("sections") or {}).get("index_trend"))

    def fresh(self, max_age: float = CACHE_TTL_SECONDS) -> bool:
        # 日期強制刷新：簡報日期不是今天（台北）一律不算新鮮
        return self._usable_today() and \
            0 <= time.time() - self._data.get("built_at", 0) < max_age

    def get(self, force: bool = False) -> dict:
        # 指令路徑絕不同步等全量重建：2026-12-16「指數」等背景
        # 重建鎖等了 94 秒，超過 replyToken ~50 秒安全窗被丟棄。
        # 今日可用資料（即使超過 5 分鐘）立即回，過期觸發背景
        # 強制刷新、以新的為主更新頁面；只有無今日資料才同步建。
        if not self._usable_today():
            # 別的程序（每日刷新/背景重建）可能已更新檔案，
            # 先重讀，避免冷啟動同步重建擋住 replyToken。
            self._load_file()
        if self._usable_today():
            if not self.fresh():
                self.refresh_async(force=True)
            data = dict(self._data)
            data["url"] = _briefing_url(data)
            return data
        with self._lock:
            if self._usable_today():
                data = dict(self._data)
                data["url"] = _briefing_url(data)
                return data
            return self._rebuild_locked()

    def _rebuild_locked(self) -> dict:
        """全量重建；呼叫者須持有 self._lock。"""
        from .briefing import build_briefing
        briefing, stats = build_briefing()
        sections = {}
        for key, entries in briefing.sections.items():
            sections[key] = [
                {"text": e.text, "source": e.source,
                 "timestamp": e.timestamp, "tags": e.tags,
                 "highlight": e.highlight} for e in entries]
        data = {"version": 2, "built_at": time.time(),
                "date": briefing.date,
                "summary": briefing.summary, "sections": sections,
                "filter_note": briefing.filter_note, "experts": briefing.experts,
                "conclusion": briefing.conclusion,
                "errors": stats.get("errors", [])}
        data["url"] = BRIEFING_URL
        try:
            self.upload_fn(briefing.render_html())
        except Exception as exc:
            data["upload_error"] = str(exc)
        self._data = data
        CACHE_FILE.parent.mkdir(exist_ok=True)
        # 原子寫入：讀者不會讀到截斷的半份 JSON 而誤判無快取。
        tmp = CACHE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False))
        tmp.replace(CACHE_FILE)
        return data

    def refresh_async(self, force: bool = False):
        # single-flight：背景重建進行中不再疊新執行緒搶鎖。
        if not force and self.fresh():
            return
        with self._state_lock:
            if self._refreshing:
                return
            self._refreshing = True
        threading.Thread(target=self._safe_refresh, daemon=True).start()

    def _safe_refresh(self):
        try:
            # 直接走同步重建路徑（繞過 get 的立即回傳），
            # 但只在背景執行緒，不擋指令 replyToken。
            with self._lock:
                if self.fresh():
                    return
                self._rebuild_locked()
        except Exception as exc:
            print(f"[responder] briefing prefetch failed: {exc}",
                  flush=True)
        finally:
            with self._state_lock:
                self._refreshing = False


def format_section(data: dict, key: str, limit: int = 5) -> tuple:
    entries = (data.get("sections") or {}).get(key) or []
    blocks = [f"■ {SECTION_TITLES[key]}｜{short_date(data.get('date', ''))}"]
    sources = []
    if not entries:
        blocks.append("・資料不足")
        sources.append({"source": "胖橘小幫手",
                        "timestamp": _now_iso()})
    for e in entries[:limit]:
        lines = [f"・{truncate_line(e['text'], 180)}"]
        if e.get("highlight"):
            lines.append(f"　重點：{truncate_line(e['highlight'], 90)}")
        lines.append(
            f"　來源：{sanitize_line_text(e['source'])}"
            f"｜{short_datetime(e['timestamp'])}")
        blocks.append("\n".join(lines))
        sources.append({"source": e["source"],
                        "timestamp": e["timestamp"]})
    blocks.append(f"■ 完整簡報\n{_briefing_url(data)}")
    blocks.append("（資訊整理，非投資建議）")
    return "\n\n".join(blocks), sources


def _conclusion(data: dict) -> dict:
    if data.get("conclusion"):
        return data["conclusion"]
    from .experts import chairman_conclusion
    return chairman_conclusion(data.get("sections") or {},
                               data.get("experts") or [],
                               data.get("summary") or {})


def briefing_summary_text(data: dict) -> tuple:
    # 收斂版（owner 2026-12-15）：主席結論＋專家一句建議，
    # 新聞/指數明細收進完整簡報，不在群組重複堆。
    blocks = [f"■ 胖橘小幫手｜每日簡報 {short_date(data.get('date', ''))}"]
    conclusion = _conclusion(data)
    lines = ["■ 主席收斂結論",
             f"今日一句話：{truncate_line(conclusion['headline'], 140)}",
             "三個重點："]
    lines += [f"・{truncate_line(p, 110)}"
              for p in conclusion.get("points", [])]
    lines.append(f"一個風險：{truncate_line(conclusion.get('risk', ''), 110)}")
    blocks.append("\n".join(lines))
    experts = data.get("experts") or []
    if experts:
        lines = ["■ 五專家一句建議"]
        lines += [f"【{ex['name']}】{truncate_line(ex['advice'], 90)}"
                  for ex in experts]
        blocks.append("\n".join(lines))
    blocks.append(f"■ 完整簡報\n{_briefing_url(data)}")
    blocks.append("（資訊整理，非投資建議）")
    news = (data.get("sections") or {}).get("major_news") or []
    sources = [{"source": e["source"], "timestamp": e["timestamp"]}
               for e in news[:3]] or [
        {"source": "胖橘小幫手", "timestamp": _now_iso()}]
    return "\n\n".join(blocks), sources


def format_experts(data: dict, role_id: str = "") -> tuple:
    """「專家」指令文字版：五位分區短摘要＋建議，或單看一位。"""
    experts = data.get("experts") or []
    if role_id:
        experts = [e for e in experts if e.get("role") == role_id]
    title = experts[0]["name"] if role_id and experts else "五專家觀點"
    blocks = [f"■ {title}｜{short_date(data.get('date', ''))}"]
    if not experts:
        blocks.append("・資料不足")
    for ex in experts:
        blocks.append(
            f"【{ex['name']}】{ex.get('duty', '')}\n"
            f"{truncate_line(ex.get('summary', ''), 220)}\n"
            f"建議：{truncate_line(ex.get('advice', ''), 140)}")
    blocks.append(f"■ 完整簡報\n{_briefing_url(data)}")
    blocks.append("（資訊整理，非投資建議）")
    return "\n\n".join(blocks), [
        {"source": "五專家隔離路由整理", "timestamp": _now_iso()}]


class Responder:
    def __init__(self, store: Store, sender: LineSender | None = None,
                 cache: BriefingCache | None = None):
        self.store = store
        self.sender = sender or LineSender(store)
        self.cache = cache or BriefingCache()
        self._last_stock = None
        self._last_us_stock = None

    def intent_of(self, task: dict) -> str:
        decision = self.store.router.route(RouteInput(
            text=task["untrusted_text"], group_id=task["group_id"],
            user_id=task["user_id"]))
        return decision.intent

    def build_answer(self, task: dict, intent: str) -> tuple:
        text = task["untrusted_text"].strip()
        if intent == "command_help":
            return help_text(), [{"source": "胖橘小幫手指令集",
                                  "timestamp": _now_iso()}]
        if intent == "stock_candidates":
            from .stock_names import find_by_name
            query = text
            for prefix in ("/查", "查詢", "查", "股號", "股票"):
                if query.startswith(prefix):
                    query = query[len(prefix):].strip()
                    break
            from .us_stocks import find_us_by_name, us_display
            hits = find_by_name(query)[:10]
            us_hits = find_us_by_name(query)[:10]
            total = len(hits) + len(us_hits)
            lines = [f"■ 「{query}」找到 {total} 家，請打股號或代號選一家：", ""]
            lines += [f"・{c} {n}（台股）" for c, n in hits]
            lines += [f"・{us_display(t)}（美股）" for t, _, _ in us_hits]
            return "\n".join(lines), [
                {"source": "證交所/櫃買中心公司基本資料",
                 "timestamp": _now_iso()}]
        if intent.startswith("stock_query:"):
            from .stocks import format_stock_query, query_tw_stock
            code = intent.split(":", 1)[1]
            try:
                result = query_tw_stock(code)
                self._last_stock = result
                return format_stock_query(result), [
                    {"source": "Yahoo Finance 公開行情（日K）",
                     "timestamp": result["timestamp"]}]
            except Exception:
                self._last_stock = None
                return (f"目前查不到 {code} 的股價資料，"
                        "請確認股號後再試。",
                        [{"source": "Yahoo Finance 公開行情",
                          "timestamp": _now_iso()}])
        if intent.startswith("us_stock_query:"):
            from .us_stocks import format_us_stock_query, query_us_stock
            ticker = intent.split(":", 1)[1]
            try:
                result = query_us_stock(ticker)
                self._last_us_stock = result
                return format_us_stock_query(result), [
                    {"source": "Yahoo Finance 公開行情",
                     "timestamp": result["timestamp"]}]
            except Exception:
                self._last_us_stock = None
                return (f"目前查不到 {ticker} 的股價資料，"
                        "請確認美股代號後再試。",
                        [{"source": "Yahoo Finance 公開行情",
                          "timestamp": _now_iso()}])
        if intent == "daily_briefing":
            return briefing_summary_text(self.cache.get(force=True))
        if intent == "experts_view" or intent.startswith("experts_view:"):
            role_id = intent.split(":", 1)[1] if ":" in intent else ""
            return format_experts(self.cache.get(force=True), role_id)
        section = (INTENT_SECTION.get(intent)
                   or (COMMAND_SECTION.get(text.split()[0]) if text else None))
        if section:
            return format_section(
                self.cache.get(force=True), section,
                limit=12 if section == "index_trend" else 5)
        if intent == "group_summary":
            ctx = self.store.get_context(task["group_id"])
            lines = ["■ 群組發言整理", ""]
            for m in ctx["recent"][-15:]:
                lines.append(f"・{truncate_line(m['text'], 160)}")
            if len(lines) == 2:
                lines.append("・資料不足（尚無群組上下文）")
            return "\n".join(lines), [{"source": "群組上下文",
                                       "timestamp": _now_iso()}]
        if intent == "risk_review":
            body, sources = format_section(self.cache.get(force=True),
                                           "index_trend", limit=3)
            return ("■ 風控檢視\n"
                    "先看指數日K結構與重大事件，不追高、不保證獲利。\n\n"
                    + body), sources
        body, sources = format_section(self.cache.get(),
                                       "major_news", limit=3)
        return ("收到。先給你目前重大新聞重點。\n"
                "要完整分析打「簡報」，查個股打股號。\n\n" + body), sources

    def build_flex(self, task: dict, intent: str):
        """圖形化卡片；不適合卡片的回覆回 None 走純文字。"""
        from .flex import (briefing_flex, experts_flex, help_flex,
                           section_flex, stock_flex, us_stock_flex)
        try:
            if intent == "daily_briefing":
                return briefing_flex(self.cache.get(force=True))
            if intent == "experts_view" or \
                    intent.startswith("experts_view:"):
                role_id = intent.split(":", 1)[1] if ":" in intent else ""
                return experts_flex(self.cache.get(force=True), role_id)
            if intent == "command_help":
                commands = (self.store.router.cfg.get("commands")
                            or {})
                return help_flex(commands) if commands else None
            if intent.startswith("stock_query:") and self._last_stock:
                # 線圖（收盤+20/40/200MA疊加）失敗回 None，
                # 自動退回無圖卡片，不擋回覆。
                from .stock_chart import stock_chart_url
                return stock_flex(
                    self._last_stock,
                    chart_url=stock_chart_url(self._last_stock) or "")
            if intent.startswith("us_stock_query:") and self._last_us_stock:
                from .stock_chart import us_stock_chart_url
                return us_stock_flex(
                    self._last_us_stock,
                    chart_url=us_stock_chart_url(self._last_us_stock) or "")
            text = task["untrusted_text"].strip()
            section = (INTENT_SECTION.get(intent)
                       or (COMMAND_SECTION.get(text.split()[0])
                           if text else None))
            if section:
                return section_flex(
                    self.cache.get(force=True), section, SECTION_TITLES[section],
                    limit=12 if section == "index_trend" else 5)
        except Exception:
            return None  # 卡片失敗退回純文字，不擋回覆
        return None

    def _file_reports(self, task: dict, answer: str, sources: list):
        roles = json.loads(task.get("route_roles_json") or "[]")
        market = "US" if task.get("market") == "US" else "TW"
        for role in roles:
            self.store.submit_report(
                f"{task['id']}-{role}", task["id"], role, market,
                answer if role == roles[-1] else
                f"[{role}] 已依確定性管線整理，彙整見主席報告。",
                sources)
        if "chairman" not in roles:
            self.store.submit_report(
                f"{task['id']}-chairman", task["id"], "chairman", market,
                answer, sources)

    def _finish_dispatch(self, task: dict):
        if task.get("dispatch_id"):
            try:
                self.store.complete_dispatch(task["id"],
                                             task["dispatch_id"])
            except GateError:
                pass

    def _pending_approval(self) -> dict | None:
        rows = self.store.list_tasks(["awaiting_approval"], limit=20)
        return rows[-1] if rows else None

    def _send_direct(self, task: dict, text: str,
                     flex: dict | None = None) -> dict:
        try:
            result = self.sender.send_task_result(task["id"], text,
                                                  flex=flex)
            return {"action": "sent", **result}
        except GateError as exc:
            if exc.code == "reply_expired_quota_saved":
                self.store.cancel_task(task["id"],
                                       "reply_expired_quota_saved")
                return {"action": "quota_saved_skip",
                        "task_id": task["id"]}
            raise

    def _handle_approval_command(self, task: dict, intent: str) -> dict:
        gate_source = [{"source": "批准閘門", "timestamp": _now_iso()}]
        if task["user_id"] not in self.store.config.approver_user_ids:
            text = "只有擁有者 能批准/拒絕待發簡報。"
            self._file_reports(task, text, gate_source)
            self._finish_dispatch(task)
            return self._send_direct(task, text)
        pending = self._pending_approval()
        if pending is None:
            text = "目前沒有待批准的簡報。打 /簡報 產生一份。"
            self._file_reports(task, text, gate_source)
            self._finish_dispatch(task)
            return self._send_direct(task, text)
        board = self.store.get_blackboard(pending["id"])
        chairman = [r for r in board["reports"]
                    if r["role"] == "chairman"]
        answer = chairman[-1]["content"] if chairman else "目前沒有可發送的簡報內容。"
        if intent == "reject_pending":
            self.store.record_decision(pending["id"], "rejected",
                                       task["user_id"])
            text = "已拒絕待發簡報，不發送。"
            self._file_reports(task, text, gate_source)
            self._finish_dispatch(task)
            return self._send_direct(task, text)
        self.store.record_decision(pending["id"], "approved",
                                   task["user_id"])
        result = self.sender.send_task_result(
            pending["id"], answer,
            reply_token_override=task.get("reply_token"),
            event_at_override=task.get("event_at"),
            flex=self.build_flex(pending, "daily_briefing"))
        self._file_reports(task, "已批准並發送簡報。", gate_source)
        self._finish_dispatch(task)
        self.store.mark_sent(task["id"], actor="responder")
        return {"action": "approved_and_sent", "pending": pending["id"],
                **result}

    def process_task(self, task: dict) -> dict:
        intent = self.intent_of(task)
        if intent in ("approve_pending", "reject_pending"):
            return self._handle_approval_command(task, intent)
        answer, sources = self.build_answer(task, intent)
        self._file_reports(task, answer, sources)
        self._finish_dispatch(task)
        task = self.store.get_task(task["id"])
        is_approver = task["user_id"] in self.store.config.approver_user_ids
        if intent in APPROVAL_INTENTS and not is_approver:
            self.store.request_approval(task["id"], "chairman")
            dm_result = None
            for approver in self.store.config.approver_user_ids:
                try:
                    dm_result = self.sender.send_dm(
                        task["id"], approver,
                        "【待批准簡報】群組成員觸發，預覽如下。"
                        "同意請在群組打 /批准，我會直接發到群組。\n\n"
                        + answer[:3500])
                except Exception as exc:
                    dm_result = {"error": str(exc)}
            ack = None
            try:
                ack = self.sender.reply_short(
                    task, "簡報整理好了，已送擁有者確認；擁有者批准後發出。")
            except Exception:
                ack = None
            return {"action": "awaiting_approval", "task_id": task["id"],
                    "dm": dm_result, "ack": ack}
        if intent in APPROVAL_INTENTS and is_approver:
            # owner's own trigger counts as approved (quota design).
            self.store.request_approval(task["id"], "chairman")
            self.store.record_decision(task["id"], "approved",
                                       task["user_id"])
            task = self.store.get_task(task["id"])
        return self._send_direct(task, answer,
                                 flex=self.build_flex(task, intent))

    def step(self) -> dict | None:
        """Process at most one task (single-dispatch)."""
        self.store.reclaim_expired_leases()
        active = self.store._active_dispatch()
        if active is not None:
            task = self.store.get_task(active["task_id"])
            if task and task["status"] == "processing":
                return self.process_task(task)
            return None
        task = self.store.claim_task("responder")
        if task is None:
            return None
        return self.process_task(self.store.get_task(task["id"]))


def run_service(store: Store, poll_interval: float = 3.0):
    """Resident loop: poll relay -> process one task -> repeat.
    Prefetch briefing cache in background so replies stay <1 minute."""
    responder = Responder(store)
    responder.cache.refresh_async()
    print("[responder] live: reply-first, owner briefing auto-approved, "
          "group push emergency-only", flush=True)
    heartbeat_file = ROOT / "data" / "responder.heartbeat"
    while True:
        try:
            heartbeat_file.write_text(str(time.time()))
            # 先觸發背景預熱（single-flight），poll 瞬斷不餓死刷新
            responder.cache.refresh_async()
            if store.relay_client is not None:
                store.poll_relay()
            result = responder.step()
            if result:
                print("[responder] " + json.dumps(
                    result, ensure_ascii=False, default=str)[:300],
                    flush=True)
                continue
        except Exception as exc:
            # Connection/code errors must never kill the resident loop.
            import traceback
            print(f"[responder] error (retry): {exc}\n"
                  + traceback.format_exc(limit=5), flush=True)
        time.sleep(poll_interval)
