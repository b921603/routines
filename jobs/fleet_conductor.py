#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fleet_conductor.py — P1/Stage #2 艦隊分帳調度員：per-account backfill 派發制

管轄：`.github/workflows/*-backfill.yml` 中**無 schedule** 的船（有 schedule＝自營，
如 ob——只計入該帳號負載，不碰其排程）。backlog 訊號＝`trail/{slug}-pit.json` 的 `true_missing`。

Stage #2 分帳並行準入政策（取代舊全域 K=2/3）：
  · 每隻目標平台帳號擁有獨立 5 槽位池（main 與 fleet6591 互不干擾），且新版背壓引擎單船即可吃滿 5/5 槽
  · per-account admission：每帳獨立允許 PER_ACCOUNT_LIMIT=1 條全速填坑線並跑
    （例：main 跑 ob-backfill 時，fleet6591 同時滿速跑新船，雙帳 10 槽全速並進）
  · 同帳號內按 backlog 降序派發；同船 10 分鐘冷卻（防 API 登記延遲重派）
  · 擁塞：任一待派船所屬帳號滿載持續 1h → ntfy 減速告警（rate-limited 每 6h 一次）
  · 停滯：pit updated_at>14 天且 true_missing>0 → 每週 ntfy 一次/船
  · 任何失敗不擋排程（exit 0；告警走 ntfy），state 由 workflow keep 提交

用法：python3 jobs/fleet_conductor.py [--dry-run]
env  ：GH_TOKEN（actions:write）、NTFY_URL、GITHUB_REPOSITORY
"""

from __future__ import annotations

import calendar
import glob
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

_JOBS = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_JOBS)
for _p in (_JOBS, os.path.join(_REPO, "lib"), os.path.join(_REPO, "podcast")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ntfy as _NTFY  # noqa: E402


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def ntfy(title, body, prio=3):
    _NTFY.send(title, body, prio=prio, tags=["podcast"], log=log)


STATE = os.path.join(_REPO, "state", "conductor-state.json")
PER_ACCOUNT_LIMIT = int(os.environ.get("CONDUCTOR_PER_ACCT_MAX") or "1")
COOLDOWN_S = 600
STALL_DAYS = 14
CONGESTION_S = 3600
CONGESTION_NTFY_GAP = 6 * 3600
_BUCKET_RE = re.compile(r"\s*#?\d{3,4}-\d{3,4}\s*$")


def _norm_series(name: str) -> str:
    return _BUCKET_RE.sub("", str(name or "")).strip()


def _read_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:                                        # noqa: BLE001
        return default


def api(method, url, token, body=None):
    req = urllib.request.Request(
        url, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": "Bearer " + token,
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")
    except Exception as ex:                                  # noqa: BLE001
        return 0, {"message": str(ex)[:150]}


def load_state() -> dict:
    return _read_json(STATE, {}) or {}


def save_state(st: dict) -> None:
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)


def pit_backlog(slug: str):
    """回 (true_missing, updated_at_iso) 或 (None, None)。"""
    p = os.path.join(_REPO, "trail", "%s-pit.json" % slug)
    d = _read_json(p)
    if not isinstance(d, dict):
        return None, None
    return d.get("true_missing"), d.get("updated_at") or ""


def resolve_ship_account(
    slug: str,
    repo_root: str | None = None,
    policies: dict | None = None,
    acct_state: dict | None = None,
) -> str:
    """解析節目船隻歸屬之目標平台帳號（離線讀 policies + channel_accounts + sidecar + trail）。"""
    root = repo_root or _REPO
    pol = policies if policies is not None else (_read_json(os.path.join(root, "policies", "policies.json"), {}) or {})
    st = acct_state if acct_state is not None else (_read_json(os.path.join(root, "state", "channel_accounts.json"), {}) or {})
    alloc = (pol.get("allocation") or {}) if isinstance(pol, dict) else {}

    # 1) 取得規範節目名與 sidecar 預配帳號（sidecar 優先，次取 policies.pipeline.pits）
    series_name = ""
    sc = _read_json(os.path.join(root, "podcast", "%s_onboard.json" % slug))
    if isinstance(sc, dict):
        if sc.get("assigned_acct"):
            return str(sc["assigned_acct"])
        series_name = (sc.get("name") or "").strip()
    if not series_name and isinstance(pol, dict):
        for p in ((pol.get("pipeline") or {}).get("pits") or []):
            if isinstance(p, dict) and p.get("family") == slug:
                series_name = (p.get("search") or p.get("prefix") or "").strip()
                break

    # 2) series_anchor（policies 宣告優先，次取 state.series_anchor）
    if series_name:
        normed = _norm_series(series_name)
        for anchor_map in (alloc.get("series_anchor") or {}, (st.get("series_anchor") or {}) if isinstance(st, dict) else {}):
            if not isinstance(anchor_map, dict):
                continue
            hit = anchor_map.get(series_name) or (anchor_map.get(normed) if normed else None)
            if isinstance(hit, str) and hit and not hit.startswith("_"):
                return hit

    # 3) 由 trail/{slug}_channels.json 或 trail/{slug}_channel.json 反查 state.channels
    ch_map = (st.get("channels") or {}) if isinstance(st, dict) else {}
    if isinstance(ch_map, dict):
        cids = []
        chs_data = _read_json(os.path.join(root, "trail", "%s_channels.json" % slug))
        if isinstance(chs_data, list):
            for x in chs_data:
                if isinstance(x, dict) and x.get("cid"):
                    cids.append(x["cid"])
        ch_one = _read_json(os.path.join(root, "trail", "%s_channel.json" % slug))
        if isinstance(ch_one, dict) and ch_one.get("cid"):
            cids.append(ch_one["cid"])
        for cid in cids:
            info = ch_map.get(cid)
            if isinstance(info, dict) and info.get("acct"):
                return str(info["acct"])
        # 4) state.channels 中 source == slug（排除 test）
        for info in ch_map.values():
            if not isinstance(info, dict):
                continue
            src = (info.get("source") or "").strip().lower()
            if src == slug.lower() and src != "test" and info.get("acct"):
                return str(info["acct"])

    # 5) 預設：ob 屬 main 存量帳；其餘新船歸屬 allocation.default_new（預設 fleet6591）
    if slug == "ob":
        return "main"
    default_new = alloc.get("default_new")
    if isinstance(default_new, str) and default_new:
        return default_new
    return "main" if alloc.get("main_admits_new") else "fleet6591"


def plan_per_account_dispatches(
    all_wf_accts: list[tuple[str, str]],
    active_by_wf: dict[str, int],
    scored_candidates: list[tuple[int, str, str, str]],
    per_acct_limit: int = 1,
):
    """純函式分帳準入排程：每帳獨立允許 per_acct_limit 條全速填坑線。
    回傳 (picks, load_by_acct, free_by_acct, congested_accts)。"""
    limit = max(1, int(per_acct_limit))
    load_by_acct: dict[str, int] = {}
    for wf, acct in all_wf_accts:
        load_by_acct[acct] = load_by_acct.get(acct, 0) + int(active_by_wf.get(wf, 0))

    free_by_acct: dict[str, int] = {}
    for acct, ld in load_by_acct.items():
        free_by_acct[acct] = max(0, limit - ld)

    picks = []
    congested_accts = set()
    rem = dict(free_by_acct)
    for missing, slug, wf, acct in sorted(scored_candidates, reverse=True):
        if acct not in rem:
            load_by_acct.setdefault(acct, 0)
            rem[acct] = limit
            free_by_acct[acct] = limit
        if rem[acct] > 0:
            picks.append((missing, slug, wf, acct))
            rem[acct] -= 1
        elif load_by_acct.get(acct, 0) >= limit:
            congested_accts.add(acct)
    return picks, load_by_acct, free_by_acct, sorted(congested_accts)


def in_progress_count(wf_file: str, token: str, repo: str, ignore_run_id: str = "") -> int:
    """回傳指定 workflow 當前 in_progress + queued 執行數。
    若提供 ignore_run_id（接力即將結束的呼叫者 run_id），排除該筆以避免自鎖競態。"""
    total = 0
    ign = str(ignore_run_id or "").strip()
    for status in ("in_progress", "queued"):
        per_page = 10 if ign else 1
        st, d = api("GET",
                    "https://api.github.com/repos/%s/actions/workflows/%s/runs"
                    "?status=%s&per_page=%d" % (repo, wf_file, status, per_page), token)
        if st != 200:
            log("  %s 查詢失敗 %s: http%s %s"
                % (status, wf_file, st, str(d.get("message"))[:80]))
            continue
        if ign and isinstance(d.get("workflow_runs"), list):
            runs = d["workflow_runs"]
            cnt = int(d.get("total_count") or len(runs))
            if any(str(r.get("id") or "") == ign for r in runs):
                cnt = max(0, cnt - 1)
            total += cnt
        else:
            total += int(d.get("total_count") or 0)
    return total


def _show_config(slug: str, repo_root: str | None = None) -> dict:
    root = repo_root or _REPO
    for p in sorted(glob.glob(os.path.join(root, "shows", "*", slug, "config.json"))):
        d = _read_json(p)
        if isinstance(d, dict):
            return d
    return {}


def should_query_workflow_api(
    slug: str,
    *,
    is_paused: bool = False,
    true_missing=None,
    engine: str = "legacy",
) -> bool:
    """Skip remote GitHub API queries for paused, complete (true_missing==0), or fleet_v2 ships."""
    if is_paused:
        return False
    if engine == "fleet_v2":
        return False
    if isinstance(true_missing, int) and not isinstance(true_missing, bool) and true_missing == 0:
        return False
    return True


def main() -> int:
    dry = "--dry-run" in sys.argv[1:]
    token = os.environ.get("GH_TOKEN") or ""
    repo = os.environ.get("GITHUB_REPOSITORY") or ""
    if not token or not repo:
        log("fleet_conductor: 缺 GH_TOKEN/GITHUB_REPOSITORY——skip")
        return 0

    st = load_state()
    now = time.time()
    cd = st.get("cooldown") or {}
    stall = st.get("stall_ntfy") or {}
    policies = _read_json(os.path.join(_REPO, "policies", "policies.json"), {}) or {}
    acct_state = _read_json(os.path.join(_REPO, "state", "channel_accounts.json"), {}) or {}

    # 發現：全部 *-backfill.yml（跳過 paused / 已完坑 true_missing==0 / fleet_v2 船隻的遠端 GitHub API 查詢）
    paused_fams = {
        str(p.get("family"))
        for p in ((policies.get("pipeline") or {}).get("pits") or [])
        if isinstance(p, dict) and p.get("status") == "paused" and p.get("family")
    }
    candidates, all_wf_accts = [], []
    pit_cache: dict[str, tuple] = {}
    skipped_api = 0
    for path in sorted(glob.glob(os.path.join(
            _REPO, ".github", "workflows", "*-backfill.yml"))):
        wf = os.path.basename(path)
        if wf in ("fleet-backfill.yml", "podcast-backfill.yml"):
            continue
        slug = wf[:-len("-backfill.yml")]
        show_cfg = _show_config(slug, _REPO)
        sc_path = os.path.join(_REPO, "podcast", "%s_onboard.json" % slug)
        sc = _read_json(sc_path, {}) or {}
        is_paused = bool(sc.get("paused") or show_cfg.get("paused") or slug in paused_fams)
        engine = str(show_cfg.get("engine") or sc.get("engine") or "legacy")
        missing, updated = pit_backlog(slug)
        pit_cache[slug] = (missing, updated)
        if not should_query_workflow_api(slug, is_paused=is_paused, true_missing=missing, engine=engine):
            skipped_api += 1
            continue
        acct = resolve_ship_account(slug, _REPO, policies=policies, acct_state=acct_state)
        all_wf_accts.append((wf, acct))
        try:
            txt = open(path, encoding="utf-8").read()
        except Exception:
            continue
        if re.search(r"^\s*schedule:", txt, re.M):
            continue                                          # 自營排程船（ob）→ load only
        if not os.path.exists(sc_path) and not show_cfg:
            continue
        candidates.append((slug, wf, acct))

    finishing_run_id = (os.environ.get("FINISHING_RUN_ID") or "").strip()
    active_by_wf = {
        wf: in_progress_count(wf, token, repo, ignore_run_id=finishing_run_id)
        for wf, _a in all_wf_accts
    }
    load_total = sum(active_by_wf.values())
    log("fleet_conductor: backfill workflows=%d (skipped_api=%d) candidates=%d load_total=%d%s"
        % (len(all_wf_accts), skipped_api, len(candidates), load_total,
           f" ignore_run={finishing_run_id}" if finishing_run_id else ""))

    # 候選評分：backlog 降序、跑動中/冷卻中剔除；新上艦未產 pit JSON → missing=9999 自癒首跑
    scored = []
    total_backlog = 0
    for slug, wf, acct in candidates:
        missing, updated = pit_cache.get(slug, pit_backlog(slug))
        if missing is None:
            missing, updated = 9999, ""                       # Day-0 首跑崩潰自癒保護
        if isinstance(missing, bool) or missing <= 0:
            continue
        total_backlog += missing
        try:
            age_d = (now - calendar.timegm(time.strptime(
                updated[:19], "%Y-%m-%dT%H:%M:%S"))) / 86400
        except Exception:                                    # noqa: BLE001
            age_d = 0
        if age_d > STALL_DAYS and \
                now - float(stall.get(slug) or 0) > 7 * 86400:
            ntfy("backfill 停滯告警：%s" % slug,
                 "pit %d 天未更新且 true_missing=%d——conductor 每3h會再試，"
                 "若持續請查引擎" % (round(age_d), missing), 4)
            stall[slug] = now
        if active_by_wf.get(wf, 0) > 0:
            continue
        if now - float(cd.get(slug) or 0) < COOLDOWN_S:
            continue
        scored.append((missing, slug, wf, acct))

    picks, load_by_acct, free_by_acct, congested_accts = plan_per_account_dispatches(
        all_wf_accts, active_by_wf, scored, per_acct_limit=PER_ACCOUNT_LIMIT
    )
    log("fleet_conductor: backlog_total=%d per_acct_limit=%d load_by_acct=%s free_by_acct=%s picks=%s"
        % (total_backlog, PER_ACCOUNT_LIMIT, load_by_acct, free_by_acct,
           [(p[1], p[3]) for p in picks]))

    # 分帳擁塞告警（僅在尚有待派候選因所屬帳號滿載被擋超過 1h 時告警）
    if congested_accts:
        if not st.get("ge_k_since"):
            st["ge_k_since"] = now
        elif now - float(st["ge_k_since"]) > CONGESTION_S and \
                now - float(st.get("congestion_ntfy_at") or 0) \
                > CONGESTION_NTFY_GAP:
            ntfy("艦隊補檔擁塞（分帳滿載）",
                 "帳號 %s 滿載（per_acct=%d, load=%s）已逾 1 小時——conductor 暫候同帳名額；"
                 "其他獨立帳號不受影響。" % (", ".join(congested_accts), PER_ACCOUNT_LIMIT, load_by_acct), 3)
            st["congestion_ntfy_at"] = now
    else:
        st["ge_k_since"] = None

    for missing, slug, wf, acct in picks:
        if dry:
            print("DRY-RUN would dispatch: %s (acct=%s, backlog=%d)" % (wf, acct, missing))
            continue
        stt, d = api("POST",
                     "https://api.github.com/repos/%s/actions/workflows/%s"
                     "/dispatches" % (repo, wf), token, {"ref": "main"})
        if stt == 204:
            cd[slug] = now
            log("dispatched %s (acct=%s, backlog=%d)" % (wf, acct, missing))
        else:
            ntfy("conductor 派發失敗（下輪重試）",
                 "%s (%s) → http%s %s" % (wf, acct, stt,
                                          str(d.get("message"))[:120]), 4)

    st["cooldown"] = cd
    st["stall_ntfy"] = stall
    st["last_run_at"] = now
    st["load_by_acct"] = load_by_acct
    if not dry:
        save_state(st)
    else:
        log("dry-run：state 未寫")
    log("fleet_conductor: done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
