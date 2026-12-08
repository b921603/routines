"""steward 回退鏈離線測試（零網路）。python3 -m unittest tests/test_steward_fallback.py -v"""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "steward"))
import fallback as F


def sel(**kw):
    base = {"selected": "A", "top5": ["A", "B", "C"], "unavailable": []}
    base.update(kw)
    return base


class ChainTests(unittest.TestCase):
    def test_order_and_dedup(self):
        self.assertEqual(F.chain(sel()), ["A", "B", "C"])

    def test_unavailable_removed(self):
        self.assertEqual(F.chain(sel(unavailable=["B"])), ["A", "C"])

    def test_empty_selection(self):
        self.assertEqual(F.chain({"selected": None, "top5": []}), [])


class FallbackTests(unittest.TestCase):
    def test_dead_model_skipped_next_used(self):
        def call(m, p):
            if m == "A":
                raise F.CallError(404)
            return f"ok:{m}"
        text, rep = F.call_with_fallback("p", call, ["A", "B"], sleep=lambda s: None)
        self.assertEqual(text, "ok:B")
        self.assertEqual(rep["skipped_unavailable"], ["A"])
        self.assertIsNone(rep["alert"])

    def test_429_retries_then_succeeds_without_marking_dead(self):
        n = {"c": 0}
        def call(m, p):
            n["c"] += 1
            if n["c"] < 3:
                raise F.CallError(429)
            return "fine"
        waits = []
        text, rep = F.call_with_fallback("p", call, ["A"], sleep=waits.append)
        self.assertEqual(text, "fine")
        self.assertEqual(rep["skipped_unavailable"], [])
        self.assertEqual(waits, [20, 40])          # 指數退避

    def test_all_fail_returns_none_with_alert(self):
        def call(m, p):
            raise F.CallError(404)
        text, rep = F.call_with_fallback("p", call, ["A", "B"], sleep=lambda s: None)
        self.assertIsNone(text)
        self.assertIsNotNone(rep["alert"])
        self.assertIn("policies.json 未更動", rep["alert"])

    def test_timeout_is_retried_then_moves_on(self):
        calls = []
        def call(m, p):
            calls.append(m)
            if m == "A":
                raise TimeoutError("slow")
            return "B-ok"
        text, rep = F.call_with_fallback("p", call, ["A", "B"], sleep=lambda s: None, retries=2)
        self.assertEqual(text, "B-ok")
        self.assertEqual(calls.count("A"), 3)      # 1 + 2 retries
        self.assertEqual(rep["skipped_unavailable"], [])


if __name__ == "__main__":
    unittest.main()
