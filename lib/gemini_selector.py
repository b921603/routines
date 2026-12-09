#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lib/gemini_selector.py — Unified Gemini free-tier model selector.

Policy ("免費層可用，可用的當中最強的那個"):
1. Dynamically list all models via GET /v1beta/models?pageSize=200 (x-goog-api-key header).
2. Filter to text-reasoning generateContent models and drop entries marked deprecated in
   steward/prior.json (when present).
3. Deterministically rank candidates strongest-first by family (gemini > gemma),
   generation/version, capability tier (ultra/carbon > pro/neon > flash/hydrogen >
   default > flash-lite/lite), and Gemma parameter size — with NO arbitrary [:10] cutoff
   and NO alphabetical tie favoring dead codenames.
4. Probe candidates in strongest-first order with a single lightweight JSON check
   (`{"ok": true}`). Fast-skip 400/403/404 (unavailable) and 429 (quota-blocked on free
   tier) without 65s sleeps or fragile error-text regexes. Stop immediately once `top_k`
   (default 3) available models are confirmed.

Shared by steward/model_select.py, podcast/gate.py, and jobs/grounding_probe.py.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import time
import urllib.error
import urllib.request

BASE = "https://generativelanguage.googleapis.com/v1beta"
_LIB_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_LIB_DIR)
PRIOR_PATH = os.path.join(_REPO, "steward", "prior.json")
SELECTION_PATH = os.path.join(_REPO, "steward", "state", "selection.json")

DEFAULT_EXCLUDE_RE = re.compile(
    r"(image|banana|tts|transcribe|audio|live|embed|aqa|robotics|genie|lyria|"
    r"research|antigravity|computer-use|streaming|realtime|decision|customtools|"
    r"vision|video|voice|music|omni|veo|imagen|chirp|learnlm)",
    re.I,
)
DEFAULT_EXCLUDE_SUBS = ("-exp",)

_VER_GEMINI = re.compile(r"gemini-(\d+)(?:\.(\d+))?", re.I)
_VER_GEMMA = re.compile(r"gemma-(\d+)(?:\.(\d+))?", re.I)
_VER_GENERIC = re.compile(r"(?:^|[-_/])(\d+)(?:\.(\d+))?(?:$|[-_/])")
_GEMMA_PARAMS = re.compile(r"(\d+(?:\.\d+)?)b(?:-a(\d+(?:\.\d+)?)b)?", re.I)

_PROBE_PROMPT = 'Return ONLY valid JSON with no extra text: {"ok": true}'


def scrub_key(s: object, api_key: str | None = None) -> str:
    txt = re.sub(r"AIza[0-9A-Za-z_\-]{20,}", "[REDACTED]", str(s or ""))
    if api_key:
        txt = txt.replace(api_key, "[REDACTED]")
    return txt[:300]


def load_prior(path: str = PRIOR_PATH) -> tuple[dict[str, int], set[str]]:
    """Read optional steward/prior.json → (scores, deprecated_names)."""
    if not path or not os.path.exists(path):
        return {}, set()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        scores = {str(k): int(v) for k, v in (data.get("scores") or {}).items()}
        dep = {
            str(k)
            for k, v in (data.get("evidence") or {}).items()
            if isinstance(v, dict) and v.get("deprecated") is True
        }
        return scores, dep
    except Exception:
        return {}, set()


def _urllib_get(url: str, headers: dict[str, str], timeout: int = 30) -> tuple[int, dict]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode("utf-8") or "{}")
        except Exception:
            body = {}
        return e.code, body
    except Exception as e:
        return 0, {"error": {"message": type(e).__name__}}


def _urllib_post(url: str, headers: dict[str, str], body: dict, timeout: int = 45) -> tuple[int, dict]:
    raw = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=raw, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read().decode("utf-8") or "{}")
        except Exception:
            payload = {}
        return e.code, payload
    except Exception as e:
        return 0, {"error": {"message": type(e).__name__}}


def list_models(api_key: str, *, http_get=None, timeout: int = 30) -> list[dict]:
    """Paginate GET /v1beta/models?pageSize=200 using x-goog-api-key header."""
    getter = http_get or _urllib_get
    headers = {"x-goog-api-key": api_key, "Accept": "application/json"}
    out: list[dict] = []
    page_token = None
    for _ in range(10):
        url = f"{BASE}/models?pageSize=200" + (f"&pageToken={page_token}" if page_token else "")
        code, data = getter(url, headers, timeout)
        if code != 200 or not isinstance(data, dict):
            raise RuntimeError(f"models listing failed: HTTP {code}")
        out.extend(data.get("models") or [])
        page_token = data.get("nextPageToken")
        if not page_token:
            break
    return out


def is_candidate(
    model_entry: dict,
    *,
    exclude_re: re.Pattern = DEFAULT_EXCLUDE_RE,
    exclude_subs: tuple[str, ...] = DEFAULT_EXCLUDE_SUBS,
    deprecated: set[str] | None = None,
) -> bool:
    """Return True if a Models API entry is an eligible text-reasoning candidate."""
    if "generateContent" not in (model_entry.get("supportedGenerationMethods") or []):
        return False
    name = (model_entry.get("name") or "").replace("models/", "").strip()
    if not name:
        return False
    if deprecated and name in deprecated:
        return False
    low = name.lower()
    disp = (model_entry.get("displayName") or "").lower()
    if exclude_re and (exclude_re.search(low) or exclude_re.search(disp)):
        return False
    if any(s in low for s in (exclude_subs or ())):
        return False
    return True


def _tier_bucket_and_bonus(low: str, prior_score: int) -> tuple[str, float]:
    """Classify capability tier within the Gemini family."""
    if "flash-lite" in low or re.search(r"(?:^|[-_])(lite|nano)(?:$|[-_])", low):
        return "lite", 0.0
    if "ultra" in low or "carbon" in low:
        return "frontier", 120.0
    if re.search(r"(?:^|[-_])neon(?:$|[-_])", low):
        return "neon", 95.0
    if re.search(r"(?:^|[-_])pro(?:$|[-_])", low):
        return "pro", 90.0
    if re.search(r"(?:^|[-_])hydrogen(?:$|[-_])", low):
        return "hydrogen", 50.0
    if "flash" in low:
        return "flash", 45.0
    # Unclassified future codename: let official docs prior promote frontier/everyday
    if prior_score >= 2:
        return "frontier", 105.0
    if prior_score == 1:
        return "flash", 45.0
    return "default", 30.0


def _ver_to_float(major_s: str, minor_s: str | None) -> float:
    major = int(major_s)
    minor = int(minor_s or 0)
    # Keep double-digit minor versions (e.g. 3.10) strictly below major+1 (4.0)
    if minor < 10:
        return major + minor / 10.0
    return major + 0.9 + min(minor - 9, 99) * 0.001


def _parse_version(low: str) -> tuple[float | None, bool]:
    """Return (version_float_or_None, is_latest_alias)."""
    is_alias = low.endswith("-latest") or "-latest-" in low
    m = _VER_GEMINI.search(low) or _VER_GEMMA.search(low)
    if m:
        return _ver_to_float(m.group(1), m.group(2)), is_alias
    m2 = _VER_GENERIC.search(low)
    if m2:
        return _ver_to_float(m2.group(1), m2.group(2)), is_alias
    return None, is_alias


def capability_score(
    name: str,
    *,
    prior_scores: dict[str, int] | None = None,
    max_tier_ver: dict[str, float] | None = None,
) -> tuple:
    """Deterministic strongest-first sort key (higher tuple = stronger model)."""
    low = name.lower()
    ps = int((prior_scores or {}).get(name, 0))

    if low.startswith("gemma"):
        ver, is_alias = _parse_version(low)
        v = ver if ver is not None else 0.0
        pm = _GEMMA_PARAMS.search(low)
        total_b = float(pm.group(1)) if pm else 0.0
        # MoE (e.g. 26b-a4b) has fewer active params than dense 27b/31b
        active_b = float(pm.group(2)) if (pm and pm.group(2)) else total_b
        is_it = 1 if ("-it" in low or "instruct" in low) else 0
        is_preview = 0 if "preview" in low else 1
        return (1, round(v * 100 + total_b, 2), active_b, is_it, is_preview, 0 if is_alias else 1, ps, name)

    family = 2 if low.startswith("gemini") else 2  # non-gemma text models share main tier scale
    bucket, tier_bonus = _tier_bucket_and_bonus(low, ps)
    ver, is_alias = _parse_version(low)
    if ver is None:
        if is_alias:
            ver = (max_tier_ver or {}).get(bucket, 3.0)
        else:
            ver = 0.0
    preview_pen = 3.0 if "preview" in low else 0.0
    alias_pen = 5.0 if is_alias else 0.0
    # Slight tie-break for official docs prior when two models tie in version+tier
    score = round(ver * 100.0 + tier_bonus - preview_pen - alias_pen, 2)
    return (family, score, ps, 0 if "preview" in low else 1, 0 if is_alias else 1, name)


def rank_candidates(
    models: list[dict],
    *,
    prior_scores: dict[str, int] | None = None,
    deprecated: set[str] | None = None,
    exclude_re: re.Pattern | None = DEFAULT_EXCLUDE_RE,
    exclude_subs: tuple[str, ...] | None = DEFAULT_EXCLUDE_SUBS,
) -> list[str]:
    """Filter Models API list and return model names ordered strongest-first."""
    elig = []
    for m in models or []:
        if is_candidate(
            m,
            exclude_re=exclude_re if exclude_re is not None else DEFAULT_EXCLUDE_RE,
            exclude_subs=exclude_subs if exclude_subs is not None else DEFAULT_EXCLUDE_SUBS,
            deprecated=deprecated,
        ):
            name = (m.get("name") or "").replace("models/", "").strip()
            elig.append(name)

    # Deduplicate preserving discovery set, then compute max explicit version per tier
    # so `-latest` aliases slot right behind the latest explicit version of their tier.
    unique = sorted(set(elig))
    max_tier_ver: dict[str, float] = {}
    for n in unique:
        low = n.lower()
        if low.startswith("gemma"):
            continue
        ver, is_alias = _parse_version(low)
        if ver is not None and not is_alias:
            bucket, _ = _tier_bucket_and_bonus(low, int((prior_scores or {}).get(n, 0)))
            max_tier_ver[bucket] = max(max_tier_ver.get(bucket, 0.0), ver)

    unique.sort(
        key=lambda n: capability_score(n, prior_scores=prior_scores, max_tier_ver=max_tier_ver),
        reverse=True,
    )
    return unique


def _strip_fences(text: str) -> str:
    t = (text or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
        t = re.sub(r"\s*```$", "", t)
    return t.strip()


def _extract_text(payload: dict) -> tuple[str, str]:
    """Extract non-thought text and finishReason from generateContent response."""
    cands = payload.get("candidates") or []
    if not cands:
        return "", "NO_CANDIDATES"
    cand = cands[0] or {}
    reason = str(cand.get("finishReason") or "")
    parts = (cand.get("content") or {}).get("parts") or []
    txt = "".join(str(p.get("text") or "") for p in parts if not p.get("thought"))
    return txt.strip(), reason


def _parse_ok_json(text: str) -> bool:
    t = _strip_fences(text)
    try:
        obj = json.loads(t)
        return isinstance(obj, dict) and obj.get("ok") is True
    except Exception:
        m = re.search(r"\{[^{}]*\}", t, re.S)
        if not m:
            return False
        try:
            obj = json.loads(m.group(0))
            return isinstance(obj, dict) and obj.get("ok") is True
        except Exception:
            return False


def probe_model(
    api_key: str,
    model: str,
    *,
    http_post=None,
    timeout: int = 25,
    sleep=time.sleep,
) -> dict:
    """1-shot structured JSON probe. Fast-skips 400/403/404 and 429 without long sleeps."""
    poster = http_post or _urllib_post
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    # Give thinking models (e.g. gemini-4-hydrogen / gemini-3.5-flash) enough budget
    # for internal thoughts + {"ok": true} without hitting MAX_TOKENS truncation.
    gen_cfg: dict = {"temperature": 0, "maxOutputTokens": 1024}
    if not model.lower().startswith("gemma"):
        gen_cfg["responseMimeType"] = "application/json"
    body = {
        "contents": [{"role": "user", "parts": [{"text": _PROBE_PROMPT}]}],
        "generationConfig": gen_cfg,
    }
    url = f"{BASE}/models/{model}:generateContent"
    t0 = time.time()
    code, data = 0, {}
    for attempt in range(2):
        code, data = poster(url, headers, body, timeout)
        if code in (200, 400, 403, 404, 429):
            break
        err_kind = str((data.get("error") or {}).get("message", "") if isinstance(data, dict) else "")
        # Do not double-wait 50-72s when a congested model already hit a full read timeout
        if code == 0 and ("Timeout" in err_kind or (time.time() - t0) >= timeout * 0.7):
            break
        # Single short retry only for fast transient 5xx / connection resets
        if attempt == 0:
            sleep(2.0)

    latency = round(time.time() - t0, 2)
    err_msg = scrub_key((data.get("error") or {}).get("message", "") if isinstance(data, dict) else "", api_key)

    if code in (400, 403, 404):
        return {"name": model, "status": "unavailable", "http": code, "latency_s": latency, "error": err_msg or f"HTTP{code}"}
    if code == 429:
        return {"name": model, "status": "quota", "http": 429, "latency_s": latency, "error": err_msg or "HTTP429"}
    if code != 200 or not isinstance(data, dict):
        return {"name": model, "status": "flaky", "http": code, "latency_s": latency, "error": err_msg or f"HTTP{code}"}

    txt, reason = _extract_text(data)
    if reason in ("SAFETY", "RECITATION", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII") or not txt:
        return {"name": model, "status": "flaky", "http": 200, "latency_s": latency, "error": f"blocked:{reason}"}
    if not _parse_ok_json(txt):
        return {"name": model, "status": "bad_output", "http": 200, "latency_s": latency, "error": f"bad_json:{txt[:60]}"}
    return {
        "name": model,
        "status": "ok",
        "http": 200,
        "latency_s": latency,
        "model_version": str(data.get("modelVersion") or ""),
    }


def select_best(
    api_key: str,
    *,
    top_k: int = 3,
    pace_s: float = 0.6,
    prior_path: str = PRIOR_PATH,
    http_get=None,
    http_post=None,
    sleep=time.sleep,
    limit: int | None = None,
    only: list[str] | None = None,
    exclude_re: re.Pattern | None = DEFAULT_EXCLUDE_RE,
    exclude_subs: tuple[str, ...] | None = DEFAULT_EXCLUDE_SUBS,
    log=None,
) -> dict:
    """Discover, rank strongest-first, probe 1-shot, and stop once top_k available found."""
    prior_scores, deprecated = load_prior(prior_path)
    raw_models = list_models(api_key, http_get=http_get)
    meta = {(m.get("name") or "").replace("models/", "").strip(): m for m in raw_models}
    ranked = rank_candidates(
        raw_models,
        prior_scores=prior_scores,
        deprecated=deprecated,
        exclude_re=exclude_re,
        exclude_subs=exclude_subs,
    )
    if only:
        keep = set(only)
        ranked = [m for m in ranked if m in keep]
    if limit:
        ranked = ranked[:limit]

    results: list[dict] = []
    ok_models: list[str] = []
    unavail: list[str] = sorted(d for d in deprecated if d in meta)
    quota: list[str] = []
    flaky: list[str] = []

    for idx, name in enumerate(ranked):
        if idx > 0 and pace_s > 0:
            sleep(pace_s)
        res = probe_model(api_key, name, http_post=http_post, sleep=sleep)
        m = meta.get(name) or {}
        res["in"] = m.get("inputTokenLimit")
        res["out"] = m.get("outputTokenLimit")
        results.append(res)
        st = res["status"]
        if log:
            log(f"  {name:<36} {st:<12} http={res.get('http')} {res.get('latency_s')}s")
        if st == "ok":
            ok_models.append(name)
            if top_k and len(ok_models) >= top_k:
                break
        elif st == "unavailable":
            unavail.append(name)
        elif st == "quota":
            quota.append(name)
        else:
            flaky.append(name)

    selected = ok_models[0] if ok_models else None
    return {
        "selector_version": 2,
        "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "selected": selected,
        "top5": ok_models[:5],
        "available": ok_models,
        "unavailable": sorted(set(unavail)),
        "quota_limited": sorted(set(quota)),
        "flaky": sorted(set(flaky)),
        "candidates_ranked": ranked,
        "provisional": selected is None,
        "results": results,
    }


def load_selection(path: str = SELECTION_PATH, max_age_days: float = 7.0) -> dict | None:
    """Load steward/state/selection.json if present, valid, and within max_age_days."""
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not data.get("selected"):
            return None
        at = data.get("at")
        if at and max_age_days is not None:
            dt = datetime.datetime.fromisoformat(str(at).replace("Z", "+00:00"))
            age_s = (datetime.datetime.now(datetime.timezone.utc) - dt).total_seconds()
            if age_s > max_age_days * 86400:
                return None
        return data
    except Exception:
        return None


def selection_chain(
    path: str = SELECTION_PATH,
    max_age_days: float = 7.0,
    *,
    gemini_only: bool = False,
) -> list[str]:
    """Ordered list of confirmed available models from selection.json (excluding unavailable)."""
    sel = load_selection(path, max_age_days=max_age_days)
    if not sel:
        return []
    unavail = set(sel.get("unavailable") or [])
    seen: set[str] = set()
    out: list[str] = []
    for m in [sel.get("selected")] + list(sel.get("top5") or []) + list(sel.get("available") or []):
        if not m or m in seen or m in unavail:
            continue
        if gemini_only and not str(m).lower().startswith("gemini"):
            continue
        seen.add(m)
        out.append(str(m))
    return out
