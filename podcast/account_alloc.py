#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""account_alloc — 頻道→帳號動態分配機制（Stage #3 v6）。

硬約束：
  1. 機制依真實受管負載動態抉擇新節目歸屬（忽略個人未受管頻道與 test 頻道）
  2. 系列錨定不可漂移（series_anchor + grandfather_immutable）：同一節目全系列鎖同帳
  3. 容量門檻：分帳節目上限 account_series_caps（main:6, fleet6591:6）＋ 單帳軟上限 45 分桶

模型：帳號 = 憑證單元（SVC_USER/SVC_PASS env）× 獨立槽位池（≤5 併發）× 頻道歸屬單位。
真相源：state/channel_accounts.json（GitHub Contents API 樂觀鎖）＋ state/account-alloc.json（決策紀錄）。
"""
import json
import os
import re
import sys
import time

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
_LIB = os.path.join(_REPO, "lib")
if _LIB not in sys.path:
    sys.path.insert(0, _LIB)
try:
    import media_core as _MC
except Exception:
    _MC = None
try:
    import ntfy as _NTFY
except Exception:
    _NTFY = None

API = "https://api.github.com"
REPO_SLUG = "b921603/routines"
PATH = "state/channel_accounts.json"
LOCAL_STATE_FILE = os.path.join(_REPO, "state", "channel_accounts.json")
ACCOUNTS_CONFIG_FILE = os.path.join(_REPO, "config", "accounts.json")
ALLOC_LOG_FILE = os.path.join(_REPO, "state", "account-alloc.json")
FLEET_SHADOW_FILE = os.path.join(_REPO, "state", "fleet.json")
POLICY_FILE = os.path.join(_REPO, "policies", "policies.json")
_BUCKET_RE = re.compile(r"\s*#?\d{3,4}-\d{3,4}\s*$")

_DEFAULT_POLICY = {
    "grandfather_cutoff": "2026-12-05",
    "grandfather_immutable": True,
    "main_admits_new": True,
    "default_new": "fleet6591",
    "managed_accounts": ["main", "fleet6591"],
    "account_series_caps": {"main": None, "fleet6591": None},
    "account_max_buckets": 80,
    "fleet_cap_channels": 6,
    "fail_open_to_main": False,
    "slots_per_account": 5,
}


def log(m):
    print(f"[alloc] {m}", flush=True)


def _token():
    return os.environ.get("GH_TOKEN") or os.environ.get("GH_PAT") or ""


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _api(method, url, token, payload=None, timeout=40):
    import requests
    h = {"Authorization": f"token {token}",
         "Accept": "application/vnd.github+json"}
    if method == "GET":
        return requests.get(url, headers=h, timeout=timeout)
    return requests.put(url, headers=h, json=payload, timeout=timeout)


def load(token=None):
    """→ (state|None, sha|None)；None=API 故障（呼叫者降級）。"""
    import base64
    token = token or _token()
    if not token:
        log("load: 無 token（GH_TOKEN/GH_PAT 皆空）")
        return None, None
    last = "?"
    for k in range(3):
        try:
            r = _api("GET", f"{API}/repos/{REPO_SLUG}/contents/{PATH}", token)
            if r.status_code == 404:
                return {"v": 1, "accounts": {}, "channels": {}, "updated": 0}, None
            if r.status_code == 200:
                j = r.json()
                body = json.loads(base64.b64decode(j.get("content") or "").decode() or "{}")
                body.setdefault("v", 1)
                body.setdefault("accounts", {})
                body.setdefault("channels", {})
                return body, j.get("sha")
            last = f"HTTP {r.status_code}"
        except Exception as ex:
            last = str(ex)[:80]
        log(f"load retry{k}: {last}")
        time.sleep(4 + 6 * k)
    log(f"load 失敗（3 次）: {last}")
    return None, None


def save(state, sha, token=None, msg="alloc: update"):
    """樂觀鎖寫入；409 → 重讀合併並重試 3 次（保 series_anchor）。"""
    import base64
    token = token or _token()
    if not token:
        log("save skipped：無 token")
        return False
    for i in range(3):
        state["updated"] = int(time.time())
        payload = {
            "message": msg,
            "content": base64.b64encode(
                json.dumps(state, ensure_ascii=False, indent=1).encode()).decode(),
        }
        if sha:
            payload["sha"] = sha
        try:
            r = _api("PUT", f"{API}/repos/{REPO_SLUG}/contents/{PATH}", token, payload)
            if r.status_code in (200, 201):
                return True
            if r.status_code == 409:
                st2, sha2 = load(token)
                if st2 is None:
                    return False
                st2["channels"].update(state.get("channels", {}))
                st2["accounts"].update(state.get("accounts", {}))
                if state.get("series_anchor"):
                    st2.setdefault("series_anchor", {}).update(state["series_anchor"])
                state, sha = st2, sha2
                continue
            log(f"save http {r.status_code}: {(r.text or '')[:100]}")
            return False
        except Exception as ex:
            log(f"save err: {str(ex)[:80]}")
            time.sleep(2 + 2 * i)
    return False


def _ntfy(title, body, prio=4):
    """ntfy JSON publish（統一委派 lib/ntfy.py；無 lib 時獨立 requests.post 降級）。"""
    if _NTFY is not None:
        _NTFY.send(title, body, prio=prio, tags=["podcast"], log=log)
        return
    n = os.environ.get("NTFY_URL", "").strip()
    if not n:
        return
    try:
        from urllib.parse import urlsplit
        import requests
        if "://" in n:
            parts = urlsplit(n)
            if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
                return
            path_clean = (parts.path or "").strip("/")
            if not path_clean:
                return
            if "/" in path_clean:
                prefix, topic = path_clean.rsplit("/", 1)
                root = f"{parts.scheme.lower()}://{parts.netloc}/{prefix}/"
            else:
                topic = path_clean
                root = f"{parts.scheme.lower()}://{parts.netloc}/"
        else:
            root, topic = "https://ntfy.sh/", n.strip("/")
            if not topic or "/" in topic:
                return
        try:
            p = 3 if isinstance(prio, bool) else max(1, min(5, int(prio)))
        except (TypeError, ValueError):
            p = 3
        r = requests.post(root, timeout=30,
                          json={"topic": topic, "title": "" if title is None else str(title),
                                "message": "" if body is None else str(body),
                                "priority": p, "tags": ["podcast"]})
        if r.status_code != 200:
            log(f"ntfy HTTP {r.status_code}: {(r.text or '')[:60]}")
    except Exception as ex:
        log(f"ntfy err: {str(ex)[:60]}")


def full_policies(repo_root=None):
    pf = os.path.join(repo_root, "policies", "policies.json") if repo_root else POLICY_FILE
    return _read_json(pf, {}) or {}


def policy():
    try:
        with open(POLICY_FILE, encoding="utf-8") as f:
            p = json.load(f).get("allocation") or {}
        merged = dict(_DEFAULT_POLICY)
        merged.update(p)
        return merged
    except Exception:
        return dict(_DEFAULT_POLICY)


def creds_env(acct):
    """帳號 → 憑證 env 鍵名。main=既有、其他=SVC_USER__{ACCT}。"""
    if not acct or acct == "main":
        return "SVC_USER", "SVC_PASS"
    up = acct.upper()
    return f"SVC_USER__{up}", f"SVC_PASS__{up}"


def load_accounts_config(repo_root=None):
    """Load config/accounts.json (Phase 3A empirical per-account capabilities & routing roles)."""
    cf = os.path.join(repo_root, "config", "accounts.json") if repo_root else ACCOUNTS_CONFIG_FILE
    data = _read_json(cf, {}) or {}
    return data if isinstance(data, dict) else {}


def recommend_bucket_capacity(avg_dur_min=None, *, eps_count=None):
    """Recommend bucket_capacity for newly onboarded shows (2D).

    - Short episodes (avg_dur < 30m): 200 eps/bucket
    - Medium-short episodes (30m <= avg_dur < 45m): 150 eps/bucket
    - Standard/long episodes (avg_dur >= 45m or unknown): 100 eps/bucket
    Hard invariant: estimated articles/bucket (cap * est_parts_per_ep) <= 400
    (well below Web MAX_PAGES=50 1,000-article truncation wall).
    """
    _ = eps_count
    try:
        dur = float(avg_dur_min) if avg_dur_min is not None else None
    except (TypeError, ValueError):
        dur = None
    if dur is None or dur <= 0 or dur >= 45.0:
        cap = 100
        est_parts = 2.0 if (dur and dur >= 60.0) else 1.5
    elif dur < 30.0:
        cap = 200
        est_parts = 1.25
    else:
        cap = 150
        est_parts = 1.5
    max_safe = int(400 // est_parts)
    return max(50, min(cap, max_safe, 200))


def has_account_creds(acct, env=None):
    env = os.environ if env is None else env
    if _MC is not None and hasattr(_MC, "resolve_account_creds"):
        u, _p, ck = _MC.resolve_account_creds(acct or "main", env=env)
        if u or ck:
            return True
    if not acct or acct == "main":
        return bool((env.get("SVC_USER") or "").strip() or (env.get("PODCAST_COOKIE") or "").strip())
    u_key, _ = creds_env(acct)
    if (env.get(u_key) or "").strip():
        return True
    # Also accept GitHub workflow alias FLEET6591_SVC_USER if present in env
    up = acct.upper()
    return bool((env.get(f"{up}_SVC_USER") or "").strip())


def is_vip(acct, st=None, lang="en", repo_root=None):
    """Return whether `acct` has VIP status (supports needAISubtitle=true) for `lang`."""
    acct = acct or "main"
    lang_k = (lang or "en").strip().lower()
    if isinstance(st, dict):
        info = (st.get("accounts") or {}).get(acct)
        if isinstance(info, dict) and "vip" in info and lang_k == "en":
            return bool(info["vip"])
    cfg_accts = (load_accounts_config(repo_root).get("accounts") or {})
    cinfo = cfg_accts.get(acct)
    if isinstance(cinfo, dict):
        vmap = cinfo.get("vip_by_lang")
        if isinstance(vmap, dict) and lang_k in vmap:
            return bool(vmap[lang_k])
    src = st
    if src is None and os.path.exists(LOCAL_STATE_FILE):
        src = _read_json(LOCAL_STATE_FILE)
    if isinstance(src, dict):
        info = (src.get("accounts") or {}).get(acct)
        if isinstance(info, dict) and "vip" in info:
            return bool(info["vip"])
    return acct == "main"


def _norm_series(name):
    if not name:
        return ""
    return _BUCKET_RE.sub("", str(name)).strip()


def resolve(cid, current=None, source=""):
    """映射查詢；未映射且帶 current → 就地 grandfather（self-heal）。→ acct|None"""
    if not cid:
        return None
    st, sha = load()
    if st is None:
        log("state 不可讀——降級用 current")
        return current
    hit = st["channels"].get(cid)
    if hit:
        return hit.get("acct")
    if not current:
        return None
    st["channels"][cid] = {
        "acct": current, "source": source or "unknown",
        "origin": "grandfather", "at": time.strftime("%F %T"),
    }
    if save(st, sha, msg=f"alloc: grandfather {cid[:8]} → {current}"):
        log(f"self-heal: {cid[:8]} → {current}")
    else:
        log(f"self-heal 寫入失敗（仍回 {current}）: {cid[:8]}")
    return current


def record(cid, acct, source="manual", origin="manual", name=None, series=None):
    """直接寫一筆映射（建頻落帳／manual 改派用）。→ bool"""
    st, sha = load()
    if st is None:
        log("record: state 不可讀——跳過")
        return False
    entry = {"acct": acct, "source": source,
             "origin": origin, "at": time.strftime("%F %T")}
    if name:
        entry["name"] = name
    if series:
        entry["series"] = series
    st["channels"][cid] = entry
    return save(st, sha, msg=f"alloc: {cid[:8]} → {acct} ({origin})")


def series_anchor_of(series, pol=None, st=None):
    """系列錨定帳號：policies.allocation.series_anchor（明定）優先；其次 state 內已記錄者。→ acct|None"""
    if not series:
        return None
    normed = _norm_series(series)
    pol = pol if pol is not None else policy()
    p_anch = pol.get("series_anchor") or {}
    hit = p_anch.get(series) or (p_anch.get(normed) if normed else None)
    if isinstance(hit, str) and hit and not hit.startswith("_"):
        return hit
    if st is not None:
        s_anch = st.get("series_anchor") or {}
        hit2 = s_anch.get(series) or (s_anch.get(normed) if normed else None)
        if isinstance(hit2, str) and hit2 and not hit2.startswith("_"):
            return hit2
    return None


def _account_unusable_from_fleet(acct, repo_root=None):
    """Check state/fleet.json for accounts marked phone_locked / pending_phone_bind / disabled."""
    fp = os.path.join(repo_root, "state", "fleet.json") if repo_root else FLEET_SHADOW_FILE
    fl = _read_json(fp, {}) or {}
    for row in (fl.get("fleet") or []):
        if not isinstance(row, dict):
            continue
        aname = (row.get("account") or "").lower()
        if aname == acct.lower() or aname.endswith(acct.lower()):
            st_val = (row.get("status") or "").lower()
            if st_val in ("phone_locked", "pending_phone_bind", "disabled", "suspended"):
                return True
    return False


def managed_fleet_load(policies=None, state=None, repo_root=None, lang="en"):
    """Compute TRUE managed fleet load per account.

    Reads ONLY active (non-paused) shows from policies.pipeline.pits, series_anchor,
    trail/*_channels.json, trail/*-pit.json, and managed-show buckets in state.channels.
    Enriches per-account routing_role, upload_enabled_by_lang, max_buckets_by_lang from
    config/accounts.json when present.
    Strictly ignores unmanaged personal channels (e.g. 79 personal subscriptions on main)
    and source=='test' sandbox channels.
    """
    root = repo_root or _REPO
    lang_k = (lang or "en").strip().lower()
    full_pol = policies if (isinstance(policies, dict) and ("allocation" in policies or "pipeline" in policies)) else full_policies(root)
    alloc = (full_pol.get("allocation") if isinstance(full_pol, dict) else None) or policy()
    if isinstance(policies, dict) and "allocation" not in policies and "pipeline" not in policies:
        alloc = dict(_DEFAULT_POLICY)
        alloc.update(policies)
        full_pol = full_policies(root)

    st = state if isinstance(state, dict) else (_read_json(os.path.join(root, "state", "channel_accounts.json"), {}) or {})
    acct_cfg_map = (load_accounts_config(root).get("accounts") or {})
    caps = alloc.get("account_series_caps") or {}
    default_cap = None if (isinstance(caps, dict) and caps and all(v is None for v in caps.values())) else int(alloc.get("fleet_cap_channels") or 6)
    explicit_pol_buckets = alloc.get("account_max_buckets")
    default_max_buckets = int(explicit_pol_buckets if explicit_pol_buckets is not None else 80)
    managed_accts = list(alloc.get("managed_accounts") or [])
    for a in list((st.get("accounts") or {}).keys()) + list(caps.keys()) + list(acct_cfg_map.keys()):
        if a and a not in managed_accts:
            managed_accts.append(a)
    if not managed_accts:
        managed_accts = ["main", "fleet6591"]

    def _cap_for(a_name):
        if isinstance(caps, dict) and a_name in caps:
            return None if caps[a_name] is None else int(caps[a_name])
        return default_cap

    def _acct_entry(a_name):
        acct_info = (st.get("accounts") or {}).get(a_name) or {}
        cfg_a = acct_cfg_map.get(a_name) if isinstance(acct_cfg_map.get(a_name), dict) else {}
        mb_lang = (cfg_a.get("max_buckets_by_lang") or {}).get(lang_k)
        if mb_lang is not None and explicit_pol_buckets is not None:
            mb = min(int(mb_lang), int(explicit_pol_buckets))
        elif mb_lang is not None:
            mb = int(mb_lang)
        else:
            mb = default_max_buckets
        up_map = cfg_a.get("upload_enabled_by_lang") if isinstance(cfg_a.get("upload_enabled_by_lang"), dict) else {}
        upload_ok = bool(up_map.get(lang_k, True))
        role = str(cfg_a.get("routing_role") or ("flagship" if a_name == "main" else "bulk"))
        return {
            "active_backfills": 0,
            "active_shows": 0,
            "est_weekly_eps": 0.0,
            "managed_buckets": 0,
            "shows": [],
            "vip": is_vip(a_name, st, lang=lang_k, repo_root=root),
            "routing_role": role,
            "upload_enabled": upload_ok,
            "max_backfill_slots": int(cfg_a.get("max_backfill_slots") or alloc.get("slots_per_account") or 5),
            "slot_pool_scope": str(cfg_a.get("slot_pool_scope") or "account"),
            "cap_shows": _cap_for(a_name),
            "max_buckets": mb,
            "disabled": bool(acct_info.get("disabled")) or _account_unusable_from_fleet(a_name, root),
        }

    load_map = {a: _acct_entry(a) for a in managed_accts}

    pits = ((full_pol.get("pipeline") or {}).get("pits") or [])
    p_anch = alloc.get("series_anchor") or {}
    s_anch = (st.get("series_anchor") or {})
    ch_map = (st.get("channels") or {})

    active_fams = set()
    active_prefixes = []
    active_series_norm = {}
    seen_series_by_acct = {a: set() for a in load_map}

    # Preload latest patrol-state pits as fallback for remote-repo shows (e.g. tff/htf)
    patrol_pits = {}
    pstate = _read_json(os.path.join(root, "state", "patrol-state.json"))
    if isinstance(pstate, dict) and isinstance(pstate.get("runs"), list) and pstate["runs"]:
        for pp in (pstate["runs"][0].get("pits") or []):
            if isinstance(pp, dict) and pp.get("family"):
                patrol_pits[str(pp["family"])] = pp

    # 1) Count every active (non-paused) pit and its backfill status + weekly cadence
    for p in pits:
        if not isinstance(p, dict) or p.get("status") == "paused":
            continue
        fam = (p.get("family") or "").strip()
        pref = (p.get("prefix") or "").strip()
        srch = (p.get("search") or pref or fam).strip()
        if not srch:
            continue
        active_fams.add(fam.lower())
        if pref:
            active_prefixes.append((pref, fam.lower(), srch))
        norm_s = _norm_series(srch).lower()

        # Resolve owning account: series_anchor > state channels > sidecar > default
        owner = (
            series_anchor_of(srch, alloc, st)
            or series_anchor_of(pref, alloc, st)
        )
        if not owner:
            sc = _read_json(os.path.join(root, "podcast", f"{fam}_onboard.json"), {}) or {}
            if isinstance(sc, dict) and sc.get("assigned_acct"):
                owner = str(sc["assigned_acct"])
        if not owner:
            for c in ch_map.values():
                if not isinstance(c, dict) or (c.get("source") or "").lower() == "test":
                    continue
                if (fam and (c.get("source") or "").lower() == fam.lower()) or (
                    pref and (c.get("name") or "").startswith(pref)
                ):
                    owner = c.get("acct")
                    break
        if not owner:
            owner = "main" if fam in ("tff", "htf", "ob") else (alloc.get("default_new") or "fleet6591")

        if owner not in load_map:
            load_map[owner] = _acct_entry(owner)
            seen_series_by_acct[owner] = set()

        active_series_norm[norm_s] = owner
        if norm_s not in seen_series_by_acct[owner]:
            seen_series_by_acct[owner].add(norm_s)
            load_map[owner]["shows"].append(srch)
            load_map[owner]["active_shows"] += 1

        # Backfill check: local trail/{fam}-pit.json first, else latest patrol-state (covers remote tff/htf)
        pit_local = _read_json(os.path.join(root, "trail", f"{fam}-pit.json"))
        pit_src = pit_local if isinstance(pit_local, dict) else patrol_pits.get(fam)
        if isinstance(pit_src, dict):
            miss = pit_src.get("true_missing")
            if isinstance(miss, int) and not isinstance(miss, bool) and miss > 0:
                load_map[owner]["active_backfills"] += 1

        # Weekly cadence estimate (default 1.0 ep/wk when unspecified)
        wk_eps = float(p.get("eps_week") or 1.0)
        load_map[owner]["est_weekly_eps"] = round(load_map[owner]["est_weekly_eps"] + wk_eps, 2)

    # 2) Also count any anchored non-paused series in state.series_anchor not yet in pits
    paused_names = {
        _norm_series(p.get("search") or p.get("prefix") or "").lower()
        for p in pits if isinstance(p, dict) and p.get("status") == "paused"
    }
    for s_name, acct in s_anch.items():
        if not s_name or not acct or str(s_name).startswith("_"):
            continue
        nk = _norm_series(s_name).lower()
        if not nk or nk in paused_names:
            continue
        if acct in load_map and nk not in seen_series_by_acct[acct]:
            seen_series_by_acct[acct].add(nk)
            load_map[acct]["shows"].append(s_name)
            load_map[acct]["active_shows"] += 1
            load_map[acct]["est_weekly_eps"] = round(load_map[acct]["est_weekly_eps"] + 1.0, 2)

    # 3) Count managed bucket channels ONLY (exclude personal unmanaged channels & test channels)
    counted_cids = {a: set() for a in load_map}
    for cid, c in ch_map.items():
        if not isinstance(c, dict):
            continue
        src = (c.get("source") or "").strip().lower()
        if src == "test":
            continue
        acct = c.get("acct") or "main"
        if acct not in load_map:
            continue
        ser_norm = _norm_series(c.get("series") or "").lower()
        nm = (c.get("name") or "").strip()
        is_managed = (
            (src and src in active_fams)
            or (ser_norm and ser_norm in active_series_norm)
            or any(nm.startswith(pref) for pref, _, _ in active_prefixes)
            or (ser_norm and ser_norm in seen_series_by_acct.get(acct, set()))
        )
        if is_managed:
            counted_cids[acct].add(cid)

    # Supplement with local trail/{fam}_channels.json if not yet in channel_accounts.json
    for fam in active_fams:
        ch_list = _read_json(os.path.join(root, "trail", f"{fam}_channels.json"))
        if isinstance(ch_list, list):
            for x in ch_list:
                cid = x.get("cid") if isinstance(x, dict) else None
                if not cid:
                    continue
                acct = (ch_map.get(cid) or {}).get("acct")
                if not acct:
                    # Match family owner
                    acct = "main" if fam == "ob" else (alloc.get("default_new") or "fleet6591")
                if acct in counted_cids:
                    counted_cids[acct].add(cid)

    for a, cset in counted_cids.items():
        load_map[a]["managed_buckets"] = len(cset)

    # Suppress unused variable lint for p_anch (kept for clarity)
    _ = p_anch
    return load_map


def assign_new_dynamic(
    series_name,
    cand_meta=None,
    policies=None,
    state=None,
    *,
    persist=False,
    check_env=False,
    repo_root=None,
    allowed_accounts=None,
    lang=None,
    routing_tier=None,
    est_show_buckets=1,
):
    """Dynamic multi-account allocator (Stage #3 Q4 + Phase 2D tiered routing).

    1. Respects immutable series_anchor (same show never spans accounts).
    2. Filters enabled accounts matching upload_enabled_by_lang[lang], below
       account_series_caps (when non-null) & max_buckets_by_lang (with room for
       est_show_buckets), and non-pending_phone_bind.
    3. When routing_tier ("flagship" | "bulk") is supplied (from N4 gate curation),
       prefers accounts whose config/accounts.json routing_role matches routing_tier
       (flagship -> main VIP; bulk -> fleet6591), smoothly falling back when full.
    4. Otherwise ranks by (active_backfills, active_shows, round(est_weekly_eps, 1),
       managed_buckets, vip_tiebreak).
    Returns (chosen_acct | None, decision_detail_dict).
    """
    root = repo_root or _REPO
    full_pol = policies if (isinstance(policies, dict) and ("allocation" in policies or "pipeline" in policies)) else full_policies(root)
    alloc = (full_pol.get("allocation") if isinstance(full_pol, dict) else None) or policy()
    st = state if isinstance(state, dict) else (_read_json(os.path.join(root, "state", "channel_accounts.json"), {}) or {})
    cand_meta = cand_meta or {}
    lang_k = (lang or cand_meta.get("lang") or "en").strip().lower()
    raw_tier = routing_tier if routing_tier is not None else cand_meta.get("routing_tier")
    eff_tier = str(raw_tier).strip().lower() if raw_tier else ""
    if eff_tier not in ("flagship", "bulk"):
        eff_tier = ""
    need_buckets = max(1, int(est_show_buckets if est_show_buckets is not None else (cand_meta.get("est_show_buckets") or 1)))

    allow_set = {str(a) for a in allowed_accounts if a} if allowed_accounts is not None else None

    anchor = series_anchor_of(series_name, alloc, st)
    if anchor:
        if allow_set is not None and anchor not in allow_set:
            detail = {
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "series": series_name,
                "chosen": None,
                "reason": f"series_anchor_not_allowed({anchor})",
                "rejected": {anchor: "not_in_allowed_accounts"},
            }
            return None, detail
        detail = {
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "series": series_name,
            "chosen": anchor,
            "reason": "series_anchor",
        }
        return anchor, detail

    load_map = managed_fleet_load(policies=full_pol, state=st, repo_root=root, lang=lang_k)
    allow_main = bool(alloc.get("main_admits_new", True))
    wants_vip = bool(
        eff_tier == "flagship"
        or cand_meta.get("wants_vip")
        or (cand_meta.get("median_min") or 0) >= 40
        or (cand_meta.get("perennial") or 0) >= 11
    )

    eligible = []
    rejected = {}
    for acct, info in load_map.items():
        if allow_set is not None and acct not in allow_set:
            rejected[acct] = "not_in_allowed_accounts"
            continue
        if acct == "main" and not allow_main:
            rejected[acct] = "main_admits_new=false"
            continue
        if info.get("disabled"):
            rejected[acct] = "disabled_or_phone_locked"
            continue
        if not info.get("upload_enabled", True):
            rejected[acct] = f"upload_disabled_for_lang({lang_k})"
            continue
        if check_env and not has_account_creds(acct):
            rejected[acct] = "missing_env_credentials"
            continue
        cap_s = info.get("cap_shows")
        if cap_s is not None and info["active_shows"] >= cap_s:
            rejected[acct] = f"shows_cap({info['active_shows']}/{cap_s})"
            continue
        rem_b = info["max_buckets"] - info["managed_buckets"]
        if rem_b < need_buckets:
            rejected[acct] = f"buckets_cap({info['managed_buckets']}+{need_buckets}>{info['max_buckets']})"
            continue
        vip_tie = (0 if info.get("vip") else 1) if wants_vip else (1 if info.get("vip") else 0)
        tier_mismatch = (0 if info.get("routing_role") == eff_tier else 1) if eff_tier else 0
        rank_key = (
            tier_mismatch,
            info["active_backfills"],
            info["active_shows"],
            round(info["est_weekly_eps"], 1),
            info["managed_buckets"],
            vip_tie,
            acct,
        )
        eligible.append((rank_key, acct, info))

    if not eligible:
        if alloc.get("fail_open_to_main", False) and (allow_set is None or "main" in allow_set):
            chosen = "main"
            reason = f"fail_open_to_main (rejected={rejected})"
        else:
            detail = {
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "series": series_name,
                "chosen": None,
                "reason": "no_eligible_account",
                "routing_tier": eff_tier or None,
                "lang": lang_k,
                "rejected": rejected,
                "load": {a: {k: v for k, v in d.items() if k != "shows"} for a, d in load_map.items()},
            }
            return None, detail
    else:
        eligible.sort(key=lambda x: x[0])
        _, chosen, cinfo = eligible[0]
        tier_tag = (
            f"tier={eff_tier}({'matched' if cinfo.get('routing_role') == eff_tier else 'fallback:' + str(cinfo.get('routing_role'))}), "
            if eff_tier else ""
        )
        cap_lbl = cinfo["cap_shows"] if cinfo["cap_shows"] is not None else "∞"
        reason = (
            f"{tier_tag}min_managed_load: shows={cinfo['active_shows']}/{cap_lbl}, "
            f"backfills={cinfo['active_backfills']}, wk_eps={cinfo['est_weekly_eps']}, "
            f"buckets={cinfo['managed_buckets']}/{cinfo['max_buckets']}, vip={cinfo['vip']}"
        )

    detail = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "series": series_name,
        "chosen": chosen,
        "reason": reason,
        "routing_tier": eff_tier or None,
        "lang": lang_k,
        "wants_vip_tiebreak": wants_vip,
        "rejected": rejected,
        "load_snapshot": {
            a: {
                "active_shows": d["active_shows"],
                "cap_shows": d["cap_shows"],
                "active_backfills": d["active_backfills"],
                "managed_buckets": d["managed_buckets"],
                "max_buckets": d["max_buckets"],
                "routing_role": d.get("routing_role"),
                "upload_enabled": d.get("upload_enabled", True),
                "vip": d["vip"],
            }
            for a, d in load_map.items()
        },
    }

    if persist and series_name and chosen:
        st.setdefault("series_anchor", {})[series_name] = chosen
        # Persist series_anchor: live CI (repo_root is None + GH_TOKEN) saves via Contents API
        # (never dirtying the local git checkout of channel_accounts.json); local/sandbox saves to disk.
        if repo_root is None and _token():
            try:
                rem_st, rem_sha = load()
                if isinstance(rem_st, dict):
                    rem_st.setdefault("series_anchor", {})[series_name] = chosen
                    save(rem_st, rem_sha, msg=f"alloc: series anchor {series_name[:24]} → {chosen}")
            except Exception as ex:
                log(f"assign_new_dynamic anchor API persist err: {str(ex)[:70]}")
        elif repo_root is not None:
            st_path = os.path.join(root, "state", "channel_accounts.json")
            os.makedirs(os.path.dirname(st_path), exist_ok=True)
            with open(st_path, "w", encoding="utf-8") as f:
                json.dump(st, f, ensure_ascii=False, indent=1)
        # Append decision log to local state/account-alloc.json
        log_path = os.path.join(root, "state", "account-alloc.json")
        hist = _read_json(log_path, {"v": 1, "decisions": []}) or {"v": 1, "decisions": []}
        hist.setdefault("decisions", []).append(detail)
        hist["decisions"] = hist["decisions"][-60:]
        hist["updated_at"] = detail["at"]
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "w", encoding="utf-8") as f:
            json.dump(hist, f, ensure_ascii=False, indent=1)

    return chosen, detail


def assign_new(source="", series=None):
    """新頻道分配政策（policies#allocation）。→ acct|str
    系列錨定優先；無錨定者依一般／動態受管負載分配並記入 state.series_anchor 後固定。"""
    pol = policy()
    st, sha = load()
    if st is None:
        anchor = series_anchor_of(series, pol, None)
        if anchor:
            log(f"state 不可讀——錨定系列 {series} 用政策宣告帳 {anchor}")
            return anchor
        if pol.get("fail_open_to_main", True):
            log("state 不可讀——fail-open main")
            return "main"
        default_new = pol.get("default_new") or "fleet6591"
        log(f"state 不可讀——回退 default_new={default_new}")
        return default_new
    anchor = series_anchor_of(series, pol, st)
    if anchor:
        log(f"assign_new({source}, series={series}) → 錨定 {anchor}")
        return anchor
    acct = _assign_general(source, pol, st, series=series)
    if series and acct:
        st.setdefault("series_anchor", {})[series] = acct
        save(st, sha, msg=f"alloc: series anchor {series[:24]} → {acct}")
    return acct


_GENERIC_SOURCES = frozenset({"backfill", "manual", "unknown", "test", ""})


def _match_anchor_key(acct_anchors, nm, src):
    """Resolve a channel's short name or slug source to its canonical anchored series key."""
    if not acct_anchors:
        return None
    if nm:
        if nm in acct_anchors:
            return nm
        prefix_hits = [a for a in acct_anchors if a.startswith(nm + " ") or nm.startswith(a + " ")]
        if len(prefix_hits) == 1:
            return prefix_hits[0]
    if src and src not in _GENERIC_SOURCES:
        src_clean = re.sub(r"[^a-z0-9]", "", src)
        hits = []
        for a in acct_anchors:
            words = re.findall(r"[a-z0-9]+", a)
            acronym = "".join(w[0] for w in words if w)
            compact = "".join(words)
            if src_clean and (src_clean == acronym or compact.startswith(src_clean)):
                hits.append(a)
        if len(hits) == 1:
            return hits[0]
    return None


def _fleet_series_counts(st):
    """Count distinct non-test podcast series per account (backward-compatible helper)."""
    by_acct = {}
    anchors_by_acct = {}
    for s_name, acct in (st.get("series_anchor") or {}).items():
        if s_name and acct:
            k = _norm_series(s_name).lower()
            if k:
                by_acct.setdefault(acct, set()).add(k)
                anchors_by_acct.setdefault(acct, set()).add(k)

    src_to_key = {}
    for _cid, c in (st.get("channels") or {}).items():
        if not isinstance(c, dict) or (c.get("source") or "").lower() == "test":
            continue
        acct = c.get("acct", "main")
        src = (c.get("source") or "").strip().lower()
        if src in _GENERIC_SOURCES:
            continue
        ser = _norm_series(c.get("series") or "").lower()
        nm = _norm_series(c.get("name") or "").lower()
        if ser:
            src_to_key[(acct, src)] = ser
        elif nm and (acct, src) not in src_to_key:
            matched = _match_anchor_key(anchors_by_acct.get(acct), nm, src)
            src_to_key[(acct, src)] = matched or nm

    for cid, c in (st.get("channels") or {}).items():
        if not isinstance(c, dict):
            continue
        if (c.get("source") or "").lower() == "test":
            continue
        acct = c.get("acct", "main")
        ser = _norm_series(c.get("series") or "").lower()
        nm = _norm_series(c.get("name") or "").lower()
        src = (c.get("source") or "").strip().lower()
        if ser:
            key = ser
        else:
            matched = _match_anchor_key(anchors_by_acct.get(acct), nm, src)
            if matched:
                key = matched
            elif nm:
                key = nm
            elif src not in _GENERIC_SOURCES and (acct, src) in src_to_key:
                key = src_to_key[(acct, src)]
            elif src not in _GENERIC_SOURCES:
                key = f"src:{src}"
            else:
                key = f"cid:{cid}"
        by_acct.setdefault(acct, set()).add(key)
    return {acct: len(keys) for acct, keys in by_acct.items()}


def _assign_general(source, pol, st, series=None):
    # Stage #3 dynamic mode when main_admits_new is True
    if pol.get("main_admits_new"):
        full_pol = full_policies()
        full_pol["allocation"] = dict(full_pol.get("allocation") or {}, **pol)
        chosen, detail = assign_new_dynamic(series or source, {}, policies=full_pol, state=st)
        if chosen:
            log(f"assign_new_dynamic({source}) → {chosen}（{detail.get('reason')}）")
            return chosen
        if pol.get("fail_open_to_main", False):
            log(f"assign_new({source}) → 全帳滿載 → fail-open main")
            _ntfy("頻道分配：全帳滿載→fail-open main", f"details={detail}", 4)
            return "main"
        raise RuntimeError(f"無可用帳號且 fail_open=false: {detail.get('rejected')}")

    # Legacy fleet-only path when main_admits_new is False (preserves backward compat)
    counts = _fleet_series_counts(st)
    cap = int(pol.get("fleet_cap_channels") or 4)
    fleets = [a for a in st.get("accounts", {})
              if a != "main" and not st["accounts"][a].get("disabled")]
    fleets.sort(key=lambda a: (counts.get(a, 0), a))
    for a in fleets:
        if counts.get(a, 0) < cap:
            log(f"assign_new({source}) → {a}（{counts.get(a, 0)}/{cap} 系列）")
            return a
    if pol.get("fail_open_to_main", True):
        log(f"assign_new({source}) → 艦隊滿/無 → fail-open main（{counts.get('main', 0)} 系列）")
        _ntfy("頻道分配：艦隊滿→fail-open main",
              f"fleet cap={cap} 已滿、無其他可用艦（各艦系列數 {counts}）。"
              f"新頻道暫落 main——請走擴編 SOP 開新艦（account-fleet）。", 4)
        return "main"
    raise RuntimeError("無可用帳號且 fail_open=false")


def backfill():
    """枚舉當前 env 帳號（＋可選 FLEET_*）之 UploadedChannels → grandfather 入簿（不掃個人訂閱）。"""
    import ob_update as OB
    st, sha = load()
    if st is None:
        log("state 不可讀——中止")
        return 1
    added = 0

    def enum_once(acct):
        nonlocal added
        OB.login()
        r = OB.req("GET", f"{OB.BASE}/ting/GetPrivateChannels",
                   headers={"X-Requested-With": "XMLHttpRequest"}, timeout=45)
        cl = (r.json() or {}).get("channelList") or {}
        # ONLY enumerate UploadedChannels (never sweep personal subscribed channels into fleet state!)
        lst = cl.get("UploadedChannels") or []
        seen = 0
        for c in lst:
            if not isinstance(c, dict):
                continue
            cid = c.get("Id")
            if not cid:
                continue
            seen += 1
            if cid in st["channels"]:
                continue
            st["channels"][cid] = {
                "acct": acct, "source": "backfill",
                "origin": "grandfather", "at": time.strftime("%F %T"),
                "name": c.get("Name") or "",
            }
            added += 1
        log(f"  {acct}: 枚舉 UploadedChannels {seen} 個（新增映射 {added}）")

    enum_once("main")
    if os.environ.get("FLEET_SVC_USER"):
        os.environ["SVC_USER"] = os.environ["FLEET_SVC_USER"]
        os.environ["SVC_PASS"] = os.environ.get("FLEET_SVC_PASS", "")
        enum_once("fleet6591")
    st["_last_backfill"] = time.strftime("%F %T")
    ok = save(st, sha, msg=f"alloc: grandfather backfill (+{added})")
    log(f"backfill 完成：新增 {added}，save={'ok' if ok else 'FAIL'}")
    return 0 if ok else 1


def status():
    st = _read_json(LOCAL_STATE_FILE)
    if st is None:
        st, _ = load()
    if st is None:
        log("state 不可讀")
        return 1
    pol = policy()
    ml = managed_fleet_load(state=st)
    print(f"state: {PATH} | updated={st.get('updated')} | "
          f"last_backfill={st.get('_last_backfill', '(never)')}")
    print(f"policy: main_admits_new={pol.get('main_admits_new')} "
          f"caps={pol.get('account_series_caps')} max_buckets={pol.get('account_max_buckets')} "
          f"fail_open={pol.get('fail_open_to_main')}")
    print("managed_fleet_load:")
    for a, info in ml.items():
        print(f"  {a}: shows={info['active_shows']}/{info['cap_shows']} "
              f"backfills={info['active_backfills']} buckets={info['managed_buckets']}/{info['max_buckets']} "
              f"vip={info['vip']} disabled={info['disabled']} -> {info['shows']}")
    return 0


def main():
    args = sys.argv[1:]
    if not args or args[0] == "status":
        return status()
    if args[0] == "backfill":
        return backfill()
    if args[0] == "assign" and len(args) >= 3:
        cid, acct = args[1], args[2]
        source, origin = "manual", "manual"
        if "--source" in args:
            source = args[args.index("--source") + 1]
        if "--origin" in args:
            origin = args[args.index("--origin") + 1]
        ok = record(cid, acct, source=source, origin=origin)
        log(f"assign {cid[:8]} → {acct} ({origin}) save={'ok' if ok else 'FAIL'}")
        return 0 if ok else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
