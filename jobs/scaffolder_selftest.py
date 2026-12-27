#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scaffolder_selftest.py — P0 金絲雀：模板漂移防護（CI 在模板/生成器變更時必跑）

理念：onboard 把「產生 workflow」外包給 workflow——本測試保證**外包商本身**沒壞：
在沙箱裡用當前 ob 模組真跑一次雙模式生成（內部四重驗證隨行），再斷言不變量。
模板（ob_update.py / ob 兩 yml）任何改動若破壞生成假設 → 本測試紅 → 攔在 push 前。

用法：python3 jobs/scaffolder_selftest.py   （exit 0=PASS；需 pyflakes/pyyaml/requests）
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

JOBS = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(JOBS)
sys.path.insert(0, JOBS)

from onboard_podcast import FORBIDDEN  # noqa: E402

FAILS: list[str] = []


def check(cond: bool, msg: str) -> None:
    if cond:
        print("  ✓ %s" % msg)
    else:
        FAILS.append(msg)
        print("  ✗ %s" % msg)


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def build_sandbox(tmp: str) -> None:
    """複製生成器所需的最小輸入進沙箱（REPO 由 __file__ 推導＝沙箱根）。"""
    for rel in ("podcast/ob_update.py", "podcast/eudic_slots.py",
                "podcast/media_core.py",
                "podcast/slot_controller.py", "podcast/account_alloc.py",
                "lib/ntfy.py",
                ".github/workflows/ob-daily.yml",
                ".github/workflows/ob-backfill.yml",
                "policies/policies.json", "jobs/onboard_podcast.py"):
        dst = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(REPO, rel), dst)


def run_gen(tmp: str, mode: str, *, slug: str = "canary", show_name: str = "Canary Fixture",
            short_name: str = "CANARY", engine: str | None = None, lang: str = "en",
            routing_tier: str = "bulk", bucket_capacity: int = 100) -> int:
    cmd = [
        sys.executable, os.path.join(tmp, "jobs", "onboard_podcast.py"),
        "--slug", slug, "--show_name", show_name,
        "--rss", f"https://example.com/{slug}.xml",
        "--short_name", short_name, "--assigned_acct", "fleet6591",
        "--lang", lang, "--routing_tier", routing_tier,
        "--bucket_capacity", str(bucket_capacity),
        "--mode", mode,
    ]
    if engine:
        cmd += ["--engine", engine]
    r = subprocess.run(cmd, cwd=tmp, capture_output=True, text=True, timeout=180)
    sys.stdout.write(r.stdout)
    if r.returncode != 0:
        sys.stderr.write(r.stderr)
    return r.returncode


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="onboard_canary_")
    try:
        print("== 沙箱: %s" % tmp)
        build_sandbox(tmp)

        print("== Phase 2B routines (預設 fleet_v2 零複製配置模式) ==")
        rc_v2 = run_gen(
            tmp, "routines", slug="canary_v2", show_name="Canary V2 Show",
            short_name="Canary V2", lang="en", routing_tier="flagship", bucket_capacity=150,
        )
        check(rc_v2 == 0, "routines fleet_v2 生成+verify rc=0")
        cfg_v2_p = os.path.join(tmp, "shows", "en", "canary_v2", "config.json")
        check(os.path.exists(cfg_v2_p), "fleet_v2 產出 shows/en/canary_v2/config.json")
        check(not os.path.exists(os.path.join(tmp, "podcast", "canary_v2_update.py")),
              "fleet_v2 零程式碼複製（無 canary_v2_update.py）")
        check(not os.path.exists(os.path.join(tmp, ".github", "workflows", "canary_v2-daily.yml")),
              "fleet_v2 零新增 daily workflow（消滅 k=78 hour=24 溢位）")
        check(not os.path.exists(os.path.join(tmp, ".github", "workflows", "canary_v2-backfill.yml")),
              "fleet_v2 零新增 backfill workflow")
        if os.path.exists(cfg_v2_p):
            cfg_v2 = json.loads(read(cfg_v2_p))
            check(cfg_v2.get("engine") == "fleet_v2"
                  and cfg_v2.get("routing_tier") == "flagship"
                  and cfg_v2.get("bucket_capacity") == 150
                  and cfg_v2.get("assigned_acct") == "fleet6591",
                  "fleet_v2 config.json 含 engine=fleet_v2 / routing_tier / bucket_capacity / assigned_acct")
        pol_v2 = json.loads(read(os.path.join(tmp, "policies", "policies.json")))
        check(pol_v2["podcast"]["owners"].get("Canary V2 Show", {}).get("writer") == "podcast/fleet_engine.py",
              "fleet_v2 owners.writer 指向 podcast/fleet_engine.py")

        print("== legacy routines 生成（內含四重驗證，確保舊模板不漂移）==")
        rc1 = run_gen(tmp, "routines", engine="legacy")
        check(rc1 == 0, "routines legacy 生成+verify rc=0")

        print("== standalone 生成 ==")
        rc2 = run_gen(tmp, "standalone")
        check(rc2 == 0, "standalone 生成+verify rc=0")

        if rc_v2 != 0 or rc1 != 0 or rc2 != 0:
            print("FAIL: 生成失敗，中止後續斷言")
            return 1

        eng = read(os.path.join(tmp, "podcast", "canary_update.py"))
        daily = read(os.path.join(tmp, ".github",
                                  "workflows", "canary-daily.yml"))
        backf = read(os.path.join(tmp, ".github",
                                  "workflows", "canary-backfill.yml"))
        doc = read(os.path.join(tmp, "podcast", "ONBOARD-canary.md"))

        print("== P0-2 溯源 ==")
        check('GENERATED_FROM = "engine-template@' in eng,
              "引擎帶 GENERATED_FROM 溯源常數")
        check("# engine-template@" in daily and "# engine-template@" in backf,
              "兩 yml 帶溯源標頭")
        check("engine-template@" in doc, "手冊帶溯源行")

        print("== P0-3 錯峰＋P1 派發制（沙箱僅 ob-daily → slot=1 → daily 5 15）==")
        check('- cron: "5 15 * * *"' in daily,
              "daily 錯峰至 15:05Z（非模板 45 14）")
        check("schedule:" not in backf,
              "backfill 無排程（conductor 派發制）")
        check("workflow_dispatch:" in backf,
              "backfill 保留 workflow_dispatch")
        check('CHAIN_WORKFLOW: "fleet-conductor.yml"' in backf,
              "routines backfill 接力派發 fleet-conductor.yml（不繞過 conductor）")
        check('SELF_WORKFLOW: "canary-backfill.yml"' in backf,
              "routines backfill SELF_WORKFLOW 對齊自身 workflow")
        check('CHAIN_WORKFLOW: "canary-backfill.yml"' not in backf,
              "routines backfill 不直派自身")
        check('finishing_run_id' in backf,
              "routines backfill 接力傳遞 finishing_run_id 避開 conductor 自鎖競態")
        check("# 23:05 台北" in daily, "台北時區註解同步（15:05Z=23:05 台北）")

        print("== P2 sidecar（全艦重生＋預配帳配置真相源）==")
        sc = json.loads(read(os.path.join(tmp, "podcast",
                                          "canary_onboard.json")))
        check(sc.get("slug") == "canary" and sc.get("sha")
              and sc.get("slot") == 1 and sc.get("rss")
              and sc.get("assigned_acct") == "fleet6591"
              and sc.get("paused") is False,
              "sidecar 含 slug/sha/slot/rss/assigned_acct/paused=False")
        check(os.path.exists(os.path.join(tmp, "state", "ships", "canary.json")),
              "state/ships/canary.json 同步落盤")

        print("== group 安全查找與強制寫入守衛（消除 _find_ob_group 消去法）==")
        check("def _find_ob_group" not in eng and "len(unk) == 1" not in eng,
              "已徹底刪除危險 _find_ob_group 消去法")
        check('"9007fbda"' not in eng and '"de9abbba"' not in eng and '"87c5aed8"' not in eng,
              "無寫死 TFF/HTF/Bulwark 排除表")
        check("def _find_managed_group" in eng and "assert_writable_channel" in eng,
              "改用安全 _find_managed_group 與強制寫入守衛")

        print("== yml 步驟去 ob 化＋Stage 3 show_sort / media_core ==")
        check("preflight (" not in daily and "preflight (" not in backf,
              "無 preflight 步")
        check("jobs/show_sort.py --slug canary" in backf,
              "routines backfill 啟用泛化排序器 jobs/show_sort.py --slug canary")
        check("triage+notify" in daily and "triage+notify" in backf,
              "routines 保留 triage")
        check("tcp_bbr" in daily and "tcp_bbr" in backf,
              "生成 yml 繼承 TCP BBR")
        check('SERIES_NAME = "Canary Fixture"' in eng,
              "引擎帶規範 SERIES_NAME（series_anchor 對齊）")
        sa_daily = read(os.path.join(tmp, "_onboard", "canary",
                                     ".github", "workflows",
                                     "canary-daily.yml"))
        check("triage+notify" not in sa_daily, "standalone 已刪 triage")
        check(os.path.exists(os.path.join(tmp, "_onboard", "canary",
                                          ".github", "workflows",
                                          "canary-keepalive.yml")),
              "standalone 含 keepalive")
        check(os.path.exists(os.path.join(tmp, "_onboard", "canary",
                                          "lib", "ntfy.py")),
              "standalone 含 lib/ntfy.py")
        check(os.path.exists(os.path.join(tmp, "_onboard", "canary",
                                          "podcast", "media_core.py")),
              "standalone 含 podcast/media_core.py")
        check(os.path.exists(os.path.join(tmp, "_onboard", "canary",
                                          "podcast", "slot_controller.py")),
              "standalone 含 podcast/slot_controller.py")
        sa_backf = read(os.path.join(tmp, "_onboard", "canary",
                                     ".github", "workflows",
                                     "canary-backfill.yml"))
        check("sort channel" not in sa_backf, "standalone backfill 無 routines 專屬 sort 步")
        check('CHAIN_WORKFLOW: "canary-backfill.yml"' in sa_backf,
              "standalone backfill 接力自派 canary-backfill.yml")
        # 驗證 standalone 引擎確實載入自身的 _onboard/canary/lib/ntfy.py 與 podcast/slot_controller.py
        sa_root = os.path.join(tmp, "_onboard", "canary")
        sa_chk = subprocess.run(
            [sys.executable, "-c",
             "import os, sys; sys.path.insert(0, os.path.join(os.getcwd(), 'podcast')); "
             "import canary_update as m; "
             "assert m._NTFY is not None and m.SC is not None; "
             "p = os.path.abspath(m._NTFY.__file__); "
             "p2 = os.path.abspath(m.SC.__file__); "
             "assert p.startswith(os.path.abspath(os.getcwd())), p; "
             "assert p2.startswith(os.path.abspath(os.getcwd())), p2"],
            cwd=sa_root, capture_output=True, text=True, timeout=30)
        check(sa_chk.returncode == 0,
              "standalone 引擎載入自身打包的 lib/ntfy.py 與 podcast/slot_controller.py")
        check("SES.post" not in eng, "生成引擎絕不透過 SES.post 傳送 ntfy")
        check("Krista Tippett" not in eng, "生成引擎 CH_DESC 已替換（無 Krista Tippett 殘留）")
        m_cands = re.search(r"^CH_NAME_CANDS = (\[[^\n]+\])", eng, re.M)
        m_desc = re.search(r'^CH_DESC = ("(?:\\.|[^"\\])*")', eng, re.M)
        cands_ok = bool(m_cands) and all("搬運" not in x for x in json.loads(m_cands.group(1)))
        desc_ok = bool(m_desc) and "搬運" not in json.loads(m_desc.group(1))
        check(cands_ok and desc_ok, "生成引擎候選名與簡介不含 patrol 禁語「搬運」")

        print("== 手冊格式回歸（昨日 format bug 金絲雀）==")
        check("{name}" not in doc and "{slug}" not in doc and "{sha}" not in doc,
              "手冊無未渲染 placeholder")

        print("== policies 增補 ==")
        pol = json.loads(read(os.path.join(tmp, "policies",
                                           "policies.json")))
        check("Canary Fixture" in pol["podcast"]["owners"],
              "owners 含新節目")
        check(pol["podcast"]["owners"]["Canary Fixture"]["writer"]
              == "podcast/canary_update.py", "writer 指向生成引擎")
        pit = next((p for p in pol["pipeline"]["pits"]
                    if p.get("family") == "canary"), None)
        check(pit is not None and pit.get("mode") == "backlog",
              "pits 含新節目 backlog 坑位")
        check(pol["allocation"]["series_anchor"].get("Canary Fixture") == "fleet6591",
              "policies.allocation.series_anchor Day-0 鎖定預配帳號")
        check(("Eu" + "dic") not in doc and "\u6b50\u8def" not in doc, "上線手冊保持低調去品牌化")

        print("== 殘留掃描獨立複驗（不信任生成器自驗）==")
        bad = []
        for rel, txt in (("engine", eng), ("daily", daily),
                         ("backfill", backf)):
            for tok in FORBIDDEN:
                if tok in txt:
                    bad.append("%s:%r" % (rel, tok))
            if re.search(r"\bob\b", txt):
                bad.append("%s:bare-ob" % rel)
        check(not bad, "零殘留（%s）" % (bad or "clean"))

        if FAILS:
            print("\nFAIL (%d):" % len(FAILS))
            for f in FAILS:
                print("  - %s" % f)
            return 1
        print("\nPASS — 模板→生成鏈全部不變量成立")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
