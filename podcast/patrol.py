#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""podcast/patrol.py — P4.0 影子巡邏（READ-ONLY）。

全艦審計（由 policies/policies.json 動態驅動）：
- 自動涵蓋所有 active 坑位（TFF、HTF、On Being 與未來上艦節目），略過 paused 坑位
  （如已停更的 Bulwark，不再誤報 podcast-sync 靜默或 bulwark_l3 RSS 缺集）。
- 每頻道一次 pagination 全掃（sortby=0 至空頁，預設 MAX_PAGES=50 支援 1,000 篇）。
- B1 跨倉比對：直接經 raw.githubusercontent.com 比對三倉 eudic_slots.py blob。
- 槽位視圖：v2 分帳池視圖（main / fleet6591 各獨立 5 槽位）。
- 狀態累積 state/patrol-state.json（保留 30 輪）。
"""
import html
import json
import os
import re
import time
import requests

from bulwark_update import login, req, ntfy, norm, SES, BASE, log

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
POL_PATH = os.path.join(_REPO, "policies", "policies.json")
ACCTS_PATH = os.path.join(_REPO, "state", "channel_accounts.json")
STATE_PATH = os.environ.get("PATROL_STATE", os.path.join(_REPO, "state", "patrol-state.json"))
BUL_CID = os.environ.get("PODCAST_CID", "")

MAX_PAGES = int(os.environ.get("PATROL_MAX_PAGES", "50"))
BANNED = re.compile(r"(RSS|同步|AI ?字幕|AI ?逐字稿|逐字稿|搬运|搬運|"
                    r"uploadprivatemedia|needAISubtitle|官方同步)")

GH = "https://api.github.com"

# Group display-name aliases where Eudic group title omits leading "The "
_GROUP_ALIASES = {
    "The Tim Ferriss Show": "Tim Ferriss Show",
}

PIT_REPORTS = {   # pit-status/1 協議：引擎回報 → patrol 讀取
    "tff": "https://raw.githubusercontent.com/b921603/tf-engine/main/trail/pit-status.json",
    "htf": "https://raw.githubusercontent.com/b921603/htf-engine/main/trail/pit-status.json",
    "bulwark": "https://raw.githubusercontent.com/b921603/routines/main/trail/bulwark-pit.json",
    "ob": "https://raw.githubusercontent.com/b921603/routines/main/trail/ob-pit.json",
}

DEFAULT_SLOTS_URLS = {
    "tff": "https://raw.githubusercontent.com/b921603/tf-engine/main/eudic_slots.py",
    "htf": "https://raw.githubusercontent.com/b921603/htf-engine/main/eudic_slots.py",
}


def _gh_headers():
    h = {"User-Agent": "patrol", "Accept": "application/vnd.github+json"}
    tok = os.environ.get("GH_TOKEN") or os.environ.get("GH_PAT") or ""
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def _load_policies():
    try:
        with open(POL_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _load_accounts():
    try:
        with open(ACCTS_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def group_accounts(pol=None, accts_state=None):
    """Map each active pit's display group name → owning Eudic account (defaults to 'main')."""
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
            for c in chans.values():
                if not isinstance(c, dict) or (c.get("source") or "").lower() == "test":
                    continue
                if (fam and c.get("source") == fam) or (pref and (c.get("name") or "").startswith(pref)):
                    acct = c.get("acct")
                    break
        out[gname] = acct or "main"
    return out


def active_scope(pol=None):
    """Derive active ship prefixes, groups, paused families, and fleet workflows from policies.json."""
    pol = pol if pol is not None else _load_policies()
    pits = ((pol.get("pipeline") or {}).get("pits") or [])
    prefixes, groups, paused, active_routines = [], [], set(), []
    for p in pits:
        fam = p.get("family") or ""
        if p.get("status") == "paused":
            paused.add(fam)
            continue
        pref = p.get("prefix")
        if pref and pref not in prefixes:
            prefixes.append(pref)
        srch = p.get("search") or pref
        gname = _GROUP_ALIASES.get(srch, srch)
        if gname and gname not in groups:
            groups.append(gname)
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
        "paused": paused,
        "fleet": fleet,
    }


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


def channel_scan(cid):
    """→ (計數, 缺封面[(mid,title)], 標題 norm 集)。至空頁為止（最高 MAX_PAGES 頁）。"""
    count, nocover, titles = 0, [], set()
    for pg in range(MAX_PAGES):
        r = req("GET", f"{BASE}/ting/GetPrivateMedias?sortby=0&page={pg}&channelId={cid}",
                timeout=45)
        boxes = re.split(r'<div class="dragBox">', r.text or "")[1:]
        if not boxes:
            break
        for x in boxes:
            count += 1
            z = re.search(r'class="img-zlg"[^>]*src="([^"]*)"', x)
            m = re.search(r'rl-title"[^>]*title="([^"]*)"', x)
            mid = re.search(r'media_id"[^>]*data="([^"]+)"', x)
            if z and ("media_default.png" in z.group(1) or "default.png" in z.group(1)):
                nocover.append((mid.group(1) if mid else "?",
                                html.unescape(m.group(1))[:40] if m else "?"))
            if m:
                titles.add(norm(html.unescape(m.group(1))))
        time.sleep(0.5)
    return count, nocover, titles


def ships_and_groups(scope=None):
    scope = scope or active_scope()
    prefixes = scope["prefixes"]
    want_groups = set(scope["groups"])
    bul_active = "bulwark" not in scope["paused"]

    r = req("GET", f"{BASE}/ting/GetPrivateChannels", timeout=45)
    ships = {}
    for c in r.json()["channelList"]["UploadedChannels"]:
        n = html.unescape(c.get("Name") or "")
        if n.startswith(prefixes) or (bul_active and BUL_CID and c.get("Id") == BUL_CID):
            ships[n] = c
    g = req("POST", f"{BASE}/ting/GetPrivateGroups?withDefault=false", data="", timeout=40)
    groups = {}
    for c in g.json()["channelList"]["UploadedChannels"]:
        n = html.unescape(c.get("Name") or "")
        if n in want_groups:
            groups[n] = c
    return ships, groups


def bulwark_l3(titles):
    """RSS 4 天窗 vs 頻道標題集（僅在 bulwark 非 paused 時呼叫）。"""
    r = requests.get("https://audioboom.com/channels/5114286.rss",
                     headers={"User-Agent": "Mozilla/5.0"}, timeout=90)
    from email.utils import parsedate_to_datetime
    expect = []
    for blk in re.findall(r"<item>(.*?)</item>", r.text or "", re.S):
        t = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", blk, re.S)
        d = re.search(r"<pubDate>([^<]+)</pubDate>", blk)
        if not (t and d):
            continue
        dt = parsedate_to_datetime(d.group(1))
        if time.time() - dt.timestamp() < 4 * 86400:
            expect.append((dt.strftime("%F"), html.unescape(t.group(1)).strip()))
    missing = []
    for d, t in expect:
        key = norm(f"{d} {t}")
        if not any(h.startswith(key) for h in titles):
            missing.append(f"{d} {t[:44]}")
    return expect, missing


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
    """B1：eudic_slots.py 三倉副本 blob 比對（只讀；不覆寫任何副本）。
    main=本倉 podcast/eudic_slots.py；tff/htf 預設透過 raw.githubusercontent.com
    即時讀取，支援 PATROL_TFF_SLOTS（本機檔覆寫）與 PATROL_{TFF,HTF}_SLOTS_URL。"""
    from slot_drift import compare_copies
    here = os.path.dirname(os.path.abspath(__file__))
    main_p = os.path.join(here, "eudic_slots.py")
    main_blob = None
    if os.path.exists(main_p):
        with open(main_p, "rb") as f:
            main_blob = f.read()
    copies = {"main": main_blob, "tff": None, "htf": None}

    tff_local = os.environ.get("PATROL_TFF_SLOTS", "").strip()
    if tff_local and os.path.exists(tff_local):
        with open(tff_local, "rb") as f:
            copies["tff"] = f.read()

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


def slots_summary(state_dir, pol=None):
    """v2 per-account slot pool summary (reads upload_slots.json + channel_accounts.json)."""
    pol = pol if pol is not None else _load_policies()
    default_cap = int((pol.get("allocation") or {}).get("slots_per_account") or 5)
    sp = os.path.join(state_dir or ".", "upload_slots.json")
    if os.path.exists(sp):
        with open(sp, encoding="utf-8") as f:
            sv = json.load(f)
    else:
        sv = {"slots": []}
    accts_meta = {}
    if os.path.exists(ACCTS_PATH):
        try:
            with open(ACCTS_PATH, encoding="utf-8") as f:
                accts_meta = (json.load(f).get("accounts") or {})
        except Exception:
            accts_meta = {}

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


def _scan_account(acct, scope):
    """Scan matching channels (with live article pagination) and groups for one Eudic account."""
    if acct == "main":
        login()
    else:
        up = acct.upper()
        u = os.environ.get(f"SVC_USER__{up}", "")
        p = os.environ.get(f"SVC_PASS__{up}", "")
        if not u:
            return None, None
        old_u, old_p = os.environ.get("SVC_USER", ""), os.environ.get("SVC_PASS", "")
        old_ck = os.environ.pop("PODCAST_COOKIE", "")
        old_hdr_ck = SES.headers.pop("Cookie", None)
        SES.cookies.clear()
        try:
            os.environ["SVC_USER"], os.environ["SVC_PASS"] = u, p
            login()
            ships, groups = ships_and_groups(scope)
            scanned = {}
            for n, c in sorted(ships.items()):
                count, nocover, titles = channel_scan(c["Id"])
                scanned[n] = (c, count, nocover, titles, acct)
            return scanned, groups
        finally:
            os.environ["SVC_USER"], os.environ["SVC_PASS"] = old_u, old_p
            if old_ck:
                os.environ["PODCAST_COOKIE"] = old_ck
            if old_hdr_ck is not None:
                SES.headers["Cookie"] = old_hdr_ck
            SES.cookies.clear()

    ships, groups = ships_and_groups(scope)
    scanned = {}
    for n, c in sorted(ships.items()):
        count, nocover, titles = channel_scan(c["Id"])
        scanned[n] = (c, count, nocover, titles, acct)
    return scanned, groups


def main():
    if os.environ.get("PATROL_WRITE") == "1":
        log("PATROL_WRITE=1 → P4.1 白名單修復尚未實裝；本版仍為只讀影子巡邏")
    pol = _load_policies()
    accts_state = _load_accounts()
    scope = active_scope(pol)
    grp_accts = group_accounts(pol, accts_state)
    needed_accts = ["main"] + sorted({a for a in grp_accts.values() if a and a != "main"})

    rep = {"at": time.strftime("%F %T"), "channels": {}, "groups": {},
           "drifts": [], "verdict": "GREEN"}
    scanned_all, groups, unscanned_accts = {}, {}, set()
    for acct in needed_accts:
        try:
            sc, gr = _scan_account(acct, scope)
            if sc is None:
                unscanned_accts.add(acct)
                rep.setdefault("notes", []).append(f"acct [{acct}] skipped (credentials not in env)")
                continue
            scanned_all.update(sc)
            groups.update(gr or {})
        except Exception as ex:
            if acct == "main":
                raise
            unscanned_accts.add(acct)
            rep.setdefault("notes", []).append(f"acct [{acct}] scan err: {str(ex)[:80]}")

    st = {}
    if os.path.exists(STATE_PATH):
        try:
            with open(STATE_PATH, encoding="utf-8") as f:
                st = json.load(f)
        except Exception:
            st = {}
    runs = st.get("runs") or []
    prev = runs[0] if runs else {}
    prev_ch = prev.get("channels", {}) if isinstance(prev, dict) else {}
    prev_gr = prev.get("groups", {}) if isinstance(prev, dict) else {}

    red, amber = [], []
    bul_titles = None
    bul_active = "bulwark" not in scope["paused"]
    for n, (c, count, nocover, titles, acct) in sorted(scanned_all.items()):
        desc = html.unescape(c.get("Description") or "")
        thumb = c.get("Thumb") or ""
        if bul_active and n.startswith("The Bulwark Daily"):
            bul_titles = titles
        entry = {"count": count,
                 "cover_ok": bool(thumb) and "default.png" not in thumb,
                 "desc_ok": bool(desc.strip()) and not BANNED.search(desc),
                 "ep_nocover": [t for _, t in nocover[:10]]}
        if acct != "main":
            entry["acct"] = acct
        p = prev_ch.get(n) or {}
        if count < (p.get("count") or 0):
            d = f"{n}: 篇數 {p.get('count')}→{count}（回落）"
            rep["drifts"].append(d); amber.append(d)
        if not entry["cover_ok"]:
            amber.append(f"{n}: 頻道封面缺失")
        if not entry["desc_ok"]:
            amber.append(f"{n}: 簡介缺失或含禁語")
        if nocover:
            amber.append(f"{n}: {len(nocover)} 篇缺封面（例：{nocover[0][1]}）")
        if count == 0 and (p.get("count") or 0) > 0:
            red.append(f"{n}: 頻道被清空（{p.get('count')}→0）")
        rep["channels"][n] = entry

    if bul_active and BUL_CID and BUL_CID not in {c["Id"] for c, _, _, _, _ in scanned_all.values()}:
        red.append("Bulwark 頻道消失")

    for n in scope["groups"]:
        g = groups.get(n)
        if not g:
            owner_acct = grp_accts.get(n, "main")
            if owner_acct in unscanned_accts:
                rep.setdefault("notes", []).append(f"分組 {n}（{owner_acct}）略過檢查")
                continue
            red.append(f"分組缺失: {n}")
            continue
        members = g.get("TotalMediaCount") or 0
        gdesc = html.unescape(g.get("Description") or "")
        gthumb = g.get("Thumb") or g.get("ThumbUrl") or ""
        entry = {"members": members,
                 "desc_ok": bool(gdesc.strip()) and not BANNED.search(gdesc),
                 "cover_ok": bool(gthumb) and "default.png" not in gthumb}
        p = prev_gr.get(n) or {}
        if members < (p.get("members") or 0):
            d = f"分組 {n}: 成員 {p.get('members')}→{members}（掉出）"
            rep["drifts"].append(d); amber.append(d)
        if not entry["desc_ok"]:
            amber.append(f"分組 {n}: 簡介缺失或含禁語")
        if not entry["cover_ok"]:
            amber.append(f"分組 {n}: 封面缺失")
        rep["groups"][n] = entry

    if bul_active and bul_titles is not None:
        expect, missing = bulwark_l3(bul_titles)
        rep["bulwark_rss"] = {"expected_4d": len(expect), "missing": missing}
        for m in missing:
            amber.append(f"Bulwark RSS 缺: {m}")

    fb, famber = fleet_heartbeat(scope["fleet"])
    rep["fleet"] = fb
    amber += famber
    pits_report(rep, pol)

    # B1：eudic_slots 三倉副本漂移（只告警，不覆寫）
    try:
        dr = eudic_slots_drift()
        rep["slot_copies"] = dr
        if dr["status"] == "drift":
            amber.append("eudic_slots 三倉副本漂移：" + dr["message"])
    except Exception as e:
        rep["slot_copies"] = {"status": "error", "message": str(e)[:160]}

    # v2 per-account 上傳槽位統御視圖
    try:
        sl = slots_summary(os.path.dirname(STATE_PATH) or ".", pol)
        rep["slots"] = sl
        for acct, info in (sl.get("by_acct") or {}).items():
            if info["live"] >= info["cap"]:
                rep.setdefault("notes", []).append(
                    f"upload slots [{acct}] {info['live']}/{info['cap']} full — 跨源統御中"
                )
    except Exception:
        rep["slots"] = {"live": None, "err": "read fail"}

    rep["verdict"] = "RED" if red else ("AMBER" if amber else "GREEN")

    runs.insert(0, {k: rep[k] for k in ("at", "verdict", "channels", "groups",
                                        "drifts", "fleet", "pits", "slots")})
    st["runs"] = runs[:30]
    os.makedirs(os.path.dirname(STATE_PATH) or ".", exist_ok=True)
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)

    print(json.dumps(rep, ensure_ascii=False, indent=1))
    lines = [f"verdict={rep['verdict']}｜頻道 {len(rep['channels'])}｜分組 {len(rep['groups'])}"]
    lines += [f"⚠ {d}" for d in (red + amber)[:6]]
    if rep["drifts"]:
        lines.append("漂移：" + "；".join(rep["drifts"][:3]))
    lines.append(f"艦隊：{rep['fleet']}")
    ntfy(f"patrol: {rep['verdict']}", "\n".join(lines) or "全艦正常",
         4 if rep["verdict"] != "GREEN" else 1)
    log("patrol done")


if __name__ == "__main__":
    main()
