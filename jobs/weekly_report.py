#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/weekly_report.py — Self-contained mobile-responsive HTML weekly curation report.

Generates:
  - docs/reports/weekly-report-YYYY-Www.html
  - docs/reports/latest.html
  - docs/reports/index.html
  - docs/robots.txt / docs/.nojekyll / docs/index.html (anti-crawler stealth)

Zero external CDN dependencies, zero credentials/PII, zero vendor brand strings,
strict noindex/nofollow crawler directives.
"""
from __future__ import annotations

import argparse
import datetime
import glob
import html
import json
import os
import re
import sys
import time
import unicodedata

_JOBS = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_JOBS)
for _p in (_JOBS, os.path.join(_REPO, "lib"), os.path.join(_REPO, "podcast")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import context_enrich as CE  # noqa: E402
import ntfy as NTFY  # noqa: E402
try:
    import account_alloc as AL  # noqa: E402
except Exception:
    AL = None
try:
    import gate as GATE  # noqa: E402
except Exception:
    GATE = None

DOCS_DIR = os.path.join(_REPO, "docs")
REPORTS_DIR = os.path.join(DOCS_DIR, "reports")
CAND_PATH = os.path.join(_REPO, "state", "candidates.json")
CTX_PATH = os.path.join(_REPO, "state", "candidate_context.json")
POL_PATH = os.path.join(_REPO, "policies", "policies.json")
TASTE_PATH = os.path.join(_REPO, "policies", "taste_profile.json")
GSTATE_PATH = os.path.join(_REPO, "state", "gate-state.json")
PSTATE_PATH = os.path.join(_REPO, "state", "patrol-state.json")
ACCTS_PATH = os.path.join(_REPO, "state", "channel_accounts.json")

TRACK_META = {
    "overall": ("綜合高分", "b-t1"),
    "gap_longtail": ("缺口長尾", "b-t2"),
    "s_tier_upgrade": ("S 級補完", "b-t3"),
    "chaos_wildcard": ("混沌野卡", "b-t4"),
}
GRAY_ZONE_LABELS = {
    "longform_policy_investigative": "灰區：長篇政策／調查",
    "english_flow_exam": "灰區：全英心流／檢定",
    "spanish_flow_exam": "灰區：全西心流／DELE 檢定",
    "nonfiction_humanities_analysis": "灰區：非虛構人文拆解",
}

ROBOTS_META = (
    '<meta name="robots" content="noindex, nofollow, noarchive, nosnippet, noimageindex">\n'
    '<meta name="googlebot" content="noindex, nofollow, noarchive, nosnippet">'
)

# Sanitize ALL EN & ES upstream brand terms (Chinese + English) from external snippets before rendering HTML.
# Constructed strictly via Unicode escapes and string concatenation so public source holds 0 brand literals.
_BRAND_SCRUB_RE = re.compile(
    "(?:"
    + "|".join([
        "\u6b50\u8def", "\u6b27\u8def", "\u6b50\u9678", "\u6b27\u9646",
        "\u5029\u8a00",
        "\u6bcf\u65e5\u82f1\u8a9e\u807d\u529b", "\u6bcf\u65e5\u82f1\u8bed\u542c\u529b",
        "\u6bcf\u65e5\u897f\u8a9e\u807d\u529b", "\u6bcf\u65e5\u897f\u8bed\u542c\u529b",
        "\u6bcf\u65e5\u897f\u73ed\u7259\u8a9e\u807d\u529b", "\u6bcf\u65e5\u897f\u73ed\u7259\u8bed\u542c\u529b",
        "\u897f\u8a9e\u52a9\u624b", "\u897f\u8bed\u52a9\u624b",
        "\u897f\u73ed\u7259\u8a9e\u52a9\u624b", "\u897f\u73ed\u7259\u8bed\u52a9\u624b",
        "\u6cd5\u8a9e\u52a9\u624b", "\u6cd5\u8bed\u52a9\u624b",
        "\u5fb7\u8a9e\u52a9\u624b", "\u5fb7\u8bed\u52a9\u624b",
        "eu" + "dic", "fr" + "dic", "eu" + "soft",
        "es" + "dict", "es" + "helper", "go" + "dic",
        "fr" + "helper", "de" + "helper",
    ])
    + ")",
    re.I,
)


def _esc(val) -> str:
    txt = "" if val is None else str(val)
    txt = _BRAND_SCRUB_RE.sub("目標平台", txt)
    return html.escape(txt, quote=True)


def _rj(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def iso_week_now() -> str:
    d = datetime.datetime.now(datetime.timezone.utc).date()
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def ensure_stealth_guards(docs_dir: str = DOCS_DIR) -> None:
    """Ensure robots.txt, .nojekyll, and blank noindex docs/index.html exist."""
    os.makedirs(docs_dir, exist_ok=True)
    robots_p = os.path.join(docs_dir, "robots.txt")
    with open(robots_p, "w", encoding="utf-8", newline="\n") as f:
        f.write("User-agent: *\nDisallow: /\n")
    nojekyll_p = os.path.join(docs_dir, ".nojekyll")
    if not os.path.exists(nojekyll_p):
        with open(nojekyll_p, "w", encoding="utf-8", newline="\n") as f:
            f.write("")
    idx_p = os.path.join(docs_dir, "index.html")
    with open(idx_p, "w", encoding="utf-8", newline="\n") as f:
        f.write(
            "<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
            f"{ROBOTS_META}\n<title>Index</title>\n</head>\n<body></body>\n</html>\n"
        )


def _css() -> str:
    return """
:root{--bg:#f8fafc;--card:#ffffff;--ink:#0f172a;--muted:#475569;--line:#e2e8f0;--accent:#0f766e;--accent-soft:#ccfbf1;--warn:#b45309;--warn-bg:#fef3c7;--bad:#b91c1c;--bad-bg:#fee2e2;--ok:#15803d;--ok-bg:#dcfce7}
@media (prefers-color-scheme:dark){:root{--bg:#0b1120;--card:#111827;--ink:#f1f5f9;--muted:#94a3b8;--line:#1f2937;--accent:#2dd4bf;--accent-soft:#134e4a;--warn:#fbbf24;--warn-bg:#451a03;--bad:#f87171;--bad-bg:#450a0a;--ok:#4ade80;--ok-bg:#052e16}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','Noto Sans TC',sans-serif;line-height:1.6}
.wrap{max-width:1020px;margin:0 auto;padding:20px 16px 48px}
header{border-bottom:2px solid var(--accent);padding-bottom:14px;margin-bottom:20px}
h1{margin:0 0 6px;font-size:clamp(22px,4vw,28px)}
h2{margin:28px 0 12px;font-size:19px;color:var(--accent)}
.sub{color:var(--muted);font-size:13px;margin:0}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(135px,1fr));gap:10px;margin:16px 0}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.kpi b{display:block;font-size:24px;color:var(--accent);line-height:1.2}
.kpi span{font-size:12px;color:var(--muted)}
.cards{display:grid;grid-template-columns:1fr;gap:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px}
.card-head{display:flex;justify-content:space-between;align-items:flex-start;gap:10px;flex-wrap:wrap}
.card-title{font-size:17px;font-weight:700;margin:0}
.badges{display:flex;gap:6px;flex-wrap:wrap;margin:8px 0}
.badge{font-size:12px;padding:2px 8px;border-radius:999px;border:1px solid var(--line);background:var(--bg)}
.b-ok{background:var(--ok-bg);color:var(--ok);border-color:transparent;font-weight:600}
.b-warn{background:var(--warn-bg);color:var(--warn);border-color:transparent;font-weight:600}
.b-bad{background:var(--bad-bg);color:var(--bad);border-color:transparent;font-weight:600}
.b-acc{background:var(--accent-soft);color:var(--accent);border-color:transparent;font-weight:600}
.b-t1{background:#dbeafe;color:#1d4ed8;border-color:transparent;font-weight:600}
.b-t2{background:#d1fae5;color:#047857;border-color:transparent;font-weight:600}
.b-t3{background:#fef3c7;color:#b45309;border-color:transparent;font-weight:600}
.b-t4{background:#f3e8ff;color:#7e22ce;border-color:transparent;font-weight:600}
@media (prefers-color-scheme:dark){.b-t1{background:#1e3a8a;color:#93c5fd}.b-t2{background:#064e3b;color:#6ee7b7}.b-t3{background:#78350f;color:#fcd34d}.b-t4{background:#581c87;color:#d8b4fe}}
.grid3{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px}
.dom-card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.dom-gap{border-left:4px solid var(--warn)}
.dom-ok{border-left:4px solid var(--ok)}
.dom-sat{border-left:4px solid var(--accent)}
.track-bar{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0 14px}
.meta-row{font-size:13px;color:var(--muted);margin:6px 0}
.desc{font-size:13.5px;margin:8px 0;color:var(--ink)}
.box{background:var(--bg);border-left:3px solid var(--accent);padding:8px 12px;border-radius:6px;margin:8px 0;font-size:13px}
.reviews{margin:8px 0 0;padding-left:18px;font-size:12.5px;color:var(--muted)}
.reviews li{margin-bottom:4px}
.tbl-wrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:13px;background:var(--card);border:1px solid var(--line);border-radius:8px;overflow:hidden}
th{background:var(--accent);color:#fff;text-align:left;padding:8px 10px;font-weight:600;white-space:nowrap}
td{padding:7px 10px;border-bottom:1px solid var(--line);vertical-align:top}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px}
footer{margin-top:34px;padding-top:12px;border-top:1px solid var(--line);font-size:12px;color:var(--muted)}
a{color:var(--accent)}
""".strip()


def _fleet_load_summary(pol: dict, accts_state: dict, patrol_state: dict) -> list[dict]:
    """Compute per-account managed fleet load via canonical account_alloc.managed_fleet_load."""
    alloc = (pol.get("allocation") or {})
    caps = alloc.get("account_series_caps") or {"main": 6, "fleet6591": 6}
    managed_accts = list(alloc.get("managed_accounts") or caps.keys())
    pits = ((pol.get("pipeline") or {}).get("pits") or [])
    latest_run = ((patrol_state.get("runs") or [{}])[0] or {})
    pit_map = {p.get("family"): p for p in (latest_run.get("pits") or []) if isinstance(p, dict)}

    if AL is not None:
        ml = AL.managed_fleet_load(policies=pol, state=accts_state)
        # Reconcile active_backfills against passed-in patrol_state so synthetic/live reports match
        bf_by_acct = {}
        p_anch = alloc.get("series_anchor") or {}
        s_anch = (accts_state.get("series_anchor") or {})
        for p in pits:
            if not isinstance(p, dict) or p.get("status") == "paused":
                continue
            fam = p.get("family") or ""
            srch = p.get("search") or p.get("prefix") or fam
            pref = p.get("prefix") or ""
            owner = (
                p_anch.get(srch) or p_anch.get(pref)
                or s_anch.get(srch) or s_anch.get(pref)
                or ("main" if fam in ("tff", "htf", "ob") else (alloc.get("default_new") or "fleet6591"))
            )
            pm = pit_map.get(fam) or {}
            miss = pm.get("true_missing")
            if isinstance(miss, int) and not isinstance(miss, bool) and miss > 0:
                bf_by_acct[owner] = bf_by_acct.get(owner, 0) + 1
        rows = []
        for acct in managed_accts:
            info = ml.get(acct) or {}
            raw_cap = info["cap_shows"] if "cap_shows" in info else caps.get(acct, 6)
            rows.append({
                "acct": acct,
                "vip": bool(info.get("vip", acct == "main")),
                "active_shows": int(info.get("active_shows", 0)),
                "cap_shows": None if raw_cap is None else int(raw_cap),
                "active_backfills": bf_by_acct.get(acct, int(info.get("active_backfills", 0))),
                "managed_buckets": int(info.get("managed_buckets", 0)),
                "max_buckets": int(info.get("max_buckets", alloc.get("account_max_buckets", 80))),
                "shows": list(info.get("shows") or []),
            })
        return rows

    p_anch = alloc.get("series_anchor") or {}
    s_anch = (accts_state.get("series_anchor") or {})
    rows = []
    for acct in managed_accts:
        shows = []
        backfills = 0
        for p in pits:
            if not isinstance(p, dict) or p.get("status") == "paused":
                continue
            fam = p.get("family") or ""
            srch = p.get("search") or p.get("prefix") or fam
            owner = p_anch.get(srch) or s_anch.get(srch) or ("main" if fam in ("tff", "htf", "ob") else "fleet6591")
            if owner == acct:
                shows.append(srch)
                pm = pit_map.get(fam) or {}
                if (pm.get("true_missing") or 0) > 0:
                    backfills += 1
        active_fams = {p.get("family") for p in pits if isinstance(p, dict) and p.get("status") != "paused"}
        active_prefixes = tuple(p.get("prefix") for p in pits if isinstance(p, dict) and p.get("status") != "paused" and p.get("prefix"))
        buckets = 0
        for ch in (accts_state.get("channels") or {}).values():
            if not isinstance(ch, dict) or ch.get("acct") != acct:
                continue
            if (ch.get("source") or "").lower() == "test":
                continue
            nm = ch.get("name") or ""
            src = (ch.get("source") or "").lower()
            if src in active_fams or (active_prefixes and nm.startswith(active_prefixes)):
                buckets += 1
        info = ((accts_state.get("accounts") or {}).get(acct) or {})
        raw_cap = caps.get(acct, 6)
        rows.append(
            {
                "acct": acct,
                "vip": bool(info.get("vip", acct == "main")),
                "active_shows": len(shows),
                "cap_shows": None if raw_cap is None else int(raw_cap),
                "active_backfills": backfills,
                "managed_buckets": buckets,
                "max_buckets": int(alloc.get("account_max_buckets", 80)),
                "shows": shows,
            }
        )
    return rows


def _render_domain_heatmap(taste_profile: dict, pol: dict, gstate: dict) -> str:
    """Render 9-domain fleet coverage, 5 priority 0-show gaps & 2-round soft cooldown dashboard."""
    domains = (taste_profile or {}).get("domains") or []
    subcats = (taste_profile or {}).get("subcategories") or []
    if not domains:
        return '<div class="card"><p class="meta-row">尚未載入 9×39 品味設定檔。</p></div>'

    fv3 = (((pol.get("pipeline") or {}).get("curation") or {}).get("funnel_v3") or {})
    cooldown_rounds = int(fv3.get("domain_cooldown_rounds", 2))
    cooldown_list = CE.active_cooldown_subcats(gstate, rounds=cooldown_rounds)
    cooldown_set = set(cooldown_list)
    covered_subs = CE.covered_fleet_subcats(taste_profile, pol=pol, gs=gstate)
    priority_gaps = set((taste_profile or {}).get("priority_gap_subcats") or [])
    remaining_gaps = priority_gaps - covered_subs
    saturated = set((taste_profile or {}).get("saturated_subcats") or [])
    fleet_sub_map = (taste_profile or {}).get("active_fleet_subcats") or {}

    # Count active fleet shows per domain (active non-paused pits + non-refunded approvals with target_subcat)
    active_pits = [
        p for p in (((pol.get("pipeline") or {}).get("pits") or []))
        if isinstance(p, dict) and p.get("status") != "paused"
    ]
    dom_shows: dict[int, list[str]] = {int(d["id"]): [] for d in domains}
    for p in active_pits:
        fam = str(p.get("family") or "")
        label = str(p.get("search") or p.get("prefix") or fam)
        mapped_subs = fleet_sub_map.get(fam) or []
        seen_d = set()
        for sc in mapped_subs:
            try:
                did = int(str(sc).split("-")[0])
                if did in dom_shows and did not in seen_d:
                    dom_shows[did].append(f"{label}({sc})")
                    seen_d.add(did)
            except Exception:
                pass
    for a in (gstate.get("approvals") or []):
        if not isinstance(a, dict) or a.get("refunded"):
            continue
        sc = str(a.get("target_subcat") or "").strip()
        if sc and "-" in sc:
            try:
                did = int(sc.split("-")[0])
                nm = str(a.get("name") or a.get("slug") or "")
                entry = f"{nm}({sc})"
                if did in dom_shows and entry not in dom_shows[did]:
                    dom_shows[did].append(entry)
            except Exception:
                pass

    subs_by_dom: dict[int, list[dict]] = {}
    for s in subcats:
        if isinstance(s, dict):
            subs_by_dom.setdefault(int(s.get("domain_id") or 0), []).append(s)

    cards = []
    for d in domains:
        did = int(d["id"])
        shows = dom_shows.get(did) or []
        d_subs = subs_by_dom.get(did) or []
        d_gaps = [s["code"] for s in d_subs if s.get("code") in remaining_gaps]
        d_cool = [s["code"] for s in d_subs if s.get("code") in cooldown_set]
        d_sat = [s["code"] for s in d_subs if s.get("code") in saturated]

        cls = "dom-sat" if d_sat else ("dom-ok" if shows else ("dom-gap" if d_gaps else ""))
        badges = [f'<span class="badge {"b-ok" if shows else "b-warn"}">現役 {len(shows)} 檔</span>']
        if d_gaps:
            badges.append(f'<span class="badge b-t2">優先缺口 {_esc("/".join(d_gaps))}</span>')
        if d_sat:
            badges.append(f'<span class="badge b-acc">已飽和 {_esc("/".join(d_sat))}</span>')
        if d_cool:
            badges.append(f'<span class="badge b-bad">冷卻中 {_esc("/".join(d_cool))}</span>')

        show_txt = "、".join(shows) if shows else "（現役 0 檔）"
        cards.append(
            f"""<div class="dom-card {cls}">
  <div class="card-head">
    <b>D{did} {_esc(d.get('name'))}</b>
  </div>
  <div class="badges">{''.join(badges)}</div>
  <div class="meta-row">{_esc(show_txt)}</div>
</div>"""
        )

    cool_txt = "、".join(cooldown_list) if cooldown_list else "（無冷卻子類，五大缺口全開輪動）"
    gap_groups = (taste_profile or {}).get("priority_gap_groups") or []
    gap_pills_list = []
    for g in gap_groups:
        g_subs = list(g.get("subcats") or [])
        g_rem = [sc for sc in g_subs if sc not in covered_subs]
        if g_rem:
            gap_pills_list.append(
                f'<span class="badge b-t2">{_esc("/".join(g_rem))} {_esc(g.get("label"))}</span>'
            )
        else:
            gap_pills_list.append(
                f'<span class="badge b-ok">✓ {_esc("/".join(g_subs))} {_esc(g.get("label"))}（已補位）</span>'
            )
    gap_pills = "".join(gap_pills_list)
    return (
        f'<div class="card" style="margin-bottom:12px">'
        f'<div class="meta-row"><b>5 大零覆蓋高親和優先缺口</b></div>'
        f'<div class="badges">{gap_pills}</div>'
        f'<div class="meta-row"><b>近 {cooldown_rounds} 輪軟性領域冷卻子類</b>：{_esc(cool_txt)}</div>'
        f'</div>'
        f'<section class="grid3">{"".join(cards)}</section>'
    )


def _resolve_decision_lifecycle(
    ld: dict,
    gstate: dict,
    pol: dict | None = None,
    patrol_state: dict | None = None,
) -> tuple[str, str, bool]:
    """Return (status_label, badge_class, is_executed) for latest_decision."""
    if bool(ld.get("demo")):
        return "DEMO 預演（零副作用）", "b-warn", False
    rec_id = str(ld.get("recommend") or "").strip()
    rec_slug = str(ld.get("slug") or "").strip().lower()
    rec_name = re.sub(r"[\W_]+", " ", unicodedata.normalize("NFC", str(ld.get("name") or "")).lower(), flags=re.UNICODE).strip()
    if not rec_id or rec_id == "0":
        return "LIVE 決策（觀望）", "b-warn", False

    def _matches(entry_id=None, entry_slug="", entry_name="") -> bool:
        if rec_id and entry_id is not None and str(entry_id).strip() == rec_id:
            return True
        if rec_slug and entry_slug and str(entry_slug).strip().lower() == rec_slug:
            return True
        if rec_name and entry_name:
            en = re.sub(r"[\W_]+", " ", unicodedata.normalize("NFC", str(entry_name)).lower(), flags=re.UNICODE).strip()
            if en == rec_name:
                return True
        return False

    # 1) Check vetoes / refunded approvals
    for vt in (gstate.get("vetoes") or []):
        if isinstance(vt, dict) and _matches(vt.get("itunes_id"), vt.get("slug") or "", vt.get("title") or vt.get("name") or ""):
            return "已事後否決（已停更）", "b-bad", True

    matched_appr = None
    for ap in reversed(gstate.get("approvals") or []):
        if isinstance(ap, dict) and _matches(ap.get("itunes_id"), ap.get("slug") or "", ap.get("name") or ""):
            matched_appr = ap
            break
    if matched_appr and matched_appr.get("refunded"):
        return "已事後否決（已退額度）", "b-bad", True

    # 2) Check active/paused pit + patrol completion progress
    pits = ((pol or {}).get("pipeline") or {}).get("pits") or []
    latest_run = (((patrol_state or {}).get("runs") or [{}])[0] or {})
    pit_map = {
        str(p.get("family") or "").lower(): p
        for p in (latest_run.get("pits") or [])
        if isinstance(p, dict) and p.get("family")
    }
    for p in pits:
        if not isinstance(p, dict):
            continue
        fam = str(p.get("family") or "").strip().lower()
        if _matches(p.get("itunes_id"), fam, p.get("search") or p.get("prefix") or ""):
            if p.get("status") == "paused" or p.get("mode") == "paused":
                return "已上艦（已停更）", "b-warn", True
            pm = pit_map.get(fam) or {}
            comp = pm.get("completion")
            miss = pm.get("true_missing")
            if isinstance(miss, int) and not isinstance(miss, bool) and miss > 0:
                pct = f"{float(comp) * 100:.1f}%" if isinstance(comp, (int, float)) else "進行中"
                return f"已上艦・回填中（{pct}，尚缺 {miss} 集）", "b-acc", True
            if pm.get("status") == "complete" and miss == 0:
                return "已上艦・穩態維護中", "b-ok", True
            onb_dt = str((matched_appr or {}).get("onboarded_at") or "")[:10]
            return (f"已上艦・艦隊現役（{onb_dt}）" if onb_dt else "已上艦・艦隊現役"), "b-ok", True

    # 3) Check approval lifecycle
    if matched_appr:
        st = str(matched_appr.get("status") or "").lower()
        if st == "onboarded":
            onb_dt = str(matched_appr.get("onboarded_at") or "")[:10]
            return (f"已上艦（{onb_dt}）" if onb_dt else "已上艦"), "b-ok", True
        return "已核准・待上艦落地", "b-warn", True

    return "LIVE 提案（未自動開坑）", "b-warn", False


def _render_latest_decision_block(
    gstate: dict,
    *,
    pol: dict | None = None,
    patrol_state: dict | None = None,
) -> str:
    """Render latest Gate decision (live or demo) with execution lifecycle badge, N2 4-dim scores & N4 rationale."""
    ld = gstate.get("latest_decision") if isinstance(gstate, dict) else None
    if not isinstance(ld, dict) or not (ld.get("recommend") or ld.get("n2_ranked")):
        return '<p class="meta-row">尚無本版四軌 4 維主觀品味裁決紀錄（將於下次 patrol / demo 運行後更新）。</p>'

    life_lbl, life_cls, is_executed = _resolve_decision_lifecycle(ld, gstate, pol=pol, patrol_state=patrol_state)
    trk = str(ld.get("selected_track") or "")
    trk_lbl, trk_cls = TRACK_META.get(trk, (trk or "—", ""))
    sub = str(ld.get("target_subcat") or "—")

    n2_rows = []
    for r in (ld.get("n2_ranked") or []):
        if not isinstance(r, dict):
            continue
        r_trk_lbl, r_trk_cls = TRACK_META.get(str(r.get("track") or ""), (str(r.get("track") or "—"), ""))
        n2_rows.append(
            f"<tr>"
            f"<td><b>{_esc(r.get('name'))}</b></td>"
            f"<td><span class=\"badge {r_trk_cls}\">{_esc(r_trk_lbl)}</span></td>"
            f"<td>{_esc(r.get('subcat') or '—')}</td>"
            f"<td>{_esc(r.get('intellectual_density', '—'))}/25</td>"
            f"<td>{_esc(r.get('five_year_evergreen', '—'))}/25</td>"
            f"<td>{_esc(r.get('craft_and_voice', '—'))}/25</td>"
            f"<td>{_esc(r.get('complementarity_or_spark', '—'))}/25</td>"
            f"<td><b>{_esc(r.get('taste_score_100', '—'))}</b></td>"
            f"<td>{_esc((r.get('archetype_comparison') or '—')[:160])}</td>"
            f"</tr>"
        )
    n2_table = ""
    if n2_rows:
        n2_table = (
            '<div class="tbl-wrap" style="margin-top:10px"><table>'
            '<thead><tr><th>深評候選</th><th>軌道</th><th>子類</th><th>思想密度</th><th>5年雋永</th>'
            '<th>敘事工藝</th><th>互補驚喜</th><th>品味總分</th><th>S/C 原型對照</th></tr></thead>'
            f'<tbody>{"".join(n2_rows)}</tbody></table></div>'
        )

    why_html = ""
    if ld.get("why_not_top_numeric"):
        why_html = (
            f'<div class="box"><b>總策展人破格／終審論據（why_not_top_numeric）</b>：'
            f'{_esc(ld.get("why_not_top_numeric"))}</div>'
        )
    cool_html = ""
    if ld.get("cooldown_override_reason"):
        cool_html = (
            f'<div class="box"><b>冷卻破例覆蓋理由</b>：{_esc(ld.get("cooldown_override_reason"))}</div>'
        )
    rt_parts = [
        f"{_esc(r.get('name'))}: {'VETO' if r.get('veto') else 'PASS'}"
        for r in (ld.get("redteam") or []) if isinstance(r, dict)
    ]
    rt_line = f'<div class="meta-row"><b>強制紅隊（N3）</b>：{" ｜ ".join(rt_parts)}</div>' if rt_parts else ""

    pick_display = ld.get("name") or (str(ld.get("recommend")) if ld.get("recommend") else "觀望（紅隊全否決／暫不開坑）")
    pick_heading = "最近一次開坑決策（歷史紀錄）" if is_executed else "N4 總策展人欽點"
    acct_heading = "配帳" if is_executed else "預判配帳"
    return (
        f'<div class="box" style="margin-top:10px">'
        f'<div class="badges">'
        f'<span class="badge {life_cls}">{_esc(life_lbl)}</span>'
        f'<span class="badge {trk_cls}">軌道：{_esc(trk_lbl)}</span>'
        f'<span class="badge b-acc">目標子類：{_esc(sub)}</span>'
        f'<span class="badge">模型：{_esc(ld.get("model") or "—")}</span>'
        f'<span class="badge">決策時間：{_esc(ld.get("at") or "—")}</span>'
        f'</div>'
        f'<div class="meta-row"><b>{_esc(pick_heading)}</b>：<b>{_esc(pick_display)}</b>'
        f'（slug: <code>{_esc(ld.get("slug") or "—")}</code> ｜ {acct_heading}：{_esc(ld.get("assigned_acct") or "—")}）</div>'
        f'<div class="meta-row"><b>5 年判詞</b>：{_esc(ld.get("five_year_case") or "—")}</div>'
        f'<div class="meta-row"><b>策展評語</b>：{_esc(ld.get("taste_note") or "—")}</div>'
        f'{rt_line}'
        f'</div>'
        f'{why_html}{cool_html}{n2_table}'
    )


def build_report_html(
    week: str,
    db: dict,
    ctx_db: dict,
    pol: dict,
    gstate: dict,
    pstate: dict,
    accts_state: dict,
    taste_profile: dict | None = None,
    *,
    repo_root: str | None = None,
    lang: str = "en",
) -> tuple[str, dict]:
    lk = (lang or "en").strip().lower()
    is_es = (lk == "es")
    items = (db.get("items") if isinstance(db, dict) else {}) or {}
    ctx_items = (ctx_db.get("items") if isinstance(ctx_db, dict) else {}) or {}
    tp = taste_profile if isinstance(taste_profile, dict) else CE.load_taste_profile(
        CE.lang_paths(lk)["taste_profile_path"]
    )
    owned_idx = (
        {"ids": set(), "feeds": set(), "names": [], "norm_names": set(), "slugs": set()}
        if is_es
        else CE.build_owned_fleet_index(pol, gstate, repo_root=repo_root)
    )

    actionable, rejected, complete_cnt, unknown_cnt, vetoed_cnt = [], [], 0, 0, 0
    for k, v in items.items():
        if not isinstance(v, dict) or not str(k).isdigit():
            continue
        if v.get("vetoed") or (v.get("status") or "").lower() in ("vetoed", "avoid", "excluded"):
            vetoed_cnt += 1
            continue
        if CE.is_owned_candidate(k, v, owned_idx) or (v.get("status") or "").lower() in ("active", "paused"):
            complete_cnt += 1
            continue
        cov = CE.latest_coverage_of(v)
        cov_st = cov.get("status") or "unknown"
        if cov_st == "complete":
            complete_cnt += 1
        elif cov_st == "unknown":
            unknown_cnt += 1
        v2 = (v.get("score") or {}).get("v2")
        tot = float(v2.get("total") if isinstance(v2, dict) else (v2 or 0))
        if v.get("hard_reject_reason"):
            rejected.append((tot, k, v, cov))
            continue
        if cov_st in ("absent", "incomplete_or_stale"):
            actionable.append((tot, k, v, cov))

    actionable.sort(key=lambda x: -x[0])
    rejected.sort(key=lambda x: -x[0])
    fleet_rows = _fleet_load_summary(pol, accts_state, pstate)
    vetoes = list(gstate.get("vetoes") or [])
    latest_log = ((gstate.get("log") or [None])[-1] or {})
    gen_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    # Build 4-track stratified finalist pool (exact parity with gate.py)
    pool = []
    if GATE is not None:
        try:
            pool = GATE.build_stratified_pool(
                pol=pol,
                gs=gstate,
                taste_profile=tp,
                allow_on_demand=False,
                entries_override=items,
                ctx_override=ctx_items,
            )
        except Exception:
            pool = []

    # Build display list: stratified 4-track pool (or actionable fallback for minimal fixtures)
    display_rows = []
    if pool:
        for c in pool:
            k = str(c["itunes_id"])
            v = items.get(k) or {}
            cov = CE.latest_coverage_of(v) if v else {"status": c.get("coverage_status") or "absent", "gap_summary": c.get("coverage_gap") or ""}
            display_rows.append((float(c.get("score") or 0), k, v, cov, c))
    else:
        for tot, k, v, cov in actionable[:15]:
            sub = CE.classify_candidate_subcat(v, ctx_items.get(str(k)) or {}, tp) if tp else {}
            display_rows.append((tot, k, v, cov, {
                "entry_track": "overall",
                "track_reason": "",
                "inferred_subcat": sub.get("subcat") or "",
                "inferred_subcat_name": sub.get("subcat_name") or "",
                "is_priority_gap": bool(sub.get("is_priority_gap")),
                "is_s_tier_archetype": bool(sub.get("is_s_tier_archetype")),
                "gray_zone": v.get("gray_zone") or "",
                "domain_cooldown": False,
            }))

    track_counts = {tk: 0 for tk in ("overall", "gap_longtail", "s_tier_upgrade", "chaos_wildcard")}
    for _, _, _, _, meta in display_rows:
        tk = meta.get("entry_track") or "overall"
        track_counts[tk] = track_counts.get(tk, 0) + 1
    track_bar_html = "".join(
        f'<span class="badge {TRACK_META[tk][1]}">{TRACK_META[tk][0]}：{track_counts.get(tk, 0)} 檔</span>'
        for tk in ("overall", "gap_longtail", "s_tier_upgrade", "chaos_wildcard")
    )

    top_cards_html = []
    for rank_i, (tot, k, v, cov, meta) in enumerate(display_rows, 1):
        ctx = ctx_items.get(str(k)) or {}
        v2 = (v.get("score") or {}).get("v2") or {}
        rss = v.get("rss") or {}
        cov_st = cov.get("status") or "absent"
        cov_badge = (
            '<span class="badge b-ok">平台空缺</span>'
            if cov_st == "absent"
            else '<span class="badge b-warn">覆蓋不足 / 停更落後</span>'
        )
        trk = str(meta.get("entry_track") or "overall")
        trk_lbl, trk_cls = TRACK_META.get(trk, (trk, ""))
        sub_code = str(meta.get("inferred_subcat") or ctx.get("inferred_subcat") or "")
        sub_name = str(meta.get("inferred_subcat_name") or ctx.get("inferred_subcat_name") or "")
        gz = str(meta["gray_zone"]).strip() if ("gray_zone" in meta and meta.get("gray_zone") is not None) else CE._resolve_gray_zone(v, ctx)

        extra_badges = [f'<span class="badge {trk_cls}">{_esc(trk_lbl)}</span>']
        if sub_code:
            extra_badges.append(f'<span class="badge">{_esc(sub_code)} {_esc(sub_name[:12])}</span>')
        if meta.get("is_priority_gap"):
            extra_badges.append('<span class="badge b-t2">0 檔優先缺口</span>')
        if meta.get("is_s_tier_archetype"):
            extra_badges.append('<span class="badge b-t3">S 級黃金原型</span>')
        if gz:
            extra_badges.append(f'<span class="badge b-t4">{_esc(GRAY_ZONE_LABELS.get(gz, gz))}</span>')
        if meta.get("domain_cooldown"):
            extra_badges.append('<span class="badge b-bad">領域冷卻中</span>')

        est_days = ctx.get("est_backfill_days", v.get("est_backfill_days"))
        div_sc = ctx.get("fleet_diversity_score")
        peren = v2.get("perennial") if isinstance(v2, dict) else None
        learn = v2.get("learning") if isinstance(v2, dict) else None
        desc = ctx.get("full_description") or v.get("description") or ""
        wiki = ctx.get("wikipedia") or {}
        reviews = ctx.get("apple_reviews") or []

        wiki_html = ""
        if wiki.get("extract"):
            wiki_html = (
                f'<div class="box"><b>百科背景（{_esc(wiki.get("title"))}）</b>：'
                f'{_esc(wiki.get("extract")[:320])}</div>'
            )
        div_html = ""
        if ctx.get("diversity_note"):
            div_html = f'<div class="meta-row"><b>艦隊互補性</b>：{_esc(ctx.get("diversity_note"))}</div>'
        trk_reason_html = ""
        if meta.get("track_reason"):
            trk_reason_html = f'<div class="meta-row"><b>入圍軌道理由</b>：{_esc(meta.get("track_reason"))}</div>'
        rev_html = ""
        if reviews:
            lis = "".join(
                f'<li>★{_esc(r.get("rating") or "?")} <b>{_esc(r.get("title"))}</b> — {_esc((r.get("summary") or "")[:160])}</li>'
                for r in reviews[:3]
            )
            rev_html = f'<ul class="reviews">{lis}</ul>'

        card = f"""<article class="card">
  <div class="card-head">
    <h3 class="card-title">#{rank_i} {_esc(v.get('name'))}</h3>
    <div><span class="badge b-acc">規則分 {tot:.1f}</span></div>
  </div>
  <div class="badges">{''.join(extra_badges)}</div>
  <div class="meta-row">製作／主持：{_esc(v.get('artist') or '—')} ｜ 類型：{_esc(', '.join(ctx.get('genres') or v.get('genres') or [v.get('genre') or '—']))} ｜ 發行分級：{_esc(v.get('publisher_class') or '—')}</div>
  <div class="badges">
    {cov_badge}
    <span class="badge">雋永 {peren if peren is not None else '—'}/15</span>
    <span class="badge">學習 {learn if learn is not None else '—'}/15</span>
    <span class="badge">單集 {rss.get('median_min') or '—'} min</span>
    <span class="badge">集數 {rss.get('items') or v.get('track_count') or '—'}</span>
    <span class="badge">預估回填 {f'{est_days} 天' if est_days is not None else '—'}</span>
    <span class="badge">多樣性 {f'{div_sc}/10' if div_sc is not None else '—'}</span>
  </div>
  {trk_reason_html}
  <div class="meta-row"><b>平台覆蓋詳情</b>：{_esc(cov.get('gap_summary') or cov_st)}</div>
  {div_html}
  <p class="desc">{_esc(desc[:420] + ('…' if len(desc) > 420 else ''))}</p>
  {wiki_html}
  {rev_html}
</article>"""
        top_cards_html.append(card)

    if not top_cards_html:
        top_cards_html.append('<div class="card">本週無符合條件的新增候選。</div>')

    heatmap_html = _render_domain_heatmap(tp, pol, gstate)
    latest_dec_html = _render_latest_decision_block(gstate, pol=pol, patrol_state=pstate)

    rej_rows_html = []
    for tot, _k, v, _cov in rejected[:35]:
        rej_rows_html.append(
            f"<tr><td>{_esc(v.get('name'))}</td><td>{_esc(v.get('genre') or '—')}</td>"
            f"<td>{tot:.1f}</td><td><span class=\"badge b-bad\">{_esc(v.get('hard_reject_reason'))}</span></td></tr>"
        )

    fleet_cards = []
    es_auto = str(((pol.get("pipeline") or {}).get("es_autonomy")) or "shadow").strip().lower()
    es_allowlist = [
        str(x).strip()
        for x in (((pol.get("pipeline") or {}).get("es_demo_allowlist")) or [])
        if str(x).strip()
    ]
    if is_es:
        es_run = ((pstate.get("runs") or [{}])[0] or {})
        es_accts = es_run.get("accounts") or {}
        if es_auto == "demo":
            es_stage_lbl = "Stage 1 DEMO"
            es_write_desc = f"白名單受控試跑（es_autonomy=demo；白名單 {len(es_allowlist)} 檔）"
            es_badge_cls = "b-acc"
        elif es_auto in ("canary", "full"):
            es_stage_lbl = f"Stage ES {es_auto.upper()}"
            es_write_desc = f"自治等級 es_autonomy={es_auto}"
            es_badge_cls = "b-ok"
        else:
            es_stage_lbl = "Stage 0 Shadow 唯讀"
            es_write_desc = "禁止（es_autonomy=shadow，0 次西語寫入）"
            es_badge_cls = "b-warn"
        es_pits_cnt = sum(
            1 for p in ((pol.get("pipeline") or {}).get("pits") or [])
            if isinstance(p, dict) and p.get("status") != "paused"
            and str(p.get("lang") or "en").strip().lower() == "es"
        )
        if es_accts:
            for acct_name, info in es_accts.items():
                if not isinstance(info, dict):
                    continue
                ok_lbl = "OK" if info.get("ok") else ("略過" if info.get("skipped") else "待查")
                ch_cnt = int(info.get("fleet_channels") or 0)
                fleet_cards.append(
                    f"""<div class="card">
  <div class="card-head">
    <b>西語帳號：{_esc(acct_name)}</b>
    <span class="badge {es_badge_cls}">{_esc(es_stage_lbl)}（{ok_lbl}）</span>
  </div>
  <div class="meta-row">ES 受管節目：<b>{es_pits_cnt if ch_cnt > 0 else 0}</b> ｜ ES 受管頻道：<b>{ch_cnt}</b> ｜ 已保護濾除：{int(info.get('protected_filtered') or 0)}</div>
  <div class="meta-row">寫入權限：{_esc(es_write_desc)}</div>
</div>"""
                )
        else:
            fleet_cards.append(
                f'<div class="card"><b>西語艦隊（{_esc(es_stage_lbl)}）</b>'
                f'<div class="meta-row">目前受管西語節目：{es_pits_cnt} 檔；寫入權限：{_esc(es_write_desc)}。</div></div>'
            )
    else:
        for fr in fleet_rows:
            shows_txt = "、".join(fr["shows"]) if fr["shows"] else "（目前空置，優先承接新坑）"
            fleet_cards.append(
                f"""<div class="card">
  <div class="card-head">
    <b>帳號：{_esc(fr['acct'])}</b>
    <span class="badge {'b-acc' if fr['vip'] else ''}">{'VIP' if fr['vip'] else '標準'}</span>
  </div>
  <div class="meta-row">受管節目：<b>{fr['active_shows']}/{'∞' if fr['cap_shows'] is None else fr['cap_shows']}</b> ｜ 活躍回填：{fr['active_backfills']} ｜ 分桶頻道：{fr['managed_buckets']}/{fr['max_buckets']}</div>
  <div class="meta-row">現役節目：{_esc(shows_txt)}</div>
</div>"""
            )

    veto_html = ""
    if vetoes:
        v_lis = "".join(
            f"<li><b>{_esc(x.get('title') or x.get('slug'))}</b>（{_esc((x.get('at') or '')[:10])}）：{_esc(x.get('reason'))}</li>"
            for x in vetoes[-10:]
        )
        veto_html = f"<ul>{v_lis}</ul>"
    else:
        veto_html = "<p class=\"meta-row\">尚無歷史事後否決紀錄。</p>"

    budget_cap = int((pol.get("pipeline") or {}).get("monthly_pit_budget", 2))
    now_ts = time.time()
    live_appr = [
        a for a in (gstate.get("approvals") or [])
        if isinstance(a, dict) and not a.get("refunded") and (now_ts - float(a.get("at") or 0)) < 30 * 86400
    ]
    budget_used_val = len(live_appr) if isinstance(gstate.get("approvals"), list) else latest_log.get("budget_used", "—")
    has_active_backfill = any(fr.get("active_backfills", 0) > 0 for fr in fleet_rows)
    gate_open_raw = latest_log.get("open")
    gate_open_eff = (
        gate_open_raw is True
        and not latest_log.get("approved_this_run")
        and not (isinstance(budget_used_val, int) and budget_used_val >= budget_cap)
        and not has_active_backfill
    )
    if gate_open_eff:
        gate_badge = '<span class="badge b-ok">OPEN</span>'
    elif gate_open_raw is True:
        gate_badge = '<span class="badge b-warn">HOLD（已開坑／待補庫）</span>'
    else:
        gate_badge = '<span class="badge b-warn">HOLD</span>'
    if is_es:
        if es_auto == "demo":
            es_gate_badge = '<span class="badge b-acc">DEMO（白名單受控試跑，0 自動工單）</span>'
        elif es_auto in ("canary", "full"):
            es_gate_badge = f'<span class="badge b-ok">{_esc(es_auto.upper())}（ES 自治啟動）</span>'
        else:
            es_gate_badge = '<span class="badge b-warn">SHADOW（唯讀觀察，0 工單）</span>'
        gate_info = (
            f"西語閘門狀態：{es_gate_badge} ｜ "
            f"自治等級 {_esc(es_auto)} ｜ "
            f"入圍池 {latest_log.get('pool_size', len(display_rows))} 檔 ｜ "
            f"更新時間 {_esc(latest_log.get('at') or '—')}"
        )
    else:
        gate_info = (
            f"最近巡檢閘門狀態：{gate_badge} ｜ 連綠 {latest_log.get('streak', '—')} ｜ "
            f"本月額度 {budget_used_val}/{budget_cap} ｜ "
            f"更新時間 {_esc(latest_log.get('at') or '—')}"
        )

    absent_cnt = sum(1 for _, _, _, c in actionable if c.get("status") == "absent")
    incomp_cnt = sum(1 for _, _, _, c in actionable if c.get("status") == "incomplete_or_stale")
    es_title_tag = (
        "ES DEMO 試跑"
        if es_auto == "demo"
        else (f"ES {es_auto.upper()}" if es_auto in ("canary", "full") else "ES Shadow 唯讀")
    )
    page_title = (
        f"每週西語策展海選報告 v3（{es_title_tag}）· {_esc(week)}"
        if is_es
        else f"每週策展海選報告 v3 · {_esc(week)}"
    )
    sub_banner = (
        f"五區西語榜單（ES/MX/AR/CO/CL）× 九大真實長青分榜 × S 級原型反掃 × 四軌分層入圍池 ｜ 生成於 {_esc(gen_at)} ｜ <a href=\"index.html\">歷週索引</a>"
        if is_es
        else f"四區英語榜單（US/GB/AU/CA）× 九大真實長青分榜 × S 級原型反掃 × 四軌分層入圍池 ｜ 生成於 {_esc(gen_at)} ｜ <a href=\"index.html\">歷週索引</a>"
    )
    redline_heading = (
        "5. 硬紅線淘汰透明清單（Q1 四紅線＋西語門檻＋機械帶讀）"
        if is_es
        else "5. 硬紅線淘汰透明清單（Q1 四紅線＋英語門檻＋機械帶讀）"
    )

    page = f"""<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{ROBOTS_META}
<title>{page_title}</title>
<style>{_css()}</style>
</head>
<body>
<main class="wrap">
  <header>
    <h1>{page_title}</h1>
    <p class="sub">{sub_banner}</p>
  </header>

  <section class="kpis">
    <div class="kpi"><b>{len(items)}</b><span>候選總庫</span></div>
    <div class="kpi"><b>{len(actionable)}</b><span>本週可選（空缺 {absent_cnt} / 殘缺 {incomp_cnt}）</span></div>
    <div class="kpi"><b>{len(display_rows)}</b><span>四軌決賽入圍池</span></div>
    <div class="kpi"><b>{len(rejected)}</b><span>硬紅線淘汰（透明審計）</span></div>
    <div class="kpi"><b>{complete_cnt}</b><span>平台已有完整歸檔</span></div>
    <div class="kpi"><b>{unknown_cnt}</b><span>探測未知（禁止入選）</span></div>
    <div class="kpi"><b>{vetoed_cnt}</b><span>歷史否決 / 排除</span></div>
  </section>

  <h2>1. 四軌決賽候選分欄視圖（綜合高分 × 缺口長尾 × S 級補完 × 混沌野卡）</h2>
  <div class="track-bar">{track_bar_html}</div>
  <section class="cards">
    {''.join(top_cards_html)}
  </section>

  <h2>2. 艦隊 9 大領域覆蓋與軟性冷卻儀表板</h2>
  {heatmap_html}

  <h2>3. 現役艦隊負載儀表板</h2>
  <section class="grid2">
    {''.join(fleet_cards)}
  </section>

  <h2>4. 最新 Gate 決策摘要（4 維主觀品味量表 × N4 破格論據）與否決記憶</h2>
  <section class="card">
    <p class="meta-row">{gate_info}</p>
    {latest_dec_html}
    <h3 style="margin:18px 0 8px;font-size:15px">歷史事後否決記憶</h3>
    {veto_html}
  </section>

  <h2>{redline_heading}</h2>
  <div class="tbl-wrap">
    <table>
      <thead><tr><th>節目名稱</th><th>主分類</th><th>參考分</th><th>淘汰原因</th></tr></thead>
      <tbody>{''.join(rej_rows_html) or '<tr><td colspan="4">無淘汰紀錄</td></tr>'}</tbody>
    </table>
  </div>

  <footer>
    本頁為自動化策展週報 v3（零外連 CDN、零機密資訊、已設定搜尋引擎禁止索引）。
  </footer>
</main>
</body>
</html>
"""
    stats = {
        "week": week,
        "total": len(items),
        "actionable": len(actionable),
        "absent": absent_cnt,
        "incomplete_or_stale": incomp_cnt,
        "pool_size": len(display_rows),
        "track_counts": track_counts,
        "rejected": len(rejected),
        "complete": complete_cnt,
        "unknown": unknown_cnt,
        "top_names": [v.get("name") for _, _, v, _, _ in display_rows[:5] if v.get("name")],
    }
    return page, stats


def build_index_html(reports_dir: str = REPORTS_DIR, *, lang: str = "en") -> str:
    is_es = (lang or "en").strip().lower() == "es"
    idx_title = "西語策展週報索引（ES Shadow）" if is_es else "策展週報索引"
    idx_h1 = "西語策展週報歷週索引（ES Shadow）" if is_es else "策展週報歷週索引"
    files = sorted(
        [os.path.basename(p) for p in glob.glob(os.path.join(reports_dir, "weekly-report-*.html"))],
        reverse=True,
    )
    items_html = "".join(
        f'<li><a href="{_esc(fn)}">{_esc(fn.replace("weekly-report-", "").replace(".html", ""))}</a></li>'
        for fn in files
    )
    return f"""<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{ROBOTS_META}
<title>{idx_title}</title>
<style>{_css()}</style>
</head>
<body>
<main class="wrap">
  <header>
    <h1>{idx_h1}</h1>
    <p class="sub"><a href="latest.html">前往最新一期週報 →</a></p>
  </header>
  <section class="card">
    <ul>{items_html or '<li>尚無週報</li>'}</ul>
  </section>
</main>
</body>
</html>
"""


def generate_weekly_report(
    *,
    week: str | None = None,
    lang: str = "en",
    cand_path: str | None = None,
    ctx_path: str | None = None,
    pol_path: str = POL_PATH,
    taste_profile_path: str | None = None,
    gstate_path: str | None = None,
    pstate_path: str | None = None,
    accts_path: str = ACCTS_PATH,
    docs_dir: str = DOCS_DIR,
    notify: bool = False,
    report_base_url: str = "",
) -> dict:
    lk = (lang or "en").strip().lower()
    is_es = (lk == "es")
    lp = CE.lang_paths(lk)
    eff_cand = cand_path or lp["cand_path"]
    eff_ctx = ctx_path or lp["ctx_path"]
    eff_tp = taste_profile_path or lp["taste_profile_path"]
    eff_gs = gstate_path or lp["gate_state_path"]
    eff_ps = pstate_path or lp["patrol_state_path"]

    week = week or iso_week_now()
    ensure_stealth_guards(docs_dir)
    reports_dir = os.path.join(docs_dir, "reports", "es") if is_es else os.path.join(docs_dir, "reports")
    os.makedirs(reports_dir, exist_ok=True)

    db = _rj(eff_cand, {"items": {}}) or {"items": {}}
    ctx_db = _rj(eff_ctx, {"items": {}}) or {"items": {}}
    pol = _rj(pol_path, {}) or {}
    gstate = _rj(eff_gs, {}) or {}
    pstate = _rj(eff_ps, {}) or {}
    accts_state = _rj(accts_path, {}) or {}
    tp = CE.load_taste_profile(eff_tp)

    page_html, stats = build_report_html(
        week, db, ctx_db, pol, gstate, pstate, accts_state,
        taste_profile=tp,
        repo_root=(_REPO if os.path.abspath(eff_cand) == os.path.abspath(CAND_PATH) else None),
        lang=lk,
    )
    wk_file = os.path.join(reports_dir, f"weekly-report-{week}.html")
    latest_file = os.path.join(reports_dir, "latest.html")
    index_file = os.path.join(reports_dir, "index.html")

    with open(wk_file, "w", encoding="utf-8", newline="\n") as f:
        f.write(page_html)
    with open(latest_file, "w", encoding="utf-8", newline="\n") as f:
        f.write(page_html)
    with open(index_file, "w", encoding="utf-8", newline="\n") as f:
        f.write(build_index_html(reports_dir, lang=lk))

    tc = stats.get("track_counts") or {}
    print(
        f"[weekly_report:{lk}] wrote {wk_file} + latest.html + index.html "
        f"(actionable={stats['actionable']}, pool={stats.get('pool_size', 0)} "
        f"[t1={tc.get('overall',0)}/t2={tc.get('gap_longtail',0)}/t3={tc.get('s_tier_upgrade',0)}/t4={tc.get('chaos_wildcard',0)}], "
        f"rejected={stats['rejected']}, unknown={stats['unknown']})"
    )

    if notify:
        base = (report_base_url or os.environ.get("REPORT_BASE_URL") or "").strip().rstrip("/")
        rel_latest = "reports/es/latest.html" if is_es else "reports/latest.html"
        click_url = f"{base}/{rel_latest}" if base else (os.environ.get("NTFY_CLICK") or "").strip()
        top_line = " · ".join(stats["top_names"][:4]) or "無"
        title_prefix = "每週西語策展週報（Shadow）" if is_es else "每週策展週報"
        body = (
            f"本週可選 {stats['actionable']} 檔（空缺 {stats['absent']}／殘缺 {stats['incomplete_or_stale']}）｜"
            f"四軌決賽池 {stats.get('pool_size', 0)} 檔（高分 {tc.get('overall',0)}／長尾 {tc.get('gap_longtail',0)}／"
            f"S原型 {tc.get('s_tier_upgrade',0)}／野卡 {tc.get('chaos_wildcard',0)}）｜"
            f"硬紅線淘汰 {stats['rejected']}｜未知 {stats['unknown']}\n"
            f"焦點：{top_line}"
        )
        if click_url:
            body += f"\n點擊開啟行動版週報：{click_url}"
        NTFY.send(f"{title_prefix} {week}", body, prio=3, tags=["newspaper", "podcast"], click=click_url or None)

    stats["lang"] = lk
    return stats


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate weekly HTML curation report.")
    ap.add_argument("--lang", choices=["en", "es"], default="en")
    ap.add_argument("--week", default="", help="Override ISO week label (e.g. 2026-W50)")
    ap.add_argument("--notify", action="store_true", help="Send ntfy notification with report link")
    ap.add_argument("--base-url", default="", help="GitHub Pages base URL for click link")
    args = ap.parse_args()
    generate_weekly_report(
        week=args.week or None,
        lang=args.lang,
        notify=args.notify,
        report_base_url=args.base_url,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
