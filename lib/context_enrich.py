#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lib/context_enrich.py — Deep context dossier builder for podcast candidates.

Builds a 14-day cached context profile (state/candidate_context.json) using free,
zero-key public APIs:
  1. Official RSS deep read (full description, author/owner, itunes:type, span,
     sampled 6-8 episodes across oldest/middle/newest)
  2. Apple Lookup API (exact genres[], contentAdvisoryRating, trackCount, artwork)
  3. Apple Customer Reviews RSS JSON (top 5 helpful listener reviews)
  4. Wikipedia Search + REST Summary (host & show background)
  5. Fleet Portfolio Diversity & User 43-topic historical affinity
     (derived from trail/ting_export.json + active policies.json#pipeline.pits)
  6. Platform coverage gap & empirical backfill-days summary

CLI:
  python3 lib/context_enrich.py [--top 18] [--force]
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import time
import urllib.parse
from email.utils import parsedate_to_datetime
from typing import Callable

import requests

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAND_PATH = os.path.join(_REPO, "state", "candidates.json")
CTX_PATH = os.path.join(_REPO, "state", "candidate_context.json")
POL_PATH = os.path.join(_REPO, "policies", "policies.json")
TING_EXPORT_PATH = os.path.join(_REPO, "trail", "ting_export.json")

CACHE_TTL_S = 14 * 86400
UA = {"User-Agent": "PodcastCurationContext/1.0 (compatible; Mozilla/5.0)"}

# Canonical subject taxonomy mapped from Apple genres / keywords / user topics
TOPIC_KEYWORDS = {
    "history": ("history", "ancient", "medieval", "empire", "war", "civilization", "历史", "歷史"),
    "science": ("science", "physics", "biology", "neuroscience", "cosmos", "astronomy", "nature", "科学", "科學"),
    "philosophy": ("philosophy", "ethics", "meaning", "wisdom", "consciousness", "stoic", "哲学", "哲學"),
    "psychology": ("psychology", "mind", "mental health", "behavior", "cognitive", "心理"),
    "economics_business": ("business", "economics", "entrepreneurship", "investing", "management", "finance", "商业", "商業", "经济", "經濟"),
    "technology": ("technology", "tech", "ai", "computing", "software", "engineering", "科技"),
    "society_culture": ("society", "culture", "anthropology", "sociology", "humanities", "社会", "社會", "文化"),
    "arts_literature": ("arts", "literature", "books", "design", "music", "film", "poetry", "艺术", "藝術", "文学", "文學"),
    "documentary_narrative": ("documentary", "narrative", "investigative", "storytelling", "nonfiction", "纪录", "紀錄"),
    "interview_biography": ("interview", "conversation", "biography", "memoir", "portrait", "访谈", "訪談"),
    "health_longevity": ("health", "medicine", "sleep", "fitness", "nutrition", "医学", "醫學", "健康"),
    "spirituality_religion": ("religion", "spirituality", "theology", "faith", "contemplative", "灵性", "靈性"),
}

# Baseline subject profile for existing core fleet shows (when not otherwise described)
_CORE_FLEET_TOPICS = {
    "tff": {"interview_biography", "economics_business", "health_longevity", "psychology"},
    "htf": {"interview_biography", "psychology", "society_culture"},
    "ob": {"interview_biography", "philosophy", "spirituality_religion", "society_culture"},
}


def _strip_html(raw: str) -> str:
    s = raw or ""
    s = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", s, flags=re.S)
    for _ in range(2):
        u = html.unescape(s)
        if u == s:
            break
        s = u
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def _parse_dur_min(raw: str) -> float | None:
    s = (raw or "").strip()
    if not s:
        return None
    if ":" not in s:
        try:
            v = float(s)
            return round(v / 60.0, 1) if v > 0 else None
        except Exception:
            return None
    parts = s.split(":")
    try:
        nums = [float(p) for p in parts]
    except Exception:
        return None
    if len(nums) == 3:
        sec = nums[0] * 3600 + nums[1] * 60 + nums[2]
    elif len(nums) == 2:
        sec = nums[0] * 60 + nums[1]
    else:
        return None
    return round(sec / 60.0, 1) if sec > 0 else None


def _default_get(url: str, timeout: int = 20):
    r = requests.get(url, headers=UA, timeout=timeout)
    return r.status_code, r.text


def parse_rss_deep(xml_text: str) -> dict:
    """Deep-parse RSS feed for show context + 6-8 sampled episodes (oldest/mid/newest)."""
    if not xml_text:
        return {}
    head = re.split(r"<item\b", xml_text, maxsplit=1, flags=re.I)[0]

    def _tag(pat, blob):
        m = re.search(pat, blob, re.S | re.I)
        return _strip_html(m.group(1)) if m else ""

    desc = _tag(r"<description[^>]*>(.*?)</description>", head)
    summary = _tag(r"<itunes:summary[^>]*>(.*?)</itunes:summary>", head)
    full_desc = (desc if len(desc) >= len(summary) else summary)[:1500]
    author = (
        _tag(r"<itunes:author[^>]*>(.*?)</itunes:author>", head)
        or _tag(r"<itunes:name[^>]*>(.*?)</itunes:name>", head)
    )[:160]
    itunes_type = _tag(r"<itunes:type[^>]*>(.*?)</itunes:type>", head).lower()[:32]
    language = _tag(r"<language[^>]*>(.*?)</language>", head)[:20]

    blocks = re.findall(r"<item\b[^>]*>(.*?)</item>", xml_text, re.S | re.I)
    total = len(blocks)

    def _parse_item(blk: str) -> dict:
        title = _tag(r"<title[^>]*>(.*?)</title>", blk)[:140]
        ep_desc = (
            _tag(r"<itunes:summary[^>]*>(.*?)</itunes:summary>", blk)
            or _tag(r"<description[^>]*>(.*?)</description>", blk)
        )[:260]
        dur = _parse_dur_min(_tag(r"<itunes:duration[^>]*>(.*?)</itunes:duration>", blk))
        pd_raw = _tag(r"<pubDate[^>]*>(.*?)</pubDate>", blk)
        pub_iso = ""
        if pd_raw:
            try:
                pub_iso = parsedate_to_datetime(pd_raw).strftime("%Y-%m-%d")
            except Exception:
                pub_iso = ""
        return {"title": title, "pub": pub_iso, "min": dur, "desc": ep_desc}

    # Sample newest 4 + middle 2 + oldest 2 (deduplicated indices)
    if total <= 8:
        idxs = list(range(total))
    else:
        mid = total // 2
        idxs = sorted(set([0, 1, 2, 3, mid - 1, mid, total - 2, total - 1]))
    sampled = [_parse_item(blocks[i]) for i in idxs if 0 <= i < total]

    pub_dates = [e["pub"] for e in sampled if e.get("pub")]
    newest_pub = max(pub_dates) if pub_dates else ""
    oldest_pub = min(pub_dates) if pub_dates else ""
    span_years = None
    if newest_pub and oldest_pub:
        try:
            y0, y1 = int(oldest_pub[:4]), int(newest_pub[:4])
            span_years = max(0, y1 - y0)
        except Exception:
            span_years = None

    return {
        "full_description": full_desc,
        "author": author,
        "itunes_type": itunes_type or "episodic",
        "language": language,
        "total_items": total,
        "oldest_pub": oldest_pub,
        "newest_pub": newest_pub,
        "span_years": span_years,
        "sampled_episodes": sampled,
    }


def fetch_apple_lookup(itunes_id: str | int, http_get: Callable = _default_get) -> dict:
    if not itunes_id or not str(itunes_id).isdigit():
        return {}
    url = f"https://itunes.apple.com/lookup?id={itunes_id}&entity=podcast"
    try:
        code, body = http_get(url, 15)
        if code != 200 or not body:
            return {}
        res = (json.loads(body).get("results") or [None])[0]
        if not isinstance(res, dict):
            return {}
        genres = [g for g in (res.get("genres") or []) if g and g != "Podcasts"]
        return {
            "primary_genre": res.get("primaryGenreName") or "",
            "genres": genres,
            "content_advisory": res.get("contentAdvisoryRating") or "",
            "track_count": int(res.get("trackCount") or 0),
            "artist_name": res.get("artistName") or "",
            "artwork_url": res.get("artworkUrl600") or res.get("artworkUrl100") or "",
            "release_date": (res.get("releaseDate") or "")[:10],
            "feed_url": res.get("feedUrl") or "",
        }
    except Exception:
        return {}


def fetch_apple_reviews(itunes_id: str | int, markets=("us", "gb"),
                        limit: int = 5, http_get: Callable = _default_get) -> list[dict]:
    if not itunes_id or not str(itunes_id).isdigit():
        return []
    for mk in markets:
        url = (
            f"https://itunes.apple.com/{mk}/rss/customerreviews/"
            f"id={itunes_id}/sortBy=mostHelpful/json"
        )
        try:
            code, body = http_get(url, 15)
            if code != 200 or not body:
                continue
            entries = (json.loads(body).get("feed") or {}).get("entry") or []
            reviews = []
            for e in entries:
                if not isinstance(e, dict) or "im:rating" not in e:
                    continue
                rating = (e.get("im:rating") or {}).get("label") or ""
                title = (e.get("title") or {}).get("label") or ""
                content = (e.get("content") or {}).get("label") or ""
                reviews.append(
                    {
                        "market": mk,
                        "rating": int(rating) if str(rating).isdigit() else None,
                        "title": title.strip()[:100],
                        "summary": re.sub(r"\s+", " ", content).strip()[:280],
                    }
                )
                if len(reviews) >= limit:
                    break
            if reviews:
                return reviews
        except Exception:
            continue
    return []


_WIKI_STOP = frozenset({"the", "and", "for", "with", "from", "into", "about", "podcast", "podcasts", "show"})
_WIKI_UNRELATED_DESC_RE = re.compile(
    r"\b(video game|moba|multiplayer online|esports|footballer|soccer player|"
    r"rock band|indie rock|musical group|studio album|television series|feature film|manga|anime)\b",
    re.I,
)


def _wiki_tokens(s: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", (s or "").lower()) if len(t) >= 3 and t not in _WIKI_STOP]


def _wiki_title_relevant(wiki_title: str, clean_show: str, artist: str) -> bool:
    """Ensure a Wikipedia hit actually refers to the show or host/publisher, not an unrelated topic."""
    raw_wt = (wiki_title or "").strip()
    paren_m = re.search(r"\(([^)]+)\)", raw_wt)
    paren = paren_m.group(1).lower() if paren_m else ""
    if paren and _WIKI_UNRELATED_DESC_RE.search(paren):
        if not _WIKI_UNRELATED_DESC_RE.search(f"{clean_show} {artist}"):
            return False

    wt = re.sub(r"\s*\([^)]*\)\s*", " ", raw_wt.lower()).strip()
    w_norm = re.sub(r"[^a-z0-9]+", " ", wt).strip()
    wt_tokens = _wiki_tokens(w_norm)
    if not wt_tokens:
        return False

    for target in (clean_show, artist):
        t_norm = re.sub(r"[^a-z0-9]+", " ", (target or "").lower()).strip()
        if not t_norm:
            continue
        # 1) Exact match (ignoring leading 'the ')
        w_bare = re.sub(r"^the\s+", "", w_norm)
        t_bare = re.sub(r"^the\s+", "", t_norm)
        if w_norm == t_norm or (w_bare and w_bare == t_bare):
            return True

        t_tokens = _wiki_tokens(t_norm)
        if not t_tokens:
            continue

        # 2) Single-token target (e.g. "The Ancients") requires exact token equality so
        #    "Defense of the Ancients" (DotA) can NEVER match "The Ancients".
        if len(t_tokens) == 1:
            if wt_tokens == t_tokens:
                return True
            continue

        # 3) Host/creator page (e.g. "Dan Snow" in "Dan Snow's History Hit",
        #    "Tim Harford" in "Cautionary Tales with Tim Harford"): full wiki title (>=2 words)
        #    must appear as a contiguous word-boundary phrase INSIDE target (never reverse).
        if len(wt_tokens) >= 2 and re.search(rf"(?:^|\s){re.escape(w_norm)}(?:\s|$)", t_norm):
            return True

        # 4) High bidirectional token overlap (both recall >= 70% and precision >= 60%, min 2 tokens)
        overlap = len(set(wt_tokens) & set(t_tokens))
        if overlap >= 2 and (overlap / len(t_tokens)) >= 0.70 and (overlap / len(wt_tokens)) >= 0.60:
            return True
    return False


def fetch_wikipedia_summary(show_name: str, artist: str = "",
                            http_get: Callable = _default_get) -> dict:
    """Lookup show (or host) encyclopedia summary via Wikipedia Search + REST Summary."""
    queries = []
    clean_show = re.sub(r"\s*[:|—–-].*$", "", show_name or "").strip().rstrip(".")
    if clean_show:
        queries.append(f"{clean_show} podcast")
        queries.append(clean_show)
    if artist and len(artist.strip()) >= 4 and artist.strip().lower() != clean_show.lower():
        queries.append(artist.strip())

    for q in queries[:3]:
        try:
            qs = urllib.parse.urlencode(
                {"action": "query", "list": "search", "srsearch": q, "srlimit": 3, "format": "json"}
            )
            code, body = http_get(f"https://en.wikipedia.org/w/api.php?{qs}", 15)
            if code != 200 or not body:
                continue
            hits = ((json.loads(body).get("query") or {}).get("search") or [])
            if not hits:
                continue
            # Prefer relevant title matching show/artist (avoid matching unrelated podcasts)
            picked = None
            for h in hits:
                title = h.get("title") or ""
                if _wiki_title_relevant(title, clean_show, artist):
                    picked = title
                    break
            if not picked:
                continue
            slug = urllib.parse.quote(picked.replace(" ", "_"), safe="")
            code2, body2 = http_get(
                f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}", 15
            )
            if code2 != 200 or not body2:
                continue
            j = json.loads(body2)
            extract = (j.get("extract") or "").strip()
            wdesc = (j.get("description") or "").strip()
            if not extract or j.get("type") == "disambiguation":
                continue
            if _WIKI_UNRELATED_DESC_RE.search(f"{wdesc} {extract[:160]}") and not _WIKI_UNRELATED_DESC_RE.search(f"{clean_show} {artist}"):
                continue
            return {
                "title": j.get("title") or picked,
                "description": wdesc[:160],
                "extract": extract[:600],
                "url": ((j.get("content_urls") or {}).get("desktop") or {}).get("page") or "",
            }
        except Exception:
            continue
    return {}


def infer_topics(text_blob: str, genres: list[str] | None = None) -> list[str]:
    blob = (" ".join(genres or []) + " " + (text_blob or "")).lower()
    hits = []
    for topic, kws in TOPIC_KEYWORDS.items():
        if any(kw in blob for kw in kws):
            hits.append(topic)
    return hits


def load_user_taste_profile(
    ting_export_path: str = TING_EXPORT_PATH,
    policies_path: str = POL_PATH,
) -> dict:
    """Build user 43-topic / 291-subscription affinity profile & active fleet topic counts."""
    user_topic_counts: dict[str, int] = {}
    collection_names: list[str] = []
    sub_count = 0
    if os.path.exists(ting_export_path):
        try:
            te = json.load(open(ting_export_path, encoding="utf-8"))
            unit_a = te.get("a") if isinstance(te, dict) else {}
            if isinstance(unit_a, dict):
                subs = unit_a.get("subscribes_flat") or []
                sub_count = len(subs)
                for s in subs:
                    if not isinstance(s, dict):
                        continue
                    blob = " ".join(
                        [
                            str(s.get("title") or ""),
                            str(s.get("excerpt") or "")[:200],
                            " ".join(str(t) for t in (s.get("tags") or [])),
                        ]
                    )
                    for tp in infer_topics(blob):
                        user_topic_counts[tp] = user_topic_counts.get(tp, 0) + 1
                for col in (unit_a.get("collections") or unit_a.get("tree") or []):
                    if isinstance(col, dict):
                        nm = (col.get("collection") or col.get("name") or "").strip()
                        if nm:
                            collection_names.append(nm)
                            for tp in infer_topics(nm):
                                user_topic_counts[tp] = user_topic_counts.get(tp, 0) + 2
        except Exception:
            pass

    fleet_topic_counts: dict[str, int] = {}
    active_shows: list[str] = []
    if os.path.exists(policies_path):
        try:
            pol = json.load(open(policies_path, encoding="utf-8"))
            for p in ((pol.get("pipeline") or {}).get("pits") or []):
                if not isinstance(p, dict) or p.get("status") == "paused":
                    continue
                fam = p.get("family") or ""
                nm = p.get("search") or p.get("prefix") or fam
                active_shows.append(nm)
                topics = set(_CORE_FLEET_TOPICS.get(fam, ()))
                topics |= set(infer_topics(f"{nm} {p.get('note') or ''}"))
                for tp in topics:
                    fleet_topic_counts[tp] = fleet_topic_counts.get(tp, 0) + 1
        except Exception:
            pass

    top_user_topics = [
        k for k, _ in sorted(user_topic_counts.items(), key=lambda kv: -kv[1])[:8]
    ]
    return {
        "sub_count": sub_count,
        "collection_count": len(collection_names),
        "user_topic_counts": user_topic_counts,
        "top_user_topics": top_user_topics,
        "fleet_topic_counts": fleet_topic_counts,
        "active_shows": active_shows,
    }


def score_fleet_diversity(cand_topics: list[str], profile: dict) -> dict:
    """Compute portfolio diversity score (0-10) & overlap/complementary summary."""
    fleet_counts = profile.get("fleet_topic_counts") or {}
    user_counts = profile.get("user_topic_counts") or {}
    if not cand_topics:
        return {
            "fleet_diversity_score": 5.0,
            "user_affinity_tags": [],
            "overlap_topics": [],
            "complementary_topics": [],
            "diversity_note": "題材標籤不足，採中性多樣性評估",
        }
    overlap = [t for t in cand_topics if fleet_counts.get(t, 0) > 0]
    complementary = [t for t in cand_topics if fleet_counts.get(t, 0) == 0]
    affinity = sorted(
        [t for t in cand_topics if user_counts.get(t, 0) > 0],
        key=lambda t: -user_counts.get(t, 0),
    )

    # Start at 5.0; reward genuinely new fleet domains (+2.2 each), lightly penalize heavy overlap
    score = 5.0 + min(4.5, len(complementary) * 2.2)
    heavy_overlap = sum(1 for t in overlap if fleet_counts.get(t, 0) >= 2)
    score -= min(3.5, heavy_overlap * 1.4 + (len(overlap) - heavy_overlap) * 0.4)
    if affinity:
        score += min(1.5, len(affinity) * 0.6)
    score = round(max(0.0, min(10.0, score)), 1)

    parts = []
    if complementary:
        parts.append("補齊艦隊空白題材：" + ", ".join(complementary))
    if overlap:
        parts.append("與現役艦隊重疊：" + ", ".join(overlap))
    if affinity:
        parts.append("契合用戶歷史偏好：" + ", ".join(affinity[:4]))
    return {
        "fleet_diversity_score": score,
        "user_affinity_tags": affinity[:5],
        "overlap_topics": overlap,
        "complementary_topics": complementary,
        "diversity_note": "；".join(parts) or "中等互補",
    }


def latest_coverage_of(item: dict) -> dict:
    cov = item.get("coverage") or {}
    if not isinstance(cov, dict) or not cov:
        return {"status": item.get("coverage_status") or "unknown"}
    latest_wk = sorted(cov.keys())[-1]
    entry = cov.get(latest_wk) or {}
    if not isinstance(entry, dict):
        return {"status": "unknown"}
    if entry.get("status"):
        return entry
    pres = entry.get("present")
    return {
        "status": "absent" if pres is False else ("complete" if pres is True else "unknown"),
        "present": pres,
        "hits": entry.get("hits") or 0,
    }


def enrich_one(
    itunes_id: str | int,
    item: dict,
    profile: dict,
    *,
    http_get: Callable = _default_get,
    now_ts: float | None = None,
) -> dict:
    """Build a complete deep context dossier for one candidate."""
    now_ts = time.time() if now_ts is None else now_ts
    iid = str(itunes_id)
    name = item.get("name") or ""
    artist = item.get("artist") or ""
    feed_url = item.get("feed_url") or ""

    apple = fetch_apple_lookup(iid, http_get=http_get)
    if not feed_url and apple.get("feed_url"):
        feed_url = apple["feed_url"]
    if not artist and apple.get("artist_name"):
        artist = apple["artist_name"]

    rss_deep = {}
    if feed_url:
        try:
            code, xml_txt = http_get(feed_url, 25)
            if code == 200 and xml_txt:
                rss_deep = parse_rss_deep(xml_txt)
        except Exception:
            rss_deep = {}

    reviews = fetch_apple_reviews(iid, http_get=http_get)
    wiki = fetch_wikipedia_summary(name, artist=artist, http_get=http_get)

    genres = list(
        dict.fromkeys(
            (apple.get("genres") or [])
            + (item.get("genres") or [])
            + ([item.get("genre")] if item.get("genre") else [])
        )
    )
    full_desc = rss_deep.get("full_description") or item.get("description") or ""
    topic_blob = " ".join(
        [
            name,
            artist,
            full_desc[:800],
            wiki.get("extract") or "",
            " ".join(e.get("title") or "" for e in (rss_deep.get("sampled_episodes") or [])),
        ]
    )
    topics = infer_topics(topic_blob, genres=genres)
    div = score_fleet_diversity(topics, profile)

    rss_items_cnt = rss_deep.get("total_items") or (item.get("rss") or {}).get("items") or 0
    apple_track_cnt = apple.get("track_count") or item.get("track_count") or 0
    rss_vs_apple = (
        round(rss_items_cnt / apple_track_cnt, 3)
        if (rss_items_cnt > 0 and apple_track_cnt > 0)
        else None
    )
    cov = latest_coverage_of(item)
    est_days = item.get("est_backfill_days")
    if est_days is None:
        med = (item.get("rss") or {}).get("median_min") or 40
        avg_segs = max(1, int((float(med) + 57) // 58))
        est_days = round((rss_items_cnt * avg_segs) / 600.0, 1) if rss_items_cnt else None

    return {
        "itunes_id": int(iid) if iid.isdigit() else iid,
        "name": name,
        "artist": artist,
        "enriched_at": int(now_ts),
        "enriched_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts)),
        "feed_url": feed_url,
        "genres": genres,
        "content_advisory": apple.get("content_advisory") or "",
        "artwork_url": apple.get("artwork_url") or "",
        "apple_track_count": apple_track_cnt,
        "rss_items": rss_items_cnt,
        "rss_vs_apple_ratio": rss_vs_apple,
        "rss_truncated_suspect": bool(rss_vs_apple is not None and apple_track_cnt >= 50 and rss_vs_apple < 0.60),
        "full_description": full_desc,
        "author": rss_deep.get("author") or artist,
        "itunes_type": rss_deep.get("itunes_type") or (item.get("rss") or {}).get("itunes_type") or "episodic",
        "oldest_pub": rss_deep.get("oldest_pub") or (item.get("rss") or {}).get("oldest") or "",
        "newest_pub": rss_deep.get("newest_pub") or (item.get("rss") or {}).get("latest") or "",
        "span_years": rss_deep.get("span_years"),
        "sampled_episodes": rss_deep.get("sampled_episodes") or [],
        "apple_reviews": reviews,
        "wikipedia": wiki,
        "topics": topics,
        "fleet_diversity_score": div["fleet_diversity_score"],
        "user_affinity_tags": div["user_affinity_tags"],
        "overlap_topics": div["overlap_topics"],
        "complementary_topics": div["complementary_topics"],
        "diversity_note": div["diversity_note"],
        "coverage_status": cov.get("status") or "unknown",
        "coverage_ratio": cov.get("best_ratio"),
        "coverage_stale_days": cov.get("stale_days"),
        "coverage_gap_summary": cov.get("gap_summary") or "",
        "est_backfill_days": est_days,
    }


def load_context_cache(path: str = CTX_PATH) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            data.setdefault("items", {})
            return data
    except Exception:
        pass
    return {"v": 1, "updated_at": "", "items": {}}


def save_context_cache(cache: dict, path: str = CTX_PATH) -> None:
    cache["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(cache, f, ensure_ascii=False, indent=1)


def enrich_candidate_on_demand(
    itunes_id: str | int,
    item: dict,
    *,
    ctx_path: str = CTX_PATH,
    http_get: Callable = _default_get,
    ttl_s: int = CACHE_TTL_S,
    persist: bool = True,
) -> dict:
    """Return fresh cached context dossier or fetch on-demand when missing/stale."""
    cache = load_context_cache(ctx_path)
    key = str(itunes_id)
    now_ts = time.time()
    cached = (cache.get("items") or {}).get(key)
    if isinstance(cached, dict) and (now_ts - float(cached.get("enriched_at") or 0)) < ttl_s:
        return cached
    profile = load_user_taste_profile()
    dossier = enrich_one(key, item, profile, http_get=http_get, now_ts=now_ts)
    cache.setdefault("items", {})[key] = dossier
    if persist:
        try:
            save_context_cache(cache, ctx_path)
        except Exception:
            pass
    return dossier


def enrich_top_candidates(
    *,
    top_n: int = 18,
    force: bool = False,
    cand_path: str = CAND_PATH,
    ctx_path: str = CTX_PATH,
    pol_path: str = POL_PATH,
    ting_path: str = TING_EXPORT_PATH,
    http_get: Callable = _default_get,
    sleep_s: float = 0.4,
) -> dict:
    """Enrich top N eligible candidates + any search_hints seeds into candidate_context.json."""
    if not os.path.exists(cand_path):
        return load_context_cache(ctx_path)
    with open(cand_path, encoding="utf-8") as f:
        db = json.load(f)
    items = (db.get("items") if isinstance(db, dict) else {}) or {}

    profile = load_user_taste_profile(ting_export_path=ting_path, policies_path=pol_path)
    cache = load_context_cache(ctx_path)
    cache["fleet_profile"] = {
        "active_shows": profile["active_shows"],
        "top_user_topics": profile["top_user_topics"],
        "fleet_topic_counts": profile["fleet_topic_counts"],
    }

    # Select top actionable candidates + all non-rejected search_hints seeds
    scored = []
    hint_keys = []
    for k, v in items.items():
        if not isinstance(v, dict) or not str(k).isdigit():
            continue
        if v.get("vetoed") or (v.get("status") or "").lower() in ("avoid", "excluded", "vetoed"):
            continue
        if v.get("hard_reject_reason"):
            continue
        cov = latest_coverage_of(v)
        if cov.get("status") not in ("absent", "incomplete_or_stale"):
            continue
        v2 = (v.get("score") or {}).get("v2")
        sc = float(v2.get("total") if isinstance(v2, dict) else (v2 or 0))
        scored.append((sc, k, v))
        if v.get("seed_source") == "search_hints":
            hint_keys.append((sc, k, v))

    scored.sort(key=lambda x: -x[0])
    picked_map: dict[str, dict] = {}
    for _, k, v in scored[:top_n]:
        picked_map[k] = v
    for _, k, v in hint_keys:
        picked_map.setdefault(k, v)

    now_ts = time.time()
    refreshed = 0
    reused = 0
    for k, v in picked_map.items():
        cached = (cache.get("items") or {}).get(k)
        if (
            not force
            and isinstance(cached, dict)
            and (now_ts - float(cached.get("enriched_at") or 0)) < CACHE_TTL_S
        ):
            # Update live coverage & diversity fields even on cache hit
            cov = latest_coverage_of(v)
            cached["coverage_status"] = cov.get("status") or cached.get("coverage_status") or "unknown"
            cached["coverage_ratio"] = cov.get("best_ratio")
            cached["coverage_stale_days"] = cov.get("stale_days")
            cached["coverage_gap_summary"] = cov.get("gap_summary") or cached.get("coverage_gap_summary") or ""
            div = score_fleet_diversity(cached.get("topics") or [], profile)
            cached.update(div)
            reused += 1
            continue
        dossier = enrich_one(k, v, profile, http_get=http_get, now_ts=now_ts)
        cache.setdefault("items", {})[k] = dossier
        refreshed += 1
        if sleep_s > 0:
            time.sleep(sleep_s)

    save_context_cache(cache, ctx_path)
    print(
        f"[context_enrich] targets={len(picked_map)} refreshed={refreshed} reused={reused} "
        f"total_cached={len(cache.get('items') or {})}"
    )
    return cache


def main() -> int:
    ap = argparse.ArgumentParser(description="Build deep context dossiers for top podcast candidates.")
    ap.add_argument("--top", type=int, default=18)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    enrich_top_candidates(top_n=args.top, force=args.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
