import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "jobs"))
import grounding_probe as g

class TestScrub(unittest.TestCase):
    def test_redacts_google_style_key(self):
        s = g.scrub("bad AIzaSyD1234567890abcdefghijklmnop end")
        self.assertNotIn("AIza", s)
        self.assertIn("[REDACTED]", s)

    def test_redacts_explicit_key(self):
        self.assertEqual(g.scrub("xKEY", "xKEY"), "[REDACTED]")

    def test_truncates(self):
        self.assertLessEqual(len(g.scrub("a" * 1000)), 300)

class TestNoKeyWithoutEnv(unittest.TestCase):
    def test_exit_2_without_key(self):
        old = os.environ.pop("GEMINI_API_KEY", None)
        try:
            self.assertEqual(g.main.__name__, "main")
            sys.argv = ["x", "--out", "/tmp/_never.json"]
            self.assertEqual(g.main(), 2)
        finally:
            if old is not None:
                os.environ["GEMINI_API_KEY"] = old

if __name__ == "__main__":
    unittest.main()


class TestSelectTextModels(unittest.TestCase):
    def test_excludes_non_text_and_quota_models(self):
        names = ["gemini-2.5-pro-preview-tts", "gemini-3-pro-image", "gemini-3.5-flash",
                 "gemini-3.5-flash-lite", "gemini-3.1-pro-preview", "gemma-4-31b-it",
                 "lyria-3.5", "gemini-3.1-pro-preview-customtools"]
        got = g.select_text_models(names)
        self.assertEqual(got, ["gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3.1-pro-preview"])

    def test_stable_before_preview_and_flash_first(self):
        got = g.select_text_models(["gemini-3.1-flash-lite-preview", "gemini-2.5-flash", "gemini-2.5-pro"])
        self.assertEqual(got[0], "gemini-2.5-flash")
        self.assertEqual(got[-1], "gemini-3.1-flash-lite-preview")
