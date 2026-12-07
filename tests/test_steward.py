"""C 離線測試（不呼叫模型、不連網）。python3 -m unittest tests/test_steward.py -v"""
import json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "steward"))
import steward as S

PAGE = "Gemini 4 Neon: input $1.25 per 1M tokens (prompts <= 200k)."

class StewardTests(unittest.TestCase):
    def fetch_ok(self, url): return PAGE
    def fetch_fail(self, url): raise OSError("down")

    def good(self):
        return {"path": "pacing.waf_ms", "value": 400, "source_url": "https://ai.google.dev/pricing",
                "quote": "input $1.25 per 1M tokens"}

    def test_quote_present_accepted(self):
        ok, _ = S.verify_fact(self.good(), self.fetch_ok); self.assertTrue(ok)

    def test_fabricated_quote_rejected(self):
        f = dict(self.good(), quote="input $0.10 per 1M tokens")
        ok, why = S.verify_fact(f, self.fetch_ok); self.assertFalse(ok); self.assertIn("不在", why)

    def test_missing_field_rejected(self):
        f = dict(self.good()); del f["quote"]
        self.assertFalse(S.verify_fact(f, self.fetch_ok)[0])

    def test_non_https_rejected(self):
        f = dict(self.good(), source_url="http://x.test/p")
        self.assertFalse(S.verify_fact(f, self.fetch_ok)[0])

    def test_fetch_failure_rejected(self):
        self.assertFalse(S.verify_fact(self.good(), self.fetch_fail)[0])

    def test_triage_splits(self):
        prop = {"facts": [self.good(), dict(self.good(), quote="nope")]}
        acc, rej = S.triage(prop, self.fetch_ok)
        self.assertEqual((len(acc), len(rej)), (1, 1))

    def test_apply_requires_confirmation(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(PermissionError):
                S.apply_item({"pacing": {"waf_ms": 350}}, dict(self.good()), None, os.path.join(d, "c.jsonl"))

    def test_apply_logs_correction(self):
        with tempfile.TemporaryDirectory() as d:
            cp = os.path.join(d, "c.jsonl"); pol = {"pacing": {"waf_ms": 350}}
            rec = S.apply_item(pol, dict(self.good(), corrects="earlier-fix"), "user", cp)
            self.assertEqual(pol["pacing"]["waf_ms"], 400)
            self.assertEqual(rec["old"], 350)
            self.assertEqual(len(open(cp).read().splitlines()), 1)

if __name__ == "__main__":
    unittest.main()
