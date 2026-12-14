#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""podcast/patrol.py — P4.1 全艦多帳巡邏＋分階段守衛式自癒引擎（Stage #3）。

核心能力：
- 完全脫鉤單船舊引擎，底層統一走共用 media_core.MediaClient 與 lib/ntfy.py
- 多帳巡檢：涵蓋 policies.allocation.managed_accounts（main + fleet6591 及未來新帳）
- B1 跨倉同步稽核：經 raw.githubusercontent.com 比對三倉全部共用模組
  （eudic_slots.py / media_core.py / ntfy.py）
- Day-0 48h 寬限期：新上艦船隻首日尚未建出分組時降級為 INFO，不誤報 RED 歸零連綠
- P4.1 守衛式自癒（Q6 分階段）：
  · live_actions（立即執行）：channel_desc_rewrite、group_member_rebind
  · shadow_actions（7 天乾跑觀察，零寫入）：episode_cover_repost、VIP 限定 ai_subtitle_requeue
  · 全程受 PATROL_WRITE=1 雙閘與 max_heals_per_run=10 硬上限保護，落盤 state/patrol-heal-log.json
"""
import calendar
import html
import json
import os
import sys
import time
import requests

_PODCAST = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_PODCAST)
for _p in (_PODCAST, os.path.join(_REPO, "lib")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import account_alloc as AL  # noqa: E402
import media_core as MC  # noqa: E402
import ntfy as _NTFY  # noqa: E402

BASE = MC.BASE
POL_PATH = os.path.join(_REPO, "policies", "policies.json")
ACCTS_PATH = os.path.join(_REPO, "state", "channel_accounts.json")
STATE_PATH = os.environ.get("PATROL_STATE", os.path.join(_REPO, "state", "patrol-state.json"))
HEAL_LOG_PATH = os.environ.get("PATROL_HEAL_LOG", os.path.join(_REPO, "state", "patrol-heal-log.json"))
TING_AUDIT_PATH = os.environ.get("TING_AUDIT_PATH", "")
BUL_CID = os.environ.get("PODCAST_CID", "")

MAX_PAGES = int(os.environ.get("PATROL_MAX_PAGES", "50"))
BANNED = MC.BANNED_DESC_RE
DAY0_GRACE_HOURS = 48.0

GH = "https://api.github.com"

_GROUP_ALIASES = {
    "The Tim Ferriss Show": "Tim Ferriss Show",
}

_PEER_REPOS = {
    "tff": "b921603/tf-engine",
    "htf": "b921603/htf-engine",
}

PIT_REPORTS = {
    "tff": "https://raw.githubusercontent.com/b921603/tf-engine/main/trail/pit-status.json",
    "htf": "https://raw.githubusercontent.com/b921603/htf-engine/main/trail/pit-status.json",
    "bulwark": "https://raw.githubusercontent.com/b921603/routines/main/trail/bulwark-pit.json",
    "ob": "https://raw.githubusercontent.com/b921603/routines/main/trail/ob-pit.json",
}

DEFAULT_SLOTS_URLS = {
    "tff": "https://raw.githubusercontent.com/b921603/tf-engine/main/eudic_slots.py",
    "htf": "https://raw.githubusercontent.com/b921603/htf-engine/main/eudic_slots.py",
}


def log(m):
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def ntfy(title, body, prio=3):
    _NTFY.send(title, body, prio=prio, tags=["podcast"], log=log)


def norm(s):
    return MC.norm_text(s)


def _gh_headers():
    h = {"User-Agent": "patrol", "Accept": "application/vnd.github+json"}
    tok = os.environ.get("GH_TOKEN") or os.environ.get("GH_PAT") or ""
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def _rj(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _load_policies():
    return _rj(POL_PATH, {}) or {}


def _load_accounts():
    return _rj(ACCTS_PATH, {}) or {}


def load_ting_audit(path=None):
    """Load optional read-only JSON audit sidecar produced by jobs/ting_audit.cjs.

    Returns {} cleanly when unset, absent, or unreadable so offline tests and
    standalone runs have zero Node dependency.
    """
    p = path if path is not None else (os.environ.get("TING_AUDIT_PATH") or TING_AUDIT_PATH)
    if not p or not os.path.exists(p):
        return {}
    data = _rj(p, {})
    return data if isinstance(data, dict) else {}


def _lookup_audit(api_audit: dict | None, cid: str, title: str) -> dict | None:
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


def _live_web_mids(items, count: int) -> set[str] | None:
    """Return authoritative live Web mid set when full channel episode list was scanned."""
    if not items or not count or count <= 0:
        return None
    mids = {it.get("mid") for it in items if isinstance(it, dict) and it.get("mid")}
    return mids if len(mids) >= count else None


def group_accounts(pol=None, accts_state=None):
    """Map each active pit's display group name → owning account (defaults to 'main')."""
    pol = pol if pol is not None else _load_policies()
    accts_state = accts_state if accts_state is not None else _load_accounts()
    p_anch = ((pol.get("allocation") or {}).get("series_anchor") or {})
    s_anch = (accts_state.get("series_anchor") or {})
    chans = (accts_state.get("channels") or {})
    out = {}
    for p in ((pol.get("pipeline") or {}).get("pits") or []):
        if p.get("status") == "paused":
            continue
        fam = (p.get("family") or "").strip()
        pref = (p.get("prefix") or "").strip()
        srch = (p.get("search") or pref).strip()
        gname = _GROUP_ALIASES.get(srch, srch)
        if not gname:
            continue
        acct = (p_anch.get(srch) or p_anch.get(pref)
                or s_anch.get(srch) or s_anch.get(pref))
        if not acct:
            sc = _rj(os.path.join(_REPO, "podcast", f"{fam}_onboard.json"), {}) or {}
            if isinstance(sc, dict) and sc.get("assigned_acct"):
                acct = str(sc["assigned_acct"])
        if not acct:
            for c in chans.values():
                if not isinstance(c, dict) or (c.get("source") or "").lower() == "test":
                    continue
                if (fam and c.get("source") == fam) or (pref and (c.get("name") or "").startswith(pref)):
                    acct = c.get("acct")
                    break
        out[gname] = acct or "main"
    return out


def active_scope(pol=None, repo_root=None):
    """Derive active ship prefixes, groups, paused families, and fleet workflows from policies.json."""
    pol = pol if pol is not None else _load_policies()
    root = repo_root or _REPO
    pits = ((pol.get("pipeline") or {}).get("pits") or [])
    prefixes, groups, paused, active_routines = [], [], set(), []
    group_to_fam = {}
    group_gids = {}
    group_aliases = {}
    for p in pits:
        fam = p.get("family") or ""
        if p.get("status") == "paused":
            paused.add(fam)
            continue
        pref = (p.get("prefix") or "").strip()
        if pref and pref not in prefixes:
            prefixes.append(pref)
        srch = (p.get("search") or pref).strip()
        gname = _GROUP_ALIASES.get(srch, srch)
        if gname and gname not in groups:
            groups.append(gname)
            group_to_fam[gname] = fam
        if gname:
            if pref and pref != gname and not pref.endswith("#"):
                group_aliases.setdefault(pref, gname)
            # Authoritative anchored group from trail/{fam}_group.json (e.g. when IsBannedWords
            # forced fallback from full show_name to clean short_name at creation time)
            if fam:
                ga = _rj(os.path.join(root, "trail", f"{fam}_group.json"))
                if isinstance(ga, dict):
                    if ga.get("gid"):
                        group_gids[str(ga["gid"])] = gname
                    if ga.get("name") and ga["name"] != gname:
                        group_aliases[str(ga["name"])] = gname
        if fam not in ("tff", "htf"):
            active_routines.append(fam)
    if not prefixes:
        prefixes = ["The Tim Ferriss Show #", "How To Fail", "On Being"]
    if not groups:
        groups = ["Tim Ferriss Show", "How To Fail With Elizabeth Day", "On Being with Krista Tippett"]

    routines_wfs = [("housekeeping", 36), ("sweep", 9 * 24), ("patrol", 36)]
    for fam in active_routines:
        wf_name = "podcast-sync" if fam == "bulwark" else f"{fam}-daily"
        routines_wfs.append((wf_name, 36))

    fleet = {
        "tf-engine": [("tff-sync", 36), ("tff-keepalive", 36)],
        "htf-engine": [("htf-sync", 36), ("htf-keepalive", 36)],
        "routines": routines_wfs,
    }
    return {
        "prefixes": tuple(prefixes),
        "groups": tuple(groups),
        "group_to_fam": group_to_fam,
        "group_gids": group_gids,
        "group_aliases": group_aliases,
        "paused": paused,
        "fleet": fleet,
    }


def is_in_day0_grace(group_name: str, scope: dict, *, repo_root: str = _REPO,
                     now_ts: float | None = None, grace_hours: float = DAY0_GRACE_HOURS) -> bool:
    """Return True if a newly onboarded ship is within 48h of generated_at (Day-0 grace)."""
    now_ts = time.time() if now_ts is None else now_ts
    fam = (scope.get("group_to_fam") or {}).get(group_name) or ""
    if not fam:
        return False
    for rel in (os.path.join("state", "ships", f"{fam}.json"),
                os.path.join("podcast", f"{fam}_onboard.json")):
        sc = _rj(os.path.join(repo_root, rel))
        if not isinstance(sc, dict):
            continue
        gen = (sc.get("generated_at") or "").strip()
        if not gen:
            continue
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%SZ"):
            try:
                ts = float(calendar.timegm(time.strptime(gen[:19], fmt)))
                if 0 <= (now_ts - ts) <= grace_hours * 3600.0:
                    return True
            except Exception:
                continue
    return False


def _ago_h(iso):
    from datetime import datetime, timezone as _tz
    dt = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=_tz.utc)
    return (time.time() - dt.timestamp()) / 3600


def fleet_heartbeat(fleet=None):
    fleet = fleet or active_scope()["fleet"]
    gh_h = _gh_headers()
    segs, amber = [], []
    for repo, wfs in fleet.items():
        parts = []
        try:
            wfl = requests.get(f"{GH}/repos/b921603/{repo}/actions/workflows",
                               headers=gh_h, timeout=30).json().get("workflows", [])
            ids = {w["name"]: w["id"] for w in wfl}
        except Exception:
            segs.append(f"{repo}: ?")
            continue
        for wf, thr in wfs:
            tag = wf if repo == "routines" else wf.split("-", 1)[-1]
            wid = ids.get(wf) or ids.get(wf.replace("-", " ").title())
            if not wid:
                parts.append(f"{tag}:?")
                continue
            try:
                rr = requests.get(
                    f"{GH}/repos/b921603/{repo}/actions/workflows/{wid}/runs?per_page=3",
                    headers=gh_h, timeout=30).json().get("workflow_runs", [])
                if not rr:
                    parts.append(f"{tag}:—")
                    continue
                r0 = rr[0]
                h = _ago_h(r0["created_at"])
                c = r0.get("conclusion")
                if r0["status"] != "completed":
                    parts.append(f"{tag}⏳({h:.0f}h)")
                elif c not in ("success", "skipped"):
                    done3 = [x.get("conclusion") for x in rr
                             if x.get("status") == "completed"]
                    consec = 0
                    for cc in done3:
                        if cc in ("success", "skipped"):
                            break
                        consec += 1
                    parts.append(f"{tag}✗{str(c)[:5]}({'x' + str(consec) if consec > 1 else ''}{h:.0f}h)")
                    amber.append(f"艦隊 {repo}/{wf}: conclusion={c}"
                                 + (f"（連續 {consec} 次失敗——需人工查看 log）" if consec >= 2 else ""))
                elif h > thr:
                    parts.append(f"{tag}✗靜默({h:.0f}h)")
                    amber.append(f"艦隊 {repo}/{wf}: 靜默 {h:.0f}h（閾值 {thr}h）")
                else:
                    parts.append(f"{tag}✓({h:.0f}h)")
            except Exception:
                parts.append(f"{tag}:?")
        segs.append(repo.replace("-engine", "") + " " + " ".join(parts))
    return "｜".join(segs), amber


def channel_scan(client: MC.MediaClient, cid: str):
    """→ (count, nocover[(mid, title, processing)], titles_norm_set, items_meta)。"""
    items = client.list_channel_media(cid, sortbys=(0,), max_pages=MAX_PAGES)
    nocover = []
    titles = set()
    for it in items:
        titles.add(norm(it["title"]))
        if it.get("bare"):
            nocover.append((it["mid"], it["title"][:44], bool(it.get("processing"))))
    return len(items), nocover, titles, items


def ships_and_groups(client: MC.MediaClient, scope=None):
    scope = scope or active_scope()
    prefixes = scope["prefixes"]
    want_groups = set(scope["groups"])
    group_gids = scope.get("group_gids") or {}
    group_aliases = scope.get("group_aliases") or {}
    bul_active = "bulwark" not in scope["paused"]

    ships = {}
    for c in client.list_channels():
        n = html.unescape(c.get("Name") or "")
        if n.startswith(prefixes) or (bul_active and BUL_CID and c.get("Id") == BUL_CID):
            ships[n] = c
    groups = {}
    raw_groups = client.list_groups()
    # Pass 1: exact canonical group name or anchored trail/{fam}_group.json gid
    for c in raw_groups:
        n = html.unescape(c.get("Name") or "")
        gid = str(c.get("Id") or "")
        if n in want_groups:
            groups[n] = c
        elif gid and gid in group_gids:
            groups.setdefault(group_gids[gid], c)
    # Pass 2: fallback short-name / anchored-name alias (e.g. banned full show_name fallback)
    for c in raw_groups:
        n = html.unescape(c.get("Name") or "")
        if n in group_aliases:
            groups.setdefault(group_aliases[n], c)
    return ships, groups


def pits_report(rep, pol=None):
    """坑位完成度：優先讀引擎 pit-status/1 回報；無回報→本地估算＋備註。"""
    pol = (pol if pol is not None else _load_policies()).get("pipeline", {})
    out = []
    for p in pol.get("pits", []):
        fam = p["family"]
        cnt = sum(v["count"] for k, v in rep["channels"].items()
                  if k.startswith(p["prefix"]))
        pit = {"family": fam, "mode": p["mode"], "platform": cnt}
        if p.get("status") == "paused":
            pit["mode"] = "paused"
            pit["pause_note"] = p.get("pause_note", "")
            out.append(pit)
            continue
        src = PIT_REPORTS.get(fam) or f"https://raw.githubusercontent.com/b921603/routines/main/trail/{fam}-pit.json"
        try:
            r = requests.get(src, timeout=30)
            if r.status_code == 200:
                rr = r.json()
                if rr.get("protocol") == "pit-status/1":
                    pit.update({"source": "engine",
                                "completion": rr.get("completion"),
                                "status": rr.get("status"),
                                "official_total": rr.get("official_total"),
                                "official_available": rr.get("official_available"),
                                "completed_eps": rr.get("completed_eps"),
                                "true_missing": rr.get("true_missing"),
                                "reported_at": rr.get("updated_at"),
                                "follow_lag_days": rr.get("follow_lag_days")})
                else:
                    pit["source"] = "protocol-mismatch"
            else:
                pit["source"] = "report-pending"
        except Exception:
            pit["source"] = "report-unreachable"
        if "completion" not in pit and p["mode"] == "backlog":
            pit["completion_est"] = None
        out.append(pit)
    rep["pits"] = out


def eudic_slots_drift():
    """B1 相容入口：比對三倉 eudic_slots.py blob（只讀）。"""
    from slot_drift import compare_copies
    here = os.path.dirname(os.path.abspath(__file__))
    main_p = os.path.join(here, "eudic_slots.py")
    main_blob = open(main_p, "rb").read() if os.path.exists(main_p) else None
    copies = {"main": main_blob, "tff": None, "htf": None}

    tff_local = os.environ.get("PATROL_TFF_SLOTS", "").strip()
    if tff_local and os.path.exists(tff_local):
        copies["tff"] = open(tff_local, "rb").read()

    for label, env_key in (("tff", "PATROL_TFF_SLOTS_URL"), ("htf", "PATROL_HTF_SLOTS_URL")):
        if copies[label] is not None:
            continue
        url = os.environ.get(env_key) or DEFAULT_SLOTS_URLS[label]
        try:
            r = requests.get(url, timeout=20)
            copies[label] = r.content if r.status_code == 200 else None
        except Exception:
            copies[label] = None
    return compare_copies(copies)


def shared_modules_drift(pol=None, fetcher=None):
    """B1 泛化版：逐一比對 policies.shared_modules.modules 內全部共用檔跨三倉位元組一致性。"""
    from slot_drift import compare_copies
    pol = pol if pol is not None else _load_policies()
    mods = ((pol.get("shared_modules") or {}).get("modules") or {})
    if not mods:
        return {"eudic_slots.py": eudic_slots_drift()}

    def _fetch(url):
        if fetcher is not None:
            return fetcher(url)
        try:
            r = requests.get(url, timeout=20)
            return r.content if r.status_code == 200 else None
        except Exception:
            return None

    results = {}
    for mod_name, spec in mods.items():
        main_rel = spec.get("main") or ""
        main_abs = os.path.join(_REPO, main_rel)
        main_blob = open(main_abs, "rb").read() if (main_rel and os.path.exists(main_abs)) else None
        copies = {"main": main_blob}
        raw_peers = spec.get("peers") or {}
        peer_map = raw_peers if isinstance(raw_peers, dict) else {p: mod_name for p in raw_peers}
        for peer_lbl, peer_path in peer_map.items():
            repo_slug = _PEER_REPOS.get(peer_lbl)
            if not repo_slug:
                copies[peer_lbl] = None
                continue
            url = f"https://raw.githubusercontent.com/{repo_slug}/main/{peer_path.lstrip('/')}"
            copies[peer_lbl] = _fetch(url)
        results[mod_name] = compare_copies(copies)
    return results


def slots_summary(state_dir, pol=None):
    """v2 per-account slot pool summary (reads upload_slots.json + channel_accounts.json)."""
    pol = pol if pol is not None else _load_policies()
    default_cap = int((pol.get("allocation") or {}).get("slots_per_account") or 5)
    sp = os.path.join(state_dir or ".", "upload_slots.json")
    sv = _rj(sp, {"slots": []}) or {"slots": []}
    accts_meta = ((_rj(ACCTS_PATH, {}) or {}).get("accounts") or {})

    now = time.time()
    raw_slots = sv.get("slots", [])
    live = [x for x in raw_slots if x.get("exp", 0) > now]
    stale = len(raw_slots) - len(live)

    by_acct = {}
    for a, info in accts_meta.items():
        cap_a = int((info or {}).get("slots") or default_cap)
        by_acct[a] = {"live": 0, "cap": cap_a, "owners": []}
    for x in live:
        a = x.get("acct") or "main"
        entry = by_acct.setdefault(a, {"live": 0, "cap": default_cap, "owners": []})
        entry["live"] += 1
        ow = x.get("owner")
        if ow and ow not in entry["owners"]:
            entry["owners"].append(ow)
    for entry in by_acct.values():
        entry["owners"].sort()
    if not by_acct:
        by_acct["main"] = {"live": len(live), "cap": default_cap,
                           "owners": sorted({x.get("owner") for x in live if x.get("owner")})}

    return {
        "live": len(live),
        "stale_swept": stale,
        "cap": sum(v["cap"] for v in by_acct.values()),
        "owners": sorted({x.get("owner") for x in live if x.get("owner")}),
        "by_acct": by_acct,
    }


def _creds_for_acct(acct: str) -> tuple[str, str, str]:
    if acct == "main":
        return (
            os.environ.get("SVC_USER", ""),
            os.environ.get("SVC_PASS", ""),
            os.environ.get("PODCAST_COOKIE", ""),
        )
    up = acct.upper()
    u = os.environ.get(f"SVC_USER__{up}") or os.environ.get(f"{up}_SVC_USER") or ""
    p = os.environ.get(f"SVC_PASS__{up}") or os.environ.get(f"{up}_SVC_PASS") or ""
    return u, p, ""


def _scan_account(acct, scope):
    """Scan matching channels and groups for one account using an isolated MediaClient."""
    u, p, ck = _creds_for_acct(acct)
    if not (u or ck):
        return None, None, None
    cli = MC.MediaClient(user=u, password=p, cookie=ck, log_fn=log)
    cli.login(user=u, password=p, cookie=ck)
    ships, groups = ships_and_groups(cli, scope)
    scanned = {}
    for n, c in sorted(ships.items()):
        count, nocover, titles, items = channel_scan(cli, c["Id"])
        scanned[n] = (c, count, nocover, titles, acct, items)
    return scanned, groups, cli


def _group_channel_matches(cname: str, gname: str, exact_prefix: str = "") -> bool:
    """Match a channel name to its owning group without single-word ('The') collisions."""
    if exact_prefix:
        return cname.startswith(exact_prefix)
    cn_l = (cname or "").lower()
    gn_l = (gname or "").lower().strip()
    if not cn_l or not gn_l:
        return False
    if gn_l in cn_l:
        return True
    # Fallback when policies.pipeline.pits is omitted (e.g. minimal unit test fixtures):
    # strip leading articles and require at least 2 leading words (or 1 distinctive >=6-char word)
    stripped = gn_l
    for art in ("the ", "a ", "an "):
        if stripped.startswith(art):
            stripped = stripped[len(art):].strip()
            break
    words = stripped.split()
    if len(words) >= 2:
        lead = " ".join(words[:2])
        return lead in cn_l
    return len(stripped) >= 6 and stripped in cn_l


def _group_prefix_map(pol: dict) -> dict[str, str]:
    out = {}
    for p in ((pol.get("pipeline") or {}).get("pits") or []):
        if not isinstance(p, dict) or p.get("status") == "paused":
            continue
        pref = (p.get("prefix") or "").strip()
        srch = (p.get("search") or pref).strip()
        gname = _GROUP_ALIASES.get(srch, srch)
        if gname and pref:
            out[gname] = pref
    return out


def plan_and_apply_p41(
    *,
    pol: dict,
    accts_state: dict,
    scanned_all: dict,
    groups: dict,
    group_accts_map: dict,
    clients: dict,
    prev_gr: dict,
    patrol_write: bool = False,
    api_audit: dict | None = None,
) -> dict:
    """P4.1 分階段守衛自癒引擎（純資料可單測＋實戰雙閘保護）。

    live_actions（立即執行寫入，需 patrol_write=True）:
      - channel_desc_rewrite: 修正缺簡介／含禁語頻道與分組（送出更新並即時複驗）
      - group_member_rebind: 重綁脫落之同帳同系列頻道成員（依 pit prefix 精準配對＋複驗）
    shadow_actions（7 天觀察期只記錄計畫，絕不送寫入）:
      - episode_cover_repost: 記錄缺封面單集（跳過 正在处理）
      - ai_subtitle_requeue: 僅限 VIP 帳號（main）且非 正在处理 且抽檢確認缺 LRC，絕不觸碰非 VIP（fleet6591）
    """
    p41_cfg = ((pol.get("patrol") or {}).get("p41") or {})
    live_set = set(p41_cfg.get("live_actions") or ["channel_desc_rewrite", "group_member_rebind"])
    shadow_set = set(p41_cfg.get("shadow_actions") or ["episode_cover_repost", "ai_subtitle_requeue"])
    max_heals = int(p41_cfg.get("max_heals_per_run") or 10)
    max_sub_sample = int(p41_cfg.get("ai_subtitle_sample_per_channel") or 2)
    shadow_until = p41_cfg.get("shadow_until") or ""
    grp_pref_map = _group_prefix_map(pol)

    heals_done = 0
    executed = []
    shadowed = []
    skipped = []

    # 1) channel_desc_rewrite (channels + groups)
    for cname, tup in sorted(scanned_all.items()):
        c, _cnt, nocover, _titles, acct, items = tup
        cid = c.get("Id") or ""
        desc = html.unescape(c.get("Description") or "")
        desc_ok = bool(desc.strip()) and not BANNED.search(desc)
        if not desc_ok:
            new_desc = MC.clean_public_text(desc, fallback=f"{cname}：深度英語原聲節目精選。")
            rec = {
                "action": "channel_desc_rewrite",
                "target_type": "channel",
                "target": cname,
                "cid": cid,
                "acct": acct,
                "new_desc": new_desc[:140],
            }
            if patrol_write and "channel_desc_rewrite" in live_set and heals_done < max_heals and acct in clients:
                cli = clients[acct]
                ok = cli.update_private_channel(
                    cid,
                    c.get("Name") or cname,
                    new_desc,
                    thumb=None,
                    channel_type=str(c.get("ChannelType") or ""),
                )
                verified = bool(ok)
                if ok and hasattr(cli, "list_channels"):
                    try:
                        after = next((x for x in cli.list_channels() if x.get("Id") == cid), None)
                        if isinstance(after, dict):
                            adesc = html.unescape(after.get("Description") or "")
                            verified = bool(adesc.strip()) and not BANNED.search(adesc)
                    except Exception:
                        pass
                rec["mode"] = "live"
                rec["ok"] = bool(ok)
                rec["verified"] = bool(verified)
                executed.append(rec)
                heals_done += 1
            else:
                rec["mode"] = "shadow"
                shadowed.append(rec)

        # 3) episode_cover_repost (shadow by default)
        for mid, title, is_proc in nocover[:5]:
            if is_proc:
                skipped.append({"action": "episode_cover_repost", "acct": acct, "mid": mid, "reason": "processing"})
                continue
            rec = {
                "action": "episode_cover_repost",
                "acct": acct,
                "channel": cname,
                "cid": cid,
                "mid": mid,
                "title": title,
            }
            if patrol_write and "episode_cover_repost" in live_set and heals_done < max_heals:
                rec["mode"] = "live-deferred-to-face-maint"
                shadowed.append(rec)
            elif "episode_cover_repost" in shadow_set:
                rec["mode"] = "shadow"
                shadowed.append(rec)

        # 4) ai_subtitle_requeue (VIP ONLY, non-processing ONLY, verified missing LRC)
        acct_vip = AL.is_vip(acct, accts_state)
        if "ai_subtitle_requeue" in shadow_set or "ai_subtitle_requeue" in live_set:
            if not acct_vip:
                skipped.append({"action": "ai_subtitle_requeue", "acct": acct, "channel": cname, "reason": "non_vip_excluded"})
            else:
                proc_mids = {it.get("mid") for it in (items or []) if it.get("processing") and it.get("mid")}
                non_proc = [it for it in (items or []) if not it.get("processing") and not it.get("has_lrc")]
                cli = clients.get(acct)
                missing_mids = []
                sampled = 0
                audit_source = "html_sample"
                aud = _lookup_audit(api_audit, cid, cname)
                aud_complete = (
                    aud is not None
                    and aud.get("fetch_ok", True) is not False
                    and not aud.get("partial", False)
                    and isinstance(aud.get("missing_lrc_mids"), list)
                    and int(aud.get("audited_articles") or 0) > 0
                )
                if aud_complete:
                    # 100%-coverage API audit sidecar (word_count==0 correlates 100% with empty LRC);
                    # always exclude processing and audio-less orphan episodes from AI subtitle requeue.
                    audit_source = "api_audit"
                    sampled = int(aud.get("audited_articles") or 0)
                    no_aud_mids = {
                        (x.get("mid") if isinstance(x, dict) else x)
                        for x in (aud.get("no_audio_mids") or [])
                        if x
                    }
                    live_mids = _live_web_mids(items, _cnt)
                    missing_mids = [
                        m for m in aud["missing_lrc_mids"]
                        if m
                        and m not in proc_mids
                        and m not in no_aud_mids
                        and (live_mids is None or m in live_mids)
                    ]
                elif cli is not None and hasattr(cli, "get_edit_page") and cid:
                    for it in non_proc[:max(1, max_sub_sample)]:
                        mid = it.get("mid") or ""
                        if not mid:
                            continue
                        sampled += 1
                        try:
                            info = cli.get_edit_page(cid, mid) or {}
                            if not (info.get("lrc") or "").strip():
                                missing_mids.append(mid)
                        except Exception:
                            continue
                else:
                    # Lightweight offline/mock fallback when client lacks get_edit_page
                    missing_mids = [it.get("mid") for it in non_proc if it.get("mid")]
                    sampled = len(non_proc)

                if missing_mids:
                    if (
                        patrol_write
                        and "ai_subtitle_requeue" in live_set
                        and heals_done < max_heals
                        and cli is not None
                        and hasattr(cli, "batch_ai_subtitle")
                        and cid
                    ):
                        batch = missing_mids[:2]
                        ok_sub = cli.batch_ai_subtitle(cid, batch)
                        executed.append({
                            "action": "ai_subtitle_requeue",
                            "mode": "live",
                            "source": audit_source,
                            "acct": acct,
                            "vip": True,
                            "channel": cname,
                            "cid": cid,
                            "mids": batch,
                            "ok": bool(ok_sub),
                        })
                        heals_done += 1
                    elif "ai_subtitle_requeue" in shadow_set:
                        shadowed.append({
                            "action": "ai_subtitle_requeue",
                            "mode": "shadow",
                            "source": audit_source,
                            "acct": acct,
                            "vip": True,
                            "channel": cname,
                            "sampled": sampled,
                            "eligible_count": len(missing_mids),
                            "missing_mids": missing_mids[:5],
                            "note": "shadow dry-run (VIP only; non-processing & empty-LRC only)",
                        })

    # 2) group_member_rebind & group desc rewrite
    for gname, g in sorted(groups.items()):
        acct = group_accts_map.get(gname, "main")
        gid = g.get("Id") or ""
        members_now = int(g.get("TotalMediaCount") or 0)
        prev_mem = int((prev_gr.get(gname) or {}).get("members") or 0)
        exact_pref = grp_pref_map.get(gname, "")
        # Matching channels on the same account for THIS show only (prefix-exact; never 'The' collisions)
        same_acct_cids = [
            tup[0].get("Id")
            for cn, tup in sorted(scanned_all.items())
            if tup[4] == acct and tup[0].get("Id")
            and _group_channel_matches(cn, gname, exact_pref)
        ]
        if prev_mem > members_now and same_acct_cids:
            rec = {
                "action": "group_member_rebind",
                "group": gname,
                "gid": gid,
                "acct": acct,
                "members_before": members_now,
                "rebind_cids": len(same_acct_cids),
            }
            if patrol_write and "group_member_rebind" in live_set and heals_done < max_heals and acct in clients:
                cli = clients[acct]
                ok = cli.add_channels_to_group(gid, same_acct_cids)
                verified = bool(ok)
                if ok and hasattr(cli, "list_groups"):
                    try:
                        gafter = next((x for x in cli.list_groups() if x.get("Id") == gid), None)
                        if isinstance(gafter, dict):
                            verified = int(gafter.get("TotalMediaCount") or 0) >= len(same_acct_cids)
                    except Exception:
                        pass
                rec["mode"] = "live"
                rec["ok"] = bool(ok)
                rec["verified"] = bool(verified)
                executed.append(rec)
                heals_done += 1
            else:
                rec["mode"] = "shadow"
                shadowed.append(rec)

        gdesc = html.unescape(g.get("Description") or "")
        if not (bool(gdesc.strip()) and not BANNED.search(gdesc)):
            new_gdesc = MC.clean_public_text(gdesc, fallback=f"{gname}：英語原聲節目合輯。")
            rec = {
                "action": "channel_desc_rewrite",
                "target_type": "group",
                "target": gname,
                "gid": gid,
                "acct": acct,
                "new_desc": new_gdesc[:140],
            }
            if patrol_write and "channel_desc_rewrite" in live_set and heals_done < max_heals and acct in clients:
                cli = clients[acct]
                ok = cli.update_private_channel(
                    gid,
                    g.get("Name") or gname,
                    new_gdesc,
                    thumb=None,
                    channel_type=str(g.get("ChannelType") or "2"),
                    itemtype=7,
                )
                verified = bool(ok)
                if ok and hasattr(cli, "list_groups"):
                    try:
                        gafter = next((x for x in cli.list_groups() if x.get("Id") == gid), None)
                        if isinstance(gafter, dict):
                            agd = html.unescape(gafter.get("Description") or "")
                            verified = bool(agd.strip()) and not BANNED.search(agd)
                    except Exception:
                        pass
                rec["mode"] = "live"
                rec["ok"] = bool(ok)
                rec["verified"] = bool(verified)
                executed.append(rec)
                heals_done += 1
            else:
                rec["mode"] = "shadow"
                shadowed.append(rec)

    return {
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "patrol_write": bool(patrol_write),
        "live_actions": sorted(live_set),
        "shadow_actions": sorted(shadow_set),
        "shadow_until": shadow_until,
        "max_heals_per_run": max_heals,
        "executed_count": len(executed),
        "shadow_count": len(shadowed),
        "executed": executed,
        "shadowed": shadowed[:40],
        "skipped": skipped[:30],
    }


def merge_account_scan(
    acct: str,
    sc: dict,
    gr: dict,
    *,
    scanned_all: dict,
    groups: dict,
    grp_accts: dict,
    prefix_accts: dict | None = None,
    notes: list | None = None,
) -> None:
    """Merge one account's channels & groups without letting stale non-owner ghosts clobber owners."""
    p_accts = prefix_accts or {}
    sorted_prefs = sorted(p_accts.keys(), key=len, reverse=True)
    for cname, tup in (sc or {}).items():
        owner = None
        for pref in sorted_prefs:
            if cname.startswith(pref):
                owner = p_accts[pref]
                break
        if owner and acct != owner:
            if notes is not None:
                notes.append(f"忽略非主屬帳號 [{acct}] 同名殘留頻道: {cname}")
            continue
        if cname not in scanned_all or (owner and acct == owner):
            scanned_all[cname] = tup

    for gname, g in (gr or {}).items():
        owner = grp_accts.get(gname, "main")
        if acct != owner:
            if notes is not None:
                notes.append(f"忽略非主屬帳號 [{acct}] 同名殘留分組: {gname}")
            continue
        groups[gname] = g


def prefix_accounts(pol=None, accts_state=None, grp_accts=None):
    """Map each active pit channel prefix -> owning account."""
    pol = pol if pol is not None else _load_policies()
    ga = grp_accts if grp_accts is not None else group_accounts(pol, accts_state)
    out = {}
    for p in ((pol.get("pipeline") or {}).get("pits") or []):
        if p.get("status") == "paused":
            continue
        pref = (p.get("prefix") or "").strip()
        srch = (p.get("search") or pref).strip()
        gname = _GROUP_ALIASES.get(srch, srch)
        if pref:
            out[pref] = ga.get(gname, "main")
    return out


def main():
    pol = _load_policies()
    accts_state = _load_accounts()
    scope = active_scope(pol)
    grp_accts = group_accounts(pol, accts_state)
    pref_accts = prefix_accounts(pol, accts_state, grp_accts)

    # Multi-account scan list: all managed_accounts + any group owner
    managed = list((pol.get("allocation") or {}).get("managed_accounts") or ["main", "fleet6591"])
    needed_accts = []
    for a in ["main"] + managed + sorted(grp_accts.values()):
        if a and a not in needed_accts:
            needed_accts.append(a)

    rep = {"at": time.strftime("%F %T"), "channels": {}, "groups": {},
           "drifts": [], "verdict": "GREEN"}
    scanned_all, groups, clients, unscanned_accts = {}, {}, {}, set()
    try:
        for acct in needed_accts:
            try:
                sc, gr, cli = _scan_account(acct, scope)
                if sc is None:
                    unscanned_accts.add(acct)
                    rep.setdefault("notes", []).append(f"acct [{acct}] skipped (credentials not in env)")
                    continue
                merge_account_scan(
                    acct,
                    sc,
                    gr,
                    scanned_all=scanned_all,
                    groups=groups,
                    grp_accts=grp_accts,
                    prefix_accts=pref_accts,
                    notes=rep.setdefault("notes", []),
                )
                clients[acct] = cli
            except Exception as ex:
                if acct == "main":
                    raise
                unscanned_accts.add(acct)
                rep.setdefault("notes", []).append(f"acct [{acct}] scan err: {str(ex)[:80]}")

        st = _rj(STATE_PATH, {}) or {}
        runs = st.get("runs") or []
        prev = runs[0] if runs else {}
        prev_ch = prev.get("channels", {}) if isinstance(prev, dict) else {}
        prev_gr = prev.get("groups", {}) if isinstance(prev, dict) else {}
        api_audit = load_ting_audit()
        if api_audit and api_audit.get("by_cid"):
            rep["api_audit_at"] = api_audit.get("at")

        red, amber = [], []
        for n, (c, count, nocover, _titles, acct, _items) in sorted(scanned_all.items()):
            desc = html.unescape(c.get("Description") or "")
            thumb = c.get("Thumb") or ""
            entry = {
                "count": count,
                "cover_ok": bool(thumb) and "default.png" not in thumb,
                "desc_ok": bool(desc.strip()) and not BANNED.search(desc),
                "ep_nocover": [t for _, t, _ in nocover[:10]],
            }
            if acct != "main":
                entry["acct"] = acct
            proc_mids = {it.get("mid") for it in (_items or []) if it.get("processing") and it.get("mid")}
            live_mids = _live_web_mids(_items, count)
            aud = _lookup_audit(api_audit, c.get("Id") or "", n)
            if aud is not None:
                raw_no_aud = aud.get("no_audio_mids") or []
                # Ignore episodes still actively transcoding ("正在处理") and deleted API-cache ghosts
                # already evicted from authoritative Web listing to prevent transient false AMBER.
                no_aud = []
                evicted_ghosts = 0
                for x in raw_no_aud:
                    x_mid = x.get("mid") if isinstance(x, dict) else x
                    if x_mid in proc_mids:
                        continue
                    if live_mids is not None and x_mid and x_mid not in live_mids:
                        evicted_ghosts += 1
                        continue
                    no_aud.append(x)
                no_aud_mids = {
                    (x.get("mid") if isinstance(x, dict) else x)
                    for x in raw_no_aud
                    if x
                }
                no_lrc = [
                    m for m in (aud.get("missing_lrc_mids") or [])
                    if m
                    and m not in no_aud_mids
                    and m not in proc_mids
                    and (live_mids is None or m in live_mids)
                ]
                aud_complete = aud.get("fetch_ok", True) is not False and not aud.get("partial", False)
                entry["api_audit"] = {
                    "has_audited": aud.get("has_audited"),
                    "public_count": aud.get("public_count"),
                    "private_count": aud.get("private_count"),
                    "no_audio_count": len(no_aud),
                    "missing_lrc_count": len(no_lrc),
                }
                if evicted_ghosts:
                    rep.setdefault("notes", []).append(f"API稽核: {n} 略過 {evicted_ghosts} 篇已刪除快取殘留")
                if not aud_complete:
                    entry["api_audit"]["partial"] = True
                    rep.setdefault("notes", []).append(f"API稽核: {n} 單集分頁未完整抓取")
                if no_aud:
                    sample_t = (no_aud[0].get("title") if isinstance(no_aud[0], dict) else str(no_aud[0]))[:40]
                    amber.append(f"{n}: API偵測 {len(no_aud)} 篇缺音檔孤兒（例：{sample_t}）")
                if aud.get("has_audited") is False:
                    rep.setdefault("notes", []).append(f"API稽核: {n} 尚未通過公開審核 (HasAudited=false)")
            p = prev_ch.get(n) or {}
            if count < (p.get("count") or 0):
                d = f"{n}: 篇數 {p.get('count')}→{count}（回落）"
                rep["drifts"].append(d)
                amber.append(d)
            if not entry["cover_ok"]:
                amber.append(f"{n}: 頻道封面缺失")
            if not entry["desc_ok"]:
                amber.append(f"{n}: 簡介缺失或含禁語")
            if nocover:
                amber.append(f"{n}: {len(nocover)} 篇缺封面（例：{nocover[0][1]}）")
            if count == 0 and (p.get("count") or 0) > 0:
                red.append(f"{n}: 頻道被清空（{p.get('count')}→0）")
            rep["channels"][n] = entry

        for n in scope["groups"]:
            g = groups.get(n)
            if not g:
                owner_acct = grp_accts.get(n, "main")
                if owner_acct in unscanned_accts:
                    rep.setdefault("notes", []).append(f"分組 {n}（{owner_acct}）略過檢查")
                    continue
                if is_in_day0_grace(n, scope):
                    rep.setdefault("notes", []).append(f"INFO: 新船分組 {n} 處於 48h Day-0 寬限期（不報 RED）")
                    continue
                red.append(f"分組缺失: {n}")
                continue
            members = g.get("TotalMediaCount") or 0
            gdesc = html.unescape(g.get("Description") or "")
            gthumb = g.get("Thumb") or g.get("ThumbUrl") or ""
            entry = {
                "members": members,
                "desc_ok": bool(gdesc.strip()) and not BANNED.search(gdesc),
                "cover_ok": bool(gthumb) and "default.png" not in gthumb,
            }
            p = prev_gr.get(n) or {}
            if members < (p.get("members") or 0):
                d = f"分組 {n}: 成員 {p.get('members')}→{members}（掉出）"
                rep["drifts"].append(d)
                amber.append(d)
            if not entry["desc_ok"]:
                amber.append(f"分組 {n}: 簡介缺失或含禁語")
            if not entry["cover_ok"]:
                amber.append(f"分組 {n}: 封面缺失")
            rep["groups"][n] = entry

        # P4.1 Guarded Self-Healing (dual-gated: PATROL_WRITE=1 + policies.patrol.p41)
        patrol_write = (os.environ.get("PATROL_WRITE") == "1") and bool((pol.get("patrol") or {}).get("write", True))
        heal_res = plan_and_apply_p41(
            pol=pol,
            accts_state=accts_state,
            scanned_all=scanned_all,
            groups=groups,
            group_accts_map=grp_accts,
            clients=clients,
            prev_gr=prev_gr,
            patrol_write=patrol_write,
            api_audit=api_audit,
        )
        rep["p41_heal"] = {
            "patrol_write": heal_res["patrol_write"],
            "executed_count": heal_res["executed_count"],
            "shadow_count": heal_res["shadow_count"],
        }
        try:
            hlog = _rj(HEAL_LOG_PATH, {"v": 1, "runs": []}) or {"v": 1, "runs": []}
            hlog.setdefault("runs", []).insert(0, heal_res)
            hlog["runs"] = hlog["runs"][:30]
            os.makedirs(os.path.dirname(HEAL_LOG_PATH) or ".", exist_ok=True)
            with open(HEAL_LOG_PATH, "w", encoding="utf-8") as f:
                json.dump(hlog, f, ensure_ascii=False, indent=1)
        except Exception as ex:
            log(f"heal log write err: {str(ex)[:60]}")

        fb, famber = fleet_heartbeat(scope["fleet"])
        rep["fleet"] = fb
        amber += famber
        pits_report(rep, pol)

        # B1: Cross-repo shared modules audit (eudic_slots.py + media_core.py + ntfy.py)
        try:
            sh = shared_modules_drift(pol)
            rep["shared_copies"] = sh
            rep["slot_copies"] = sh.get("eudic_slots.py") or eudic_slots_drift()
            for mod_name, dr in sh.items():
                if dr.get("status") == "drift":
                    amber.append(f"{mod_name} 三倉副本漂移：{dr['message']}")
        except Exception as e:
            rep["slot_copies"] = {"status": "error", "message": str(e)[:160]}

        # v2 per-account upload slots view
        try:
            sl = slots_summary(os.path.dirname(STATE_PATH) or ".", pol)
            rep["slots"] = sl
            for acct, info in (sl.get("by_acct") or {}).items():
                if info["live"] >= info["cap"]:
                    rep.setdefault("notes", []).append(
                        f"upload slots [{acct}] {info['live']}/{info['cap']} full"
                    )
        except Exception:
            rep["slots"] = {"live": None, "err": "read fail"}

        rep["verdict"] = "RED" if red else ("AMBER" if amber else "GREEN")
        rep["accounts_scanned"] = sorted(clients.keys())

        runs.insert(0, {k: rep[k] for k in ("at", "verdict", "channels", "groups",
                                            "drifts", "fleet", "pits", "slots")})
        st["runs"] = runs[:30]
        os.makedirs(os.path.dirname(STATE_PATH) or ".", exist_ok=True)
        with open(STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=1)

        print(json.dumps(rep, ensure_ascii=False, indent=1))
        lines = [
            f"verdict={rep['verdict']}｜帳號 {len(clients)}｜頻道 {len(rep['channels'])}｜"
            f"分組 {len(rep['groups'])}｜P4.1 實修 {heal_res['executed_count']} / 乾跑 {heal_res['shadow_count']}"
        ]
        lines += [f"⚠ {d}" for d in (red + amber)[:6]]
        if rep["drifts"]:
            lines.append("漂移：" + "；".join(rep["drifts"][:3]))
        lines.append(f"艦隊：{rep['fleet']}")
        ntfy(f"patrol: {rep['verdict']}", "\n".join(lines) or "全艦正常",
             4 if rep["verdict"] != "GREEN" else 1)
        log("patrol done")
    finally:
        for cli in clients.values():
            try:
                cli.close()
            except Exception:
                pass


if __name__ == "__main__":
    main()
