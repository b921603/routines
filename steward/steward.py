"""C：policy steward 骨架（提案→來源驗證→佇列→人工確認→套用；每次修正留紀錄）。

- 模型只產出「提案」JSON；不直接寫 policies.json。
- 驗證：每筆事實必須有 source_url 與 quote；來源頁面 GET 後必須能找到 quote（正規化空白後）。
  找不到 → 退回（rejected），不進佇列。
- 佇列：steward/queue.json。只有 apply(...) 在人工確認旗標下才改 policies.json，
  並把被取代的舊值寫入 steward/corrections.jsonl（可追溯、可回滾）。
"""
import json, os, re, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
QUEUE = os.path.join(HERE, "queue.json")
CORR = os.path.join(HERE, "corrections.jsonl")


def _norm(s):
    return re.sub(r"\s+", " ", s or "").strip().lower()


def verify_fact(fact, fetch):
    """fetch(url)->str。回傳 (ok: bool, reason: str)。"""
    for k in ("path", "value", "source_url", "quote"):
        if not fact.get(k):
            return False, f"缺欄位 {k}"
    if not fact["source_url"].startswith("https://"):
        return False, "來源非 https"
    try:
        page = fetch(fact["source_url"])
    except Exception as e:
        return False, f"來源取得失敗 {type(e).__name__}"
    if _norm(fact["quote"]) not in _norm(page):
        return False, "引文不在來源頁面中"
    return True, "ok"


def triage(proposal, fetch):
    accepted, rejected = [], []
    for f in proposal.get("facts", []):
        ok, why = verify_fact(f, fetch)
        (accepted if ok else rejected).append({**f, "reason": why})
    return accepted, rejected


def enqueue(accepted, path=QUEUE):
    q = json.load(open(path)) if os.path.exists(path) else []
    stamp = datetime.datetime.utcnow().isoformat() + "Z"
    q += [{**a, "queued_at": stamp, "status": "pending_review"} for a in accepted]
    json.dump(q, open(path, "w"), ensure_ascii=False, indent=1)
    return len(q)


def apply_item(policies, item, confirmed_by, corr_path=CORR):
    """人工確認後才呼叫。item.path 形如 'pacing.waf_ms'。舊值寫入 corrections。"""
    if not confirmed_by:
        raise PermissionError("未人工確認，拒絕套用")
    cur, keys = policies, item["path"].split(".")
    for k in keys[:-1]:
        cur = cur[k]
    old = cur.get(keys[-1])
    cur[keys[-1]] = item["value"]
    rec = {"at": datetime.datetime.utcnow().isoformat() + "Z", "path": item["path"],
           "old": old, "new": item["value"], "source_url": item["source_url"],
           "confirmed_by": confirmed_by, "corrects": item.get("corrects")}
    with open(corr_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec
