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
import argparse
import calendar
import glob
import hashlib
import html
import json
import os
import re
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
MANAGED_CHANNELS_PATH = os.path.join(_REPO, "state", "managed_channels.json")
STATE_PATH = os.environ.get("PATROL_STATE", os.path.join(_REPO, "state", "patrol-state.json"))
HEAL_LOG_PATH = os.environ.get("PATROL_HEAL_LOG", os.path.join(_REPO, "state", "patrol-heal-log.json"))
BUCKET_FP_PATH = os.environ.get("BUCKET_FP_PATH", os.path.join(_REPO, "state", "bucket_fingerprints.json"))
TING_AUDIT_PATH = os.environ.get("TING_AUDIT_PATH", "")
BUL_CID = os.environ.get("PODCAST_CID", "")

MAX_PAGES = int(os.environ.get("PATROL_MAX_PAGES", "50"))
BANNED = MC.BANNED_DESC_RE
DAY0_GRACE_HOURS = 48.0
TRANSCODE_GRACE_SEC = int(os.environ.get("PATROL_TRANSCODE_GRACE_SEC", "2700"))
SUBTITLE_REQUEUE_MAX_ATTEMPTS = 3
SUBTITLE_REQUEUE_BACKOFF_SECS = (24 * 3600, 72 * 3600)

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


def _parse_iso_ts(val) -> float | None:
    """Parse ISO-8601 UTC string, YYYY-MM-DD HH:MM:SS, or numeric epoch to UNIX seconds."""
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        v = float(val)
        return (v / 1000.0) if v > 1e12 else v
    s = str(val).strip()
    if not s:
        return None
    if re.fullmatch(r"\d{10,13}", s):
        v = float(s)
        return (v / 1000.0) if v > 1e12 else v
    from datetime import datetime, timezone as _tz
    try:
        iso = s[:-1] + "+00:00" if s.endswith("Z") else s
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_tz.utc)
        return dt.timestamp()
    except Exception:
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S"):
        try:
            return float(calendar.timegm(time.strptime(s[:19], fmt)))
        except Exception:
            continue
    return None


def _extract_entry_created_ts(ep_entry, article_times: dict | None = None) -> float | None:
    created_raw = None
    mid = ""
    if isinstance(ep_entry, dict):
        created_raw = ep_entry.get("created_at") or ep_entry.get("create_time")
        mid = str(ep_entry.get("mid") or "")
    elif isinstance(ep_entry, str):
        mid = ep_entry
    if not created_raw and mid and isinstance(article_times, dict):
        created_raw = article_times.get(mid)
    return _parse_iso_ts(created_raw)


def _load_recent_part_uploads(repo_root: str | None = None) -> dict[tuple[str, str], float]:
    """Read local trail/*_parts.jsonl to map (cid, title[:48].lower()) -> latest UTC upload epoch."""
    root = repo_root or _REPO
    trail_dir = os.path.join(root, "trail")
    out: dict[tuple[str, str], float] = {}
    if not os.path.isdir(trail_dir):
        return out
    try:
        for fn in sorted(os.listdir(trail_dir)):
            if not fn.endswith("_parts.jsonl"):
                continue
            fp = os.path.join(trail_dir, fn)
            try:
                with open(fp, encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            rec = json.loads(line)
                        except Exception:
                            continue
                        if not isinstance(rec, dict):
                            continue
                        ts = _parse_iso_ts(rec.get("ts"))
                        cid = str(rec.get("cid") or "").strip()
                        title = str(rec.get("title") or "").strip()[:48].lower()
                        if ts and cid and title:
                            key = (cid, title)
                            if ts > out.get(key, 0.0):
                                out[key] = ts
            except Exception:
                continue
    except Exception:
        pass
    return out


def _load_recent_part_uploads_by_mid(repo_root: str | None = None) -> dict[str, float]:
    """Read local trail/*_parts.jsonl to map bare UUID mid -> latest UTC upload epoch."""
    root = repo_root or _REPO
    trail_dir = os.path.join(root, "trail")
    out: dict[str, float] = {}
    if not os.path.isdir(trail_dir):
        return out
    try:
        for fn in sorted(os.listdir(trail_dir)):
            if not fn.endswith("_parts.jsonl"):
                continue
            fp = os.path.join(trail_dir, fn)
            try:
                with open(fp, encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            rec = json.loads(line)
                        except Exception:
                            continue
                        if not isinstance(rec, dict):
                            continue
                        ts = _parse_iso_ts(rec.get("ts"))
                        mid = str(rec.get("mid") or "").strip()
                        if ts and mid and not mid.endswith(".mp3"):
                            if ts > out.get(mid, 0.0):
                                out[mid] = ts
            except Exception:
                continue
    except Exception:
        pass
    return out


def _infer_api_tz_offset_sec(
    api_audit: dict | None,
    recent_uploads: dict | None,
    recent_by_mid: dict | None = None,
) -> float:
    """Calibrate Eudic App API server-timezone skew (e.g. +7h/+8h stamped as 'Z') by comparing
    ting_audit general article_times AND no_audio_mids timestamps against true-UTC
    trail/*_parts.jsonl entries (so non-routines repos like tf-engine/htf-engine also benefit)."""
    if not isinstance(api_audit, dict) or (not recent_uploads and not recent_by_mid):
        return 0.0
    ru = recent_uploads if isinstance(recent_uploads, dict) else {}
    rm = recent_by_mid if isinstance(recent_by_mid, dict) else {}
    by_cid = api_audit.get("by_cid") or {}
    diffs: list[float] = []

    def _record_diff(c_ts: float | None, u_ts: float | None) -> None:
        if c_ts is None or u_ts is None:
            return
        diff = c_ts - u_ts
        rounded_h = round(diff / 3600.0)
        if -12 <= rounded_h <= 14 and abs(diff - rounded_h * 3600.0) <= 300.0:
            diffs.append(float(rounded_h * 3600))

    for cid, aud in by_cid.items():
        if not isinstance(aud, dict):
            continue
        # 1) no_audio_mids entries (legacy path)
        for x in (aud.get("no_audio_mids") or []):
            if not isinstance(x, dict):
                continue
            c_ts = _parse_iso_ts(x.get("created_at") or x.get("create_time"))
            mid = str(x.get("mid") or "").strip()
            t_key = str(x.get("title") or "").strip()[:48].lower()
            u_ts = rm.get(mid) if mid else None
            if u_ts is None and t_key:
                u_ts = ru.get((cid, t_key))
            _record_diff(c_ts, u_ts)

        # 2) General article_times across ALL audited episodes (works even with 0 no_audio_mids)
        art_times = aud.get("article_times")
        if isinstance(art_times, dict) and art_times:
            art_titles = aud.get("article_titles") if isinstance(aud.get("article_titles"), dict) else {}
            if not art_titles and isinstance(aud.get("articles"), list):
                art_titles = {
                    str(it.get("mid") or ""): str(it.get("title") or "")
                    for it in aud["articles"]
                    if isinstance(it, dict) and it.get("mid")
                }
            for mid, raw_ts in art_times.items():
                c_ts = _parse_iso_ts(raw_ts)
                if c_ts is None:
                    continue
                u_ts = rm.get(str(mid).strip())
                if u_ts is None:
                    t_raw = str(art_titles.get(mid) or "").strip()
                    t_key = t_raw[:48].lower()
                    if t_key:
                        u_ts = ru.get((cid, t_key))
                    if u_ts is None and t_raw:
                        t_base = re.sub(r"\s*[（(]\s*\d+\s*/\s*\d+\s*[）)]\s*$", "", t_raw).strip()[:48].lower()
                        if t_base and t_base != t_key:
                            u_ts = ru.get((cid, t_base))
                _record_diff(c_ts, u_ts)

    if not diffs:
        return 0.0
    diffs.sort()
    return diffs[len(diffs) // 2]


def load_bucket_fingerprints(path: str | None = None) -> dict:
    """Load state/bucket_fingerprints.json ({v, updated_at, buckets: {cid: {...}}})."""
    p = path if path is not None else BUCKET_FP_PATH
    data = _rj(p, None)
    if not isinstance(data, dict) or not isinstance(data.get("buckets"), dict):
        return {"v": 1, "updated_at": "", "buckets": {}}
    return data


def save_bucket_fingerprints(fp_data: dict, path: str | None = None) -> None:
    p = path if path is not None else BUCKET_FP_PATH
    fp_data["v"] = 1
    fp_data["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(fp_data, f, ensure_ascii=False, indent=1)
        f.write("\n")


def is_rolling_full_audit_due(cid: str, day_of_year: int | None = None, modulo: int = 7) -> bool:
    """Deterministic hash (cid + day-of-year) 1/N rolling full audit selector.

    Using (sha256(cid) + day_of_year) % modulo == 0 guarantees uniform 1/N daily work
    AND 100% bucket coverage across every N consecutive days (zero birthday-collision gaps).
    """
    m = max(1, int(modulo))
    doy = time.gmtime().tm_yday if day_of_year is None else int(day_of_year)
    h = int(hashlib.sha256(str(cid or "").encode("utf-8")).hexdigest()[:8], 16)
    return ((h + doy) % m) == 0


def _is_within_transcode_grace(
    ep_entry,
    snapshot_ts: float | None,
    now_ts: float | None = None,
    *,
    grace_sec: int = TRANSCODE_GRACE_SEC,
    article_times: dict | None = None,
    cid: str = "",
    recent_uploads: dict | None = None,
    first_seen_map: dict | None = None,
    channel_active_upload: bool = False,
    api_tz_offset_sec: float = 0.0,
) -> bool:
    """Return True if a no_audio episode is within TRANSCODE_GRACE_SEC (45m) of upload/first-seen.

    Precedence (strictly evaluated against snapshot_ts):
    1. Local trail/*_parts.jsonl exact true-UTC upload timestamp matching (cid, title prefix)
       (immune to Eudic App API server-local-time-as-UTC +7h/+8h timestamp skew).
    2. Explicit per-article created_at from ting_audit.cjs App JSON (adjusted by calibrated
       api_tz_offset_sec when known).
    3. Persistent no_audio_first_seen[mid] grace (45m from first sighting) ONLY when no true-UTC
       timestamp is available (missing or uncalibrated future API timestamp) AND the channel/account
       shows active upload evidence (new/growing channel, recent media_latest_time, or active slot/lease).
    """
    if grace_sec <= 0:
        return False
    ref_ts = snapshot_ts if snapshot_ts is not None else (time.time() if now_ts is None else now_ts)

    # Source 1: exact local true-UTC upload timestamp from trail/*_parts.jsonl
    if cid and isinstance(recent_uploads, dict) and isinstance(ep_entry, dict):
        t_key = str(ep_entry.get("title") or "").strip()[:48].lower()
        up_ts = recent_uploads.get((cid, t_key)) if t_key else None
        if up_ts is not None:
            age_s = ref_ts - up_ts
            return -300.0 <= age_s <= float(grace_sec)

    # Source 2: App JSON per-article created_at (adjusted by calibrated server-tz skew if any)
    created_ts = _extract_entry_created_ts(ep_entry, article_times=article_times)
    if created_ts is not None:
        adj_ts = created_ts - float(api_tz_offset_sec or 0.0)
        age_s = ref_ts - adj_ts
        if -300.0 <= age_s <= float(grace_sec):
            return True
        if age_s > float(grace_sec):
            return False
        # age_s < -300.0 indicates an uncalibrated future server-timezone timestamp (e.g. Eudic +7h/+8h);
        # fall through to Source 3 bounded first-seen grace if channel is actively uploading.

    # Source 3: bounded 45m first-seen grace during active upload when true-UTC timestamp unavailable
    mid = (ep_entry.get("mid") if isinstance(ep_entry, dict) else ep_entry) or ""
    if mid and isinstance(first_seen_map, dict):
        seen_ts = _parse_iso_ts(first_seen_map.get(mid))
        if seen_ts is not None:
            age_s = ref_ts - seen_ts
            return -300.0 <= age_s <= float(grace_sec)
        if channel_active_upload:
            first_seen_map[mid] = ref_ts
            return True
    return False


def _parse_next_link(link_header: str) -> str:
    """Extract rel=\"next\" URL from an HTTP Link header (RFC 5988)."""
    if not link_header or not isinstance(link_header, str):
        return ""
    for part in link_header.split(","):
        if 'rel="next"' in part or "rel='next'" in part:
            m = re.search(r"<([^>]+)>", part)
            if m:
                return m.group(1).strip()
    return ""


def _pit_lang(p: dict, repo_root: str = _REPO) -> str:
    """Resolve canonical language ('en' | 'es') for a policies.pipeline.pits entry."""
    raw = str((p or {}).get("lang") or "").strip().lower()
    if raw in ("en", "es"):
        return raw
    fam = str((p or {}).get("family") or "").strip()
    if fam:
        if os.path.isfile(os.path.join(repo_root, "shows", "es", fam, "config.json")):
            return "es"
        if os.path.isfile(os.path.join(repo_root, "shows", "en", fam, "config.json")):
            return "en"
        sc = _rj(os.path.join(repo_root, "podcast", f"{fam}_onboard.json"))
        if isinstance(sc, dict):
            sl = str(sc.get("lang") or "").strip().lower()
            if sl in ("en", "es"):
                return sl
    return "en"


def group_accounts(pol=None, accts_state=None, *, lang="en", repo_root=None):
    """Map each active pit's display group name → owning account (defaults to 'main')."""
    pol = pol if pol is not None else _load_policies()
    accts_state = accts_state if accts_state is not None else _load_accounts()
    root = repo_root or _REPO
    lang_f = str(lang or "en").strip().lower()
    if lang_f in ("all", "*"):
        lang_f = ""
    p_anch = ((pol.get("allocation") or {}).get("series_anchor") or {})
    s_anch = (accts_state.get("series_anchor") or {})
    chans = (accts_state.get("channels") or {})
    out = {}
    for p in ((pol.get("pipeline") or {}).get("pits") or []):
        if p.get("status") == "paused":
            continue
        if lang_f and _pit_lang(p, root) != lang_f:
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
            for sp in sorted(glob.glob(os.path.join(root, "shows", "*", fam, "config.json"))):
                sc = _rj(sp, {}) or {}
                if isinstance(sc, dict) and sc.get("assigned_acct"):
                    acct = str(sc["assigned_acct"])
                    break
        if not acct:
            sc = _rj(os.path.join(root, "podcast", f"{fam}_onboard.json"), {}) or {}
            if isinstance(sc, dict) and sc.get("assigned_acct"):
                acct = str(sc["assigned_acct"])
        if not acct:
            for c in chans.values():
                if not isinstance(c, dict) or (c.get("source") or "").lower() == "test":
                    continue
                if (fam and c.get("source") == fam) or (pref and (c.get("name") or "").startswith(pref)):
                    acct = c.get("acct")
                    break
        out[gname] = acct or ("fleet6591" if lang_f == "es" else "main")
    return out


def _show_engine_for(fam: str, repo_root: str) -> str:
    """Check shows/{lang}/{fam}/config.json for engine='fleet_v2' vs 'legacy'."""
    for p in sorted(glob.glob(os.path.join(repo_root, "shows", "*", fam, "config.json"))):
        cfg = _rj(p)
        if isinstance(cfg, dict) and cfg.get("engine"):
            return str(cfg["engine"])
    sc = _rj(os.path.join(repo_root, "podcast", f"{fam}_onboard.json"))
    if isinstance(sc, dict) and sc.get("engine"):
        return str(sc["engine"])
    return "legacy"


def active_scope(pol=None, repo_root=None, *, lang="en"):
    """Derive active ship prefixes, groups, paused families, and fleet workflows from policies.json (strictly isolated by lang)."""
    pol = pol if pol is not None else _load_policies()
    root = repo_root or _REPO
    lang_k = str(lang or "en").strip().lower()
    if lang_k not in ("en", "es"):
        lang_k = "en"
    pits = ((pol.get("pipeline") or {}).get("pits") or [])
    prefixes, groups, paused, active_routines = [], [], set(), []
    group_to_fam = {}
    group_gids = {}
    group_aliases = {}
    for p in pits:
        if not isinstance(p, dict):
            continue
        if _pit_lang(p, root) != lang_k:
            continue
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
    if lang_k == "en":
        if not prefixes:
            prefixes = ["The Tim Ferriss Show #", "How To Fail", "On Being"]
        if not groups:
            groups = ["Tim Ferriss Show", "How To Fail With Elizabeth Day", "On Being with Krista Tippett"]

    if lang_k == "es":
        routines_wfs = [("patrol", 36)]
        if any(_show_engine_for(fam, root) == "fleet_v2" for fam in active_routines):
            routines_wfs.append(("fleet-daily", 36))
        fleet = {"routines": routines_wfs}
    else:
        routines_wfs = [("housekeeping", 36), ("sweep", 9 * 24), ("patrol", 36)]
        has_fleet_v2 = False
        for fam in active_routines:
            if _show_engine_for(fam, root) == "fleet_v2":
                has_fleet_v2 = True
                continue
            wf_name = "podcast-sync" if fam == "bulwark" else f"{fam}-daily"
            routines_wfs.append((wf_name, 36))
        if has_fleet_v2:
            routines_wfs.append(("fleet-daily", 36))

        fleet = {
            "tf-engine": [("tff-sync", 36), ("tff-keepalive", 36)],
            "htf-engine": [("htf-sync", 36), ("htf-keepalive", 36)],
            "routines": routines_wfs,
        }
    return {
        "lang": lang_k,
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
    """Return True if a newly onboarded ship is within 48h of generated_at/created_at (Day-0 grace)."""
    now_ts = time.time() if now_ts is None else now_ts
    fam = (scope.get("group_to_fam") or {}).get(group_name) or ""
    if not fam:
        return False
    for rel in (os.path.join("state", "ships", f"{fam}.json"),
                os.path.join("podcast", f"{fam}_onboard.json"),
                os.path.join("shows", "es", fam, "config.json"),
                os.path.join("shows", "en", fam, "config.json")):
        sc = _rj(os.path.join(repo_root, rel))
        if not isinstance(sc, dict):
            continue
        gen = (sc.get("generated_at") or sc.get("created_at") or "").strip()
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


def _list_repo_workflows(repo: str, gh_h: dict) -> list[dict]:
    """Fetch all workflows for a GitHub repo with per_page=100 and Link rel=\"next\" pagination."""
    url = f"{GH}/repos/b921603/{repo}/actions/workflows?per_page=100"
    out: list[dict] = []
    seen_urls: set[str] = set()
    for _ in range(20):
        if not url or url in seen_urls:
            break
        seen_urls.add(url)
        r = requests.get(url, headers=gh_h, timeout=30)
        sc = getattr(r, "status_code", 200)
        if isinstance(sc, int) and sc >= 400:
            raise RuntimeError(f"workflows http {sc}")
        data = r.json() if hasattr(r, "json") else {}
        out.extend(data.get("workflows", []) if isinstance(data, dict) else [])
        hdrs = getattr(r, "headers", None)
        link_val = (hdrs.get("Link") or hdrs.get("link") or "") if hasattr(hdrs, "get") else ""
        url = _parse_next_link(link_val) if isinstance(link_val, str) else ""
    return out


def fleet_heartbeat(fleet=None):
    fleet = fleet or active_scope()["fleet"]
    gh_h = _gh_headers()
    segs, amber = [], []
    for repo, wfs in fleet.items():
        parts = []
        try:
            wfl = _list_repo_workflows(repo, gh_h)
            ids = {w["name"]: w["id"] for w in wfl if isinstance(w, dict) and w.get("name")}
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


def channel_scan(client: MC.MediaClient, cid: str, max_pages: int | None = None):
    """→ (count, nocover[(mid, title, processing)], titles_norm_set, items_meta)。"""
    pages = MAX_PAGES if max_pages is None else max(1, int(max_pages))
    items = client.list_channel_media(cid, sortbys=(0,), max_pages=pages)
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
    bul_active = (scope.get("lang", "en") == "en") and ("bulwark" not in scope["paused"])
    prot_ids = MC.parse_channel_id_set(os.environ.get("PROTECTED_CHANNEL_IDS", ""))

    ships = {}
    if prefixes or (bul_active and BUL_CID):
        for c in client.list_channels():
            cid = str(c.get("Id") or "").strip().lower()
            if cid and cid in prot_ids:
                continue
            n = html.unescape(c.get("Name") or "")
            if (prefixes and n.startswith(prefixes)) or (bul_active and BUL_CID and c.get("Id") == BUL_CID):
                ships[n] = c
    groups = {}
    if want_groups or group_gids or group_aliases:
        raw_groups = client.list_groups()
        # Pass 1: exact canonical group name or anchored trail/{fam}_group.json gid
        for c in raw_groups:
            gid = str(c.get("Id") or "").strip().lower()
            if gid and gid in prot_ids:
                continue
            n = html.unescape(c.get("Name") or "")
            if n in want_groups:
                groups[n] = c
            elif gid and gid in group_gids:
                groups.setdefault(group_gids[gid], c)
        # Pass 2: fallback short-name / anchored-name alias (e.g. banned full show_name fallback)
        for c in raw_groups:
            gid = str(c.get("Id") or "").strip().lower()
            if gid and gid in prot_ids:
                continue
            n = html.unescape(c.get("Name") or "")
            if n in group_aliases:
                groups.setdefault(group_aliases[n], c)
    return ships, groups


def pits_report(rep, pol=None, repo_root=None, *, lang="en"):
    """坑位完成度：本倉 routines 節目直接讀本地 trail/{slug}-pit.json（零 HTTP／零 CDN 延遲），
    跨倉外部節目（tff/htf）維持 raw.githubusercontent.com 讀取；嚴格依 lang 隔離。"""
    pol = (pol if pol is not None else _load_policies()).get("pipeline", {})
    root = repo_root or _REPO
    lang_k = str(lang or "en").strip().lower()
    out = []
    for p in pol.get("pits", []):
        if _pit_lang(p, root) != lang_k:
            continue
        fam = p["family"]
        cnt = sum(v["count"] for k, v in rep["channels"].items()
                  if k.startswith(p["prefix"]))
        pit = {"family": fam, "mode": p["mode"], "platform": cnt}
        if p.get("status") == "paused":
            pit["mode"] = "paused"
            pit["pause_note"] = p.get("pause_note", "")
            out.append(pit)
            continue
        if fam not in _PEER_REPOS:
            local_p = os.path.join(root, "trail", f"{fam}-pit.json")
            if os.path.exists(local_p):
                rr = _rj(local_p)
                if isinstance(rr, dict) and rr.get("protocol") == "pit-status/1":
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
        else:
            src = PIT_REPORTS.get(fam) or f"https://raw.githubusercontent.com/{_PEER_REPOS[fam]}/main/trail/pit-status.json"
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


def slots_summary(state_dir, pol=None, token=None):
    """v2 per-account slot/lease pool summary.
    Reads live slots-state branch (slots/{acct}.json) when token is present and local
    upload_slots.json is absent/tombstoned; falls back to local upload_slots.json for offline tests."""
    pol = pol if pol is not None else _load_policies()
    alloc = pol.get("allocation") or {}
    default_cap = int(alloc.get("slots_per_account") or 5)
    sp = os.path.join(state_dir or ".", "upload_slots.json")
    sv = _rj(sp, None)
    accts_meta = ((_rj(ACCTS_PATH, {}) or {}).get("accounts") or {})
    tok = token if token is not None else (os.environ.get("GH_TOKEN") or os.environ.get("GH_PAT") or "")

    use_local = (
        isinstance(sv, dict)
        and not sv.get("migrated_to")
        and not sv.get("deprecated")
        and (bool(sv.get("slots")) or bool(sv.get("leases")) or not tok)
    )

    now = time.time()
    by_acct = {}
    for a, info in accts_meta.items():
        cap_a = int((info or {}).get("slots") or default_cap)
        by_acct[a] = {"live": 0, "cap": cap_a, "owners": [], "leases": 0}

    live = []
    stale = 0
    total_leases = 0
    stuck_leases = 0
    source = "local"

    if use_local:
        raw_slots = sv.get("slots", [])
        raw_leases = sv.get("leases", [])
        live = [x for x in raw_slots if x.get("exp", 0) > now]
        live_leases = [x for x in raw_leases if x.get("exp", 0) > now]
        stale = (len(raw_slots) - len(live)) + (len(raw_leases) - len(live_leases))
        for x in live:
            a = x.get("acct") or "main"
            entry = by_acct.setdefault(a, {"live": 0, "cap": default_cap, "owners": [], "leases": 0})
            entry["live"] += 1
            ow = x.get("owner")
            if ow and ow not in entry["owners"]:
                entry["owners"].append(ow)
        for lx in live_leases:
            a = lx.get("acct") or "main"
            entry = by_acct.setdefault(a, {"live": 0, "cap": default_cap, "owners": [], "leases": 0})
            entry["leases"] += 1
            total_leases += 1
            ow = lx.get("owner")
            if ow and ow not in entry["owners"]:
                entry["owners"].append(ow)
            started = lx.get("at") or lx.get("started_at") or lx.get("ts")
            if started is not None and (now - float(started)) > 6 * 3600:
                stuck_leases += 1
    elif tok:
        try:
            import eudic_slots as _ES
            managed = list(alloc.get("managed_accounts") or ["main", "fleet6591"])
            accts_to_check = sorted(set(["main"] + managed + list(by_acct.keys())))
            source = "slots-state"
            for a in accts_to_check:
                entry = by_acct.setdefault(a, {"live": 0, "cap": default_cap, "owners": [], "leases": 0})
                st_a, _ = _ES._get_state(tok, a)
                if not isinstance(st_a, dict):
                    continue
                raw_s = st_a.get("slots") or []
                raw_l = st_a.get("leases") or []
                live_s = [x for x in raw_s if x.get("exp", 0) > now]
                live_l = [x for x in raw_l if x.get("exp", 0) > now]
                stale += (len(raw_s) - len(live_s)) + (len(raw_l) - len(live_l))
                for lx in live_l:
                    started = lx.get("at") or lx.get("started_at") or lx.get("ts")
                    if started is not None and (now - float(started)) > 6 * 3600:
                        stuck_leases += 1
                live.extend(live_s)
                entry["live"] += len(live_s)
                entry["leases"] += len(live_l)
                total_leases += len(live_l)
                for x in live_s + live_l:
                    ow = x.get("owner")
                    if ow and ow not in entry["owners"]:
                        entry["owners"].append(ow)
        except Exception:
            source = "slots-state-err"

    for entry in by_acct.values():
        entry["owners"].sort()
    if not by_acct:
        by_acct["main"] = {"live": len(live), "cap": default_cap, "leases": total_leases,
                           "owners": sorted({x.get("owner") for x in live if x.get("owner")})}

    return {
        "source": source,
        "live": len(live),
        "leases": total_leases,
        "stuck_leases": stuck_leases,
        "stale_swept": stale,
        "cap": sum(v["cap"] for v in by_acct.values()),
        "owners": sorted({ow for v in by_acct.values() for ow in v["owners"]}),
        "by_acct": by_acct,
    }


def _creds_for_acct(acct: str) -> tuple[str, str, str]:
    return MC.resolve_account_creds(acct or "main")


def _extract_audit_latest_id(aud: dict | None) -> str:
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


def _scan_account(
    acct,
    scope,
    api_audit=None,
    prev_ch=None,
    fingerprints=None,
    day_of_year=None,
    today_iso=None,
    lang="en",
    managed_ids=None,
):
    """Scan matching channels and groups for one account using an isolated MediaClient.

    App-JSON-first + Delta-Guard + 1/7 rolling full audit optimization:
    - When fingerprints dict is provided AND ting_audit.cjs provides a complete clean snapshot
      whose (item_count, latest_item_id) is unchanged AND the bucket is not in today's
      deterministic 1/7 rolling full-audit queue -> SKIP Web HTML scan completely (0 pages).
    - When the bucket IS due for today's 1/7 rolling full-audit queue -> run full Web HTML
      scan (MAX_PAGES) and stamp last_full_audit.
    - When fingerprint changed (new episode added) but snapshot is clean -> lightweight 1-page
      Web HTML spot-check for newest covers and processing badges.
    - On any anomaly (no_audio, missing_thumb, count shrink) or missing/partial audit -> full
      Web HTML scan (MAX_PAGES).
    """
    u, p, ck = _creds_for_acct(acct)
    if not (u or ck):
        return None, None, None
    cli = MC.MediaClient(user=u, password=p, cookie=ck, lang=lang, managed_ids=managed_ids, log_fn=log)
    cli.login(user=u, password=p, cookie=ck)
    ships, groups = ships_and_groups(cli, scope)
    scanned = {}
    prev_map = prev_ch if isinstance(prev_ch, dict) else {}
    fp_map = fingerprints if isinstance(fingerprints, dict) else None
    today_s = today_iso or time.strftime("%Y-%m-%d", time.gmtime())
    doy = time.gmtime().tm_yday if day_of_year is None else int(day_of_year)

    for n, c in sorted(ships.items()):
        cid = c["Id"]
        aud = _lookup_audit(api_audit, cid, n)
        aud_complete = (
            aud is not None
            and aud.get("fetch_ok", True) is not False
            and not aud.get("partial", False)
            and aud.get("audited_articles") is not None
        )
        prev_cnt = int((prev_map.get(n) or {}).get("count") or 0)
        aud_cnt = int(aud.get("audited_articles") or 0) if aud_complete else -1
        aud_latest = _extract_audit_latest_id(aud) if aud_complete else ""
        has_no_aud = bool(aud.get("no_audio_mids")) if aud_complete else False
        has_missing_thumb = bool(int(aud.get("missing_thumb_count") or 0) > 0) if aud_complete else False
        count_dropped = aud_complete and (aud_cnt < prev_cnt or (aud_cnt == 0 and prev_cnt > 0))
        clean_aud = aud_complete and not has_no_aud and not has_missing_thumb and not count_dropped

        if fp_map is not None:
            prev_fp = fp_map.get(cid) if isinstance(fp_map.get(cid), dict) else None
            unchanged = (
                clean_aud
                and prev_fp is not None
                and int(prev_fp.get("item_count", -1)) == aud_cnt
                and str(prev_fp.get("latest_item_id") or "") == aud_latest
                and aud_cnt > 0
                and bool(aud_latest)
            )
            due_rolling = is_rolling_full_audit_due(cid, doy, modulo=7)
            if not clean_aud:
                count, nocover, titles, items = channel_scan(cli, cid, max_pages=MAX_PAGES)
                latest_id = (items[0].get("mid") if items else "") or aud_latest
                fp_map[cid] = {
                    "item_count": count,
                    "latest_item_id": latest_id,
                    "last_full_audit": today_s,
                    "acct": acct,
                    "title": n,
                }
            elif due_rolling:
                count, nocover, titles, items = channel_scan(cli, cid, max_pages=MAX_PAGES)
                latest_id = aud_latest or (items[0].get("mid") if items else "")
                fp_map[cid] = {
                    "item_count": aud_cnt,
                    "latest_item_id": latest_id,
                    "last_full_audit": today_s,
                    "acct": acct,
                    "title": n,
                }
            elif unchanged:
                # Delta-guard skip: steady unchanged bucket skips Web HTML scan entirely
                count, nocover, titles, items = aud_cnt, [], set(), []
            else:
                _p0_cnt, nocover, titles, items = channel_scan(cli, cid, max_pages=1)
                count = aud_cnt
                latest_id = aud_latest or (items[0].get("mid") if items else "")
                fp_map[cid] = {
                    "item_count": aud_cnt,
                    "latest_item_id": latest_id,
                    "last_full_audit": (prev_fp or {}).get("last_full_audit", ""),
                    "acct": acct,
                    "title": n,
                }
        else:
            if clean_aud:
                # Fast path (backward-compatible when fingerprints omitted): 1-page spot check
                _p0_cnt, nocover, titles, items = channel_scan(cli, cid, max_pages=1)
                count = aud_cnt
            else:
                count, nocover, titles, items = channel_scan(cli, cid, max_pages=MAX_PAGES)
        scanned[n] = (c, count, nocover, titles, acct, items)
    return scanned, groups, cli


def _group_channel_matches(cname: str, gname: str, exact_prefix: str = "") -> bool:
    """Match a channel name to its owning group without single-word ('The') collisions."""
    cn_u = html.unescape(cname or "")
    gn_u = html.unescape(gname or "")
    pref_u = html.unescape(exact_prefix or "")
    if pref_u:
        return cn_u.startswith(pref_u)
    cn_l = cn_u.lower()
    gn_l = gn_u.lower().strip()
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


def _group_prefix_map(pol: dict, *, lang="en", repo_root=None) -> dict[str, str]:
    out = {}
    lang_f = str(lang or "en").strip().lower()
    if lang_f in ("all", "*"):
        lang_f = ""
    root = repo_root or _REPO
    for p in ((pol.get("pipeline") or {}).get("pits") or []):
        if not isinstance(p, dict) or p.get("status") == "paused":
            continue
        if lang_f and _pit_lang(p, root) != lang_f:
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
    subtitle_attempts: dict | None = None,
    now_ts: float | None = None,
) -> dict:
    """P4.1 分階段守衛自癒引擎（純資料可單測＋實戰雙閘保護）。

    live_actions（立即執行寫入，需 patrol_write=True）:
      - channel_desc_rewrite: 修正缺簡介／含禁語頻道與分組（送出更新並即時複驗）
      - group_member_rebind: 重綁脫落之同帳同系列頻道成員（依 pit prefix 精準配對＋複驗）
      - ai_subtitle_requeue: 僅限 VIP 帳號（main）且非 正在处理 且缺 LRC；
        受 subtitle_requeue_attempts[mid] 保護（max_attempts=3，退避 24h -> 72h -> dead_letter）
    shadow_actions（觀察期只記錄計畫，絕不送寫入）:
      - episode_cover_repost: 記錄缺封面單集（跳過 正在处理）
    """
    p41_cfg = ((pol.get("patrol") or {}).get("p41") or {})
    live_set = set(p41_cfg.get("live_actions") or ["channel_desc_rewrite", "group_member_rebind"])
    shadow_set = set(p41_cfg.get("shadow_actions") or ["episode_cover_repost", "ai_subtitle_requeue"])
    max_heals = int(p41_cfg.get("max_heals_per_run") or 10)
    max_sub_sample = int(p41_cfg.get("ai_subtitle_sample_per_channel") or 2)
    shadow_until = p41_cfg.get("shadow_until") or ""
    sub_max_attempts = int(p41_cfg.get("ai_subtitle_max_attempts") or SUBTITLE_REQUEUE_MAX_ATTEMPTS)
    grp_pref_map = _group_prefix_map(pol)
    now = time.time() if now_ts is None else float(now_ts)
    sub_tracker = subtitle_attempts if isinstance(subtitle_attempts, dict) else {}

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
                    html.unescape(c.get("Name") or cname),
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

                # If complete API audit confirmed previously-tracked mids in this channel now have LRC, clear them.
                # Compare against raw aud["missing_lrc_mids"] so temporarily-processing mids keep their attempt count.
                if aud_complete and cid:
                    still_missing_raw = set(aud.get("missing_lrc_mids") or [])
                    for tracked_mid in list(sub_tracker.keys()):
                        rec_t = sub_tracker.get(tracked_mid)
                        if isinstance(rec_t, dict) and rec_t.get("cid") == cid and tracked_mid not in still_missing_raw:
                            sub_tracker.pop(tracked_mid, None)

                # Apply per-mid backoff (24h -> 72h -> dead_letter after max_attempts=3)
                eligible_mids = []
                for m in missing_mids:
                    st_m = sub_tracker.get(m)
                    if isinstance(st_m, dict):
                        att = int(st_m.get("attempts") or 0)
                        if st_m.get("status") == "dead_letter" or att >= sub_max_attempts:
                            skipped.append({
                                "action": "ai_subtitle_requeue",
                                "acct": acct,
                                "channel": cname,
                                "mid": m,
                                "attempts": att,
                                "reason": "subtitle_dead_letter",
                            })
                            continue
                        nxt = st_m.get("next_retry_ts")
                        if nxt is not None and now < float(nxt):
                            skipped.append({
                                "action": "ai_subtitle_requeue",
                                "acct": acct,
                                "channel": cname,
                                "mid": m,
                                "attempts": att,
                                "next_retry_ts": float(nxt),
                                "reason": "subtitle_backoff",
                            })
                            continue
                    eligible_mids.append(m)

                if eligible_mids:
                    if (
                        patrol_write
                        and "ai_subtitle_requeue" in live_set
                        and heals_done < max_heals
                        and cli is not None
                        and hasattr(cli, "batch_ai_subtitle")
                        and cid
                    ):
                        batch = eligible_mids[:2]
                        ok_sub = cli.batch_ai_subtitle(cid, batch)
                        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
                        for m in batch:
                            prev_rec = sub_tracker.get(m) if isinstance(sub_tracker.get(m), dict) else {}
                            new_att = int(prev_rec.get("attempts") or 0) + 1
                            if new_att >= sub_max_attempts:
                                status_m = "dead_letter"
                                next_ts = None
                            else:
                                status_m = "pending"
                                idx = min(new_att - 1, len(SUBTITLE_REQUEUE_BACKOFF_SECS) - 1)
                                next_ts = now + float(SUBTITLE_REQUEUE_BACKOFF_SECS[idx])
                            sub_tracker[m] = {
                                "attempts": new_att,
                                "last_at": now_iso,
                                "last_ts": now,
                                "next_retry_ts": next_ts,
                                "status": status_m,
                                "last_ok": bool(ok_sub),
                                "channel": cname,
                                "cid": cid,
                            }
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
                            "eligible_count": len(eligible_mids),
                            "missing_mids": eligible_mids[:5],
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
        if same_acct_cids and (prev_mem > members_now or members_now < len(same_acct_cids)):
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
                    html.unescape(g.get("Name") or gname),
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


def prefix_accounts(pol=None, accts_state=None, grp_accts=None, *, lang="en", repo_root=None):
    """Map each active pit channel prefix -> owning account."""
    pol = pol if pol is not None else _load_policies()
    root = repo_root or _REPO
    lang_f = str(lang or "en").strip().lower()
    if lang_f in ("all", "*"):
        lang_f = ""
    ga = grp_accts if grp_accts is not None else group_accounts(pol, accts_state, lang=lang_f or None, repo_root=root)
    out = {}
    for p in ((pol.get("pipeline") or {}).get("pits") or []):
        if p.get("status") == "paused":
            continue
        if lang_f and _pit_lang(p, root) != lang_f:
            continue
        pref = (p.get("prefix") or "").strip()
        srch = (p.get("search") or pref).strip()
        gname = _GROUP_ALIASES.get(srch, srch)
        if pref:
            out[pref] = ga.get(gname, "fleet6591" if lang_f == "es" else "main")
    return out


def _es_enabled_accounts(repo_root: str = _REPO) -> set[str]:
    """Return accounts where config/accounts.json enables ES uploads (Stage 1: strictly fleet6591, zero main contact)."""
    cfg = _rj(os.path.join(repo_root, "config", "accounts.json"), {}) or {}
    accts = cfg.get("accounts") if isinstance(cfg, dict) else None
    if not isinstance(accts, dict):
        return {"fleet6591"}
    out = set()
    for acct_name, info in accts.items():
        if not isinstance(info, dict):
            continue
        up_map = info.get("upload_enabled_by_lang") if isinstance(info.get("upload_enabled_by_lang"), dict) else {}
        if up_map.get("es") is True:
            out.add(str(acct_name).strip())
    return out


def run_es_patrol(
    *,
    pol=None,
    audit_path=None,
    state_path=None,
    repo_root=_REPO,
    patrol_write=False,
):
    """Stage 1+ ES daily patrol (--lang es):
    - Strictly isolated to ES pits, state/patrol_es.json, and state/bucket_fingerprints_es.json.
    - Respects config/accounts.json upload_enabled_by_lang.es (NEVER logs Web into main while main.es=false).
    - Filters PROTECTED_CHANNEL_IDS in memory + enforces managed_ids allowlist on my.esdict.cn.
    - Preserves Day-0 grace (48h) & transcode grace (45m) for App API word_count 12-26m indexing lag.
    """
    pol_all = pol if isinstance(pol, dict) else _load_policies()
    es_autonomy = str(((pol_all.get("pipeline") or {}).get("es_autonomy")) or "shadow").strip().lower()
    accts_state = _load_accounts()
    aud = load_ting_audit(audit_path)
    out_p = state_path or os.path.join(repo_root, "state", "patrol_es.json")
    fp_p = os.path.join(os.path.dirname(os.path.abspath(out_p)), "bucket_fingerprints_es.json")

    accounts_summary = {}
    for acct, info in ((aud.get("accounts") or {}).items() if isinstance(aud, dict) else []):
        if not isinstance(info, dict):
            continue
        accounts_summary[acct] = {
            "ok": bool(info.get("ok")),
            "skipped": bool(info.get("skipped")),
            "reason": info.get("reason"),
            "uploads_total": int(info.get("uploads_total") or 0),
            "protected_filtered": int(info.get("protected_filtered") or 0),
            "fleet_channels": int(info.get("fleet_channels") or 0),
        }

    scope = active_scope(pol_all, repo_root=repo_root, lang="es")
    grp_accts = group_accounts(pol_all, accts_state, lang="es", repo_root=repo_root)
    pref_accts = prefix_accounts(pol_all, accts_state, grp_accts, lang="es", repo_root=repo_root)
    es_enabled = _es_enabled_accounts(repo_root)

    needed_accts = sorted({a for a in grp_accts.values() if a and a in es_enabled} | es_enabled)
    trail_extra = set()
    for _tp in sorted(glob.glob(os.path.join(repo_root, "trail", "*_channels.json"))) + sorted(
        glob.glob(os.path.join(repo_root, "trail", "*_group.json"))
    ):
        _td = _rj(_tp)
        if isinstance(_td, dict):
            for _k in ("cid", "gid"):
                _v = str(_td.get(_k) or "").strip().lower()
                if _v:
                    trail_extra.add(_v)
        elif isinstance(_td, list):
            for _it in _td:
                if isinstance(_it, dict):
                    _v = str(_it.get("cid") or _it.get("gid") or "").strip().lower()
                    if _v:
                        trail_extra.add(_v)
    mc_path = os.path.join(repo_root, "state", "managed_channels.json")
    managed_ids = MC.load_managed_channel_ids(mc_path, extra=trail_extra) if os.path.isfile(mc_path) else None

    st = _rj(out_p, {}) or {}
    runs = st.get("runs") or []
    prev = runs[0] if runs else {}
    prev_ch = prev.get("channels", {}) if isinstance(prev, dict) else {}
    prev_gr = prev.get("groups", {}) if isinstance(prev, dict) else {}
    fp_data = load_bucket_fingerprints(fp_p)
    fp_buckets = fp_data.setdefault("buckets", {})
    snapshot_ts = _parse_iso_ts(
        (aud.get("snapshot_started_at") or aud.get("at")) if isinstance(aud, dict) else None
    )

    rep = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "lang": "es",
        "unit": "b",
        "autonomy": es_autonomy,
        "shadow_only": False,
        "patrol_write": bool(patrol_write),
        "verdict": "GREEN",
        "accounts": accounts_summary,
        "accounts_scanned": [],
        "channels": {},
        "groups": {},
        "fleet_channels_count": 0,
        "drifts": [],
    }
    if aud and aud.get("by_cid"):
        rep["api_audit_at"] = aud.get("snapshot_started_at") or aud.get("at")

    scanned_all, groups, clients, unscanned_accts = {}, {}, {}, set()
    auth_failed_accts: list[str] = []
    red, amber = [], []
    try:
        for acct in needed_accts:
            try:
                sc, gr, cli = _scan_account(
                    acct, scope, api_audit=aud, prev_ch=prev_ch, fingerprints=fp_buckets,
                    lang="es", managed_ids=managed_ids,
                )
                if sc is None:
                    unscanned_accts.add(acct)
                    rep.setdefault("notes", []).append(f"es acct [{acct}] skipped (credentials not in env)")
                    continue
                merge_account_scan(
                    acct, sc, gr,
                    scanned_all=scanned_all, groups=groups,
                    grp_accts=grp_accts, prefix_accts=pref_accts,
                    notes=rep.setdefault("notes", []),
                )
                clients[acct] = cli
            except Exception as ex:
                auth_failed_accts.append(acct)
                unscanned_accts.add(acct)
                amber.append(f"es acct [{acct}] scan err: {str(ex)[:80]}")

        now_eval = time.time()
        ref_eval_ts = snapshot_ts if snapshot_ts is not None else now_eval
        recent_uploads = _load_recent_part_uploads(repo_root)
        recent_by_mid = _load_recent_part_uploads_by_mid(repo_root)
        api_tz_offset_sec = _infer_api_tz_offset_sec(aud, recent_uploads, recent_by_mid=recent_by_mid)
        no_audio_first_seen = dict(st.get("no_audio_first_seen") or {})
        all_current_no_aud_mids: set[str] = set()
        grp_pref_map = _group_prefix_map(pol_all, lang="es", repo_root=repo_root)

        def _channel_in_day0_grace(cname: str) -> bool:
            for gn in scope["groups"]:
                if _group_channel_matches(cname, gn, grp_pref_map.get(gn, "")):
                    if is_in_day0_grace(gn, scope, repo_root=repo_root, now_ts=now_eval):
                        return True
            return False

        for n, (c, count, nocover, _titles, acct, _items) in sorted(scanned_all.items()):
            desc = html.unescape(c.get("Description") or "")
            thumb = c.get("Thumb") or ""
            in_day0 = _channel_in_day0_grace(n)
            entry = {
                "count": count,
                "acct": acct,
                "cover_ok": bool(thumb) and "default.png" not in thumb,
                "desc_ok": bool(desc.strip()) and not BANNED.search(desc),
                "ep_nocover": [t for _, t, _ in nocover[:10]],
            }
            if in_day0:
                entry["day0_grace"] = True
            proc_mids = {it.get("mid") for it in (_items or []) if it.get("processing") and it.get("mid")}
            live_mids = _live_web_mids(_items, count)
            cid_cur = c.get("Id") or ""
            p = prev_ch.get(n) or {}
            aud_ch = _lookup_audit(aud, cid_cur, n)
            if aud_ch is not None:
                raw_no_aud = aud_ch.get("no_audio_mids") or []
                article_times = aud_ch.get("article_times") if isinstance(aud_ch.get("article_times"), dict) else None
                ch_latest_ts = _parse_iso_ts(aud_ch.get("media_latest_time"))
                ch_latest_recent = (
                    ch_latest_ts is not None
                    and -300.0 <= (ref_eval_ts - ch_latest_ts) <= float(TRANSCODE_GRACE_SEC)
                )
                channel_active_upload = (
                    in_day0
                    or (n not in prev_ch and count > 0)
                    or (count > int(p.get("count") or 0))
                    or ch_latest_recent
                )
                no_aud = []
                pending_transcode = []
                for x in raw_no_aud:
                    x_mid = x.get("mid") if isinstance(x, dict) else x
                    if x_mid:
                        all_current_no_aud_mids.add(x_mid)
                    if x_mid in proc_mids:
                        continue
                    if live_mids is not None and x_mid and x_mid not in live_mids:
                        continue
                    if in_day0 or _is_within_transcode_grace(
                        x, snapshot_ts, now_eval,
                        article_times=article_times,
                        cid=cid_cur,
                        recent_uploads=recent_uploads,
                        first_seen_map=no_audio_first_seen,
                        channel_active_upload=channel_active_upload,
                        api_tz_offset_sec=api_tz_offset_sec,
                    ):
                        pending_transcode.append(x)
                        continue
                    no_aud.append(x)
                no_aud_mids = {(x.get("mid") if isinstance(x, dict) else x) for x in raw_no_aud if x}
                raw_missing_lrc = [
                    m for m in (aud_ch.get("missing_lrc_mids") or [])
                    if m and m not in no_aud_mids and m not in proc_mids and (live_mids is None or m in live_mids)
                ]
                # ES App API word_count has 12-26m indexing delay: retain Day-0 / transcode grace
                if in_day0:
                    pending_wc_grace = list(raw_missing_lrc)
                    no_lrc = []
                else:
                    pending_wc_grace = []
                    no_lrc = []
                    for m in raw_missing_lrc:
                        if _is_within_transcode_grace(
                            m, snapshot_ts, now_eval,
                            article_times=article_times,
                            cid=cid_cur,
                            recent_uploads=recent_uploads,
                            first_seen_map=no_audio_first_seen,
                            channel_active_upload=channel_active_upload,
                            api_tz_offset_sec=api_tz_offset_sec,
                        ):
                            pending_wc_grace.append(m)
                        else:
                            no_lrc.append(m)
                entry["api_audit"] = {
                    "has_audited": aud_ch.get("has_audited"),
                    "public_count": aud_ch.get("public_count"),
                    "private_count": aud_ch.get("private_count"),
                    "no_audio_count": len(no_aud),
                    "missing_lrc_count": len(no_lrc),
                }
                if pending_transcode:
                    entry["api_audit"]["pending_transcode_count"] = len(pending_transcode)
                if pending_wc_grace:
                    entry["api_audit"]["pending_word_count_grace"] = len(pending_wc_grace)
                    rep.setdefault("notes", []).append(
                        f"ES API稽核: {n} {len(pending_wc_grace)} 篇 word_count 索引寬限中（Day-0/轉碼延遲 12–26m，不判異常）"
                    )
                if no_aud:
                    sample_t = (no_aud[0].get("title") if isinstance(no_aud[0], dict) else str(no_aud[0]))[:40]
                    amber.append(f"{n}: API偵測 {len(no_aud)} 篇缺音檔孤兒（例：{sample_t}）")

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
                owner_acct = grp_accts.get(n, "fleet6591")
                if owner_acct in unscanned_accts:
                    rep.setdefault("notes", []).append(f"ES 分組 {n}（{owner_acct}）略過檢查")
                    continue
                if is_in_day0_grace(n, scope, repo_root=repo_root, now_ts=now_eval):
                    rep.setdefault("notes", []).append(f"INFO: 新 ES 船分組 {n} 處於 48h Day-0 寬限期（不報 RED）")
                    continue
                red.append(f"ES 分組缺失: {n}")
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
            owner_acct = grp_accts.get(n, "fleet6591")
            exact_pref = grp_pref_map.get(n, "")
            same_acct_cids = [
                tup[0].get("Id")
                for cn, tup in sorted(scanned_all.items())
                if tup[4] == owner_acct and tup[0].get("Id")
                and _group_channel_matches(cn, n, exact_pref)
            ]
            if members < (p.get("members") or 0):
                d = f"ES 分組 {n}: 成員 {p.get('members')}→{members}（掉出）"
                rep["drifts"].append(d)
                amber.append(d)
            elif same_acct_cids and members < len(same_acct_cids):
                d = f"ES 分組 {n}: 成員不足（{members}/{len(same_acct_cids)}）"
                rep["drifts"].append(d)
                amber.append(d)
            if not entry["desc_ok"]:
                amber.append(f"ES 分組 {n}: 簡介缺失或含禁語")
            if not entry["cover_ok"]:
                amber.append(f"ES 分組 {n}: 封面缺失")
            rep["groups"][n] = entry

        pits_report(rep, pol_all, repo_root=repo_root, lang="es")

        if aud and aud.get("by_cid"):
            no_audio_first_seen = {m: ts for m, ts in no_audio_first_seen.items() if m in all_current_no_aud_mids}

        rep["fleet_channels_count"] = len(rep["channels"])
        rep["accounts_scanned"] = sorted(clients.keys())
        rep["auth_failed"] = bool(auth_failed_accts)
        if auth_failed_accts:
            rep["auth_failed_accounts"] = sorted(set(auth_failed_accts))
        rep["verdict"] = "RED" if red else ("AMBER" if amber else "GREEN")

        try:
            save_bucket_fingerprints(fp_data, fp_p)
        except Exception as ex:
            log(f"es bucket fingerprints write err: {str(ex)[:60]}")

        runs.insert(0, rep)
        st["lang"] = "es"
        st["autonomy"] = es_autonomy
        st["runs"] = runs[:30]
        if no_audio_first_seen:
            st["no_audio_first_seen"] = no_audio_first_seen
        else:
            st.pop("no_audio_first_seen", None)
        os.makedirs(os.path.dirname(out_p) or ".", exist_ok=True)
        with open(out_p, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=1)
            f.write("\n")
        print(json.dumps(rep, ensure_ascii=False, indent=1))
        log(
            f"patrol[es]: autonomy={es_autonomy} verdict={rep['verdict']} "
            f"accounts={rep['accounts_scanned']} channels={len(rep['channels'])} groups={len(rep['groups'])}"
        )
        return rep
    finally:
        for cli in clients.values():
            try:
                cli.close()
            except Exception:
                pass


def run_es_shadow_patrol(
    *,
    pol=None,
    audit_path=None,
    state_path=None,
    repo_root=_REPO,
):
    """Stage 0 ES shadow patrol: 100% read-only summary from ting_audit --unit b; ZERO ES writes, ZERO private leakage."""
    pol_all = pol if isinstance(pol, dict) else _load_policies()
    es_autonomy = str(((pol_all.get("pipeline") or {}).get("es_autonomy")) or "shadow").strip().lower()
    aud = load_ting_audit(audit_path)
    out_p = state_path or os.path.join(repo_root, "state", "patrol_es.json")

    accounts_summary = {}
    for acct, info in ((aud.get("accounts") or {}).items() if isinstance(aud, dict) else []):
        if not isinstance(info, dict):
            continue
        accounts_summary[acct] = {
            "ok": bool(info.get("ok")),
            "skipped": bool(info.get("skipped")),
            "reason": info.get("reason"),
            "uploads_total": int(info.get("uploads_total") or 0),
            "protected_filtered": int(info.get("protected_filtered") or 0),
            "fleet_channels": int(info.get("fleet_channels") or 0),
        }

    st = _rj(out_p, {}) or {}
    runs = st.get("runs") or []
    rep = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "lang": "es",
        "unit": "b",
        "autonomy": es_autonomy,
        "shadow_only": True,
        "patrol_write": False,
        "verdict": "GREEN",
        "accounts": accounts_summary,
        "fleet_channels_count": len((aud.get("by_cid") or {}) if isinstance(aud, dict) else {}),
        "drifts": [],
    }
    runs.insert(0, rep)
    st["lang"] = "es"
    st["autonomy"] = es_autonomy
    st["runs"] = runs[:30]
    os.makedirs(os.path.dirname(out_p) or ".", exist_ok=True)
    with open(out_p, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(json.dumps(rep, ensure_ascii=False, indent=1))
    log(f"patrol[es]: shadow_only=True patrol_write=False fleet_channels={rep['fleet_channels_count']}")
    return rep


def main(argv=None):
    ap = argparse.ArgumentParser(description="Multi-account patrol & P4.1 guarded self-healing.")
    ap.add_argument("--lang", choices=["en", "es"], default="en")
    ap.add_argument("--shadow", action="store_true", help="Force read-only shadow mode (0 remote writes)")
    ap.add_argument("--audit-path", default="", help="Override TING_AUDIT_PATH")
    ap.add_argument("--state-path", default="", help="Override patrol state JSON output path")
    args, _unknown = ap.parse_known_args([] if argv is None and "unittest" in sys.modules else argv)

    pol = _load_policies()
    if args.lang == "es":
        es_autonomy = str(((pol.get("pipeline") or {}).get("es_autonomy")) or "shadow").strip().lower()
        if args.shadow or es_autonomy == "shadow":
            run_es_shadow_patrol(
                pol=pol,
                audit_path=(args.audit_path or None),
                state_path=(args.state_path or None),
                repo_root=_REPO,
            )
        else:
            run_es_patrol(
                pol=pol,
                audit_path=(args.audit_path or None),
                state_path=(args.state_path or None),
                repo_root=_REPO,
                patrol_write=False,
            )
        return
    accts_state = _load_accounts()
    trail_extra = set()
    for _tp in sorted(glob.glob(os.path.join(_REPO, "trail", "*_channels.json"))) + sorted(
        glob.glob(os.path.join(_REPO, "trail", "*_group.json"))
    ):
        _td = _rj(_tp)
        if isinstance(_td, dict):
            for _k in ("cid", "gid"):
                _v = str(_td.get(_k) or "").strip().lower()
                if _v:
                    trail_extra.add(_v)
        elif isinstance(_td, list):
            for _it in _td:
                if isinstance(_it, dict):
                    _v = str(_it.get("cid") or _it.get("gid") or "").strip().lower()
                    if _v:
                        trail_extra.add(_v)
    managed_ids = (
        MC.load_managed_channel_ids(MANAGED_CHANNELS_PATH, extra=trail_extra)
        if os.path.isfile(MANAGED_CHANNELS_PATH)
        else None
    )
    scope = active_scope(pol)
    grp_accts = group_accounts(pol, accts_state)
    pref_accts = prefix_accounts(pol, accts_state, grp_accts)

    # Multi-account scan list: all managed_accounts + any group owner
    managed = list((pol.get("allocation") or {}).get("managed_accounts") or ["main", "fleet6591"])
    needed_accts = []
    for a in ["main"] + managed + sorted(grp_accts.values()):
        if a and a not in needed_accts:
            needed_accts.append(a)

    st = _rj(STATE_PATH, {}) or {}
    runs = st.get("runs") or []
    prev = runs[0] if runs else {}
    prev_ch = prev.get("channels", {}) if isinstance(prev, dict) else {}
    prev_gr = prev.get("groups", {}) if isinstance(prev, dict) else {}
    api_audit = load_ting_audit()
    snapshot_ts = _parse_iso_ts(
        (api_audit.get("snapshot_started_at") or api_audit.get("at"))
        if isinstance(api_audit, dict) else None
    )

    rep = {"at": time.strftime("%F %T"), "channels": {}, "groups": {},
           "drifts": [], "verdict": "GREEN"}
    if api_audit and api_audit.get("by_cid"):
        rep["api_audit_at"] = api_audit.get("snapshot_started_at") or api_audit.get("at")
    fp_eff_path = BUCKET_FP_PATH
    if (
        os.path.abspath(BUCKET_FP_PATH) == os.path.abspath(os.path.join(_REPO, "state", "bucket_fingerprints.json"))
        and os.path.dirname(os.path.abspath(STATE_PATH)) != os.path.abspath(os.path.join(_REPO, "state"))
    ):
        fp_eff_path = os.path.join(os.path.dirname(os.path.abspath(STATE_PATH)), "bucket_fingerprints.json")
    fp_data = load_bucket_fingerprints(fp_eff_path)
    fp_buckets = fp_data.setdefault("buckets", {})
    scanned_all, groups, clients, unscanned_accts = {}, {}, {}, set()
    auth_failed_accts: list[str] = []
    try:
        for acct in needed_accts:
            try:
                sc, gr, cli = _scan_account(
                    acct, scope, api_audit=api_audit, prev_ch=prev_ch, fingerprints=fp_buckets,
                    lang="en", managed_ids=managed_ids,
                )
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
                auth_failed_accts.append(acct)
                unscanned_accts.add(acct)
                rep.setdefault("notes", []).append(f"acct [{acct}] scan err: {str(ex)[:80]}")

        # v2 per-account upload slots view (queried before channel eval so active leases inform PENDING_TRANSCODE)
        active_upload_accts = set()
        try:
            sl = slots_summary(os.path.dirname(STATE_PATH) or ".", pol)
            rep["slots"] = sl
            for acct_s, info in (sl.get("by_acct") or {}).items():
                if (info.get("live") or 0) > 0 or (info.get("leases") or 0) > 0:
                    active_upload_accts.add(acct_s)
                if info["live"] >= info["cap"]:
                    rep.setdefault("notes", []).append(
                        f"upload slots [{acct_s}] {info['live']}/{info['cap']} full"
                    )
        except Exception:
            rep["slots"] = {"live": None, "err": "read fail"}

        now_eval = time.time()
        ref_eval_ts = snapshot_ts if snapshot_ts is not None else now_eval
        recent_uploads = _load_recent_part_uploads(_REPO)
        recent_by_mid = _load_recent_part_uploads_by_mid(_REPO)
        api_tz_offset_sec = _infer_api_tz_offset_sec(api_audit, recent_uploads, recent_by_mid=recent_by_mid)
        no_audio_first_seen = dict(st.get("no_audio_first_seen") or {})
        all_current_no_aud_mids: set[str] = set()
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
            cid_cur = c.get("Id") or ""
            p = prev_ch.get(n) or {}
            aud = _lookup_audit(api_audit, cid_cur, n)
            if aud is not None:
                raw_no_aud = aud.get("no_audio_mids") or []
                article_times = aud.get("article_times") if isinstance(aud.get("article_times"), dict) else None
                ch_latest_ts = _parse_iso_ts(aud.get("media_latest_time"))
                ch_latest_recent = (
                    ch_latest_ts is not None
                    and -300.0 <= (ref_eval_ts - ch_latest_ts) <= float(TRANSCODE_GRACE_SEC)
                )
                channel_active_upload = (
                    (n not in prev_ch and count > 0)
                    or (count > int(p.get("count") or 0))
                    or ch_latest_recent
                    or (acct in active_upload_accts)
                )
                # Ignore episodes still actively transcoding ("正在处理"), newly uploaded within
                # TRANSCODE_GRACE_SEC (PENDING_TRANSCODE -> GREEN), and deleted API-cache ghosts
                # already evicted from authoritative Web listing.
                no_aud = []
                pending_transcode = []
                evicted_ghosts = 0
                for x in raw_no_aud:
                    x_mid = x.get("mid") if isinstance(x, dict) else x
                    if x_mid:
                        all_current_no_aud_mids.add(x_mid)
                    if x_mid in proc_mids:
                        continue
                    if live_mids is not None and x_mid and x_mid not in live_mids:
                        evicted_ghosts += 1
                        continue
                    if _is_within_transcode_grace(
                        x, snapshot_ts, now_eval,
                        article_times=article_times,
                        cid=cid_cur,
                        recent_uploads=recent_uploads,
                        first_seen_map=no_audio_first_seen,
                        channel_active_upload=channel_active_upload,
                        api_tz_offset_sec=api_tz_offset_sec,
                    ):
                        pending_transcode.append(x)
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
                if pending_transcode:
                    entry["api_audit"]["pending_transcode_count"] = len(pending_transcode)
                    rep.setdefault("notes", []).append(
                        f"API稽核: {n} {len(pending_transcode)} 篇 PENDING_TRANSCODE（<={TRANSCODE_GRACE_SEC}s 轉碼寬限，不判異常）"
                    )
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

        grp_pref_map = _group_prefix_map(pol)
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
            owner_acct = grp_accts.get(n, "main")
            exact_pref = grp_pref_map.get(n, "")
            same_acct_cids = [
                tup[0].get("Id")
                for cn, tup in sorted(scanned_all.items())
                if tup[4] == owner_acct and tup[0].get("Id")
                and _group_channel_matches(cn, n, exact_pref)
            ]
            if members < (p.get("members") or 0):
                d = f"分組 {n}: 成員 {p.get('members')}→{members}（掉出）"
                rep["drifts"].append(d)
                amber.append(d)
            elif same_acct_cids and members < len(same_acct_cids):
                d = f"分組 {n}: 成員不足（{members}/{len(same_acct_cids)}）"
                rep["drifts"].append(d)
                amber.append(d)
            if not entry["desc_ok"]:
                amber.append(f"分組 {n}: 簡介缺失或含禁語")
            if not entry["cover_ok"]:
                amber.append(f"分組 {n}: 封面缺失")
            rep["groups"][n] = entry

        # P4.1 Guarded Self-Healing (dual-gated: PATROL_WRITE=1 + policies.patrol.p41)
        hlog = _rj(HEAL_LOG_PATH, {"v": 1, "runs": []}) or {"v": 1, "runs": []}
        sub_attempts = dict(hlog.get("subtitle_requeue_attempts") or {})
        patrol_write = (
            (not args.shadow)
            and (os.environ.get("PATROL_WRITE") == "1")
            and bool((pol.get("patrol") or {}).get("write", True))
        )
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
            subtitle_attempts=sub_attempts,
        )
        rep["p41_heal"] = {
            "patrol_write": heal_res["patrol_write"],
            "executed_count": heal_res["executed_count"],
            "shadow_count": heal_res["shadow_count"],
        }
        try:
            hlog.setdefault("runs", []).insert(0, heal_res)
            hlog["runs"] = hlog["runs"][:30]
            hlog["subtitle_requeue_attempts"] = sub_attempts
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

        # Clean up no_audio_first_seen entries for episodes that finished transcoding
        if api_audit and api_audit.get("by_cid"):
            no_audio_first_seen = {
                m: ts for m, ts in no_audio_first_seen.items()
                if m in all_current_no_aud_mids
            }

        rep["verdict"] = "RED" if red else ("AMBER" if amber else "GREEN")
        rep["accounts_scanned"] = sorted(clients.keys())
        rep["auth_failed"] = bool(auth_failed_accts) or (len(clients) == 0)
        if auth_failed_accts:
            rep["auth_failed_accounts"] = sorted(set(auth_failed_accts))
        rep["timed_out"] = False
        try:
            save_bucket_fingerprints(fp_data, fp_eff_path)
        except Exception as ex:
            log(f"bucket fingerprints write err: {str(ex)[:60]}")

        run_entry = {k: rep[k] for k in ("at", "verdict", "channels", "groups",
                                         "drifts", "fleet", "pits", "slots",
                                         "accounts_scanned", "auth_failed", "timed_out")}
        if auth_failed_accts:
            run_entry["auth_failed_accounts"] = rep["auth_failed_accounts"]
        runs.insert(0, run_entry)
        st["runs"] = runs[:30]
        if no_audio_first_seen:
            st["no_audio_first_seen"] = no_audio_first_seen
        else:
            st.pop("no_audio_first_seen", None)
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
