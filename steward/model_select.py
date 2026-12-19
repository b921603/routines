#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""C：steward 模型選擇（動態清單 → 強弱排序 → 1-shot 免費層可用性探測 → 寫入選定結果）。

統一委託 lib/gemini_selector.py（「免費層可用，可用的當中最強的那個」）：
- 金鑰僅從環境變數 GEMINI_API_KEY 讀取（經 HTTP header 傳送，絕不落檔或列印）。
- 自動過濾非文字推理模態與 steward/prior.json 標記 deprecated 之型號。
- 依能力強弱（gemini > gemma、版本/代別/等級/Gemma 參數量）由強到弱先對 `free_tier: false` 零 token 預跳過，
  再對其餘候選單發探測結構化 JSON，遇 400/403/404/429 立即快跳（無 65s 長睡），湊滿 top_k 顆即停。
- 輸出 steward/state/selection.json（相容 steward/fallback.py 與 podcast/gate.py）。

用法：GEMINI_API_KEY=... python3 steward/model_select.py [--limit N] [--top-k 5] [--probe-paid-only] [--dry]
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
STATE = os.path.join(HERE, "state")
PRIOR = os.path.join(HERE, "prior.json")
SEL_PATH = os.path.join(STATE, "selection.json")

if os.path.join(REPO, "lib") not in sys.path:
    sys.path.insert(0, os.path.join(REPO, "lib"))

import gemini_selector as GS  # noqa: E402


def _key():
    k = os.environ.get("GEMINI_API_KEY", "").strip()
    if not k:
        raise SystemExit("GEMINI_API_KEY 未設定（請由 GitHub Actions secrets 注入）")
    return k


def _merge_only_results(out, prev, prior_scores, prior_meta=None):
    """When STEWARD_ONLY probes a subset, merge with previous selection.json instead of clobbering."""
    if not isinstance(prev, dict):
        return out
    by_name = {r["name"]: r for r in (prev.get("results") or []) if isinstance(r, dict) and r.get("name")}
    for r in (out.get("results") or []):
        if isinstance(r, dict) and r.get("name"):
            by_name[r["name"]] = r
    merged_results = list(by_name.values())
    ranked_ok = sorted(
        [r["name"] for r in merged_results if r.get("status") == "ok" and not r.get("duplicate_of_version")],
        key=lambda n: GS.capability_score(n, prior_scores=prior_scores, prior_meta=prior_meta),
        reverse=True,
    )
    out = dict(out)
    out["results"] = merged_results
    out["available"] = ranked_ok
    out["top5"] = ranked_ok[:5]
    out["selected"] = ranked_ok[0] if ranked_ok else None
    out["provisional"] = out["selected"] is None
    reclassified = {
        r["name"] for r in merged_results
        if r.get("status") and r.get("status") != "unavailable"
    }
    out["unavailable"] = sorted(
        (set(prev.get("unavailable") or []) | set(out.get("unavailable") or []))
        - reclassified
    )
    out["quota_limited"] = sorted({r["name"] for r in merged_results if r.get("status") == "quota"})
    out["paid_only_skipped"] = sorted({r["name"] for r in merged_results if r.get("status") == "paid_only_skipped"})
    out["flaky"] = sorted({
        r["name"] for r in merged_results
        if r.get("status") not in ("ok", "unavailable", "quota", "paid_only_skipped")
    })
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Unified strongest-available free-tier Gemini selector")
    ap.add_argument("--limit", type=int, default=None, help="Max ranked candidates to probe")
    ap.add_argument("--top-k", type=int, default=5, help="Stop once top-k distinct available models confirmed")
    ap.add_argument("--probe-paid-only", action="store_true", help="Also probe models marked free_tier=false in prior.json")
    ap.add_argument("--dry", action="store_true", help="Do not write steward/state/selection.json")
    args = ap.parse_args(argv)

    key = _key()
    only_env = os.environ.get("STEWARD_ONLY", "").strip()
    only = [x.strip() for x in only_env.split(",") if x.strip()] if only_env else None

    out = GS.select_best(
        key,
        top_k=args.top_k,
        prior_path=PRIOR,
        limit=args.limit,
        only=only,
        skip_paid_only=not args.probe_paid_only,
        log=lambda m: print(m, flush=True),
    )

    if only and os.path.exists(SEL_PATH):
        try:
            with open(SEL_PATH, encoding="utf-8") as f:
                prev = json.load(f)
            prior_scores, _ = GS.load_prior(PRIOR)
            prior_meta = GS.load_prior_meta(PRIOR)
            out = _merge_only_results(out, prev, prior_scores, prior_meta=prior_meta)
        except Exception:
            pass

    if not args.dry:
        os.makedirs(STATE, exist_ok=True)
        with open(SEL_PATH, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)

    summary = {
        k: out.get(k)
        for k in ("selector_version", "selected", "top5", "unavailable", "quota_limited", "paid_only_skipped", "provisional")
    }
    print(json.dumps(summary, ensure_ascii=False, indent=1), flush=True)
    return 0 if out.get("selected") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
