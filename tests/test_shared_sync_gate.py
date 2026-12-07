"""B2 離線測試：零網路，不讀 git。執行：python3 -m unittest tests/test_shared_sync_gate.py -v"""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "podcast"))
from shared_sync_gate import check  # noqa: E402

CFG = {"mode": "block",
       "shared_modules": {"eudic_slots.py": {"main": "podcast/eudic_slots.py", "peers": ["tff", "htf"]}}}
TOUCH = ["podcast/eudic_slots.py"]


class SharedSyncGateTests(unittest.TestCase):
    def test_no_shared_change_is_green(self):
        v, _, code = check(["podcast/other.py"], [""], CFG)
        self.assertEqual((v, code), ("GREEN", 0))

    def test_only_one_repo_changed_is_red_and_blocks(self):
        v, lines, code = check(TOUCH, ["fix: x"], CFG)
        self.assertEqual((v, code), ("RED", 1))
        self.assertTrue(any("tff" in l and "htf" in l or "SYNC: tff" in l for l in lines))

    def test_partial_record_is_still_red(self):
        v, _, code = check(TOUCH, ["SYNC: tff=synced"], CFG)
        self.assertEqual((v, code), ("RED", 1))

    def test_all_synced_is_green(self):
        msgs = ["sync\n\nSYNC: tff=synced\nSYNC: htf=synced"]
        v, _, code = check(TOUCH, msgs, CFG)
        self.assertEqual((v, code), ("GREEN", 0))

    def test_deferred_with_reason_is_alert_not_block(self):
        msgs = ["x\nSYNC: tff=synced\nSYNC: htf=deferred:htf 倉無 eudic_slots 副本"]
        v, lines, code = check(TOUCH, msgs, CFG)
        self.assertEqual((v, code), ("AMBER", 0))
        self.assertTrue(any("延後" in l for l in lines))

    def test_deferred_without_reason_is_red(self):
        v, _, code = check(TOUCH, ["SYNC: tff=synced\nSYNC: htf=deferred:"], CFG)
        self.assertEqual(v, "RED")

    def test_warn_mode_never_blocks(self):
        cfg = dict(CFG, mode="warn")
        v, _, code = check(TOUCH, [""], cfg)
        self.assertEqual((v, code), ("RED", 0))


if __name__ == "__main__":
    unittest.main()
