#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/shift_guard.py — 丟班守衛（11-27 用戶問：丟班怎麼辦、會否永遠停擺）。

GitHub schedule 高載會直接丟班（11-26 丟 4 班、11-27 丟 07:30 班實證）。
本守衛掛 housekeeping（4 班/日）：ob 補完未竟且最後一班 >4.5h 無 run 起跑
→ 自動 dispatch 補班＋ntfy；否則靜默（班表健康）。
防重：已有 queued/in_progress 的 ob-backfill run → 不補。
"""
import os, sys, time, json, calendar, glob
# Windows runner（cron.yml runs-on windows-latest）主控台預設 cp1252——
# 中文 log 會 UnicodeEncodeError（#36/#37 兩炸點：ob-pit.json 讀入＋stdout 寫出）
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
import requests

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_LIB = os.path.join(_REPO, "lib")
if _LIB not in sys.path:
    sys.path.insert(0, _LIB)
import ntfy as _NTFY  # noqa: E402

API = "https://api.github.com"
REPO = os.environ.get("GITHUB_REPOSITORY", "")
TOKEN = os.environ.get("GH_TOKEN", "")
NTFY = os.environ.get("NTFY_URL", "")
WF = "ob-backfill.yml"
STALE_H = 4.5          # 班距 3h＋50% 容忍（GitHub 延遲 15-60 分常態）
CONDUCTOR_WF = "fleet-conductor.yml"
CONDUCTOR_STALE_H = 6.0   # 3h 班距 ×2（逾 6h 無班且有生成船待補 → 自動補派）


def gh(path, method="GET", **kw):
    h = {"Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github+json"}
    r = requests.request(method, f"{API}{path}", headers=h, timeout=30, **kw)
    return r


def log(m):
    print(f"[shift-guard] {m}", flush=True)


def _active_sidecar_backlogs():
    """Return list of (slug, true_missing) for onboarded sidecar ships still needing backfill."""
    out = []
    pattern = os.path.join(_REPO, "podcast", "*_onboard.json")
    for p in sorted(glob.glob(pattern)):
        slug = os.path.basename(p)[:-len("_onboard.json")]
        pit_path = os.path.join(_REPO, "trail", f"{slug}-pit.json")
        if not os.path.exists(pit_path):
            continue
        try:
            with open(pit_path, encoding="utf-8") as f:
                pit = json.load(f)
            miss = pit.get("true_missing")
            if isinstance(miss, int) and not isinstance(miss, bool) and miss > 0:
                out.append((slug, miss))
        except Exception:
            continue
    return out


def _fetch_runs(wf_name):
    try:
        r = gh(f"/repos/{REPO}/actions/workflows/{wf_name}/runs?per_page=10")
        if r.status_code != 200:
            log(f"查詢 {wf_name} runs 失敗: HTTP {r.status_code}")
            return None
        return (r.json() or {}).get("workflow_runs", [])
    except Exception as ex:
        log(f"查詢 {wf_name} runs 異常: {type(ex).__name__} {str(ex)[:80]}")
        return None


def guard_ob():
    pit_path = os.path.join(_REPO, "trail", "ob-pit.json")
    pit = {}
    if os.path.exists(pit_path):
        try:
            with open(pit_path, encoding="utf-8") as f:
                pit = json.load(f) or {}
        except Exception:
            pit = {}
    if pit.get("status") == "complete" and pit.get("true_missing", 0) == 0:
        log("ob 補完已竟——OB 守衛休息")
        return True, False
    runs = _fetch_runs(WF)
    if not runs:
        log("無法取得 ob-backfill run 清單——下輪再查")
        return True, False
    live = [r for r in runs if r["status"] in ("queued", "in_progress", "pending")]
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    last_started = max((r.get("run_started_at") or r["created_at"]) for r in runs)
    age_h = (time.time() - calendar.timegm(time.strptime(last_started, fmt))) / 3600.0
    log(f"last run started {last_started}（{age_h:.1f}h 前）｜live runs: {len(live)}")
    if live:
        log("已有班在動/排隊——不補")
        return True, False
    if age_h < STALE_H:
        log("班表健康（<4.5h）——靜默")
        return True, False
    # 補班
    try:
        r = gh(f"/repos/{REPO}/actions/workflows/{WF}/dispatches", method="POST",
               json={"ref": "main"})
        ok = r.status_code == 204
        code = r.status_code
    except Exception as ex:
        log(f"ob-backfill 補班 dispatch 異常: {type(ex).__name__} {str(ex)[:80]}")
        ok, code = False, 0
    log(f"丟班偵測（{age_h:.1f}h 無班）→ 補班 dispatch: HTTP {code} {'✓' if ok else '✗'}")
    url = NTFY or os.environ.get("NTFY_URL", "")
    if url:
        _NTFY.send(
            "ob drain 丟班守衛",
            f"偵測 {age_h:.1f}h 無班（GitHub 丟班）→ 已自動補班。",
            prio=3,
            tags=["alarm_clock"],
            url=url,
            log=log,
            timeout=20,
        )
    return ok, True


def guard_conductor():
    """Guard fleet-conductor.yml when any onboarded sidecar ship has true_missing > 0."""
    pending = _active_sidecar_backlogs()
    if not pending:
        return True, False
    runs = _fetch_runs(CONDUCTOR_WF)
    if not runs:
        log("無法取得 fleet-conductor run 清單——下輪再查")
        return True, False
    live = [r for r in runs if r["status"] in ("queued", "in_progress", "pending")]
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    last_started = max((r.get("run_started_at") or r["created_at"]) for r in runs)
    age_h = (time.time() - calendar.timegm(time.strptime(last_started, fmt))) / 3600.0
    log(f"conductor last started {last_started}（{age_h:.1f}h 前）｜live={len(live)}｜pending={pending}")
    if live or age_h < CONDUCTOR_STALE_H:
        return True, False
    try:
        r = gh(f"/repos/{REPO}/actions/workflows/{CONDUCTOR_WF}/dispatches", method="POST",
               json={"ref": "main"})
        ok = r.status_code == 204
        code = r.status_code
    except Exception as ex:
        log(f"conductor 補派 dispatch 異常: {type(ex).__name__} {str(ex)[:80]}")
        ok, code = False, 0
    log(f"conductor 丟班偵測（{age_h:.1f}h 無班）→ 補派 dispatch: HTTP {code} {'✓' if ok else '✗'}")
    url = NTFY or os.environ.get("NTFY_URL", "")
    if url:
        ships = "、".join(f"{s}({m})" for s, m in pending)
        _NTFY.send(
            "fleet-conductor 丟班守衛",
            f"偵測 {age_h:.1f}h 無班且艦隊尚有待補（{ships}）→ 已自動補派 fleet-conductor。",
            prio=3,
            tags=["alarm_clock"],
            url=url,
            log=log,
            timeout=20,
        )
    return ok, True


def main():
    ok_ob, disp_ob = guard_ob()
    ok_cond, disp_cond = guard_conductor()
    if not (ok_ob and ok_cond):
        sys.exit(1)
    if disp_ob or disp_cond:
        sys.exit(0)


if __name__ == "__main__":
    main()
