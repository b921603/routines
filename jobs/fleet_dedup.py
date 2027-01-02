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
import glob
import hashlib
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
ROLLING_AUDIT_DAYS = 14
STATE_PATH = os.path.join(_REPO, "state", "fleet-dedup-state.json")
REPORT_PATH = os.path.join(_REPO, "state", "fleet-dedup-report.json")
TING_AUDIT_PATH = os.environ.get("TING_AUDIT_PATH", "")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_PART_RE = re.compile(r"[（(]\s*(\d+)\s*/\s*(\d+)\s*[）)]\s*$")


def is_rolling_full_audit_due(cid: str, day_of_year: int | None = None, modulo: int = ROLLING_AUDIT_DAYS) -> bool:
    """Deterministic 1/N rolling full audit selector (cid + day-of-year)."""
    m = max(1, int(modulo))
    doy = time.gmtime().tm_yday if day_of_year is None else int(day_of_year)
    h = int(hashlib.sha256(str(cid or "").encode("utf-8")).hexdigest()[:8], 16)
    return ((h + doy) % m) == 0


def load_ting_audit(path: str | None = None) -> dict:
    p = path if path is not None else (os.environ.get("TING_AUDIT_PATH") or TING_AUDIT_PATH)
    if not p or not os.path.exists(p):
        return {}
    data = _rj(p, {})
    return data if isinstance(data, dict) else {}


def _lookup_audit(api_audit: dict | None, cid: str, title: str = "") -> dict | None:
    if not isinstance(api_audit, dict) or not api_audit:
        return None
    by_cid = api_audit.get("by_cid") or {}
    if cid and cid in by_cid and isinstance(by_cid[cid], dict):
        return by_cid[cid]
    by_title = api_audit.get("by_title") or {}
    mapped = by_title.get(title) if title else None
    if mapped and mapped in by_cid and isinstance(by_cid[mapped], dict):
        return by_cid[mapped]
    return None


def _extract_audit_head_id(aud: dict | None) -> str:
    if not isinstance(aud, dict):
        return ""
    lid = str(aud.get("latest_item_id") or "").strip()
    if lid:
        return lid
    arts = aud.get("articles")
    if isinstance(arts, list) and arts and isinstance(arts[0], dict):
        return str(arts[0].get("mid") or "").strip()
    atimes = aud.get("article_times")
    if isinstance(atimes, dict) and atimes:
        return str(next(iter(atimes.keys()))).strip()
    return ""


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


def discover_fleet_targets(repo_root: str = _REPO, *, lang: str = "en") -> list[dict]:
    """Discover all active non-paused routines shows and their (slug, cid, name, acct, lang) channels."""
    pol = _rj(os.path.join(repo_root, "policies", "policies.json"), {}) or {}
    accts_st = _rj(os.path.join(repo_root, "state", "channel_accounts.json"), {}) or {}
    managed_accts = set(((pol.get("allocation") or {}).get("managed_accounts") or ["main", "fleet6591"]))
    lang_f = (lang or "en").strip().lower()
    if lang_f in ("", "all", "*"):
        lang_f = ""

    targets = []
    seen_cids = set()
    for p in ((pol.get("pipeline") or {}).get("pits") or []):
        if not isinstance(p, dict) or p.get("status") == "paused":
            continue
        fam = (p.get("family") or "").strip()
        if not fam or fam in ("tff", "htf"):
            continue
        sc = {}
        for sp in sorted(glob.glob(os.path.join(repo_root, "shows", "*", fam, "config.json"))):
            sc = _rj(sp, {}) or {}
            if sc:
                break
        if not sc:
            sc = _rj(os.path.join(repo_root, "podcast", f"{fam}_onboard.json"), {}) or {}
        if sc.get("paused"):
            continue
        show_lang = str(p.get("lang") or sc.get("lang") or "en").strip().lower()
        if show_lang not in ("en", "es"):
            show_lang = "en"
        if lang_f and show_lang != lang_f:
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
            targets.append({"slug": fam, "cid": cid, "name": cname, "acct": acct, "lang": show_lang})
    return targets


def _es_dedup_write_allowed(slug: str, pol: dict) -> bool:
    pipe = (pol or {}).get("pipeline") or {}
    es_auto = str(pipe.get("es_autonomy") or "shadow").strip().lower()
    if es_auto in ("canary", "full"):
        return True
    if es_auto == "demo":
        allow = {str(x).strip().lower() for x in (pipe.get("es_demo_allowlist") or []) if str(x).strip()}
        return (slug or "").strip().lower() in allow
    return False


def run_fleet_dedup(
    *,
    dry_run: bool = False,
    force: bool = False,
    lang: str = "en",
    audit_path: str | None = None,
    repo_root: str = _REPO,
    pool: AccountSessionPool | None = None,
    send_ntfy: bool = True,
    api_audit: dict | None = None,
    day_of_year: int | None = None,
    today_iso: str | None = None,
) -> dict:
    lang_k = (lang or "en").strip().lower()
    if lang_k not in ("en", "es", "all"):
        lang_k = "en"
    st_fname = "fleet-dedup-state-es.json" if lang_k == "es" else "fleet-dedup-state.json"
    rep_fname = "fleet-dedup-report-es.json" if lang_k == "es" else "fleet-dedup-report.json"
    st_path = os.path.join(repo_root, "state", st_fname)
    rep_path = os.path.join(repo_root, "state", rep_fname)
    pol = _rj(os.path.join(repo_root, "policies", "policies.json"), {}) or {}
    st = _rj(st_path, {}) or {}
    last_ts = _parse_utc(st.get("last_scan_at") or "")
    since = (time.time() - last_ts) if last_ts > 0 else None

    if not dry_run and not force and since is not None and since < COOLDOWN_S:
        log(f"cooldown-skip ({int(since)}s < {COOLDOWN_S}s)")
        rep = {"at": _utc_now(), "lang": lang_k, "mode": "cooldown-skip", "since_s": int(since)}
        _wj(rep_path, rep)
        return rep

    if api_audit is None:
        api_audit = load_ting_audit(audit_path)
    doy = time.gmtime().tm_yday if day_of_year is None else int(day_of_year)
    today_s = today_iso or time.strftime("%Y-%m-%d", time.gmtime())
    ch_state = st.setdefault("channels", {})
    if not isinstance(ch_state, dict):
        ch_state = {}
        st["channels"] = ch_state

    targets = discover_fleet_targets(repo_root=repo_root, lang=lang_k)
    log(f"lang={lang_k} targets={len(targets)} dry_run={dry_run} has_app_json={bool(api_audit and api_audit.get('by_cid'))}")
    own_pool = pool is None
    pool = pool or AccountSessionPool(
        _rj(os.path.join(repo_root, "state", "channel_accounts.json"), {}) or {},
        repo_root=repo_root,
    )

    uuid_cache: dict[str, set[str]] = {}
    report = {
        "at": _utc_now(),
        "lang": lang_k,
        "unit": "b" if lang_k == "es" else ("a" if lang_k == "en" else "all"),
        "mode": "dry" if dry_run else "delete",
        "accounts_scanned": [],
        "channels_scanned": 0,
        "channels_skipped_delta": 0,
        "channels_app_json_fast": 0,
        "channels_rolling_full": 0,
        "dup_groups": 0,
        "deleted": 0,
        "planned_deletes": 0,
        "skipped_processing": 0,
        "skipped_channels": [],
        "actions": [],
    }
    accts_ok = set()
    quota = MAX_DEL
    audit_unit = str((api_audit or {}).get("unit") or "a").strip().lower()

    try:
        for t in targets:
            slug, cid, cname, acct = t["slug"], t["cid"], t["name"], t["acct"]
            t_lang = str(t.get("lang") or ("es" if lang_k == "es" else "en")).strip().lower()
            expected_unit = "b" if t_lang == "es" else "a"
            if slug not in uuid_cache:
                uuid_cache[slug] = collect_known_uuids(slug, repo_root=repo_root)
            known_uuids = uuid_cache[slug]

            eff_audit = api_audit if (api_audit and audit_unit == expected_unit) else None
            aud = _lookup_audit(eff_audit, cid, cname)
            aud_complete = (
                aud is not None
                and aud.get("fetch_ok", True) is not False
                and not aud.get("partial", False)
                and aud.get("audited_articles") is not None
            )
            aud_cnt = int(aud.get("audited_articles") or 0) if aud_complete else -1
            aud_head = _extract_audit_head_id(aud) if aud_complete else ""
            prev_cs = ch_state.get(cid) if isinstance(ch_state.get(cid), dict) else {}
            due_rolling = is_rolling_full_audit_due(cid, doy, modulo=ROLLING_AUDIT_DAYS)

            # 1) Delta-guard: skip steady unchanged buckets unless force or 1/14 rolling full audit
            unchanged = (
                aud_complete
                and not force
                and not due_rolling
                and aud_cnt > 0
                and bool(aud_head)
                and int(prev_cs.get("last_dedup_count", -1)) == aud_cnt
                and str(prev_cs.get("last_dedup_head_id") or "") == aud_head
            )
            if unchanged:
                report["channels_skipped_delta"] += 1
                accts_ok.add(acct)
                continue

            # 2) App-JSON fast path: when ting_audit includes full article list and not rolling full audit,
            #    group titles in memory (zero Web HTML fetch if 0 duplicate groups!).
            #    Escalate to live Web HTML fetch whenever duplicates exist (for live '正在处理' guard).
            items = None
            cli = None
            used_app_fast = False
            if aud_complete and not due_rolling and isinstance(aud.get("articles"), list) and len(aud["articles"]) == aud_cnt:
                app_groups = defaultdict(list)
                for art in aud["articles"]:
                    if isinstance(art, dict) and art.get("mid"):
                        app_groups[media_group_key(art.get("title") or "")].append(art)
                has_dups = any(len(c) > 1 for c in app_groups.values())
                if not has_dups:
                    items = []
                    used_app_fast = True
                    report["channels_app_json_fast"] += 1
                    report["channels_scanned"] += 1
                    accts_ok.add(acct)
                    if not dry_run:
                        ch_state[cid] = {
                            "last_dedup_head_id": aud_head,
                            "last_dedup_count": aud_cnt,
                            "last_full_audit": prev_cs.get("last_full_audit", ""),
                        }
                    continue

            if due_rolling and aud_complete:
                report["channels_rolling_full"] += 1

            try:
                try:
                    cli = pool.client_for(acct, lang=t_lang)
                except TypeError:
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

            ch_skipped_proc = 0
            ch_deleted = 0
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
                        ch_skipped_proc += 1
                        log(f"  ⏳ [{acct}] skip 正在处理 (zombie-slot guard): {it['title'][:50]} [{mid[:8]}]")
                        report["actions"].append(act)
                        continue
                    report["planned_deletes"] += 1
                    es_write_ok = (t_lang != "es") or _es_dedup_write_allowed(slug, pol)
                    if not dry_run and quota > 0 and es_write_ok:
                        try:
                            try:
                                ok = cli.delete_private_media(mid, cid=cid)
                            except TypeError:
                                if isinstance(cli, MC.MediaClient):
                                    raise
                                ok = cli.delete_private_media(mid)
                        except Exception as ex:
                            log(f"  delete err [{acct}] {mid[:8]}: {str(ex)[:60]}")
                            ok = False
                        act["done"] = bool(ok)
                        if ok:
                            report["deleted"] += 1
                            ch_deleted += 1
                            quota -= 1
                    elif not dry_run and not es_write_ok:
                        act["skipped_es_autonomy"] = True
                    report["actions"].append(act)
                log(f"  ⚑ [{acct}] {cname or cid[:8]} dup x{len(copies)}: {copies[0]['title'][:52]} → keep {keep['mid'][:8]}")

            # Update per-channel delta fingerprint only when no processing items were skipped and no deletes mutated head
            if not dry_run and ch_skipped_proc == 0 and ch_deleted == 0:
                head_now = aud_head or (items[0].get("mid") if items else "")
                cnt_now = aud_cnt if aud_complete else len(items)
                ch_state[cid] = {
                    "last_dedup_head_id": head_now,
                    "last_dedup_count": cnt_now,
                    "last_full_audit": today_s if (due_rolling or not used_app_fast) else prev_cs.get("last_full_audit", ""),
                }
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
        f"模式={report['mode']}｜掃描帳號 {report['accounts_scanned']}（掃 {report['channels_scanned']} / "
        f"delta跳 {report['channels_skipped_delta']} / app快檢 {report['channels_app_json_fast']} 頻）｜"
        f"重複組 {report['dup_groups']}｜實刪 {report['deleted']}｜計畫刪 {report['planned_deletes']}｜"
        f"跳過處理中 {report['skipped_processing']}"
    )
    log(summary)
    if send_ntfy and (report["deleted"] > 0 or report["dup_groups"] > 0 or dry_run):
        _NTFY.send("全艦多帳去重巡檢", summary, prio=3 if report["deleted"] else 2, tags=["broom", "podcast"], log=log)
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Multi-account fleet dedup patrol.")
    ap.add_argument("--lang", choices=["en", "es", "all"], default="en")
    ap.add_argument("--audit-path", default="")
    ap.add_argument("--dry-run", action="store_true",
                    default=(os.environ.get("FLEET_DEDUP_DRY_RUN", "") == "1"))
    ap.add_argument("--force", action="store_true",
                    default=(os.environ.get("DEDUP_FORCE", "") == "1"))
    ap.add_argument("--no-ntfy", action="store_true")
    args = ap.parse_args(argv)
    run_fleet_dedup(
        dry_run=args.dry_run,
        force=args.force,
        lang=args.lang,
        audit_path=(args.audit_path or None),
        send_ntfy=not args.no_ntfy,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
