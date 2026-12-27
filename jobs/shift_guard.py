#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/shift_guard.py — 丟班守衛（OB backfill + fleet-conductor + 每週 sweep）。

GitHub schedule 高載會直接丟班：
- guard_ob: ob 補完未竟且最後一班 >4.5h 無 run 起跑 → 自動補派 ob-backfill.yml
- guard_conductor: 生成船（非 paused）有 true_missing>0 或首跑缺 pit 檔且 >6h 無班 → 補派 fleet-conductor.yml
- guard_sweep: 每週海選 discover.yml 最近成功距今 >8 天 → 自動補派 discover.yml
"""
import os, sys, time, json, calendar, glob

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
STALE_H = 4.5             # 班距 3h＋50% 容忍
CONDUCTOR_WF = "fleet-conductor.yml"
CONDUCTOR_STALE_H = 6.0   # 3h 班距 ×2
FLEET_BACKFILL_WF = "fleet-backfill.yml"
FLEET_BACKFILL_STALE_H = 3.0
SWEEP_WF = "discover.yml"
SWEEP_STALE_DAYS = 8.0    # 每週海選逾 8 天無成功執行即自動補派


def gh(path, method="GET", **kw):
    h = {"Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github+json"}
    r = requests.request(method, f"{API}{path}", headers=h, timeout=30, **kw)
    return r


def log(m):
    print(f"[shift-guard] {m}", flush=True)


def _paused_families():
    pol_p = os.path.join(_REPO, "policies", "policies.json")
    paused = set()
    try:
        if os.path.exists(pol_p):
            pol = json.load(open(pol_p, encoding="utf-8"))
            for p in ((pol.get("pipeline") or {}).get("pits") or []):
                if isinstance(p, dict) and p.get("status") == "paused" and p.get("family"):
                    paused.add(str(p["family"]))
    except Exception:
        pass
    return paused


def _show_engine_for(slug):
    for p in sorted(glob.glob(os.path.join(_REPO, "shows", "*", slug, "config.json"))):
        try:
            d = json.load(open(p, encoding="utf-8"))
            if isinstance(d, dict) and d.get("engine"):
                return str(d["engine"])
        except Exception:
            pass
    return "legacy"


def _active_sidecar_backlogs():
    """Return list of (slug, true_missing) for active (non-paused) legacy onboarded sidecar ships."""
    out = []
    paused_fams = _paused_families()
    pattern = os.path.join(_REPO, "podcast", "*_onboard.json")
    for p in sorted(glob.glob(pattern)):
        slug = os.path.basename(p)[:-len("_onboard.json")]
        if slug in paused_fams:
            continue
        try:
            with open(p, encoding="utf-8") as f:
                sc = json.load(f)
            if isinstance(sc, dict) and sc.get("paused"):
                continue
        except Exception:
            sc = {}
        eng = (sc.get("engine") if isinstance(sc, dict) else None) or _show_engine_for(slug)
        if eng == "fleet_v2":
            continue
        pit_path = os.path.join(_REPO, "trail", f"{slug}-pit.json")
        if not os.path.exists(pit_path):
            # Only treat missing pit as Day-0 crash if sidecar explicitly marks onboarded/generated
            if isinstance(sc, dict) and sc.get("generated_at"):
                out.append((slug, 9999))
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


def _active_fleet_v2_backlogs():
    """Return list of (slug, true_missing) for active non-paused fleet_v2 shows with backlog."""
    out = []
    paused_fams = _paused_families()
    for p in sorted(glob.glob(os.path.join(_REPO, "shows", "*", "*", "config.json"))):
        try:
            cfg = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(cfg, dict) or cfg.get("paused"):
            continue
        if str(cfg.get("engine") or "").strip().lower() != "fleet_v2":
            continue
        slug = str(cfg.get("slug") or "").strip().lower()
        if not slug or slug in paused_fams:
            continue
        pit_path = os.path.join(_REPO, "trail", f"{slug}-pit.json")
        if not os.path.exists(pit_path):
            out.append((slug, 9999))
            continue
        try:
            pit = json.load(open(pit_path, encoding="utf-8"))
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
    """Guard fleet-conductor.yml when any active onboarded sidecar ship has backlog."""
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


def guard_sweep():
    """Guard weekly discover.yml: dispatch catch-up if last successful run > 8 days ago."""
    wf_path = os.path.join(_REPO, ".github", "workflows", SWEEP_WF)
    if not os.path.exists(wf_path):
        return True, False
    runs = _fetch_runs(SWEEP_WF)
    if runs is None:
        log("無法取得 discover.yml run 清單——下輪再查")
        return True, False
    live = [r for r in runs if r.get("status") in ("queued", "in_progress", "pending")]
    if live:
        log("sweep 已有班在動/排隊——不補")
        return True, False
    ok_runs = [r for r in runs if r.get("status") == "completed" and r.get("conclusion") == "success"]
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    if ok_runs:
        last_ok = max((r.get("run_started_at") or r["created_at"]) for r in ok_runs)
        age_d = (time.time() - calendar.timegm(time.strptime(last_ok, fmt))) / 86400.0
    else:
        age_d = SWEEP_STALE_DAYS + 1.0
    log(f"sweep last success age={age_d:.1f}d (threshold={SWEEP_STALE_DAYS}d)")
    if age_d <= SWEEP_STALE_DAYS:
        return True, False
    try:
        r = gh(f"/repos/{REPO}/actions/workflows/{SWEEP_WF}/dispatches", method="POST",
               json={"ref": "main"})
        ok = r.status_code == 204
        code = r.status_code
    except Exception as ex:
        log(f"sweep 補派 dispatch 異常: {type(ex).__name__} {str(ex)[:80]}")
        ok, code = False, 0
    log(f"sweep 週排程漏班（{age_d:.1f}d 無成功）→ 補派 dispatch: HTTP {code} {'✓' if ok else '✗'}")
    url = NTFY or os.environ.get("NTFY_URL", "")
    if url:
        _NTFY.send(
            "每週海選 sweep 漏班守衛",
            f"偵測 discover.yml 已 {age_d:.1f} 天無成功執行（門檻 {int(SWEEP_STALE_DAYS)} 天）→ 已自動補派。",
            prio=3,
            tags=["alarm_clock"],
            url=url,
            log=log,
            timeout=20,
        )
    return ok, True


def guard_fleet_backfill():
    """Guard centralized fleet-backfill.yml when any active fleet_v2 show has backlog."""
    pending = _active_fleet_v2_backlogs()
    if not pending:
        return True, False
    if not os.path.exists(os.path.join(_REPO, ".github", "workflows", FLEET_BACKFILL_WF)):
        return True, False
    runs = _fetch_runs(FLEET_BACKFILL_WF)
    if not runs:
        return True, False
    live = [r for r in runs if r["status"] in ("queued", "in_progress", "pending")]
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    last_started = max((r.get("run_started_at") or r["created_at"]) for r in runs)
    age_h = (time.time() - calendar.timegm(time.strptime(last_started, fmt))) / 3600.0
    if live or age_h < FLEET_BACKFILL_STALE_H:
        return True, False
    try:
        r = gh(f"/repos/{REPO}/actions/workflows/{FLEET_BACKFILL_WF}/dispatches", method="POST",
               json={"ref": "main"})
        ok = r.status_code == 204
    except Exception:
        ok = False
    log(f"fleet-backfill 丟班補派 ({age_h:.1f}h 無班, pending={pending}): {'✓' if ok else '✗'}")
    return ok, True


def main():
    ok_ob, disp_ob = guard_ob()
    ok_cond, disp_cond = guard_conductor()
    ok_fb, disp_fb = guard_fleet_backfill()
    ok_sw, disp_sw = guard_sweep()
    if not (ok_ob and ok_cond and ok_fb and ok_sw):
        sys.exit(1)
    if disp_ob or disp_cond or disp_fb or disp_sw:
        sys.exit(0)


if __name__ == "__main__":
    main()
