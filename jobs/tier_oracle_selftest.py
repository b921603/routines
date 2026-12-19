#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tier_oracle_selftest.py — Unified Gemini Model Selector & Gate offline self-test.

Replaces the legacy Tier Oracle L1/L3/era_hint test harness with full offline
verification of lib/gemini_selector.py + podcast/gate.py ("免費層可用，可用的當中最強的那個"):
  1. Zero hardcoded model IDs in gate.py & lib/gemini_selector.py
  2. Capability ranking (Gemini 4 codenames, 3.x Pro > Flash > Flash-Lite, Gemma param sizes,
     -latest aliases, deprecated drop from prior.json, NO [:10] truncation)
  3. 1-shot JSON probe validation + fast-skip 400/403/404/429 without long sleeps
  4. Early stop once top_k available models are confirmed
  5. selection.json fresh read + stale TTL expiry + gate.py 404/429 live fallback
  6. Key scrubbing (no API key in URL query string or error strings)

Usage: python3 jobs/tier_oracle_selftest.py   (exit 0 = PASS)
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys
import tempfile
import types
from unittest import mock

_JOBS = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_JOBS)
for _sub in ("lib", "podcast", "steward"):
    _p = os.path.join(_REPO, _sub)
    if _p not in sys.path:
        sys.path.insert(0, _p)

import gemini_selector as GS  # noqa: E402
import gate  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(tag: str, cond: bool, detail: str = "") -> None:
    RESULTS.append((tag, bool(cond), detail))
    print(("  ✓ " if cond else "  ✗ ") + tag + (" — " + detail if detail and not cond else ""))


def _m(name: str, methods=("generateContent",), disp: str = "") -> dict:
    return {"name": "models/" + name, "displayName": disp or name,
            "supportedGenerationMethods": list(methods)}


def main() -> int:
    print("== 1. 靜態與政策衛生 ==")
    gate_src = open(os.path.join(_REPO, "podcast", "gate.py"), encoding="utf-8").read()
    sel_src = open(os.path.join(_REPO, "lib", "gemini_selector.py"), encoding="utf-8").read()
    pol = json.load(open(os.path.join(_REPO, "policies", "policies.json"), encoding="utf-8"))
    check("S1 gate.py 無寫死 gemini-<數字> 型號", not re.search(r"['\"]gemini-\d", gate_src))
    check("S2 gemini_selector.py 無寫死 gemini-<數字> 型號", not re.search(r"['\"]gemini-\d", sel_src))
    check("S3 gate.py 不走 URL ?key= 傳金鑰", "?key=" not in gate_src)
    check("S4 policies.json 移除死模型 gemini-4-argon / gemini-2.0-flash",
          "gemini-4-argon" not in json.dumps(pol) and "gemini-2.0-flash" not in json.dumps(pol))
    check("S5 policies.json 宣告最強免費層統一策略",
          pol["pipeline"]["gate"].get("model_selector", {}).get("strategy") == "strongest_available_free_tier")

    print("== 2. 能力強弱排序（無 [:10] 截斷、無 argon 字典序偏置）==")
    roster = [
        _m("gemini-4-argon"), _m("gemini-4-carbon"), _m("gemini-4-neon"), _m("gemini-4-hydrogen"),
        _m("gemini-3.8-flash"), _m("gemini-3.7-flash"), _m("gemini-3.6-flash"), _m("gemini-3.5-flash"),
        _m("gemini-3.5-flash-lite"), _m("gemini-3.1-pro-preview"), _m("gemini-3.1-flash-lite"),
        _m("gemini-3.1-flash-lite-preview"), _m("gemini-flash-lite-latest"), _m("gemini-pro-latest"),
        _m("gemini-2.5-pro"), _m("gemini-3-pro-image"), _m("gemini-4-live"), _m("lyria-3.5"),
        _m("gemma-4-31b-it"), _m("gemma-4-26b-a4b-it"), _m("gemma-3-12b-it"),
    ]
    ranked = GS.rank_candidates(
        roster,
        prior_scores={"gemini-4-carbon": 2, "gemini-4-neon": 2, "gemini-4-hydrogen": 1},
        deprecated={"gemini-4-argon", "gemini-2.5-pro"},
    )
    check("R1 排除 deprecated（argon / 2.5-pro）與非文字模態（image / live / lyria）",
          all(x not in ranked for x in ("gemini-4-argon", "gemini-2.5-pro", "gemini-3-pro-image", "gemini-4-live", "lyria-3.5")),
          str(ranked))
    check("R2 Gemini 4 排序：carbon > neon > hydrogen",
          ranked[:3] == ["gemini-4-carbon", "gemini-4-neon", "gemini-4-hydrogen"], str(ranked[:5]))
    check("R3 3.1-pro-preview 強於 3.5-flash-lite",
          ranked.index("gemini-3.1-pro-preview") < ranked.index("gemini-3.5-flash-lite"))
    check("R4 3.5-flash-lite 強於 3.1-flash-lite 強於 3.1-flash-lite-preview",
          ranked.index("gemini-3.5-flash-lite") < ranked.index("gemini-3.1-flash-lite") < ranked.index("gemini-3.1-flash-lite-preview"))
    check("R5 Gemini 優於 Gemma，且 Gemma 依版本與參數量 31b > 26b-a4b > 12b",
          ranked.index("gemini-3.1-flash-lite-preview") < ranked.index("gemma-4-31b-it")
          < ranked.index("gemma-4-26b-a4b-it") < ranked.index("gemma-3-12b-it"))
    check("R6 保留全部候選（>10 顆，無 [:10] 截斷）", len(ranked) > 10, f"len={len(ranked)}")

    print("== 3. 1-shot 免費層探測（快跳 400/403/404/429、無長睡、滿 3 顆早停）==")
    probed: list[str] = []
    sleeps: list[float] = []
    avail = {"gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.1-flash-lite-preview", "gemma-4-31b-it"}

    def fake_get(url, headers, timeout):
        return 200, {"models": roster}

    def fake_post(url, headers, body, timeout):
        m = url.split("/models/")[1].split(":")[0]
        probed.append(m)
        if m == "gemini-3.6-flash":
            return 404, {"error": {"message": "not found"}}
        if m == "gemini-3.7-flash":
            return 403, {"error": {"message": "forbidden"}}
        if m in avail:
            return 200, {"modelVersion": m, "candidates": [{"finishReason": "STOP",
                         "content": {"parts": [{"text": '{"ok": true}'}]}}]}
        return 429, {"error": {"message": "quota"}}

    with tempfile.TemporaryDirectory() as d:
        pf = os.path.join(d, "prior.json")
        json.dump({"scores": {"gemini-4-carbon": 2},
                   "evidence": {"gemini-4-argon": {"deprecated": True}}}, open(pf, "w"))
        sel = GS.select_best("FAKE_KEY", top_k=3, pace_s=0.1, prior_path=pf,
                             http_get=fake_get, http_post=fake_post,
                             sleep=lambda s: sleeps.append(s))

    check("P1 選出免費層可用最強模型 gemini-3.5-flash-lite",
          sel["selected"] == "gemini-3.5-flash-lite", str(sel["selected"]))
    check("P2 top5 依序收錄前 3 顆可用並提早停止（未探 Gemma）",
          sel["top5"] == ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.1-flash-lite-preview"]
          and "gemma-4-31b-it" not in probed, str(sel["top5"]))
    check("P3 429 / 404 / 403 快跳無 65s 長睡", all(s < 5 for s in sleeps), str(sleeps))
    check("P4 正確歸類 unavailable 與 quota_limited",
          "gemini-3.6-flash" in sel["unavailable"] and "gemini-3.7-flash" in sel["unavailable"]
          and "gemini-4-carbon" in sel["quota_limited"])

    # P5: 0-token pre-skip for prior.models[m].free_tier is False (true/None/unlisted still probed)
    probed_p5: list[str] = []

    def fake_post_p5(url, headers, body, timeout):
        m = url.split("/models/")[1].split(":")[0]
        probed_p5.append(m)
        return 200, {"modelVersion": m, "candidates": [{"finishReason": "STOP",
                     "content": {"parts": [{"text": '{"ok": true}'}]}}]}

    with tempfile.TemporaryDirectory() as d:
        pf5 = os.path.join(d, "prior.json")
        with open(pf5, "w", encoding="utf-8") as f5:
            json.dump({
                "models": {
                    "gemini-4-carbon": {"gen": 4.0, "price_band": "frontier", "free_tier": False},
                    "gemini-4-hydrogen": {"gen": 4.0, "price_band": "mid", "free_tier": True},
                    "gemini-helium": {"gen": 4.0, "price_band": "mid", "free_tier": None},
                }
            }, f5)
        mini = [_m("gemini-4-carbon"), _m("gemini-helium"), _m("gemini-4-hydrogen")]
        sel_p5 = GS.select_best(
            "FAKE_KEY", top_k=3, pace_s=0.1, prior_path=pf5,
            http_get=lambda u, h, t: (200, {"models": mini}),
            http_post=fake_post_p5, sleep=lambda _: None,
        )
    p5_by_name = {r["name"]: r for r in sel_p5["results"]}
    check("P5 free_tier=false 零 token 預跳過（true/None 照常探測、不混入 quota_limited）",
          "gemini-4-carbon" not in probed_p5
          and "gemini-helium" in probed_p5 and "gemini-4-hydrogen" in probed_p5
          and p5_by_name["gemini-4-carbon"]["status"] == "paid_only_skipped"
          and p5_by_name["gemini-4-carbon"]["http"] == 0
          and "gemini-4-carbon" in sel_p5["paid_only_skipped"]
          and "gemini-4-carbon" not in sel_p5["quota_limited"],
          f"probed={probed_p5} res={p5_by_name.get('gemini-4-carbon')}")

    print("== 4. gate.py 接線與 404/429 自動回退 ==")
    gate.log = lambda m: None
    gate.ntfy = lambda *a, **k: None
    gate.time.sleep = lambda _: None
    with mock.patch.object(gate.requests, "get",
                           return_value=types.SimpleNamespace(status_code=200, json=lambda: {"models": roster})), \
         mock.patch.object(gate.GS, "selection_chain", return_value=["gemini-3.5-flash-lite"]), \
         mock.patch.object(gate, "_probe_ok") as pm:
        gs: dict = {}
        got = gate._llm_model("FAKE_KEY", gs)
        check("G1 gate 優先沿用新鮮 selection.json（0 探測呼叫）",
              got == "gemini-3.5-flash-lite" and pm.call_count == 0)

    # Simulate 429 on top candidate during live fallback
    with mock.patch.object(gate.requests, "get",
                           return_value=types.SimpleNamespace(status_code=200, json=lambda: {"models": [
                               _m("gemini-4-carbon"), _m("gemini-3.5-flash-lite")]})), \
         mock.patch.object(gate.GS, "selection_chain", return_value=[]), \
         mock.patch.object(gate, "_probe_ok", side_effect=lambda k, m: (True, "") if m == "gemini-3.5-flash-lite" else (False, "http429")):
        gs2: dict = {}
        got2 = gate._llm_model("FAKE_KEY", gs2, force_live=True)
        check("G2 gate 429/404 即時滑落次強可用模型", got2 == "gemini-3.5-flash-lite")

    # Key scrubbing check
    scrubbed = GS.scrub_key("err AIzaSyDummySecretKeyValue1234567890 end", "MY_EXPLICIT_KEY")
    check("K1 金鑰脫敏（不洩漏 AIza* 或明文 key）", "AIza" not in scrubbed and "[REDACTED]" in scrubbed)

    # Stale selection check
    with tempfile.TemporaryDirectory() as d:
        sp = os.path.join(d, "sel.json")
        old_ts = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=9)).isoformat()
        json.dump({"at": old_ts, "selected": "gemini-3.5-flash-lite", "top5": ["gemini-3.5-flash-lite"]}, open(sp, "w"))
        check("K2 過期 selection.json（>7 天）自動作廢", GS.load_selection(sp, max_age_days=7) is None)

    fails = [t for t, ok, _ in RESULTS if not ok]
    print(f"\n== 結果: {len(RESULTS) - len(fails)}/{len(RESULTS)} PASS ==")
    if fails:
        print("FAILED:", fails)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
