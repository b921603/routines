#!/usr/bin/env python3
"""合規的 Google 搜尋能力探測（官方 Gemini API + Google Search grounding）。

為什麼用這條路：
- Google 官方提供的「搜尋 + AI」介面是 Gemini API 的 google_search 工具（grounding）。
- 不爬取 Google 搜尋頁、不模擬瀏覽器、不做任何驗證碼相關的處理。
- 金鑰只經 HTTP 標頭 x-goog-api-key 傳送；不寫入檔案、不列印。

流程（迭代探測 loop）：
1. 列出金鑰可見的模型（GET /models），挑出支援 generateContent 的候選。
2. 對每個候選送出帶 google_search 工具的請求（固定測試題＋一題提示抽取題）。
3. 記錄：HTTP 狀態、回答長度、grounding 引用數、錯誤摘要。
4. 產出 JSON 報告（不含金鑰），供後續選定模型與設計提示流程。

用法：GEMINI_API_KEY=... python3 jobs/grounding_probe.py --out report.json
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.join(_REPO, "lib") not in sys.path:
    sys.path.insert(0, os.path.join(_REPO, "lib"))
try:
    import gemini_selector as _GS
except Exception:
    _GS = None

BASE = "https://generativelanguage.googleapis.com/v1beta"

PROBE_QUESTIONS = [
    # 固定可驗證題：有公開事實可對照
    "請用一句話說明 Krista Tippett 主持的 On Being 播客是什麼，並附上來源。",
    # 提示抽取題：與海選流程直接相關
    "列出 3 個與歷史、哲學主題相關、值得長期收聽的英文播客名稱，每行一個，只要名稱。",
]


def _req(url, key, body=None, timeout=60):
    headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read().decode("utf-8") or "{}")
        except Exception:
            payload = {}
        msg = (payload.get("error") or {}).get("message", "")
        return e.code, {"error_message": scrub(msg)}
    except Exception as e:  # 網路層錯誤
        return 0, {"error_message": scrub(type(e).__name__)}


def scrub(s, key=None):
    """移除任何可能的金鑰字樣（防禦性）。"""
    s = re.sub(r"AIza[0-9A-Za-z_\-]{20,}", "[REDACTED]", str(s))
    if key:
        s = s.replace(key, "[REDACTED]")
    return s[:300]


def list_models(key):
    status, data = _req(f"{BASE}/models?pageSize=200", key)
    if status != 200:
        return status, []
    out = []
    for m in data.get("models", []):
        if "generateContent" in (m.get("supportedGenerationMethods") or []):
            out.append(m["name"].replace("models/", ""))
    return status, sorted(out)


def probe_model(key, model, question):
    body = {
        "contents": [{"role": "user", "parts": [{"text": question}]}],
        "tools": [{"google_search": {}}],
    }
    t0 = time.time()
    status, data = _req(f"{BASE}/models/{model}:generateContent", key, body)
    # 429 採指數退避（速率限制可恢復；純配額用盡會持續 429，由報告區分）
    for wait in (20, 45):
        if status != 429:
            break
        time.sleep(wait)
        status, data = _req(f"{BASE}/models/{model}:generateContent", key, body)
    ms = int((time.time() - t0) * 1000)
    rec = {"model": model, "question": question[:40], "http": status, "ms": ms}
    if status != 200:
        rec["error"] = scrub(data.get("error_message", ""), key)
        return rec
    cands = data.get("candidates") or []
    text = ""
    if cands:
        parts = (cands[0].get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts)
    gm = (cands[0].get("groundingMetadata") or {}) if cands else {}
    chunks = gm.get("groundingChunks") or []
    rec.update({
        "answer_chars": len(text),
        "grounding_chunks": len(chunks),
        "web_sources": sorted({(c.get("web") or {}).get("domain", "")
                               for c in chunks if c.get("web")})[:8],
        "answer_head": scrub(text[:160], key),
    })
    return rec


EXCLUDE = re.compile(r"tts|image|transcribe|robotics|lyria|computer-use|deep-research|"
                     r"omni|gemma|antigravity|nano-banana|customtools|-live|embedding")


def select_text_models(models):
    """只留文字生成的 gemini 型號，穩定版優先、flash 優先、版本新者優先。"""
    text = [m for m in models if m.startswith("gemini") and not EXCLUDE.search(m)]

    def rank(n):
        stable = 0 if "preview" not in n else 1
        kind = 0 if "flash" in n else 1 if "pro" in n else 2
        ver = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)", n)[:1]] or [0.0]
        return (stable, kind, -ver[0], n)
    return sorted(text, key=rank)


def pick_grounding_models(key, models, max_models=2):
    """Prefer confirmed free-tier Gemini models from steward/state/selection.json;
    fall back to live selector (or select_text_models) when selection is absent."""
    avail_set = set(models or [])
    if _GS is not None:
        chain = [m for m in _GS.selection_chain(gemini_only=True) if m in avail_set]
        if chain:
            return chain[:max_models], "selection.json"
        try:
            sel = _GS.select_best(key, top_k=max_models)
            live = [m for m in (sel.get("available") or [])
                    if m.lower().startswith("gemini") and m in avail_set]
            if live:
                return live[:max_models], "live-selector"
        except Exception:
            pass
    return select_text_models(models)[:max_models], "fallback-name-rank"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="grounding_probe.json")
    ap.add_argument("--max-models", type=int, default=2)
    args = ap.parse_args()

    key = os.environ.get("GEMINI_API_KEY", "")
    if not key:
        print("GEMINI_API_KEY 未設定；未執行探測。", file=sys.stderr)
        return 2

    st, models = list_models(key)
    report = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "list_models_http": st, "candidates": models, "results": []}
    if st != 200 or not models:
        report["note"] = "模型名冊取得失敗或為空"
        _write(args.out, report)
        return 1

    picked, pick_src = pick_grounding_models(key, models, max_models=args.max_models)
    report["picked"] = picked
    report["pick_source"] = pick_src
    for m in picked:
        for q in PROBE_QUESTIONS:
            rec = probe_model(key, m, q)
            report["results"].append(rec)
            if rec.get("http") in (404, 429):  # 不可用或持續配額滿：跳過此模型其餘題目
                break
            time.sleep(4)  # 題與題之間間隔，避免瞬間突發

    ok = [r for r in report["results"] if r.get("http") == 200 and r.get("grounding_chunks", 0) > 0]
    report["grounded_ok"] = sorted({r["model"] for r in ok})
    _write(args.out, report)
    print(json.dumps({"list_models_http": st, "pick_source": pick_src, "picked": picked,
                      "tested": len(picked), "grounded_ok": report["grounded_ok"]}, ensure_ascii=False))
    return 0


def _write(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    sys.exit(main())
