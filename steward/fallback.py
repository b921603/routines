"""C：steward 下線防崩潰（回退鏈）。零網路可測；呼叫端注入 call(model, prompt)->text。

規則
- 候選鏈 = selection.json 的 selected，其後 top5（去重）；已標 unavailable 者略過。
- 404 / 403 / 400（模型下線、停用、不支援）→ 跳過該模型，並在本次結果標記。
- 429 → 指數退避重試（最多 3 次）；仍失敗 → 換下一個模型。
- 5xx / 逾時 → 同上，但不計入 unavailable。
- 全部失敗 → 回傳 None（呼叫端必須視為「本輪無提案」，不得改 policies.json）＋ 告警文字。
- 任何錯誤都不拋出到上層以外的副作用；金鑰不出現在日誌。
"""
import json, os, time

HERE = os.path.dirname(os.path.abspath(__file__))
SELECTION = os.path.join(HERE, "state", "selection.json")
DEAD_CODES = {400, 403, 404}
RETRY_CODES = {429, 500, 502, 503, 504}


class CallError(Exception):
    def __init__(self, code, msg=""):
        super().__init__(f"{code} {msg}")
        self.code = code


def chain(selection=None, path=SELECTION):
    """→ 依序候選模型清單（不含 unavailable）。"""
    if selection is None:
        with open(path, encoding="utf-8") as f:
            selection = json.load(f)
    seen, out = set(), []
    unavail = set(selection.get("unavailable") or [])
    for m in [selection.get("selected")] + list(selection.get("top5") or []):
        if m and m not in seen and m not in unavail:
            seen.add(m)
            out.append(m)
    return out


def call_with_fallback(prompt, call, models, *, sleep=time.sleep, retries=3, base=20):
    """call(model, prompt)->str，失敗時 raise CallError(code)。
    → (text|None, report)；report 含 used、skipped（下線）、failed（其他）與 alert。"""
    report = {"used": None, "skipped_unavailable": [], "failed": [], "alert": None}
    for m in models:
        attempt = 0
        while True:
            try:
                text = call(m, prompt)
                report["used"] = m
                return text, report
            except CallError as e:
                if e.code in DEAD_CODES:
                    report["skipped_unavailable"].append(m)
                    break
                if e.code in RETRY_CODES and attempt < retries:
                    sleep(base * (2 ** attempt))
                    attempt += 1
                    continue
                report["failed"].append({"model": m, "code": e.code})
                break
            except Exception as e:  # 逾時、連線等
                if attempt < retries:
                    sleep(base * (2 ** attempt))
                    attempt += 1
                    continue
                report["failed"].append({"model": m, "code": type(e).__name__})
                break
    report["alert"] = ("steward 全部候選模型失敗（本輪無提案，policies.json 未更動）："
                       f"下線 {report['skipped_unavailable']} ／ 失敗 {report['failed']}")
    return None, report
