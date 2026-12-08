"""搜尋提示層離線測試（零網路）。python3 -m unittest tests/test_search_hint.py -v"""
import datetime, json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "jobs"))
import search_hint as S

NOW = datetime.datetime(2026, 12, 8, tzinfo=datetime.timezone.utc)


class R:
    def __init__(self, code, text=""):
        self.status_code, self.text = code, text


def rss(n_items=12, enc=True, dur="00:45:00", pub="Mon, 30 Nov 2026 10:00:00 +0000", lang="en"):
    items = []
    for i in range(n_items):
        e = '<enclosure url="https://x/a.mp3" type="audio/mpeg"/>' if enc else ""
        items.append(f"<item><title>e{i}</title><pubDate>{pub}</pubDate>{e}"
                     f"<itunes:duration>{dur}</itunes:duration></item>")
    return ('<?xml version="1.0"?><rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">'
            f"<channel><title>T</title><language>{lang}</language>{''.join(items)}</channel></rss>")


def itunes(*names_counts):
    res = [{"collectionName": n, "feedUrl": f"https://feed/{i}", "trackCount": c, "collectionId": i}
           for i, (n, c) in enumerate(names_counts)]
    return json.dumps({"results": res})


class ExtractTests(unittest.TestCase):
    def test_bold_bullet_quotes_dedup(self):
        txt = "1. **Hidden Brain** — x\n- Radiolab: y\n* **hidden brain**\n2) \"Conversations with Tyler\""
        self.assertEqual(S.extract_candidates(txt), ["Hidden Brain", "Radiolab", "Conversations with Tyler"])

    def test_ignores_too_short(self):
        self.assertEqual(S.extract_candidates("- ab\n- Real Show Name"), ["Real Show Name"])


class MatchTests(unittest.TestCase):
    def test_exact_only_no_substring(self):
        get = lambda u: R(200, itunes(("On Being with Krista Tippett | 5 minute summaries", 20)))
        hit, why = S.itunes_match("On Being with Krista Tippett", get=get)
        self.assertIsNone(hit)
        self.assertEqual(why, "無精確名稱匹配")

    def test_picks_largest_exact(self):
        get = lambda u: R(200, itunes(("The Daily", 10), ("The Daily", 2794)))
        hit, _ = S.itunes_match("The Daily", get=get)
        self.assertEqual(hit["trackCount"], 2794)

    def test_podcast_suffix_alias(self):
        get = lambda u: R(200, itunes(("Radiolab", 900)))
        hit, why = S.itunes_match("Radiolab Podcast", get=get)
        self.assertIsNotNone(hit, why)

    def test_exact_beats_alias(self):
        get = lambda u: R(200, itunes(("Radiolab", 900), ("Radiolab Podcast", 10)))
        hit, _ = S.itunes_match("Radiolab Podcast", get=get)
        self.assertEqual(hit["collectionName"], "Radiolab Podcast")

    def test_alias_ambiguous_rejected(self):
        # 查詢無精確相符；兩個不同名稱經別名都對應到 Radiolab → 多義拒絕
        get = lambda u: R(200, itunes(("Radiolab", 900), ("Radiolab Podcasts", 10)))
        hit, why = S.itunes_match("Radiolab Podcast", get=get)
        self.assertIsNone(hit)
        self.assertIn("多義", why)


class ProbeTests(unittest.TestCase):
    def _get(self, feed_text, feed_code=200):
        def get(u):
            if "itunes" in u:
                return R(200, itunes(("Good Show", 300)))
            return R(feed_code, feed_text)
        return get

    def test_accept_good_feed(self):
        r = S.probe("Good Show", get=self._get(rss()), sleep=lambda s: None, now=NOW)
        self.assertTrue(r["accepted"], r)
        self.assertEqual(r["profile"]["items"], 12)

    def test_reject_no_enclosures(self):
        r = S.probe("Good Show", get=self._get(rss(enc=False)), sleep=lambda s: None, now=NOW)
        self.assertFalse(r["accepted"])
        self.assertIn("enclosure", r["reason"])

    def test_reject_short_episodes(self):
        r = S.probe("Good Show", get=self._get(rss(dur="00:05:00")), sleep=lambda s: None, now=NOW)
        self.assertFalse(r["accepted"])
        self.assertIn("median", r["reason"])

    def test_reject_stale(self):
        r = S.probe("Good Show", get=self._get(rss(pub="Mon, 01 Jan 2024 10:00:00 +0000")),
                    sleep=lambda s: None, now=NOW)
        self.assertFalse(r["accepted"])
        self.assertIn("latest", r["reason"])

    def test_reject_truncated_feed(self):
        r = S.probe("Good Show", get=self._get(rss(n_items=5)), sleep=lambda s: None, now=NOW)
        self.assertFalse(r["accepted"])
        self.assertIn("items 5<", r["reason"])

    def test_rss_404_no_retry(self):
        calls = []
        def get(u):
            calls.append(u)
            if "itunes" in u:
                return R(200, itunes(("Good Show", 300)))
            return R(404, "")
        r = S.probe("Good Show", get=get, sleep=lambda s: None, now=NOW)
        self.assertFalse(r["accepted"])
        self.assertEqual(len(calls), 2)          # itunes + 1 feed，無重試

    def test_429_backoff_then_ok(self):
        seq = [R(429), R(503), R(200, rss())]
        waits = []
        def get(u):
            if "itunes" in u:
                return R(200, itunes(("Good Show", 300)))
            return seq.pop(0)
        r = S.probe("Good Show", get=get, sleep=waits.append, now=NOW)
        self.assertTrue(r["accepted"])
        self.assertEqual(waits, [5, 10])

    def test_itunes_no_match_rejected(self):
        r = S.probe("Nope", get=lambda u: R(200, itunes(("Other", 5))), sleep=lambda s: None, now=NOW)
        self.assertFalse(r["accepted"])


class RunTests(unittest.TestCase):
    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "h.json")
            r = S.run("- **A Show Name**", source="t", out=out, dry=True, sleep=lambda s: None)
            self.assertEqual(r["extracted"], ["A Show Name"])
            self.assertFalse(os.path.exists(out))

    def test_run_appends_and_splits(self):
        get = lambda u: R(200, itunes(("Good Show", 300))) if "itunes" in u else R(200, rss())
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "h.json")
            S.run("- **Good Show**\n- **Bad Show**", source="t", out=out, get=get,
                  sleep=lambda s: None, now=NOW)
            S.run("- **Good Show**", source="t2", out=out, get=get, sleep=lambda s: None, now=NOW)
            with open(out, encoding="utf-8") as f:
                hist = json.load(f)
            self.assertEqual(len(hist), 2)
            self.assertEqual(hist[0]["accepted"], ["Good Show"])
            self.assertEqual([x["name"] for x in hist[0]["rejected"]], ["Bad Show"])


if __name__ == "__main__":
    unittest.main()
