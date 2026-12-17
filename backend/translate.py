"""外文新聞翻譯（owner 2026-12-15）：英文標題翻繁體中文、保留原文對照。

實查（2026-12-15）：MyMemory/Google gtx/Lingva 免費端點自本機
皆 429/403（IP 限流），不假裝可用。改離線 Argos Translate
（.venv-translate，en→zh 模型）＋ OpenCC 簡轉繁，專有名詞以
術語表保護（公司/指數名不亂翻）。翻譯不可用時回原文並標示
未翻譯，fail-closed 不造假。結果快取 data/cache/translate.json。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess

_BASE = os.path.join(os.path.dirname(__file__), "..")
_VENV_PY = os.path.join(_BASE, ".venv-translate", "bin", "python")
_CACHE = os.path.join(_BASE, "data", "cache", "translate.json")

# 專有名詞保護：翻譯前換佔位、譯後還原（保留正確名稱）
GLOSSARY = {
    "Federal Reserve": "聯準會", "Fed": "聯準會", "Nvidia": "輝達",
    "NVIDIA": "輝達", "Apple": "蘋果", "Tesla": "特斯拉",
    "Microsoft": "微軟", "Alphabet": "Alphabet", "Google": "谷歌",
    "Amazon": "亞馬遜", "Meta": "Meta", "Broadcom": "博通",
    "TSMC": "台積電", "S&P 500": "S&P 500", "Nasdaq": "Nasdaq",
    "Dow Jones": "道瓊", "Wall Street": "華爾街", "Trump": "川普",
    "SEC": "美國證交會", "Treasury": "美國財政部",
}


def is_foreign(text: str) -> bool:
    letters = [c for c in text or "" if c.isalpha()]
    if not letters:
        return False
    return sum(c.isascii() for c in letters) / len(letters) > 0.6


def _load_cache() -> dict:
    try:
        with open(_CACHE, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def _save_cache(cache: dict) -> None:
    try:
        os.makedirs(os.path.dirname(_CACHE), exist_ok=True)
        with open(_CACHE, "w", encoding="utf-8") as fh:
            json.dump(cache, fh, ensure_ascii=False)
    except Exception:
        pass


def _argos_translate(texts: list) -> list | None:
    """離線 Argos en→zh＋OpenCC 繁體；venv/模型不在回 None。"""
    if not os.path.exists(_VENV_PY):
        return None
    script = (
        "import sys, json\n"
        "import argostranslate.package as p, argostranslate.translate as t\n"
        "from opencc import OpenCC\n"
        "cc = OpenCC('s2twp')\n"
        "texts = json.load(sys.stdin)\n"
        "print(json.dumps([cc.convert(t.translate(x, 'en', 'zh')) "
        "for x in texts], ensure_ascii=False))\n")
    try:
        env = dict(os.environ, HOME=os.path.join(_BASE, ".argos-home"))
        proc = subprocess.run([_VENV_PY, "-c", script], env=env,
                              input=json.dumps(texts, ensure_ascii=False),
                              capture_output=True, text=True, timeout=180)
        if proc.returncode != 0:
            return None
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        return out if len(out) == len(texts) else None
    except Exception:
        return None


def translate_titles(texts: list) -> list:
    """回 [(中文或原文, 是否已翻譯)]；中文標題原樣回。"""
    cache = _load_cache()
    results = [None] * len(texts)
    pending, pending_idx = [], []
    for i, text in enumerate(texts):
        if not is_foreign(text):
            results[i] = (text, False)
            continue
        key = hashlib.sha256(text.encode()).hexdigest()[:24]
        if key in cache:
            results[i] = (cache[key], True)
        else:
            pending.append(text)
            pending_idx.append((i, key))
    if pending:
        protected, maps = [], []
        for text in pending:
            mapping = {}
            t = text
            for n, (en, zh) in enumerate(sorted(
                    GLOSSARY.items(), key=lambda kv: -len(kv[0]))):
                if en in t:
                    ph = f"XTERM{n}X"
                    t = t.replace(en, ph)
                    mapping[ph] = zh
            protected.append(t)
            maps.append(mapping)
        translated = _argos_translate(protected)
        for (i, key), orig, mapping in zip(pending_idx, pending, maps):
            if translated is None:
                results[i] = (orig, False)  # 未翻譯，標示由上層處理
                continue
            zh = translated.pop(0)
            for ph, term in mapping.items():
                zh = zh.replace(ph, term).replace(ph.lower(), term)
            cache[key] = zh
            results[i] = (zh, True)
        _save_cache(cache)
    return results
