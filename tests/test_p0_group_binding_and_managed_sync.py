import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT / "podcast"), str(ROOT / "jobs"), str(ROOT / "lib")):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ.setdefault("SVC_USER", "smoke")
os.environ.setdefault("SVC_PASS", "smoke")

import fleet_engine as FE  # noqa: E402
import media_core as MC  # noqa: E402
import ob_update as OB  # noqa: E402
import patrol as PT  # noqa: E402


class _Resp:
    def __init__(self, status_code=200, text="", json_data=None):
        self.status_code = status_code
        self.text = text if text or json_data is None else json.dumps(json_data)
        self._json = json_data

    def json(self):
        if self._json is not None:
            return self._json
        return json.loads(self.text)


class TestP0HtmlUnescapeGroupBindingAndManagedSync(unittest.TestCase):
    def test_media_core_norm_text_unescapes_html_entities(self):
        self.assertEqual(
            MC.norm_text("Sean Carroll&#39;s Mindscape"),
            MC.norm_text("Sean Carroll's Mindscape"),
        )
        self.assertNotIn("39", MC.norm_text("Sean Carroll&#39;s Mindscape"))
        self.assertEqual(MC.norm_text("Arts &amp; Ideas &#x27;26"), MC.norm_text("Arts & Ideas '26"))
        self.assertEqual(MC.norm_text(""), "")
        self.assertEqual(MC.norm_text(None), "")

    def test_find_managed_group_matches_html_escaped_names_and_respects_protected(self):
        gl = [
            {
                "Id": "c79955b6-c5a5-4c1f-85bf-53b1a1efb807",
                "Name": "Sean Carroll&#39;s Mindscape: Science, Society, Philosophy, Culture, Arts, and Ideas",
            }
        ]
        hit = OB._find_managed_group(
            gl,
            expected_name="Sean Carroll's Mindscape: Science, Society, Philosophy, Culture, Arts, and Ideas",
        )
        self.assertIsNotNone(hit)
        self.assertEqual(hit["Id"], "c79955b6-c5a5-4c1f-85bf-53b1a1efb807")

        # Normalized match also succeeds when spacing/punctuation differs alongside &#39;
        hit_norm = OB._find_managed_group(
            [{"Id": "gid-2", "Name": "Sean Carroll&#39;s Mindscape — Science &amp; Ideas"}],
            expected_name="Sean Carroll's Mindscape: Science & Ideas",
        )
        self.assertIsNotNone(hit_norm)
        self.assertEqual(hit_norm["Id"], "gid-2")

        # Protected ID is still unconditionally filtered out
        self.assertIsNone(
            OB._find_managed_group(
                gl,
                expected_name="Sean Carroll's Mindscape: Science, Society, Philosophy, Culture, Arts, and Ideas",
                protected_ids={"c79955b6-c5a5-4c1f-85bf-53b1a1efb807"},
            )
        )

    def test_ensure_ob_group_trusts_created_channelId_registers_before_cover_and_unescapes_writebacks(self):
        with tempfile.TemporaryDirectory() as td:
            mc_p = Path(td) / "managed_channels.json"
            mc_p.write_text(json.dumps({"v": 1, "channels": {}, "groups": {}}), encoding="utf-8")
            gid_new = "11111111-2222-3333-4444-555555555555"
            cid_1 = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

            old = (OB.OB_GANCHOR, OB.BINDS, OB.OB_GROUP, list(OB.CH_NAME_CANDS), OB.MANAGED_CHANNELS_PATH)
            OB.OB_GANCHOR = os.path.join(td, "ms_group.json")
            OB.BINDS = os.path.join(td, "ms_binds.json")
            OB.OB_GROUP = "Sean Carroll's Mindscape"
            OB.CH_NAME_CANDS = ["Mindscape"]
            OB.MANAGED_CHANNELS_PATH = str(mc_p)
            OB._RUNTIME_MANAGED_IDS.discard(gid_new)

            call_order = []
            update_names = []
            bind_calls = []

            def fake_req(method, url, **kw):
                if "IsBannedWords" in url:
                    return _Resp(200, json_data=False)
                if "UploadTingFile" in url:
                    return _Resp(200, json_data={"success": True, "fileId": "fid-1"})
                if "CreatePrivateChannel" in url and "itemtype=7" in url:
                    return _Resp(200, json_data={"success": True, "channelId": gid_new})
                if "GetPrivateGroups" in url:
                    # Simulate GetPrivateGroups lag or HTML-escaped Name:
                    # On first 2 calls return empty so direct channelId trust is exercised!
                    if len(call_order) < 2:
                        call_order.append("get_groups_empty")
                        return _Resp(200, json_data={"channelList": {"UploadedChannels": []}})
                    return _Resp(200, json_data={"channelList": {"UploadedChannels": [{
                        "Id": gid_new,
                        "Name": "Sean Carroll&#39;s Mindscape",
                        "ChannelType": "3",
                        "Thumb": "https://cdn/cover.jpg",
                        "TotalMediaCount": 1,
                    }]}})
                if "UpdatePrivateChannel" in url:
                    # Verify gid_new was ALREADY registered before ensure_group_cover ran!
                    self.assertIn(gid_new, OB._RUNTIME_MANAGED_IDS)
                    update_names.append((kw.get("data") or {}).get("name"))
                    return _Resp(200, json_data={"success": True})
                if "AddChannelsToPrivateGroup" in url:
                    bind_calls.append(kw.get("data"))
                    return _Resp(200, json_data={"success": True})
                return _Resp(200, json_data={"success": True})

            try:
                with mock.patch.object(OB, "req", side_effect=fake_req), \
                     mock.patch.object(OB, "feed_channel_art", return_value=b"\xff\xd8jpg"), \
                     mock.patch.object(OB.time, "sleep"):
                    OB.ensure_ob_group(cid_1)

                self.assertIn(gid_new, OB._RUNTIME_MANAGED_IDS)
                self.assertEqual(len(bind_calls), 1)
                self.assertTrue(update_names and all("&#39;" not in n for n in update_names))
                self.assertEqual(update_names[0], "Sean Carroll's Mindscape")

                # Verify trail group json has unescaped name
                grp_json = json.loads(Path(OB.OB_GANCHOR).read_text(encoding="utf-8"))
                self.assertEqual(grp_json["gid"], gid_new)
                self.assertEqual(grp_json["name"], "Sean Carroll's Mindscape")
                self.assertNotIn("&#39;", grp_json["name"])

                # Verify managed_channels.json persisted the valid UUID with unescaped name
                mc_after = json.loads(mc_p.read_text(encoding="utf-8"))
                self.assertIn(gid_new, mc_after["groups"])
                self.assertEqual(mc_after["groups"][gid_new]["name"], "Sean Carroll's Mindscape")
            finally:
                OB.OB_GANCHOR, OB.BINDS, OB.OB_GROUP, OB.CH_NAME_CANDS, OB.MANAGED_CHANNELS_PATH = old
                OB._RUNTIME_MANAGED_IDS.discard(gid_new)

    def test_ensure_group_and_channel_cover_prevent_double_escaping(self):
        gid = "22222222-2222-2222-2222-222222222222"
        cid = "33333333-3333-3333-3333-333333333333"
        sent_group_names = []
        sent_ch_names = []
        ch_updated = [False]
        OB._PRIV_CH_CACHE["by_id"] = None

        def fake_req(method, url, **kw):
            if "UpdatePrivateChannel" in url and "itemtype=7" in url:
                sent_group_names.append((kw.get("data") or {}).get("name"))
                return _Resp(200, json_data={"success": True})
            if "UpdatePrivateChannel" in url:
                sent_ch_names.append((kw.get("data") or {}).get("name"))
                ch_updated[0] = True
                return _Resp(200, json_data={"success": True})
            if "GetPrivateGroups" in url:
                return _Resp(200, json_data={"channelList": {"UploadedChannels": [
                    {"Id": gid, "Name": "Sean Carroll&#39;s Mindscape", "Thumb": "https://cdn/ok.jpg"}
                ]}})
            if "GetPrivateChannels" in url:
                th = "https://cdn/ok.jpg" if ch_updated[0] else ""
                return _Resp(200, json_data={"channelList": {"UploadedChannels": [
                    {"Id": cid, "Name": "Sean Carroll&#39;s 001-100", "Thumb": th, "ChannelType": "3", "Description": "A &amp; B"}
                ]}})
            return _Resp(200, json_data={"success": True})

        with mock.patch.object(OB, "req", side_effect=fake_req), \
             mock.patch.object(OB, "feed_channel_art", return_value=b"\xff\xd8jpg"), \
             mock.patch.object(OB, "upload_thumb", return_value="fid-1"), \
             mock.patch.object(OB, "get_private_channel", return_value={
                 "Id": cid, "Name": "Sean Carroll&#39;s 001-100", "Thumb": "", "ChannelType": "3", "Description": "A &amp; B"
             }):
            OB.ensure_group_cover(gid, grp={
                "Id": gid, "Name": "Sean Carroll&#39;s Mindscape", "Thumb": "", "ChannelType": "3", "Description": "A &amp; B"
            }, pre_fid="fid-1")
            OB.ensure_channel_cover(cid, "Sean Carroll's 001-100")

        self.assertEqual(sent_group_names, ["Sean Carroll's Mindscape"])
        self.assertEqual(sent_ch_names, ["Sean Carroll's 001-100"])

    def test_patrol_p41_unescapes_names_and_rebinds_when_members_zero(self):
        writes = []

        class FakeCli:
            def __init__(self):
                self.members = 0

            def update_private_channel(self, cid, name, desc, **kw):
                writes.append(("update", cid, name, desc, kw.get("itemtype")))
                return True

            def add_channels_to_group(self, gid, cids):
                writes.append(("rebind", gid, list(cids)))
                self.members = len(cids)
                return True

            def list_groups(self):
                return [{"Id": "gid-ms", "TotalMediaCount": self.members, "Description": "Clean desc"}]

            def list_channels(self):
                return [{"Id": "cid-ms-1", "Description": "Clean desc"}]

        pol = {
            "pipeline": {"pits": [
                {
                    "family": "mindscape",
                    "prefix": "Mindscape",
                    "search": "Sean Carroll's Mindscape: Science, Society, Philosophy, Culture, Arts, and Ideas",
                }
            ]},
            "patrol": {"p41": {
                "live_actions": ["channel_desc_rewrite", "group_member_rebind"],
                "shadow_actions": [],
                "max_heals_per_run": 10,
            }},
        }
        accts_st = {"accounts": {"fleet6591": {"vip": False}}}
        g_key = "Sean Carroll's Mindscape: Science, Society, Philosophy, Culture, Arts, and Ideas"
        scanned = {
            "Mindscape": (
                {"Id": "cid-ms-1", "Name": "Sean Carroll&#39;s Mindscape", "Description": "RSS 同步搬運"},
                100, [], set(), "fleet6591", [],
            ),
            "Mindscape 101-200": (
                {"Id": "cid-ms-2", "Name": "Mindscape 101-200", "Description": "Clean description."},
                100, [], set(), "fleet6591", [],
            ),
        }
        # members_now == 0 AND prev_mem == 0 (never previously bound!) -> MUST STILL trigger rebind!
        groups = {
            g_key: {
                "Id": "gid-ms",
                "Name": "Sean Carroll&#39;s Mindscape: Science, Society, Philosophy, Culture, Arts, and Ideas",
                "TotalMediaCount": 0,
                "Description": "RSS 同步搬運",
            }
        }
        prev_gr = {g_key: {"members": 0}}
        res = PT.plan_and_apply_p41(
            pol=pol,
            accts_state=accts_st,
            scanned_all=scanned,
            groups=groups,
            group_accts_map={g_key: "fleet6591"},
            clients={"fleet6591": FakeCli()},
            prev_gr=prev_gr,
            patrol_write=True,
        )
        rebind_w = [w for w in writes if w[0] == "rebind"]
        self.assertEqual(len(rebind_w), 1)
        self.assertEqual(rebind_w[0], ("rebind", "gid-ms", ["cid-ms-1", "cid-ms-2"]))

        upd_w = [w for w in writes if w[0] == "update"]
        self.assertEqual(len(upd_w), 2)
        for _tag, _id, nm, _desc, _it in upd_w:
            self.assertNotIn("&#39;", nm)
            self.assertIn("Sean Carroll's", nm)
        self.assertEqual(res["executed_count"], 3)

    def test_fleet_engine_exports_and_merges_managed_channels_and_excludes_protected(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            out_dir = Path(td) / "out"
            art_dir = Path(td) / "arts"
            (repo / "state").mkdir(parents=True)
            (repo / "trail").mkdir(parents=True)
            (repo / "shows" / "en" / "demo_show").mkdir(parents=True)
            (repo / "policies").mkdir(parents=True)
            (repo / "policies" / "policies.json").write_text(json.dumps({"pipeline": {"es_autonomy": "shadow"}}), encoding="utf-8")
            (repo / "shows" / "en" / "demo_show" / "config.json").write_text(json.dumps({
                "v": 1, "lang": "en", "slug": "demo_show",
                "name": "Demo Show", "short": "Demo",
                "rss": "https://example.com/rss.xml", "engine": "fleet_v2",
            }), encoding="utf-8")

            mc_repo = repo / "state" / "managed_channels.json"
            existing_cid = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
            new_cid = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
            new_gid = "cccccccc-cccc-cccc-cccc-cccccccccccc"
            prot_cid = "dddddddd-dddd-dddd-dddd-dddddddddddd"
            mc_repo.write_text(json.dumps({
                "v": 1,
                "channels": {existing_cid: {"lang": "en", "acct": "fleet6591", "source": "old", "name": "Old"}},
                "groups": {},
            }), encoding="utf-8")

            def fake_ob_main():
                data = json.loads(mc_repo.read_text(encoding="utf-8"))
                data["channels"][new_cid] = {"lang": "en", "acct": "fleet6591", "source": "demo_show", "name": "Demo 001-100"}
                data["channels"][prot_cid] = {"lang": "en", "acct": "main", "source": "bad", "name": "Protected"}
                data["channels"]["not-a-valid-uuid"] = {"lang": "en", "acct": "fleet6591", "source": "mock", "name": "Mock"}
                data["groups"][new_gid] = {"lang": "en", "acct": "fleet6591", "source": "demo_show", "name": "Demo Show"}
                mc_repo.write_text(json.dumps(data), encoding="utf-8")

            with mock.patch.dict(os.environ, {"PROTECTED_CHANNEL_IDS": prot_cid}), \
                 mock.patch.object(OB, "main", side_effect=fake_ob_main):
                summary = FE.run_single_show(
                    "en", "demo_show", mode="daily", delta_only=True, dry_run=False,
                    out_dir=str(out_dir), repo_root=str(repo),
                )

            self.assertEqual(summary["status"], "ok")
            self.assertIn("state/managed_channels.json", summary["changed_files"])
            exported_mc = json.loads((out_dir / "state" / "managed_channels.json").read_text(encoding="utf-8"))
            self.assertIn(new_cid, exported_mc["channels"])
            self.assertIn(new_gid, exported_mc["groups"])
            self.assertNotIn(prot_cid, exported_mc["channels"])
            self.assertNotIn("not-a-valid-uuid", exported_mc["channels"])

            # Now test merge_shard_artifacts into a fresh target repo WITH MC=None (zero-pip commit-state job!)
            repo2 = Path(td) / "repo2"
            (repo2 / "state").mkdir(parents=True)
            (repo2 / "trail").mkdir(parents=True)
            mc_repo2 = repo2 / "state" / "managed_channels.json"
            mc_repo2.write_text(json.dumps({
                "v": 1,
                "channels": {existing_cid: {"lang": "en", "acct": "fleet6591", "source": "old", "name": "Old"}},
                "groups": {},
            }), encoding="utf-8")
            shard_st = art_dir / "shard-1" / "state"
            shard_st.mkdir(parents=True)
            (shard_st / "managed_channels.json").write_text(json.dumps({
                "v": 1,
                "channels": {
                    new_cid: {"lang": "en", "acct": "fleet6591", "source": "demo_show", "name": "Demo 001-100"},
                    prot_cid: {"lang": "en", "acct": "main", "source": "leak", "name": "Leak"},
                    "mock-bad": {"lang": "en", "acct": "main", "source": "mock", "name": "Mock"},
                },
                "groups": {
                    new_gid: {"lang": "en", "acct": "fleet6591", "source": "demo_show", "name": "Demo Show"},
                },
            }), encoding="utf-8")

            with mock.patch.object(FE, "MC", None), \
                 mock.patch.dict(os.environ, {"PROTECTED_CHANNEL_IDS": prot_cid}):
                mres = FE.merge_shard_artifacts(str(art_dir), repo_root=str(repo2), dry_run=False, update_health=False)

            self.assertIn("state/managed_channels.json", mres["merged_files"])
            merged_mc = json.loads(mc_repo2.read_text(encoding="utf-8"))
            self.assertEqual(sorted(merged_mc["channels"].keys()), [existing_cid, new_cid])
            self.assertEqual(sorted(merged_mc["groups"].keys()), [new_gid])
            self.assertNotIn(prot_cid, merged_mc["channels"])
            self.assertNotIn("mock-bad", merged_mc["channels"])

    def test_fleet_workflows_and_managed_channels_completeness(self):
        for wf_name in ("fleet-daily.yml", "fleet-backfill.yml"):
            txt = (ROOT / ".github" / "workflows" / wf_name).read_text(encoding="utf-8")
            self.assertIn("state/managed_channels.json", txt, f"{wf_name} must git add state/managed_channels.json")

        mc = json.loads((ROOT / "state" / "managed_channels.json").read_text(encoding="utf-8"))
        # Mindscape 5 channels + group
        for cid in (
            "9440665d-96b2-448a-8fa9-17bcb2303c37",
            "838fcf33-3f04-41db-8113-554bb60fb974",
            "379cb5fa-e3ed-4777-8781-6764783581e7",
            "cc0effd7-167b-4000-ad0c-abcad3b646c9",
            "153f5623-829d-4e09-bca7-5a0f11c7bc3a",
        ):
            self.assertIn(cid, mc["channels"])
        self.assertIn("c79955b6-c5a5-4c1f-85bf-53b1a1efb807", mc["groups"])
        # this_podcast_will 4 channels + group
        for cid in (
            "96cbfe44-e8bb-4451-a3de-cd091b5d3769",
            "960fa33e-bd36-46f4-a544-65c29f26e998",
            "ed284fa5-08e8-4ce7-a78a-bbd7386bb6cb",
            "f92ce530-fed9-4014-baad-5804aec6e671",
        ):
            self.assertIn(cid, mc["channels"])
        self.assertIn("af4b5211-6a49-48c1-a7a6-7ae05025398f", mc["groups"])
        # complex_systems 2 channels + group
        for cid in (
            "b15f5911-48ff-421e-8117-3761b755107a",
            "2b29f726-fa48-462b-b961-f1f579287b05",
        ):
            self.assertIn(cid, mc["channels"])
        self.assertIn("3867b2f4-3d40-4bde-9d04-0d4e022548b5", mc["groups"])

    def test_patrol_main_end_to_end_zero_member_group_reports_drift_amber_and_rebinds(self):
        with tempfile.TemporaryDirectory() as td:
            st_p = Path(td) / "patrol-state.json"
            hl_p = Path(td) / "patrol-heal-log.json"
            fp_p = Path(td) / "bucket_fingerprints.json"
            g_name = "Sean Carroll's Mindscape: Science, Society, Philosophy, Culture, Arts, and Ideas"
            st_p.write_text(json.dumps({
                "runs": [{
                    "at": "2027-01-01 00:00:00",
                    "verdict": "GREEN",
                    "channels": {"Mindscape": {"count": 10}, "Mindscape 101-200": {"count": 10}},
                    "groups": {g_name: {"members": 0, "desc_ok": True, "cover_ok": True}},
                }]
            }), encoding="utf-8")

            rebinds = []

            class FakeCli:
                def __init__(self):
                    self.members = 0

                def add_channels_to_group(self, gid, cids):
                    rebinds.append((gid, list(cids)))
                    self.members = len(cids)
                    return True

                def list_groups(self):
                    return [{"Id": "gid-ms", "TotalMediaCount": self.members, "Description": "Clean desc"}]

                def close(self):
                    pass

            pol = {
                "allocation": {"managed_accounts": ["fleet6591"]},
                "pipeline": {"pits": [{
                    "family": "mindscape",
                    "prefix": "Mindscape",
                    "search": g_name,
                    "mode": "backlog",
                }]},
                "patrol": {
                    "write": True,
                    "p41": {
                        "live_actions": ["group_member_rebind"],
                        "shadow_actions": [],
                        "max_heals_per_run": 5,
                    },
                },
            }
            accts_st = {"accounts": {"fleet6591": {"vip": False}}, "series_anchor": {g_name: "fleet6591"}}

            def fake_scan(acct, scope, **kw):
                if acct != "fleet6591":
                    return {}, {}, FakeCli()
                cli = FakeCli()
                sc = {
                    "Mindscape": (
                        {"Id": "cid-ms-1", "Name": "Mindscape", "Description": "Clean desc", "Thumb": "https://cdn/1.jpg"},
                        10, [], set(), "fleet6591", [],
                    ),
                    "Mindscape 101-200": (
                        {"Id": "cid-ms-2", "Name": "Mindscape 101-200", "Description": "Clean desc", "Thumb": "https://cdn/2.jpg"},
                        10, [], set(), "fleet6591", [],
                    ),
                }
                gr = {
                    g_name: {
                        "Id": "gid-ms",
                        "Name": "Sean Carroll&#39;s Mindscape: Science, Society, Philosophy, Culture, Arts, and Ideas",
                        "TotalMediaCount": 0,
                        "Description": "Clean desc",
                        "Thumb": "https://cdn/g.jpg",
                    }
                }
                return sc, gr, cli

            with mock.patch.dict(os.environ, {"PATROL_WRITE": "1"}), \
                 mock.patch.object(PT, "STATE_PATH", str(st_p)), \
                 mock.patch.object(PT, "HEAL_LOG_PATH", str(hl_p)), \
                 mock.patch.object(PT, "BUCKET_FP_PATH", str(fp_p)), \
                 mock.patch.object(PT, "_load_policies", return_value=pol), \
                 mock.patch.object(PT, "_load_accounts", return_value=accts_st), \
                 mock.patch.object(PT, "load_ting_audit", return_value={}), \
                 mock.patch.object(PT, "_scan_account", side_effect=fake_scan), \
                 mock.patch.object(PT, "slots_summary", return_value={"live": 0, "cap": 5, "by_acct": {}}), \
                 mock.patch.object(PT, "fleet_heartbeat", return_value=({}, [])), \
                 mock.patch.object(PT, "shared_modules_drift", return_value={}), \
                 mock.patch.object(PT, "ntfy"):
                PT.main(["--lang", "en"])

            saved_st = json.loads(st_p.read_text(encoding="utf-8"))
            run0 = saved_st["runs"][0]
            self.assertEqual(run0["verdict"], "AMBER")
            self.assertTrue(any("成員不足（0/2）" in d for d in run0["drifts"]))
            self.assertEqual(rebinds, [("gid-ms", ["cid-ms-1", "cid-ms-2"])])

            hlog = json.loads(hl_p.read_text(encoding="utf-8"))
            self.assertEqual(hlog["runs"][0]["executed_count"], 1)
            self.assertEqual(hlog["runs"][0]["executed"][0]["action"], "group_member_rebind")

    def test_ensure_ob_group_real_write_guard_and_post_create_list_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            mc_p = Path(td) / "managed_channels.json"
            cid_1 = "aaaaaaaa-1111-2222-3333-444444444444"
            gid_new = "bbbbbbbb-1111-2222-3333-444444444444"
            prot_gid = "cccccccc-1111-2222-3333-444444444444"
            mc_p.write_text(json.dumps({
                "v": 1,
                "channels": {cid_1: {"lang": "en", "acct": "main", "source": "ob", "name": "Demo"}},
                "groups": {},
            }), encoding="utf-8")

            old = (OB.OB_GANCHOR, OB.BINDS, OB.OB_GROUP, list(OB.CH_NAME_CANDS), OB.MANAGED_CHANNELS_PATH, OB._SESS_ACCT[0])
            OB.OB_GANCHOR = os.path.join(td, "g.json")
            OB.BINDS = os.path.join(td, "b.json")
            OB.OB_GROUP = "Sean Carroll's Mindscape"
            OB.CH_NAME_CANDS = ["Mindscape"]
            OB.MANAGED_CHANNELS_PATH = str(mc_p)
            OB._SESS_ACCT[0] = ""  # simulate configure_ob_engine reset
            OB._RUNTIME_MANAGED_IDS.discard(gid_new)

            created_flag = [False]
            updated_flag = [False]
            bound_flag = [False]
            guarded_writes = []

            def fake_ses_request(method, url, **kw):
                if "IsBannedWords" in url:
                    return _Resp(200, json_data=False)
                if "UploadTingFile" in url:
                    return _Resp(200, json_data={"success": True, "fileId": "fid-1"})
                if "CreatePrivateChannel" in url and "itemtype=7" in url:
                    created_flag[0] = True
                    return _Resp(200, json_data={"success": True, "channelId": gid_new})
                if "GetPrivateGroups" in url:
                    if not created_flag[0]:
                        return _Resp(200, json_data={"channelList": {"UploadedChannels": []}})
                    if not updated_flag[0]:
                        # All post-create GetPrivateGroups retries fail -> exercises trusted channelId fallback!
                        raise RuntimeError("502 Bad Gateway")
                    return _Resp(200, json_data={"channelList": {"UploadedChannels": [{
                        "Id": gid_new,
                        "Name": "Sean Carroll&#39;s Mindscape",
                        "Thumb": "https://cdn/ok.jpg",
                        "TotalMediaCount": 1 if bound_flag[0] else 0,
                    }]}})
                if "UpdatePrivateChannel" in url:
                    updated_flag[0] = True
                    guarded_writes.append((url, kw.get("data")))
                    return _Resp(200, json_data={"success": True})
                if "AddChannelsToPrivateGroup" in url:
                    bound_flag[0] = True
                    guarded_writes.append((url, kw.get("data")))
                    return _Resp(200, json_data={"success": True})
                return _Resp(200, json_data={"success": True})

            try:
                with mock.patch.dict(os.environ, {"PROTECTED_CHANNEL_IDS": prot_gid}), \
                     mock.patch.object(OB.SES, "request", side_effect=fake_ses_request), \
                     mock.patch.object(OB, "feed_channel_art", return_value=b"\xff\xd8jpg"), \
                     mock.patch.object(OB.time, "sleep"):
                    OB.ensure_ob_group(cid_1)

                # Both UpdatePrivateChannel?itemtype=7 and AddChannelsToPrivateGroup passed REAL _guard_write_request!
                self.assertTrue(any("UpdatePrivateChannel" in u for u, _ in guarded_writes))
                self.assertTrue(any("AddChannelsToPrivateGroup" in u for u, _ in guarded_writes))
                mc_after = json.loads(mc_p.read_text(encoding="utf-8"))
                self.assertIn(gid_new, mc_after["groups"])
                self.assertEqual(mc_after["groups"][gid_new]["acct"], "main")

                # Verify real _guard_write_request still blocks PROTECTED_CHANNEL_IDS
                with mock.patch.dict(os.environ, {"PROTECTED_CHANNEL_IDS": prot_gid}):
                    with self.assertRaises(OB.ChannelWriteGuardError):
                        OB._guard_write_request("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=7", {"channelId": prot_gid})
            finally:
                OB.OB_GANCHOR, OB.BINDS, OB.OB_GROUP, OB.CH_NAME_CANDS, OB.MANAGED_CHANNELS_PATH, OB._SESS_ACCT[0] = old
                OB._RUNTIME_MANAGED_IDS.discard(gid_new)

    def test_extract_managed_channels_delta_case_insensitive_before_keys(self):
        with tempfile.TemporaryDirectory() as td:
            cid = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
            after_p = Path(td) / "managed_channels.json"
            meta = {"lang": "en", "acct": "main", "source": "ob", "name": "Demo"}
            after_p.write_text(json.dumps({"v": 1, "channels": {cid: meta}, "groups": {}}), encoding="utf-8")
            before_upper = {"v": 1, "channels": {cid.upper(): meta}, "groups": {}}
            delta = FE._extract_managed_channels_delta(before_upper, str(after_p))
            self.assertEqual(delta["channels"], {})
            self.assertEqual(delta["groups"], {})


if __name__ == "__main__":
    unittest.main()
