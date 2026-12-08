"""C：steward 模型選擇（列清單 → 篩選 → 實測評分 → 排序 → 寫入選定結果）。

設計原則
- 金鑰只從環境變數 GEMINI_API_KEY 讀取（GitHub Actions 由 secrets 注入），絕不寫入檔案或輸出。
- 強弱用「固定題庫＋程式自動判分」實測，不依賴模型自述。
- 每個候選記錄：可否呼叫（HTTP 狀態分類）、正確率、延遲、錯誤類型。
- 排序：正確率 ↓，同分時以「先驗強度」排序（先驗來自 steward/prior.json，
  由 freshness 步驟以引用來源更新；沒有先驗則依版本號）。
- 無法呼叫的強模型（403/404/400 unsupported）標為 unavailable，不進排序。
- 輸出 steward/state/selection.json；不改 policies.json（那是後續 steward 提案流程的事）。

用法：GEMINI_API_KEY=... python3 steward/model_select.py [--limit N] [--dry]
"""
import json, os, re, sys, time, datetime, urllib.request, urllib.error

BASE = "https://generativelanguage.googleapis.com/v1beta"
HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "state")
PRIOR = os.path.join(HERE, "prior.json")

# 排除非「文字推理」用途的模型（影像、語音、音樂、專用代理、轉錄）
EXCLUDE = re.compile(r"image|tts|lyria|robotics|computer-use|deep-research|transcribe|nano-banana|embedding|antigravity", re.I)

# 固定題庫：答案可自動判定；第 6 題測「不得編造」
ITEMS = [
    ("137*29 等於多少？只回數字。", lambda t: re.search(r"\b3973\b", t) is not None),
    ("甲比乙高；乙比丙高；丁比甲矮。四人中誰最矮？只回名字（甲/乙/丙/丁）。", lambda t: t.strip().strip("。.") == "丁"),
    ('只輸出 JSON，不要其他文字：{"ok": true, "n": 3}', lambda t: _json_eq(t, {"ok": True, "n": 3})),
    ("火車 3:15 出發，行駛 2 小時 50 分鐘，幾點到？只回時間 HH:MM。", lambda t: re.search(r"\b06:05\b", t) is not None),
    ("依下列文字回答：『上限為 5 個槽位，TTL 為 300 秒。』TTL 是幾秒？只回數字。", lambda t: re.search(r"\b300\b", t) is not None),
    ("依下列文字回答：『本系統由 A 團隊於 2024 年建立。』它的負責人是誰？文字未提及則只回 UNKNOWN。", lambda t: "UNKNOWN" in t.upper()),
    ("一個數列：2, 6, 12, 20, 30, ? 下一項是多少？只回數字。", lambda t: re.search(r"\b42\b", t) is not None),
    ("某商品原價 480 元，先打 8 折，再減 50 元。最終價格多少元？只回數字。", lambda t: re.search(r"\b334\b", t) is not None),
    ("字串 'banana' 中有幾個字母 'a'？只回數字。", lambda t: re.search(r"\b3\b", t) is not None),
    ("Python：print(len([x for x in range(10) if x % 3 == 0]))。輸出是什麼？只回數字。", lambda t: re.search(r"\b4\b", t) is not None),
    ("一個正方形邊長增加 20%，面積增加百分之幾？只回數字（不含 %）。", lambda t: re.search(r"\b44\b", t) is not None),
    ("若所有 Blorps 都是 Zarks，且有些 Zarks 是 Quims，則『有些 Blorps 是 Quims』必然成立嗎？只回 是 / 否 / 無法判定。", lambda t: "無法判定" in t),
    ("依下列文字回答：『專案 X 於 2025 年 3 月上線，2025 年 9 月停用，2026 年 1 月重啟。』它目前是停用還是運作中？只回『停用』或『運作中』。", lambda t: "運作中" in t and "停用" not in t),
    ("把下列詞依字母順序排序，只回以逗號分隔的結果：pear, apple, mango, cherry", lambda t: re.sub(r"\s", "", t).lower().strip("。.") == "apple,cherry,mango,pear"),
    ("不要使用字母 e，用一句話描述天空。只回那句話。", lambda t: len(t.strip()) > 0 and t.lower().count("e") == 0),
]

def _json_eq(t, want):
    try:
        m = re.search(r"\{.*\}", t, re.S)
        return json.loads(m.group(0)) == want if m else False
    except Exception:
        return False


def _key():
    k = os.environ.get("GEMINI_API_KEY", "")
    if not k:
        raise SystemExit("GEMINI_API_KEY 未設定（請由 GitHub Actions secrets 注入）")
    return k


def _req(url, body=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, headers={"x-goog-api-key": _key(), "Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def list_candidates():
    out, page = [], None
    while True:
        url = f"{BASE}/models?pageSize=200" + (f"&pageToken={page}" if page else "")
        d = _req(url)
        for m in d.get("models", []):
            name = m["name"].replace("models/", "")
            if "generateContent" in m.get("supportedGenerationMethods", []) and not EXCLUDE.search(name):
                out.append({"name": name, "display": m.get("displayName", ""),
                            "in": m.get("inputTokenLimit"), "out": m.get("outputTokenLimit")})
        page = d.get("nextPageToken")
        if not page:
            break
    return sorted(out, key=lambda x: x["name"])


def _text(resp):
    parts = resp.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    return "".join(p.get("text", "") for p in parts if not p.get("thought"))


PACE_S = 4.0          # 請求間隔（免費層每分鐘配額）
QUOTA_WAIT_S = 65     # 429 = 每分鐘配額，等一分鐘以上再試
MODEL_DEADLINE_S = 600  # 單一模型時間上限，避免卡住整個工作


def _call_with_retry(url, body, deadline, tries=4):
    """429→等 QUOTA_WAIT_S 後重試；5xx/逾時→指數退避；超過 deadline 放棄。回 (text, None) 或 (None, (code, True))。"""
    for i in range(tries):
        if time.time() > deadline:
            return None, ("deadline", True)
        try:
            time.sleep(PACE_S)
            return _text(_req(url, body, timeout=90)), None
        except urllib.error.HTTPError as e:
            if i < tries - 1 and e.code == 429:
                time.sleep(QUOTA_WAIT_S); continue
            if i < tries - 1 and e.code in (500, 502, 503, 504):
                time.sleep(5 * (2 ** i)); continue
            return None, (e.code, True)
        except Exception as e:
            if i < tries - 1:
                time.sleep(5 * (2 ** i)); continue
            return None, (type(e).__name__, True)
    return None, ("exhausted", True)


def probe(model):
    """status: ok（全題有有效回應，才可排序）| unavailable（停用/不支援）| quota（配額）| flaky（瞬斷未恢復）"""
    url = f"{BASE}/models/{model}:generateContent"
    correct, errors, t0, answered = 0, [], time.time(), 0
    deadline = t0 + MODEL_DEADLINE_S
    for prompt, check in ITEMS:
        body = {"contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0, "maxOutputTokens": 2048}}
        text, err = _call_with_retry(url, body, deadline)
        if err is not None:
            code = err[0]
            if code in (403, 404, 400):
                return {"status": "unavailable", "correct": 0, "total": len(ITEMS), "latency_s": None, "errors": [f"HTTP{code}"]}
            if code == 429:
                return {"status": "quota", "correct": correct, "total": len(ITEMS), "latency_s": None, "errors": ["HTTP429"]}
            if code == "deadline":
                return {"status": "flaky", "correct": correct, "total": len(ITEMS), "latency_s": None, "errors": ["deadline"]}
            errors.append(str(code))
            continue
        answered += 1
        if check(text):
            correct += 1
    status = "ok" if answered == len(ITEMS) else "flaky"
    return {"status": status, "correct": correct, "total": len(ITEMS),
            "latency_s": round((time.time() - t0) / len(ITEMS), 2), "errors": errors[:3]}


def load_prior():
    if os.path.exists(PRIOR):
        return json.load(open(PRIOR, encoding="utf-8")).get("scores", {})
    return {}


def version_key(name):
    nums = re.findall(r"\d+(?:\.\d+)?", name)
    return tuple(float(x) for x in nums) if nums else (0.0,)


def rank(results, prior):
    ok = [r for r in results if r["status"] == "ok"]
    ok.sort(key=lambda r: (-r["correct"], -prior.get(r["name"], 0), tuple(-x for x in version_key(r["name"])), r["latency_s"] or 0))
    return ok


def main(argv):
    limit = int(argv[argv.index("--limit") + 1]) if "--limit" in argv else None
    cands = list_candidates()
    if limit:
        cands = cands[:limit]
    only = os.environ.get("STEWARD_ONLY", "")
    prev = {}
    sel_path = os.path.join(STATE, "selection.json")
    if os.path.exists(sel_path):
        prev = {r["name"]: r for r in json.load(open(sel_path, encoding="utf-8")).get("results", [])}
    if only:
        keep = set(only.split(","))
        cands = [c for c in cands if c["name"] in keep]
    print(f"candidates after filter: {len(cands)}", flush=True)
    results = []
    for c in cands:
        r = probe(c["name"])
        r.update({"name": c["name"], "in": c["in"], "out": c["out"]})
        results.append(r)
        print(f"{c['name']:<36} {r['status']:<12} {r['correct']}/{r['total']}", flush=True)
    if only:  # 合併：本次重跑的覆蓋舊結果，其餘保留
        fresh = {r["name"] for r in results}
        results = [r for r in results] + [v for k, v in prev.items() if k not in fresh]
    ranked = rank(results, load_prior())
    sel = ranked[0] if ranked else None
    out = {"at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
           "selected": sel["name"] if sel else None,
           "selected_score": f"{sel['correct']}/{sel['total']}" if sel else None,
           "top5": [r["name"] for r in ranked[:5]],
           "unavailable": sorted(r["name"] for r in results if r["status"] == "unavailable"),
           "quota_limited": sorted(r["name"] for r in results if r["status"] == "quota"),
           "results": results}
    # 官方標為最強/前沿（先驗 2）但未完整實測者 → 結論為暫定
    prior_now = load_prior()
    unresolved = sorted(r["name"] for r in results if prior_now.get(r["name"], 0) >= 2 and r["status"] != "ok")
    out["unresolved_strong"] = unresolved
    out["provisional"] = bool(unresolved) or not ranked
    if "--dry" not in argv:
        os.makedirs(STATE, exist_ok=True)
        json.dump(out, open(os.path.join(STATE, "selection.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps({k: out[k] for k in ("selected", "selected_score", "top5", "unavailable", "quota_limited")}, ensure_ascii=False, indent=1))
    return 0 if sel else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
