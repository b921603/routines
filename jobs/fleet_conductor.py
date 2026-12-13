#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fleet_conductor.py — P1 艦隊調度員：backfill 派發制（2026-12-04 用戶裁 P1）

管轄：`.github/workflows/*-backfill.yml` 中**無 schedule** 的船（有 schedule＝自營，
如 ob——不碰生產）。backlog 訊號＝`trail/{slug}-pit.json` 的 `true_missing`。

政策（ ceilings寫死在代碼＝運行時參數；政策面在 policies 不變式內）：
  · admission K＝2 艘全艦同時補檔；全艦總 backlog≥500 集 → K＝3（瘋狂加成）
  · load＝全艦 *-backfill in_progress 數（含 ob 自營窗）→ 名額＝K−load
  · 名額內按 backlog 降序派發；同船 10 分鐘冷卻（防 API 登記延遲重派）
  · 擁塞：load≥K 持續 1h → ntfy 減速告警（rate-limited 每 6h 一次）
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
for _p in (_JOBS, os.path.join(_REPO, "lib")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ntfy as _NTFY  # noqa: E402


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def ntfy(title, body, prio=3):
    _NTFY.send(title, body, prio=prio, tags=["podcast"], log=log)

STATE = os.path.join(_REPO, "state", "conductor-state.json")
K_BASE = 2
K_CRAZY = 3
CRAZY_BACKLOG = 500
COOLDOWN_S = 600
STALL_DAYS = 14
CONGESTION_S = 3600
CONGESTION_NTFY_GAP = 6 * 3600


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
    try:
        return json.load(open(STATE, encoding="utf-8"))
    except Exception:                                        # noqa: BLE001
        return {}


def save_state(st: dict) -> None:
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)


def pit_backlog(slug: str):
    """回 (true_missing, updated_at_iso) 或 (None, None)。"""
    p = os.path.join(_REPO, "trail", "%s-pit.json" % slug)
    try:
        d = json.load(open(p, encoding="utf-8"))
        return d.get("true_missing"), d.get("updated_at") or ""
    except Exception:                                        # noqa: BLE001
        return None, None


def in_progress_count(wf_file: str, token: str, repo: str) -> int:
    st, d = api("GET",
                "https://api.github.com/repos/%s/actions/workflows/%s/runs"
                "?status=in_progress&per_page=1" % (repo, wf_file), token)
    if st != 200:
        log("  in_progress 查詢失敗 %s: http%s %s"
            % (wf_file, st, str(d.get("message"))[:80]))
        return 0
    return int(d.get("total_count") or 0)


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

    # 發現：全部 *-backfill.yml（load 含自營船；候選＝無 schedule 者）
    candidates, all_wf = [], []
    for path in sorted(glob.glob(os.path.join(
            _REPO, ".github", "workflows", "*-backfill.yml"))):
        wf = os.path.basename(path)
        slug = wf[:-len("-backfill.yml")]
        all_wf.append(wf)
        try:
            txt = open(path, encoding="utf-8").read()
        except Exception:                                    # noqa: BLE001
            continue
        if re.search(r"^\s*schedule:", txt, re.M):
            continue                                          # 自營排程船（ob）→ load only
        # 管轄資格＝sidecar 存在（＝生成船）。雙重保險：Bulwark 無 sidecar——
        # 停更裁示（11-25）由結構保證，conductor 永不復活非生成船
        if not os.path.exists(os.path.join(
                _REPO, "podcast", "%s_onboard.json" % slug)):
            continue
        candidates.append((slug, wf))

    # 全艦 load
    load = sum(in_progress_count(wf, token, repo) for wf in all_wf)
    log("fleet_conductor: backfill workflows=%d candidates=%d load=%d"
        % (len(all_wf), len(candidates), load))

    # 候選評分：backlog 降序、跑動中/冷卻中剔除、無 pit 剔除（first_run 負責開機）
    scored = []
    total_backlog = 0
    for slug, wf in candidates:
        missing, updated = pit_backlog(slug)
        if missing is None or missing <= 0:
            continue
        total_backlog += missing
        # 停滯告警（每船每週一次）
        try:
            age_d = (now - calendar.timegm(time.strptime(
                updated[:19], "%Y-%m-%dT%H:%M:%S"))) / 86400
        except Exception:                                    # noqa: BLE001
            age_d = 0
        if age_d > STALL_DAYS and \
                now - float(stall.get(slug) or 0) > 7 * 86400:
            ntfy("backfill 停滯告警：%s" % slug,
                 "pit %d 天未更新且 true_missing=%d——conductor 每30分會再試，"
                 "若持續請查引擎" % (round(age_d), missing), 4)
            stall[slug] = now
        if in_progress_count(wf, token, repo) > 0:
            continue
        if now - float(cd.get(slug) or 0) < COOLDOWN_S:
            continue
        scored.append((missing, slug, wf))
    scored.sort(reverse=True)

    k = K_CRAZY if total_backlog >= CRAZY_BACKLOG else K_BASE
    slots_free = max(0, k - load)
    picks = scored[:slots_free]
    log("fleet_conductor: backlog_total=%d K=%d free=%d picks=%s"
        % (total_backlog, k, slots_free, [p[1] for p in picks]))

    # 擁塞減速告警
    if load >= k:
        if not st.get("ge_k_since"):
            st["ge_k_since"] = now
        elif now - float(st["ge_k_since"]) > CONGESTION_S and \
                now - float(st.get("congestion_ntfy_at") or 0) \
                > CONGESTION_NTFY_GAP:
            ntfy("艦隊補檔擁塞（減速中）",
                 "全艦 backfill in_progress=%d ≥K=%d 已逾1小時——conductor 暫停"
                 "派發等名額；如常態請考慮收緊引擎 degrade 門檻" % (load, k), 3)
            st["congestion_ntfy_at"] = now
    else:
        st["ge_k_since"] = None

    for missing, slug, wf in picks:
        if dry:
            print("DRY-RUN would dispatch: %s (backlog=%d)" % (wf, missing))
            continue
        stt, d = api("POST",
                     "https://api.github.com/repos/%s/actions/workflows/%s"
                     "/dispatches" % (repo, wf), token, {"ref": "main"})
        if stt == 204:
            cd[slug] = now
            log("dispatched %s (backlog=%d)" % (wf, missing))
        else:
            ntfy("conductor 派發失敗（下輪重試）",
                 "%s → http%s %s" % (wf, stt,
                                     str(d.get("message"))[:120]), 4)

    st["cooldown"] = cd
    st["stall_ntfy"] = stall
    st["last_run_at"] = now
    if not dry:
        save_state(st)
    else:
        log("dry-run：state 未寫")
    log("fleet_conductor: done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
