#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""podcast/fleet_engine.py — O(1) Centralized Multi-Show Fleet Engine (Phase 2B).

Reuses podcast/ob_update.py core media/RSS/slot/channel capabilities dynamically from
declarative shows/{lang}/{slug}/config.json without copying engine code or workflows.

Key invariants:
  - Transparently compatible with existing trail/done_{slug}.json & trail/{slug}* ledgers.
  - Daily mode defaults to --delta-only (scans only target/newest bucket, not full_scan=True).
  - Backfill mode enforces SLOTS_MODE=lease.
  - Per-show try/except isolation inside shard runs (one broken RSS never kills siblings).
  - Shards NEVER git push; modified per-show trail files are exported to --out-dir for
    downstream atomic merge + single commit-state writer.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import sys
import time
import traceback
import unicodedata

_PODCAST = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_PODCAST)
for _p in (_PODCAST, os.path.join(_REPO, "lib"), os.path.join(_REPO, "jobs")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    import media_core as MC  # noqa: E402
    ChannelWriteGuardError = MC.ChannelWriteGuardError
    assert_writable_channel = MC.assert_writable_channel
except ImportError:  # zero-pip plan / commit-state jobs (no requests installed)
    MC = None

    class ChannelWriteGuardError(RuntimeError):
        pass

    def assert_writable_channel(*args, **kwargs):
        import media_core as _mc
        return _mc.assert_writable_channel(*args, **kwargs)


def slugify_ascii(name: str) -> str:
    """NFKD diacritic-stripping ASCII slug fold (e.g. 'Español con Juan' -> 'espanol_con_juan')."""
    nfkd = unicodedata.normalize("NFKD", name or "")
    stripped = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "_", stripped.lower()).strip("_")


def norm_show_name(name: str) -> str:
    """Unicode-preserving title normalization (retains Spanish accents áéíóúüñ)."""
    nfc = unicodedata.normalize("NFC", name or "").lower()
    return re.sub(r"[\W_]+", " ", nfc, flags=re.UNICODE).strip()


def log(msg: str) -> None:
    print(f"[fleet-engine] {msg}", flush=True)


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


def _file_sha256(path: str) -> str:
    if not os.path.isfile(path):
        return ""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def show_trail_filenames(slug: str) -> list[str]:
    return [
        f"done_{slug}.json",
        f"{slug}-pit.json",
        f"{slug}_channel.json",
        f"{slug}_channels.json",
        f"{slug}_parts.jsonl",
        f"{slug}_binds.json",
        f"{slug}_group.json",
        f"{slug}_dirty.json",
        f"{slug}_repair.json",
        f"{slug}_sort.json",
    ]


def load_show_config(lang: str, slug: str, repo_root: str = _REPO) -> dict:
    lang_k = (lang or "en").strip().lower()
    slug_k = (slug or "").strip().lower()
    p = os.path.join(repo_root, "shows", lang_k, slug_k, "config.json")
    cfg = _rj(p)
    if not isinstance(cfg, dict):
        raise FileNotFoundError(f"show config not found or invalid: {p}")
    for req_k in ("slug", "name", "rss"):
        if not str(cfg.get(req_k) or "").strip():
            raise ValueError(f"show config missing required key {req_k!r}: {p}")
    cfg.setdefault("lang", lang_k)
    return cfg


def discover_shows(
    repo_root: str = _REPO,
    *,
    lang: str | None = None,
    engine: str | None = None,
    include_paused: bool = False,
) -> list[dict]:
    """Discover declarative show configs under shows/{lang}/{slug}/config.json."""
    out: list[dict] = []
    lang_f = (lang or "").strip().lower()
    if lang_f in ("", "all", "*"):
        lang_f = ""
    pattern = os.path.join(repo_root, "shows", "*", "*", "config.json")
    for path in sorted(glob.glob(pattern)):
        cfg = _rj(path)
        if not isinstance(cfg, dict):
            continue
        rel_parts = os.path.relpath(path, os.path.join(repo_root, "shows")).split(os.sep)
        cfg_lang = str(cfg.get("lang") or (rel_parts[0] if len(rel_parts) >= 3 else "en")).strip().lower()
        cfg_slug = str(cfg.get("slug") or (rel_parts[1] if len(rel_parts) >= 3 else "")).strip().lower()
        if not cfg_slug:
            continue
        if lang_f and cfg_lang != lang_f:
            continue
        if not include_paused and cfg.get("paused"):
            continue
        cfg_eng = str(cfg.get("engine") or "fleet_v2").strip().lower()
        if engine and cfg_eng != engine.strip().lower():
            continue
        rec = dict(cfg)
        rec["lang"] = cfg_lang
        rec["slug"] = cfg_slug
        rec["engine"] = cfg_eng
        rec["_path"] = path
        out.append(rec)
    out.sort(key=lambda x: (x["lang"], x["slug"]))
    return out


def _dedupe(seq: list[str]) -> list[str]:
    out = []
    for x in seq:
        s = (x or "").strip()
        if s and s not in out:
            out.append(s)
    return out


def configure_ob_engine(
    ob_mod,
    cfg: dict,
    *,
    mode: str = "daily",
    delta_only: bool = True,
    repo_root: str = _REPO,
) -> None:
    """Bind ob_update module globals cleanly to a declarative show config (zero code duplication)."""
    slug = str(cfg["slug"]).strip().lower()
    lang = str(cfg.get("lang") or "en").strip().lower()
    name = str(cfg["name"]).strip()
    short = str(cfg.get("short") or "").strip() or re.split(r"\s*(?:[:：|—–]| - )\s*", name)[0].strip() or name
    rss = str(cfg["rss"]).strip()
    default_desc_label = "精選西語原聲播客節目。" if lang == "es" else "精選英語原聲播客節目。"
    desc = str(cfg.get("desc") or "").strip() or f"{name}：{default_desc_label}"

    trail_dir = os.path.join(repo_root, "trail")
    os.makedirs(trail_dir, exist_ok=True)
    aud_dir = os.path.join(repo_root, "state", f"{slug}_audio")

    cands = _dedupe([
        short,
        name if ":" not in name else short,
        f"{short} Podcast",
        f"{short} Show",
        f"{short} Audio",
    ])

    is_backfill = (mode == "backfill")
    ob_mod.SHOW_FAMILY_OVERRIDE = slug
    if hasattr(ob_mod, "configure_lang"):
        ob_mod.configure_lang(lang)
    else:
        ob_mod.SHOW_LANG = lang
    ob_mod.CID_ENV_KEY = str(cfg.get("cid_env") or f"{slug.upper()}_CID")
    ob_mod.FEED = rss
    ob_mod.SERIES_NAME = name
    ob_mod.CH_NAME = short
    ob_mod.CH_NAME_CANDS = cands
    ob_mod.CH_DESC = desc
    ob_mod.OB_GROUP = name
    ob_mod.TRAIL = trail_dir
    ob_mod.LEDGER = os.path.join(trail_dir, f"done_{slug}.json")
    ob_mod.PIT = os.path.join(trail_dir, f"{slug}-pit.json")
    ob_mod.CHFILE = os.path.join(trail_dir, f"{slug}_channel.json")
    ob_mod.PARTS = os.path.join(trail_dir, f"{slug}_parts.jsonl")
    ob_mod.OBCHS = os.path.join(trail_dir, f"{slug}_channels.json")
    ob_mod.BINDS = os.path.join(trail_dir, f"{slug}_binds.json")
    ob_mod.OB_GANCHOR = os.path.join(trail_dir, f"{slug}_group.json")
    ob_mod.DIRTY_FILE = os.path.join(trail_dir, f"{slug}_dirty.json")
    ob_mod._REPAIR = os.path.join(trail_dir, f"{slug}_repair.json")
    ob_mod.MANAGED_CHANNELS_PATH = os.path.join(repo_root, "state", "managed_channels.json")
    ob_mod.RUN_STATUS_FILE = os.path.join(
        os.environ.get("TMPDIR", "/tmp"), f"{slug}_run_status.json"
    )
    ob_mod.AUD = aud_dir
    ob_mod.CH_CAP = int(cfg.get("bucket_capacity") or 100)
    ob_mod.DAYS_WINDOW = int(cfg.get("days_window") or 4)
    ob_mod.MAX_PER_RUN = int(cfg.get("max_per_run") or 2)
    ob_mod.BACKFILL = is_backfill
    ob_mod.BACKFILL_MAX = int(cfg.get("backfill_max") or 180)
    ob_mod.PAR_WORKERS = int(cfg.get("par_workers") or 3)
    ob_mod.TIME_BUDGET_MIN = int(cfg.get("time_budget_min") or 240)
    ob_mod.DELTA_ONLY = (bool(delta_only) and not is_backfill)
    ob_mod.DISABLE_GIT_PROGRESS = True

    # Reset per-show mutable caches so consecutive shows inside one shard never leak state/sessions
    ob_mod._T0 = time.time()
    ob_mod._THUMB["fid"] = ""
    ob_mod._THUMB["ts"] = 0.0
    ob_mod._EPART.clear()
    ob_mod._PART_DURS.clear()
    ob_mod._RELOGIN[0] = 0
    ob_mod._SESS_ACCT[0] = ""
    if hasattr(ob_mod, "_MAIN_CREDS"):
        ob_mod._MAIN_CREDS[0] = None
        ob_mod._MAIN_CREDS[1] = None
        ob_mod._MAIN_CREDS[2] = None
    if hasattr(ob_mod, "_ACCT_NTFY"):
        ob_mod._ACCT_NTFY[0] = False
    if hasattr(ob_mod, "SES") and hasattr(ob_mod.SES, "headers"):
        ob_mod.SES.headers.pop("Cookie", None)
    if hasattr(ob_mod, "_SES_GEN"):
        ob_mod._SES_GEN[0] += 1
    ob_mod._GIT_STATE["pending"] = 0
    ob_mod._GIT_STATE["last_ts"] = time.time()
    if hasattr(ob_mod, "_SLOT_CTRLS"):
        ob_mod._SLOT_CTRLS.clear()
    if hasattr(ob_mod, "_ACTIVE_LEASES"):
        ob_mod._ACTIVE_LEASES.clear()
    if hasattr(ob_mod, "_LEASE_RETRY_AFTER"):
        ob_mod._LEASE_RETRY_AFTER.clear()
    if is_backfill:
        os.environ["SLOTS_MODE"] = "lease"


def _dry_run_show(ob_mod, cfg: dict, *, mode: str, delta_only: bool, repo_root: str) -> dict:
    """Read-only shadow evaluation: validates config, ledger, RSS catalog, and delta target buckets."""
    slug = cfg["slug"]
    lang = cfg.get("lang") or "en"
    trail_dir = os.path.join(repo_root, "trail")
    ledger = _rj(os.path.join(trail_dir, f"done_{slug}.json"), {}) or {}
    pit_prev = _rj(os.path.join(trail_dir, f"{slug}-pit.json"), {}) or {}
    regs = [x for x in (_rj(os.path.join(trail_dir, f"{slug}_channels.json"), []) or []) if isinstance(x, dict) and x.get("cid")]
    ch_cap = int(cfg.get("bucket_capacity") or 100)
    days_win = int(cfg.get("days_window") or 4)
    max_per_run = int(cfg.get("max_per_run") or 2)
    bf_max = int(cfg.get("backfill_max") or 180)

    rss_ok = False
    rss_err = ""
    catalog = []
    dead = 0
    try:
        items = ob_mod.rss_items()
        catalog = [e for e in items if e.get("url")]
        dead = len(items) - len(catalog)
        for n, e in enumerate(sorted(catalog, key=lambda x: x["date"]), 1):
            e["num"] = n
        rss_ok = True
    except Exception as ex:
        rss_err = str(ex)[:160]

    todo = []
    if rss_ok:
        if mode == "backfill":
            pool = [e for e in catalog if e.get("guid") and e["guid"] not in ledger]
            pool.sort(key=lambda e: e["date"])
            todo = pool[:bf_max]
        else:
            now = time.time()
            pool = [
                e for e in catalog
                if e.get("guid") and e["guid"] not in ledger
                and (now - e["date"].timestamp()) < days_win * 86400
            ]
            pool.sort(key=lambda e: e["date"], reverse=True)
            todo = pool[:max_per_run]

    target_buckets = sorted({(e["num"] - 1) // ch_cap for e in todo})
    done_in_cat = sum(1 for e in catalog if e.get("guid") in ledger) if rss_ok else None
    true_missing = (len(catalog) - done_in_cat) if rss_ok else pit_prev.get("true_missing")

    return {
        "slug": slug,
        "lang": lang,
        "engine": cfg.get("engine") or "fleet_v2",
        "assigned_acct": cfg.get("assigned_acct") or "",
        "mode": mode,
        "delta_only": bool(delta_only) if mode == "daily" else False,
        "slots_mode": "lease" if mode == "backfill" else os.environ.get("SLOTS_MODE", "slot"),
        "dry_run": True,
        "status": "ok" if rss_ok else "error",
        "rss_ok": rss_ok,
        "error": rss_err,
        "bucket_capacity": ch_cap,
        "registered_buckets": len(regs),
        "target_buckets": target_buckets,
        "ledger_entries": len(ledger),
        "catalog_available": len(catalog) if rss_ok else pit_prev.get("official_available"),
        "dead_links": dead if rss_ok else pit_prev.get("dead_links"),
        "true_missing": true_missing,
        "todo_count": len(todo),
        "todo_preview": [f"{e['date']:%F} {e['title'][:50]}" for e in todo[:5]],
        "changed_files": [],
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def is_es_write_allowed(slug: str, pol: dict | None) -> tuple[bool, str]:
    """Enforce ES autonomy gate: shadow=refuse all, demo=allowlist only, canary/full=allow."""
    pipe = (pol or {}).get("pipeline") or {}
    es_auto = str(pipe.get("es_autonomy") or "shadow").strip().lower()
    slug_k = (slug or "").strip().lower()
    if es_auto == "shadow":
        return False, "REFUSED ES write: policies.pipeline.es_autonomy == 'shadow' (read-only)"
    if es_auto == "demo":
        allowlist = {
            str(x).strip().lower()
            for x in (pipe.get("es_demo_allowlist") or [])
            if str(x).strip()
        }
        if slug_k and slug_k in allowlist:
            return True, "demo-allowlisted"
        return (
            False,
            f"REFUSED ES write: slug {slug_k!r} not in policies.pipeline.es_demo_allowlist (es_autonomy='demo')",
        )
    if es_auto in ("canary", "full"):
        return True, es_auto
    return False, f"REFUSED ES write: unsupported policies.pipeline.es_autonomy={es_auto!r}"


def run_single_show(
    lang: str,
    slug: str,
    *,
    mode: str = "daily",
    delta_only: bool = True,
    dry_run: bool = False,
    out_dir: str | None = None,
    repo_root: str = _REPO,
) -> dict:
    """Execute one show inside try/except isolation; never raises on per-show failure."""
    t0 = time.time()
    _env_keys = ("SVC_USER", "SVC_PASS", "PODCAST_COOKIE", "SLOTS_MODE")
    _saved_env = {k: os.environ.get(k) for k in _env_keys}
    try:
        import ob_update as OB
        cfg = load_show_config(lang, slug, repo_root=repo_root)
        # ES autonomy write guard: shadow refuses all; demo allows ONLY policies.pipeline.es_demo_allowlist
        eff_lang = str(cfg.get("lang") or lang).strip().lower()
        if not dry_run and eff_lang == "es":
            pol_cur = _rj(os.path.join(repo_root, "policies", "policies.json"), {}) or {}
            allowed, reason = is_es_write_allowed(cfg.get("slug") or slug, pol_cur)
            if not allowed:
                raise ChannelWriteGuardError(reason)
        configure_ob_engine(OB, cfg, mode=mode, delta_only=delta_only, repo_root=repo_root)
        if dry_run:
            summary = _dry_run_show(OB, cfg, mode=mode, delta_only=delta_only, repo_root=repo_root)
        else:
            trail_dir = os.path.join(repo_root, "trail")
            tracked = show_trail_filenames(slug)
            before = {fn: _file_sha256(os.path.join(trail_dir, fn)) for fn in tracked}
            mc_path = os.path.join(repo_root, "state", "managed_channels.json")
            mc_before_sha = _file_sha256(mc_path)
            mc_before_data = _rj(mc_path, {"v": 1, "channels": {}, "groups": {}}) or {"v": 1, "channels": {}, "groups": {}}
            try:
                if os.path.isfile(OB.RUN_STATUS_FILE):
                    os.remove(OB.RUN_STATUS_FILE)
            except Exception:
                pass
            err_msg = ""
            status = "ok"
            try:
                OB.main()
            except SystemExit as se:
                code = se.code if isinstance(se.code, int) else (1 if se.code else 0)
                if code != 0:
                    status = "error"
                    err_msg = f"exit({code})"
            except Exception as ex:
                status = "error"
                err_msg = f"{type(ex).__name__}: {str(ex)[:180]}"
            changed = []
            for fn in tracked:
                src_p = os.path.join(trail_dir, fn)
                if _file_sha256(src_p) != before[fn] and os.path.isfile(src_p):
                    changed.append(f"trail/{fn}")
                    if out_dir:
                        dst_p = os.path.join(out_dir, "trail", fn)
                        os.makedirs(os.path.dirname(dst_p), exist_ok=True)
                        shutil.copy2(src_p, dst_p)
            if _file_sha256(mc_path) != mc_before_sha and os.path.isfile(mc_path):
                delta_mc = _extract_managed_channels_delta(mc_before_data, mc_path)
                if delta_mc["channels"] or delta_mc["groups"]:
                    changed.append("state/managed_channels.json")
                    if out_dir:
                        out_mc = os.path.join(out_dir, "state", "managed_channels.json")
                        _merge_managed_channels_dict(delta_mc, out_mc)
            pit_after = _rj(os.path.join(trail_dir, f"{slug}-pit.json"), {}) or {}
            run_st = _rj(OB.RUN_STATUS_FILE, {}) or {}
            summary = {
                "slug": slug,
                "lang": lang,
                "engine": cfg.get("engine") or "fleet_v2",
                "assigned_acct": cfg.get("assigned_acct") or "",
                "mode": mode,
                "delta_only": bool(delta_only) if mode == "daily" else False,
                "slots_mode": "lease" if mode == "backfill" else os.environ.get("SLOTS_MODE", "slot"),
                "dry_run": False,
                "status": status,
                "error": err_msg,
                "synced": int(run_st.get("synced") or 0),
                "failed": int(run_st.get("failed") or 0),
                "true_missing": pit_after.get("true_missing"),
                "pit_status": pit_after.get("status"),
                "changed_files": changed,
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
    except Exception as ex:
        summary = {
            "slug": slug,
            "lang": lang,
            "mode": mode,
            "dry_run": dry_run,
            "status": "error",
            "error": f"{type(ex).__name__}: {str(ex)[:200]}",
            "traceback": traceback.format_exc()[-400:],
            "changed_files": [],
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
    finally:
        for k, v in _saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    summary["elapsed_s"] = round(time.time() - t0, 2)
    if out_dir:
        _wj(os.path.join(out_dir, f"summary_{lang}_{slug}.json"), summary)
    log(
        f"[{lang}/{slug}] mode={mode} dry={dry_run} status={summary['status']} "
        f"elapsed={summary['elapsed_s']}s missing={summary.get('true_missing')} "
        f"changed={len(summary.get('changed_files') or [])}"
        + (f" err={summary['error'][:80]}" if summary.get("error") else "")
    )
    return summary


def run_shard(
    shows: list[dict],
    *,
    mode: str = "daily",
    delta_only: bool = True,
    dry_run: bool = False,
    out_dir: str | None = None,
    repo_root: str = _REPO,
) -> list[dict]:
    """Run a list of shows sequentially with strict per-show try/except isolation."""
    results = []
    for item in shows:
        lang = str(item.get("lang") or "en").strip().lower()
        slug = str(item.get("slug") or "").strip().lower()
        if not slug:
            continue
        res = run_single_show(
            lang,
            slug,
            mode=mode,
            delta_only=delta_only,
            dry_run=dry_run,
            out_dir=out_dir,
            repo_root=repo_root,
        )
        results.append(res)
    if out_dir:
        _wj(os.path.join(out_dir, "shard_results.json"), {"results": results, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    return results


def plan_daily_shards(
    *,
    repo_root: str = _REPO,
    max_shards: int = 6,
    dry_run: bool = False,
    lang: str = "all",
    slugs: list[str] | None = None,
) -> dict:
    """Build <= max_shards balanced matrix plan for fleet-daily.yml.

    - dry_run=False: includes active non-paused engine=='fleet_v2' shows.
    - dry_run=True: includes ALL active non-paused shows (incl. legacy) for shadow verification.
    """
    eng_filter = None if dry_run else "fleet_v2"
    shows = discover_shows(repo_root=repo_root, lang=lang, engine=eng_filter, include_paused=False)
    if not dry_run:
        pol = _rj(os.path.join(repo_root, "policies", "policies.json"), {}) or {}
        shows = [
            s for s in shows
            if s["lang"] != "es" or is_es_write_allowed(s["slug"], pol)[0]
        ]
    if slugs:
        want = {s.strip().lower() for s in slugs if s.strip()}
        shows = [s for s in shows if s["slug"] in want]
    if not shows:
        return {"has_work": False, "show_count": 0, "shards": []}
    k = max(1, min(int(max_shards), len(shows)))
    buckets: list[list[dict]] = [[] for _ in range(k)]
    for idx, sh in enumerate(shows):
        buckets[idx % k].append({"lang": sh["lang"], "slug": sh["slug"]})
    shards = [
        {"id": f"shard-{i + 1}", "shows": b}
        for i, b in enumerate(buckets)
        if b
    ]
    return {"has_work": bool(shards), "show_count": len(shows), "shards": shards}


def plan_backfill_jobs(
    *,
    repo_root: str = _REPO,
    acct_filter: str = "",
    slug_filter: str = "",
    lang: str = "all",
    dry_run: bool = False,
) -> dict:
    """Build per-account (<= 1 job/account) backfill matrix for fleet-backfill.yml."""
    eng_filter = None if (dry_run and slug_filter) else "fleet_v2"
    shows = discover_shows(repo_root=repo_root, lang=lang, engine=eng_filter, include_paused=False)
    pol = _rj(os.path.join(repo_root, "policies", "policies.json"), {}) or {}
    acct_st = _rj(os.path.join(repo_root, "state", "channel_accounts.json"), {}) or {}
    acct_f = (acct_filter or "").strip().lower()
    slug_f = (slug_filter or "").strip().lower()

    by_acct: dict[str, list[tuple[int, str, str]]] = {}
    for sh in shows:
        slug = sh["slug"]
        sh_lang = sh["lang"]
        if slug_f and slug != slug_f:
            continue
        if not dry_run and sh_lang == "es" and not is_es_write_allowed(slug, pol)[0]:
            continue
        pit = _rj(os.path.join(repo_root, "trail", f"{slug}-pit.json"))
        if isinstance(pit, dict):
            miss = pit.get("true_missing")
            if isinstance(miss, int) and not isinstance(miss, bool) and miss <= 0 and not (dry_run and slug_f):
                continue
            backlog = int(miss) if (isinstance(miss, int) and not isinstance(miss, bool) and miss > 0) else (0 if dry_run else 9999)
        else:
            backlog = 9999
        acct = str(sh.get("assigned_acct") or "").strip()
        if not acct:
            try:
                import fleet_conductor as FC
                acct = FC.resolve_ship_account(slug, repo_root, policies=pol, acct_state=acct_st)
            except Exception:
                acct = "fleet6591"
        if acct_f and acct.lower() != acct_f:
            continue
        by_acct.setdefault(acct, []).append((backlog, sh_lang, slug))

    jobs = []
    for acct in sorted(by_acct):
        ranked = sorted(by_acct[acct], key=lambda x: (-x[0], x[2]))
        backlog, lang, slug = ranked[0]
        jobs.append({"acct": acct, "lang": lang, "slug": slug, "true_missing": backlog})
    return {"has_work": bool(jobs), "jobs": jobs}


def _merge_trail_file(src_path: str, dst_path: str) -> bool:
    """Losslessly merge one artifact trail file into repo trail/ (zero ledger drop)."""
    fn = os.path.basename(dst_path)
    os.makedirs(os.path.dirname(dst_path) or ".", exist_ok=True)
    if fn.startswith("done_") and fn.endswith(".json"):
        cur = _rj(dst_path, {}) or {}
        inc = _rj(src_path, {}) or {}
        if isinstance(cur, dict) and isinstance(inc, dict):
            merged = dict(cur)
            merged.update(inc)
            if merged == cur:
                return False
            _wj(dst_path, merged)
            return True
    elif fn.endswith("_parts.jsonl"):
        seen = set()
        lines = []
        for p in (dst_path, src_path):
            if not os.path.isfile(p):
                continue
            with open(p, encoding="utf-8") as f:
                for raw in f:
                    raw_s = raw.strip()
                    if not raw_s:
                        continue
                    try:
                        j = json.loads(raw_s)
                        k = (j.get("guid"), j.get("part"), j.get("mid"))
                    except Exception:
                        k = raw_s
                    if k not in seen:
                        seen.add(k)
                        lines.append(raw_s)
        new_txt = ("\n".join(lines) + "\n") if lines else ""
        old_txt = open(dst_path, encoding="utf-8").read() if os.path.isfile(dst_path) else ""
        if new_txt == old_txt:
            return False
        with open(dst_path, "w", encoding="utf-8") as f:
            f.write(new_txt)
        return True
    elif fn.endswith("_channels.json"):
        cur = _rj(dst_path, []) or []
        inc = _rj(src_path, []) or []
        if isinstance(cur, list) and isinstance(inc, list):
            by_cid = {}
            for item in cur + inc:
                if isinstance(item, dict) and item.get("cid"):
                    by_cid[item["cid"]] = item
            merged = sorted(by_cid.values(), key=lambda x: (int(x.get("lo") or 0), str(x.get("cid") or "")))
            if merged == cur:
                return False
            _wj(dst_path, merged)
            return True
    elif fn.endswith("_binds.json"):
        cur = _rj(dst_path, []) or []
        inc = _rj(src_path, []) or []
        if isinstance(cur, list) and isinstance(inc, list):
            merged = sorted(set(cur) | set(inc))
            if merged == cur:
                return False
            _wj(dst_path, merged)
            return True
    elif fn.endswith("_dirty.json"):
        cur = _rj(dst_path, {}) or {}
        inc = _rj(src_path, {}) or {}
        if isinstance(cur, dict) and isinstance(inc, dict):
            if inc.get("sorted_at"):
                # Post-sort snapshot from show_sort.py authoritatively clears sorted CIDs
                merged = {
                    "cids": sorted(set(inc.get("cids") or [])),
                    "sorted_at": inc["sorted_at"],
                }
            else:
                merged_cids = sorted(set(cur.get("cids") or []) | set(inc.get("cids") or []))
                merged = {"cids": merged_cids, "at": inc.get("at") or cur.get("at") or ""}
            if merged == cur:
                return False
            _wj(dst_path, merged)
            return True

    # Default (pit, channel, group): atomic overwrite if content changed
    if _file_sha256(src_path) == _file_sha256(dst_path):
        return False
    shutil.copy2(src_path, dst_path)
    return True


_UUID36_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_MANAGED_NOTE = (
    "Canonical allowlist of fleet-managed channel and group IDs eligible for automated writes. "
    "Protected/personal IDs must never appear here."
)


def _parse_id_set(raw) -> set[str]:
    """Zero-dependency ID set parser (safe in zero-pip commit-state jobs where MC is None)."""
    if MC is not None and hasattr(MC, "parse_channel_id_set"):
        return MC.parse_channel_id_set(raw)
    out: set[str] = set()
    if raw is None:
        return out
    if isinstance(raw, (set, frozenset, list, tuple)):
        for item in raw:
            if isinstance(item, dict):
                for k in ("cid", "gid", "id", "uuid", "channel_id", "Id"):
                    v = str(item.get(k) or "").strip().lower()
                    if v:
                        out.add(v)
            else:
                v = str(item or "").strip().lower()
                if v:
                    out.add(v)
        return out
    if isinstance(raw, dict):
        for k in ("channel_ids", "managed_ids", "protected_ids", "ids", "channels", "groups"):
            sub = raw.get(k)
            if isinstance(sub, dict):
                for ck in sub.keys():
                    v = str(ck or "").strip().lower()
                    if v and not v.startswith("_"):
                        out.add(v)
            elif isinstance(sub, (list, set, tuple)):
                out |= _parse_id_set(sub)
        return out
    s = str(raw).strip()
    if not s:
        return out
    if s[0] in "[{":
        try:
            return _parse_id_set(json.loads(s))
        except Exception:
            pass
    for tok in re.split(r"[\s,;]+", s):
        t = tok.strip().strip('"').strip("'").lower()
        if t:
            out.add(t)
    return out


def _extract_managed_channels_delta(before_data: dict, after_path: str, *, protected_ids=None) -> dict:
    """Extract newly added/changed valid 36-char UUID entries from state/managed_channels.json."""
    prot = _parse_id_set(os.environ.get("PROTECTED_CHANNEL_IDS", "") if protected_ids is None else protected_ids)
    after_data = _rj(after_path, {}) or {}
    delta = {"v": 1, "channels": {}, "groups": {}}
    if not isinstance(after_data, dict):
        return delta
    for bucket in ("channels", "groups"):
        b_old_raw = before_data.get(bucket) if isinstance(before_data, dict) and isinstance(before_data.get(bucket), dict) else {}
        b_old = {str(ok or "").strip().lower(): ov for ok, ov in b_old_raw.items()}
        b_new = after_data.get(bucket) if isinstance(after_data.get(bucket), dict) else {}
        for raw_k, meta in sorted(b_new.items()):
            k = str(raw_k or "").strip().lower()
            if not _UUID36_RE.match(k) or k in prot:
                continue
            if k not in b_old or b_old.get(k) != meta:
                delta[bucket][k] = dict(meta) if isinstance(meta, dict) else {"name": str(meta or "")}
    return delta


def _merge_managed_channels_dict(inc: dict, dst_path: str, *, protected_ids=None) -> bool:
    """Deterministically merge valid 36-char UUIDs into managed_channels.json, strictly excluding PROTECTED_CHANNEL_IDS."""
    if not isinstance(inc, dict):
        return False
    prot = _parse_id_set(os.environ.get("PROTECTED_CHANNEL_IDS", "") if protected_ids is None else protected_ids)
    cur = _rj(dst_path)
    if not isinstance(cur, dict):
        cur = {"v": 1, "note": _MANAGED_NOTE, "channels": {}, "groups": {}}
    merged = {
        "v": cur.get("v", 1),
        "note": cur.get("note") or _MANAGED_NOTE,
        "channels": {},
        "groups": {},
    }
    for bucket in ("channels", "groups"):
        combined: dict[str, dict] = {}
        cur_sec = cur.get(bucket) if isinstance(cur.get(bucket), dict) else {}
        for raw_k, meta in cur_sec.items():
            k = str(raw_k or "").strip().lower()
            if _UUID36_RE.match(k) and k not in prot:
                combined[k] = dict(meta) if isinstance(meta, dict) else {"name": str(meta or "")}
        inc_sec = inc.get(bucket) if isinstance(inc.get(bucket), dict) else {}
        for raw_k, meta in inc_sec.items():
            k = str(raw_k or "").strip().lower()
            if not _UUID36_RE.match(k) or k in prot:
                continue
            if k not in combined:
                combined[k] = dict(meta) if isinstance(meta, dict) else {"name": str(meta or "")}
        merged[bucket] = {k: combined[k] for k in sorted(combined)}
    if os.path.isfile(dst_path) and merged == cur:
        return False
    os.makedirs(os.path.dirname(dst_path) or ".", exist_ok=True)
    with open(dst_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return True


def _merge_managed_channels_file(src_path: str, dst_path: str, *, protected_ids=None) -> bool:
    inc = _rj(src_path)
    return _merge_managed_channels_dict(inc, dst_path, protected_ids=protected_ids)


def merge_shard_artifacts(
    artifacts_dir: str,
    *,
    repo_root: str = _REPO,
    dry_run: bool = False,
    update_health: bool = True,
) -> dict:
    """Collect all shard artifacts, merge trail files + managed_channels atomically, and update state/fleet-health.json."""
    merged_files: list[str] = []
    summaries: list[dict] = []
    if artifacts_dir and os.path.isdir(artifacts_dir):
        for root_d, dirs, files in os.walk(artifacts_dir):
            dirs.sort()
            for fn in sorted(files):
                full_p = os.path.join(root_d, fn)
                if fn.startswith("summary_") and fn.endswith(".json"):
                    s = _rj(full_p)
                    if isinstance(s, dict):
                        summaries.append(s)
                elif os.path.basename(root_d) == "trail" and not dry_run:
                    dst_p = os.path.join(repo_root, "trail", fn)
                    if _merge_trail_file(full_p, dst_p):
                        merged_files.append(f"trail/{fn}")
                elif os.path.basename(root_d) == "state" and fn == "managed_channels.json" and not dry_run:
                    dst_p = os.path.join(repo_root, "state", "managed_channels.json")
                    if _merge_managed_channels_file(full_p, dst_p):
                        merged_files.append("state/managed_channels.json")

    if update_health and not dry_run and summaries:
        hp = os.path.join(repo_root, "state", "fleet-health.json")
        health = _rj(hp, {"v": 1, "shows": {}}) or {"v": 1, "shows": {}}
        shows_h = health.setdefault("shows", {})
        today_s = time.strftime("%Y-%m-%d", time.gmtime())
        for s in summaries:
            slug = str(s.get("slug") or "").strip()
            if not slug or s.get("dry_run"):
                continue
            ok = (s.get("status") == "ok")
            rec = shows_h.setdefault(slug, {"consec_daily_failures": 0, "daily_history": {}})
            if s.get("mode") == "daily":
                rec["consec_daily_failures"] = 0 if ok else (int(rec.get("consec_daily_failures") or 0) + 1)
                hist = rec.setdefault("daily_history", {})
                # A green run on today_s overrides an earlier transient failure on the same UTC date
                hist[today_s] = "green" if (ok or hist.get(today_s) == "green") else "fail"
                # Keep last 14 days
                for old_k in sorted(hist.keys())[:-14]:
                    hist.pop(old_k, None)
            rec["last_status"] = s.get("status")
            rec["last_at"] = s.get("at") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            if s.get("error"):
                rec["last_error"] = str(s["error"])[:180]
        health["commit_state_ok"] = True
        health["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        _wj(hp, health)
        merged_files.append("state/fleet-health.json")

    ok_cnt = sum(1 for s in summaries if s.get("status") == "ok")
    err_cnt = sum(1 for s in summaries if s.get("status") != "ok")
    return {
        "summaries_count": len(summaries),
        "ok_count": ok_cnt,
        "error_count": err_cnt,
        "merged_files": sorted(set(merged_files)),
        "summaries": summaries,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Centralized O(1) fleet engine (Phase 2B).")
    ap.add_argument("--lang", default="")
    ap.add_argument("--slug", default="")
    ap.add_argument("--shard-json", default="", help="JSON array of {lang, slug} entries for shard execution")
    ap.add_argument("--mode", choices=["daily", "backfill"], default="daily")
    ap.add_argument("--delta-only", action="store_true", default=None)
    ap.add_argument("--full-scan", action="store_true", default=False)
    ap.add_argument("--dry-run", action="store_true", default=False)
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--plan-daily", action="store_true")
    ap.add_argument("--plan-backfill", action="store_true")
    ap.add_argument("--max-shards", type=int, default=6)
    ap.add_argument("--slugs", default="", help="Optional comma-separated slug filter for --plan-daily")
    ap.add_argument("--acct", default="", help="Optional account filter for --plan-backfill")
    ap.add_argument("--merge-artifacts", default="", help="Directory containing downloaded shard artifacts")
    args = ap.parse_args(argv)

    if args.plan_daily:
        slug_list = [s.strip() for s in args.slugs.split(",") if s.strip()] if args.slugs else None
        plan = plan_daily_shards(
            max_shards=args.max_shards,
            dry_run=args.dry_run,
            lang=(args.lang or "all"),
            slugs=slug_list,
        )
        print(json.dumps(plan, ensure_ascii=False))
        return 0

    if args.plan_backfill:
        plan = plan_backfill_jobs(
            acct_filter=args.acct,
            slug_filter=args.slug,
            lang=(args.lang or "all"),
            dry_run=args.dry_run,
        )
        print(json.dumps(plan, ensure_ascii=False))
        return 0

    if args.merge_artifacts:
        res = merge_shard_artifacts(args.merge_artifacts, dry_run=args.dry_run)
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return 0

    delta_only = (not args.full_scan) if args.delta_only is None else bool(args.delta_only)
    out_dir = args.out_dir or None

    if args.shard_json:
        shows = json.loads(args.shard_json)
        results = run_shard(
            shows,
            mode=args.mode,
            delta_only=delta_only,
            dry_run=args.dry_run,
            out_dir=out_dir,
        )
        print(json.dumps({"results": results}, ensure_ascii=False, indent=1))
        # Per-show isolation: shard exits 0 unless EVERY show in a non-empty shard failed
        if results and all(r.get("status") != "ok" for r in results):
            return 1
        return 0

    if not args.slug:
        ap.error("require --slug or --shard-json (or --plan-daily / --plan-backfill / --merge-artifacts)")

    res = run_single_show(
        args.lang or "en",
        args.slug,
        mode=args.mode,
        delta_only=delta_only,
        dry_run=args.dry_run,
        out_dir=out_dir,
    )
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res.get("status") == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
