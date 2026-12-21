#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/repair_oversized_covers.py — Idempotent cover repair for episodes with >2M RSS artwork.

When an episode's RSS artwork previously exceeded the platform's 2M image limit,
thumb upload failed and fell back to the generic channel cover. This tool:
  1. Loads the show's RSS feed and identifies all episodes whose per-episode
     artwork exceeds --min-bytes (default 2,000,000 B).
  2. Discovers all show channels (trail registry + live GetPrivateChannels prefix
     match) on the show's owning account via isolated MediaClient.
  3. Matches every uploaded article (including all multi-part segments (i/n))
     for each affected episode, skipping items currently transcoding.
  4. Compresses the episode's true RSS artwork via media_core.fit_thumb_bytes()
     to just under 2M (< 1,990,000 B), uploads a fresh thumb fid (reused within
     55s across segments of the same episode), and patches each segment in
     edit_mode=True with ai_sub=False while strictly preserving title, lrc,
     desc, intros, and existing audio.
  5. Records repaired media IDs to trail/repair_covers_{slug}.json for
     resumable idempotency and supports --limit N for safe canary verification.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import html
import json
import os
import re
import sys
import time
from datetime import timezone
from email.utils import parsedate_to_datetime

import requests

_JOBS = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_JOBS)
for _p in (_JOBS, os.path.join(_REPO, "podcast"), os.path.join(_REPO, "lib")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import account_alloc as AL  # noqa: E402
import media_core as MC  # noqa: E402
import ntfy as _NTFY  # noqa: E402

TRAIL = os.path.join(_REPO, "trail")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
_PART_SUFFIX_RE = re.compile(r"[（(]\s*\d+\s*/\s*\d+\s*[）)]\s*$")
_FID_TTL_S = 55.0


def log(msg: str) -> None:
    print(f"[repair-covers] {msg}", flush=True)


def _rj(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _wj(path: str, data) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def strip_part_suffix(title: str) -> str:
    """Strip trailing multi-part marker like '（1/2）' while keeping '(Part 1)' intact."""
    return _PART_SUFFIX_RE.sub("", (title or "").strip()).strip()


def resolve_show_meta(slug: str, repo_root: str = _REPO) -> dict:
    """Resolve rss, short/prefix, name, and owning account for a show slug."""
    sidecar = (
        _rj(os.path.join(repo_root, "state", "ships", f"{slug}.json"))
        or _rj(os.path.join(repo_root, "podcast", f"{slug}_onboard.json"))
        or {}
    )
    pol = _rj(os.path.join(repo_root, "policies", "policies.json"), {}) or {}
    pits = (pol.get("pipeline") or {}).get("pits") or []
    pit = next((p for p in pits if isinstance(p, dict) and p.get("family") == slug), {}) or {}
    anchors = (pol.get("allocation") or {}).get("series_anchor") or {}

    rss = (sidecar.get("rss") or "").strip()
    if not rss:
        eng_path = os.path.join(repo_root, "podcast", f"{slug}_update.py")
        if os.path.exists(eng_path):
            txt = open(eng_path, encoding="utf-8", errors="replace").read()
            m = re.search(r'^FEED\s*=\s*"([^"]+)"', txt, re.M)
            if m:
                rss = m.group(1).strip()

    name = (sidecar.get("name") or pit.get("search") or pit.get("prefix") or slug).strip()
    prefix = (sidecar.get("short") or pit.get("prefix") or name).strip()
    acct = (
        (sidecar.get("assigned_acct") or "").strip()
        or (anchors.get(name) or anchors.get(prefix) or "").strip()
        or "main"
    )
    return {"slug": slug, "name": name, "prefix": prefix, "rss": rss, "acct": acct}


def _creds_for_acct(acct: str) -> tuple[str, str, str]:
    acct = acct or "main"
    if acct == "main":
        return (
            os.environ.get("SVC_USER", ""),
            os.environ.get("SVC_PASS", ""),
            os.environ.get("PODCAST_COOKIE", ""),
        )
    u_key, p_key = AL.creds_env(acct)
    up = acct.upper()
    u = os.environ.get(u_key) or os.environ.get(f"{up}_SVC_USER") or ""
    p = os.environ.get(p_key) or os.environ.get(f"{up}_SVC_PASS") or ""
    return u, p, ""


def parse_rss_episodes(xml_text: str) -> list[dict]:
    """Parse RSS items into oldest-first [{guid, title, pub, img}]."""
    items = re.split(r"<item\b[^>]*>", xml_text or "")[1:]
    out = []
    for blk in items:
        tm = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", blk, re.S)
        gm = re.search(r"<guid[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</guid>", blk, re.S)
        pm = re.search(r"<pubDate>(.*?)</pubDate>", blk, re.S)
        im = (
            re.search(r"""<itunes:image\b[^>]*\bhref=["']([^"']+)["']""", blk, re.I)
            or re.search(r"""<media:thumbnail\b[^>]*\burl=["']([^"']+)["']""", blk, re.I)
        )
        title = html.unescape(tm.group(1)).strip() if tm else ""
        guid = html.unescape(gm.group(1)).strip() if gm else ""
        img = html.unescape(im.group(1)).strip() if im else ""
        pub = ""
        if pm:
            try:
                dt = parsedate_to_datetime(html.unescape(pm.group(1)).strip())
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                pub = dt.astimezone(timezone.utc).strftime("%Y-%m-%d")
            except Exception:
                pub = ""
        if guid or title:
            out.append({"guid": guid, "title": title, "pub": pub, "img": img})
    out.reverse()
    return out


def probe_image_sizes(urls: list[str], *, max_workers: int = 16, timeout: int = 20) -> dict[str, int]:
    """Return {url: content_length_bytes} via concurrent HEAD (GET fallback)."""
    uniq = sorted({u for u in urls if u})

    def _one(u: str) -> tuple[str, int]:
        try:
            hr = requests.head(u, headers=UA, timeout=timeout, allow_redirects=True)
            cl = hr.headers.get("Content-Length")
            if cl and cl.isdigit():
                return u, int(cl)
            gr = requests.get(u, headers=UA, timeout=max(timeout, 30), stream=True)
            cl2 = gr.headers.get("Content-Length")
            if cl2 and cl2.isdigit():
                gr.close()
                return u, int(cl2)
            return u, len(gr.content)
        except Exception:
            return u, -1

    res: dict[str, int] = {}
    if not uniq:
        return res
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(max_workers, len(uniq))) as ex:
        for u, sz in ex.map(_one, uniq):
            res[u] = sz
    return res


def discover_show_channels(
    cli: MC.MediaClient,
    slug: str,
    prefix: str,
    repo_root: str = _REPO,
) -> list[tuple[str, str]]:
    """Combine trail/{slug}_channels.json with live GetPrivateChannels matching prefix."""
    trail_dir = os.path.join(repo_root, "trail")
    chs: list[tuple[str, str]] = []
    seen = set()

    for fname in (f"{slug}_channels.json", f"{slug}_channel.json"):
        raw = _rj(os.path.join(trail_dir, fname))
        if isinstance(raw, list):
            for x in raw:
                if isinstance(x, dict) and x.get("cid") and x["cid"] not in seen:
                    seen.add(x["cid"])
                    chs.append((x["cid"], x.get("name") or ""))
        elif isinstance(raw, dict) and raw.get("cid") and raw["cid"] not in seen:
            seen.add(raw["cid"])
            chs.append((raw["cid"], raw.get("name") or ""))

    pref_l = (prefix or "").strip().lower()
    if pref_l:
        for c in cli.list_channels():
            cid = c.get("Id") or ""
            nm = html.unescape(c.get("Name") or "")
            if cid and cid not in seen and nm.lower().startswith(pref_l):
                seen.add(cid)
                chs.append((cid, nm))
    return chs


def match_episode_articles(
    ep: dict,
    done_entry: dict | None,
    articles_by_base: dict[str, list[dict]],
) -> list[dict]:
    """Find all uploaded article segments (single or multi-part) for an episode."""
    cand_keys = []
    if isinstance(done_entry, dict) and done_entry.get("title"):
        cand_keys.append(MC.norm_text(strip_part_suffix(done_entry["title"])))
    if ep.get("pub") and ep.get("title"):
        cand_keys.append(MC.norm_text(f"{ep['pub']} {ep['title']}"))
    if ep.get("title"):
        cand_keys.append(MC.norm_text(ep["title"]))

    for k in cand_keys:
        if k and k in articles_by_base:
            return articles_by_base[k]
    return []


def patch_article_cover(
    cli: MC.MediaClient,
    cid: str,
    mid: str,
    title: str,
    thumb_fid: str,
    *,
    refresh_fid_fn=None,
    fid_ts: float = 0.0,
    max_tries: int = 24,
    sleep_fn=time.sleep,
) -> tuple[bool, str]:
    """Safely patch one article's cover in edit_mode=True, preserving title/lrc/desc/intros/audio."""
    info = cli.get_edit_page(cid, mid)
    if not info or not (info.get("title") or "").strip():
        return False, "edit page empty or missing title"
    before_src = info.get("thumb_data_src") or ""

    cur_fid = thumb_fid
    cur_ts = fid_ts or time.time()
    for attempt in range(max_tries):
        if refresh_fid_fn is not None and (time.time() - cur_ts) > _FID_TTL_S:
            new_fid = refresh_fid_fn()
            if new_fid:
                cur_fid = new_fid
                cur_ts = time.time()
        payload = MC.build_upload_media_payload(
            cid,
            info["title"],
            cur_fid,
            "",
            info.get("desc") or "",
            ai_sub=False,
            acct_is_vip=False,
            media_id=mid,
            lrc=info.get("lrc") or "",
            intros=info.get("intros") or "",
            edit_mode=True,
        )
        try:
            ok, msg = cli.upload_private_media(payload, timeout=120)
            if ok:
                after = cli.get_edit_page(cid, mid)
                src_after = (after.get("thumb_data_src") or "") if after else ""
                if src_after and "default.png" not in src_after:
                    changed = bool(before_src and src_after != before_src)
                    tag = "changed" if changed else "verified"
                    return True, f"{tag}:{src_after[:64]}"
                return True, "saved (thumb_data_src unverified)"
            log(f"  patch try{attempt} failed ({title[:44]}): {msg[:90]}")
        except MC.SlotBusyError as sbe:
            log(f"  slot busy ({title[:44]}): {str(sbe)[:70]} -> wait 15s")
            if attempt < max_tries - 1:
                sleep_fn(15)
                continue
            return False, str(sbe)[:90]
        except MC.AuthError:
            raise
        except Exception as ex:
            log(f"  patch try{attempt} err ({title[:44]}): {str(ex)[:70]}")
        if attempt < max_tries - 1:
            sleep_fn(min(5 + 5 * attempt, 20))
    return False, "upload_private_media exhausted"


def repair_show_covers(
    slug: str,
    *,
    min_bytes: int = 2_000_000,
    limit: int = 0,
    dry_run: bool = False,
    force: bool = False,
    before_ts: str = "",
    time_budget_min: int = 0,
    repo_root: str = _REPO,
    client: MC.MediaClient | None = None,
    rss_xml: str | None = None,
    size_map: dict[str, int] | None = None,
    fetch_img_fn=None,
) -> dict:
    """Repair all uploaded episodes of `slug` whose raw RSS artwork > min_bytes."""
    meta = resolve_show_meta(slug, repo_root=repo_root)
    if not meta["rss"]:
        raise RuntimeError(f"cannot resolve RSS URL for slug={slug!r}")
    log(f"show={meta['name']!r} slug={slug} acct={meta['acct']} min_bytes={min_bytes} limit={limit} dry_run={dry_run}")

    if rss_xml is None:
        r = requests.get(meta["rss"], headers=UA, timeout=60)
        r.raise_for_status()
        rss_xml = r.text
    episodes = parse_rss_episodes(rss_xml)
    log(f"RSS parsed: {len(episodes)} episodes")

    if size_map is None:
        size_map = probe_image_sizes([e["img"] for e in episodes if e.get("img")])

    oversized = [e for e in episodes if e.get("img") and size_map.get(e["img"], 0) > min_bytes]
    log(f"oversized episodes (> {min_bytes:,} B): {len(oversized)}")

    own_client = client is None
    if client is None:
        u, p, ck = _creds_for_acct(meta["acct"])
        if not (u or ck):
            raise RuntimeError(f"missing credentials for account '{meta['acct']}'")
        client = MC.MediaClient(user=u, password=p, cookie=ck, log_fn=log)
        client.login(user=u, password=p, cookie=ck)

    try:
        chs = discover_show_channels(client, slug, meta["prefix"], repo_root=repo_root)
        log(f"channels discovered: {len(chs)}")
        articles_by_base: dict[str, list[dict]] = {}
        total_articles = 0
        for cid, cname in chs:
            items = client.list_channel_media(cid)
            total_articles += len(items)
            log(f"  {cname or cid[:8]}: {len(items)} items")
            for it in items:
                base_k = MC.norm_text(strip_part_suffix(it.get("title") or ""))
                if base_k:
                    articles_by_base.setdefault(base_k, []).append({**it, "cid": cid, "cname": cname})

        done_ledger = _rj(os.path.join(repo_root, "trail", f"done_{slug}.json"), {}) or {}
        state_path = os.path.join(repo_root, "trail", f"repair_covers_{slug}.json")
        state = _rj(state_path, {"slug": slug, "repaired_mids": {}}) or {"slug": slug, "repaired_mids": {}}
        repaired_mids = state.setdefault("repaired_mids", {})

        img_fetcher = fetch_img_fn or (lambda url: requests.get(url, headers=UA, timeout=60).content)
        summary = {
            "at": time.strftime("%F %T"),
            "slug": slug,
            "acct": meta["acct"],
            "dry_run": dry_run,
            "min_bytes": min_bytes,
            "limit": limit,
            "oversized_rss_eps": len(oversized),
            "channels_scanned": len(chs),
            "articles_scanned": total_articles,
            "episodes_matched": 0,
            "episodes_repaired": 0,
            "parts_repaired": 0,
            "parts_skipped_done": 0,
            "parts_skipped_processing": 0,
            "parts_failed": 0,
            "episodes_not_uploaded": 0,
            "failed_items": [],
        }

        ep_budget_used = 0
        t_start = time.time()
        for ep in oversized:
            if limit and ep_budget_used >= limit:
                log(f"limit={limit} reached — stopping cleanly")
                break
            if time_budget_min and (time.time() - t_start) >= time_budget_min * 60:
                log(f"time_budget_min={time_budget_min} reached — stopping cleanly for ledger commit")
                break
            done_ent = done_ledger.get(ep["guid"])
            if before_ts and isinstance(done_ent, dict):
                ent_at = str(done_ent.get("at") or "")
                if ent_at and ent_at >= before_ts:
                    continue
            arts = match_episode_articles(ep, done_ent, articles_by_base)
            if not arts:
                summary["episodes_not_uploaded"] += 1
                continue
            summary["episodes_matched"] += 1

            pending = []
            for a in arts:
                if not force and a["mid"] in repaired_mids:
                    summary["parts_skipped_done"] += 1
                    continue
                if a.get("processing"):
                    summary["parts_skipped_processing"] += 1
                    log(f"  skip processing: {a['title'][:52]}")
                    continue
                pending.append(a)
            if not pending:
                continue

            raw_sz = size_map.get(ep["img"], 0)
            if dry_run:
                log(f"  [dry] ep {ep['title'][:55]} ({raw_sz:,} B) -> {len(pending)} part(s)")
                ep_budget_used += 1
                continue

            try:
                raw_bytes = img_fetcher(ep["img"])
            except Exception as ex:
                log(f"  img download err ({ep['title'][:45]}): {str(ex)[:70]}")
                summary["parts_failed"] += len(pending)
                summary["failed_items"].append({"title": ep["title"][:60], "err": f"download: {str(ex)[:60]}"})
                continue

            comp_bytes = MC.fit_thumb_bytes(raw_bytes)
            if not comp_bytes or len(comp_bytes) > MC.MAX_THUMB_BYTES:
                log(f"  compress failed ({ep['title'][:45]}): {len(comp_bytes or b'')} B")
                summary["parts_failed"] += len(pending)
                summary["failed_items"].append({"title": ep["title"][:60], "err": "compress > limit"})
                continue

            fid = ""
            fid_ts = 0.0
            ep_ok = 0

            def _mint_fid() -> str:
                nonlocal fid, fid_ts
                fid = client.upload_ting_file("thumb", "cover.jpg", comp_bytes, "image/jpeg") or ""
                fid_ts = time.time() if fid else 0.0
                return fid

            for a in pending:
                if not fid or (time.time() - fid_ts) > _FID_TTL_S:
                    _mint_fid()
                if not fid:
                    summary["parts_failed"] += 1
                    summary["failed_items"].append({"mid": a["mid"], "title": a["title"][:60], "err": "thumb upload failed"})
                    continue
                ok, detail = patch_article_cover(
                    client,
                    a["cid"],
                    a["mid"],
                    a["title"],
                    fid,
                    refresh_fid_fn=_mint_fid,
                    fid_ts=fid_ts,
                )
                if ok:
                    ep_ok += 1
                    summary["parts_repaired"] += 1
                    repaired_mids[a["mid"]] = {
                        "guid": ep["guid"],
                        "cid": a["cid"],
                        "title": a["title"],
                        "orig_bytes": len(raw_bytes),
                        "compressed_bytes": len(comp_bytes),
                        "thumb_after": detail,
                        "at": time.strftime("%F %T"),
                    }
                    log(f"  ✓ {a['title'][:52]} ({len(raw_bytes)//1024}KB -> {len(comp_bytes)//1024}KB | {detail[:48]})")
                else:
                    summary["parts_failed"] += 1
                    summary["failed_items"].append({"mid": a["mid"], "title": a["title"][:60], "err": detail})
                time.sleep(1.5)

            if ep_ok:
                summary["episodes_repaired"] += 1
                ep_budget_used += 1
                state["last_run"] = summary
                _wj(state_path, state)

        if not dry_run:
            state["last_run"] = summary
            _wj(state_path, state)
        log(
            f"done: oversized={summary['oversized_rss_eps']} matched={summary['episodes_matched']} "
            f"repaired_eps={summary['episodes_repaired']} repaired_parts={summary['parts_repaired']} "
            f"skipped_done={summary['parts_skipped_done']} failed={summary['parts_failed']}"
        )
        return summary
    finally:
        if own_client:
            client.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Repair episode covers that failed >2M upload")
    ap.add_argument("--slug", default="the_rest_is_history", help="Show slug (e.g. the_rest_is_history)")
    ap.add_argument("--min-bytes", type=int, default=2_000_000, help="Raw artwork byte threshold")
    ap.add_argument("--limit", type=int, default=0, help="Max episodes to repair in this run (0=unlimited)")
    ap.add_argument("--dry-run", action="store_true", help="Scan & report only; do not upload or patch")
    ap.add_argument("--force", action="store_true", help="Ignore prior repair ledger and re-patch")
    ap.add_argument("--before-ts", default="", help="Only repair episodes uploaded before this ledger timestamp (YYYY-MM-DD HH:MM:SS)")
    ap.add_argument("--time-budget-min", type=int, default=160, help="Graceful time budget in minutes (0=unlimited)")
    args = ap.parse_args(argv)

    summary = repair_show_covers(
        args.slug,
        min_bytes=args.min_bytes,
        limit=args.limit,
        dry_run=args.dry_run,
        force=args.force,
        before_ts=args.before_ts.strip(),
        time_budget_min=args.time_budget_min,
    )
    ntfy_url = os.environ.get("NTFY_URL", "").strip()
    if ntfy_url and not args.dry_run:
        _NTFY.send(
            f"Cover repair ({args.slug})",
            f"repaired_eps={summary['episodes_repaired']} parts={summary['parts_repaired']} "
            f"skipped={summary['parts_skipped_done']} failed={summary['parts_failed']}",
            prio=4 if summary["parts_failed"] else 3,
            url=ntfy_url,
        )
    return 1 if summary["parts_failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
