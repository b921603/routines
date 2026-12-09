"""Offline regression tests for Phase 1 & Phase 2 fixes in routines:
- account_alloc: is_vip, 409 merge preserving series_anchor, distinct-series fleet count
  excluding source=='test' channels
- ob_update: SERIES_NAME canonical anchor, _ch_base_name 4-digit 901-1000 stripping,
  ensure_acct clearing _THUMB/_EPART, _THUMB TTL, order_ob_group diff-check skip
- patrol: paused pits skipped (bulwark), active pits included (ob), B1 raw URLs, v2 slots
- triage: subprocess imported, 12h window filtering, ntfy payload with message & topic
- subtitle_watchdog: targets 001-100 (not latest bucket) and uses dynamic zmid
"""
import base64
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _sub in ("podcast", "jobs"):
    _p = os.path.join(_ROOT, _sub)
    if _p not in sys.path:
        sys.path.insert(0, _p)

import account_alloc as AL  # noqa: E402
import ob_update as OB  # noqa: E402
import patrol as PT  # noqa: E402
import triage as TR  # noqa: E402
import subtitle_watchdog as SW  # noqa: E402


class AccountAllocV2Tests(unittest.TestCase):
    def test_is_vip_reads_state_and_defaults_safely(self):
        st = {"accounts": {"main": {"vip": True}, "fleet6591": {"vip": False}, "legacy": {}}}
        self.assertTrue(AL.is_vip("main", st))
        self.assertFalse(AL.is_vip("fleet6591", st))
        self.assertFalse(AL.is_vip("legacy", st))
        # Local state/channel_accounts.json has main=True, fleet6591=False
        self.assertTrue(AL.is_vip("main"))
        self.assertFalse(AL.is_vip("fleet6591"))

    def test_fleet_series_count_excludes_test_and_dedupes_buckets(self):
        st = {
            "accounts": {"main": {}, "fleet6591": {}},
            "channels": {
                "c_t1": {"acct": "fleet6591", "source": "test", "name": "ZZ5槽位實驗場"},
                "c_t2": {"acct": "fleet6591", "source": "test", "name": "免費上傳實驗場"},
                "c_s1": {"acct": "fleet6591", "source": "showa", "name": "Show A 001-100"},
                "c_s2": {"acct": "fleet6591", "source": "showa", "name": "Show A 101-200"},
                "c_s3": {"acct": "fleet6591", "source": "showa", "name": "Show A 901-1000"},
            },
            "series_anchor": {"Show A": "fleet6591"},
        }
        counts = AL._fleet_series_counts(st)
        self.assertEqual(counts.get("fleet6591"), 1)
        pol = {"fleet_cap_channels": 4, "fail_open_to_main": True}
        self.assertEqual(AL._assign_general("showb", pol, st), "fleet6591")

    def test_fleet_series_count_no_double_count_realistic_records(self):
        # Reproduces real assign_new + record shapes: full SERIES_NAME in series_anchor,
        # short name or nameless slug source in channels, and explicit series field.
        st = {
            "accounts": {"main": {}, "fleet6591": {}},
            "channels": {
                "c_t1": {"acct": "fleet6591", "source": "test", "name": "ZZ5槽位實驗場"},
                "c_1": {"acct": "fleet6591", "source": "trih", "origin": "assigned"},
                "c_2": {"acct": "fleet6591", "source": "lex", "origin": "assigned", "name": "Lex 001-100"},
                "c_3": {"acct": "fleet6591", "source": "phil", "origin": "assigned",
                        "name": "PT 001-100", "series": "Philosophize This!"},
                "c_3b": {"acct": "fleet6591", "source": "phil", "origin": "assigned",
                         "name": "PT 101-200", "series": "Philosophize This!"},
            },
            "series_anchor": {
                "The Rest Is History": "fleet6591",
                "Lex Fridman Podcast": "fleet6591",
                "Philosophize This!": "fleet6591",
            },
        }
        counts = AL._fleet_series_counts(st)
        self.assertEqual(counts.get("fleet6591"), 3)
        pol = {"fleet_cap_channels": 4, "fail_open_to_main": True}
        self.assertEqual(AL._assign_general("show4", pol, st), "fleet6591")

    def test_record_persists_name_and_series(self):
        saved = {}

        def fake_save(st, sha, token=None, msg=""):
            saved["entry"] = st["channels"]["cid-1"]
            return True

        with mock.patch.object(AL, "load", return_value=({"channels": {}, "accounts": {}}, "sha1")), \
             mock.patch.object(AL, "save", side_effect=fake_save):
            ok = AL.record("cid-1", "fleet6591", source="trih", origin="assigned",
                           name="TRIH 001-100", series="The Rest Is History")
        self.assertTrue(ok)
        self.assertEqual(saved["entry"]["name"], "TRIH 001-100")
        self.assertEqual(saved["entry"]["series"], "The Rest Is History")

    def test_save_409_merge_preserves_series_anchor(self):
        remote = {"v": 1, "accounts": {"main": {}}, "channels": {"c_remote": {"acct": "main"}},
                  "series_anchor": {"Existing": "main"}}
        local = {"v": 1, "accounts": {"main": {}}, "channels": {"c_local": {"acct": "fleet6591"}},
                 "series_anchor": {"New Show": "fleet6591"}}
        written = {}

        class R:
            def __init__(self, code, text=""):
                self.status_code, self.text = code, text

        calls = {"put": 0}

        def fake_api(method, url, token, payload=None, timeout=40):
            calls["put"] += 1
            if calls["put"] == 1:
                return R(409, "conflict")
            written["body"] = json.loads(base64.b64decode(payload["content"]).decode())
            return R(200)

        with mock.patch.object(AL, "_api", side_effect=fake_api), \
             mock.patch.object(AL, "load", return_value=(remote, "sha2")):
            ok = AL.save(local, "sha1", token="tok")
        self.assertTrue(ok)
        self.assertEqual(written["body"]["series_anchor"], {"Existing": "main", "New Show": "fleet6591"})
        self.assertIn("c_remote", written["body"]["channels"])
        self.assertIn("c_local", written["body"]["channels"])


class ObUpdateFixesTests(unittest.TestCase):
    def test_ch_base_name_strips_4digit_range(self):
        with tempfile.TemporaryDirectory() as d:
            old = OB.CHFILE
            OB.CHFILE = os.path.join(d, "ch.json")
            try:
                OB.wj(OB.CHFILE, {"cid": "x", "name": "On Being with Krista Tippett 901-1000"})
                self.assertEqual(OB._ch_base_name(), "On Being with Krista Tippett")
                OB.wj(OB.CHFILE, {"cid": "x", "name": "On Being 1001-1100"})
                self.assertEqual(OB._ch_base_name(), "On Being")
            finally:
                OB.CHFILE = old

    def test_ensure_acct_clears_thumb_and_epart_on_switch(self):
        old_acct = OB._SESS_ACCT[0]
        old_thumb = dict(OB._THUMB)
        old_epart = dict(OB._EPART)
        old_creds = list(OB._MAIN_CREDS)
        try:
            OB._SESS_ACCT[0] = "main"
            OB._THUMB.update({"fid": "old-main-fid", "ts": 9999999999.0})
            OB._EPART["https://x/a.jpg"] = "ep-main-fid"
            with mock.patch.dict(os.environ, {"SVC_USER__FLEET6591": "u", "SVC_PASS__FLEET6591": "p"}), \
                 mock.patch.object(OB, "login", return_value=None):
                got = OB.ensure_acct("fleet6591")
            self.assertEqual(got, "fleet6591")
            self.assertEqual(OB._THUMB["fid"], "")
            self.assertEqual(OB._EPART, {})
        finally:
            OB._SESS_ACCT[0] = old_acct
            OB._THUMB.clear()
            OB._THUMB.update(old_thumb)
            OB._EPART.clear()
            OB._EPART.update(old_epart)
            OB._MAIN_CREDS[:] = old_creds

    def test_order_ob_group_skips_post_when_order_already_matches(self):
        with tempfile.TemporaryDirectory() as d:
            old_g, old_c = OB.OB_GANCHOR, OB.OBCHS
            OB.OB_GANCHOR = os.path.join(d, "g.json")
            OB.OBCHS = os.path.join(d, "c.json")
            OB.wj(OB.OB_GANCHOR, {"gid": "gid-ob", "members": ["c1", "c2"]})
            OB.wj(OB.OBCHS, [{"cid": "c1", "hi": 100}, {"cid": "c2", "hi": 200}])
            posts = []

            class R:
                status_code = 200
                text = ('<div class="dragBox"><div class="media_id" data="c2"></div></div>'
                        '<div class="dragBox"><div class="media_id" data="c1"></div></div>')

            def fake_req(m, u, **kw):
                if m == "POST":
                    posts.append(u)
                return R()

            try:
                with mock.patch.object(OB, "req", side_effect=fake_req):
                    OB.order_ob_group()
                self.assertEqual(posts, [])
            finally:
                OB.OB_GANCHOR, OB.OBCHS = old_g, old_c

    def test_channel_id_rechecks_target_account_after_switch_no_duplicate(self):
        with tempfile.TemporaryDirectory() as d:
            old_ch, old_acct = OB.CHFILE, OB._SESS_ACCT[0]
            OB.CHFILE = os.path.join(d, "ch.json")
            OB._SESS_ACCT[0] = "main"
            calls = []

            class R:
                status_code = 200
                text = '{"success":true}'

                def __init__(self, j):
                    self._j = j

                def json(self):
                    return self._j

            def fake_req(m, u, **kw):
                calls.append((m, u.split("/ting/")[1], OB._SESS_ACCT[0]))
                if "GetPrivateChannels" in u:
                    if OB._SESS_ACCT[0] == "main":
                        return R({"channelList": {"UploadedChannels": []}})
                    return R({"channelList": {"UploadedChannels": [
                        {"Name": "On Being", "Id": "existing-fleet-cid"}
                    ]}})
                return R({})

            def fake_ensure(a):
                OB._SESS_ACCT[0] = a
                return a

            try:
                with mock.patch.object(OB, "req", side_effect=fake_req), \
                     mock.patch.object(OB, "_banned_check", return_value=False), \
                     mock.patch.object(OB.AL, "assign_new", return_value="fleet6591"), \
                     mock.patch.object(OB.AL, "record", return_value=True) as rec_m, \
                     mock.patch.object(OB, "ensure_acct", side_effect=fake_ensure), \
                     mock.patch.dict(os.environ, {"OB_CID": ""}):
                    cid = OB.channel_id()
                self.assertEqual(cid, "existing-fleet-cid")
                self.assertFalse(any(c[1] == "CreatePrivateChannel" for c in calls))
                rec_m.assert_called_once()
            finally:
                OB.CHFILE, OB._SESS_ACCT[0] = old_ch, old_acct


class PatrolTriageWatchdogTests(unittest.TestCase):
    def test_patrol_active_scope_skips_paused_and_includes_ob(self):
        scope = PT.active_scope()
        self.assertIn("bulwark", scope["paused"])
        self.assertIn("On Being", scope["prefixes"])
        self.assertIn("On Being with Krista Tippett", scope["groups"])
        self.assertNotIn("The Bulwark Daily", scope["groups"])
        r_wfs = [w for w, _ in scope["fleet"]["routines"]]
        self.assertIn("ob-daily", r_wfs)
        self.assertNotIn("podcast-sync", r_wfs)
        tf_wfs = [w for w, _ in scope["fleet"]["tf-engine"]]
        self.assertNotIn("tff-rotate", tf_wfs)
        self.assertGreaterEqual(PT.MAX_PAGES, 50)

    def test_patrol_group_accounts_maps_fleet_shows(self):
        pol = {
            "allocation": {"series_anchor": {"On Being with Krista Tippett": "main"}},
            "pipeline": {"pits": [
                {"family": "ob", "prefix": "On Being", "search": "On Being with Krista Tippett"},
                {"family": "trih", "prefix": "TRIH", "search": "The Rest Is History"},
                {"family": "bulwark", "prefix": "The Bulwark Daily", "search": "The Bulwark Daily", "status": "paused"},
            ]},
        }
        accts_st = {"series_anchor": {"The Rest Is History": "fleet6591"}, "channels": {}}
        gmap = PT.group_accounts(pol, accts_st)
        self.assertEqual(gmap["On Being with Krista Tippett"], "main")
        self.assertEqual(gmap["The Rest Is History"], "fleet6591")
        self.assertNotIn("The Bulwark Daily", gmap)

    def test_patrol_slots_summary_v2_per_acct(self):
        with tempfile.TemporaryDirectory() as d:
            future = 9999999999
            with open(os.path.join(d, "upload_slots.json"), "w", encoding="utf-8") as f:
                json.dump({"slots": [
                    {"slot": 1, "owner": "ob", "acct": "main", "exp": future},
                    {"slot": 2, "owner": "tff", "acct": "main", "exp": 1},  # stale
                    {"slot": 1, "owner": "new", "acct": "fleet6591", "exp": future},
                ]}, f)
            sl = PT.slots_summary(d)
            self.assertEqual(sl["live"], 2)
            self.assertEqual(sl["stale_swept"], 1)
            self.assertEqual(sl["by_acct"]["main"]["live"], 1)
            self.assertEqual(sl["by_acct"]["fleet6591"]["live"], 1)

    def test_triage_has_subprocess_and_sends_ntfy_message(self):
        self.assertTrue(hasattr(TR, "subprocess"))
        sent = {}

        def fake_post(url, timeout=20, json=None, **kw):
            sent["url"] = url
            sent["json"] = json

        old = TR.NTFY
        TR.NTFY = "https://ntfy.sh/test-topic"
        try:
            with mock.patch.object(TR.requests, "post", side_effect=fake_post):
                TR.ntfy("Title", "Body text", 4)
        finally:
            TR.NTFY = old
        self.assertEqual(sent["url"], "https://ntfy.sh/")
        self.assertEqual(sent["json"]["topic"], "test-topic")
        self.assertEqual(sent["json"]["message"], "Body text")
        self.assertEqual(sent["json"]["priority"], 4)
        self.assertEqual(TR.classify_text("ModuleNotFoundError: No module named 'requests'"), "code")

    def test_subtitle_watchdog_targets_001_100_and_no_hardcoded_zoloth(self):
        self.assertEqual(SW.first_bucket_cid(), "372fa0de-b091-4d19-89f8-571e3b33b546")
        src = open(os.path.join(_ROOT, "jobs", "subtitle_watchdog.py"), encoding="utf-8").read()
        self.assertNotIn("ZOLOTH_MID", src)
        self.assertIn("retrigger(cid, zmid, info)", src)


if __name__ == "__main__":
    unittest.main()
