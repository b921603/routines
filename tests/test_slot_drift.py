"""B1 離線測試：零網路。執行：python3 -m unittest tests/test_slot_drift.py -v"""
import os, subprocess, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "podcast"))
from slot_drift import compare_copies, git_blob_id  # noqa: E402


class SlotDriftTests(unittest.TestCase):
    def test_identical_is_ok(self):
        r = compare_copies({"main": b"a\nb\n", "tff": b"a\nb\n", "htf": b"a\nb\n"})
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["drift_pairs"], [])

    def test_one_differs_is_drift_with_line(self):
        r = compare_copies({"main": b"a\nb\nc\n", "tff": b"a\nX\nc\n", "htf": b"a\nb\nc\n"})
        self.assertEqual(r["status"], "drift")
        pairs = {(p["a"], p["b"]): p["first_diff_line"] for p in r["drift_pairs"]}
        self.assertEqual(pairs[("main", "tff")], 2)
        self.assertEqual(pairs[("htf", "tff")], 2)
        self.assertNotIn(("main", "htf"), pairs)
        self.assertIn("第 2 行", r["message"])

    def test_length_only_difference(self):
        r = compare_copies({"main": b"a\nb\n", "tff": b"a\n"})
        self.assertEqual(r["status"], "drift")
        self.assertEqual(r["drift_pairs"][0]["first_diff_line"], 2)

    def test_unavailable_copy_is_not_drift(self):
        r = compare_copies({"main": b"x\n", "tff": b"x\n", "htf": None})
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["unavailable"], ["htf"])
        self.assertIn("htf", r["message"])

    def test_insufficient_when_fewer_than_two(self):
        r = compare_copies({"main": b"x\n", "tff": None, "htf": None})
        self.assertEqual(r["status"], "insufficient")

    def test_blob_id_matches_git(self):
        data = b"print('hello')\n" * 37
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "f.py")
            open(p, "wb").write(data)
            out = subprocess.run(["git", "hash-object", p], capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(git_blob_id(data), out)

    def test_real_copies_detected_as_drift(self):
        # 本地實況：主倉 v2 與 tff v1 必為漂移（若副本存在才跑）
        root = os.path.join(os.path.dirname(__file__), "..", "..")
        main = os.path.join(root, "_cron_repo", "podcast", "eudic_slots.py")
        tff = os.path.join(root, "_tff_repo", "eudic_slots.py")
        if not (os.path.exists(main) and os.path.exists(tff)):
            self.skipTest("副本不在本地")
        with open(main, "rb") as fm, open(tff, "rb") as ft:
            r = compare_copies({"main": fm.read(), "tff": ft.read()})
        self.assertEqual(r["status"], "drift")


if __name__ == "__main__":
    unittest.main()
