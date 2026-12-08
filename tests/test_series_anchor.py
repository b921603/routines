"""系列錨定離線測試（零網路）。python3 -m unittest tests/test_series_anchor.py -v"""
import os, sys, unittest
from unittest import mock
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "podcast"))
import account_alloc as A

SERIES = "On Being with Krista Tippett"
POL = {"main_admits_new": False, "default_new": "fleet6591", "fleet_cap_channels": 4,
       "fail_open_to_main": True, "series_anchor": {SERIES: "main"}}

def state(channels=None, anchors=None):
    return {"accounts": {"main": {}, "fleet6591": {}}, "channels": channels or {},
            "series_anchor": anchors or {}}

class SeriesAnchorTests(unittest.TestCase):
    def run_assign(self, st, pol=POL, series=SERIES):
        with mock.patch.object(A, "policy", return_value=pol), \
             mock.patch.object(A, "load", return_value=(st, "sha")), \
             mock.patch.object(A, "save", return_value=True) as sv, \
             mock.patch.object(A, "_ntfy"):
            return A.assign_new("ob", series=series), sv

    def test_declared_anchor_wins_over_fleet(self):
        # 即使 fleet6591 較空、main 不收新，錨定系列仍回 main
        acct, sv = self.run_assign(state())
        self.assertEqual(acct, "main")
        sv.assert_not_called()

    def test_anchor_from_state_when_not_declared(self):
        pol = dict(POL, series_anchor={})
        acct, _ = self.run_assign(state(anchors={SERIES: "fleet6591"}), pol)
        self.assertEqual(acct, "fleet6591")

    def test_unanchored_series_uses_general_and_records(self):
        pol = dict(POL, series_anchor={})
        st = state()
        acct, sv = self.run_assign(st, pol, series="Some New Show")
        self.assertEqual(acct, "fleet6591")          # 一般分配（main 不收新）
        self.assertEqual(st["series_anchor"]["Some New Show"], "fleet6591")
        sv.assert_called_once()

    def test_no_series_keeps_legacy_behavior(self):
        pol = dict(POL, series_anchor={})
        acct, _ = self.run_assign(state(), pol, series=None)
        self.assertEqual(acct, "fleet6591")

    def test_state_unreadable_anchored_series_does_not_fail_open(self):
        with mock.patch.object(A, "policy", return_value=POL), \
             mock.patch.object(A, "load", return_value=(None, None)), mock.patch.object(A, "log"):
            # 錨定 main 已宣告：state 不可讀時仍回錨定（宣告於 policy，不依賴 state）
            self.assertEqual(A.assign_new("ob", series=SERIES), "main")

    def test_state_unreadable_unanchored_series_fails_open_main_as_before(self):
        pol = dict(POL, series_anchor={})
        with mock.patch.object(A, "policy", return_value=pol), \
             mock.patch.object(A, "load", return_value=(None, None)), mock.patch.object(A, "log"):
            self.assertEqual(A.assign_new("ob", series="X"), "main")

if __name__ == "__main__":
    unittest.main()
