#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/fleet_dedup.py — 全艦多帳重複分片巡檢引擎（Stage #3）。

覆蓋範圍：
  - 掃描 policies.allocation.managed_accounts（main + fleet6591 及未來新帳）底下
    所有非 paused 受管艦隊節目頻道（排除已由 tf-engine/dedup_patrol.py 專責守護的 TFF 與 HTF）。
  - 根治 done_ob.json["mids"] 存 .mp3 fileId 與 GetPrivateMedias 裸 UUID 匹配率 0% 盲點：
    改採「規範化基底標題＋分段序號 (part/total)」分組；優先保留有裸 UUID 帳本記錄者，
    否則保留最舊且已完成（非 正在处理）且具封面的正本，僅刪多餘複本。
  - 嚴守 Stage #2 殭屍槽防護：強制複用 media_core.is_processing_box()，絕不刪除任何真實
    正在处理 項目；遇跳過處理中項目時保留狀態不提前更新冷卻基準，確保下輪自動覆核。
"""
from __future__ import annotations

import argparse
import calendar
import json
import os
import re
import sys
import time
from collections import defaultdict

_JOBS = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_JOBS)
for _p in (_JOBS, os.path.join(_REPO, "podcast"), os.path.join(_REPO, "lib")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import media_core as MC  # noqa: E402
import ntfy as _NTFY  # noqa: E402
from show_sort import AccountSessionPool, discover_show_channels  # noqa: E402

MAX_DEL = 60
COOLDOWN_S = int(os.environ.get("DEDUP_COOLDOWN_S") or "1800")
STATE_PATH = os.path.join(_REPO, "state", "fleet-dedup-state.json")
REPORT_PATH = os.path.join(_REPO, "state", "fleet-dedup-report.json")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_PART_RE = re.compile(r"[（(]\s*(\d+)\s*/\s*(\d+)\s*[）)]\s*$")


def log(m: str) -> None:
    print(f"[fleet-dedup] {m}", flush=True)


def _rj(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _wj(path: str, data) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.write("\n")


def _utc_now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())


def _parse_utc(s: str) -> float:
    if not s:
        return 0.0
    try:
        return float(calendar.timegm(time.strptime(s, "%Y-%m-%d %H:%M:%S")))
    except Exception:
        return 0.0


def media_group_key(title: str) -> tuple[str, int, int]:
    """Normalize episode title + explicit part tuple (part, total) so (1/2) != (2/2)."""
    t = (title or "").strip()
    pm = _PART_RE.search(t)
    part, total = (int(pm.group(1)), int(pm.group(2))) if pm else (0, 0)
    base = t[:pm.start()].strip() if pm else t
    return (MC.norm_text(base), part, total)


def collect_known_uuids(slug: str, repo_root: str = _REPO) -> set[str]:
    """Extract ONLY genuine bare UUID media_ids (ignoring .mp3 fileIds) from trail ledgers."""
    uuids = set()
    trail_dir = os.path.join(repo_root, "trail")
    # 1) done_{slug}.json
    done = _rj(os.path.join(trail_dir, f"done_{slug}.json"), {}) or {}
    if isinstance(done, dict):
        for rec in done.values():
            if not isinstance(rec, dict):
                continue
            for m in (rec.get("mids") or []):
                if isinstance(m, str) and _UUID_RE.match(m.strip()):
                    uuids.add(m.strip())
    # 2) {slug}_parts.jsonl
    parts_p = os.path.join(trail_dir, f"{slug}_parts.jsonl")
    if os.path.exists(parts_p):
        try:
            with open(parts_p, encoding="utf-8") as f:
                for line in f:
                    try:
                        d = json.loads(line)
                        m = (d.get("mid") or "").strip()
                        if _UUID_RE.match(m):
                            uuids.add(m)
                    except Exception:
                        pass
        except Exception:
            pass
    return uuids


def choose_canonical_copy(copies: list[dict], known_uuids: set[str]) -> dict:
    """Pick the single canonical copy to KEEP from duplicate copies (list order is newest-first).

    Priority:
      1. Exact bare UUID present in known_uuids (and not processing)
      2. Completed (processing=False) & has cover (bare=False), preferring OLDEST copy
      3. Any completed (processing=False), preferring OLDEST copy
      4. Oldest copy as last resort
    """
    n = len(copies)

    def _rank(idx_item):
        idx, it = idx_item
        is_proc = bool(it.get("processing"))
        in_ledger = it.get("mid") in known_uuids
        has_cover = not bool(it.get("bare"))
        # Lower tuple = higher priority to KEEP; higher idx in newest-first listing = older copy
        return (
            0 if (in_ledger and not is_proc) else 1,
            0 if not is_proc else 1,
            0 if has_cover else 1,
            -(idx),  # prefer oldest copy (larger index in newest-first listing)
        )

    ranked = sorted(enumerate(copies), key=_rank)
    _ = n
    return ranked[0][1]


def discover_fleet_targets(repo_root: str = _REPO) -> list[dict]:
    """Discover all active non-paused routines shows and their (slug, cid, name, acct) channels."""
    pol = _rj(os.path.join(repo_root, "policies", "policies.json"), {}) or {}
    accts_st = _rj(os.path.join(repo_root, "state", "channel_accounts.json"), {}) or {}
    managed_accts = set(((pol.get("allocation") or {}).get("managed_accounts") or ["main", "fleet6591"]))

    targets = []
    seen_cids = set()
    for p in ((pol.get("pipeline") or {}).get("pits") or []):
        if not isinstance(p, dict) or p.get("status") == "paused":
            continue
        fam = (p.get("family") or "").strip()
        if not fam or fam in ("tff", "htf"):
            continue
        sc = _rj(os.path.join(repo_root, "podcast", f"{fam}_onboard.json"), {}) or {}
        if sc.get("paused"):
            continue
        p_anch = ((pol.get("allocation") or {}).get("series_anchor") or {})
        s_anch = (accts_st.get("series_anchor") or {})
        srch = (p.get("search") or p.get("prefix") or sc.get("name") or "").strip()
        anchored = p_anch.get(srch) or s_anch.get(srch)
        default_acct = sc.get("assigned_acct") or anchored or ("main" if fam == "ob" else "fleet6591")
        for cid, cname in discover_show_channels(fam, repo_root=repo_root):
            if cid in seen_cids:
                continue
            ch_info = (accts_st.get("channels") or {}).get(cid) or {}
            acct = ch_info.get("acct") or default_acct
            if acct not in managed_accts:
                continue
            seen_cids.add(cid)
            targets.append({"slug": fam, "cid": cid, "name": cname, "acct": acct})
    return targets


def run_fleet_dedup(
    *,
    dry_run: bool = False,
    force: bool = False,
    repo_root: str = _REPO,
    pool: AccountSessionPool | None = None,
    send_ntfy: bool = True,
) -> dict:
    st_path = os.path.join(repo_root, "state", "fleet-dedup-state.json")
    rep_path = os.path.join(repo_root, "state", "fleet-dedup-report.json")
    st = _rj(st_path, {}) or {}
    last_ts = _parse_utc(st.get("last_scan_at") or "")
    since = (time.time() - last_ts) if last_ts > 0 else None

    if not dry_run and not force and since is not None and since < COOLDOWN_S:
        log(f"cooldown-skip ({int(since)}s < {COOLDOWN_S}s)")
        rep = {"at": _utc_now(), "mode": "cooldown-skip", "since_s": int(since)}
        _wj(rep_path, rep)
        return rep

    targets = discover_fleet_targets(repo_root=repo_root)
    log(f"targets={len(targets)} dry_run={dry_run}")
    own_pool = pool is None
    pool = pool or AccountSessionPool(_rj(os.path.join(repo_root, "state", "channel_accounts.json"), {}) or {})

    uuid_cache: dict[str, set[str]] = {}
    report = {
        "at": _utc_now(),
        "mode": "dry" if dry_run else "delete",
        "accounts_scanned": [],
        "channels_scanned": 0,
        "dup_groups": 0,
        "deleted": 0,
        "planned_deletes": 0,
        "skipped_processing": 0,
        "skipped_channels": [],
        "actions": [],
    }
    accts_ok = set()
    quota = MAX_DEL

    try:
        for t in targets:
            slug, cid, cname, acct = t["slug"], t["cid"], t["name"], t["acct"]
            if slug not in uuid_cache:
                uuid_cache[slug] = collect_known_uuids(slug, repo_root=repo_root)
            known_uuids = uuid_cache[slug]
            try:
                cli = pool.client_for(acct)
                items = cli.list_channel_media(cid, sortbys=(0,), max_pages=50)
                accts_ok.add(acct)
            except Exception as ex:
                log(f"  skip [{acct}] {cname or cid[:8]}: {str(ex)[:80]}")
                report["skipped_channels"].append({"acct": acct, "cid": cid[:8], "reason": str(ex)[:100]})
                continue

            report["channels_scanned"] += 1
            groups = defaultdict(list)
            for it in items:
                groups[media_group_key(it["title"])].append(it)

            for gkey, copies in sorted(groups.items()):
                if len(copies) <= 1:
                    continue
                report["dup_groups"] += 1
                keep = choose_canonical_copy(copies, known_uuids)
                for it in copies:
                    mid = it["mid"]
                    if mid == keep["mid"]:
                        continue
                    act = {
                        "acct": acct,
                        "slug": slug,
                        "cid": cid[:8],
                        "title": it["title"][:90],
                        "delete_mid": mid,
                        "keep_mid": keep["mid"],
                        "done": False,
                    }
                    if it.get("processing"):
                        act["skipped_processing"] = True
                        report["skipped_processing"] += 1
                        log(f"  ⏳ [{acct}] skip 正在处理 (zombie-slot guard): {it['title'][:50]} [{mid[:8]}]")
                        report["actions"].append(act)
                        continue
                    report["planned_deletes"] += 1
                    if not dry_run and quota > 0:
                        try:
                            ok = cli.delete_private_media(mid)
                        except Exception as ex:
                            log(f"  delete err [{acct}] {mid[:8]}: {str(ex)[:60]}")
                            ok = False
                        act["done"] = bool(ok)
                        if ok:
                            report["deleted"] += 1
                            quota -= 1
                    report["actions"].append(act)
                log(f"  ⚑ [{acct}] {cname or cid[:8]} dup x{len(copies)}: {copies[0]['title'][:52]} → keep {keep['mid'][:8]}")
    finally:
        if own_pool:
            pool.close_all()

    report["accounts_scanned"] = sorted(accts_ok)
    st["checked_at"] = _utc_now()
    # Only advance cooldown timestamp when no processing items were skipped (guarantees next-run revisit)
    if report["skipped_processing"] == 0 and not dry_run:
        st["last_scan_at"] = st["checked_at"]
    _wj(st_path, st)
    _wj(rep_path, report)

    summary = (
        f"模式={report['mode']}｜掃描帳號 {report['accounts_scanned']}（{report['channels_scanned']} 頻）｜"
        f"重複組 {report['dup_groups']}｜實刪 {report['deleted']}｜計畫刪 {report['planned_deletes']}｜"
        f"跳過處理中 {report['skipped_processing']}"
    )
    log(summary)
    if send_ntfy and (report["deleted"] > 0 or report["dup_groups"] > 0 or dry_run):
        _NTFY.send("全艦多帳去重巡檢", summary, prio=3 if report["deleted"] else 2, tags=["broom", "podcast"], log=log)
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Multi-account fleet dedup patrol.")
    ap.add_argument("--dry-run", action="store_true",
                    default=(os.environ.get("FLEET_DEDUP_DRY_RUN", "") == "1"))
    ap.add_argument("--force", action="store_true",
                    default=(os.environ.get("DEDUP_FORCE", "") == "1"))
    ap.add_argument("--no-ntfy", action="store_true")
    args = ap.parse_args(argv)
    run_fleet_dedup(dry_run=args.dry_run, force=args.force, send_ntfy=not args.no_ntfy)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
