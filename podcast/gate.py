#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""podcast/gate.py — 開坑裁決閘 Gate v3（海選漏斗 v3 × 四軌分層池 × 兩段混合制 LLM × 2 輪軟性冷卻）。

權責三層：政策硬門與四軌分層池在代碼 → 4 節點兩段混合制 LLM 裁決（N1 跨軌初篩 → N2 4 維主觀品味量表 → 強制 N3 紅隊 → N4 總策展人破格終審＋命名）→ 領域冷卻與事後否決記憶閉環。
防無限開坑硬不變式：
  1. 全部非 paused 活躍坑位 true_missing == 0（backlog_wip_limit == 0）且連綠達標
  2. 無尚未消費的 state/pit-work-order.json
  3. 活躍節目數 < fleet_max_active_shows (12) 且存在可用配額帳號
  4. 滑動 30 天核准數（排除已退款 veto）< monthly_pit_budget (2)
  5. 候選覆蓋狀態嚴格限定 absent 或 incomplete_or_stale（絕不放行 present=None / unknown）
"""
import argparse
import glob
import json
import math
import os
import re
import sys
import time
import unicodedata
import requests

_PODCAST = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_PODCAST)
for _p in (_PODCAST, os.path.join(_REPO, "lib"), os.path.join(_REPO, "jobs")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import gemini_selector as GS  # noqa: E402
import ntfy as _NTFY  # noqa: E402
try:
    import account_alloc as AL  # noqa: E402
except Exception:
    AL = None
try:
    import context_enrich as CE  # noqa: E402
except Exception:
    CE = None

POL = os.path.join(_REPO, "policies", "policies.json")
TASTE_PROFILE = os.path.join(_REPO, "policies", "taste_profile.json")
PSTATE = os.environ.get("PATROL_STATE", os.path.join(_REPO, "state", "patrol-state.json"))
GSTATE = os.path.join(_REPO, "state", "gate-state.json")
CAND = os.path.join(_REPO, "state", "candidates.json")
CTX = os.path.join(_REPO, "state", "candidate_context.json")
WORK_ORDER = os.path.join(_REPO, "state", "pit-work-order.json")
FLEET_HEALTH = os.path.join(_REPO, "state", "fleet-health.json")
_DEFAULT_WORK_ORDER = WORK_ORDER

TRACK_LABELS = {
    "overall": "綜合高分",
    "gap_longtail": "缺口長尾",
    "s_tier_upgrade": "S 級補完",
    "chaos_wildcard": "混沌野卡",
}

_BANNED_DESC_RE = re.compile(
    r"(RSS|同步|AI ?字幕|AI ?逐字稿|逐字稿|搬运|搬運|uploadprivatemedia|needAISubtitle|官方同步)",
    re.I,
)


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def ntfy(title, body, prio=3, click=None):
    _NTFY.send(title, body, prio=prio, tags=["podcast"], log=log, click=click)


def _rj(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _norm_name(s):
    nfc = unicodedata.normalize("NFC", s or "").lower()
    return re.sub(r"[\W_]+", " ", nfc, flags=re.UNICODE).strip()


def _latest_cov(v):
    """Extract canonical 4-state coverage status: absent | incomplete_or_stale | complete | unknown."""
    cov = v.get("coverage") or {}
    if isinstance(cov, dict) and cov:
        latest_wk = sorted(cov.keys())[-1]
        entry = cov.get(latest_wk)
        if isinstance(entry, dict):
            st = (entry.get("status") or "").strip().lower()
            if st in ("absent", "incomplete_or_stale", "complete", "unknown"):
                return st, entry
            pres = entry.get("present")
            if pres is False:
                return "absent", entry
            if pres is True:
                return "complete", entry
            return "unknown", entry
    st0 = (v.get("coverage_status") or "").strip().lower()
    if st0 in ("absent", "incomplete_or_stale", "complete", "unknown"):
        return st0, {"status": st0}
    return "unknown", {}


def _safe_slug(raw_slug, fallback_name=""):
    """Normalize slug on word boundaries with NFKD ASCII fold (3-21 chars, [a-z][a-z0-9_]*, never starts with ob)."""
    src = (raw_slug or fallback_name or "").strip()
    nfkd = unicodedata.normalize("NFKD", src)
    folded = "".join(ch for ch in nfkd if not unicodedata.combining(ch)).lower()
    words = [w for w in re.split(r"[^a-z0-9]+", folded) if w]
    if not words:
        return ""
    if not words[0][0].isalpha():
        words.insert(0, "show")
    out = ""
    for w in words:
        cand = f"{out}_{w}" if out else w
        if len(cand) <= 21:
            out = cand
        elif not out:
            out = w[:21]
            break
        else:
            break
    out = out.strip("_")
    if out.startswith("ob"):
        out = ("pod_" + out)[:21].rstrip("_")
    if len(out) < 3:
        out = (out + "_pod")[:21]
    return out


def _clean_short_name(raw_short, full_name):
    s = (raw_short or "").strip()
    if not s:
        s = re.split(r"\s*(?:[:：|—–]| - )\s*", (full_name or "").strip())[0].strip()
    s = _BANNED_DESC_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip(" -|•·:")
    if len(s) < 2:
        s = _BANNED_DESC_RE.sub("", full_name or "").strip()[:40] or "Podcast"
    return s[:48]


def _clean_desc(raw_desc, show_name, lang="en"):
    s = _BANNED_DESC_RE.sub("", (raw_desc or "").strip())
    s = re.sub(r"https?://\S+", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) < 10:
        lang_lbl = "深度西語原聲節目" if (lang or "en").strip().lower() == "es" else "深度英語原聲節目"
        return f"{_clean_short_name('', show_name)}：{lang_lbl}，適合精聽與長期複習。"
    return s[:280]


def load_taste_profile(pol=None):
    """Load sanitized public taste_profile.json (graceful {} fallback)."""
    full_pol = pol if isinstance(pol, dict) else (_rj(POL, {}) or {})
    pipe = full_pol.get("pipeline") if isinstance(full_pol.get("pipeline"), dict) else full_pol
    fv3 = ((pipe.get("curation") or {}).get("funnel_v3") or {})
    rel = fv3.get("taste_profile") or ""
    cand_path = os.path.join(_REPO, rel) if rel else TASTE_PROFILE
    if CE is not None:
        tp = CE.load_taste_profile(cand_path)
        if tp:
            return tp
    return _rj(cand_path, {}) or {}


def active_cooldown_subcats(gs, rounds=2):
    """Return recently approved non-refunded target_subcats subject to soft domain cooldown."""
    if CE is not None:
        return CE.active_cooldown_subcats(gs, rounds=rounds)
    if not isinstance(gs, dict) or rounds <= 0:
        return []
    effective = [
        a for a in (gs.get("approvals") or [])
        if isinstance(a, dict) and not a.get("refunded") and (a.get("target_subcat") or "").strip()
    ]
    out = []
    for a in reversed(effective[-rounds:]):
        sc = str(a.get("target_subcat") or "").strip()
        if sc and sc not in out:
            out.append(sc)
    return out


def _collect_eligible(pol=None, gs=None, taste_profile=None, *, entries_override=None, ctx_override=None):
    """Collect all hard-gate eligible candidates enriched with 9×39 subcat & cooldown metadata."""
    full_pol = pol if isinstance(pol, dict) else (_rj(POL, {}) or {})
    pipe = full_pol.get("pipeline") if isinstance(full_pol.get("pipeline"), dict) else full_pol
    gs = gs if isinstance(gs, dict) else (_rj(GSTATE, {}) or {})
    tp = taste_profile if isinstance(taste_profile, dict) else load_taste_profile(full_pol)

    if entries_override is not None:
        entries = entries_override
    else:
        db = _rj(CAND)
        if not isinstance(db, dict):
            return [], full_pol, gs, tp, []
        raw = db.get("items") if isinstance(db, dict) else None
        entries = raw if isinstance(raw, dict) else {
            k: v for k, v in (db or {}).items()
            if isinstance(v, dict) and "name" in v
        }
    ctx_db = ctx_override if isinstance(ctx_override, dict) else ((_rj(CTX, {}) or {}).get("items") or {})

    fv3 = ((pipe.get("curation") or {}).get("funnel_v3") or {})
    cooldown_rounds = int(fv3.get("domain_cooldown_rounds", 2))
    cooldown_list = active_cooldown_subcats(gs, rounds=cooldown_rounds)
    cooldown_set = set(cooldown_list)

    # Build canonical owned-fleet exclusion index + historical vetoes (no 30-day expiry on owned approvals!)
    owned_idx = (
        CE.build_owned_fleet_index(
            full_pol,
            gs,
            repo_root=(_REPO if entries_override is None else None),
        )
        if CE is not None
        else None
    )
    covered_subs = CE.covered_fleet_subcats(tp, pol=full_pol, gs=gs) if CE is not None else set()

    excluded_names = set()
    excluded_ids = set()
    if owned_idx is None:
        for p in (pipe.get("pits") or []):
            if not isinstance(p, dict):
                continue
            for field in ("search", "prefix", "family"):
                nm = _norm_name(p.get(field) or "")
                if nm and len(nm) >= 4:
                    excluded_names.add(nm)
        for show_name in ((full_pol.get("podcast") or {}).get("owners") or {}).keys():
            nm = _norm_name(show_name)
            if nm and len(nm) >= 4:
                excluded_names.add(nm)
        for ap in (gs.get("approvals") or []):
            if not isinstance(ap, dict) or ap.get("refunded"):
                continue
            if ap.get("itunes_id"):
                excluded_ids.add(str(ap["itunes_id"]))
            for field in ("name", "slug"):
                nm = _norm_name(ap.get(field) or "")
                if nm and len(nm) >= 3:
                    excluded_names.add(nm)
    for vt in (gs.get("vetoes") or []):
        if not isinstance(vt, dict):
            continue
        if vt.get("itunes_id"):
            excluded_ids.add(str(vt["itunes_id"]))
        for field in ("title", "name", "slug"):
            nm = _norm_name(vt.get(field) or "")
            if nm and len(nm) >= 3:
                excluded_names.add(nm)

    out = []
    for k, v in entries.items():
        if not isinstance(v, dict) or not str(k).isdigit():
            continue
        if str(k) in excluded_ids:
            continue
        if owned_idx is not None and CE.is_owned_candidate(k, v, owned_idx):
            continue
        if v.get("vetoed") or (v.get("status") or "").lower() in ("avoid", "excluded", "vetoed", "paused", "active"):
            continue
        if v.get("hard_reject_reason"):
            continue
        cname = v.get("name") or ""
        cnorm = _norm_name(cname)
        if cnorm in excluded_names:
            continue

        cov_st, cov_entry = _latest_cov(v)
        if cov_st not in ("absent", "incomplete_or_stale"):
            continue                              # complete 或 unknown（含 present=None）嚴禁入選

        rss = v.get("rss") or {}
        if not (rss.get("eps_week") or 0) > 0:
            if not (rss.get("itunes_type") == "serial" and (rss.get("items") or 0) >= 6):
                continue

        v2 = (v.get("score") or {}).get("v2")
        sc = v2.get("total") if isinstance(v2, dict) else v2
        ctx = ctx_db.get(str(k)) or {}
        if CE is not None:
            gray_zone = CE._resolve_gray_zone(v, ctx)
        elif "gray_zone" in v and v.get("gray_zone") is not None:
            gray_zone = str(v.get("gray_zone") or "").strip()
        else:
            gray_zone = str(ctx.get("gray_zone") or "").strip()

        if CE is not None and tp:
            sub_info = CE.classify_candidate_subcat(v, ctx, tp, covered_subcats=covered_subs)
        else:
            sub_info = {
                "subcat": str(ctx.get("inferred_subcat") or v.get("s_tier_subcat") or ""),
                "domain_id": int(ctx.get("inferred_domain_id") or 0),
                "subcat_name": str(ctx.get("inferred_subcat_name") or ""),
                "routines_tier": str(ctx.get("routines_tier") or "secondary"),
                "is_priority_gap": bool(ctx.get("is_priority_gap")),
                "is_saturated": bool(ctx.get("is_saturated")),
                "is_s_tier_archetype": bool(v.get("s_tier_archetype") or ctx.get("is_s_tier_archetype")),
                "matched_archetype": str(ctx.get("matched_archetype") or ""),
                "confidence": str(ctx.get("subcat_confidence") or "unknown"),
            }

        # Exclude hard-excluded taxonomy tiers UNLESS explicitly admitted via Q3 gray_zone
        if sub_info.get("routines_tier") == "excluded" and not gray_zone:
            continue

        subcode = sub_info.get("subcat") or ""
        cov_ratio = cov_entry.get("best_ratio", ctx.get("coverage_ratio"))
        cov_stale = cov_entry.get("stale_days", ctx.get("coverage_stale_days"))

        # Recompute diversity on-the-fly if live subcat classification changed since ctx was cached
        div_score = ctx.get("fleet_diversity_score")
        div_note = ctx.get("diversity_note") or ""
        if CE is not None and ctx and subcode and ctx.get("inferred_subcat") and ctx.get("inferred_subcat") != subcode:
            try:
                _rediv = CE.score_fleet_diversity(
                    ctx.get("topics") or [],
                    {"fleet_topic_counts": {}, "user_topic_counts": {t: 1 for t in (ctx.get("user_affinity_tags") or [])}},
                    subcat_info=sub_info,
                )
                div_score = _rediv["fleet_diversity_score"]
                div_note = _rediv["diversity_note"]
            except Exception:
                pass

        out.append({
            "itunes_id": int(k),
            "name": cname,
            "artist": v.get("artist") or ctx.get("author") or "",
            "genre": v.get("genre") or "",
            "genres": ctx.get("genres") or v.get("genres") or ([v.get("genre")] if v.get("genre") else []),
            "score": sc,
            "perennial": v2.get("perennial") if isinstance(v2, dict) else None,
            "learning": v2.get("learning") if isinstance(v2, dict) else None,
            "heat": v2.get("heat") if isinstance(v2, dict) else None,
            "cadence": rss.get("eps_week"),
            "rss_latest": rss.get("latest") or ctx.get("newest_pub") or "",
            "legal": v.get("publisher_class") or "independent",
            "median_min": rss.get("median_min"),
            "items": rss.get("items") or v.get("track_count") or 0,
            "transcript_tag": rss.get("transcript_tag"),
            "rating": v.get("rating"),
            "rating_count": v.get("rating_count"),
            "chart_rank": (v.get("chart_rank") or {}),
            "seed_source": v.get("seed_source") or "",
            "gray_zone": gray_zone,
            "inferred_subcat": subcode,
            "inferred_domain_id": sub_info.get("domain_id") or 0,
            "inferred_subcat_name": sub_info.get("subcat_name") or "",
            "routines_tier": sub_info.get("routines_tier") or "secondary",
            "is_priority_gap": bool(sub_info.get("is_priority_gap")),
            "is_saturated": bool(sub_info.get("is_saturated")),
            "is_s_tier_archetype": bool(sub_info.get("is_s_tier_archetype")),
            "matched_archetype": sub_info.get("matched_archetype") or "",
            "domain_cooldown": bool(subcode and subcode in cooldown_set),
            "coverage_status": cov_st,
            "coverage_ratio": cov_ratio,
            "coverage_stale_days": cov_stale,
            "coverage_gap": cov_entry.get("gap_summary") or ctx.get("coverage_gap_summary") or "",
            "est_backfill_days": ctx.get("est_backfill_days", v.get("est_backfill_days")),
            "fleet_diversity_score": div_score,
            "diversity_note": div_note,
            "user_affinity_tags": ctx.get("user_affinity_tags") or [],
            "rss_vs_apple_ratio": ctx.get("rss_vs_apple_ratio"),
            "wiki_summary": (ctx.get("wikipedia") or {}).get("extract", "")[:320],
            "reviews_sample": [
                f"★{r.get('rating')} {r.get('title')}: {(r.get('summary') or '')[:100]}"
                for r in (ctx.get("apple_reviews") or [])[:3]
            ],
            "sampled_episodes": [
                f"{e.get('pub') or ''} {e.get('title') or ''} ({e.get('min') or '?'}m)"
                for e in (ctx.get("sampled_episodes") or [])[:5]
            ],
            "desc": (ctx.get("full_description") or v.get("description") or "")[:500],
            "feed_url": v.get("feed_url") or ctx.get("feed_url") or "",
            "_raw_item": v,
            "_has_ctx": bool(ctx),
            "_subcat_conf": sub_info.get("confidence") or "unknown",
        })
    return out, full_pol, gs, tp, cooldown_list


def _apply_on_demand_enrichment(picked, allow_on_demand=False, cooldown_set=None):
    cool = set(cooldown_set or ())
    if allow_on_demand and CE is not None:
        for c in picked:
            if not c.get("_has_ctx") and isinstance(c.get("_raw_item"), dict):
                try:
                    doss = CE.enrich_candidate_on_demand(c["itunes_id"], c["_raw_item"])
                    if isinstance(doss, dict):
                        c["desc"] = (doss.get("full_description") or c["desc"])[:500]
                        c["wiki_summary"] = (doss.get("wikipedia") or {}).get("extract", "")[:320]
                        c["fleet_diversity_score"] = doss.get("fleet_diversity_score")
                        c["diversity_note"] = doss.get("diversity_note") or ""
                        c["user_affinity_tags"] = doss.get("user_affinity_tags") or []
                        c["rss_vs_apple_ratio"] = doss.get("rss_vs_apple_ratio")
                        c["est_backfill_days"] = doss.get("est_backfill_days", c["est_backfill_days"])
                        if doss.get("newest_pub") and not c.get("rss_latest"):
                            c["rss_latest"] = doss.get("newest_pub")
                        old_conf = c.get("_subcat_conf") or "unknown"
                        new_conf = doss.get("subcat_confidence") or "unknown"
                        if doss.get("inferred_subcat") and (
                            not c.get("inferred_subcat")
                            or (old_conf in ("unknown", "genre_fallback") and new_conf in ("keyword_genre", "archetype"))
                        ):
                            c["inferred_subcat"] = doss.get("inferred_subcat")
                            c["inferred_subcat_name"] = doss.get("inferred_subcat_name") or ""
                            c["routines_tier"] = doss.get("routines_tier") or c.get("routines_tier") or "secondary"
                            c["is_priority_gap"] = bool(doss.get("is_priority_gap"))
                            c["is_saturated"] = bool(doss.get("is_saturated"))
                            c["domain_cooldown"] = bool(c["inferred_subcat"] in cool)
                        c["reviews_sample"] = [
                            f"★{r.get('rating')} {r.get('title')}: {(r.get('summary') or '')[:100]}"
                            for r in (doss.get("apple_reviews") or [])[:3]
                        ]
                        c["sampled_episodes"] = [
                            f"{e.get('pub') or ''} {e.get('title') or ''} ({e.get('min') or '?'}m)"
                            for e in (doss.get("sampled_episodes") or [])[:5]
                        ]
                except Exception:
                    pass
    for c in picked:
        c.pop("_raw_item", None)
        c.pop("_has_ctx", None)
        c.pop("_subcat_conf", None)
    return picked


def _longtail_score(c):
    """Heat-agnostic quality score for Track 2 (Gap Longtail): ignores Apple chart heat."""
    peren = float(c.get("perennial") or 0)
    learn = float(c.get("learning") or 0)
    div_sc = float(c.get("fleet_diversity_score") or (7.5 if c.get("is_priority_gap") else 5.0))
    rk_vals = [int(x) for x in (c.get("chart_rank") or {}).values() if isinstance(x, (int, float)) and x > 0]
    best_rk = min(rk_vals) if rk_vals else 99
    non_chart_bonus = 6.0 if (c.get("seed_source") == "search_hints" or best_rk > 15) else 0.0
    gap_bonus = 4.0 if c.get("is_priority_gap") else 0.0
    return round(peren * 2.2 + learn * 1.8 + div_sc * 2.5 + non_chart_bonus + gap_bonus, 2)


def build_stratified_pool(
    pol=None,
    gs=None,
    taste_profile=None,
    *,
    allow_on_demand=False,
    pool_size=None,
    entries_override=None,
    ctx_override=None,
):
    """Build 14-16 finalist 4-track stratified pool (overall / gap_longtail / s_tier_upgrade / chaos_wildcard)."""
    eligible, full_pol, gs, tp, _cooldown_list = _collect_eligible(
        pol=pol,
        gs=gs,
        taste_profile=taste_profile,
        entries_override=entries_override,
        ctx_override=ctx_override,
    )
    if not eligible:
        return []

    pipe = full_pol.get("pipeline") if isinstance(full_pol.get("pipeline"), dict) else full_pol
    fv3 = ((pipe.get("curation") or {}).get("funnel_v3") or {})
    tracks_cfg = fv3.get("tracks") or {}
    q_overall = int(tracks_cfg.get("overall", 5))
    q_gap = int(tracks_cfg.get("gap_longtail", 5))
    q_stier = int(tracks_cfg.get("s_tier_upgrade", 3))
    q_wild = int(tracks_cfg.get("chaos_wildcard", 2))
    target_size = int(pool_size or fv3.get("pool_size") or (q_overall + q_gap + q_stier + q_wild))

    gap_groups = tp.get("priority_gap_groups") or [
        {"id": "history_war", "subcats": ["6-1"]},
        {"id": "longevity_neuro", "subcats": ["5-1", "5-2"]},
        {"id": "hard_science_nature", "subcats": ["4-3", "5-3"]},
        {"id": "macro_capital", "subcats": ["3-1", "3-4"]},
        {"id": "design_nonfiction", "subcats": ["6-4", "9-1"]},
    ]
    subcat_to_group = {}
    for g in gap_groups:
        for sc in (g.get("subcats") or []):
            subcat_to_group[sc] = g.get("id") or sc

    picked = []
    picked_ids = set()
    pool_sub_counts = {}

    def _add(cand, track, reason):
        cid = cand["itunes_id"]
        if cid in picked_ids:
            return False
        picked_ids.add(cid)
        cand["entry_track"] = track
        cand["track_reason"] = reason
        picked.append(cand)
        sc = cand.get("inferred_subcat") or ""
        if sc:
            pool_sub_counts[sc] = pool_sub_counts.get(sc, 0) + 1
        return True

    # Reserve Track 3 first so high-scoring S-tier archetypes get their dedicated fast-track
    # instead of crowding out non-archetype discoveries in Track 1 (display order remains T1->T2->T3->T4).
    t3_pool = [
        c for c in eligible
        if c["itunes_id"] not in picked_ids and c.get("is_s_tier_archetype")
    ]

    def _cov_severity(c):
        if c.get("coverage_status") == "absent":
            return 0.0
        r = c.get("coverage_ratio")
        return float(r) if isinstance(r, (int, float)) else 0.5

    t3_pool.sort(key=lambda c: (
        1 if c.get("domain_cooldown") else 0,
        _cov_severity(c),
        -(c.get("coverage_stale_days") or 0),
        -(c.get("perennial") or 0),
        -(c.get("score") or 0),
    ))
    t3_n = 0
    t3_subs = set()
    # Pass 3a: distinct subcats first among S-tier archetypes; Pass 3b: relax if needed
    for distinct_only in (True, False):
        for c in t3_pool:
            if t3_n >= q_stier:
                break
            sc = c.get("inferred_subcat") or ""
            if distinct_only and sc and sc in t3_subs:
                continue
            cov_txt = c.get("coverage_gap") or c.get("coverage_status") or "缺口"
            if _add(c, "s_tier_upgrade", f"S 級補完軌（黃金原型 {sc or '—'}｜{cov_txt}）"):
                t3_n += 1
                if sc:
                    t3_subs.add(sc)

    # Track 1: Overall strong performers (scoreV2; penalize cooling & low-tier B/C subcats; cap <=2 per subcat)
    t1_sorted = sorted(
        [c for c in eligible if c["itunes_id"] not in picked_ids],
        key=lambda c: -(
            (c.get("score") or 0)
            - (6.0 if c.get("domain_cooldown") else 0.0)
            - (12.0 if c.get("routines_tier") == "low" else 0.0)
        ),
    )
    t1_sub_counts = {}
    t1_n = 0
    for c in t1_sorted:
        if t1_n >= q_overall:
            break
        sc = c.get("inferred_subcat") or ""
        if c.get("domain_cooldown") and sc and pool_sub_counts.get(sc, 0) >= 1:
            continue
        cap = 1 if c.get("domain_cooldown") else 2
        if sc and t1_sub_counts.get(sc, 0) >= cap:
            continue
        reason = f"綜合高分軌（規則分 {c.get('score')}｜子類 {sc or '—'}{'｜冷卻降權' if c.get('domain_cooldown') else ''}）"
        if _add(c, "overall", reason):
            t1_n += 1
            if sc:
                t1_sub_counts[sc] = t1_sub_counts.get(sc, 0) + 1
    # Relax Track 1 cap to <=2 even for cooling only if strictly needed to reach q_overall
    if t1_n < q_overall:
        for c in t1_sorted:
            if t1_n >= q_overall:
                break
            sc = c.get("inferred_subcat") or ""
            if sc and t1_sub_counts.get(sc, 0) >= 2:
                continue
            reason = f"綜合高分軌（規則分 {c.get('score')}｜子類 {sc or '—'}{'｜冷卻降權' if c.get('domain_cooldown') else ''}）"
            if _add(c, "overall", reason):
                t1_n += 1
                if sc:
                    t1_sub_counts[sc] = t1_sub_counts.get(sc, 0) + 1

    # Track 2: Priority 0-show gap & longtail (deliberately ignores Apple chart heat!)
    t2_primary = [
        c for c in eligible
        if c["itunes_id"] not in picked_ids
        and not c.get("domain_cooldown")
        and (c.get("is_priority_gap") or c.get("seed_source") == "search_hints")
    ]
    t2_primary.sort(key=lambda c: -_longtail_score(c))
    t2_sub_counts = {}
    t2_groups_seen = set()
    t2_n = 0
    # Pass 2a: aim for 1 evergreen (perennial >= 6) representative from each of the 5 priority gap groups first
    for c in t2_primary:
        if t2_n >= q_gap:
            break
        if (c.get("perennial") or 0) < 6:
            continue
        sc = c.get("inferred_subcat") or ""
        grp = subcat_to_group.get(sc)
        if not grp or grp in t2_groups_seen:
            continue
        lt = _longtail_score(c)
        if _add(c, "gap_longtail", f"缺口長尾軌（忽略熱度｜長尾分 {lt:.1f}｜優先缺口 {sc}）"):
            t2_n += 1
            t2_groups_seen.add(grp)
            if sc:
                t2_sub_counts[sc] = t2_sub_counts.get(sc, 0) + 1
    # Pass 2b: fill rest of Track 2 from primary pool (max 2 per subcat)
    for c in t2_primary:
        if t2_n >= q_gap:
            break
        sc = c.get("inferred_subcat") or ""
        if sc and t2_sub_counts.get(sc, 0) >= 2:
            continue
        lt = _longtail_score(c)
        if _add(c, "gap_longtail", f"缺口長尾軌（忽略熱度｜長尾分 {lt:.1f}｜子類 {sc or '—'}）"):
            t2_n += 1
            if sc:
                t2_sub_counts[sc] = t2_sub_counts.get(sc, 0) + 1
    # Pass 2c: if primary pool had fewer than q_gap, draw from non-cooling non-saturated core/secondary longtail
    if t2_n < q_gap:
        t2_fallback = [
            c for c in eligible
            if c["itunes_id"] not in picked_ids
            and not c.get("domain_cooldown")
            and not c.get("is_saturated")
            and c.get("routines_tier") != "low"
        ]
        t2_fallback.sort(key=lambda c: -_longtail_score(c))
        for c in t2_fallback:
            if t2_n >= q_gap:
                break
            sc = c.get("inferred_subcat") or ""
            if sc and t2_sub_counts.get(sc, 0) >= 2:
                continue
            lt = _longtail_score(c)
            if _add(c, "gap_longtail", f"缺口長尾軌（忽略熱度｜長尾分 {lt:.1f}｜子類 {sc or '—'}）"):
                t2_n += 1
                if sc:
                    t2_sub_counts[sc] = t2_sub_counts.get(sc, 0) + 1

    # Track 4: Chaos wildcard (high acclaim + cross-domain novelty + non-saturated + gray-zone gems)
    t4_pool = [
        c for c in eligible
        if c["itunes_id"] not in picked_ids and not c.get("is_saturated")
    ]

    def _wildcard_score(c):
        rating = float(c.get("rating") or 0)
        has_5star = any("★5" in str(r) for r in (c.get("reviews_sample") or []))
        acclaim = 5.0 if (rating >= 4.5 or has_5star) else (2.5 if rating >= 4.2 else 0.0)
        sc = c.get("inferred_subcat") or ""
        cnt = pool_sub_counts.get(sc, 0) if sc else 0
        novelty = 6.0 if cnt == 0 else (2.5 if cnt == 1 else -3.0)
        gz_bonus = 4.0 if c.get("gray_zone") else 0.0
        low_pen = -4.0 if (c.get("routines_tier") == "low" and not c.get("gray_zone")) else 0.0
        indie_bonus = 2.0 if c.get("legal") == "independent" else 0.0
        cool_pen = -8.0 if c.get("domain_cooldown") else 0.0
        return acclaim + novelty + gz_bonus + low_pen + indie_bonus + cool_pen + float(c.get("perennial") or 0) * 0.8 + float(c.get("learning") or 0) * 0.6

    t4_pool.sort(key=lambda c: -_wildcard_score(c))
    t4_n = 0
    t4_subs = set()
    # Pass 4a: enforce distinct subcats; Pass 4b: relax only if strictly needed to fill q_wild
    for distinct_only in (True, False):
        for c in t4_pool:
            if t4_n >= q_wild:
                break
            sc = c.get("inferred_subcat") or ""
            if distinct_only and sc and sc in t4_subs:
                continue
            gz = f"｜灰區 {c['gray_zone']}" if c.get("gray_zone") else ""
            rt_str = f"{c['rating']:.1f}" if isinstance(c.get("rating"), (int, float)) else "—"
            if _add(c, "chaos_wildcard", f"混沌野卡軌（口碑 {rt_str}｜跨界子類 {sc or '—'}{gz}）"):
                t4_n += 1
                if sc:
                    t4_subs.add(sc)

    # Backfill if any track had fewer candidates than its quota (keep total up to target_size)
    if len(picked) < target_size:
        rem = [c for c in eligible if c["itunes_id"] not in picked_ids]
        rem.sort(key=lambda c: (
            1 if c.get("domain_cooldown") else 0,
            1 if c.get("is_saturated") else 0,
            1 if c.get("routines_tier") == "low" else 0,
            pool_sub_counts.get(c.get("inferred_subcat") or "", 0),
            -_longtail_score(c),
        ))
        for c in rem:
            if len(picked) >= target_size:
                break
            sc = c.get("inferred_subcat") or ""
            if c.get("domain_cooldown") and sc and pool_sub_counts.get(sc, 0) >= 2:
                continue
            track = "gap_longtail" if (c.get("is_priority_gap") and not c.get("domain_cooldown")) else "overall"
            _add(c, track, f"遞補入圍（子類 {sc or '—'}｜規則分 {c.get('score')}）")

    # Canonical display ordering: Track 1 (overall) -> Track 2 (gap_longtail) -> Track 3 (s_tier_upgrade) -> Track 4 (chaos_wildcard)
    track_order = {"overall": 0, "gap_longtail": 1, "s_tier_upgrade": 2, "chaos_wildcard": 3}
    picked.sort(key=lambda c: track_order.get(c.get("entry_track") or "overall", 9))

    return _apply_on_demand_enrichment(picked[:target_size], allow_on_demand=allow_on_demand, cooldown_set=_cooldown_list)


def eligible_top(n=8, pol=None, gs=None, allow_on_demand=False, stratified=False):
    """候選 DB → 合格開坑候選（stratified=True 啟用四軌分層池；False 維持向後相容 Top-N）。"""
    if stratified:
        return build_stratified_pool(pol=pol, gs=gs, allow_on_demand=allow_on_demand, pool_size=n)
    out, _full_pol, _gs, _tp, _cl = _collect_eligible(pol=pol, gs=gs)
    out.sort(key=lambda x: -(x["score"] or 0))
    return _apply_on_demand_enrichment(out[:n], allow_on_demand=allow_on_demand)


# —— 動態模型選擇（統一委託 lib/gemini_selector.py：「免費層可用，可用的當中最強的那個」）——
BASE = GS.BASE
LLM_BUDGET_MONTHLY = 250         # 預設生產月額度上限（優先讀 policies.json#pipeline.llm_budget_monthly）
LLM_MODEL_TTL_DAYS = 7
_ALCACHE: dict = {}


def _llm_budget_monthly(pol=None):
    """Read monthly LLM budget from policies#pipeline.llm_budget_monthly (fallback LLM_BUDGET_MONTHLY=250)."""
    if isinstance(pol, dict):
        pipe = pol.get("pipeline") if isinstance(pol.get("pipeline"), dict) else pol
        if isinstance(pipe, dict) and pipe.get("llm_budget_monthly") is not None:
            try:
                return max(1, int(pipe["llm_budget_monthly"]))
            except Exception:
                pass
    try:
        disk_pol = _rj(POL, {}) or {}
        val = (disk_pol.get("pipeline") or {}).get("llm_budget_monthly")
        if val is not None:
            return max(1, int(val))
    except Exception:
        pass
    return int(LLM_BUDGET_MONTHLY)


def _allowlist():
    if _ALCACHE:
        return _ALCACHE
    try:
        with open(POL, encoding="utf-8") as f:
            al = json.load(f)["pipeline"]["gate"]["llm_allowlist"]
        out = {
            "excl": re.compile(al["exclude_regex"], re.I),
            "subs": tuple(str(s).lower() for s in al.get("exclude_substrings", [])),
        }
    except Exception:
        out = {"excl": GS.DEFAULT_EXCLUDE_RE, "subs": GS.DEFAULT_EXCLUDE_SUBS}
    _ALCACHE.update(out)
    return out


FLEET_CONTEXT = (
    "既有艦隊語義：TFF＝跨領域深度長訪談（商業／效能／健康）；"
    "HTF＝英倫失敗美學與心理韌性訪談；On Being＝哲學與靈性慢訪談長青原型；"
    "Bulwark＝已停更時事坑（嚴禁再開高頻黨派政論／日更頭條）。"
    "9 大類×39 子類策展品味 DNA：核心高親和領域為長青人文歷史與非虛構敘事（6-1/6-2/6-4/9-1）、"
    "高信噪比總經與資本配置（3-1/3-4）、實證長壽抗老與神經營養科學（5-1/5-2）、"
    "硬核科學與自然生態（4-3/5-3）與全英心流／高階檢定口語（1-1/1-2）。"
    "艦隊優先 0 檔缺口：歷史戰爭史（6-1）、長壽生醫與神經營養（5-1/5-2）、硬核科學自然（4-3/5-3）、"
    "總經資本配置（3-1/3-4）、設計建築文學與非虛構敘事（6-4/9-1）；"
    "8-1 一般名人長訪談已高度飽和（三檔重疊），新開坑須具高度題材區隔。"
    "平台現實：雙帳獨立 5 併發槽位，每帳日吞吐 ~600 分段；開放公開無付費牆 MP3 大廠 RSS。"
)


def _build_fleet_context(taste_profile=None, cooldown_subcats=None, *, pol=None, gs=None):
    """Build dynamic curation constitution injected into N1/N2/N3/N4 prompts."""
    tp = taste_profile if isinstance(taste_profile, dict) else load_taste_profile()
    parts = [FLEET_CONTEXT]
    # Dynamically list all active fleet shows & remaining priority 0-show gaps so LLM never treats newly onboarded shows as gaps
    full_pol = pol if isinstance(pol, dict) else (_rj(POL, {}) or {})
    pipe = full_pol.get("pipeline") if isinstance(full_pol.get("pipeline"), dict) else full_pol
    gs_obj = gs if isinstance(gs, dict) else {}
    fleet_sub_map = (tp.get("active_fleet_subcats") or {}) if isinstance(tp, dict) else {}
    appr_sub_by_slug = {
        str(a.get("slug") or "").lower(): str(a.get("target_subcat") or "")
        for a in (gs_obj.get("approvals") or [])
        if isinstance(a, dict) and not a.get("refunded") and a.get("slug")
    }
    active_labels = []
    for p in (pipe.get("pits") or []):
        if not isinstance(p, dict) or p.get("status") == "paused" or p.get("mode") == "paused":
            continue
        fam = str(p.get("family") or "").strip()
        nm = str(p.get("search") or p.get("prefix") or fam).strip()
        subs = list(fleet_sub_map.get(fam) or [])
        if not subs and appr_sub_by_slug.get(fam.lower()):
            subs = [appr_sub_by_slug[fam.lower()]]
        active_labels.append(f"{nm}({'/'.join(subs)})" if subs else nm)
    if active_labels:
        parts.append("【當前現役艦隊（嚴禁重複開坑）】" + "、".join(active_labels))
    if CE is not None and isinstance(tp, dict) and tp.get("priority_gap_subcats"):
        cov_subs = CE.covered_fleet_subcats(tp, pol=full_pol, gs=gs_obj)
        rem_gaps = [sc for sc in (tp.get("priority_gap_subcats") or []) if sc not in cov_subs]
        if rem_gaps:
            parts.append("【尚未覆蓋的 0 檔優先缺口】" + ", ".join(rem_gaps))
    manifesto = tp.get("taste_manifesto") if isinstance(tp, dict) else None
    if isinstance(manifesto, dict):
        if manifesto.get("order_vs_chaos"):
            parts.append("【秩序與混沌策展哲學】" + str(manifesto["order_vs_chaos"]))
        gz_rules = manifesto.get("gray_zone_rules") or []
        if gz_rules:
            parts.append("【三處品味灰色地帶準則】" + "；".join(str(x) for x in gz_rules))
    archetypes = tp.get("s_tier_rss_archetypes") if isinstance(tp, dict) else None
    if isinstance(archetypes, list) and archetypes:
        sample = []
        seen_sub = set()
        for a in archetypes:
            if not isinstance(a, dict) or not a.get("name"):
                continue
            sc = a.get("subcat") or ""
            if sc not in seen_sub or len(sample) < 18:
                seen_sub.add(sc)
                sample.append(f"{a['name']}({sc})")
            if len(sample) >= 20:
                break
        parts.append("【S 級黃金原型對照】" + "、".join(sample))
    anti = tp.get("c_tier_anti_patterns") if isinstance(tp, dict) else None
    if isinstance(anti, list) and anti:
        parts.append(
            "【C 級反例特徵（高度警惕）】"
            + "；".join(f"{x.get('label')}：{x.get('guidance')}" for x in anti if isinstance(x, dict))
        )
    if cooldown_subcats:
        parts.append(
            "【軟性領域冷卻中（近 2 輪剛開坑子類）】"
            + ", ".join(cooldown_subcats)
            + " — 預設降權輪動以補齊其餘 0 檔缺口；僅遇極端罕見神作時允許 N4 填寫 cooldown_override_reason 破例覆蓋。"
        )
    return "\n".join(parts)

PROBE_SCHEMA = {"type": "OBJECT", "properties": {
    "ok": {"type": "BOOLEAN"}, "model": {"type": "STRING"}}}


def _vetoes_context(gs):
    vetoes = (gs or {}).get("vetoes") or []
    if not vetoes:
        return ""
    lines = [
        f"- {v.get('title') or v.get('slug')} ({', '.join(v.get('genres') or [])}): {v.get('reason') or ''}"
        for v in vetoes[-12:]
    ]
    return "\n【歷史事後否決記憶（避免重蹈以下不合胃口類型）】\n" + "\n".join(lines)


DEFAULT_THINKING_POLICY = {
    "probe": "low",
    "N1_screen": "medium",
    "N2_deep": "high",
    "N3_redteam": "high",
    "N4_taste": "high",
    "decision": "high",
    "decision_repair": "medium",
}


def _thinking_policy():
    pol = _rj(POL, {}) or {}
    cfg = (((pol.get("pipeline") or {}).get("gate") or {}).get("thinking_policy") or {})
    merged = dict(DEFAULT_THINKING_POLICY)
    if isinstance(cfg, dict):
        for k, v in cfg.items():
            if isinstance(v, str) and v.strip().lower() in ("minimal", "low", "medium", "high"):
                merged[k] = v.strip().lower()
    return merged


def _rank_models(models):
    al = _allowlist()
    prior_scores, deprecated = GS.load_prior()
    prior_meta = GS.load_prior_meta()
    return GS.rank_candidates(
        models,
        prior_scores=prior_scores,
        deprecated=deprecated,
        prior_meta=prior_meta,
        exclude_re=al["excl"],
        exclude_subs=al["subs"],
    )


def _probe_ok(key, model):
    prompt = '回覆 JSON：{"ok": true, "model": "你的型號"}'
    ok, res = _llm_call(key, model, prompt, probe=True, node="model_probe",
                        schema=PROBE_SCHEMA)
    if ok:
        try:
            j = json.loads(_strip_fences(res))
        except Exception:
            return False, "exc:badjson"
        if not isinstance(j, dict) or j.get("ok") is not True:
            return False, "ok:false"
        return True, ""
    return False, res


def _is_transient_err(err):
    """Detect HTTP 429/5xx and requests ReadTimeout/ConnectionError strings (e.g. exc:HTTPSConnectionPool...)."""
    e = (err or "").lower()
    return (
        e.startswith(("http429", "http5", "exc:read", "exc:connect", "exc:httpsconnectionpool", "exc:timeout"))
        or "timed out" in e
        or "connection" in e
    )


def _selection_timestamp():
    """Return POSIX timestamp of steward/state/selection.json when fresh, else 0.0."""
    try:
        sel = GS.load_selection(max_age_days=LLM_MODEL_TTL_DAYS)
        if isinstance(sel, dict) and sel.get("at"):
            import datetime as _dt
            return _dt.datetime.fromisoformat(str(sel["at"]).replace("Z", "+00:00")).timestamp()
    except Exception:
        pass
    return 0.0


def _llm_model(key, gs, *, skip=None, force_live=False):
    skip_set = set(skip or ())
    c = gs.get("llm_model")
    at = gs.get("llm_model_at") or 0
    fresh = (time.time() - at) < LLM_MODEL_TTL_DAYS * 86400
    if c and fresh and not force_live and c not in skip_set:
        # Always prefer fresh selection_chain()[0] over a downgraded/deprecated/unavailable cached model,
        # while preserving explicit fresher non-chain caches (e.g. unit test mocks).
        prefer_recheck = False
        try:
            sel = GS.load_selection(max_age_days=LLM_MODEL_TTL_DAYS) or {}
            sel_ts = _selection_timestamp()
            sel_chain = [m for m in GS.selection_chain(max_age_days=LLM_MODEL_TTL_DAYS) if m not in skip_set]
            sel_unavail = set(sel.get("unavailable") or [])
            sel_paid_only = set(sel.get("paid_only_skipped") or [])
            _, prior_dep = GS.load_prior()
            if c in sel_unavail or c in sel_paid_only or c in prior_dep or str(c).lower() in prior_dep:
                prefer_recheck = True
            elif sel_chain:
                if c in sel_chain and c != sel_chain[0]:
                    prefer_recheck = True
                elif sel_ts > float(at) and c != sel_chain[0]:
                    prefer_recheck = True
        except Exception:
            pass
        if not prefer_recheck:
            return c
    try:
        r = requests.get(
            f"{BASE}/models?pageSize=200",
            headers={"x-goog-api-key": key, "Accept": "application/json"},
            timeout=30,
        )
        if r.status_code != 200:
            log(f"llm listing http{r.status_code}")
            return None
        models = r.json().get("models") or []
        ranked = _rank_models(models)
        ranked_set = set(ranked)
        log(f"llm discovery: {len(ranked)} candidates: {ranked[:6]}")
        if not ranked:
            return None

        if not force_live:
            chain = [m for m in GS.selection_chain(max_age_days=LLM_MODEL_TTL_DAYS)
                     if m in ranked_set and m not in skip_set]
            if chain:
                picked = chain[0]
                if not skip_set:
                    gs["llm_model"], gs["llm_model_at"] = picked, time.time()
                log(f"llm model selected from selection.json: {picked}")
                return picked

        for cand in ranked:
            if cand in skip_set:
                continue
            ok, err = _probe_ok(key, cand)
            if ok:
                if not skip_set:
                    gs["llm_model"], gs["llm_model_at"] = cand, time.time()
                log(f"llm model selected (live probe): {cand}")
                return cand
            log(f"  probe skip {cand}: {err[:60]}")
        log("llm probe exhausted (no free-tier available model)")
        return None
    except Exception as ex:
        log(f"llm discovery err: {str(ex)[:90]}")
        return None


def _llm_budget_ok(gs, demo=False, pol=None):
    ym = time.strftime("%Y-%m")
    bucket_key = "demo_llm_calls" if demo else "llm_calls"
    budget_lim = int(gs.get("_llm_budget_monthly") or _llm_budget_monthly(pol))
    b = gs.get(bucket_key) or {}
    if b.get("ym") != ym:
        b = {"ym": ym, "n": 0}
    if not demo and b["n"] >= budget_lim:
        log(f"llm budget exhausted this month ({b['n']}/{budget_lim})")
        return False, b
    return True, b


SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "recommend": {"type": "INTEGER"},
        "confidence": {"type": "STRING", "enum": ["high", "med", "low"]},
        "reasons": {"type": "STRING"},
        "risks": {"type": "STRING"},
        "done_when": {"type": "STRING"},
        "evidence": {"type": "STRING"},
        "short_name": {"type": "STRING"},
        "slug": {"type": "STRING"},
        "ch_desc": {"type": "STRING"},
    },
    "required": ["recommend", "reasons", "risks", "done_when"],
}

NET_SCHEMAS = {
    "N1_screen": {
        "type": "OBJECT",
        "properties": {
            "shortlist": {"type": "ARRAY", "items": {"type": "INTEGER"}},
            "note": {"type": "STRING"},
            "track_balance_note": {"type": "STRING"},
        },
        "required": ["shortlist"],
    },
    "N2_deep": {
        "type": "OBJECT",
        "properties": {
            "ranked": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "itunes_id": {"type": "INTEGER"},
                        "intellectual_density": {"type": "INTEGER"},
                        "five_year_evergreen": {"type": "INTEGER"},
                        "craft_and_voice": {"type": "INTEGER"},
                        "complementarity_or_spark": {"type": "INTEGER"},
                        "taste_score_100": {"type": "INTEGER"},
                        "score_100": {"type": "INTEGER"},
                        "archetype_comparison": {"type": "STRING"},
                        "learn": {"type": "STRING"},
                        "perennial_arg": {"type": "STRING"},
                        "diversity_arg": {"type": "STRING"},
                        "risk": {"type": "STRING"},
                    },
                    "required": [
                        "itunes_id",
                        "intellectual_density",
                        "five_year_evergreen",
                        "craft_and_voice",
                        "complementarity_or_spark",
                        "taste_score_100",
                        "archetype_comparison",
                    ],
                },
            },
            "note": {"type": "STRING"},
        },
        "required": ["ranked"],
    },
    "N3_redteam": {
        "type": "OBJECT",
        "properties": {
            "veto": {"type": "BOOLEAN"},
            "fatal_risks": {"type": "STRING"},
            "hardening": {"type": "STRING"},
        },
        "required": ["veto"],
    },
    "N4_taste": {
        "type": "OBJECT",
        "properties": {
            "final_pick": {"type": "INTEGER"},
            "selected_track": {"type": "STRING"},
            "target_subcat": {"type": "STRING"},
            "why_not_top_numeric": {"type": "STRING"},
            "cooldown_override_reason": {"type": "STRING"},
            "five_year_case": {"type": "STRING"},
            "taste_note": {"type": "STRING"},
            "short_name": {"type": "STRING"},
            "slug": {"type": "STRING"},
            "ch_desc": {"type": "STRING"},
        },
        "required": [
            "final_pick",
            "selected_track",
            "target_subcat",
            "why_not_top_numeric",
            "five_year_case",
            "short_name",
            "slug",
            "ch_desc",
        ],
    },
    "decision": SCHEMA,
}


def _llm_call(key, model, prompt, probe=False, node="llm", schema=None):
    t0 = time.time()
    _LAST_THINKING[0] = ""
    ok, res = _llm_call_raw(key, model, prompt, probe, schema, node=node)
    _trace_node(node, model, ok, "" if ok else res,
                int((time.time() - t0) * 1000), len(prompt), res if ok else "",
                prompt=prompt, model_version=(_LAST_MV[0] if ok else ""),
                thinking_level=_LAST_THINKING[0])
    return ok, res


def _llm_call_raw(key, model, prompt, probe=False, schema=None, node="llm"):
    prior_meta = GS.load_prior_meta()
    tp = _thinking_policy()
    target_level = tp.get("probe" if probe else node, tp.get("decision", "high"))
    is_gemma = str(model).lower().startswith("gemma")
    omit_temp = GS.should_omit_temperature(model, prior_meta=prior_meta)
    tcfg = None if is_gemma else GS.resolve_thinking_config(model, target_level, prior_meta=prior_meta)

    if is_gemma:
        cfg = {"temperature": 0.0 if probe else 0.4, "maxOutputTokens": 2048 if probe else 4096}
    else:
        if probe:
            max_out = 2048
        elif node in ("N1_screen", "N3_redteam", "decision_repair"):
            max_out = 8192
        else:
            max_out = 16384
        cfg = {
            "maxOutputTokens": max_out,
            "response_mime_type": "application/json",
            "response_schema": schema or (PROBE_SCHEMA if probe else SCHEMA),
        }
        if not omit_temp:
            cfg["temperature"] = 0.0 if probe else 0.4
        if tcfg:
            cfg["thinkingConfig"] = dict(tcfg)

    url = f"{BASE}/models/{model}:generateContent"
    headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
    req_timeout = 30 if probe else 120

    # Build HTTP 400 thinking step-down / omission fallback sequence ONLY when thinkingConfig is active
    cfg_attempts = [cfg]
    if "thinkingConfig" in cfg:
        cur_lvl = str(cfg["thinkingConfig"].get("thinkingLevel") or "").upper()
        if cur_lvl in ("HIGH", "MEDIUM"):
            low_cfg = dict(cfg)
            low_cfg["thinkingConfig"] = {"thinkingLevel": "LOW"}
            cfg_attempts.append(low_cfg)
        no_think_cfg = {k: v for k, v in cfg.items() if k != "thinkingConfig"}
        cfg_attempts.append(no_think_cfg)

    try:
        r = None
        used_cfg = cfg
        for idx, cur_cfg in enumerate(cfg_attempts):
            used_cfg = cur_cfg
            _LAST_THINKING[0] = str((cur_cfg.get("thinkingConfig") or {}).get("thinkingLevel") or "")
            r = requests.post(
                url,
                headers=headers,
                json={"contents": [{"parts": [{"text": prompt}]}],
                      "generationConfig": cur_cfg},
                timeout=req_timeout,
            )
            if r.status_code == 400 and idx + 1 < len(cfg_attempts):
                low_err = (r.text or "").lower()
                if "api key not valid" in low_err or "models/" in low_err:
                    break
                continue
            break
        if r.status_code == 429 or r.status_code >= 500:
            return False, f"http{r.status_code}"
        if r.status_code != 200:
            try:
                msg = str(r.json().get("error", {}).get("message", ""))[:80]
            except Exception:
                msg = (r.text or "")[:80]
            return False, f"http{r.status_code}:{msg}"
        try:
            j = r.json()
        except Exception:
            return False, "exc:non-json body"
        cand = (j.get("candidates") or [{}])[0]
        parts = (cand.get("content") or {}).get("parts") or []
        if cand.get("finishReason") in ("SAFETY", "RECITATION", "PROHIBITED_CONTENT",
                                        "BLOCKLIST", "SPII") or not parts:
            return False, f"blocked:{cand.get('finishReason')}"
        _LAST_MV[0] = j.get("modelVersion") or ""
        _LAST_THINKING[0] = str((used_cfg.get("thinkingConfig") or {}).get("thinkingLevel") or "")
        non_thought = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
        if not non_thought:
            return False, "empty_answer_only_thought"
        return True, non_thought
    except Exception as ex:
        return False, f"exc:{str(ex)[:80]}"


def _strip_fences(t):
    t = (t or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
        t = re.sub(r"\s*```$", "", t)
    return t


TRACE = []
_LAST_MV = [""]
_LAST_THINKING = [""]


def _trace_node(node, model, ok, err, latency_ms, prompt_chars, output, prompt="", model_version="", thinking_level=""):
    TRACE.append({"node": node, "model": model, "ok": ok,
                  "err": (err or "")[:80], "latency_ms": latency_ms,
                  "prompt_chars": prompt_chars,
                  "prompt": (prompt or "")[:3000],
                  "model_version": (model_version or "")[:60],
                  "thinking_level": (thinking_level or "")[:16],
                  "output": (output or "")[:4000],
                  "at": time.strftime("%H:%M:%S")})


def llm_decide(pits, steady, cands, pol, gs=None, *, demo=False):
    """單節點降級決策器（維持與既有紅隊測試 100% 相容）。"""
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key or not cands:
        return None
    gs = gs if gs is not None else {}
    ok_b, calls = _llm_budget_ok(gs, demo=demo, pol=pol)
    if not ok_b:
        return None
    model = os.environ.get("GEMINI_MODEL") or _llm_model(key, gs)
    if not model:
        return None
    prompt = (
        "你是播客策展管線的開坑審核官。政策硬門已由代碼驗證——你只在合格候選中挑選或建議觀望。"
        "\n【策展核心＝雋永的亮點】推薦前必須回答：『5 年後這檔還值得聽嗎？』"
        "\n- perennial 維度（0-15）是核心證據；綜合考量艦隊題材多樣性、背景上下文、聽眾口碑與回填天數。"
        "\n- 排除純娛樂虛構與強時效新聞政治評論；接受公開無付費牆 RSS 大廠。\n"
        + FLEET_CONTEXT + _vetoes_context(gs) + "\n"
        f"現有坑位：{json.dumps(pits, ensure_ascii=False)}\n"
        f"steady 判定：{json.dumps(steady, ensure_ascii=False)}\n"
        f"合格候選 Top{len(cands)}：{json.dumps(cands, ensure_ascii=False)}\n"
        '僅輸出 JSON：{"recommend": <itunes_id 或 0>, "confidence": "high|med|low", '
        '"reasons": "...", "risks": "...", "done_when": "...", "evidence": "...", '
        '"short_name": "...", "slug": "...", "ch_desc": "..."}'
    )
    bucket_key = "demo_llm_calls" if demo else "llm_calls"
    txt = None
    transient = 0
    failed_models = set()
    for attempt in range(6):
        ok, res = _llm_call(key, model, prompt, node="decision")
        if ok:
            calls["n"] = int(calls.get("n") or 0) + 1
            gs[bucket_key] = calls
            txt = res
            break
        log(f"llm call attempt{attempt} [{model}]: {res[:90]}")
        if res.startswith(("http429", "http503")) or _is_transient_err(res):
            calls["retries"] = int(calls.get("retries") or 0) + 1
            gs[bucket_key] = calls
        if res.startswith("http404") or res.startswith("http400:models/"):
            failed_models.add(model)
            gs.pop("llm_model", None)
            model = _llm_model(key, gs, skip=failed_models, force_live=True)
            if not model:
                return None
            continue
        if "API key not valid" in res:
            gs["llm_key_dead"] = time.time()
            return None
        if _is_transient_err(res):
            if res.startswith("http429"):
                # Fast-skip HTTP 429 quota error immediately without sleep or sticky downgrade
                failed_models.add(model)
                model = _llm_model(key, gs, skip=failed_models, force_live=True)
                if not model:
                    return None
                transient = 0
                continue
            transient += 1
            time.sleep(5)
            if transient >= 2:
                failed_models.add(model)
                model = _llm_model(key, gs, skip=failed_models, force_live=True)
                if not model:
                    return None
                transient = 0
            continue
        break
    if not txt:
        return None
    d = None
    for round_ in range(2):
        try:
            d = json.loads(_strip_fences(txt))
            int(d.get("recommend") or 0)
            break
        except Exception:
            if round_ == 0:
                ok, res = _llm_call(key, model, prompt + (
                    f"\n你的上一個輸出不是合法 JSON（錯誤：{txt[:60]}）。"
                    "重新輸出，僅 JSON，無其他文字。"), node="decision_repair")
                if not ok:
                    return None
                txt = res
            else:
                return None
    if not isinstance(d, dict):
        return None
    try:
        rid = int(d.get("recommend") or 0)
    except Exception:
        return None
    valid = any(c["itunes_id"] == rid for c in cands) if rid else True
    picked = next((c for c in cands if c["itunes_id"] == rid), None)
    return {
        "recommend": rid,
        "confidence": (d.get("confidence") or "")[:10],
        "reasons": (d.get("reasons") or "")[:400],
        "risks": (d.get("risks") or "")[:300],
        "done_when": (d.get("done_when") or "")[:300],
        "evidence": (d.get("evidence") or "")[:200],
        "short_name": _clean_short_name(d.get("short_name"), picked["name"] if picked else ""),
        "slug": _safe_slug(d.get("slug"), picked["name"] if picked else ""),
        "ch_desc": _clean_desc(d.get("ch_desc"), picked["name"] if picked else ""),
        "valid": valid,
        "model": model,
    }


NET_BUDGET_PER_RUN = 40


def _net_model_chain(primary, skip=None):
    skip_set = set(skip or ())
    chain = [primary] if primary else []
    try:
        for m in GS.selection_chain(max_age_days=LLM_MODEL_TTL_DAYS):
            if m and m not in chain and m not in skip_set:
                chain.append(m)
    except Exception:
        pass
    return chain


def _net_call(key, model, prompt, node, gs, *, demo=False):
    if (gs.get("net_calls") or 0) >= NET_BUDGET_PER_RUN:
        log(f"net {node}: budget cap")
        return None
    gs["net_calls"] = (gs.get("net_calls") or 0) + 1
    schema = NET_SCHEMAS.get(node, SCHEMA)
    bucket_key = "demo_llm_calls" if demo else "llm_calls"
    # Within a single run, prefer the currently active healthy model if an earlier node already fell back,
    # and skip models that already failed out in earlier nodes — NEVER persist fallback downgrades into gs["llm_model"].
    active_primary = gs.get("_net_active_model") or model
    failed_in_run = gs.setdefault("_net_failed_models", [])
    models = _net_model_chain(active_primary, skip=failed_in_run)
    txt = None
    ok = False
    used_model = active_primary
    errs = gs.setdefault("_net_errors", [])
    for m_idx, cur_model in enumerate(models):
        # Attempt 1 immediately; on 429 fast-skip immediately to next model in chain;
        # on 503/5xx/timeout briefly retry once then fall back down the chain.
        for attempt in range(2):
            if attempt > 0:
                time.sleep(5)
            ym = time.strftime("%Y-%m")
            budget_lim = int(gs.get("_llm_budget_monthly") or _llm_budget_monthly())
            b = gs.get(bucket_key) or {}
            if b.get("ym") != ym:
                b = {"ym": ym, "n": 0}
            if not demo and b["n"] >= budget_lim:
                log(f"net {node}: monthly llm budget exhausted ({b['n']}/{budget_lim})")
                gs["_net_exhausted_reason"] = f"monthly_llm_budget_exhausted:{b['n']}/{budget_lim}"
                return None
            ok, txt = _llm_call(key, cur_model, prompt, node=node, schema=schema)
            if ok:
                b["n"] = int(b.get("n") or 0) + 1
                gs[bucket_key] = b
                used_model = cur_model
                break
            err_s = str(txt or "")
            if err_s.startswith(("http429", "http503")) or _is_transient_err(err_s):
                b["retries"] = int(b.get("retries") or 0) + 1
                gs[bucket_key] = b
            if "API key not valid" in err_s:
                gs["llm_key_dead"] = time.time()
                return None
            if err_s.startswith("http429"):
                # Fast-skip quota errors immediately without sleeping or retrying the same model
                break
            if not _is_transient_err(err_s):
                break
        if ok:
            if cur_model != active_primary:
                gs["_net_active_model"] = cur_model
            break
        err_s = str(txt or "")
        errs.append(f"{cur_model}:{err_s[:36]}")
        if cur_model not in failed_in_run:
            failed_in_run.append(cur_model)
        can_fallback = (
            m_idx + 1 < len(models)
            and err_s
            and (
                _is_transient_err(err_s)
                or err_s.startswith(("http400", "http403", "http404", "empty_answer_only_thought"))
            )
        )
        if can_fallback:
            log(f"net {node}: {cur_model} failed ({err_s[:40]}) → fallback {models[m_idx + 1]}")
            continue
        break
    if not ok:
        gs["_net_exhausted_reason"] = "; ".join(errs[-5:])
        return None
    gs["_net_last_model"] = used_model
    try:
        d = json.loads(_strip_fences(txt))
    except Exception:
        return None
    return d if isinstance(d, dict) else None


def _clamp_int(val, lo, hi, default=0):
    try:
        return max(lo, min(hi, int(round(float(val)))))
    except Exception:
        return default


def node_screen(key, model, cands, gs, *, demo=False, fleet_ctx=None):
    ctx_str = fleet_ctx or _build_fleet_context(cooldown_subcats=active_cooldown_subcats(gs))
    rows = [{
        "id": c["itunes_id"], "name": c["name"],
        "track": c.get("entry_track") or "overall",
        "track_reason": c.get("track_reason") or "",
        "subcat": c.get("inferred_subcat") or "",
        "subcat_name": c.get("inferred_subcat_name") or "",
        "priority_gap": bool(c.get("is_priority_gap")),
        "s_tier": bool(c.get("is_s_tier_archetype")),
        "gray_zone": c.get("gray_zone") or "",
        "cooldown": bool(c.get("domain_cooldown")),
        "v2": c["score"],
        "perennial": c.get("perennial"), "learning": c.get("learning"),
        "genres": c.get("genres") or ([c.get("genre")] if c.get("genre") else []),
        "legal": c.get("legal"), "ep_wk": c.get("cadence"), "rss_latest": c.get("rss_latest") or "",
        "min": c.get("median_min"), "items": c.get("items"),
        "est_days": c.get("est_backfill_days"),
        "cov": c.get("coverage_status"), "cov_gap": c.get("coverage_gap"),
        "div_score": c.get("fleet_diversity_score"), "div": c.get("diversity_note"),
        "desc": (c.get("desc") or "")[:200],
    } for c in cands]
    prompt = (
        "你是播客海選漏斗 v3 的跨軌初篩節點。策展核心＝雋永的亮點（5 年後仍值得聽）＋秩序與混沌平衡。\n"
        "本次入圍池來自 4 條分層軌道（overall 綜合高分 / gap_longtail 缺口長尾 / s_tier_upgrade S 級殘缺補完 / chaos_wildcard 混沌野卡）。\n"
        "任務：從四軌池中挑出值得深評的 **4–6 檔**（禁止只按 v2 規則分照抄前幾名！須刻意跨軌兼顧零覆蓋缺口、S 級殘缺與具驚喜感的野卡，"
        "並簡述如何對待冷卻中子類與野卡候選）。\n"
        + ctx_str + _vetoes_context(gs)
        + "\n四軌入圍候選：" + json.dumps(rows, ensure_ascii=False)
        + '\n僅輸出 JSON：{"shortlist": [id...], "note": "一句話初篩邏輯", "track_balance_note": "跨軌保留／淘汰與野卡處理說明"}'
    )
    d = _net_call(key, model, prompt, "N1_screen", gs, demo=demo)
    if not d:
        return None
    ids = []
    valid_ids = {c["itunes_id"] for c in cands}
    for i in (d.get("shortlist") or []):
        if str(i).isdigit():
            val = int(i)
            if val in valid_ids and val not in ids:
                ids.append(val)
    return {
        "ids": ids,
        "note": (d.get("note") or "")[:240],
        "track_balance_note": (d.get("track_balance_note") or "")[:240],
    }


def node_deep(key, model, short, gs, *, demo=False, fleet_ctx=None):
    ctx_str = fleet_ctx or _build_fleet_context(cooldown_subcats=active_cooldown_subcats(gs))
    rows = [{
        "id": c["itunes_id"], "name": c["name"], "artist": c.get("artist"),
        "track": c.get("entry_track") or "overall",
        "subcat": c.get("inferred_subcat") or "",
        "subcat_name": c.get("inferred_subcat_name") or "",
        "priority_gap": bool(c.get("is_priority_gap")),
        "s_tier": bool(c.get("is_s_tier_archetype")),
        "gray_zone": c.get("gray_zone") or "",
        "cooldown": bool(c.get("domain_cooldown")),
        "v2": c["score"], "perennial": c.get("perennial"), "learning": c.get("learning"),
        "genres": c.get("genres"), "legal": c.get("legal"),
        "ep_wk": c.get("cadence"), "rss_latest": c.get("rss_latest") or "", "min": c.get("median_min"),
        "items": c.get("items"), "est_days": c.get("est_backfill_days"),
        "transcript": c.get("transcript_tag"),
        "cov": c.get("coverage_status"), "cov_gap": c.get("coverage_gap"),
        "div_score": c.get("fleet_diversity_score"), "div": c.get("diversity_note"),
        "affinity": c.get("user_affinity_tags"),
        "desc": (c.get("desc") or "")[:380],
        "wiki": (c.get("wiki_summary") or "")[:260],
        "reviews": c.get("reviews_sample") or [],
        "episodes": c.get("sampled_episodes") or [],
    } for c in short]
    prompt = (
        "你是兩段混合制裁決的深評節點（N2_deep）。請結合完整簡介、百科、聽眾口碑、抽樣集數、"
        "平台缺口與回填天數，依品味憲章為每檔打出 **4 維主觀品味量表**（每維 0–25 分，總計 0–100）：\n"
        "注意：cov_gap 中的「覆蓋率不足／停更落後」是指【目標平台既有第三方鏡像】的缺口（缺口越大代表越值得我們接手補完）；"
        "原節目是否持續更新請以官方 RSS 欄位 `rss_latest` 與 `ep_wk` 為準，切勿將平台鏡像落後誤判為原節目停更！\n"
        "1. intellectual_density (0-25)：思想密度、第一性原理深度與真實認知增量\n"
        "2. five_year_evergreen (0-25)：5 年後重聽依然成立且雋永的抗衰減力\n"
        "3. craft_and_voice (0-25)：敘事工藝、英語語感、口音魅力與聲音質感\n"
        "4. complementarity_or_spark (0-25)：補齊艦隊 0 檔缺口的互補性，或打破常規的跨界靈感火花\n"
        "5. taste_score_100 (0-100)：以上 4 維加總\n"
        "6. archetype_comparison：顯式對照品味憲章中的 S 級黃金原型與 C 級反例特徵作定性比較。\n"
        + ctx_str + _vetoes_context(gs)
        + "\n待深評候選：" + json.dumps(rows, ensure_ascii=False)
        + '\n僅輸出 JSON：{"ranked": [{"itunes_id": <id>, "intellectual_density": <0-25>, '
        '"five_year_evergreen": <0-25>, "craft_and_voice": <0-25>, "complementarity_or_spark": <0-25>, '
        '"taste_score_100": <0-100>, "archetype_comparison": "...", '
        '"learn": "...", "perennial_arg": "...", "diversity_arg": "...", "risk": "..."}], "note": "..."}'
    )
    d = _net_call(key, model, prompt, "N2_deep", gs, demo=demo)
    if not d:
        return None
    ids = {c["itunes_id"] for c in short}
    seen = set()
    ranked = []
    for r in (d.get("ranked") or []):
        try:
            iid = int(r.get("itunes_id"))
            if iid in ids and iid not in seen:
                seen.add(iid)
                has_dims = any(
                    r.get(dk) is not None
                    for dk in ("intellectual_density", "five_year_evergreen", "craft_and_voice", "complementarity_or_spark")
                )
                idens = _clamp_int(r.get("intellectual_density"), 0, 25, 0)
                fye = _clamp_int(r.get("five_year_evergreen"), 0, 25, 0)
                craft = _clamp_int(r.get("craft_and_voice"), 0, 25, 0)
                spark = _clamp_int(r.get("complementarity_or_spark"), 0, 25, 0)
                if has_dims:
                    taste_tot = idens + fye + craft + spark
                else:
                    taste_tot = _clamp_int(r.get("taste_score_100") if r.get("taste_score_100") is not None else r.get("score_100"), 0, 100, 0)
                ranked.append({
                    "itunes_id": iid,
                    "intellectual_density": idens,
                    "five_year_evergreen": fye,
                    "craft_and_voice": craft,
                    "complementarity_or_spark": spark,
                    "taste_score_100": taste_tot,
                    "score_100": taste_tot,
                    "archetype_comparison": (r.get("archetype_comparison") or "")[:280],
                    "learn": (r.get("learn") or "")[:300],
                    "perennial_arg": (r.get("perennial_arg") or "")[:300],
                    "diversity_arg": (r.get("diversity_arg") or "")[:200],
                    "risk": (r.get("risk") or "")[:200],
                })
        except Exception:
            continue
    ranked.sort(key=lambda x: -x["taste_score_100"])
    return {"ranked": ranked, "note": (d.get("note") or "")[:240]}


def node_redteam(key, model, pick, pits, steady, gs, *, demo=False, fleet_ctx=None):
    """N3 強制紅隊審查：嚴查付費牆／截斷 RSS／DRM 防盜鏈／灰色地帶時效偽裝／棄坑／過高工時風險。"""
    ctx_str = fleet_ctx or _build_fleet_context(cooldown_subcats=active_cooldown_subcats(gs))
    gz_note = ""
    if pick.get("gray_zone"):
        gz_note = (
            f"\n⚠ 本候選經由灰色地帶放行（gray_zone={pick['gray_zone']}），請加嚴核查："
            "① 若為 longform_policy_investigative：是否真正具備 5 年思想/調查雋永性，而非包裝成長訪談的短期黨派選戰口水？"
            "② 若為 english_flow_exam：是否為高品質全英語心流或高階檢定思維，絕非機械單句帶讀？"
            "③ 若為 nonfiction_humanities_analysis：是否為紮實非虛構文學／音樂學／史學解析，絕非純虛構廣播劇？"
        )
    prompt = (
        "你是強制紅隊審查節點（N3_redteam）。嚴厲攻擊以下開坑候選，檢查致命風險："
        "① 付費牆／截斷 RSS（對比 rss_vs_apple_ratio 與 items）"
        "② DRM／防盜鏈／無法公開下載 MP3 的高風險來源"
        "③ 偽裝長青的時效新聞評論、機械帶讀或純娛樂虛構節目"
        "④ 目標平台其實已有高覆蓋活躍鏡像"
        "⑤ 歷史否決記憶中明確排除的同類風格"
        "⑥ 過高回填工時卻價值不足。存在不可緩解的致命風險才 veto=true；否則給強化建議。"
        + gz_note + "\n"
        + ctx_str + _vetoes_context(gs)
        + f"\n現有坑位：{json.dumps(pits, ensure_ascii=False)}"
        + f"\n穩定性：{json.dumps(steady, ensure_ascii=False)}"
        + "\n受審候選：" + json.dumps(pick, ensure_ascii=False)
        + '\n僅輸出 JSON：{"veto": <true|false>, "fatal_risks": "...", "hardening": "..."}'
    )
    d = _net_call(key, model, prompt, "N3_redteam", gs, demo=demo)
    if not d:
        return {"veto": False, "fatal_risks": "(紅隊節點失敗——放行待複核)", "hardening": ""}
    return {
        "veto": bool(d.get("veto")),
        "fatal_risks": (d.get("fatal_risks") or "")[:300],
        "hardening": (d.get("hardening") or "")[:300],
    }


def node_taste(key, model, survivors, deep_by_id, gs, *, demo=False, fleet_ctx=None, cooldown_subcats=None, valid_subcats=None):
    """N4 總策展人破格終審（不受最高分綁定）＋結構化上艦命名（short_name / slug / ch_desc）。"""
    ctx_str = fleet_ctx or _build_fleet_context(cooldown_subcats=cooldown_subcats or active_cooldown_subcats(gs))
    rows = [{
        "id": c["itunes_id"], "name": c["name"], "artist": c.get("artist"),
        "track": c.get("entry_track") or "overall",
        "subcat": c.get("inferred_subcat") or "",
        "subcat_name": c.get("inferred_subcat_name") or "",
        "priority_gap": bool(c.get("is_priority_gap")),
        "s_tier": bool(c.get("is_s_tier_archetype")),
        "gray_zone": c.get("gray_zone") or "",
        "cooldown": bool(c.get("domain_cooldown")),
        "v2": c.get("score"),
        "perennial": c.get("perennial"), "div_score": c.get("fleet_diversity_score"),
        "ep_wk": c.get("cadence"), "rss_latest": c.get("rss_latest") or "",
        "est_days": c.get("est_backfill_days"), "cov_gap": c.get("coverage_gap"),
        "deep": deep_by_id.get(c["itunes_id"], {}),
    } for c in survivors]
    top_num = max(
        survivors,
        key=lambda c: (deep_by_id.get(c["itunes_id"], {}).get("taste_score_100") or deep_by_id.get(c["itunes_id"], {}).get("score_100") or 0, c.get("score") or 0),
    )
    prompt = (
        "你是總策展人終審節點（N4_taste）。你 **不受規則分 v2 或 N2 taste_score_100 最高者綁定**，"
        "應從「秩序（填補艦隊 0 檔優先缺口、系統性長青、遵守 2 輪軟性領域冷卻）與混沌（令人眼睛一亮的跨界靈光、感官敘事魅力與聲音質感）」"
        "的縱觀權衡中，破格或順勢欽點最終 1 檔勝出者，並產出乾淨的上艦交付欄位：\n"
        "注意：`cov_gap` 中的「停更落後 N 天」是指【目標平台既有第三方鏡像】的落後天數（越大越值得我們補完）；"
        "原節目是否仍在更新請務必查對官方 RSS 的 `rss_latest` 與 `ep_wk`！\n"
        f"（參考：當前數值最高倖存者為 {top_num['name']} [id={top_num['itunes_id']}]）\n"
        "1. final_pick: 最終勝出者 itunes_id\n"
        "2. selected_track: 勝出者來源軌道（overall | gap_longtail | s_tier_upgrade | chaos_wildcard）\n"
        "3. target_subcat: 勝出者歸屬之 9×39 子類代碼（如 '6-1', '5-1', '3-1', '6-4'）\n"
        "4. why_not_top_numeric: 必填策展論據——若破格未選最高分者，詳述為何這檔在品味／張力／艦隊佈局上勝出；若選中最高分者，亦須闡明其相較其餘野卡／缺口候選的不可替代性\n"
        "5. cooldown_override_reason: 若選中冷卻中子類（cooldown=true）必填極罕見破例理由；否則留空字串\n"
        "6. five_year_case: 5 年判詞（為何值得長期維護）\n"
        "7. taste_note: 一句話總策展人品味評語\n"
        "8. short_name: 乾淨節目短名（去除冗長副標、不含敏感詞或「搬運/同步/RSS」字眼，適合建頻道前綴）\n"
        "9. slug: 字界安全小寫英文底線模組名（3-21 字元，^[a-z][a-z0-9_]{2,20}$，不切斷單字，不以 ob 開頭）\n"
        "10. ch_desc: 面向英語聽眾的精煉中文／雙語節目導讀（80-200 字，嚴禁出現 RSS/同步/搬運/逐字稿/AI字幕 等技術詞）\n"
        "11. routing_tier: 目標帳號分級路由（\"flagship\" | \"bulk\"）— 依節目聲望、S 級核心原型地位、長訪談旗艦價值或時政／新聞／敏感議題審核敏感度裁斷："
        "高聲望旗艦、S 級原型或時政／新聞審核敏感者填 \"flagship\"（優先配主帳 VIP）；其餘量產長青節目填 \"bulk\"（優先配艦隊副帳）\n"
        "12. routing_rationale: 一句話分級路由理由（說明為何歸 flagship 或 bulk）\n"
        + ctx_str + _vetoes_context(gs)
        + "\n通過強制紅隊之倖存候選：" + json.dumps(rows, ensure_ascii=False)
        + '\n僅輸出 JSON：{"final_pick": <id>, "selected_track": "...", "target_subcat": "...", '
        '"why_not_top_numeric": "...", "cooldown_override_reason": "...", '
        '"five_year_case": "...", "taste_note": "...", '
        '"short_name": "...", "slug": "...", "ch_desc": "...", '
        '"routing_tier": "flagship|bulk", "routing_rationale": "..."}'
    )
    d = _net_call(key, model, prompt, "N4_taste", gs, demo=demo)
    if not d:
        return None
    try:
        fid = int(d.get("final_pick"))
    except Exception:
        return None
    picked = next((c for c in survivors if c["itunes_id"] == fid), None)
    if not picked:
        return None
    sel_track = str(d.get("selected_track") or picked.get("entry_track") or "overall").strip()
    if sel_track not in TRACK_LABELS:
        sel_track = picked.get("entry_track") or "overall"
    tgt_sub = str(d.get("target_subcat") or picked.get("inferred_subcat") or "").strip()
    valid_set = set(valid_subcats or ())
    if tgt_sub and (not re.fullmatch(r"\d+-\d+", tgt_sub) or (valid_set and tgt_sub not in valid_set)):
        tgt_sub = picked.get("inferred_subcat") or ""
    rt_raw = str(d.get("routing_tier") or "").strip().lower()
    if rt_raw not in ("flagship", "bulk"):
        rt_raw = (
            "flagship"
            if (picked.get("is_s_tier_archetype") or picked.get("gray_zone") == "longform_policy_investigative")
            else "bulk"
        )
    rt_rat = (d.get("routing_rationale") or "")[:240]
    return {
        "final_pick": fid,
        "selected_track": sel_track,
        "target_subcat": tgt_sub,
        "why_not_top_numeric": (d.get("why_not_top_numeric") or "")[:400],
        "cooldown_override_reason": (d.get("cooldown_override_reason") or "")[:300],
        "five_year_case": (d.get("five_year_case") or "")[:400],
        "taste_note": (d.get("taste_note") or "")[:240],
        "short_name": _clean_short_name(d.get("short_name"), picked["name"]),
        "slug": _safe_slug(d.get("slug"), picked["name"]),
        "ch_desc": _clean_desc(d.get("ch_desc"), picked["name"]),
        "routing_tier": rt_raw,
        "routing_rationale": rt_rat,
    }


def _fallback_decide(pits, steady, cands, pol, gs, why, *, demo=False):
    dec = llm_decide(pits, steady, cands, pol, gs, demo=demo)
    if dec:
        dec["evidence"] = f"[降級 {why}] " + (dec.get("evidence") or "")
    return dec


def net_decide(pits, steady, cands, pol, gs=None, *, demo=False):
    """裁決網絡 v3：N1 跨軌初篩 → N2 4 維主觀品味量表 → 強制 N3 紅隊 → N4 總策展人破格終審。"""
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key or not cands:
        return None
    gs = gs if gs is not None else {}
    ok_b, _ = _llm_budget_ok(gs, demo=demo)
    if not ok_b:
        return None
    model = os.environ.get("GEMINI_MODEL") or _llm_model(key, gs)
    if not model:
        return None
    gs["net_calls"] = 0
    gs.pop("_net_active_model", None)
    gs.pop("_net_last_model", None)
    gs.pop("_net_errors", None)
    gs.pop("_net_failed_models", None)
    gs.pop("_net_exhausted_reason", None)
    gs["_llm_budget_monthly"] = _llm_budget_monthly(pol)

    pipe = pol.get("pipeline") if isinstance(pol, dict) and isinstance(pol.get("pipeline"), dict) else (pol if isinstance(pol, dict) else {})
    fv3 = ((pipe.get("curation") or {}).get("funnel_v3") or {})
    cooldown_rounds = int(fv3.get("domain_cooldown_rounds", 2))
    cooldown_list = active_cooldown_subcats(gs, rounds=cooldown_rounds)
    tp = load_taste_profile(pol)
    fleet_ctx = _build_fleet_context(tp, cooldown_subcats=cooldown_list, pol=pol, gs=gs)

    s1 = node_screen(key, model, cands, gs, demo=demo, fleet_ctx=fleet_ctx)
    if gs.get("llm_key_dead") or gs.get("_net_exhausted_reason"):
        log(f"net: N1 exhausted/aborted ({gs.get('_net_exhausted_reason') or 'llm_key_dead'}) → safe HOLD")
        return None
    if not s1 or not s1["ids"]:
        log("net: N1 empty → single-node fallback")
        return _fallback_decide(pits, steady, cands, pol, gs, "N1_empty", demo=demo)
    short = [c for c in cands if c["itunes_id"] in s1["ids"]][:6]
    r2 = node_deep(key, model, short, gs, demo=demo, fleet_ctx=fleet_ctx)
    if gs.get("llm_key_dead") or gs.get("_net_exhausted_reason"):
        log(f"net: N2 exhausted/aborted ({gs.get('_net_exhausted_reason') or 'llm_key_dead'}) → safe HOLD")
        return None
    ranked = (r2 or {}).get("ranked") or []
    if not ranked:
        log("net: N2 empty → single-node fallback")
        return _fallback_decide(pits, steady, cands, pol, gs, "N2_empty", demo=demo)
    deep_by_id = {r["itunes_id"]: r for r in ranked}
    order = []
    seen_ord = set()
    for r in ranked:
        iid = r["itunes_id"]
        if iid in seen_ord:
            continue
        match = next((c for c in short if c["itunes_id"] == iid), None)
        if match:
            seen_ord.add(iid)
            order.append(match)

    # Order N3 candidates so N4 sees top numeric contenders PLUS at least one non-overall track contender if present
    n3_queue = list(order[:2])
    q_ids = {c["itunes_id"] for c in n3_queue}
    alt_track = next(
        (c for c in order[2:] if c.get("entry_track") in ("chaos_wildcard", "s_tier_upgrade", "gap_longtail")),
        None,
    )
    if alt_track and alt_track["itunes_id"] not in q_ids:
        n3_queue.append(alt_track)
        q_ids.add(alt_track["itunes_id"])
    for c in order:
        if c["itunes_id"] not in q_ids:
            n3_queue.append(c)
            q_ids.add(c["itunes_id"])

    # 強制 N3 紅隊審查（絕不因剩 1 檔跳過；收齊最多 3 檔通過紅隊的倖存者或審滿 4 檔即止）
    survivors, rt_log = [], []
    for pick in n3_queue:
        if len(survivors) >= 3 or len(rt_log) >= 4:
            break
        rt = node_redteam(key, model, pick, pits, steady, gs, demo=demo, fleet_ctx=fleet_ctx)
        if gs.get("llm_key_dead") or gs.get("_net_exhausted_reason"):
            log(f"net: N3 exhausted/aborted ({gs.get('_net_exhausted_reason') or 'llm_key_dead'}) → safe HOLD")
            return None
        rt_log.append({"pick": pick["itunes_id"], "name": pick["name"], "track": pick.get("entry_track") or "", **rt})
        if not rt["veto"]:
            survivors.append(pick)

    n2_summary = [
        {
            "itunes_id": r["itunes_id"],
            "name": next((c["name"] for c in short if c["itunes_id"] == r["itunes_id"]), str(r["itunes_id"])),
            "track": next((c.get("entry_track") or "" for c in short if c["itunes_id"] == r["itunes_id"]), ""),
            "subcat": next((c.get("inferred_subcat") or "" for c in short if c["itunes_id"] == r["itunes_id"]), ""),
            "intellectual_density": r.get("intellectual_density", 0),
            "five_year_evergreen": r.get("five_year_evergreen", 0),
            "craft_and_voice": r.get("craft_and_voice", 0),
            "complementarity_or_spark": r.get("complementarity_or_spark", 0),
            "taste_score_100": r.get("taste_score_100", r.get("score_100", 0)),
            "archetype_comparison": r.get("archetype_comparison", ""),
        }
        for r in ranked
    ]

    if not survivors:
        log("net: 紅隊全否決 → 觀望")
        veto_model = gs.get("_net_last_model") or gs.get("_net_active_model") or model
        return {
            "recommend": 0, "confidence": "high", "model": veto_model,
            "reasons": "紅隊否決全部深評推薦（詳見 gate-llm-trace.json）",
            "risks": "; ".join(r["fatal_risks"] for r in rt_log if r.get("fatal_risks"))[:300],
            "done_when": "出現更強候選或紅隊風險緩解後重審", "evidence": "N1→N2→強制 N3 全鏈",
            "valid": True,
            "net": {
                "N1": s1["note"], "N1_track_balance": s1.get("track_balance_note", ""),
                "N2": r2["note"], "N2_ranked": n2_summary, "redteam": rt_log,
            },
        }
    valid_subcats = {str(s.get("code")) for s in ((tp or {}).get("subcategories") or []) if isinstance(s, dict) and s.get("code")}
    t4 = node_taste(
        key, model, survivors, deep_by_id, gs,
        demo=demo, fleet_ctx=fleet_ctx, cooldown_subcats=cooldown_list,
        valid_subcats=valid_subcats,
    )
    if gs.get("llm_key_dead") or gs.get("_net_exhausted_reason"):
        log(f"net: N4 exhausted/aborted ({gs.get('_net_exhausted_reason') or 'llm_key_dead'}) → safe HOLD")
        return None
    if not t4:
        log("net: N4 fallback → deep order top")
        final = survivors[0]
        five_year = deep_by_id.get(final["itunes_id"], {}).get("perennial_arg", "")
        taste_note = "(N4 失敗—沿用 N2 排序)"
        selected_track = final.get("entry_track") or "overall"
        target_subcat = final.get("inferred_subcat") or ""
        why_not_top = "(N4 降級沿用 N2 數值最高者)"
        cooldown_override = ""
        short_name = _clean_short_name("", final["name"])
        slug = _safe_slug("", final["name"])
        ch_desc = _clean_desc(final.get("desc"), final["name"])
        routing_tier = (
            "flagship"
            if (final.get("is_s_tier_archetype") or final.get("gray_zone") == "longform_policy_investigative")
            else "bulk"
        )
        routing_rationale = "(N4 降級依 S 級／灰區啟發式裁斷)"
    else:
        final = next(c for c in survivors if c["itunes_id"] == t4["final_pick"])
        five_year = t4["five_year_case"]
        taste_note = t4["taste_note"]
        selected_track = t4.get("selected_track") or final.get("entry_track") or "overall"
        target_subcat = t4.get("target_subcat") or final.get("inferred_subcat") or ""
        why_not_top = t4.get("why_not_top_numeric") or ""
        cooldown_override = t4.get("cooldown_override_reason") or ""
        short_name = t4["short_name"]
        slug = t4["slug"]
        ch_desc = t4["ch_desc"]
        routing_tier = t4.get("routing_tier") or "bulk"
        routing_rationale = t4.get("routing_rationale") or ""
    d2 = deep_by_id.get(final["itunes_id"], {})
    taste_100 = d2.get("taste_score_100", d2.get("score_100"))
    final_model = gs.get("_net_last_model") or gs.get("_net_active_model") or model
    return {
        "recommend": final["itunes_id"],
        "name": final["name"],
        "confidence": "high",
        "model": final_model,
        "selected_track": selected_track,
        "target_subcat": target_subcat,
        "why_not_top_numeric": why_not_top,
        "cooldown_override_reason": cooldown_override,
        "routing_tier": routing_tier,
        "routing_rationale": routing_rationale,
        "reasons": (f"[網絡] {final['name']}（{TRACK_LABELS.get(selected_track, selected_track)}｜{target_subcat or '—'}）：{d2.get('learn', '')}｜五判詞：{five_year}")[:400],
        "risks": (d2.get("risk", "") + "｜紅隊：" +
                  next((r["hardening"] for r in rt_log if r["pick"] == final["itunes_id"]), ""))[:300],
        "done_when": "full 模式自動出 work order；propose 模式待確認",
        "evidence": (
            f"N1={s1['note']}｜N2 taste={taste_100}/100｜track={selected_track}｜subcat={target_subcat}｜"
            f"tier={routing_tier}｜perennial={final.get('perennial')}｜div={final.get('fleet_diversity_score')}"
        ),
        "short_name": short_name,
        "slug": slug,
        "ch_desc": ch_desc,
        "valid": True,
        "net": {
            "N1": s1["note"],
            "N1_track_balance": s1.get("track_balance_note", ""),
            "N2": r2["note"],
            "N2_ranked": n2_summary,
            "redteam": rt_log,
            "taste": taste_note,
            "five_year_case": five_year,
            "selected_track": selected_track,
            "target_subcat": target_subcat,
            "why_not_top_numeric": why_not_top,
            "cooldown_override_reason": cooldown_override,
            "routing_tier": routing_tier,
            "routing_rationale": routing_rationale,
            "short_name": short_name,
            "slug": slug,
        },
    }


def _pending_work_order(wo_path=None, gs=None, repo_root=None):
    """Hard-lock HOLD on any unconsumed work order lacking podcast/{slug}_onboard.json.

    - Auto-reconciles (marks consumed + flips matching approval to onboarded) if podcast/{slug}_onboard.json exists.
    - Alerts once via ntfy (prio=4) if dispatched > 2h ago and still unlanded.
    """
    p = wo_path or WORK_ORDER
    if not os.path.exists(p):
        return None
    wo = _rj(p)
    if not isinstance(wo, dict) or wo.get("consumed"):
        return None
    name = (wo.get("name") or wo.get("channel_name") or "").strip()
    if not name:
        return None
    root = repo_root or _REPO
    slug = (wo.get("slug") or _safe_slug("", name)).strip().lower()
    sidecar = os.path.join(root, "podcast", f"{slug}_onboard.json") if slug else ""
    if sidecar and os.path.exists(sidecar):
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        wo["consumed"] = {"at": now_iso, "slug": slug, "reconciled": True}
        try:
            with open(p, "w", encoding="utf-8") as f:
                json.dump(wo, f, ensure_ascii=False, indent=1)
        except Exception:
            pass
        if isinstance(gs, dict):
            want_norm = _norm_name(name)
            for a in (gs.get("approvals") or []):
                if not isinstance(a, dict) or a.get("refunded"):
                    continue
                if (a.get("slug") or "").lower() == slug or _norm_name(a.get("name") or "") == want_norm:
                    a["status"] = "onboarded"
                    a.setdefault("onboarded_at", now_iso)
        log(f"work order auto-reconciled as consumed: {slug}")
        return None

    disp = wo.get("dispatched")
    if isinstance(disp, dict) and not wo.get("stale_alerted"):
        disp_ts = disp.get("ts")
        if disp_ts is None and disp.get("at"):
            try:
                import datetime as _dt
                raw_at = str(disp["at"]).strip()
                if "T" in raw_at:
                    dt = _dt.datetime.fromisoformat(raw_at.replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=_dt.timezone.utc)
                    disp_ts = dt.timestamp()
                else:
                    dt = _dt.datetime.strptime(raw_at[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=_dt.timezone.utc)
                    disp_ts = dt.timestamp()
            except Exception:
                disp_ts = None
        if disp_ts is not None and (time.time() - float(disp_ts)) > 7200:
            wo["stale_alerted"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            try:
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(wo, f, ensure_ascii=False, indent=1)
            except Exception:
                pass
            ntfy(
                f"gate: 上艦工單逾 2h 未落地（鎖定 HOLD）— {name}",
                f"slug={slug}｜dispatched={disp.get('at')}｜尚未見 podcast/{slug}_onboard.json。\n"
                "請查 onboard.yml 執行紀錄；修復或 retire.yml 前 Gate 保持 HOLD，不會重複扣額度。",
                4,
            )
    return wo


def _check_acct_env_enabled():
    return bool(
        (os.environ.get("SVC_USER") or "").strip()
        or (os.environ.get("PODCAST_COOKIE") or "").strip()
        or (os.environ.get("SVC_USER__FLEET6591") or "").strip()
        or (os.environ.get("FLEET_ACCTS_JSON") or "").strip()
    )


def _emit_work_order(gs, dec, c, full_pol=None, wo_path=None, *, allowed_accounts=None, repo_root=None):
    """autonomy=full：動態預配帳號（含 N4 routing_tier + bucket_capacity）→ 產出結構化 work order。"""
    try:
        db = _rj(CAND, {}) or {}
        it = (db.get("items") or {}).get(str(dec["recommend"])) or {}
        lang = str(dec.get("lang") or c.get("lang") or "en").strip().lower()
        routing_tier = str(dec.get("routing_tier") or c.get("routing_tier") or "bulk").strip().lower()
        if routing_tier not in ("flagship", "bulk"):
            routing_tier = "bulk"
        routing_rationale = str(dec.get("routing_rationale") or "")[:240]
        bucket_cap = (
            AL.recommend_bucket_capacity(c.get("median_min"))
            if (AL is not None and hasattr(AL, "recommend_bucket_capacity"))
            else 100
        )
        rss_cnt = (it.get("rss") or {}).get("items") or c.get("rss_items") or c.get("track_count") or 0
        est_buckets = max(1, math.ceil(int(rss_cnt) / bucket_cap)) if int(rss_cnt or 0) > 0 else 1

        assigned_acct = ""
        alloc_detail = {}
        if AL is not None:
            kw = {
                "policies": full_pol,
                "persist": True,
                "check_env": _check_acct_env_enabled(),
                "lang": lang,
                "routing_tier": routing_tier,
                "est_show_buckets": est_buckets,
            }
            if allowed_accounts is not None:
                kw["allowed_accounts"] = allowed_accounts
            if repo_root is not None:
                kw["repo_root"] = repo_root
            assigned_acct, alloc_detail = AL.assign_new_dynamic(
                c["name"], cand_meta=dict(c, routing_tier=routing_tier, lang=lang), **kw,
            )
            if not assigned_acct:
                log(f"work order aborted: no eligible account ({alloc_detail.get('reason')})")
                return False
        short_name = _clean_short_name(dec.get("short_name"), c["name"])
        slug = _safe_slug(dec.get("slug"), short_name or c["name"])
        ch_desc = _clean_desc(dec.get("ch_desc") or c.get("desc"), c["name"])
        wo = {
            "v": 2,
            "at": time.time(),
            "itunes_id": dec["recommend"],
            "lang": lang,
            "name": c["name"],
            "channel_name": c["name"],
            "short_name": short_name,
            "slug": slug,
            "ch_desc": ch_desc,
            "assigned_acct": assigned_acct or "fleet6591",
            "routing_tier": routing_tier,
            "routing_rationale": routing_rationale,
            "bucket_capacity": bucket_cap,
            "est_show_buckets": est_buckets,
            "alloc_reason": alloc_detail.get("reason") or "",
            "feed_url": it.get("feed_url") or c.get("feed_url") or "",
            "genre": it.get("genre") or c.get("genre"),
            "genres": it.get("genres") or c.get("genres") or [],
            "median_min": c.get("median_min"),
            "eps_week": c.get("cadence"),
            "est_backfill_days": c.get("est_backfill_days"),
            "coverage_status": c.get("coverage_status"),
            "selected_track": dec.get("selected_track") or c.get("entry_track") or "overall",
            "target_subcat": dec.get("target_subcat") or c.get("inferred_subcat") or "",
            "why_not_top_numeric": dec.get("why_not_top_numeric") or "",
            "cooldown_override_reason": dec.get("cooldown_override_reason") or "",
            "approved_by": "gate-net-v3",
            "nodes": dec.get("net"),
            "human_veto": "事後可於 GitHub Actions 執行 retire.yml 一鍵否決並寫入負面記憶",
        }
        target = wo_path or WORK_ORDER
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(target, "w", encoding="utf-8") as f:
            json.dump(wo, f, ensure_ascii=False, indent=1)
        dec["assigned_acct"] = wo["assigned_acct"]
        dec["routing_tier"] = routing_tier
        dec["routing_rationale"] = routing_rationale
        dec["bucket_capacity"] = bucket_cap
        dec["short_name"] = short_name
        dec["slug"] = slug
        dec["ch_desc"] = ch_desc
        return True
    except Exception as ex:
        log(f"work order err: {str(ex)[:80]}")
        return False


def _parse_ts_any(val):
    """Parse UNIX timestamp or ISO/YYYY-MM-DD HH:MM:SS string to epoch seconds."""
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        v = float(val)
        return (v / 1000.0) if v > 1e12 else v
    s = str(val).strip()
    if not s:
        return None
    from datetime import datetime, timezone as _tz
    try:
        iso = s[:-1] + "+00:00" if s.endswith("Z") else s
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_tz.utc)
        return dt.timestamp()
    except Exception:
        return None


def _pit_account(fam, full_pol, repo_root):
    """Resolve owning account for a pit family (for per-account backfill WIP gating)."""
    if fam in ("tff", "htf", "ob"):
        return "main"
    alloc = (full_pol.get("allocation") or {}) if isinstance(full_pol, dict) else {}
    sc = _rj(os.path.join(repo_root, "podcast", f"{fam}_onboard.json"), {}) or {}
    if isinstance(sc, dict) and sc.get("assigned_acct"):
        return str(sc["assigned_acct"])
    ship_sc = _rj(os.path.join(repo_root, "state", "ships", f"{fam}.json"), {}) or {}
    if isinstance(ship_sc, dict) and ship_sc.get("assigned_acct"):
        return str(ship_sc["assigned_acct"])
    series_name = (sc.get("name") or "").strip() if isinstance(sc, dict) else ""
    if not series_name:
        for p in ((full_pol.get("pipeline") or {}).get("pits") or []):
            if isinstance(p, dict) and p.get("family") == fam:
                series_name = (p.get("search") or p.get("prefix") or "").strip()
                break
    st = _rj(os.path.join(repo_root, "state", "channel_accounts.json"), {}) or {}
    if series_name:
        for amap in (alloc.get("series_anchor") or {}, st.get("series_anchor") or {}):
            if isinstance(amap, dict):
                hit = amap.get(series_name)
                if isinstance(hit, str) and hit and not hit.startswith("_"):
                    return hit
    chs = st.get("channels") or {}
    if isinstance(chs, dict):
        for info in chs.values():
            if isinstance(info, dict) and (info.get("source") or "").lower() == str(fam).lower() and info.get("acct"):
                return str(info["acct"])
    default_new = alloc.get("default_new")
    return str(default_new) if isinstance(default_new, str) and default_new else "main"


def _last_onboard_ts(gs, wo_path):
    """Return latest UNIX timestamp among non-refunded approvals and work order."""
    latest = 0.0
    refunded_slugs = set()
    for a in (gs.get("approvals") or []):
        if not isinstance(a, dict):
            continue
        if a.get("refunded"):
            if a.get("slug"):
                refunded_slugs.add(str(a["slug"]))
            continue
        for k in ("at", "onboarded_at"):
            ts = _parse_ts_any(a.get(k))
            if ts and ts > latest:
                latest = ts
    if wo_path and os.path.exists(wo_path):
        wo = _rj(wo_path, {}) or {}
        if isinstance(wo, dict) and not wo.get("refunded"):
            wslug = str(wo.get("slug") or "")
            if not (wslug and wslug in refunded_slugs):
                for k in ("at", "created_at", "consumed_at", "dispatched_at"):
                    ts = _parse_ts_any(wo.get(k))
                    if ts and ts > latest:
                        latest = ts
                disp = wo.get("dispatched")
                if isinstance(disp, dict):
                    ts = _parse_ts_any(disp.get("at"))
                    if ts and ts > latest:
                        latest = ts
                cons = wo.get("consumed")
                if isinstance(cons, dict):
                    ts = _parse_ts_any(cons.get("at"))
                    if ts and ts > latest:
                        latest = ts
    return latest if latest > 0 else None


def evaluate_tier0_infra(runs, *, fleet_health=None, pol=None, now_ts=None):
    """Tier 0 (24h Infrastructure Hard Gate): ANY failure => global HARD HOLD.

    Checks:
      1. Latest patrol run exists, did not time out, verdict != RED, and age <= 24h (when 'at' present)
      2. commit-state / state sync healthy (not explicitly False)
      3. Account Auth valid (not explicitly auth_failed; accounts_scanned non-empty when recorded)
      4. No stuck leases (slots.stuck_leases == 0)
    """
    now = time.time() if now_ts is None else float(now_ts)
    ht = ((pol or {}).get("health_tiers") or {}) if isinstance(pol, dict) else {}
    max_age_h = float(ht.get("patrol_max_age_hours", 24))
    fh = fleet_health if isinstance(fleet_health, dict) else {}
    reasons = []

    if not runs:
        reasons.append("patrol_no_runs")
        return {"ok": False, "reasons": reasons}

    latest = runs[0] if isinstance(runs[0], dict) else {}
    if latest.get("timed_out"):
        reasons.append("patrol_timed_out")
    if latest.get("verdict") == "RED":
        reasons.append("patrol_verdict_red")
    if latest.get("at"):
        ts = _parse_ts_any(latest.get("at"))
        if ts is not None and (now - ts) > max_age_h * 3600.0:
            reasons.append(f"patrol_stale({(now - ts) / 3600.0:.1f}h>{max_age_h:.0f}h)")

    if latest.get("commit_state_ok") is False or fh.get("commit_state_ok") is False:
        reasons.append("commit_state_failed")

    if latest.get("auth_failed") is True or fh.get("auth_failed") is True:
        reasons.append("account_auth_failed")
    elif "accounts_scanned" in latest and isinstance(latest.get("accounts_scanned"), list) and len(latest["accounts_scanned"]) == 0:
        reasons.append("no_accounts_scanned")

    slots = latest.get("slots") if isinstance(latest.get("slots"), dict) else {}
    stuck = int(slots.get("stuck_leases") or 0)
    if stuck > 0:
        reasons.append(f"stuck_leases({stuck})")

    return {"ok": len(reasons) == 0, "reasons": reasons}


def evaluate_tier1_slo(
    runs,
    steady,
    gs,
    *,
    fleet_health=None,
    pol=None,
    now_ts=None,
    send_ntfy=True,
):
    """Tier 1 (7-day Rolling SLO + Auto-Quarantine): anti-starvation health gate.

    - Steady shows failing >= 3 consecutive daily runs (upstream RSS errors) are
      auto-quarantined (1 ntfy notification, excluded from SLO denominator so one
      broken RSS feed never starves new show onboarding).
    - Quarantine ratio > 5% triggers global HOLD.
    - SLO_7d = green_steady_show_days / non_quarantined_steady_show_days >= 0.97.
    """
    now = time.time() if now_ts is None else float(now_ts)
    ht = ((pol or {}).get("health_tiers") or {}) if isinstance(pol, dict) else {}
    win_days = max(1, int(ht.get("slo_window_days", 7)))
    slo_min = float(ht.get("slo_min_ratio", 0.97))
    q_thresh = max(1, int(ht.get("quarantine_consec_failures", 3)))
    q_max_ratio = float(ht.get("quarantine_max_ratio", 0.05))

    fh = fleet_health if isinstance(fleet_health, dict) else {}
    fh_shows = fh.get("shows") if isinstance(fh.get("shows"), dict) else {}
    q_map = gs.setdefault("quarantined_shows", {}) if isinstance(gs, dict) else {}

    steady_non_paused = [
        s["family"]
        for s in (steady or [])
        if isinstance(s, dict)
        and not s.get("backfilling")
        and "paused" not in str(s.get("detail") or "")
        and s.get("family")
    ]
    steady_set = set(steady_non_paused)
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))

    # Update auto-quarantine state from fleet_health consecutive daily failures
    for fam in sorted(steady_set):
        sinfo = fh_shows.get(fam) if isinstance(fh_shows.get(fam), dict) else None
        if not sinfo:
            continue
        cfail = int(sinfo.get("consec_daily_failures") or 0)
        if cfail >= q_thresh:
            existing = q_map.get(fam) if isinstance(q_map.get(fam), dict) else {}
            already_notified = bool(existing.get("notified"))
            q_map[fam] = {
                "at": existing.get("at") or now_iso,
                "updated_at": now_iso,
                "consec_failures": cfail,
                "reason": str(sinfo.get("last_error") or "consecutive_daily_failures")[:160],
                "notified": True,
            }
            if send_ntfy and not already_notified:
                ntfy(
                    f"gate Tier 1 自動隔離：{fam}",
                    f"穩態節目 {fam} 連續 {cfail} 次日更失敗（{q_map[fam]['reason']}），已自動轉入 quarantined，"
                    "不阻擋其他節目上艦（若全艦隔離率 >5% 仍將觸發全局 HOLD）。",
                    3,
                )
        elif cfail == 0 and fam in q_map:
            q_map.pop(fam, None)

    quarantined_steady = sorted(f for f in steady_set if f in q_map)
    non_q_steady = sorted(f for f in steady_set if f not in q_map)
    q_ratio = (len(quarantined_steady) / len(steady_set)) if steady_set else 0.0

    # Compute 7-day rolling SLO across non-quarantined steady shows
    green_days = 0
    total_days = 0
    cutoff_day = time.strftime("%Y-%m-%d", time.gmtime(now - (win_days - 1) * 86400))

    shows_with_fh_hist = set()
    for fam in non_q_steady:
        sinfo = fh_shows.get(fam) if isinstance(fh_shows.get(fam), dict) else {}
        hist = sinfo.get("daily_history") if isinstance(sinfo.get("daily_history"), dict) else {}
        recent = [(d, v) for d, v in hist.items() if str(d) >= cutoff_day]
        if recent:
            shows_with_fh_hist.add(fam)
            for _d, v in recent:
                total_days += 1
                if v == "green":
                    green_days += 1

    # Fallback/supplement for steady shows without fleet_health history:
    # collapse patrol-state runs to at most 1 latest verdict per UTC day (prevents same-day manual retries from skewing 7d SLO)
    legacy_non_q = [f for f in non_q_steady if f not in shows_with_fh_hist]
    if legacy_non_q and runs:
        seen_days: set[str] = set()
        selected_runs: list[dict] = []
        for r in runs:
            if not isinstance(r, dict):
                continue
            at_raw = str(r.get("at") or "").strip()
            day_key = (
                at_raw[:10]
                if (len(at_raw) >= 10 and at_raw[4:5] == "-" and at_raw[7:8] == "-")
                else ""
            )
            if day_key:
                if day_key in seen_days:
                    continue
                seen_days.add(day_key)
            selected_runs.append(r)
            if len(selected_runs) >= win_days:
                break
        for r in selected_runs:
            r_green = (r.get("verdict") == "GREEN")
            for _fam in legacy_non_q:
                total_days += 1
                if r_green:
                    green_days += 1

    slo_7d = (green_days / total_days) if total_days > 0 else 1.0
    reasons = []
    if q_ratio > q_max_ratio:
        reasons.append(f"quarantine_rate({q_ratio * 100:.1f}%>{q_max_ratio * 100:.1f}%)")
    if total_days > 0 and slo_7d < slo_min:
        reasons.append(f"slo_7d({slo_7d * 100:.1f}%<{slo_min * 100:.1f}%)")

    return {
        "ok": len(reasons) == 0,
        "slo_7d": round(slo_7d, 4),
        "slo_min": slo_min,
        "green_show_days": green_days,
        "total_show_days": total_days,
        "quarantined": quarantined_steady,
        "quarantine_ratio": round(q_ratio, 4),
        "max_quarantine_ratio": q_max_ratio,
        "reasons": reasons,
    }


def evaluate_tier2_accounts(
    full_pol,
    active_backfills,
    gs,
    *,
    repo_root=_REPO,
    lang="en",
    est_show_buckets=1,
    check_env=False,
    now_ts=None,
    backlog_wip_limit=0,
    account_wip_limit=1,
):
    """Tier 2 (Per-Account Pacing, No Static Hard Cap):
    Account A admitted iff:
      - active_backfills(A) == 0 (or < account_wip_limit)
      - remaining_buckets(A, lang) >= est_show_buckets
      - onboards_last_7d(A) < onboards_max_per_7d_per_account (default 2)
      - account enabled, upload_enabled_by_lang[lang], creds ok (if check_env), below cap_shows if non-null
    """
    now = time.time() if now_ts is None else float(now_ts)
    pol_pipe = (full_pol.get("pipeline") or {}) if isinstance(full_pol, dict) else {}
    ht = pol_pipe.get("health_tiers") if isinstance(pol_pipe.get("health_tiers"), dict) else {}
    max_ob_7d = int(ht.get("onboards_max_per_7d_per_account", 2))
    alloc_blk = (full_pol.get("allocation") or {}) if isinstance(full_pol, dict) else {}
    managed_accts = list(alloc_blk.get("managed_accounts") or ["main", "fleet6591"])

    onboards_7d: dict[str, int] = {a: 0 for a in managed_accts}
    for a in (gs.get("approvals") or []) if isinstance(gs, dict) else []:
        if not isinstance(a, dict) or a.get("refunded"):
            continue
        ts = _parse_ts_any(a.get("at"))
        if ts is not None and (now - ts) < 7 * 86400:
            acct_a = str(a.get("assigned_acct") or "").strip()
            if acct_a:
                onboards_7d[acct_a] = onboards_7d.get(acct_a, 0) + 1

    load_map = (
        AL.managed_fleet_load(policies=full_pol, repo_root=repo_root, lang=lang)
        if AL is not None else {}
    )
    eligible = []
    rejected = {}
    bucket_usage = {}
    for a in managed_accts:
        info = load_map.get(a) or {}
        mb = int(info.get("managed_buckets", 0))
        max_b = int(info.get("max_buckets", alloc_blk.get("account_max_buckets") or 80))
        bucket_usage[a] = {"used": mb, "max": max_b, "ratio": round(mb / max(1, max_b), 3)}
        bf_cnt = int(active_backfills.get(a, 0))
        wip_ok = (bf_cnt == 0) if backlog_wip_limit <= 0 else (bf_cnt < account_wip_limit)
        if not wip_ok:
            rejected[a] = f"active_backfills({bf_cnt})"
            continue
        if max_ob_7d > 0 and onboards_7d.get(a, 0) >= max_ob_7d:
            rejected[a] = f"onboards_7d({onboards_7d.get(a, 0)}/{max_ob_7d})"
            continue
        if (max_b - mb) < max(1, int(est_show_buckets)):
            rejected[a] = f"remaining_buckets({max_b - mb}<{est_show_buckets})"
            continue
        if info.get("disabled"):
            rejected[a] = "disabled"
            continue
        if info and not info.get("upload_enabled", True):
            rejected[a] = f"upload_disabled({lang})"
            continue
        cap_s = info.get("cap_shows")
        if cap_s is not None and int(info.get("active_shows", 0)) >= cap_s:
            rejected[a] = f"shows_cap({info.get('active_shows')}/{cap_s})"
            continue
        if check_env and AL is not None and not AL.has_account_creds(a):
            rejected[a] = "missing_env_credentials"
            continue
        eligible.append(a)

    return {
        "eligible_accounts": eligible,
        "rejected": rejected,
        "onboards_7d": onboards_7d,
        "bucket_usage": bucket_usage,
    }


def _check_milestones(active: int, bucket_usage: dict, gs: dict, pol: dict) -> list[str]:
    """Emit one-shot ntfy reminders when active shows >= 60 or any account bucket usage >= 75%."""
    ht = (pol.get("health_tiers") or {}) if isinstance(pol, dict) else {}
    ms_shows = int(ht.get("milestone_active_shows", 60))
    ms_ratio = float(ht.get("milestone_bucket_ratio", 0.75))
    notified = gs.setdefault("milestones_notified", {})
    fired = []
    if active >= ms_shows and not notified.get("active_shows"):
        notified["active_shows"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        msg = f"艦隊活躍節目已達 {active} 檔（里程碑門檻 >= {ms_shows}），建議檢視跨帳容量與擴編計畫。"
        ntfy(f"艦隊里程碑：活躍節目達 {active} 檔", msg, 3)
        fired.append(msg)
    for acct, info in (bucket_usage or {}).items():
        ratio = float(info.get("ratio") or 0.0)
        key = f"bucket_75_{acct}"
        if ratio >= ms_ratio and not notified.get(key):
            notified[key] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            msg = f"帳號 {acct} 桶容量已達 {info.get('used')}/{info.get('max')}（{ratio * 100:.1f}% >= {ms_ratio * 100:.0f}%），建議規劃新艦擴編。"
            ntfy(f"艦隊容量里程碑：{acct} 桶容達 {ratio * 100:.0f}%", msg, 3)
            fired.append(msg)
    return fired


def run_es_shadow_gate(full_pol=None, repo_root=_REPO):
    """Stage 0 ES shadow gate: 100% read-only candidate evaluation; ZERO work orders, ZERO EN state mutation."""
    pol_all = full_pol if isinstance(full_pol, dict) else (_rj(POL, {}) or {})
    pipe = pol_all.get("pipeline") or {}
    es_autonomy = str(pipe.get("es_autonomy") or "shadow").strip().lower()
    cand_es_p = os.path.join(repo_root, "state", "candidates_es.json")
    ctx_es_p = os.path.join(repo_root, "state", "candidate_context_es.json")
    gs_es_p = os.path.join(repo_root, "state", "gate_es.json")
    tp_es_p = os.path.join(repo_root, "policies", "taste_profile_es.json")

    db = _rj(cand_es_p, {"items": {}}) or {"items": {}}
    ctx_db = _rj(ctx_es_p, {"items": {}}) or {"items": {}}
    gs = _rj(gs_es_p, {}) or {}
    tp = _rj(tp_es_p, {}) or {}

    pool = build_stratified_pool(
        pol=pol_all,
        gs=gs,
        taste_profile=tp,
        allow_on_demand=False,
        entries_override=(db.get("items") or {}),
        ctx_override=(ctx_db.get("items") or {}),
    )
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    gs["lang"] = "es"
    gs["autonomy"] = es_autonomy
    gs["last_open"] = False
    gs["shadow_only"] = True
    gs["work_orders_emitted"] = 0
    gs.setdefault("log", []).append({
        "at": now_iso,
        "lang": "es",
        "autonomy": es_autonomy,
        "open": False,
        "shadow_only": True,
        "pool_size": len(pool),
        "top_names": [c.get("name") for c in pool[:5]],
    })
    gs["log"] = gs["log"][-60:]
    os.makedirs(os.path.dirname(gs_es_p) or ".", exist_ok=True)
    with open(gs_es_p, "w", encoding="utf-8") as f:
        json.dump(gs, f, ensure_ascii=False, indent=1)
        f.write("\n")
    log(f"gate[es]: autonomy={es_autonomy} shadow_only=True open=False pool={len(pool)} work_orders=0")
    return gs


def main(argv=None):
    ap = argparse.ArgumentParser(description="Gate v3 curation decision engine.")
    ap.add_argument("--lang", choices=["en", "es"], default="en")
    args, _unknown = ap.parse_known_args([] if argv is None and "unittest" in sys.modules else argv)
    full_pol = _rj(POL, {}) or {}
    if args.lang == "es":
        run_es_shadow_gate(full_pol=full_pol, repo_root=_REPO)
        return
    pol = full_pol.get("pipeline", {})
    autonomy = (pol.get("gate_autonomy") or "propose")
    ps = _rj(PSTATE, {"runs": []}) or {"runs": []}
    gs = _rj(GSTATE, {}) or {}

    runs = ps.get("runs") or []
    latest = runs[0] if runs else {}
    streak = 0
    for r in runs:
        if r.get("verdict") == "GREEN":
            streak += 1
        else:
            break

    crit = pol.get("steady_criteria", {})
    need_streak = int(crit.get("audit_green_days", 7))
    backlog_wip_limit = int(pol.get("backlog_wip_limit", 0))
    account_wip_limit = max(1, int(pol.get("account_wip_limit", 1)))
    cooldown_hours = float(pol.get("onboard_cooldown_hours", 24))
    pits = list(latest.get("pits") or [])

    # Ensure any active sidecar ship that hasn't written a pit report yet counts as active backfill WIP
    _pol_dir = os.path.dirname(os.path.abspath(POL))
    _active_repo = os.path.dirname(_pol_dir) if os.path.basename(_pol_dir) == "policies" else _pol_dir
    reported_fams = {p.get("family") for p in pits if isinstance(p, dict)}
    for sc_p in sorted(glob.glob(os.path.join(_active_repo, "podcast", "*_onboard.json"))):
        sc = _rj(sc_p, {}) or {}
        if str(sc.get("lang") or "en").strip().lower() != "en":
            continue
        slug_sc = sc.get("slug") or os.path.basename(sc_p)[:-len("_onboard.json")]
        if sc.get("paused") or slug_sc in reported_fams:
            continue
        reported_fams.add(slug_sc)
        pits.append({"family": slug_sc, "mode": "backlog", "source": "day0-pending", "true_missing": None})
    for cfg_p in sorted(glob.glob(os.path.join(_active_repo, "shows", "en", "*", "config.json"))):
        cfg_sc = _rj(cfg_p, {}) or {}
        slug_sc = str(cfg_sc.get("slug") or "").strip().lower()
        if not slug_sc or cfg_sc.get("paused") or slug_sc in reported_fams:
            continue
        reported_fams.add(slug_sc)
        pits.append({"family": slug_sc, "mode": "backlog", "source": "day0-pending", "true_missing": None})

    has_health_tiers = isinstance(pol.get("health_tiers"), dict)
    steady = []
    active_backfills: dict[str, int] = {}
    total_active_backfills = 0
    for p in pits:
        fam = p["family"]
        if p.get("mode") == "paused" or p.get("status") == "paused":
            steady.append({"family": fam, "steady": True, "ok": True, "backfilling": False,
                           "detail": "paused——不計入補完條件"})
            continue
        pit_acct = _pit_account(fam, full_pol, _active_repo)
        if p.get("mode") == "backlog":
            if p.get("source") == "engine":
                tm = p.get("true_missing")
                lag = p.get("follow_lag_days")
                lag_ok = (lag is None or lag <= 7)
                # 嚴格檢查 true_missing == 0（不可只憑 status=complete 放行）
                zero_missing = (tm == 0) if tm is not None else False
                is_complete = (p.get("status") == "complete") and zero_missing
                if not is_complete:
                    active_backfills[pit_acct] = active_backfills.get(pit_acct, 0) + 1
                    total_active_backfills += 1
                    detail = (f"backfilling@{pit_acct} completion {p.get('completion')} "
                              f"（缺 {tm}｜lag {'—' if lag is None else f'{lag}d'}）")
                    steady.append({"family": fam, "steady": False, "ok": False, "backfilling": True,
                                   "acct": pit_acct,
                                   "detail": f"{detail}｜streak {streak}/{need_streak}"})
                    continue
                ok = lag_ok
                detail = (f"engine completion {p.get('completion')} "
                          f"（缺 {tm}｜lag {'—' if lag is None else f'{lag}d'}）")
            elif p.get("source") in ("day0-pending", "report-pending"):
                active_backfills[pit_acct] = active_backfills.get(pit_acct, 0) + 1
                total_active_backfills += 1
                detail = f"backfilling@{pit_acct}（尚無引擎完整回報 {p.get('source')}）"
                steady.append({"family": fam, "steady": False, "ok": False, "backfilling": True,
                               "acct": pit_acct,
                               "detail": f"{detail}｜streak {streak}/{need_streak}"})
                continue
            else:
                # Unexpected report-unreachable / protocol-mismatch: fail closed on steady health
                ok = False
                detail = f"completion {p.get('completion')}（異常回報 {p.get('source')}）"
        else:
            miss = len((latest.get("bulwark_rss") or {}).get("missing") or [])
            ok = miss <= int(crit.get("fresh_sla_missing_max", 0))
            detail = f"RSS 4天缺 {miss}"
        steady.append({"family": fam,
                       "steady": bool(ok) if has_health_tiers else bool(ok and streak >= need_streak),
                       "ok": bool(ok),
                       "backfilling": False, "acct": pit_acct,
                       "detail": f"{detail}｜streak {streak}/{need_streak}"})

    backlog_active_count = total_active_backfills
    now = time.time()
    # Load optional fleet-health.json for Tier 0 / Tier 1 telemetry (sandbox-isolated)
    fh_path = (
        os.path.join(_active_repo, "state", "fleet-health.json")
        if os.path.abspath(_active_repo) != os.path.abspath(_REPO)
        else FLEET_HEALTH
    )
    fleet_health = _rj(fh_path, {}) or {}
    tier0 = evaluate_tier0_infra(runs, fleet_health=fleet_health, pol=pol, now_ts=now)
    tier1 = evaluate_tier1_slo(runs, steady, gs, fleet_health=fleet_health, pol=pol, now_ts=now, send_ntfy=True)
    quarantined_set = set(tier1.get("quarantined") or ())

    steady_only = [s for s in steady if not s.get("backfilling") and s.get("family") not in quarantined_set]
    if has_health_tiers:
        # Anti-starvation Tier 0 + Tier 1 gate (quarantined steady shows & single-AMBER streak drops do not starve onboarding)
        all_steady_healthy = (
            bool(steady)
            and tier0["ok"]
            and tier1["ok"]
            and all(s.get("ok", s["steady"]) for s in steady_only)
        )
    else:
        # Legacy test fixtures omitting health_tiers: still respect Tier 0/1 hard signals + audit_green_days
        all_steady_healthy = (
            bool(steady)
            and tier0["ok"]
            and tier1["ok"]
            and (streak >= need_streak)
            and all(s["steady"] for s in steady_only)
        )
    global_wip_ok = (total_active_backfills == 0) if backlog_wip_limit <= 0 else (total_active_backfills < backlog_wip_limit)

    active = len([p for p in pits if p.get("mode") != "paused" and p.get("status") != "paused"])
    if "fleet_max_active_shows" in pol and pol["fleet_max_active_shows"] is None:
        max_shows = None
    else:
        max_shows = int(pol.get("fleet_max_active_shows") or pol.get("wip_limit") or 12)
    max_shows_lbl = "∞" if max_shows is None else str(max_shows)
    shows_cap_ok = True if max_shows is None else (active < max_shows)

    # 滑動 30 天預算：遭 retire.yml 退款（refunded=True）者不計入當月消耗
    appr = [
        a for a in (gs.get("approvals") or [])
        if (now - a.get("at", 0) < 30 * 86400) and not a.get("refunded")
    ]
    budget = int(pol.get("monthly_pit_budget", 2))

    # 未消費工單鎖（沙盒測試未覆寫 WORK_ORDER 時不外洩讀到主倉真實工單）
    if WORK_ORDER != _DEFAULT_WORK_ORDER:
        wo_path = WORK_ORDER
    elif os.path.exists("state/pit-work-order.json"):
        wo_path = "state/pit-work-order.json"
    elif os.path.abspath(_active_repo) != os.path.abspath(_REPO):
        wo_path = os.path.join(_active_repo, "state", "pit-work-order.json")
    else:
        wo_path = WORK_ORDER
    pending_wo = _pending_work_order(wo_path, gs=gs, repo_root=_active_repo)

    # 上艦冷卻窗（onboard_cooldown_hours，預設 24h）
    last_ob_ts = _last_onboard_ts(gs, wo_path)
    cooldown_rem_s = (
        max(0.0, cooldown_hours * 3600.0 - (now - last_ob_ts))
        if (last_ob_ts is not None and cooldown_hours > 0)
        else 0.0
    )
    cooldown_ok = cooldown_rem_s <= 0.0

    # Tier 2：分帳節拍＋桶容＋7日上限檢查
    acct_avail = True
    eff_pol_for_alloc = full_pol
    wip_eligible_accts = None
    tier2 = {"eligible_accounts": [], "rejected": {}, "onboards_7d": {}, "bucket_usage": {}}
    check_env = _check_acct_env_enabled()
    if AL is not None and isinstance(full_pol.get("allocation"), dict):
        tier2 = evaluate_tier2_accounts(
            full_pol,
            active_backfills,
            gs,
            repo_root=_active_repo,
            lang="en",
            est_show_buckets=1,
            check_env=check_env,
            now_ts=now,
            backlog_wip_limit=backlog_wip_limit,
            account_wip_limit=account_wip_limit,
        )
        wip_eligible_accts = tier2["eligible_accounts"]
        if not wip_eligible_accts:
            acct_avail = False
        else:
            alloc_blk = full_pol.get("allocation") or {}
            eff_pol_for_alloc = dict(full_pol)
            eff_alloc = dict(alloc_blk)
            eff_alloc["managed_accounts"] = wip_eligible_accts
            eff_pol_for_alloc["allocation"] = eff_alloc
            probe_acct, _ = AL.assign_new_dynamic(
                "__capacity_probe__", {}, policies=eff_pol_for_alloc, persist=False,
                check_env=check_env, repo_root=_active_repo, allowed_accounts=wip_eligible_accts,
            )
            acct_avail = bool(probe_acct)
    elif backlog_wip_limit > 0 and active_backfills:
        # Fallback when policies omits allocation block (unit tests): verify at least one account under WIP cap
        known_accts = set(active_backfills.keys()) | {"main"}
        acct_avail = any(active_backfills.get(a, 0) < account_wip_limit for a in known_accts)

    _check_milestones(active, tier2.get("bucket_usage") or {}, gs, pol)

    open_gate = (
        all_steady_healthy
        and global_wip_ok
        and shows_cap_ok
        and len(appr) < budget
        and pending_wo is None
        and cooldown_ok
        and acct_avail
    )

    allow_od = bool(os.environ.get("GEMINI_API_KEY"))
    fv3 = ((pol.get("curation") or {}).get("funnel_v3") or {})
    pool_sz = int(fv3.get("pool_size") or 15)
    cooldown_rounds = int(fv3.get("domain_cooldown_rounds", 2))
    cooldown_list = active_cooldown_subcats(gs, rounds=cooldown_rounds)
    top = eligible_top(n=pool_sz, pol=full_pol, gs=gs, allow_on_demand=allow_od, stratified=True)

    if open_gate != gs.get("last_open"):
        if open_gate:
            lines = [f"開坑許可 OPEN（活躍 {active}/{max_shows_lbl}｜SLO_7d {tier1['slo_7d'] * 100:.1f}%｜月預算 {len(appr)}/{budget}）"]
            lines += [
                f"• {c['name']}（{c['artist']}）v2={c['score']}｜peren {c.get('perennial')}｜"
                f"div {c.get('fleet_diversity_score')}｜{c.get('coverage_status')}｜~{c.get('est_backfill_days')}d"
                for c in top[:3]
            ]
        else:
            lines = [f"開坑許可 HOLD（活躍 {active}/{max_shows_lbl}｜SLO_7d {tier1['slo_7d'] * 100:.1f}%｜月預算 {len(appr)}/{budget}）"]
            if not tier0["ok"]:
                lines.append(f"• Tier 0 硬閘阻斷：{', '.join(tier0['reasons'])}")
            if not tier1["ok"]:
                lines.append(f"• Tier 1 SLO/隔離阻斷：{', '.join(tier1['reasons'])}")
            if pending_wo:
                lines.append(f"• 尚有未消費工單：{pending_wo.get('name')}")
            if not cooldown_ok:
                lines.append(f"• 上艦冷卻中（剩餘 {cooldown_rem_s / 3600.0:.1f}h / {cooldown_hours:.0f}h）")
            if not global_wip_ok:
                lines.append(f"• 全艦回填 WIP 已滿：{total_active_backfills}/{backlog_wip_limit}（{active_backfills}）")
            if not acct_avail:
                lines.append(f"• Tier 2 無可用受管帳號：{tier2.get('rejected') or active_backfills}")
            lines += [f"• {s['family']}: {s['detail']}" for s in steady if not s["steady"]]
        ntfy(f"gate: {'OPEN' if open_gate else 'HOLD'}", "\n".join(lines), 3)

    if gs.get("llm_key_dead") and not gs.get("llm_key_dead_notified"):
        ntfy("gate: GEMINI key 失效", "LLM 決策層已自動降級為人類決策包。請重新提供 key。", 4)
        gs["llm_key_dead_notified"] = True
    if open_gate and not top:
        if not gs.get("empty_eligible_notified"):
            ntfy("gate: OPEN 但零合格候選",
                 "海選→裁決鏈路無合格候選（請查 sweep 與 candidates.json 覆蓋狀態）。", 4)
            gs["empty_eligible_notified"] = True

    gs.pop("month_decided", None)

    demo_env = bool(os.environ.get("GATE_NET_DEMO"))
    dec = None
    approved_this_run = False
    if open_gate and top and not demo_env:
        dec = net_decide(pits, steady, top, pol, gs, demo=False)
        if dec and dec["valid"] and dec["recommend"]:
            c = next((c for c in top if c["itunes_id"] == dec["recommend"]), None)
            wo_emitted = False
            if autonomy == "full":
                wo_emitted = _emit_work_order(
                    gs, dec, c, full_pol=eff_pol_for_alloc, wo_path=wo_path,
                    allowed_accounts=wip_eligible_accts, repo_root=_active_repo,
                )
            else:
                # Propose mode: preview dynamic account assignment without mutating state
                if AL is not None and isinstance(eff_pol_for_alloc.get("allocation"), dict):
                    preview_acct, _ = AL.assign_new_dynamic(
                        c["name"], cand_meta=c, policies=eff_pol_for_alloc, persist=False,
                        check_env=check_env, repo_root=_active_repo, allowed_accounts=wip_eligible_accts,
                        routing_tier=dec.get("routing_tier"),
                    )
                    dec["assigned_acct"] = preview_acct or "fleet6591"
            if autonomy == "full" and wo_emitted:
                approved_this_run = True
                tgt_sub = dec.get("target_subcat") or c.get("inferred_subcat") or ""
                sel_trk = dec.get("selected_track") or c.get("entry_track") or "overall"
                gs.setdefault("approvals", []).append({
                    "at": now, "itunes_id": dec["recommend"], "name": c["name"],
                    "slug": dec.get("slug") or _safe_slug("", c["name"]),
                    "assigned_acct": dec.get("assigned_acct") or "",
                    "routing_tier": dec.get("routing_tier") or "bulk",
                    "routing_rationale": dec.get("routing_rationale") or "",
                    "bucket_capacity": dec.get("bucket_capacity") or 100,
                    "status": "pending_onboard",
                    "selected_track": sel_trk,
                    "target_subcat": tgt_sub,
                    "why_not_top_numeric": dec.get("why_not_top_numeric") or "",
                    "cooldown_override_reason": dec.get("cooldown_override_reason") or "",
                    "reasons": dec["reasons"], "done_when": dec["done_when"],
                    "model": dec.get("model"),
                    "perennial": c.get("perennial"),
                    "score": c.get("score"), "auto": True,
                })
                why_line = f"\n策展破格論據：{dec['why_not_top_numeric']}" if dec.get("why_not_top_numeric") else ""
                ntfy(
                    f"gate: 全權核准開坑 {c['name']}",
                    f"裁決網絡 v3（{dec.get('model')}）：\n"
                    f"軌道：{TRACK_LABELS.get(sel_trk, sel_trk)}｜子類：{tgt_sub or '—'}｜"
                    f"配帳：{dec.get('assigned_acct')}｜預估回填：{c.get('est_backfill_days')} 天｜"
                    f"短名：{dec.get('short_name')}（slug={dec.get('slug')}）\n"
                    f"理由：{dec['reasons']}{why_line}\n風險：{dec['risks']}\n"
                    f"work order 已出 → 自動上艦並開始補庫。\n"
                    f"事後否決通道：GitHub Actions → retire.yml（slug={dec.get('slug')}）。",
                    3,
                )
            else:
                ntfy(
                    f"gate: 提案開坑 {c['name']}（propose 模式）",
                    f"LLM（{dec['model']}）建議｜預判配帳：{dec.get('assigned_acct') or '—'}｜"
                    f"預估回填：{c.get('est_backfill_days')} 天\n"
                    f"理由：{dec['reasons']}\n風險：{dec['risks']}\n"
                    f"目前 gate_autonomy={autonomy}，未自動開坑。",
                    3,
                )
        elif dec and not dec["valid"]:
            ntfy("gate: LLM 建議未通過硬校驗", f"recommend={dec['recommend']} 不在合格清單——已否決", 4)
        elif dec:
            ntfy("gate: LLM 建議觀望", dec["reasons"], 3)
        elif not os.environ.get("GEMINI_API_KEY"):
            if top:
                ntfy("gate: 待確認（無 LLM key）",
                     "開坑許可 OPEN。Top 候選：\n" +
                     "\n".join(f"• {c['name']} v2={c['score']}" for c in top[:3]), 3)
        elif not gs.get("llm_key_dead"):
            why_ex = gs.get("_net_exhausted_reason") or "all_models_unavailable_or_quota_exhausted"
            ntfy(
                "gate: LLM 全部模型額度耗盡／過載（安全 HOLD）",
                f"多層備援鏈皆失敗（{why_ex[:220]}）。\n"
                "已安全觀望：0 核准、0 額度消耗、0 工單發出，下輪將自動重試 #1 主力模型。",
                4,
            )

    # DEMO（GATE_NET_DEMO=1）：無論 open_gate 真偽皆只記 demo_llm_calls，絕不消耗生產額度、不寫 approvals 或工單
    if demo_env and not dec and top:
        dec = net_decide(pits, steady, top, pol, gs, demo=True)
        if dec:
            dec["demo"] = True
            if dec.get("recommend") and AL is not None and isinstance(full_pol.get("allocation"), dict):
                picked = next((c for c in top if c["itunes_id"] == dec["recommend"]), None)
                if picked:
                    prev_acct, prev_det = AL.assign_new_dynamic(
                        picked["name"], cand_meta=picked, policies=full_pol, persist=False, check_env=check_env,
                        routing_tier=dec.get("routing_tier"),
                    )
                    dec["assigned_acct"] = prev_acct or ""
                    dec["alloc_preview"] = prev_det.get("reason") or ""

    if dec:
        net_snap = dec.get("net") or {}
        picked_rec = next((c for c in top if c["itunes_id"] == dec.get("recommend")), None)
        gs["latest_decision"] = {
            "at": time.strftime("%F %T"),
            "demo": bool(dec.get("demo")),
            "model": dec.get("model") or "",
            "recommend": dec.get("recommend") or 0,
            "name": dec.get("name") or (picked_rec["name"] if picked_rec else ""),
            "valid": bool(dec.get("valid")),
            "selected_track": dec.get("selected_track") or net_snap.get("selected_track") or "",
            "target_subcat": dec.get("target_subcat") or net_snap.get("target_subcat") or "",
            "why_not_top_numeric": dec.get("why_not_top_numeric") or net_snap.get("why_not_top_numeric") or "",
            "cooldown_override_reason": dec.get("cooldown_override_reason") or net_snap.get("cooldown_override_reason") or "",
            "five_year_case": net_snap.get("five_year_case") or "",
            "taste_note": net_snap.get("taste") or "",
            "assigned_acct": dec.get("assigned_acct") or "",
            "routing_tier": dec.get("routing_tier") or net_snap.get("routing_tier") or "",
            "routing_rationale": dec.get("routing_rationale") or net_snap.get("routing_rationale") or "",
            "short_name": dec.get("short_name") or "",
            "slug": dec.get("slug") or "",
            "approved": bool(approved_this_run),
            "n2_ranked": (net_snap.get("N2_ranked") or [])[:6],
            "redteam": [
                {"pick": r.get("pick"), "name": r.get("name"), "veto": bool(r.get("veto")), "hardening": (r.get("hardening") or "")[:140]}
                for r in (net_snap.get("redteam") or [])
            ],
        }

    post_budget_used = len(appr) + (1 if approved_this_run else 0)
    post_pending_wo = bool(pending_wo or approved_this_run)
    gs["last_open"] = open_gate
    gs["health_tiers"] = {"tier0": tier0, "tier1": tier1, "tier2": tier2}
    gs.setdefault("log", []).append({
        "at": time.strftime("%F %T"), "open": open_gate, "streak": streak,
        "active": active, "wip": max_shows, "budget_used": post_budget_used,
        "slo_7d": tier1["slo_7d"], "tier0_ok": tier0["ok"], "tier1_ok": tier1["ok"],
        "quarantined": tier1["quarantined"],
        "pending_wo": post_pending_wo,
        "approved_this_run": bool(approved_this_run),
        "cooldown_subcats": cooldown_list,
        "pits": steady, "decision": dec and {k: dec[k] for k in ("recommend", "valid")},
    })
    gs["log"] = gs["log"][-60:]
    gs.pop("_net_active_model", None)
    gs.pop("_net_last_model", None)
    gs.pop("_net_errors", None)
    gs.pop("_net_failed_models", None)
    gs.pop("_net_exhausted_reason", None)
    gs.pop("_llm_budget_monthly", None)
    os.makedirs(os.path.dirname(GSTATE) or ".", exist_ok=True)
    with open(GSTATE, "w", encoding="utf-8") as f:
        json.dump(gs, f, ensure_ascii=False, indent=1)
    try:
        os.makedirs("state", exist_ok=True)
        with open("state/gate-llm-trace.json", "w", encoding="utf-8") as f:
            json.dump(TRACE, f, ensure_ascii=False, indent=1)
    except Exception as ex:
        log(f"trace dump err: {str(ex)[:60]}")

    try:
        md = [
            "# Gate 決策過程 " + time.strftime("%F %T"), "",
            f"**裁定：{'✅ OPEN' if open_gate else '⌛ HOLD'}** ｜ Tier 0={'✅' if tier0['ok'] else '❌'} ｜ "
            f"Tier 1 SLO_7d={tier1['slo_7d'] * 100:.1f}%（隔離 {len(tier1['quarantined'])}）｜ "
            f"連綠 streak {streak}/{need_streak} ｜ "
            f"活躍節目 {active}/{max_shows_lbl} ｜ 積欠坑位 {backlog_active_count}/{backlog_wip_limit} ｜ "
            f"月預算 {post_budget_used}/{budget} ｜ 未消費工單 {'有' if post_pending_wo else '無'}",
            "", "## 1. 坑位債務判定（補完前提）",
        ]
        for s_ in steady:
            md.append(f"- **{s_['family']}**: {'✅ steady' if s_['steady'] else '⌛ 未穩'} — {s_['detail']}")
        md += [
            "", f"## 2. 四軌分層入圍池 Top{len(top)}（absent / incomplete_or_stale、過紅線＋三灰區放行）",
            f"- 當前軟性領域冷卻子類（近 {cooldown_rounds} 輪）：{', '.join(cooldown_list) if cooldown_list else '（無）'}",
            "", "| 軌道 | 節目 | 子類 | 規則分 | 雋永 | 多樣性 | 覆蓋狀態 | 灰區／冷卻 | 回填 | 時長 |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        md += [
            f"| {TRACK_LABELS.get(c.get('entry_track') or 'overall', c.get('entry_track') or 'overall')} "
            f"| {c['name']} | {c.get('inferred_subcat') or '—'} | {c['score']} | {c.get('perennial')} "
            f"| {c.get('fleet_diversity_score')} | {c.get('coverage_status')} "
            f"| {' / '.join(x for x in [c.get('gray_zone') or '', '冷卻' if c.get('domain_cooldown') else '', 'S原型' if c.get('is_s_tier_archetype') else ''] if x) or '—'} "
            f"| {c.get('est_backfill_days')}d | {c.get('median_min')}min |"
            for c in top
        ] or ["（無合格候選）"]
        md += ["", "## 3. 決策（兩段混合制 N1 → N2 4 維量表 → 強制 N3 紅隊 → N4 總策展人終審）"]
        if dec:
            sel_trk = dec.get("selected_track") or ""
            tgt_sub = dec.get("target_subcat") or ""
            md += [
                f"- 基座：`{dec.get('model')}` ｜ recommend：**{dec['recommend']}** ｜ valid：{dec['valid']} ｜ "
                f"confidence：{dec.get('confidence')} ｜ autonomy：**{autonomy}**",
                f"- 來源軌道：**{TRACK_LABELS.get(sel_trk, sel_trk or '—')}** ｜ 目標子類：**{tgt_sub or '—'}**",
                f"- 動態配帳：**{dec.get('assigned_acct') or '—'}**（分級路由：`{dec.get('routing_tier') or '—'}`"
                + (f" — {dec.get('routing_rationale')}" if dec.get("routing_rationale") else "")
                + "）" + (f"（{dec['alloc_preview']}）" if dec.get("alloc_preview") else ""),
                f"- 上艦命名：short_name=`{dec.get('short_name') or '—'}` ｜ slug=`{dec.get('slug') or '—'}`",
            ]
            if dec.get("demo"):
                md += ["- ⚠ **DEMO 運行**：獨立計入 `demo_llm_calls`，零消耗生產配額，無開坑副作用"]
            if dec.get("why_not_top_numeric"):
                md += [f"- **N4 破格／總策展人論據（`why_not_top_numeric`）**：{dec.get('why_not_top_numeric')}"]
            if dec.get("cooldown_override_reason"):
                md += [f"- **冷卻覆蓋破例理由**：{dec.get('cooldown_override_reason')}"]
            md += [
                f"- 理由：{dec.get('reasons')}",
                f"- 風險：{dec.get('risks')}",
                f"- 簡介：{dec.get('ch_desc') or '—'}",
                f"- 證據引用：{dec.get('evidence')}",
            ]
            net = dec.get("net") or {}
            if net:
                md += [
                    f"- **N1 跨軌初篩**：{net.get('N1')} {('（' + net['N1_track_balance'] + '）') if net.get('N1_track_balance') else ''}",
                    f"- **N2 深評總結**：{net.get('N2')}",
                ]
                n2r = net.get("N2_ranked") or []
                if n2r:
                    md += [
                        "", "### N2 四維主觀品味量表（各 0–25，總計 100）",
                        "| 節目 | 軌道 | 子類 | 思想密度 | 5年雋永 | 敘事工藝 | 互補驚喜 | 合計 | S/C 原型對照 |",
                        "|---|---|---|---|---|---|---|---|---|",
                    ]
                    for r_ in n2r:
                        md.append(
                            f"| {r_.get('name')} | {TRACK_LABELS.get(r_.get('track') or '', r_.get('track') or '—')} "
                            f"| {r_.get('subcat') or '—'} | {r_.get('intellectual_density', '—')}/25 "
                            f"| {r_.get('five_year_evergreen', '—')}/25 | {r_.get('craft_and_voice', '—')}/25 "
                            f"| {r_.get('complementarity_or_spark', '—')}/25 | **{r_.get('taste_score_100', '—')}** "
                            f"| {(r_.get('archetype_comparison') or '—').replace('|', '/')} |"
                        )
                    md.append("")
                md += [
                    f"- **N3 強制紅隊**：{json.dumps(net.get('redteam'), ensure_ascii=False)[:500]}",
                    f"- **N4 總策展人評語**：{net.get('taste')}",
                ]
        elif open_gate:
            md += ["- （未產出 LLM 決策——見 ntfy 決策包或 key 狀態）"]
        else:
            md += ["- HOLD 狀態，未觸發開坑決策"]
        md += ["", "## 4. 歷史事後否決記憶"]
        vetoes = gs.get("vetoes") or []
        if vetoes:
            for vt in vetoes[-10:]:
                md.append(f"- {vt.get('title') or vt.get('slug')} ({(vt.get('at') or '')[:10]}): {vt.get('reason')}")
        else:
            md.append("- （尚無否決紀錄）")
        dec_md_path = os.path.join(os.path.dirname(os.path.abspath(GSTATE)), "gate-decision.md")
        os.makedirs(os.path.dirname(dec_md_path) or ".", exist_ok=True)
        with open(dec_md_path, "w", encoding="utf-8") as f:
            f.write("\n".join(md) + "\n")
    except Exception as ex:
        log(f"decision md err: {str(ex)[:60]}")

    log(f"gate: {'OPEN' if open_gate else 'HOLD'} tier0={tier0['ok']} slo7d={tier1['slo_7d']} "
        f"streak={streak}/{need_streak} "
        f"active={active}/{max_shows_lbl} backlog={backlog_active_count}/{backlog_wip_limit} "
        f"acct_wip={active_backfills} cooldown_rem={cooldown_rem_s / 3600.0:.1f}h "
        f"appr={len(appr)}/{budget} top={len(top)} llm={bool(dec)} trace={len(TRACE)}")


if __name__ == "__main__":
    main()
