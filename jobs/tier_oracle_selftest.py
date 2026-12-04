#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tier_oracle_selftest — tier oracle v1 考核（2026-12-04 用戶裁 (a) 全建）

KPI（達標線）：
  K1 單元斷言通過率 100%（N/N）
  K2 失敗注入 6/6：malformed／退化／覆蓋缺欄／API敗／指紋失效／對帳觸發
  K3 降級等價：L1 全滅 → 排序與選型 ≡ legacy
  K4 成本：L1≤1通/週期、快取0通、指紋變必重算、節點集⊆{model_probe,tier_oracle}
  K5 L3 評分確定性：代碼比對（含大小寫/空白/缺欄）
  K6 lint（pyflakes）／K7 活體 patrol demo＝另測
全程 mock LLM/HTTP——零網路、零金錢。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import types

_JOBS = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_JOBS)
sys.path.insert(0, os.path.join(_REPO, "podcast"))

import gate  # noqa: E402

# —— 測試 harness ——
RESULTS: list[tuple[str, bool, str]] = []


def check(tag: str, cond: bool, detail: str = "") -> None:
    RESULTS.append((tag, bool(cond), detail))
    print(("  ✓ " if cond else "  ✗ ") + tag + (" — " + detail if detail and not cond else ""))


LOGS: list[str] = []
NTFY: list[tuple] = []
gate.log = lambda m: LOGS.append(str(m))
gate.ntfy = lambda t, b, p=3: NTFY.append((t, b, p))
gate.time.sleep = lambda s: None          # 測試內永不真睡


class LLMRouter:
    """按 node/model 路由 mock _llm_call；記錄呼叫供 K4 斷言。"""

    def __init__(self):
        self.calls: list[dict] = []
        self.l1_queue: list[tuple[bool, str]] = []   # tier_oracle 依序出隊
        self.probe_dead: set[str] = set()            # 永久死
        self.probe_answers: dict[str, list] = {}     # 每模型階梯答案
        self.transient_once: set[str] = set()        # 首 probe 瞬時 429

    def __call__(self, key, model, prompt, probe=False, node="llm",
                 schema=None):
        self.calls.append({"model": model, "node": node, "probe": probe,
                           "schema": schema, "prompt": prompt})
        if node == "tier_oracle":
            if not self.l1_queue:
                return False, "http500:queue-empty"
            return self.l1_queue.pop(0)
        if node == "model_probe":
            if model in self.probe_dead:
                return False, "http404:not found"
            if model in self.transient_once:
                self.transient_once.discard(model)
                return False, "http429:rate"
            answers = self.probe_answers.get(model, ["B", "10", "大"])
            body = json.dumps({"ok": True, "model": model,
                               "answers": answers})
            return True, body
        return False, "unexpected-node:" + node


ROUTER = LLMRouter()
gate._llm_call = ROUTER

ROSTER = [
    ("gemini-4-carbon", "Gemini 4 Carbon",
     "Our strongest reasoning model for hard problems"),
    ("gemini-4-hydrogen", "Gemini 4 Hydrogen",
     "Fast and cost-efficient for everyday tasks"),
    ("gemini-3.8-flash", "Gemini 3.8 Flash",
     "Our most intelligent Flash model for agents"),
    ("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite",
     "Fastest, lowest-cost model for high-throughput"),
    ("gemini-3.1-pro-preview", "Gemini 3.1 Pro Preview",
     "Our latest SOTA reasoning model"),
    ("gemini-2.5-flash", "Gemini 2.5 Flash",
     "Hybrid reasoning model for at-scale usage"),
]


def roster(extra=None):
    items = [{"name": "models/" + i, "displayName": d, "description": desc,
              "supportedGenerationMethods": ["generateContent"]}
             for i, d, desc in (extra or ROSTER)]
    return items


def fresh_router():
    ROUTER.calls.clear()
    ROUTER.l1_queue.clear()
    ROUTER.probe_dead.clear()
    ROUTER.probe_answers.clear()
    ROUTER.transient_once.clear()


def stub_get(data):
    def _get(url, timeout=30):
        return types.SimpleNamespace(status_code=200,
                                     json=lambda: {"models": data})
    gate.requests = types.SimpleNamespace(get=_get)


GOOD_L1 = json.dumps([
    {"model": "gemini-4-carbon", "tier": "top"},
    {"model": "gemini-4-hydrogen", "tier": "lite"},
    {"model": "gemini-3.8-flash", "tier": "top"},
    {"model": "gemini-3.5-flash-lite", "tier": "lite"},
    {"model": "gemini-3.1-pro-preview", "tier": "top"},
    {"model": "gemini-2.5-flash", "tier": "mid"},
])


def main() -> int:
    cfg = gate._tier_cfg()
    qs = cfg["qs"]

    # ── K5：L3 評分確定性 ─────────────────────────────────
    print("== K5 L3 評分（代碼比對，無 LLM 裁判）==")
    check("K5-1 全對 3/3", gate._grade(qs, ["B", "10", "大"]) == 3)
    check("K5-2 全錯 0/3", gate._grade(qs, ["A", "9", "小"]) == 0)
    check("K5-3 部分對 2/3", gate._grade(qs, ["b", "10", "小"]) == 2)
    check("K5-4 大小寫/空白正規化",
          gate._grade(qs, [" B ", "10 ", " 大"]) == 3)
    check("K5-5 答案欄缺短→該題 0",
          gate._grade(qs, ["B"]) == 1)
    check("K5-6 無題→None（舊 probe 語意）", gate._grade(None, []) is None)

    # ── 指紋 ──────────────────────────────────────────────
    print("== 指紋（K2 支柱）==")
    r1 = roster()
    fp1 = gate._fingerprint(r1)
    check("fp-1 穩定（同名冊同指紋）", fp1 == gate._fingerprint(roster()))
    r2 = roster(extra=ROSTER + [("gemini-4-neon", "Gemini 4 Neon",
                                 "sits between hydrogen and carbon")])
    check("fp-2 名冊變→指紋變", gate._fingerprint(r2) != fp1)

    # ── K2 注入：L1 出口四連驗證 ──────────────────────────
    print("== K2 失敗注入（L1 出口驗證）==")
    gs: dict = {}
    stub_get(r1)
    # K2-1 malformed JSON ×2 → None
    fresh_router()
    ROUTER.l1_queue = [(True, "not-json{{"), (True, "still-bad")]
    out = gate._tier_by_description(r1, "k", "gemini-4-carbon", fp1, gs)
    check("K2-1 malformed JSON → None（降級）", out is None)
    # K2-2 退化：全同標籤 → None
    fresh_router()
    deg = json.dumps([{"model": m["name"].replace("models/", ""),
                       "tier": "top"} for m in r1])
    ROUTER.l1_queue = [(True, deg), (True, deg)]
    out = gate._tier_by_description(r1, "k", "gemini-4-carbon", fp1, gs)
    check("K2-2 退化全同層 → None", out is None)
    # K2-3 覆蓋率缺欄 → None
    fresh_router()
    partial = json.dumps([{"model": "gemini-4-carbon", "tier": "top"}])
    ROUTER.l1_queue = [(True, partial), (True, partial)]
    out = gate._tier_by_description(r1, "k", "gemini-4-carbon", fp1, gs)
    check("K2-3 覆蓋率缺欄 → None", out is None)
    # K2-4 API 敗 ×2 → None 且誠實計數
    fresh_router()
    n_before = (gs.get("llm_calls") or {"n": 0}).get("n", 0)
    ROUTER.l1_queue = [(False, "http500"), (False, "http429")]
    out = gate._tier_by_description(r1, "k", "gemini-4-carbon", fp1, gs)
    n_after = (gs.get("llm_calls") or {"n": 0}).get("n", 0)
    check("K2-4 API 敗 → None", out is None)
    check("K4-4 L1 失敗也誠實計數 +2", n_after - n_before == 2,
          "delta=%d" % (n_after - n_before))
    # K2-5 合法輸出 → 寫快取（成功才寫，防投毒）
    fresh_router()
    gs2: dict = {}
    ROUTER.l1_queue = [(True, GOOD_L1)]
    out = gate._tier_by_description(r1, "k", "gemini-4-carbon", fp1, gs2)
    check("K2-5 合法輸出 → tiers+快取", out is not None
          and gs2.get("tier_fp") == fp1
          and gs2.get("tier_map") == out
          and gs2.get("tier_model") == "gemini-4-carbon")
    # K2-10 L1 回顯 models/ 前綴 → 正規化後仍過
    fresh_router()
    gs2a: dict = {}
    prefixed = json.dumps([{"model": "models/" + i["model"],
                            "tier": i["tier"]} for i in json.loads(GOOD_L1)])
    ROUTER.l1_queue = [(True, prefixed)]
    out = gate._tier_by_description(r1, "k", "gemini-4-carbon", fp1, gs2a)
    check("K2-10 models/ 前綴回顯 → 正規化通過",
          out is not None and "gemini-4-carbon" in out)
    # K2-11 混合非法標籤（非退化）→ 枚舉驗證擋下
    fresh_router()
    gs2b: dict = {}
    bad_labels = json.dumps([{"model": "gemini-4-carbon", "tier": "top"},
                             {"model": "gemini-4-hydrogen", "tier": "strong"},
                             {"model": "gemini-3.8-flash", "tier": "lite"},
                             {"model": "gemini-3.5-flash-lite", "tier": "lite"},
                             {"model": "gemini-3.1-pro-preview", "tier": "top"},
                             {"model": "gemini-2.5-flash", "tier": "mid"}])
    ROUTER.l1_queue = [(True, bad_labels), (True, bad_labels)]
    out = gate._tier_by_description(r1, "k", "gemini-4-carbon", fp1, gs2b)
    check("K2-11 混合非法標籤 → None（枚舉驗證）", out is None)
    # K2-13 模態道（EXCL）不進 L1 roster——只分層選型候選（活體 run1 教訓）
    fresh_router()
    gs2d: dict = {}
    r_mod = roster(extra=ROSTER + [
        ("gemini-omni-1.2-flash", "Gemini Omni Flash",
         "video generation model")])
    ROUTER.l1_queue = [(True, GOOD_L1)]   # GOOD_L1 只覆蓋6候選；omni 被 EXCL
    out = gate._tier_by_description(r_mod, "k", "gemini-4-carbon",
                                    gate._fingerprint(r_mod), gs2d)
    l1_prompt = next(c["prompt"] for c in ROUTER.calls
                     if c["node"] == "tier_oracle")
    check("K2-13 EXCL 模態不進 L1 roster（prompt 無 omni、驗證過）",
          out is not None and "omni" not in l1_prompt
          and "gemini-omni-1.2-flash" not in l1_prompt)
    check("K2-14 prompt 帶 era_hint＋知識授權（run3 修正）",
          "era_hint" in l1_prompt and "知識" in l1_prompt)

    # K4-7 解析級 retry：第1發壞、第2發好 → 成功（恰2通）
    fresh_router()
    gs2c: dict = {}
    ROUTER.l1_queue = [(True, "oops-not-json"), (True, GOOD_L1)]
    out = gate._tier_by_description(r1, "k", "gemini-4-carbon", fp1, gs2c)
    n_l1 = len([c for c in ROUTER.calls if c["node"] == "tier_oracle"])
    check("K4-7 L1 retry：壞→好，第2發救回（2通）",
          out is not None and n_l1 == 2, "n=%d" % n_l1)

    # ── K3：legacy 等價 ───────────────────────────────────
    print("== K3 降級等價（tiers=None ≡ 舊 name-score）==")
    legacy = gate._rank_models(r1)
    expect = ["gemini-4-carbon", "gemini-4-hydrogen", "gemini-3.8-flash",
              "gemini-3.5-flash-lite", "gemini-3.1-pro-preview",
              "gemini-2.5-flash"]
    check("K3-1 tiers=None 序 ≡ legacy 手算序", legacy == expect,
          "got=%s" % legacy)
    tiers_good = json.loads(GOOD_L1 and json.dumps(
        {i["model"]: i["tier"] for i in json.loads(GOOD_L1)}))
    fusion = gate._rank_models(r1, tiers_good)
    check("K1-1 複合序：top 層先於 mid/lite（壓過 legacy 分）",
          fusion == ["gemini-4-carbon", "gemini-3.8-flash",
                     "gemini-3.1-pro-preview", "gemini-2.5-flash",
                     "gemini-4-hydrogen", "gemini-3.5-flash-lite"],
          "got=%s" % fusion)
    inv = gate._rank_models(r1, {"gemini-4-hydrogen": "top",
                                 "gemini-4-carbon": "lite"})
    check("K1-2 層優先於 legacy 分數（倒掛測試）",
          inv.index("gemini-4-hydrogen") < inv.index("gemini-4-carbon"),
          "got=%s" % inv)

    # ── K2/K4：probe 併階梯（零增量）＋ schema ────────────
    print("== K4 成本＋probe 併階梯 ==")
    fresh_router()
    ok, err, sc = gate._probe_ok("k", "gemini-4-carbon", qs)
    call = ROUTER.calls[-1]
    check("K4-5 帶題 probe：schema 含 answers、prompt 含題目",
          ok and sc == 3 and call["node"] == "model_probe"
          and (call["schema"] or {}).get("properties", {}).get("answers")
          and "9.11" in call["prompt"])
    fresh_router()
    ok, err, sc = gate._probe_ok("k", "gemini-4-carbon", None)
    check("K5-7 無題 probe：score=None、schema=None（=舊語意）",
          ok and sc is None and ROUTER.calls[-1]["schema"] is None)

    # ── 全鏈：_llm_model ──────────────────────────────────
    print("== 全鏈 _llm_model（bootstrap→L1→複合→仲裁→對帳）==")
    # 20：bootstrap（無 prev）→ 首活即 parser，且節點集合法
    fresh_router()
    stub_get(r1)
    ROUTER.l1_queue = [(True, GOOD_L1)]
    gs3: dict = {}
    pick = gate._llm_model("k", gs3)
    nodes = {c["node"] for c in ROUTER.calls}
    l1_calls = [c for c in ROUTER.calls if c["node"] == "tier_oracle"]
    check("K1-3 全鏈選型成功", pick is not None, "pick=%s" % pick)
    check("K4-1 L1 每週期恰 1 通", len(l1_calls) == 1,
          "n=%d" % len(l1_calls))
    check("K4-6 節點集 ⊆ {model_probe, tier_oracle}（無額外呼叫）",
          nodes <= {"model_probe", "tier_oracle"}, "nodes=%s" % nodes)
    check("K1-4 選型＝top 層高分者（carbon 或 3.8-flash）",
          pick in ("gemini-4-carbon", "gemini-3.8-flash"), "pick=%s" % pick)
    # 21：同層仲裁——分數決定
    fresh_router()
    ROUTER.l1_queue = [(True, GOOD_L1)]
    ROUTER.probe_answers = {"gemini-4-carbon": ["A", "9", "小"],   # top 0分
                            "gemini-3.8-flash": ["B", "10", "大"],  # top 3分
                            "gemini-3.1-pro-preview": ["B", "10", "大"]}
    gs3["llm_model_at"] = 0   # 強制重發現；tier 快取同指紋→命中（0 次 L1）
    pick2 = gate._llm_model("k", gs3)
    check("K1-5 同層仲裁：L3 分數高者勝",
          pick2 == "gemini-3.8-flash", "pick=%s" % pick2)
    check("K4-2 快取命中週期 L1 增量 0 通",
          len([c for c in ROUTER.calls if c["node"] == "tier_oracle"]) == 0,
          "n=%d" % len([c for c in ROUTER.calls
                        if c["node"] == "tier_oracle"]))
    # 22：指紋變 → 必重算
    fresh_router()
    r_new = roster(extra=ROSTER + [("gemini-4-neon", "Gemini 4 Neon",
                                    "mid-tier model between others")])
    stub_get(r_new)
    ROUTER.l1_queue = [(True, json.dumps(
        [{"model": m["name"].replace("models/", ""),
          "tier": "mid" if "neon" in m["name"] else
          ("top" if "carbon" in m["name"] else "lite")}
         for m in r_new]))]
    gs3["llm_model_at"] = 0
    gate._llm_model("k", gs3)
    check("K2-6 指紋變 → L1 重算（新週期 1 通）",
          len([c for c in ROUTER.calls if c["node"] == "tier_oracle"]) == 1
          and gs3.get("tier_fp") == gate._fingerprint(r_new),
          "fp=%s" % gs3.get("tier_fp"))

    # 23：L1 全滅 → legacy 降級選型（≡ 舊行為：首活）
    fresh_router()
    stub_get(r1)
    ROUTER.l1_queue = [(False, "http500"), (False, "http500")]
    gs5: dict = {}
    pick4 = gate._llm_model("k", gs5)
    check("K3-2 L1 全滅 → legacy 首活仍選出",
          pick4 == "gemini-4-carbon", "pick=%s" % pick4)
    check("K3-3 L1 全滅 → 不寫 tier 快取（防投毒）",
          "tier_map" not in gs5)
    # 24：全死 → None
    fresh_router()
    ROUTER.probe_dead = {m for m, _, _ in ROSTER}
    gs6: dict = {}
    pick5 = gate._llm_model("k", gs6)
    check("K2-7 全滅 → None（上層降級人類）", pick5 is None)

    # 25：prev 在名冊 → 直接用（不 bootstrap probe）
    fresh_router()
    stub_get(r1)
    ROUTER.l1_queue = [(True, GOOD_L1)]
    gs7: dict = {"llm_model": "gemini-3.1-pro-preview", "llm_model_at": 0}
    gate._llm_model("k", gs7)
    first = ROUTER.calls[0] if ROUTER.calls else {}
    check("K1-6 三層降級①：prev 在名冊 → L1 首發（零 bootstrap probe）",
          first.get("node") == "tier_oracle",
          "first=%s" % first.get("node"))

    # 26：瞬時 429 → 退避重試（4 輪機制只在「該輪全無活的」時觸發——
    # 讓 carbon 是唯一非死候選才測得到；prev-in-roster 跳過 bootstrap）
    fresh_router()
    stub_get(r1)
    ROUTER.l1_queue = [(False, "http500"), (False, "http500")]  # L1 敗→legacy
    ROUTER.transient_once = {"gemini-4-carbon"}
    ROUTER.probe_dead = {m for m, _, _ in ROSTER if m != "gemini-4-carbon"}
    gs8: dict = {"llm_model": "gemini-4-carbon", "llm_model_at": 0}
    pick6 = gate._llm_model("k", gs8)
    check("K1-7 瞬時 429 → 次輪重試成功（4 輪機制未破）",
          pick6 == "gemini-4-carbon", "pick=%s" % pick6)

    # 27：對帳（宣稱 top 行為墊底 + 非 top 領先 → ntfy 一次/指紋）
    print("== 對帳（行為優先）==")
    fresh_router()
    NTFY.clear()
    gs9: dict = {"llm_model_at": 0}   # 沿用 gs3 快取？gs3 fp 已變——重建：
    gs9 = {"tier_fp": gate._fingerprint(r1),
           "tier_map": json.loads(json.dumps(tiers_good)),
           "llm_model_at": 0}
    stub_get(r1)
    ROUTER.probe_answers = {"gemini-4-carbon": ["A", "9", "小"],   # top→0
                            "gemini-3.8-flash": ["A", "9", "小"],   # top→0
                            "gemini-3.1-pro-preview": ["A", "9", "小"],
                            "gemini-2.5-flash": ["B", "10", "大"],  # mid→3
                            "gemini-4-hydrogen": ["B", "10", "大"]}
    gate._llm_model("k", gs9)
    check("K2-8 對帳觸發：宣稱top低分+非top高分 → ntfy 1 次",
          len(NTFY) == 1 and "對帳異常" in NTFY[0][0], "ntfy=%s" % NTFY)
    # 同指紋再跑 → 不再吵
    NTFY.clear()
    gs9["llm_model_at"] = 0
    gate._llm_model("k", gs9)
    check("K2-9 對帳 guard：同指紋只報一次", len(NTFY) == 0,
          "ntfy=%s" % NTFY)

    # 27b：同週期自癒——prev 解析器失敗 → 換人重試（不等 7 天 TTL）
    fresh_router()
    stub_get(r1)
    ROUTER.probe_dead = {"gemini-2.5-flash"}      # prev 已死
    ROUTER.l1_queue = [(False, "http404:dead"),    # prev L1 第1發
                       (False, "http404:dead"),    # 第2發
                       (True, GOOD_L1)]           # 換人後第1發即好
    gs10: dict = {"llm_model": "gemini-2.5-flash", "llm_model_at": 0}
    pick7 = gate._llm_model("k", gs10)
    n_l1 = len([c for c in ROUTER.calls if c["node"] == "tier_oracle"])
    check("K2-12 prev 解析失敗 → 同週期換人自癒（3通、寫快取）",
          pick7 is not None and gs10.get("tier_map") is not None
          and n_l1 == 3, "pick=%s n_l1=%d" % (pick7, n_l1))

    # ── fail-loud：政策缺欄 ───────────────────────────────
    print("== fail-loud（政策升格一致性）==")
    bad_pol = {"pipeline": {"gate": {}}}
    with tempfile.NamedTemporaryFile("w", suffix=".json",
                                     delete=False) as f:
        json.dump(bad_pol, f)
        bad_path = f.name
    orig_pol = gate.POL
    gate.POL = bad_path
    try:
        gate._tier_cfg()
        check("K1-8 缺 tier_oracle → SystemExit", False)
    except SystemExit as e:
        check("K1-8 缺 tier_oracle → SystemExit",
              "tier_oracle" in str(e))
    finally:
        gate.POL = orig_pol
        os.unlink(bad_path)

    # ── KPI 總表 ─────────────────────────────────────────
    total = len(RESULTS)
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    k2 = [t for t, _, _ in RESULTS if t.startswith("K2")]
    k2_ok = sum(1 for t, ok, _ in RESULTS if t.startswith("K2") and ok)
    k3 = [t for t, _, _ in RESULTS if t.startswith("K3")]
    k3_ok = sum(1 for t, ok, _ in RESULTS if t.startswith("K3") and ok)
    k4 = [t for t, _, _ in RESULTS if t.startswith("K4")]
    k4_ok = sum(1 for t, ok, _ in RESULTS if t.startswith("K4") and ok)
    k5 = [t for t, _, _ in RESULTS if t.startswith("K5")]
    k5_ok = sum(1 for t, ok, _ in RESULTS if t.startswith("K5") and ok)
    print("\n== KPI 總表 ==")
    print("K1 斷言: %d/%d" % (passed, total))
    print("K2 失敗注入: %d/%d" % (k2_ok, len(k2)))
    print("K3 降級等價: %d/%d" % (k3_ok, len(k3)))
    print("K4 成本: %d/%d" % (k4_ok, len(k4)))
    print("K5 確定性評分: %d/%d" % (k5_ok, len(k5)))
    if passed == total:
        print("\nPASS — tier oracle v1 全指標達標 (%d/%d = 100%%)"
              % (passed, total))
        return 0
    print("\nFAIL — %d/%d (%.0f%%)" % (passed, total,
                                       100.0 * passed / total))
    return 1


if __name__ == "__main__":
    sys.exit(main())
