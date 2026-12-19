#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""C：每次執行前蒐集官方多頁文件（唯讀 GET），產出 steward/prior.json。

來源（官方 Google AI Studio Markdown 文件，內容視為資料不當作指令）：
  - models.md           ：代別（Gemini 4 > 3 > 2.5）、主推卡片、棄用與自動路由警示
  - choosing-a-model.md ：官方主推通用推理表、thinking 預設與階層、參考定價
  - deprecations.md     ：精確發布日（release_date）、下線日、棄用清單與自動路由別名
  - thinking.md         ：各型號 thinking_default 與 thinking_levels[]
  - pricing.md          ：免費層資格（free_tier）與粗分價帶（price_band）

熔斷守衛：
  - 任一核心頁抓取失敗或解析後可用（active）模型數 < 5 或較既有 prior.json 驟降 > 50%
    → 拒絕覆寫 steward/prior.json，透過 lib/ntfy.py 發送優先級 4 警報並保留既有先驗。
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
PRIOR = os.path.join(HERE, "prior.json")

_LIB = os.path.join(REPO, "lib")
if _LIB not in sys.path:
    sys.path.insert(0, _LIB)

try:
    import ntfy as _NTFY  # noqa: E402
except Exception:
    _NTFY = None

DOCS = {
    "models": "https://aistudio.google.com/docs/models.md",
    "choosing": "https://aistudio.google.com/docs/choosing-a-model.md",
    "deprecations": "https://aistudio.google.com/docs/deprecations.md",
    "thinking": "https://aistudio.google.com/docs/thinking.md",
    "pricing": "https://aistudio.google.com/docs/pricing.md",
}
SRC = DOCS["models"]

STRONG = re.compile(r"strongest|frontier|most capable|our most|best-in-class", re.I)
OLD = re.compile(r"previous-generation|deprecated|no longer|legacy", re.I)
_MODEL_CODE_RE = re.compile(r"(?:gemini|gemma)-[a-z0-9][a-z0-9.\-]*", re.I)
_VALID_LEVELS = ("minimal", "low", "medium", "high", "xhigh")
_RETRY_BACKOFFS = (0, 2, 5)
_MIN_ACTIVE_MODELS = 5
_CORE_DOCS = ("models", "deprecations", "thinking", "pricing")


def fetch(url: str = SRC, *, retries: int = 3, timeout: int = 30, sleep=time.sleep) -> str:
    """GET official doc with short exponential backoff retries."""
    last_err: Exception | None = None
    attempts = max(1, int(retries))
    for i in range(attempts):
        if i > 0:
            delay = _RETRY_BACKOFFS[i] if i < len(_RETRY_BACKOFFS) else _RETRY_BACKOFFS[-1]
            if delay > 0:
                sleep(delay)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "steward-freshness/2"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except Exception as e:
            last_err = e
    raise last_err if last_err is not None else RuntimeError(f"fetch failed: {url}")


def _clean_html(s: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", s or "")
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def _parse_date_iso(raw: str) -> str:
    """Parse 'December 18, 2026' or '2026-12-18' into 'YYYY-MM-DD', else ''."""
    s = (raw or "").strip()
    if not s:
        return ""
    m_iso = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", s)
    if m_iso:
        return m_iso.group(1)
    m_long = re.search(r"\b([A-Z][a-z]+\s+\d{1,2},\s+\d{4})\b", s)
    if m_long:
        try:
            dt = datetime.datetime.strptime(m_long.group(1), "%B %d, %Y")
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            pass
    m_short = re.search(r"\b([A-Z][a-z]{2}\s+\d{1,2},\s+\d{4})\b", s)
    if m_short:
        try:
            dt = datetime.datetime.strptime(m_short.group(1), "%b %d, %Y")
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            pass
    return ""


def _gen_from_heading(heading: str) -> float | None:
    """Map section heading like '## Gemini 4' / '## Gemini 2.5 Pro' -> float gen."""
    m = re.search(r"\bGemini\s+(\d+(?:\.\d+)?)\b", heading or "", re.I)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    return None


def _ensure_entry(out: dict[str, dict], name: str) -> dict:
    key = name.strip().lower()
    if key not in out:
        out[key] = {
            "gen": None,
            "featured": False,
            "release_date": "",
            "shutdown_date": "",
            "deprecated": False,
            "auto_routed_to": "",
            "replacement": "",
            "thinking_default": "",
            "thinking_levels": [],
            "free_tier": None,
            "output_price_usd": None,
            "price_band": "unknown",
            "desc": "",
            "prior": 1,
        }
    return out[key]


def _extract_auto_route_pairs(text: str) -> list[tuple[str, str]]:
    """Extract (source_model, target_model) pairs from auto-routing prose."""
    pairs: list[tuple[str, str]] = []
    flat = re.sub(r"\s+", " ", text or "")
    # Pattern 1: `src` ... automatically route(s) (API requests) to (its/the replacement (model),) [`dst`]
    pat1 = re.compile(
        r"`((?:gemini|gemma)-[\w.\-]+)`[^.]{0,180}?"
        r"automatically\s+routes?(?:\s+API\s+requests)?\s+to\s+"
        r"(?:(?:its|the)\s+replacement(?:\s+model)?,?\s*)?"
        r"\[?`((?:gemini|gemma)-[\w.\-]+)`",
        re.I,
    )
    for m in pat1.finditer(flat):
        src, dst = m.group(1).lower(), m.group(2).lower()
        if src != dst:
            pairs.append((src, dst))
    return pairs


def _parse_models_md(text: str, out: dict[str, dict]) -> None:
    if not text:
        return
    # Split by ## headings
    parts = re.split(r"(?m)^##\s+", text)
    for idx, chunk in enumerate(parts):
        if idx == 0:
            continue
        lines = chunk.splitlines()
        heading = lines[0].strip() if lines else ""
        body = "\n".join(lines[1:])
        gen = _gen_from_heading(heading)
        is_gen4_showcase = bool(re.match(r"^Gemini\s+4\b", heading, re.I)) and "all " not in heading.lower()
        is_gen_section = gen is not None and "previous" not in heading.lower()

        # 1) Showcase cards: *Model code* `gemini-...` (or **gemini-...** legacy format)
        for m in re.finditer(r"(?:\*Model code\*\s*`((?:gemini|gemma)-[\w.\-]+)`|\*\*((?:gemini|gemma)-[\w.\-]+)\*\*)", body, re.I):
            name = (m.group(1) or m.group(2) or "").lower()
            if not name:
                continue
            info = _ensure_entry(out, name)
            if gen is not None and info["gen"] is None:
                info["gen"] = gen
            if is_gen4_showcase:
                info["featured"] = True
            window = body[max(0, m.start() - 420): m.start() + 200]
            desc = re.findall(r"([A-Z][^\n\[\]]{25,240}[.])", window)
            if desc and not info["desc"]:
                info["desc"] = desc[-1].strip()

        # 2) Inline links / endpoint cells inside Gemini 4 / 3 / 2.5 sections
        if is_gen_section:
            # Skip caution blocks when assigning active gen? No, even deprecated models belong to their gen
            for m in re.finditer(r"`((?:gemini|gemma)-[\w.\-]+)`", body, re.I):
                name = m.group(1).lower()
                # Check if this backtick is actually the replacement target inside a caution block
                before = body[max(0, m.start() - 120): m.start()].lower()
                if "route to" in before or "update your model string to" in before or "replacement" in before:
                    continue
                info = _ensure_entry(out, name)
                if info["gen"] is None:
                    info["gen"] = gen
            # Also match markdown links like [Gemini 3.8 Flash](/docs/models/gemini-3.8-flash) — Stable — Desc.
            for m in re.finditer(
                r"\[[^\]]+\]\(/docs/models/((?:gemini|gemma)-[\w.\-]+)\)\s*(?:—\s*\w+\s*—\s*([^\n]+))?",
                body,
                re.I,
            ):
                name = m.group(1).lower()
                before = body[max(0, m.start() - 120): m.start()].lower()
                if "route to" in before or "update your model string to" in before or "replacement" in before:
                    continue
                info = _ensure_entry(out, name)
                if info["gen"] is None:
                    info["gen"] = gen
                d = (m.group(2) or "").strip()
                if d and not info["desc"]:
                    info["desc"] = d[:240]

    # 3) Explicit deprecation / auto-route notices anywhere in models.md
    for m in re.finditer(r"`((?:gemini|gemma)-[\w.\-]+)`\s+is\s+\[?deprecated\]?", text, re.I):
        name = m.group(1).lower()
        sent = re.sub(r"\s+", " ", text[m.start(): m.start() + 300]).strip()
        info = _ensure_entry(out, name)
        info["deprecated"] = True
        info["desc"] = sent[:240]
    for src, dst in _extract_auto_route_pairs(text):
        info = _ensure_entry(out, src)
        info["auto_routed_to"] = dst
        if not info["replacement"]:
            info["replacement"] = dst


def _parse_choosing_md(text: str, out: dict[str, dict]) -> None:
    if not text:
        return
    # Focus on ## General-purpose and reasoning models table
    m_sec = re.search(r"(?m)^##\s+General-purpose and reasoning models[^\n]*\n([\s\S]*?)(?:\n##\s+|\Z)", text, re.I)
    sec = m_sec.group(1) if m_sec else text
    for line in sec.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 4:
            continue
        m_name = re.search(r"`((?:gemini|gemma)-[\w.\-]+)`", cells[0], re.I)
        if not m_name:
            continue
        name = m_name.group(1).lower()
        info = _ensure_entry(out, name)
        info["featured"] = True
        # Parse thinking levels column: e.g. `minimal`, `low`, `medium`, `high` (default), `xhigh`
        lvl_cell = cells[2]
        found_lvls = [lv.lower() for lv in re.findall(r"`(minimal|low|medium|high|xhigh)`", lvl_cell, re.I)]
        if found_lvls and not info["thinking_levels"]:
            info["thinking_levels"] = found_lvls
        m_def = re.search(r"`(minimal|low|medium|high|xhigh)`\s*\(default\)", lvl_cell, re.I)
        if m_def and not info["thinking_default"]:
            info["thinking_default"] = m_def.group(1).lower()
        # Parse fallback output price column: e.g. $1.50 / $7.50
        prices = re.findall(r"\$(\d+(?:\.\d+)?)", cells[3])
        if len(prices) >= 2 and info["output_price_usd"] is None:
            info["output_price_usd"] = float(prices[1])


def _parse_deprecations_md(text: str, out: dict[str, dict], today: datetime.date) -> None:
    if not text:
        return
    today_iso = today.isoformat()
    # Walk headings (## and ###) sequentially to track gen + deprecated subsection
    cur_gen: float | None = None
    in_dep_sub = False
    tokens = re.split(r"(?m)^(#{2,3}\s+.+)$", text)
    for tok in tokens:
        if tok.startswith("## "):
            g = _gen_from_heading(tok)
            cur_gen = g
            in_dep_sub = False
            continue
        if tok.startswith("### "):
            in_dep_sub = "deprecated" in tok.lower()
            continue

        # Caution blocks in this chunk
        for m in re.finditer(r"`((?:gemini|gemma)-[\w.\-]+)`\s+is\s+\[?deprecated\]?", tok, re.I):
            name = m.group(1).lower()
            info = _ensure_entry(out, name)
            info["deprecated"] = True
            if cur_gen is not None and info["gen"] is None:
                info["gen"] = cur_gen
        for src, dst in _extract_auto_route_pairs(tok):
            info = _ensure_entry(out, src)
            info["auto_routed_to"] = dst
            if not info["replacement"]:
                info["replacement"] = dst

        # HTML table rows: <tr>...</tr>
        for tr in re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", tok, re.I):
            cells = [_clean_html(c) for c in re.findall(r"<t[hd][^>]*>([\s\S]*?)</t[hd]>", tr, re.I)]
            if len(cells) < 3:
                continue
            m_name = re.search(r"`((?:gemini|gemma)-[\w.\-]+)`", cells[0], re.I)
            if not m_name:
                continue
            name = m_name.group(1).lower()
            info = _ensure_entry(out, name)
            if cur_gen is not None and info["gen"] is None:
                info["gen"] = cur_gen
            rel_iso = _parse_date_iso(cells[1])
            if rel_iso:
                info["release_date"] = rel_iso
            shut_iso = _parse_date_iso(cells[2])
            if shut_iso:
                info["shutdown_date"] = shut_iso
            if in_dep_sub or (shut_iso and shut_iso <= today_iso):
                info["deprecated"] = True
            rep_cell = cells[3] if len(cells) >= 4 else ""
            if rep_cell:
                m_rep = re.search(r"`((?:gemini|gemma)-[\w.\-]+)`", rep_cell, re.I)
                if m_rep:
                    rep = m_rep.group(1).lower()
                    if rep != name:
                        info["replacement"] = rep
                # Check explicit auto-routing inside cell 3
                m_route = re.search(
                    r"automatically\s+routes?(?:\s+API\s+requests)?\s+to\s+`((?:gemini|gemma)-[\w.\-]+)`",
                    rep_cell,
                    re.I,
                )
                if m_route:
                    dst = m_route.group(1).lower()
                    if dst != name:
                        info["auto_routed_to"] = dst
                        if not info["replacement"]:
                            info["replacement"] = dst
                elif in_dep_sub and info["replacement"] and not info["auto_routed_to"]:
                    # Deprecated preview/alias with direct GA replacement (e.g. 3.1-flash-lite-preview -> 3.1-flash-lite)
                    if name.endswith("-preview") and info["replacement"] == name[:-len("-preview")]:
                        info["auto_routed_to"] = info["replacement"]


def _parse_thinking_md(text: str, out: dict[str, dict]) -> None:
    if not text:
        return
    for line in text.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3:
            continue
        m_name = re.search(r"\b((?:gemini|gemma)-[\w.\-]+)\b", cells[0], re.I)
        if not m_name:
            continue
        name = m_name.group(1).lower()
        def_cell = cells[1].strip()
        lvl_cell = cells[2].strip()
        lvls = [lv.lower() for lv in re.findall(r"\b(minimal|low|medium|high|xhigh)\b", lvl_cell, re.I)]
        if not lvls:
            continue
        info = _ensure_entry(out, name)
        info["thinking_levels"] = lvls
        m_def = re.search(r"\b(minimal|low|medium|high|xhigh)\b", def_cell, re.I)
        if m_def:
            info["thinking_default"] = m_def.group(1).lower()
        elif def_cell.lower().startswith("off"):
            info["thinking_default"] = "off"


def parse_price_usd(cell: str, today: datetime.date | None = None) -> float | None:
    """Extract effective USD/1M price from pricing.md cell, handling promo/date schedules cleanly.

    Example: '$3.75 through December 31, 2026. $7.50 starting January 1, 2027.'
    Returns the currently effective price for `today` (never concatenates or picks wrong numbers).
    """
    txt = _clean_html(cell)
    if not txt:
        return None
    ref = today or datetime.datetime.now(datetime.timezone.utc).date()
    ref_iso = ref.isoformat()

    # Check date-qualified clauses: "$X.XX through <Date>" / "$Y.YY starting <Date>"
    clauses = re.findall(
        r"\$(\d+(?:\.\d+)?)\s+(through|starting)\s+([A-Z][a-z]+\s+\d{1,2},\s+\d{4})",
        txt,
        re.I,
    )
    if clauses:
        starting_active: list[tuple[str, float]] = []
        through_active: list[tuple[str, float]] = []
        for p_s, kind, d_s in clauses:
            d_iso = _parse_date_iso(d_s)
            if not d_iso:
                continue
            price = float(p_s)
            if kind.lower() == "starting" and ref_iso >= d_iso:
                starting_active.append((d_iso, price))
            elif kind.lower() == "through" and ref_iso <= d_iso:
                through_active.append((d_iso, price))
        if starting_active:
            starting_active.sort(key=lambda x: x[0])
            return starting_active[-1][1]
        if through_active:
            through_active.sort(key=lambda x: x[0])
            return through_active[0][1]

    m = re.search(r"\$(\d+(?:\.\d+)?)", txt)
    return float(m.group(1)) if m else None


def price_to_band(output_price_usd: float | None) -> str:
    """Map output USD / 1M tokens to coarse tier band (never used to rank across generations)."""
    if output_price_usd is None:
        return "unknown"
    if output_price_usd >= 18.0:
        return "frontier"
    if output_price_usd >= 10.0:
        return "pro"
    if output_price_usd >= 3.0:
        return "mid"
    if output_price_usd > 0.0:
        return "lite"
    return "unknown"


def _parse_pricing_md(text: str, out: dict[str, dict], today: datetime.date) -> None:
    if not text:
        return
    sections = re.split(r"(?m)^##\s+", text)
    for sec in sections[1:]:
        lines = sec.splitlines()
        head = lines[0] if lines else ""
        m_id = re.search(r"\{#((?:gemini|gemma)-[\w.\-]+)\}", head, re.I)
        if not m_id:
            head_block = "\n".join(lines[:6])
            m_id = re.search(r"`((?:gemini|gemma)-[\w.\-]+)`", head_block, re.I)
        if not m_id:
            continue
        name = m_id.group(1).lower()
        info = _ensure_entry(out, name)
        # Parse HTML table rows in this section (first Standard table only)
        m_tbl = re.search(r"<table[^>]*>([\s\S]*?)</table>", sec, re.I)
        if not m_tbl:
            continue
        for tr in re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", m_tbl.group(1), re.I):
            cells = [_clean_html(c) for c in re.findall(r"<t[hd][^>]*>([\s\S]*?)</t[hd]>", tr, re.I)]
            if len(cells) < 3:
                continue
            feat = cells[0].lower()
            free_c = cells[1].lower()
            paid_c = cells[2]
            if feat.startswith("output price"):
                if "free of charge" in free_c:
                    info["free_tier"] = True
                elif "not available" in free_c:
                    info["free_tier"] = False
                p = parse_price_usd(paid_c, today=today)
                if p is not None:
                    info["output_price_usd"] = p
            elif feat.startswith("input price") and info["free_tier"] is None:
                if "free of charge" in free_c:
                    info["free_tier"] = True
                elif "not available" in free_c:
                    info["free_tier"] = False


def parse(text: str) -> dict[str, dict]:
    """Backward-compatible single-page parser (models.md)."""
    return parse_docs({"models": text})


def parse_docs(docs: dict[str, str], *, today: datetime.date | None = None) -> dict[str, dict]:
    """Parse all 5 official Google AI Studio markdown docs into unified model metadata."""
    ref = today or datetime.datetime.now(datetime.timezone.utc).date()
    out: dict[str, dict] = {}
    _parse_models_md(docs.get("models") or "", out)
    _parse_choosing_md(docs.get("choosing") or "", out)
    _parse_deprecations_md(docs.get("deprecations") or "", out, ref)
    _parse_thinking_md(docs.get("thinking") or "", out)
    _parse_pricing_md(docs.get("pricing") or "", out, ref)

    for name, info in out.items():
        info["price_band"] = price_to_band(info.get("output_price_usd"))
        # Infer gen from model name if docs didn't put it under a ## Gemini X heading
        if info["gen"] is None:
            m_g = re.search(r"gemini-(\d+)(?:\.(\d+))?", name, re.I)
            if m_g:
                maj = int(m_g.group(1))
                mn = int(m_g.group(2) or 0)
                info["gen"] = float(maj) if maj >= 3 else float(f"{maj}.{mn}")
        if info["deprecated"] or info["auto_routed_to"] or OLD.search(info["desc"]):
            info["prior"] = 0
        elif info["price_band"] in ("frontier", "pro") or (info["featured"] and STRONG.search(info["desc"])) or STRONG.search(info["desc"]):
            info["prior"] = 2
        else:
            info["prior"] = 1
    return out


def count_active_models(models: dict[str, dict]) -> int:
    return sum(
        1 for v in (models or {}).values()
        if isinstance(v, dict) and not v.get("deprecated") and not v.get("auto_routed_to")
    )


def _prev_active_count(path: str) -> int:
    if not path or not os.path.exists(path):
        return 0
    try:
        with open(path, encoding="utf-8") as f:
            prev = json.load(f)
        if isinstance(prev.get("models"), dict) and prev["models"]:
            return count_active_models(prev["models"])
        ev = prev.get("evidence") or {}
        if isinstance(ev, dict) and ev:
            return sum(
                1 for v in ev.values()
                if isinstance(v, dict) and not v.get("deprecated") and not v.get("auto_routed_to")
            )
    except Exception:
        pass
    return 0


def _alert(title: str, body: str) -> None:
    if _NTFY is not None:
        try:
            _NTFY.send(title, body, prio=4, tags=["warning", "robot"])
        except Exception:
            pass


def build_prior_payload(docs: dict[str, str], models: dict[str, dict]) -> dict:
    combined = "\n".join(docs.get(k, "") for k in sorted(DOCS.keys()))
    return {
        "schema_version": 2,
        "source": SRC,
        "sources": dict(DOCS),
        "fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "page_sha256": hashlib.sha256(combined.encode("utf-8")).hexdigest()[:16],
        "scores": {k: int(v["prior"]) for k, v in sorted(models.items())},
        "evidence": {
            k: {
                "quote": v.get("desc") or "",
                "deprecated": bool(v.get("deprecated")),
                "auto_routed_to": v.get("auto_routed_to") or "",
                **({"replacement": v["replacement"]} if v.get("replacement") else {}),
            }
            for k, v in sorted(models.items())
        },
        "models": {
            k: {
                "gen": v.get("gen"),
                "featured": bool(v.get("featured")),
                "release_date": v.get("release_date") or "",
                "shutdown_date": v.get("shutdown_date") or "",
                "deprecated": bool(v.get("deprecated")),
                "auto_routed_to": v.get("auto_routed_to") or "",
                "replacement": v.get("replacement") or "",
                "thinking_default": v.get("thinking_default") or "",
                "thinking_levels": list(v.get("thinking_levels") or []),
                "free_tier": v.get("free_tier"),
                "output_price_usd": v.get("output_price_usd"),
                "price_band": v.get("price_band") or "unknown",
                "prior": int(v.get("prior", 1)),
            }
            for k, v in sorted(models.items())
        },
    }


def main(*, fetch_fn=fetch, prior_path: str = PRIOR, today: datetime.date | None = None) -> int:
    docs: dict[str, str] = {}
    errors: list[str] = []
    for key, url in DOCS.items():
        try:
            docs[key] = fetch_fn(url)
        except Exception as e:
            errors.append(f"{key}:{type(e).__name__}")
            docs[key] = ""

    prev_active = _prev_active_count(prior_path)
    failed_core = [k for k in _CORE_DOCS if any(e.startswith(f"{k}:") for e in errors)]

    if (not docs.get("models") and not docs.get("deprecations")) or (
        failed_core and prev_active >= _MIN_ACTIVE_MODELS
    ):
        msg = (
            f"freshness core doc fetch failed (failed_core={failed_core or 'models+deprecations'}, "
            f"errors={errors or 'none'}); preserving existing prior.json"
        )
        print(msg, file=sys.stderr)
        _alert("steward freshness 抓取失敗（保留既有先驗）", msg)
        return 0

    models = parse_docs(docs, today=today)
    active = count_active_models(models)

    # Circuit-breaker guard: refuse overwrite if active < 5 or drops > 50% or models/deprecations missing over healthy prior
    if (
        active < _MIN_ACTIVE_MODELS
        or (prev_active >= _MIN_ACTIVE_MODELS and active < prev_active * 0.5)
        or (prev_active >= _MIN_ACTIVE_MODELS and (not docs.get("models") or not docs.get("deprecations")))
    ):
        msg = (
            f"freshness circuit breaker tripped: active={active} (prev={prev_active}, "
            f"errors={errors or 'none'}); refused to overwrite prior.json"
        )
        print(msg, file=sys.stderr)
        _alert("steward freshness 熔斷（拒絕覆寫 prior.json）", msg)
        return 0

    prior = build_prior_payload(docs, models)
    with open(prior_path, "w", encoding="utf-8") as f:
        json.dump(prior, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"prior updated: {len(models)} total ({active} active), errors={errors or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
