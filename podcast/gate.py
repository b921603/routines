#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""podcast/gate.py — 開坑裁決閘 Gate v2（Stage #3 治理層）。

權責三層：政策硬門在代碼 → 4 節點上下文 LLM 裁決（N1 初篩 → N2 深評 → 強制 N3 紅隊 → N4 品味＋命名）→ 事後否決記憶閉環。
防無限開坑硬不變式：
  1. 全部非 paused 活躍坑位 true_missing == 0（backlog_wip_limit == 0）且連綠達標
  2. 無尚未消費的 state/pit-work-order.json
  3. 活躍節目數 < fleet_max_active_shows (12) 且存在可用配額帳號
  4. 滑動 30 天核准數（排除已退款 veto）< monthly_pit_budget (2)
  5. 候選覆蓋狀態嚴格限定 absent 或 incomplete_or_stale（絕不放行 present=None / unknown）
"""
import glob
import json
import os
import re
import sys
import time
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
PSTATE = os.environ.get("PATROL_STATE", os.path.join(_REPO, "state", "patrol-state.json"))
GSTATE = os.path.join(_REPO, "state", "gate-state.json")
CAND = os.path.join(_REPO, "state", "candidates.json")
CTX = os.path.join(_REPO, "state", "candidate_context.json")
WORK_ORDER = os.path.join(_REPO, "state", "pit-work-order.json")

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
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", (s or "").lower()).strip()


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
    """Normalize slug on word boundaries (3-21 chars, [a-z][a-z0-9_]*, never starts with ob)."""
    src = (raw_slug or fallback_name or "").strip().lower()
    words = [w for w in re.split(r"[^a-z0-9]+", src) if w]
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


def _clean_desc(raw_desc, show_name):
    s = _BANNED_DESC_RE.sub("", (raw_desc or "").strip())
    s = re.sub(r"https?://\S+", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) < 10:
        return f"{_clean_short_name('', show_name)}：深度英語原聲節目，適合精聽與長期複習。"
    return s[:280]


def eligible_top(n=8, pol=None, gs=None, allow_on_demand=False):
    """候選 DB → 合格開坑候選（Q1-Q5 全面過濾＋上下文畫像整合）。

    硬門：
      - 覆蓋狀態嚴格限定 absent 或 incomplete_or_stale（徹底封死 present=None / unknown）
      - 過濾所有 active、paused、vetoed 節目與命中 Q1 硬紅線者
      - 放行公開 RSS 大廠（不再硬擋 publisher_class == 'major'，由 N3 紅隊把關）
    """
    db = _rj(CAND)
    if not isinstance(db, dict):
        return []
    full_pol = pol if isinstance(pol, dict) else (_rj(POL, {}) or {})
    pipe = full_pol.get("pipeline") if isinstance(full_pol.get("pipeline"), dict) else full_pol
    gs = gs if isinstance(gs, dict) else (_rj(GSTATE, {}) or {})
    ctx_db = (_rj(CTX, {}) or {}).get("items") or {}

    # Build exclusion sets: active + paused pits + historical vetoes
    excluded_names = set()
    excluded_ids = set()
    for p in (pipe.get("pits") or []):
        if not isinstance(p, dict):
            continue
        for field in ("search", "prefix", "family"):
            nm = _norm_name(p.get(field) or "")
            if nm and len(nm) >= 4:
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

    raw = db.get("items") if isinstance(db, dict) else None
    entries = raw if isinstance(raw, dict) else {
        k: v for k, v in (db or {}).items()
        if isinstance(v, dict) and "name" in v
    }
    out = []
    for k, v in entries.items():
        if not isinstance(v, dict) or not str(k).isdigit():
            continue
        if str(k) in excluded_ids:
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
            # Allow explicitly completed classic serial only if >=6 items
            if not (rss.get("itunes_type") == "serial" and (rss.get("items") or 0) >= 6):
                continue

        v2 = (v.get("score") or {}).get("v2")
        sc = v2.get("total") if isinstance(v2, dict) else v2
        ctx = ctx_db.get(str(k)) or {}

        out.append({
            "itunes_id": int(k),
            "name": cname,
            "artist": v.get("artist") or ctx.get("author") or "",
            "genre": v.get("genre") or "",
            "genres": ctx.get("genres") or v.get("genres") or ([v.get("genre")] if v.get("genre") else []),
            "score": sc,
            "perennial": v2.get("perennial") if isinstance(v2, dict) else None,
            "learning": v2.get("learning") if isinstance(v2, dict) else None,
            "cadence": rss.get("eps_week"),
            "legal": v.get("publisher_class") or "independent",
            "median_min": rss.get("median_min"),
            "items": rss.get("items") or v.get("track_count") or 0,
            "transcript_tag": rss.get("transcript_tag"),
            "chart_rank": (v.get("chart_rank") or {}),
            "coverage_status": cov_st,
            "coverage_gap": cov_entry.get("gap_summary") or ctx.get("coverage_gap_summary") or "",
            "est_backfill_days": ctx.get("est_backfill_days", v.get("est_backfill_days")),
            "fleet_diversity_score": ctx.get("fleet_diversity_score"),
            "diversity_note": ctx.get("diversity_note") or "",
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
        })

    out.sort(key=lambda x: -(x["score"] or 0))
    picked = out[:n]

    # On-demand lightweight enrichment for Top candidates missing fresh context dossier
    if allow_on_demand and CE is not None:
        for c in picked:
            if not c["_has_ctx"]:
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
    return picked


# —— 動態模型選擇（統一委託 lib/gemini_selector.py：「免費層可用，可用的當中最強的那個」）——
BASE = GS.BASE
LLM_BUDGET_MONTHLY = 120         # 生產月額度上限（demo 探針獨立記帳，不再污染生產額度）
LLM_MODEL_TTL_DAYS = 7
_ALCACHE: dict = {}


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
    "既有艦隊語義：TFF＝深度長訪談＋商業／健康／創作系統；"
    "HTF＝情感共鳴與失敗美學名人訪談；On Being＝慢訪談與人文哲學長青原型；"
    "Bulwark＝已停更時事坑（不再擴張強時效政治評論／每日新聞）。"
    "策展偏好（Q1–Q5）：嚴格英語為主（支援 US/GB/AU/CA 多元口音）；"
    "最強偏好深度長訪談與高製作水準人文／科學／歷史／商業敘事專題；"
    "強制考量艦隊題材互補性（Diversity Score），避免連開同質節目；"
    "開放具備公開無付費牆 MP3 的大廠 RSS（但紅隊須嚴查截斷／付費牆／防盜鏈風險）；"
    "不硬封 >2000 集長青大坑，改依預估回填天數權衡價值與工時。"
    "平台現實：雙帳獨立 5 併發槽位，每帳日吞吐 ~600 分段。"
)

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


def _rank_models(models):
    al = _allowlist()
    prior_scores, deprecated = GS.load_prior()
    return GS.rank_candidates(
        models,
        prior_scores=prior_scores,
        deprecated=deprecated,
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


def _llm_model(key, gs, *, skip=None, force_live=False):
    skip_set = set(skip or ())
    c = gs.get("llm_model")
    at = gs.get("llm_model_at") or 0
    fresh = (time.time() - at) < LLM_MODEL_TTL_DAYS * 86400
    if c and fresh and not force_live and c not in skip_set:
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
                gs["llm_model"], gs["llm_model_at"] = picked, time.time()
                log(f"llm model selected from selection.json: {picked}")
                return picked

        for cand in ranked:
            if cand in skip_set:
                continue
            ok, err = _probe_ok(key, cand)
            if ok:
                gs["llm_model"], gs["llm_model_at"] = cand, time.time()
                log(f"llm model selected (live probe): {cand}")
                return cand
            log(f"  probe skip {cand}: {err[:60]}")
        log("llm probe exhausted (no free-tier available model)")
        return None
    except Exception as ex:
        log(f"llm discovery err: {str(ex)[:90]}")
        return None


def _llm_budget_ok(gs, demo=False):
    ym = time.strftime("%Y-%m")
    bucket_key = "demo_llm_calls" if demo else "llm_calls"
    b = gs.get(bucket_key) or {}
    if b.get("ym") != ym:
        b = {"ym": ym, "n": 0}
    if not demo and b["n"] >= LLM_BUDGET_MONTHLY:
        log("llm budget exhausted this month")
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
    "N1_screen": {"type": "OBJECT", "properties": {
        "shortlist": {"type": "ARRAY", "items": {"type": "INTEGER"}},
        "note": {"type": "STRING"}}, "required": ["shortlist"]},
    "N2_deep": {"type": "OBJECT", "properties": {
        "ranked": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "itunes_id": {"type": "INTEGER"}, "score_100": {"type": "INTEGER"},
            "learn": {"type": "STRING"}, "perennial_arg": {"type": "STRING"},
            "diversity_arg": {"type": "STRING"},
            "risk": {"type": "STRING"}},
            "required": ["itunes_id", "score_100"]}},
        "note": {"type": "STRING"}}, "required": ["ranked"]},
    "N3_redteam": {"type": "OBJECT", "properties": {
        "veto": {"type": "BOOLEAN"}, "fatal_risks": {"type": "STRING"},
        "hardening": {"type": "STRING"}}, "required": ["veto"]},
    "N4_taste": {"type": "OBJECT", "properties": {
        "final_pick": {"type": "INTEGER"}, "five_year_case": {"type": "STRING"},
        "taste_note": {"type": "STRING"},
        "short_name": {"type": "STRING"},
        "slug": {"type": "STRING"},
        "ch_desc": {"type": "STRING"}},
        "required": ["final_pick", "five_year_case", "short_name", "slug", "ch_desc"]},
    "decision": SCHEMA,
}


def _llm_call(key, model, prompt, probe=False, node="llm", schema=None):
    t0 = time.time()
    ok, res = _llm_call_raw(key, model, prompt, probe, schema)
    _trace_node(node, model, ok, "" if ok else res,
                int((time.time() - t0) * 1000), len(prompt), res if ok else "",
                prompt=prompt, model_version=(_LAST_MV[0] if ok else ""))
    return ok, res


def _llm_call_raw(key, model, prompt, probe=False, schema=None):
    cfg = {"temperature": 0.4,
           "response_mime_type": "application/json",
           "response_schema": schema or SCHEMA}
    if probe:
        cfg = {"temperature": 0.0, "maxOutputTokens": 1024,
               "response_mime_type": "application/json",
               "response_schema": schema or PROBE_SCHEMA}
    if str(model).lower().startswith("gemma"):
        cfg = {"temperature": 0.0 if probe else 0.4, "maxOutputTokens": 1024 if probe else 2048}
    try:
        r = requests.post(
            f"{BASE}/models/{model}:generateContent",
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json={"contents": [{"parts": [{"text": prompt}]}],
                  "generationConfig": cfg},
            timeout=60)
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
        non_thought = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
        return True, (non_thought or (parts[0].get("text") or "").strip())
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


def _trace_node(node, model, ok, err, latency_ms, prompt_chars, output, prompt="", model_version=""):
    TRACE.append({"node": node, "model": model, "ok": ok,
                  "err": (err or "")[:80], "latency_ms": latency_ms,
                  "prompt_chars": prompt_chars,
                  "prompt": (prompt or "")[:3000],
                  "model_version": (model_version or "")[:60],
                  "output": (output or "")[:4000],
                  "at": time.strftime("%H:%M:%S")})


def llm_decide(pits, steady, cands, pol, gs=None, *, demo=False):
    """單節點降級決策器（維持與既有紅隊測試 100% 相容）。"""
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key or not cands:
        return None
    gs = gs if gs is not None else {}
    ok_b, calls = _llm_budget_ok(gs, demo=demo)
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
    calls["n"] += 1
    gs[bucket_key] = calls
    txt = None
    transient = 0
    failed_models = set()
    for attempt in range(6):
        ok, res = _llm_call(key, model, prompt, node="decision")
        if ok:
            txt = res
            break
        log(f"llm call attempt{attempt} [{model}]: {res[:90]}")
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
        if res.startswith("http429") or res.startswith("http5") or res.startswith("exc:Read"):
            transient += 1
            time.sleep(8 * (attempt + 1))
            if transient >= 2 or res.startswith("http429"):
                failed_models.add(model)
                gs.pop("llm_model", None)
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


def _net_model_chain(primary):
    chain = [primary] if primary else []
    try:
        for m in GS.selection_chain(max_age_days=LLM_MODEL_TTL_DAYS):
            if m and m not in chain:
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
    models = _net_model_chain(model)
    txt = None
    ok = False
    for m_idx, cur_model in enumerate(models):
        pauses = (0, 15) if len(models) > 1 else (0, 20, 45)
        for pause in pauses:
            if pause:
                time.sleep(pause)
            ym = time.strftime("%Y-%m")
            b = gs.get(bucket_key) or {}
            if b.get("ym") != ym:
                b = {"ym": ym, "n": 0}
            b["n"] += 1
            gs[bucket_key] = b
            ok, txt = _llm_call(key, cur_model, prompt, node=node, schema=schema)
            if ok:
                break
            if not txt.startswith(("http429", "http503", "http5", "exc:Read")):
                break
        if ok:
            break
        if m_idx + 1 < len(models) and txt and txt.startswith(("http429", "http404", "http503", "http5", "exc:Read")):
            log(f"net {node}: {cur_model} failed ({txt[:30]}) → fallback {models[m_idx + 1]}")
            continue
        break
    if not ok:
        return None
    try:
        d = json.loads(_strip_fences(txt))
    except Exception:
        return None
    return d if isinstance(d, dict) else None


def node_screen(key, model, cands, gs, *, demo=False):
    rows = [{
        "id": c["itunes_id"], "name": c["name"], "v2": c["score"],
        "perennial": c.get("perennial"), "learning": c.get("learning"),
        "genres": c.get("genres") or ([c.get("genre")] if c.get("genre") else []),
        "legal": c.get("legal"), "ep_wk": c.get("cadence"),
        "min": c.get("median_min"), "items": c.get("items"),
        "est_days": c.get("est_backfill_days"),
        "cov": c.get("coverage_status"), "cov_gap": c.get("coverage_gap"),
        "div_score": c.get("fleet_diversity_score"), "div": c.get("diversity_note"),
        "desc": (c.get("desc") or "")[:200],
    } for c in cands]
    prompt = (
        "你是播客開坑管線的初篩節點。策展核心＝雋永的亮點（5 年後仍值得聽）＋艦隊題材互補性。\n"
        "任務：挑出值得深評的 3-6 個（排除：偽裝時事耗品、純娛樂閒聊、高度同質化重疊、明顯缺口不足者）。\n"
        + FLEET_CONTEXT + _vetoes_context(gs)
        + "\n候選：" + json.dumps(rows, ensure_ascii=False)
        + '\n僅輸出 JSON：{"shortlist": [id...], "note": "一句話篩選邏輯"}'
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
    return {"ids": ids, "note": (d.get("note") or "")[:200]}


def node_deep(key, model, short, gs, *, demo=False):
    rows = [{
        "id": c["itunes_id"], "name": c["name"], "artist": c.get("artist"),
        "v2": c["score"], "perennial": c.get("perennial"), "learning": c.get("learning"),
        "genres": c.get("genres"), "legal": c.get("legal"),
        "ep_wk": c.get("cadence"), "min": c.get("median_min"),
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
        "你是開坑管線的深評節點。請結合完整節目簡介、百科背景、聽眾評論、抽樣舊／新集數、"
        "目標平台缺口、預估回填天數與艦隊多樣性分數，對每個候選論證：學習價值、5 年雋永論證、"
        "題材互補性與潛在風險，按綜合策展價值排序。\n"
        + FLEET_CONTEXT + _vetoes_context(gs)
        + "\n候選：" + json.dumps(rows, ensure_ascii=False)
        + '\n僅輸出 JSON：{"ranked": [{"itunes_id": <id>, "score_100": <0-100>, '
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
                ranked.append({
                    "itunes_id": iid,
                    "score_100": int(r.get("score_100") or 0),
                    "learn": (r.get("learn") or "")[:300],
                    "perennial_arg": (r.get("perennial_arg") or "")[:300],
                    "diversity_arg": (r.get("diversity_arg") or "")[:200],
                    "risk": (r.get("risk") or "")[:200],
                })
        except Exception:
            continue
    ranked.sort(key=lambda x: -x["score_100"])
    return {"ranked": ranked, "note": (d.get("note") or "")[:200]}


def node_redteam(key, model, pick, pits, steady, gs, *, demo=False):
    """N3 強制紅隊審查：嚴查付費牆／截斷 RSS／DRM 防盜鏈／時效偽裝／棄坑／過高工時風險。"""
    prompt = (
        "你是強制紅隊審查節點。嚴厲攻擊以下開坑候選，檢查致命風險："
        "① 付費牆／截斷 RSS（對比 rss_vs_apple_ratio 與 items）"
        "② DRM／防盜鏈／無法公開下載 MP3 的高風險來源"
        "③ 偽裝長青的時效新聞評論或純娛樂節目"
        "④ 目標平台其實已有高覆蓋活躍鏡像"
        "⑤ 歷史否決記憶中明確排除的同類風格"
        "⑥ 過高回填工時卻價值不足。存在不可緩解的致命風險才 veto=true；否則給強化建議。\n"
        + FLEET_CONTEXT + _vetoes_context(gs)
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


def node_taste(key, model, survivors, deep_by_id, gs, *, demo=False):
    """N4 審美終審＋結構化上艦命名（short_name / slug / ch_desc）。"""
    rows = [{
        "id": c["itunes_id"], "name": c["name"], "artist": c.get("artist"),
        "perennial": c.get("perennial"), "div_score": c.get("fleet_diversity_score"),
        "est_days": c.get("est_backfill_days"), "cov_gap": c.get("coverage_gap"),
        "deep": deep_by_id.get(c["itunes_id"], {}),
    } for c in survivors]
    prompt = (
        "你是策展人終審節點，品味標準＝雋永的亮點＋艦隊題材互補性。"
        "從通過紅隊審查的倖存候選中選出最終勝出者，並同時產出乾淨的上艦交付欄位：\n"
        "1. final_pick: 勝出者 itunes_id\n"
        "2. five_year_case: 5 年判詞（為何值得長期維護）\n"
        "3. taste_note: 一句話品味與艦隊互補評語\n"
        "4. short_name: 乾淨節目短名（去除冗長副標、不含敏感詞或「搬運/同步/RSS」字眼，適合建頻道前綴）\n"
        "5. slug: 字界安全小寫英文底線模組名（3-21 字元，^[a-z][a-z0-9_]{2,20}$，不切斷單字，不以 ob 開頭）\n"
        "6. ch_desc: 面向英語聽眾的精煉中文／雙語節目導讀（80-200 字，嚴禁出現 RSS/同步/搬運/逐字稿/AI字幕 等技術詞）\n"
        + FLEET_CONTEXT + _vetoes_context(gs)
        + "\n倖存候選：" + json.dumps(rows, ensure_ascii=False)
        + '\n僅輸出 JSON：{"final_pick": <id>, "five_year_case": "...", "taste_note": "...", '
        '"short_name": "...", "slug": "...", "ch_desc": "..."}'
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
    return {
        "final_pick": fid,
        "five_year_case": (d.get("five_year_case") or "")[:400],
        "taste_note": (d.get("taste_note") or "")[:200],
        "short_name": _clean_short_name(d.get("short_name"), picked["name"]),
        "slug": _safe_slug(d.get("slug"), picked["name"]),
        "ch_desc": _clean_desc(d.get("ch_desc"), picked["name"]),
    }


def _fallback_decide(pits, steady, cands, pol, gs, why, *, demo=False):
    dec = llm_decide(pits, steady, cands, pol, gs, demo=demo)
    if dec:
        dec["evidence"] = f"[降級 {why}] " + (dec.get("evidence") or "")
    return dec


def net_decide(pits, steady, cands, pol, gs=None, *, demo=False):
    """裁決網絡 v2：N1→N2→強制 N3 紅隊（絕不因剩 1 檔跳過）→N4 審美＋命名。"""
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
    s1 = node_screen(key, model, cands, gs, demo=demo)
    if not s1 or not s1["ids"]:
        log("net: N1 empty → single-node fallback")
        return _fallback_decide(pits, steady, cands, pol, gs, "N1_empty", demo=demo)
    short = [c for c in cands if c["itunes_id"] in s1["ids"]][:6]
    r2 = node_deep(key, model, short, gs, demo=demo)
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

    # 強制 N3 紅隊審查（移除舊版 if len(survivors) <= 1: break 繞過漏洞！
    # 即便只有 1 檔候選也必須經過紅隊攻擊；收齊 2 檔通過紅隊的倖存者或已審 3 檔即止以控延遲）
    survivors, rt_log = [], []
    for pick in order:
        if len(survivors) >= 2 or len(rt_log) >= 3:
            break
        rt = node_redteam(key, model, pick, pits, steady, gs, demo=demo)
        rt_log.append({"pick": pick["itunes_id"], "name": pick["name"], **rt})
        if not rt["veto"]:
            survivors.append(pick)

    if not survivors:
        log("net: 紅隊全否決 → 觀望")
        return {
            "recommend": 0, "confidence": "high", "model": model,
            "reasons": "紅隊否決全部深評推薦（詳見 gate-llm-trace.json）",
            "risks": "; ".join(r["fatal_risks"] for r in rt_log if r.get("fatal_risks"))[:300],
            "done_when": "出現更強候選或紅隊風險緩解後重審", "evidence": "N1→N2→強制 N3 全鏈",
            "valid": True, "net": {"N1": s1["note"], "N2": r2["note"], "redteam": rt_log},
        }
    t4 = node_taste(key, model, survivors, deep_by_id, gs, demo=demo)
    if not t4:
        log("net: N4 fallback → deep order top")
        final = survivors[0]
        five_year = deep_by_id.get(final["itunes_id"], {}).get("perennial_arg", "")
        taste_note = "(N4 失敗—沿用 N2 排序)"
        short_name = _clean_short_name("", final["name"])
        slug = _safe_slug("", final["name"])
        ch_desc = _clean_desc(final.get("desc"), final["name"])
    else:
        final = next(c for c in survivors if c["itunes_id"] == t4["final_pick"])
        five_year = t4["five_year_case"]
        taste_note = t4["taste_note"]
        short_name = t4["short_name"]
        slug = t4["slug"]
        ch_desc = t4["ch_desc"]
    d2 = deep_by_id.get(final["itunes_id"], {})
    return {
        "recommend": final["itunes_id"],
        "confidence": "high",
        "model": model,
        "reasons": (f"[網絡] {final['name']}：{d2.get('learn', '')}｜五判詞：{five_year}")[:400],
        "risks": (d2.get("risk", "") + "｜紅隊：" +
                  next((r["hardening"] for r in rt_log if r["pick"] == final["itunes_id"]), ""))[:300],
        "done_when": "full 模式自動出 work order；propose 模式待確認",
        "evidence": (
            f"N1={s1['note']}｜N2 score={d2.get('score_100')}｜perennial={final.get('perennial')}｜"
            f"div={final.get('fleet_diversity_score')}"
        ),
        "short_name": short_name,
        "slug": slug,
        "ch_desc": ch_desc,
        "valid": True,
        "net": {
            "N1": s1["note"], "N2": r2["note"], "redteam": rt_log,
            "taste": taste_note, "short_name": short_name, "slug": slug,
        },
    }


def _pending_work_order(wo_path=None):
    p = wo_path or WORK_ORDER
    if not os.path.exists(p):
        return None
    wo = _rj(p)
    if isinstance(wo, dict) and not wo.get("consumed") and (wo.get("name") or wo.get("channel_name")):
        return wo
    return None


def _check_acct_env_enabled():
    return bool(
        (os.environ.get("SVC_USER") or "").strip()
        or (os.environ.get("PODCAST_COOKIE") or "").strip()
        or (os.environ.get("SVC_USER__FLEET6591") or "").strip()
    )


def _emit_work_order(gs, dec, c, full_pol=None, wo_path=None):
    """autonomy=full：動態預配帳號 → 產出結構化 work order（含 short_name/slug/ch_desc/assigned_acct）。"""
    try:
        db = _rj(CAND, {}) or {}
        it = (db.get("items") or {}).get(str(dec["recommend"])) or {}
        assigned_acct = ""
        alloc_detail = {}
        if AL is not None:
            assigned_acct, alloc_detail = AL.assign_new_dynamic(
                c["name"], cand_meta=c, policies=full_pol, persist=True,
                check_env=_check_acct_env_enabled(),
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
            "name": c["name"],
            "channel_name": c["name"],
            "short_name": short_name,
            "slug": slug,
            "ch_desc": ch_desc,
            "assigned_acct": assigned_acct or "fleet6591",
            "alloc_reason": alloc_detail.get("reason") or "",
            "feed_url": it.get("feed_url") or c.get("feed_url") or "",
            "genre": it.get("genre") or c.get("genre"),
            "genres": it.get("genres") or c.get("genres") or [],
            "median_min": c.get("median_min"),
            "eps_week": c.get("cadence"),
            "est_backfill_days": c.get("est_backfill_days"),
            "coverage_status": c.get("coverage_status"),
            "approved_by": "gate-net-v2",
            "nodes": dec.get("net"),
            "human_veto": "事後可於 GitHub Actions 執行 retire.yml 一鍵否決並寫入負面記憶",
        }
        target = wo_path or WORK_ORDER
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(target, "w", encoding="utf-8") as f:
            json.dump(wo, f, ensure_ascii=False, indent=1)
        dec["assigned_acct"] = wo["assigned_acct"]
        dec["short_name"] = short_name
        dec["slug"] = slug
        dec["ch_desc"] = ch_desc
        return True
    except Exception as ex:
        log(f"work order err: {str(ex)[:80]}")
        return False


def main():
    full_pol = _rj(POL, {}) or {}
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
    pits = list(latest.get("pits") or [])

    # Ensure any active sidecar ship that hasn't written a pit report yet blocks opening
    reported_fams = {p.get("family") for p in pits if isinstance(p, dict)}
    for sc_p in sorted(glob.glob(os.path.join(_REPO, "podcast", "*_onboard.json"))):
        sc = _rj(sc_p, {}) or {}
        slug_sc = sc.get("slug") or os.path.basename(sc_p)[:-len("_onboard.json")]
        if sc.get("paused") or slug_sc in reported_fams:
            continue
        pits.append({"family": slug_sc, "mode": "backlog", "source": "day0-pending", "true_missing": None})

    steady = []
    backlog_active_count = 0
    for p in pits:
        if p.get("mode") == "paused" or p.get("status") == "paused":
            steady.append({"family": p["family"], "steady": True,
                           "detail": "paused——不計入補完條件"})
            continue
        if p.get("mode") == "backlog":
            if p.get("source") == "engine":
                tm = p.get("true_missing")
                lag = p.get("follow_lag_days")
                lag_ok = (lag is None or lag <= 7)
                # 嚴格檢查 true_missing == 0（不可只憑 status=complete 放行）
                zero_missing = (tm == 0) if tm is not None else False
                ok = (p.get("status") == "complete") and zero_missing and lag_ok
                if not zero_missing:
                    backlog_active_count += 1
                detail = (f"engine completion {p.get('completion')} "
                          f"（缺 {tm}｜lag {'—' if lag is None else f'{lag}d'}）")
            else:
                backlog_active_count += 1
                ok = False
                detail = f"completion {p.get('completion')}（尚無引擎完整回報 {p.get('source')}）"
        else:
            miss = len((latest.get("bulwark_rss") or {}).get("missing") or [])
            ok = miss <= int(crit.get("fresh_sla_missing_max", 0))
            detail = f"RSS 4天缺 {miss}"
        steady.append({"family": p["family"], "steady": bool(ok and streak >= need_streak),
                       "detail": f"{detail}｜streak {streak}/{need_streak}"})

    active = len([p for p in pits if p.get("mode") != "paused" and p.get("status") != "paused"])
    max_shows = int(pol.get("fleet_max_active_shows") or pol.get("wip_limit") or 12)
    now = time.time()
    # 滑動 30 天預算：遭 retire.yml 退款（refunded=True）者不計入當月消耗
    appr = [
        a for a in (gs.get("approvals") or [])
        if (now - a.get("at", 0) < 30 * 86400) and not a.get("refunded")
    ]
    budget = int(pol.get("monthly_pit_budget", 2))

    # 未消費工單鎖（檢查當前工作目錄與倉庫標準路徑）
    wo_path = "state/pit-work-order.json" if os.path.exists("state/pit-work-order.json") else WORK_ORDER
    pending_wo = _pending_work_order(wo_path)

    # 檢查雙帳是否仍有可用名額（僅在 policy 含 allocation 區塊時啟用）
    acct_avail = True
    check_env = _check_acct_env_enabled()
    if AL is not None and isinstance(full_pol.get("allocation"), dict):
        probe_acct, _ = AL.assign_new_dynamic(
            "__capacity_probe__", {}, policies=full_pol, persist=False, check_env=check_env
        )
        acct_avail = bool(probe_acct)

    open_gate = (
        bool(steady)
        and all(s["steady"] for s in steady)
        and backlog_active_count <= backlog_wip_limit
        and active < max_shows
        and len(appr) < budget
        and pending_wo is None
        and acct_avail
    )

    allow_od = bool(os.environ.get("GEMINI_API_KEY"))
    top = eligible_top(n=8, pol=full_pol, gs=gs, allow_on_demand=allow_od)

    if open_gate != gs.get("last_open"):
        if open_gate:
            lines = [f"開坑許可 OPEN（活躍 {active}/{max_shows}｜月預算 {len(appr)}/{budget}）"]
            lines += [
                f"• {c['name']}（{c['artist']}）v2={c['score']}｜peren {c.get('perennial')}｜"
                f"div {c.get('fleet_diversity_score')}｜{c.get('coverage_status')}｜~{c.get('est_backfill_days')}d"
                for c in top[:3]
            ]
        else:
            lines = [f"開坑許可 HOLD（活躍 {active}/{max_shows}｜月預算 {len(appr)}/{budget}）"]
            if pending_wo:
                lines.append(f"• 尚有未消費工單：{pending_wo.get('name')}")
            if not acct_avail:
                lines.append("• 全部受管帳號已達上限（請擴編新帳）")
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
    if open_gate and top and not demo_env:
        dec = net_decide(pits, steady, top, pol, gs, demo=False)
        if dec and dec["valid"] and dec["recommend"]:
            c = next((c for c in top if c["itunes_id"] == dec["recommend"]), None)
            wo_emitted = False
            if autonomy == "full":
                wo_emitted = _emit_work_order(gs, dec, c, full_pol=full_pol, wo_path="state/pit-work-order.json")
            else:
                # Propose mode: preview dynamic account assignment without mutating state
                if AL is not None and isinstance(full_pol.get("allocation"), dict):
                    preview_acct, _ = AL.assign_new_dynamic(
                        c["name"], cand_meta=c, policies=full_pol, persist=False, check_env=check_env
                    )
                    dec["assigned_acct"] = preview_acct or "fleet6591"
            if autonomy == "full" and wo_emitted:
                gs.setdefault("approvals", []).append({
                    "at": now, "itunes_id": dec["recommend"], "name": c["name"],
                    "slug": dec.get("slug") or _safe_slug("", c["name"]),
                    "assigned_acct": dec.get("assigned_acct") or "",
                    "reasons": dec["reasons"], "done_when": dec["done_when"],
                    "model": dec.get("model"),
                    "perennial": c.get("perennial"),
                    "score": c.get("score"), "auto": True,
                })
                ntfy(
                    f"gate: 全權核准開坑 {c['name']}",
                    f"裁決網絡（{dec.get('model')}）：\n"
                    f"配帳：{dec.get('assigned_acct')}｜預估回填：{c.get('est_backfill_days')} 天｜"
                    f"短名：{dec.get('short_name')}（slug={dec.get('slug')}）\n"
                    f"理由：{dec['reasons']}\n風險：{dec['risks']}\n"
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

    # DEMO（GATE_NET_DEMO=1）：無論 open_gate 真偽皆只記 demo_llm_calls，絕不消耗生產額度、不寫 approvals 或工單
    if demo_env and not dec and top:
        dec = net_decide(pits, steady, top, pol, gs, demo=True)
        if dec:
            dec["demo"] = True
            if dec.get("recommend") and AL is not None and isinstance(full_pol.get("allocation"), dict):
                picked = next((c for c in top if c["itunes_id"] == dec["recommend"]), None)
                if picked:
                    prev_acct, prev_det = AL.assign_new_dynamic(
                        picked["name"], cand_meta=picked, policies=full_pol, persist=False, check_env=check_env
                    )
                    dec["assigned_acct"] = prev_acct or ""
                    dec["alloc_preview"] = prev_det.get("reason") or ""

    gs["last_open"] = open_gate
    gs.setdefault("log", []).append({
        "at": time.strftime("%F %T"), "open": open_gate, "streak": streak,
        "active": active, "wip": max_shows, "budget_used": len(appr),
        "pending_wo": bool(pending_wo),
        "pits": steady, "decision": dec and {k: dec[k] for k in ("recommend", "valid")},
    })
    gs["log"] = gs["log"][-60:]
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
            f"**裁定：{'✅ OPEN' if open_gate else '⌛ HOLD'}** ｜ 連綠 streak {streak}/{need_streak} ｜ "
            f"活躍節目 {active}/{max_shows} ｜ 積欠坑位 {backlog_active_count}/{backlog_wip_limit} ｜ "
            f"月預算 {len(appr)}/{budget} ｜ 未消費工單 {'有' if pending_wo else '無'}",
            "", "## 1. 坑位債務判定（補完前提）",
        ]
        for s_ in steady:
            md.append(f"- **{s_['family']}**: {'✅ steady' if s_['steady'] else '⌛ 未穩'} — {s_['detail']}")
        md += [
            "", f"## 2. 合格候選 Top{len(top)}（absent / incomplete_or_stale、過 Q1 紅線）",
            "", "| 節目 | 總分 | 雋永 | 多樣性 | 覆蓋狀態 | 預估回填 | 時長中位 |",
            "|---|---|---|---|---|---|---|",
        ]
        md += [
            f"| {c['name']} | {c['score']} | {c.get('perennial')} | {c.get('fleet_diversity_score')} | "
            f"{c.get('coverage_status')} | {c.get('est_backfill_days')}d | {c.get('median_min')}min |"
            for c in top
        ] or ["（無合格候選）"]
        md += ["", "## 3. 決策"]
        if dec:
            md += [
                f"- 基座：`{dec.get('model')}` ｜ recommend：**{dec['recommend']}** ｜ valid：{dec['valid']} ｜ "
                f"confidence：{dec.get('confidence')} ｜ autonomy：**{autonomy}**",
                f"- 動態配帳：**{dec.get('assigned_acct') or '—'}** {('（' + dec['alloc_preview'] + '）') if dec.get('alloc_preview') else ''}",
                f"- 上艦命名：short_name=`{dec.get('short_name') or '—'}` ｜ slug=`{dec.get('slug') or '—'}`",
            ]
            if dec.get("demo"):
                md += ["- ⚠ **DEMO 運行**：獨立計入 `demo_llm_calls`，零消耗生產配額，無開坑副作用"]
            md += [
                f"- 理由：{dec.get('reasons')}",
                f"- 風險：{dec.get('risks')}",
                f"- 簡介：{dec.get('ch_desc') or '—'}",
                f"- 證據引用：{dec.get('evidence')}",
            ]
            net = dec.get("net") or {}
            if net:
                md += [
                    f"- **N1 初篩**：{net.get('N1')}",
                    f"- **N2 深評**：{net.get('N2')}",
                    f"- **N3 強制紅隊**：{json.dumps(net.get('redteam'), ensure_ascii=False)[:400]}",
                    f"- **N4 審美**：{net.get('taste')}",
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
        with open("state/gate-decision.md", "w", encoding="utf-8") as f:
            f.write("\n".join(md) + "\n")
    except Exception as ex:
        log(f"decision md err: {str(ex)[:60]}")

    log(f"gate: {'OPEN' if open_gate else 'HOLD'} streak={streak}/{need_streak} "
        f"active={active}/{max_shows} backlog={backlog_active_count} appr={len(appr)}/{budget} "
        f"top={len(top)} llm={bool(dec)} trace={len(TRACE)}")


if __name__ == "__main__":
    main()
