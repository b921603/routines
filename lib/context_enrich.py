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
  5. Fleet Portfolio Diversity, 9×39 Subcategory Classification & User Taste Affinity
     (derived from policies/taste_profile.json + trail/ting_export.json + policies.json)
  6. Platform coverage gap & empirical backfill-days summary

CLI:
  python3 lib/context_enrich.py [--top 22] [--force]
"""
from __future__ import annotations

import argparse
import glob
import html
import json
import os
import re
import time
import unicodedata
import urllib.parse
from email.utils import parsedate_to_datetime
from typing import Callable

import requests

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAND_PATH = os.path.join(_REPO, "state", "candidates.json")
CTX_PATH = os.path.join(_REPO, "state", "candidate_context.json")
POL_PATH = os.path.join(_REPO, "policies", "policies.json")
TASTE_PROFILE_PATH = os.path.join(_REPO, "policies", "taste_profile.json")
TING_EXPORT_PATH = os.path.join(_REPO, "trail", "ting_export.json")
LANG_PACKS_DIR = os.path.join(_REPO, "config", "lang_packs")


def load_lang_pack(lang: str = "en") -> dict:
    """Load optional config/lang_packs/{lang}.json (returns {} for EN or missing)."""
    lk = (lang or "en").strip().lower()
    if lk in ("", "en"):
        return {}
    p = os.path.join(LANG_PACKS_DIR, f"{lk}.json")
    try:
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        pass
    return {}


def lang_paths(lang: str = "en", repo_root: str = _REPO) -> dict[str, str]:
    """Resolve isolated state & profile paths for lang ('en' | 'es')."""
    lk = (lang or "en").strip().lower()
    if lk == "es":
        pack = load_lang_pack("es")
        return {
            "lang": "es",
            "cand_path": os.path.join(repo_root, pack.get("candidates_path") or "state/candidates_es.json"),
            "ctx_path": os.path.join(repo_root, pack.get("context_path") or "state/candidate_context_es.json"),
            "taste_profile_path": os.path.join(repo_root, pack.get("taste_profile") or "policies/taste_profile_es.json"),
            "gate_state_path": os.path.join(repo_root, pack.get("gate_state_path") or "state/gate_es.json"),
            "patrol_state_path": os.path.join(repo_root, pack.get("patrol_state_path") or "state/patrol_es.json"),
            "wiki_host": str(pack.get("wiki_host") or "es.wikipedia.org"),
            "markets": tuple(pack.get("markets") or ("es", "mx", "ar", "co", "cl")),
        }
    return {
        "lang": "en",
        "cand_path": os.path.join(repo_root, "state", "candidates.json"),
        "ctx_path": os.path.join(repo_root, "state", "candidate_context.json"),
        "taste_profile_path": os.path.join(repo_root, "policies", "taste_profile.json"),
        "gate_state_path": os.path.join(repo_root, "state", "gate-state.json"),
        "patrol_state_path": os.path.join(repo_root, "state", "patrol-state.json"),
        "wiki_host": "en.wikipedia.org",
        "markets": ("us", "gb"),
    }

CACHE_TTL_S = 14 * 86400
UA = {"User-Agent": "PodcastCurationContext/1.0 (compatible; Mozilla/5.0)"}

# Canonical 14-topic taxonomy aligned with 9×39 taste_profile.json (fallback when JSON absent)
TOPIC_KEYWORDS = {
    "language_flow_exam": (
        "ielts", "toefl", "fluency", "pronunciation", "thinking in english",
        "英語思維", "口語", "雅思", "托福",
    ),
    "history": ("history", "ancient", "medieval", "empire", "war", "civilization", "歷史", "历史"),
    "science_hard": ("science", "physics", "astronomy", "mathematics", "cosmos", "數理", "物理", "天文", "科學", "科学"),
    "longevity_biomed": (
        "longevity", "anti-aging", "preventive medicine", "biochemistry",
        "healthspan", "clinical", "長壽", "抗老", "預防醫學", "生醫",
    ),
    "neuro_nutrition": ("neuroscience", "nutrition", "metabolism", "sleep", "fitness", "brain", "神經科學", "營養", "體能"),
    "nature_ecology": ("biology", "botany", "ecology", "wildlife", "planet earth", "自然生態", "生命科學"),
    "philosophy_ethics": ("philosophy", "ethics", "meaning", "wisdom", "consciousness", "justice", "哲學", "倫理", "思辨"),
    "economics_finance": (
        "macroeconomics", "investing", "capital allocation", "business",
        "strategy", "entrepreneurship", "經濟", "金融", "投資", "商業",
    ),
    "technology_ai": ("technology", "ai", "artificial intelligence", "semiconductor", "engineering", "aerospace", "人工智慧", "科技", "航太"),
    "society_behavioral": ("society", "culture", "behavioral economics", "linguistics", "anthropology", "社會科學", "行為經濟", "語言"),
    "design_arts_books": ("design", "architecture", "literature", "books", "art", "設計", "建築", "書評", "藝術"),
    "documentary_narrative": ("documentary", "narrative", "oral history", "storytelling", "nonfiction", "敘事", "紀實", "紀錄"),
    "deep_interview": ("long-form interview", "conversation", "biography", "portrait", "深度訪談", "長訪談"),
    "psychology_learning": ("psychology", "therapy", "relationships", "deep work", "learning", "心理", "深度工作", "學習方法"),
}

# Baseline subject profile for existing core fleet shows (aligned to 14 topic keys)
_CORE_FLEET_TOPICS = {
    "tff": {"deep_interview", "economics_finance", "longevity_biomed", "psychology_learning"},
    "htf": {"deep_interview", "psychology_learning", "society_behavioral"},
    "ob": {"deep_interview", "philosophy_ethics", "society_behavioral"},
}

# Apple Podcast genre name -> canonical Apple Genre ID (aligned with taste_profile.json)
APPLE_GENRE_NAME_TO_ID = {
    "arts": 1301,
    "personal journals": 1302,
    "comedy": 1303,
    "education": 1304,
    "design": 1406,
    "food": 1306,
    "tv & film": 1309,
    "music": 1310,
    "religion & spirituality": 1314,
    "technology": 1318,
    "business": 1321,
    "society & culture": 1324,
    "performing arts": 1405,
    "visual arts": 1406,
    "investing": 1412,
    "places & travel": 1441,
    "philosophy": 1443,
    "spirituality": 1444,
    "relationships": 1454,
    "careers": 1471,
    "books": 1482,
    "fiction": 1483,
    "drama": 1485,
    "science fiction": 1485,
    "history": 1487,
    "true crime": 1488,
    "news": 1489,
    "business news": 1490,
    "management": 1491,
    "marketing": 1492,
    "entrepreneurship": 1493,
    "comedy interviews": 1495,
    "stand-up": 1496,
    "improv": 1496,
    "language learning": 1498,
    "self-improvement": 1500,
    "leisure": 1502,
    "courses": 1504,
    "animation & manga": 1506,
    "video games": 1509,
    "government": 1511,
    "health & fitness": 1512,
    "fitness": 1515,
    "mental health": 1517,
    "nutrition": 1518,
    "medicine": 1519,
    "music commentary": 1524,
    "music history": 1524,
    "daily news": 1526,
    "politics": 1527,
    "news commentary": 1528,
    "tech news": 1529,
    "science": 1533,
    "astronomy": 1534,
    "life sciences": 1538,
    "mathematics": 1539,
    "natural sciences": 1540,
    "earth sciences": 1540,
    "physics": 1541,
    "nature": 1542,
    "social sciences": 1543,
    "documentary": 1544,
    "sports": 1545,
    "film reviews": 1561,
    "tv reviews": 1564,
    # Spanish Apple Podcast localized genre names
    "arte": 1301,
    "artes": 1301,
    "comedia": 1303,
    "educación": 1304,
    "educacion": 1304,
    "diseño": 1406,
    "diseno": 1406,
    "gastronomía": 1306,
    "televisión y cine": 1309,
    "música": 1310,
    "religión y espiritualidad": 1314,
    "tecnología": 1318,
    "tecnologia": 1318,
    "negocios": 1321,
    "empresa": 1321,
    "empresas": 1321,
    "sociedad y cultura": 1324,
    "inversión": 1412,
    "inversion": 1412,
    "lugares y viajes": 1441,
    "filosofía": 1443,
    "filosofia": 1443,
    "espiritualidad": 1444,
    "relaciones": 1454,
    "libros": 1482,
    "ficción": 1483,
    "historia": 1487,
    "crímenes reales": 1488,
    "noticias": 1489,
    "noticias de negocios": 1490,
    "gestión": 1491,
    "emprendimiento": 1493,
    "aprendizaje de idiomas": 1498,
    "superación personal": 1500,
    "cursos": 1504,
    "gobierno": 1511,
    "salud y bienestar": 1512,
    "salud mental": 1517,
    "nutrición": 1518,
    "medicina": 1519,
    "noticias diarias": 1526,
    "política": 1527,
    "ciencia": 1533,
    "ciencias": 1533,
    "astronomía": 1534,
    "ciencias de la vida": 1538,
    "matemáticas": 1539,
    "ciencias naturales": 1540,
    "física": 1541,
    "naturaleza": 1542,
    "ciencias sociales": 1543,
    "documentales": 1544,
    "deportes": 1545,
}
_BROAD_PARENT_GIDS = frozenset({1301, 1304, 1321, 1324, 1489, 1512, 1533})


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


_CHARSET_HDR_RE = re.compile(r"charset\s*=\s*['\"]?([A-Za-z0-9._-]+)", re.I)
_XML_ENCODING_RE = re.compile(br"""<\?xml[^>]+encoding\s*=\s*['"]([A-Za-z0-9._-]+)['"]""", re.I)
_MOJIBAKE_RE = re.compile(r"\ufffd|Ã[±©¡³º­¼]|Â\s")


def decode_http_body(raw_bytes: bytes, content_type: str = "") -> str:
    """Decode HTTP/RSS bytes without RFC-2616 ISO-8859-1 mojibake on UTF-8 XML feeds."""
    if not raw_bytes:
        return ""
    enc = ""
    m_hdr = _CHARSET_HDR_RE.search(content_type or "")
    if m_hdr:
        enc = m_hdr.group(1).strip()
    if not enc:
        m_xml = _XML_ENCODING_RE.search(raw_bytes[:256])
        if m_xml:
            enc = m_xml.group(1).decode("ascii", errors="ignore").strip()
    if enc:
        enc_l = enc.lower().replace("_", "-")
        if enc_l in ("iso-8859-1", "latin1", "latin-1", "windows-1252", "cp1252"):
            try:
                cand_l1 = raw_bytes.decode(enc)
                if _MOJIBAKE_RE.search(cand_l1):
                    try:
                        cand_u8 = raw_bytes.decode("utf-8")
                        if not _MOJIBAKE_RE.search(cand_u8):
                            return cand_u8
                    except UnicodeDecodeError:
                        pass
                return cand_l1
            except Exception:
                pass
        else:
            try:
                return raw_bytes.decode(enc)
            except Exception:
                try:
                    return raw_bytes.decode(enc, errors="replace")
                except Exception:
                    pass
    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        for fallback_enc in ("cp1252", "latin-1"):
            try:
                return raw_bytes.decode(fallback_enc)
            except Exception:
                continue
        return raw_bytes.decode("utf-8", errors="replace")


def _default_get(url: str, timeout: int = 20):
    r = requests.get(url, headers=UA, timeout=timeout)
    return r.status_code, decode_http_body(r.content or b"", r.headers.get("Content-Type", ""))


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


_WIKI_STOP = frozenset({
    "the", "and", "for", "with", "from", "into", "about", "podcast", "podcasts", "show",
    "el", "la", "los", "las", "de", "del", "un", "una", "con", "por", "para", "en", "sobre",
})
_WIKI_UNRELATED_DESC_RE = re.compile(
    r"\b(video game|moba|multiplayer online|esports|footballer|soccer player|"
    r"rock band|indie rock|musical group|studio album|television series|feature film|manga|anime|"
    r"videojuego|futbolista|banda de rock|álbum de estudio|película de|serie de televisión)\b",
    re.I,
)


def _wiki_tokens(s: str) -> list[str]:
    nfc = unicodedata.normalize("NFC", s or "").lower()
    return [t for t in re.findall(r"[^\W_]+", nfc, flags=re.UNICODE) if len(t) >= 3 and t not in _WIKI_STOP]


def _wiki_title_relevant(wiki_title: str, clean_show: str, artist: str) -> bool:
    """Ensure a Wikipedia hit actually refers to the show or host/publisher, not an unrelated topic."""
    raw_wt = (wiki_title or "").strip()
    paren_m = re.search(r"\(([^)]+)\)", raw_wt)
    paren = paren_m.group(1).lower() if paren_m else ""
    if paren and _WIKI_UNRELATED_DESC_RE.search(paren):
        if not _WIKI_UNRELATED_DESC_RE.search(f"{clean_show} {artist}"):
            return False

    wt = re.sub(r"\s*\([^)]*\)\s*", " ", unicodedata.normalize("NFC", raw_wt).lower()).strip()
    w_norm = re.sub(r"[\W_]+", " ", wt, flags=re.UNICODE).strip()
    wt_tokens = _wiki_tokens(w_norm)
    if not wt_tokens:
        return False

    for target in (clean_show, artist):
        t_norm = re.sub(r"[\W_]+", " ", unicodedata.normalize("NFC", target or "").lower(), flags=re.UNICODE).strip()
        if not t_norm:
            continue
        # 1) Exact match (ignoring leading 'the '/'el '/'la '/'los '/'las ')
        w_bare = re.sub(r"^(?:the|el|la|los|las)\s+", "", w_norm)
        t_bare = re.sub(r"^(?:the|el|la|los|las)\s+", "", t_norm)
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


def fetch_wikipedia_summary(
    show_name: str,
    artist: str = "",
    http_get: Callable = _default_get,
    *,
    lang: str = "en",
    wiki_host: str | None = None,
) -> dict:
    """Lookup show (or host) encyclopedia summary via Wikipedia Search + REST Summary."""
    host = wiki_host or ("es.wikipedia.org" if (lang or "en").strip().lower() == "es" else "en.wikipedia.org")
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
            code, body = http_get(f"https://{host}/w/api.php?{qs}", 15)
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
                f"https://{host}/api/rest_v1/page/summary/{slug}", 15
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


def load_taste_profile(path: str | None = None) -> dict:
    """Load sanitized public policies/taste_profile.json (graceful {} fallback)."""
    target = path or TASTE_PROFILE_PATH
    try:
        if os.path.exists(target):
            with open(target, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def get_topic_keywords(taste_profile: dict | None = None) -> dict[str, tuple[str, ...]]:
    """Return 14 aligned topic keyword groups (preferring taste_profile.json when present)."""
    tp = taste_profile if isinstance(taste_profile, dict) else load_taste_profile()
    tk = tp.get("topic_keywords") if isinstance(tp, dict) else None
    if isinstance(tk, dict) and tk:
        return {
            str(k): tuple(str(w).lower() for w in (v or []) if str(w).strip())
            for k, v in tk.items()
        }
    return TOPIC_KEYWORDS


def _kw_match(kw: str, blob: str) -> bool:
    """Word-boundary match for short ASCII tokens (<=3 chars, e.g. 'ai', 'war'); substring otherwise."""
    k = (kw or "").strip().lower()
    if not k or not blob:
        return False
    if k.isascii() and len(k) <= 3 and k.isalnum():
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(k)}(?![a-z0-9])", blob))
    return k in blob


def _norm_show_title(s: str) -> str:
    nfc = unicodedata.normalize("NFC", s or "").lower()
    return re.sub(r"[\W_]+", " ", nfc, flags=re.UNICODE).strip()


_OWNED_BUCKET_RE = re.compile(r"\s*#?\d{3,4}\s*[-–—~]\s*\d{3,4}\s*$", re.I)
_OWNED_STOP_WORDS = frozenset({
    "the", "a", "an", "of", "in", "on", "to", "for", "and", "is", "are",
    "podcast", "podcasts", "show", "with", "official",
    "el", "la", "los", "las", "de", "del", "un", "una", "con", "por", "para", "en", "y",
})


def normalize_feed_url(url: str) -> str:
    """Normalize an RSS feed URL for stable cross-source equality matching."""
    if not isinstance(url, str):
        return ""
    raw = url.strip()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlsplit(raw)
        host = (parsed.netloc or "").strip().lower()
        if host.startswith("www."):
            host = host[4:]
        path_s = (parsed.path or "").rstrip("/")
        # Keep non-tracking query params sorted
        q_pairs = [
            (k.lower(), v)
            for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
            if not k.lower().startswith(("utm_", "ref", "source", "fbclid", "gclid"))
        ]
        q_str = urllib.parse.urlencode(sorted(q_pairs)) if q_pairs else ""
        if host:
            return f"{host}{path_s}" + (f"?{q_str}" if q_str else "")
    except Exception:
        pass
    return re.sub(r"^https?://(?:www\.)?", "", raw, flags=re.I).rstrip("/").lower()


def _clean_owned_title(s: str) -> str:
    t = unicodedata.normalize("NFC", s or "").lower()
    t = _OWNED_BUCKET_RE.sub("", t)
    t = re.sub(r"\b(?:season|vol|part|temporada)\s*\d+\b", "", t, flags=re.I)
    t = re.sub(r"[\W_]+", " ", t, flags=re.UNICODE).strip()
    t = re.sub(r"^(?:the|el|la|los|las)\s+", "", t)
    t = re.sub(r"\s+(?:podcasts?|show)$", "", t).strip()
    return t


def title_matches_owned(cand_title: str, owned_title: str) -> bool:
    """Match candidate title against an owned fleet title while avoiding false positives."""
    c_clean = _clean_owned_title(cand_title)
    o_clean = _clean_owned_title(owned_title)
    if not c_clean or not o_clean:
        return False
    if c_clean == o_clean:
        return True

    # Exact base-title match (strip subtitles after :, —, –, |, or " - ")
    c_base = _clean_owned_title(re.split(r"\s*(?:[:：|—–]| - )\s*", cand_title or "")[0])
    o_base = _clean_owned_title(re.split(r"\s*(?:[:：|—–]| - )\s*", owned_title or "")[0])
    if c_base and o_base and len(c_base) >= 4 and c_base == o_base:
        return True

    # Guard against derivative fan/recap/summary shows
    if re.search(r"\b(summary|unofficial|recap|companion|fan club)\b", cand_title or "", re.I):
        return False

    c_toks = c_clean.split()
    o_toks = o_clean.split()
    if not c_toks or not o_toks:
        return False

    # Contiguous token-sequence containment when shorter has >=2 significant tokens
    # AND either starts at token 0 (e.g. "Hardcore Literature" in "Hardcore Literature with ...")
    # or covers >=50% of significant tokens.
    shorter, longer = (c_toks, o_toks) if len(c_toks) <= len(o_toks) else (o_toks, c_toks)
    sig_short = [w for w in shorter if w not in _OWNED_STOP_WORDS]
    sig_long = [w for w in longer if w not in _OWNED_STOP_WORDS]
    if len(sig_short) >= 2 and sig_long:
        short_str = " ".join(shorter)
        long_str = " ".join(longer)
        if long_str.startswith(short_str + " ") or (
            len(sig_short) / len(sig_long) >= 0.5
            and re.search(rf"(?:^|\s){re.escape(short_str)}(?:\s|$)", long_str)
        ):
            return True

    # High significant-token Jaccard (>= 0.70, >= 2 overlapping tokens)
    c_set = {w for w in c_toks if w not in _OWNED_STOP_WORDS}
    o_set = {w for w in o_toks if w not in _OWNED_STOP_WORDS}
    if not c_set or not o_set:
        return False
    inter = len(c_set & o_set)
    union = len(c_set | o_set)
    if inter >= 2 and union > 0 and (inter / union) >= 0.70:
        return True
    if len(c_set) == 1 and len(o_set) == 1 and inter == 1 and len(next(iter(c_set))) >= 5:
        return True
    return False


def build_owned_fleet_index(
    pol: dict | None = None,
    gs: dict | None = None,
    *,
    repo_root: str | None = None,
    include_paused: bool = True,
    include_work_order: bool = True,
) -> dict:
    """Build canonical owned-fleet exclusion index across pits, cross-repo owners, anchors, sidecars, approvals & work orders."""
    ids: set[str] = set()
    feeds: set[str] = set()
    names: list[str] = []
    norm_names: set[str] = set()
    slugs: set[str] = set()
    seen_names: set[str] = set()

    def _add_name(raw: str, min_len: int = 4) -> None:
        s = (raw or "").strip()
        if not s:
            return
        n = re.sub(r"[\W_]+", " ", unicodedata.normalize("NFC", s).lower(), flags=re.UNICODE).strip()
        if len(n) >= min_len:
            norm_names.add(n)
            if n not in seen_names:
                seen_names.add(n)
                names.append(s)

    def _add_slug(raw: str) -> None:
        sl = (raw or "").strip().lower()
        if sl and len(sl) >= 3:
            slugs.add(sl)
            norm_names.add(re.sub(r"[^a-z0-9]+", " ", sl).strip())

    def _add_feed(raw: str) -> None:
        nf = normalize_feed_url(raw)
        if nf:
            feeds.add(nf)

    def _add_id(raw) -> None:
        if raw is not None and str(raw).strip().isdigit():
            ids.add(str(raw).strip())

    full_pol = pol if isinstance(pol, dict) else {}
    pipe = full_pol.get("pipeline") if isinstance(full_pol.get("pipeline"), dict) else full_pol

    # 1) pipeline.pits (active + paused)
    for p in (pipe.get("pits") or []):
        if not isinstance(p, dict):
            continue
        if not include_paused and (p.get("status") == "paused" or p.get("mode") == "paused"):
            continue
        _add_name(p.get("search") or "")
        _add_name(p.get("prefix") or "")
        _add_slug(p.get("family") or "")
        _add_feed(p.get("rss") or p.get("feed_url") or "")
        _add_id(p.get("itunes_id"))

    # 2) podcast.owners (cross-repo registry: routines, tf-engine, htf-engine)
    owners = (full_pol.get("podcast") or {}).get("owners") or {}
    if isinstance(owners, dict):
        for show_name, meta in owners.items():
            if show_name.startswith("_"):
                continue
            _add_name(show_name)
            if isinstance(meta, dict):
                _add_feed(meta.get("rss") or meta.get("feed_url") or "")
                _add_id(meta.get("itunes_id"))

    # 3) allocation.series_anchor
    anchors = (full_pol.get("allocation") or {}).get("series_anchor") or {}
    if isinstance(anchors, dict):
        for series_name in anchors.keys():
            if not str(series_name).startswith("_"):
                _add_name(series_name)

    # 4) gate-state approvals (ALL non-refunded approvals — NO 30-day expiry!)
    if isinstance(gs, dict):
        for ap in (gs.get("approvals") or []):
            if not isinstance(ap, dict) or ap.get("refunded"):
                continue
            _add_id(ap.get("itunes_id"))
            _add_name(ap.get("name") or "", min_len=3)
            _add_slug(ap.get("slug") or "")
            _add_feed(ap.get("feed_url") or ap.get("rss") or "")

    # 5) Ship sidecars (podcast/*_onboard.json & state/ships/*.json) + unconsumed pit-work-order.json
    if repo_root:
        for pat in (
            os.path.join(repo_root, "podcast", "*_onboard.json"),
            os.path.join(repo_root, "state", "ships", "*.json"),
        ):
            for sp in sorted(glob.glob(pat)):
                try:
                    with open(sp, encoding="utf-8") as f:
                        sc = json.load(f)
                    if not isinstance(sc, dict):
                        continue
                    if not include_paused and sc.get("paused"):
                        continue
                    _add_name(sc.get("name") or "")
                    _add_name(sc.get("short") or "")
                    _add_slug(sc.get("slug") or "")
                    _add_feed(sc.get("rss") or sc.get("feed_url") or "")
                    _add_id(sc.get("itunes_id"))
                except Exception:
                    pass
        if include_work_order:
            wo_p = os.path.join(repo_root, "state", "pit-work-order.json")
            if os.path.exists(wo_p):
                try:
                    with open(wo_p, encoding="utf-8") as f:
                        wo = json.load(f)
                    if isinstance(wo, dict) and not wo.get("consumed"):
                        _add_id(wo.get("itunes_id"))
                        _add_feed(wo.get("feed_url") or wo.get("rss") or "")
                        _add_name(wo.get("name") or "", min_len=3)
                        _add_name(wo.get("channel_name") or "", min_len=3)
                        _add_name(wo.get("short_name") or "", min_len=3)
                        _add_slug(wo.get("slug") or "")
                except Exception:
                    pass

    return {
        "ids": ids,
        "feeds": feeds,
        "names": names,
        "norm_names": norm_names,
        "slugs": slugs,
    }


def is_owned_candidate(itunes_id, item: dict | None, owned_index: dict | None) -> bool:
    """Return True if candidate matches any owned/managed/backfilling fleet show by ID, RSS feed, or title."""
    if not isinstance(owned_index, dict):
        return False
    if itunes_id is not None and str(itunes_id).strip() in (owned_index.get("ids") or ()):
        return True
    it = item if isinstance(item, dict) else {}
    raw_feed = it.get("feed_url") if isinstance(it.get("feed_url"), str) and it.get("feed_url") else (
        it.get("rss") if isinstance(it.get("rss"), str) else ""
    )
    nf = normalize_feed_url(raw_feed)
    if nf and nf in (owned_index.get("feeds") or ()):
        return True
    name = (it.get("name") or "").strip()
    if name:
        n = re.sub(r"[\W_]+", " ", unicodedata.normalize("NFC", name).lower(), flags=re.UNICODE).strip()
        if n in (owned_index.get("norm_names") or ()):
            return True
        nfkd = unicodedata.normalize("NFKD", name)
        folded_slug = re.sub(
            r"[^a-z0-9]+", "_", "".join(ch for ch in nfkd if not unicodedata.combining(ch)).lower()
        ).strip("_")
        if n.replace(" ", "_") in (owned_index.get("slugs") or ()) or folded_slug in (owned_index.get("slugs") or ()):
            return True
        for owned_name in (owned_index.get("names") or ()):
            if title_matches_owned(name, owned_name):
                return True
    return False


def covered_fleet_subcats(
    taste_profile: dict | None = None,
    *,
    pol: dict | None = None,
    gs: dict | None = None,
) -> set[str]:
    """Return subcategory codes already covered by active (non-paused) fleet shows + non-refunded approvals."""
    tp = taste_profile if isinstance(taste_profile, dict) else load_taste_profile()
    fleet_sub_map = (tp.get("active_fleet_subcats") or {}) if isinstance(tp, dict) else {}
    covered: set[str] = set()

    if isinstance(pol, dict):
        pipe = pol.get("pipeline") if isinstance(pol.get("pipeline"), dict) else pol
        for p in (pipe.get("pits") or []):
            if not isinstance(p, dict) or p.get("status") == "paused" or p.get("mode") == "paused":
                continue
            fam = str(p.get("family") or "").strip()
            for sc in (fleet_sub_map.get(fam) or []):
                if sc:
                    covered.add(str(sc).strip())
    else:
        for subs in fleet_sub_map.values():
            for sc in (subs or []):
                if sc:
                    covered.add(str(sc).strip())

    if isinstance(gs, dict):
        for ap in (gs.get("approvals") or []):
            if not isinstance(ap, dict) or ap.get("refunded"):
                continue
            sc = str(ap.get("target_subcat") or "").strip()
            if sc:
                covered.add(sc)
    return covered


def _strip_arch_base(s: str) -> str:
    head = re.split(r"\s*(?:[:|—–]| - |\(|\bwith\b)\s*", s or "", flags=re.I)[0]
    base = _norm_show_title(head)
    base = re.sub(r"^the\s+", "", base)
    base = re.sub(r"\s+(?:radio|podcast|podcasts|show)$", "", base).strip()
    return base


def _match_archetype_name(arch_name: str, cand_name: str) -> bool:
    a = _norm_show_title(arch_name)
    b = _norm_show_title(cand_name)
    if not a or not b:
        return False
    if a == b:
        return True
    b_head = _norm_show_title(re.split(r"\s*(?:[:|—–]| - )\s*", cand_name or "")[0])
    if b_head and a == b_head:
        return True
    a_head = _norm_show_title(re.split(r"\s*(?:[:|—–]| - |\()\s*", arch_name or "")[0])
    if a_head and len(a_head) >= 8 and a_head == b:
        return True
    if re.search(r"\b(summary|unofficial|recap|companion|fan club)\b", cand_name or "", re.I):
        return False
    a_base = _strip_arch_base(arch_name)
    b_base = _strip_arch_base(cand_name)
    if a_base and b_base and len(a_base) >= 6 and a_base == b_base:
        return True
    return False


def _resolve_gray_zone(cand: dict, ctx: dict | None = None) -> str:
    """Live candidates.json gray_zone is authoritative whenever present (including explicit ''); fallback to ctx only if absent."""
    if isinstance(cand, dict) and "gray_zone" in cand and cand.get("gray_zone") is not None:
        return str(cand.get("gray_zone") or "").strip()
    if isinstance(ctx, dict):
        return str(ctx.get("gray_zone") or "").strip()
    return ""


def infer_topics(
    text_blob: str,
    genres: list[str] | None = None,
    *,
    taste_profile: dict | None = None,
) -> list[str]:
    blob = (" ".join(genres or []) + " " + (text_blob or "")).lower()
    tk_map = get_topic_keywords(taste_profile)
    hits = []
    for topic, kws in tk_map.items():
        if any(_kw_match(kw, blob) for kw in kws):
            hits.append(topic)
    return hits


def classify_candidate_subcat(
    cand: dict,
    ctx: dict | None = None,
    taste_profile: dict | None = None,
    *,
    covered_subcats: set[str] | None = None,
) -> dict:
    """Infer closest 9×39 subcategory code, routines_tier, gap/saturation & S-tier archetype match."""
    tp = taste_profile if isinstance(taste_profile, dict) else load_taste_profile()
    subcats = tp.get("subcategories") or []
    sub_by_code = {str(s.get("code")): s for s in subcats if isinstance(s, dict) and s.get("code")}
    priority_gaps = set(tp.get("priority_gap_subcats") or []) - set(covered_subcats or ())
    saturated = set(tp.get("saturated_subcats") or [])
    archetypes = tp.get("s_tier_rss_archetypes") or []

    ctx = ctx if isinstance(ctx, dict) else {}
    name = str(cand.get("name") or ctx.get("name") or "").strip()
    primary_genre = str(cand.get("genre") or "").strip().lower()
    all_genres = list(dict.fromkeys(
        ([primary_genre] if primary_genre else [])
        + [str(g).strip().lower() for g in (ctx.get("genres") or cand.get("genres") or []) if g]
    ))
    gray_zone = _resolve_gray_zone(cand, ctx)

    # 1) Exact / head match against S-tier RSS archetypes (exact first, head second)
    matched_arch = None
    norm_name = _norm_show_title(name)
    for a in archetypes:
        if isinstance(a, dict) and _norm_show_title(a.get("name") or "") == norm_name and norm_name:
            matched_arch = a
            break
    if matched_arch is None:
        for a in archetypes:
            if isinstance(a, dict) and _match_archetype_name(a.get("name") or "", name):
                matched_arch = a
                break

    forced_code = str(cand.get("s_tier_subcat") or (matched_arch.get("subcat") if matched_arch else "") or "").strip()
    if forced_code and forced_code in sub_by_code:
        s = sub_by_code[forced_code]
        return {
            "subcat": forced_code,
            "domain_id": int(s["domain_id"]),
            "subcat_name": s["name"],
            "routines_tier": s.get("routines_tier") or "core",
            "is_priority_gap": forced_code in priority_gaps,
            "is_saturated": forced_code in saturated,
            "is_s_tier_archetype": bool(matched_arch or cand.get("s_tier_archetype")),
            "matched_archetype": (matched_arch.get("name") if matched_arch else name) if (matched_arch or cand.get("s_tier_archetype")) else "",
            "confidence": "archetype",
        }

    if not subcats:
        return {
            "subcat": "",
            "domain_id": 0,
            "subcat_name": "",
            "routines_tier": "secondary",
            "is_priority_gap": False,
            "is_saturated": False,
            "is_s_tier_archetype": bool(cand.get("s_tier_archetype")),
            "matched_archetype": "",
            "confidence": "unknown",
        }

    # Unambiguous excluded primary genres when no Q3 gray_zone override applies
    if not gray_zone:
        hard_map = {
            "true crime": "9-2",
            "daily news": "2-1",
            "comedy": "8-3",
            "comedy interviews": "8-3",
            "stand-up": "8-3",
            "improv": "8-3",
            "comedy fiction": "8-3",
            "video games": "8-4",
            "animation & manga": "8-4",
        }
        if primary_genre in hard_map and hard_map[primary_genre] in sub_by_code:
            hc = hard_map[primary_genre]
            s = sub_by_code[hc]
            return {
                "subcat": hc,
                "domain_id": int(s["domain_id"]),
                "subcat_name": s["name"],
                "routines_tier": s.get("routines_tier") or "excluded",
                "is_priority_gap": hc in priority_gaps,
                "is_saturated": hc in saturated,
                "is_s_tier_archetype": False,
                "matched_archetype": "",
                "confidence": "genre_hard",
            }

    # 2) Scored classification across all 39 subcategories (title + genres + description + episodes)
    desc = str(ctx.get("full_description") or cand.get("description") or cand.get("desc") or "")[:900].lower()
    ep_titles = " ".join(
        str(e.get("title") if isinstance(e, dict) else e)
        for e in (ctx.get("sampled_episodes") or (cand.get("rss") or {}).get("sample_titles") or [])
    ).lower()
    title_l = name.lower()

    primary_gid = APPLE_GENRE_NAME_TO_ID.get(primary_genre)
    all_gids = {APPLE_GENRE_NAME_TO_ID[g] for g in all_genres if g in APPLE_GENRE_NAME_TO_ID}
    tier_bonus = {"core": 0.30, "secondary": 0.15, "low": 0.05, "excluded": 0.0}

    best_s = None
    best_sc = -1.0
    for s in subcats:
        code = str(s.get("code") or "")
        sc = 0.0
        sub_gids = set(int(g) for g in (s.get("apple_genre_ids") or []))
        if primary_gid and primary_gid in sub_gids:
            sc += 1.8 if primary_gid in _BROAD_PARENT_GIDS else 4.5
        for gid in all_gids:
            if gid == primary_gid:
                continue
            if gid in sub_gids:
                sc += 0.6 if gid in _BROAD_PARENT_GIDS else 1.8

        for kw in (s.get("keywords") or []):
            if _kw_match(kw, title_l):
                sc += 4.2
            elif _kw_match(kw, desc):
                sc += 2.0
            elif _kw_match(kw, ep_titles):
                sc += 1.0

        # New-Age / spiritual awakening shows filed under Religion & Spirituality -> 5-4 (avoid leaking into 6-1 History)
        if code == "5-4" and primary_gid == 1314 and re.search(r"\b(awakening|soul|divine|chakra|healing|manifest|spiritual journey)\b", f"{title_l} {desc}"):
            sc += 4.0

        # Q3 gray-zone alignment nudges
        if gray_zone == "english_flow_exam" and code in ("1-1", "1-2"):
            sc += 4.0
        elif gray_zone == "longform_policy_investigative" and code in ("2-2", "2-3"):
            sc += 3.0
        elif gray_zone == "nonfiction_humanities_analysis" and code in ("6-4", "8-5", "9-4"):
            sc += 2.2

        if sc > 0:
            sc += tier_bonus.get(str(s.get("routines_tier") or ""), 0.0)
        if sc > best_sc:
            best_sc = sc
            best_s = s

    if not best_s or best_sc <= 0:
        return {
            "subcat": "",
            "domain_id": 0,
            "subcat_name": "",
            "routines_tier": "secondary",
            "is_priority_gap": False,
            "is_saturated": False,
            "is_s_tier_archetype": bool(cand.get("s_tier_archetype")),
            "matched_archetype": "",
            "confidence": "unknown",
        }

    code = str(best_s["code"])
    return {
        "subcat": code,
        "domain_id": int(best_s["domain_id"]),
        "subcat_name": best_s["name"],
        "routines_tier": best_s.get("routines_tier") or "secondary",
        "is_priority_gap": code in priority_gaps,
        "is_saturated": code in saturated,
        "is_s_tier_archetype": bool(cand.get("s_tier_archetype")),
        "matched_archetype": name if cand.get("s_tier_archetype") else "",
        "confidence": "keyword_genre" if best_sc >= 3.5 else "genre_fallback",
    }


def active_cooldown_subcats(gs: dict | None, rounds: int = 2) -> list[str]:
    """Return recently approved non-refunded target_subcats subject to soft domain cooldown."""
    if not isinstance(gs, dict) or rounds <= 0:
        return []
    approvals = gs.get("approvals") or []
    effective = [
        a for a in approvals
        if isinstance(a, dict) and not a.get("refunded") and (a.get("target_subcat") or "").strip()
    ]
    out: list[str] = []
    for a in reversed(effective[-rounds:]):
        sc = str(a.get("target_subcat") or "").strip()
        if sc and sc not in out:
            out.append(sc)
    return out


def load_user_taste_profile(
    ting_export_path: str = TING_EXPORT_PATH,
    policies_path: str = POL_PATH,
    taste_profile_path: str | None = None,
    lang: str = "en",
) -> dict:
    """Build user topic affinity profile (supporting trail/ting_export.json & ting-tree/v2) & active fleet counts."""
    lk = (lang or "en").strip().lower()
    taste_profile = load_taste_profile(taste_profile_path)
    user_topic_counts: dict[str, int] = {}
    collection_names: list[str] = []
    sub_count = 0
    if os.path.exists(ting_export_path):
        try:
            with open(ting_export_path, encoding="utf-8") as f:
                te = json.load(f)
            if isinstance(te, dict) and te.get("schema") == "ting-tree/v2" and isinstance(te.get("collections"), list):
                for col in (te.get("collections") or []):
                    if not isinstance(col, dict):
                        continue
                    nm = (col.get("name") or col.get("collection") or "").strip()
                    if nm:
                        collection_names.append(nm)
                        for tp in infer_topics(nm, taste_profile=taste_profile):
                            user_topic_counts[tp] = user_topic_counts.get(tp, 0) + 2
                    for ch in (col.get("channels") or []):
                        if not isinstance(ch, dict):
                            continue
                        sub_count += 1
                        blob = " ".join(
                            [
                                str(ch.get("title") or ""),
                                str(ch.get("excerpt") or "")[:200],
                                " ".join(str(t) for t in (ch.get("tags") or [])),
                            ]
                        )
                        for tp in infer_topics(blob, taste_profile=taste_profile):
                            user_topic_counts[tp] = user_topic_counts.get(tp, 0) + 1
            else:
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
                        for tp in infer_topics(blob, taste_profile=taste_profile):
                            user_topic_counts[tp] = user_topic_counts.get(tp, 0) + 1
                    for col in (unit_a.get("subscription_tree") or unit_a.get("collections") or unit_a.get("tree") or []):
                        if isinstance(col, dict):
                            nm = (col.get("collection") or col.get("name") or "").strip()
                            if nm:
                                collection_names.append(nm)
                                for tp in infer_topics(nm, taste_profile=taste_profile):
                                    user_topic_counts[tp] = user_topic_counts.get(tp, 0) + 2
        except Exception:
            pass

    fleet_topic_counts: dict[str, int] = {}
    active_shows: list[str] = []
    if lk != "es" and os.path.exists(policies_path):
        try:
            with open(policies_path, encoding="utf-8") as f:
                pol = json.load(f)
            for p in ((pol.get("pipeline") or {}).get("pits") or []):
                if not isinstance(p, dict) or p.get("status") == "paused":
                    continue
                fam = p.get("family") or ""
                nm = p.get("search") or p.get("prefix") or fam
                active_shows.append(nm)
                topics = set(_CORE_FLEET_TOPICS.get(fam, ()))
                topics |= set(infer_topics(f"{nm} {p.get('note') or ''}", taste_profile=taste_profile))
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
        "taste_profile": taste_profile,
    }


def score_fleet_diversity(
    cand_topics: list[str],
    profile: dict,
    *,
    subcat_info: dict | None = None,
) -> dict:
    """Compute portfolio diversity score (0-10) & overlap/complementary/gap/saturation summary."""
    fleet_counts = profile.get("fleet_topic_counts") or {}
    user_counts = profile.get("user_topic_counts") or {}
    subcat_info = subcat_info if isinstance(subcat_info, dict) else {}
    is_gap = bool(subcat_info.get("is_priority_gap"))
    is_sat = bool(subcat_info.get("is_saturated"))
    is_low_tier = str(subcat_info.get("routines_tier") or "") == "low"
    sub_code = str(subcat_info.get("subcat") or "")
    sub_name = str(subcat_info.get("subcat_name") or "")

    if not cand_topics and not sub_code:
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

    # Start at 5.0; reward genuinely new fleet domains (+2.2 each) & priority 0-show gaps (+1.8),
    # penalize heavy overlap, saturated 8-1 deep interviews (-1.5), and low-tier B/C subcats (-1.5)
    score = 5.0 + min(4.5, len(complementary) * 2.2)
    heavy_overlap = sum(1 for t in overlap if fleet_counts.get(t, 0) >= 2)
    score -= min(3.5, heavy_overlap * 1.4 + (len(overlap) - heavy_overlap) * 0.4)
    if affinity:
        score += min(1.5, len(affinity) * 0.6)
    if is_gap:
        score += 1.8
    if is_sat:
        score -= 1.5
    if is_low_tier:
        score -= 1.5
    score = round(max(0.0, min(10.0, score)), 1)

    parts = []
    if is_gap and sub_code:
        parts.append(f"優先 0 檔缺口補位：{sub_code} {sub_name}".strip())
    if is_sat and sub_code:
        parts.append(f"已飽和區（{sub_code} 深度訪談三檔重疊，須具高度題材區隔）")
    if is_low_tier and sub_code:
        parts.append(f"低優先分層（{sub_code} {sub_name}，預設降權）".strip())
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
    lang: str = "en",
) -> dict:
    """Build a complete deep context dossier for one candidate."""
    now_ts = time.time() if now_ts is None else now_ts
    lk = (lang or item.get("lang") or "en").strip().lower()
    lp = lang_paths(lk)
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

    reviews = fetch_apple_reviews(iid, markets=lp["markets"], http_get=http_get)
    wiki = fetch_wikipedia_summary(name, artist=artist, http_get=http_get, lang=lk, wiki_host=lp["wiki_host"])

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
    taste_profile = profile.get("taste_profile") if isinstance(profile.get("taste_profile"), dict) else load_taste_profile()
    topics = infer_topics(topic_blob, genres=genres, taste_profile=taste_profile)
    subcat_info = classify_candidate_subcat(
        item,
        ctx={"genres": genres, "full_description": full_desc, "sampled_episodes": rss_deep.get("sampled_episodes") or []},
        taste_profile=taste_profile,
    )
    div = score_fleet_diversity(topics, profile, subcat_info=subcat_info)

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
        "inferred_subcat": subcat_info["subcat"],
        "inferred_domain_id": subcat_info["domain_id"],
        "inferred_subcat_name": subcat_info["subcat_name"],
        "routines_tier": subcat_info["routines_tier"],
        "is_priority_gap": subcat_info["is_priority_gap"],
        "is_saturated": subcat_info["is_saturated"],
        "is_s_tier_archetype": subcat_info["is_s_tier_archetype"],
        "matched_archetype": subcat_info["matched_archetype"],
        "subcat_confidence": subcat_info["confidence"],
        "gray_zone": str(item.get("gray_zone") or ""),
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


def _stratified_pick_keys(
    items: dict,
    ctx_items: dict,
    taste_profile: dict,
    *,
    top_n: int = 22,
    pol: dict | None = None,
    gs: dict | None = None,
) -> list[str]:
    """Select up to top_n actionable keys across all 4 tracks (aligned with gate.py) + all search_hints & S-tier archetypes."""
    eligible = []
    hint_keys = []
    arch_keys = []

    pipe = (pol.get("pipeline") if isinstance(pol, dict) and isinstance(pol.get("pipeline"), dict) else (pol or {}))
    fv3 = ((pipe.get("curation") or {}).get("funnel_v3") or {})
    cooldown_rounds = int(fv3.get("domain_cooldown_rounds", 2))
    cooldown_set = set(active_cooldown_subcats(gs, rounds=cooldown_rounds))

    def _nm(s: str) -> str:
        return re.sub(r"[\W_]+", " ", unicodedata.normalize("NFC", s or "").lower(), flags=re.UNICODE).strip()

    owned_idx = build_owned_fleet_index(
        pol if isinstance(pol, dict) else {},
        gs if isinstance(gs, dict) else {},
        repo_root=_REPO if isinstance(pol, dict) and pol else None,
    )
    covered_subs = covered_fleet_subcats(taste_profile, pol=pol, gs=gs)
    excluded_names: set[str] = set()
    excluded_ids: set[str] = set()
    for vt in ((gs or {}).get("vetoes") or []):
        if isinstance(vt, dict):
            if vt.get("itunes_id"):
                excluded_ids.add(str(vt["itunes_id"]))
            for field in ("title", "name", "slug"):
                v_nm = _nm(vt.get(field) or "")
                if len(v_nm) >= 3:
                    excluded_names.add(v_nm)

    for k, v in items.items():
        if not isinstance(v, dict) or not str(k).isdigit():
            continue
        if str(k) in excluded_ids or _nm(v.get("name") or "") in excluded_names:
            continue
        if is_owned_candidate(k, v, owned_idx):
            continue
        if v.get("vetoed") or (v.get("status") or "").lower() in ("avoid", "excluded", "vetoed", "paused", "active"):
            continue
        if v.get("hard_reject_reason"):
            continue
        cov = latest_coverage_of(v)
        if cov.get("status") not in ("absent", "incomplete_or_stale"):
            continue
        rss = v.get("rss") or {}
        if not (rss.get("eps_week") or 0) > 0:
            if not (rss.get("itunes_type") == "serial" and (rss.get("items") or 0) >= 6):
                continue
        ctx = ctx_items.get(str(k)) or {}
        sub = classify_candidate_subcat(v, ctx, taste_profile, covered_subcats=covered_subs)
        gray_zone = _resolve_gray_zone(v, ctx)
        if sub.get("routines_tier") == "excluded" and not gray_zone:
            continue
        v2 = (v.get("score") or {}).get("v2")
        sc = float(v2.get("total") if isinstance(v2, dict) else (v2 or 0))
        peren = float(v2.get("perennial") if isinstance(v2, dict) else 0)
        learn = float(v2.get("learning") if isinstance(v2, dict) else 0)
        div_sc = float(ctx.get("fleet_diversity_score") or (7.5 if sub.get("is_priority_gap") else 5.0))
        chart_rank = v.get("chart_rank") or {}
        best_rk = min((int(x) for x in chart_rank.values() if isinstance(x, (int, float)) and x > 0), default=99)
        non_chart_bonus = 6.0 if (v.get("seed_source") == "search_hints" or best_rk > 15) else 0.0
        longtail = peren * 2.2 + learn * 1.8 + div_sc * 2.5 + non_chart_bonus + (4.0 if sub.get("is_priority_gap") else 0.0)
        rating = float(v.get("rating") or 0)
        sub_code = sub.get("subcat") or ""
        rec = {
            "key": str(k), "score": sc, "longtail": longtail, "peren": peren,
            "sub": sub, "gray_zone": gray_zone, "rating": rating,
            "cooldown": bool(sub_code and sub_code in cooldown_set),
            "seed_source": v.get("seed_source") or "",
            "cov_ratio": cov.get("best_ratio") if cov.get("best_ratio") is not None else (0.0 if cov.get("status") == "absent" else 0.5),
        }
        eligible.append(rec)
        if rec["seed_source"] == "search_hints":
            hint_keys.append(str(k))
        if sub.get("is_s_tier_archetype"):
            arch_keys.append(rec)

    picked: list[str] = []
    seen: set[str] = set()
    sub_counts: dict[str, int] = {}

    def _add(rec_or_key, subcode: str = ""):
        k = rec_or_key["key"] if isinstance(rec_or_key, dict) else str(rec_or_key)
        if k in seen:
            return False
        seen.add(k)
        picked.append(k)
        if subcode:
            sub_counts[subcode] = sub_counts.get(subcode, 0) + 1
        return True

    # Track 3 first (aligned with gate.py#build_stratified_pool): actionable S-tier archetypes (up to 6)
    for rec in sorted(arch_keys, key=lambda r: (1 if r["cooldown"] else 0, r["cov_ratio"], -r["peren"], -r["score"]))[:6]:
        _add(rec, rec["sub"].get("subcat") or "")

    # Track 1: Overall top (penalize cooling & low-tier subcats; cap 2 per subcat)
    t1_cap = max(5, top_n // 3)
    t1_n = 0
    t1_sub_counts: dict[str, int] = {}
    for rec in sorted(
        [r for r in eligible if r["key"] not in seen],
        key=lambda r: -(r["score"] - (6.0 if r["cooldown"] else 0.0) - (12.0 if r["sub"].get("routines_tier") == "low" else 0.0)),
    ):
        if t1_n >= t1_cap:
            break
        sc_code = rec["sub"].get("subcat") or ""
        cap = 1 if rec["cooldown"] else 2
        if sc_code and t1_sub_counts.get(sc_code, 0) >= cap:
            continue
        if _add(rec, sc_code):
            t1_n += 1
            if sc_code:
                t1_sub_counts[sc_code] = t1_sub_counts.get(sc_code, 0) + 1

    # Track 2: Priority gap & longtail ignoring heat (non-cooling, cap 2 per subcat)
    t2_cap = max(5, top_n // 3)
    t2_n = 0
    gap_pool = [
        r for r in eligible
        if r["key"] not in seen
        and not r["cooldown"]
        and (r["sub"].get("is_priority_gap") or r["seed_source"] == "search_hints")
    ]
    gap_sub_counts: dict[str, int] = {}
    for rec in sorted(gap_pool, key=lambda r: -r["longtail"]):
        if t2_n >= t2_cap:
            break
        sc_code = rec["sub"].get("subcat") or ""
        if sc_code and gap_sub_counts.get(sc_code, 0) >= 2:
            continue
        if _add(rec, sc_code):
            t2_n += 1
            if sc_code:
                gap_sub_counts[sc_code] = gap_sub_counts.get(sc_code, 0) + 1

    # Track 4: Chaos wildcards (high rating or gray_zone, non-saturated, fresh subcats)
    t4_n = 0
    wc_pool = [r for r in eligible if r["key"] not in seen and not r["sub"].get("is_saturated")]
    for rec in sorted(
        wc_pool,
        key=lambda r: -(
            (5.0 if r["rating"] >= 4.5 else 0.0)
            + (4.0 if r["gray_zone"] else 0.0)
            + (4.0 if (r["sub"].get("subcat") and sub_counts.get(r["sub"].get("subcat"), 0) == 0) else 0.0)
            - (4.0 if (r["sub"].get("routines_tier") == "low" and not r["gray_zone"]) else 0.0)
            - (8.0 if r["cooldown"] else 0.0)
            + r["peren"]
        ),
    ):
        if t4_n >= 3:
            break
        if _add(rec, rec["sub"].get("subcat") or ""):
            t4_n += 1

    # Fill up to top_n with remaining highest-longtail eligible
    for rec in sorted(eligible, key=lambda r: (1 if r["cooldown"] else 0, -r["longtail"])):
        if len(picked) >= top_n:
            break
        _add(rec, rec["sub"].get("subcat") or "")

    # Always include all actionable search_hints seeds
    for hk in hint_keys:
        _add(hk)

    return picked


def enrich_top_candidates(
    *,
    top_n: int = 22,
    force: bool = False,
    lang: str = "en",
    cand_path: str | None = None,
    ctx_path: str | None = None,
    pol_path: str = POL_PATH,
    ting_path: str | None = None,
    taste_profile_path: str | None = None,
    http_get: Callable = _default_get,
    sleep_s: float = 0.4,
) -> dict:
    """Enrich stratified 4-track top N eligible candidates + search_hints & S-tier archetypes."""
    lk = (lang or "en").strip().lower()
    lp = lang_paths(lk)
    eff_cand = cand_path or lp["cand_path"]
    eff_ctx = ctx_path or lp["ctx_path"]
    eff_tp = taste_profile_path or lp["taste_profile_path"]
    eff_ting = ting_path if ting_path is not None else ("" if lk == "es" else TING_EXPORT_PATH)

    if not os.path.exists(eff_cand):
        return load_context_cache(eff_ctx)
    with open(eff_cand, encoding="utf-8") as f:
        db = json.load(f)
    items = (db.get("items") if isinstance(db, dict) else {}) or {}

    profile = load_user_taste_profile(
        ting_export_path=eff_ting,
        policies_path=pol_path,
        taste_profile_path=eff_tp,
        lang=lk,
    )
    taste_profile = profile.get("taste_profile") or {}
    cache = load_context_cache(eff_ctx)
    cache["lang"] = lk
    # Auto-evict legacy mojibake/U+FFFD cached dossiers so they re-enrich cleanly under UTF-8 decoding
    cached_items = cache.get("items")
    if isinstance(cached_items, dict):
        for ck in list(cached_items.keys()):
            try:
                if _MOJIBAKE_RE.search(json.dumps(cached_items[ck], ensure_ascii=False)):
                    cached_items.pop(ck, None)
            except Exception:
                pass
    cache["fleet_profile"] = {
        "active_shows": [] if lk == "es" else profile["active_shows"],
        "top_user_topics": profile["top_user_topics"],
        "fleet_topic_counts": {} if lk == "es" else profile["fleet_topic_counts"],
        "collection_count": profile.get("collection_count", 0),
    }

    pol_data = {}
    if os.path.exists(pol_path):
        try:
            with open(pol_path, encoding="utf-8") as f:
                pol_data = json.load(f)
        except Exception:
            pol_data = {}
    gs_data = {}
    gs_path = lp["gate_state_path"] if cand_path is None else os.path.join(os.path.dirname(eff_cand) or ".", "gate_es.json" if lk == "es" else "gate-state.json")
    if os.path.exists(gs_path):
        try:
            with open(gs_path, encoding="utf-8") as f:
                gs_data = json.load(f)
        except Exception:
            gs_data = {}

    picked_keys = _stratified_pick_keys(
        items, cache.get("items") or {}, taste_profile, top_n=top_n,
        pol=({} if lk == "es" else pol_data), gs=gs_data
    )
    picked_map = {k: items[k] for k in picked_keys if k in items}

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
            # Update live coverage, 9x39 subcat & 14-topic diversity fields even on cache hit
            cov = latest_coverage_of(v)
            cached["coverage_status"] = cov.get("status") or cached.get("coverage_status") or "unknown"
            cached["coverage_ratio"] = cov.get("best_ratio")
            cached["coverage_stale_days"] = cov.get("stale_days")
            cached["coverage_gap_summary"] = cov.get("gap_summary") or cached.get("coverage_gap_summary") or ""
            cached["gray_zone"] = _resolve_gray_zone(v, cached)
            topic_blob = " ".join([
                str(cached.get("name") or v.get("name") or ""),
                str(cached.get("artist") or v.get("artist") or ""),
                str(cached.get("full_description") or v.get("description") or "")[:800],
                str((cached.get("wikipedia") or {}).get("extract") or ""),
                " ".join(e.get("title") or "" for e in (cached.get("sampled_episodes") or []) if isinstance(e, dict)),
            ])
            topics = infer_topics(topic_blob, genres=cached.get("genres") or v.get("genres") or [], taste_profile=taste_profile)
            cached["topics"] = topics
            subcat_info = classify_candidate_subcat(v, cached, taste_profile)
            cached["inferred_subcat"] = subcat_info["subcat"]
            cached["inferred_domain_id"] = subcat_info["domain_id"]
            cached["inferred_subcat_name"] = subcat_info["subcat_name"]
            cached["routines_tier"] = subcat_info["routines_tier"]
            cached["is_priority_gap"] = subcat_info["is_priority_gap"]
            cached["is_saturated"] = subcat_info["is_saturated"]
            cached["is_s_tier_archetype"] = subcat_info["is_s_tier_archetype"]
            cached["matched_archetype"] = subcat_info["matched_archetype"]
            cached["subcat_confidence"] = subcat_info["confidence"]
            div = score_fleet_diversity(topics, profile, subcat_info=subcat_info)
            cached.update(div)
            reused += 1
            continue
        dossier = enrich_one(k, v, profile, http_get=http_get, now_ts=now_ts, lang=lk)
        cache.setdefault("items", {})[k] = dossier
        refreshed += 1
        if sleep_s > 0:
            time.sleep(sleep_s)

    save_context_cache(cache, eff_ctx)
    print(
        f"[context_enrich:{lk}] targets={len(picked_map)} refreshed={refreshed} reused={reused} "
        f"total_cached={len(cache.get('items') or {})} collections={profile.get('collection_count', 0)}"
    )
    return cache


def main() -> int:
    ap = argparse.ArgumentParser(description="Build deep context dossiers for 4-track podcast candidates.")
    ap.add_argument("--lang", choices=["en", "es"], default="en")
    ap.add_argument("--top", type=int, default=22)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    enrich_top_candidates(top_n=args.top, force=args.force, lang=args.lang)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
