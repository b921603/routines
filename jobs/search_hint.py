"""搜尋提示層（海選輔助）：外部提示 → 候選名 → 自有探測 → 通過才採用。

設計原則
- 提示只是「線索」（例：AI 搜尋的答案文字、人工貼入的清單）。線索本身不被採信。
- 每個候選名必須經本模組自有探測：iTunes 精確名稱比對（取得 feedUrl）→ RSS 實抓驗證。
  探測通過才進入 accepted；否則 rejected 並寫明原因。
- 不改 policies.json、不改 candidates.json；只寫 state/search_hints.json（可審計）。
- 網路錯誤：429/5xx/逾時 指數退避重試；404/明確拒絕 不重試。

用法：python3 jobs/search_hint.py hints/<file>.txt [--dry]   （離線：--dry 只抽取不探測）
"""
import json, os, re, sys, time, datetime, urllib.parse
import xml.etree.ElementTree as ET

try:
    import requests
except Exception:          # 離線測試環境可無 requests
    requests = None

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, "state", "search_hints.json")
ITUNES = "https://itunes.apple.com/search"
UA = {"User-Agent": "Mozilla/5.0 (compatible; podcast-discovery/1.0)"}

# 探測門檻（與海選 rubric 對齊的最低限度；調整需記錄於 DESIGN）
MIN_ITEMS = 10
MIN_ENCLOSURE_RATIO = 0.8
MIN_MEDIAN_MIN = 15
MAX_LATEST_DAYS = 180


def norm(s):
    s = (s or "").lower().replace("’", "'").replace("“", '"').replace("”", '"')
    s = re.sub(r"[^\w\s]", " ", s)
    if s.startswith("the "):
        s = s[4:]
    return re.sub(r"\s+", " ", s).strip()


def _alias(n):
    """別名正規化：去尾綴 podcast/podcasts（僅此一種）。"""
    return re.sub(r"\s+podcasts?$", "", n or "").strip()


# ── 1. 抽取候選名 ─────────────────────────────────────────────
_BULLET = re.compile(r"^\s*(?:[-*•]|\d{1,2}[.)、])\s+(.+?)\s*$")
_BOLD = re.compile(r"\*\*([^*]{3,120})\*\*")


def extract_candidates(text):
    """從提示文字抽出可能的節目名（去重、保序）。
    規則：粗體 **名稱**；或條列行首的名稱（於 ' — ' / ' - ' / '：' / ':' 前截取）。"""
    found = []
    for m in _BOLD.finditer(text or ""):
        found.append(m.group(1))
    for line in (text or "").splitlines():
        m = _BULLET.match(line)
        if m and "**" not in line:
            head = re.split(r"\s+[—–-]\s+|[:：]", m.group(1))[0]
            found.append(head)
    out, seen = [], set()
    for f in found:
        f = re.sub(r"[*_`]", "", f).strip().strip("“”\"'「」《》")
        if len(f) < 3 or len(f) > 120:
            continue
        k = norm(f)
        if k and k not in seen:
            seen.add(k)
            out.append(f)
    return out


# ── 2. 網路（可注入以便離線測試）─────────────────────────────
def http_get(url, *, timeout=30, retries=3, sleep=time.sleep, get=None):
    """→ (status, text|None, err|None)。429/5xx/逾時退避重試；4xx（非429）不重試。"""
    get = get or (lambda u: requests.get(u, headers=UA, timeout=timeout))
    last = None
    for k in range(retries + 1):
        try:
            r = get(url)
            if r.status_code in (429, 500, 502, 503, 504):
                last = f"HTTP {r.status_code}"
            elif r.status_code != 200:
                return r.status_code, None, f"HTTP {r.status_code}"
            else:
                return 200, r.text, None
        except Exception as e:           # 逾時／連線
            last = type(e).__name__
        if k < retries:
            sleep(5 * (2 ** k))
    return None, None, last


# ── 3. 探測 ───────────────────────────────────────────────
def itunes_match(name, get=None):
    """iTunes 搜尋 → 只接受『正規化後名稱完全相等』的結果；多個取 trackCount 最大。
    → (hit dict|None, reason)"""
    q = urllib.parse.urlencode({"term": name, "entity": "podcast", "limit": 25})
    st, body, err = http_get(f"{ITUNES}?{q}", get=get)
    if st != 200:
        return None, f"itunes {err}"
    try:
        results = json.loads(body).get("results", [])
    except Exception:
        return None, "itunes 解析失敗"
    want = norm(name)
    exact = [r for r in results if norm(r.get("collectionName")) == want and r.get("feedUrl")]
    if not exact:
        # 別名（保守）：只去掉尾綴 podcast/podcasts 後再做精確比對（兩邊同規則）
        want2 = _alias(want)
        exact = [r for r in results
                 if _alias(norm(r.get("collectionName"))) == want2 and r.get("feedUrl")]
        if exact and len({norm(r.get("collectionName")) for r in exact}) > 1:
            return None, "別名比對多義（拒絕）"
    if not exact:
        return None, "無精確名稱匹配"
    best = max(exact, key=lambda r: r.get("trackCount") or 0)
    return best, "ok"


def _parse_dt(s):
    for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z"):
        try:
            return datetime.datetime.strptime(s.strip(), fmt)
        except Exception:
            pass
    return None


def _dur_min(s):
    """itunes:duration → 分鐘。支援 'SS' / 'MM:SS' / 'HH:MM:SS'。無法解析回 None。"""
    s = (s or "").strip()
    if not s:
        return None
    if ":" not in s:
        return int(s) / 60 if s.isdigit() else None
    parts = s.split(":")
    if not all(p.isdigit() for p in parts):
        return None
    sec = 0
    for p in parts:
        sec = sec * 60 + int(p)
    return sec / 60


def rss_profile(xml_text, now=None):
    """解析 RSS → 指標（items、enclosure 比例、中位長度、最新日期）。"""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    root = ET.fromstring(xml_text)
    ns = {"itunes": "http://www.itunes.com/dtds/podcast-1.0.dtd"}
    items = root.findall("./channel/item")
    enc = sum(1 for it in items if it.find("enclosure") is not None)
    durs = []
    dates = []
    for it in items:
        d = it.findtext("itunes:duration", default="", namespaces=ns)
        m = _dur_min(d)
        if m is not None:
            durs.append(m)
        pd = _parse_dt(it.findtext("pubDate", default=""))
        if pd:
            dates.append(pd if pd.tzinfo else pd.replace(tzinfo=datetime.timezone.utc))
    durs.sort()
    med = durs[len(durs) // 2] if durs else None
    latest = max(dates) if dates else None
    return {
        "items": len(items),
        "enclosure_ratio": round(enc / len(items), 3) if items else 0.0,
        "median_min": round(med, 1) if med is not None else None,
        "latest_days": (now - latest).days if latest else None,
        "language": root.findtext("./channel/language") or "",
    }


def verdict(p):
    """→ (accepted, [failed reasons])"""
    bad = []
    if p["items"] < MIN_ITEMS:
        bad.append(f"items {p['items']}<{MIN_ITEMS}")
    if p["enclosure_ratio"] < MIN_ENCLOSURE_RATIO:
        bad.append(f"enclosure {p['enclosure_ratio']}<{MIN_ENCLOSURE_RATIO}")
    if p["median_min"] is not None and p["median_min"] < MIN_MEDIAN_MIN:
        bad.append(f"median {p['median_min']}min<{MIN_MEDIAN_MIN}")
    if p["latest_days"] is None or p["latest_days"] > MAX_LATEST_DAYS:
        bad.append(f"latest {p['latest_days']}d>{MAX_LATEST_DAYS}")
    return (not bad), bad


def probe(name, *, get=None, sleep=time.sleep, now=None):
    """單一候選的完整探測。→ dict（accepted, reason, feed_url, profile）"""
    hit, why = itunes_match(name, get=get)
    if not hit:
        return {"name": name, "accepted": False, "reason": why}
    feed = hit["feedUrl"]
    st, xml, err = http_get(feed, get=get, sleep=sleep, timeout=60)
    if st != 200:
        return {"name": name, "accepted": False, "reason": f"rss {err}",
                "feed_url": feed, "itunes_id": str(hit.get("collectionId"))}
    try:
        prof = rss_profile(xml, now=now)
    except Exception as e:
        return {"name": name, "accepted": False, "reason": f"rss 解析失敗 {type(e).__name__}",
                "feed_url": feed}
    ok, bad = verdict(prof)
    return {"name": name, "accepted": ok, "reason": "ok" if ok else "; ".join(bad),
            "feed_url": feed, "itunes_id": str(hit.get("collectionId")),
            "track_count": hit.get("trackCount"), "profile": prof}


def run(text, *, source, out=OUT, dry=False, get=None, sleep=time.sleep, now=None):
    names = extract_candidates(text)
    res = {"source": source, "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
           "extracted": names, "results": []}
    if not dry:
        for n in names:
            res["results"].append(probe(n, get=get, sleep=sleep, now=now))
            sleep(1.5)                       # 禮貌節流
    res["accepted"] = [r["name"] for r in res["results"] if r.get("accepted")]
    res["rejected"] = [{"name": r["name"], "reason": r["reason"]}
                       for r in res["results"] if not r.get("accepted")]
    if out and not dry:
        if os.path.exists(out):
            with open(out, encoding="utf-8") as f:
                prev = json.load(f)
        else:
            prev = []
        prev.append(res)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            json.dump(prev, f, ensure_ascii=False, indent=1)
    return res


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(0)
    path = sys.argv[1]
    txt = open(path, encoding="utf-8").read()
    r = run(txt, source=os.path.basename(path), dry="--dry" in sys.argv)
    print(json.dumps({k: r[k] for k in ("extracted", "accepted", "rejected")}, ensure_ascii=False, indent=1))
