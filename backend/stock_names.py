"""台股股號→中文名稱對照表（owner 2026-12-13）。

來源：TWSE 上市公司基本資料 openapi t187ap03_L（公司代號/公司簡稱）
＋ TPEx 上櫃公司基本資料 openapi mopsfin_t187ap03_O
（SecuritiesCompanyCode/CompanyAbbreviation），皆官方公開資料。
本機對照檔 backend/stock_names.json，低頻更新（手動或排程跑
python3 -m backend.stock_names），查詢不抓網路。查不到只顯示股號，
不造假。反查中文名：完全相同才直接查，模糊/重名列候選不猜。
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from datetime import datetime, timezone

_PATH = os.path.join(os.path.dirname(__file__), "stock_names.json")
TWSE_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
TPEX_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"
UA = "example-advisory/1.0 (personal investment briefing, LINE OA @your-line-oa)"

_cache: dict | None = None


def _load() -> dict:
    global _cache
    if _cache is None:
        try:
            with open(_PATH, encoding="utf-8") as fh:
                _cache = json.load(fh).get("names", {})
        except Exception:
            _cache = {}
    return _cache


def name_of(code: str) -> str:
    return _load().get(str(code).upper(), "")


def label(code: str) -> str:
    """「2330 台積電」；查不到名稱只回股號。"""
    name = name_of(code)
    return f"{code} {name}" if name else str(code)


def find_by_name(query: str) -> list:
    """中文名反查 → [(code, name)]。完全相同優先；否則包含比對。"""
    q = (query or "").strip()
    if not q:
        return []
    names = _load()
    exact = [(c, n) for c, n in names.items() if n == q]
    if exact:
        return sorted(exact)
    return sorted((c, n) for c, n in names.items() if q in n)


def find_by_prefix(query: str) -> list:
    """簡稱前綴反查 → [(code, name)]，如「訊達」→訊達電腦。

    裸打股名用：只認名稱開頭，通用詞尾（電腦/科技）不算，
    避免閒聊單詞誤觸。是否唯一由呼叫端判斷，多筆不猜。
    """
    q = (query or "").strip()
    if len(q) < 2:
        return []
    return sorted((c, n) for c, n in _load().items()
                  if n.startswith(q) and n != q)


_CODE_IN_TEXT = re.compile(r"(?<![0-9A-Za-z])([0-9]{4,6}[A-Za-z]?)(?![0-9A-Za-z])")


def annotate_codes(text: str) -> str:
    """簡報文字中的台股股號補中文名（已跟著名稱的不重複補）。"""
    if not text:
        return text

    def repl(m):
        code = m.group(1).upper()
        name = name_of(code)
        if not name:
            return m.group(1)
        rest = text[m.end():m.end() + len(name) + 2]
        if name in rest:
            return m.group(1)
        return f"{code} {name}"

    return _CODE_IN_TEXT.sub(repl, text)


def refresh() -> dict:
    """抓官方資料重建對照檔，回傳統計。"""
    names: dict = {}
    counts = {}
    for url, code_key, name_key, market in (
            (TWSE_URL, "公司代號", "公司簡稱", "上市"),
            (TPEX_URL, "SecuritiesCompanyCode", "CompanyAbbreviation", "上櫃")):
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=60) as resp:
            rows = json.loads(resp.read().decode("utf-8"))
        n = 0
        for row in rows:
            code = str(row.get(code_key, "")).strip().upper()
            name = str(row.get(name_key, "")).strip()
            if code and name:
                names[code] = name
                n += 1
        counts[market] = n
    payload = {
        "meta": {
            "sources": [TWSE_URL, TPEX_URL],
            "counts": counts,
            "total": len(names),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
        "names": dict(sorted(names.items())),
    }
    tmp = _PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=0)
    os.replace(tmp, _PATH)
    global _cache
    _cache = None
    return payload["meta"]


if __name__ == "__main__":
    print(json.dumps(refresh(), ensure_ascii=False))
