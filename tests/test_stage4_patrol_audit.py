import base64
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT / "podcast"), str(ROOT / "jobs"), str(ROOT / "lib")):
    if p not in sys.path:
        sys.path.insert(0, p)

import patrol as PT  # noqa: E402


class TestStage4PatrolAuditSidecar(unittest.TestCase):
    def _base_policy(self):
        return {
            "patrol": {
                "write": True,
                "p41": {
                    "live_actions": ["channel_desc_rewrite", "group_member_rebind"],
                    "shadow_actions": ["episode_cover_repost", "ai_subtitle_requeue"],
                    "max_heals_per_run": 10,
                    "ai_subtitle_sample_per_channel": 2,
                },
            },
            "pipeline": {
                "pits": [
                    {"family": "ob", "prefix": "On Being", "search": "On Being with Krista Tippett", "mode": "follow"},
                ]
            },
        }

    def _base_accts(self):
        return {
            "accounts": {
                "main": {"vip": True},
                "fleet6591": {"vip": False},
            }
        }

    def test_load_ting_audit_absent_and_present(self):
        with tempfile.TemporaryDirectory() as td:
            missing = os.path.join(td, "does_not_exist.json")
            self.assertEqual(PT.load_ting_audit(missing), {})

            present = os.path.join(td, "ting_audit.json")
            payload = {"v": 1, "at": "2026-12-14T00:00:00Z", "by_cid": {"cid-1": {"audited_articles": 10}}}
            Path(present).write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(PT.load_ting_audit(present)["by_cid"]["cid-1"]["audited_articles"], 10)

            bad = os.path.join(td, "bad.json")
            Path(bad).write_text("{not-json", encoding="utf-8")
            self.assertEqual(PT.load_ting_audit(bad), {})

    def test_p41_uses_api_audit_100pct_missing_lrc_for_vip_skips_processing_and_excludes_non_vip(self):
        pol = self._base_policy()
        accts = self._base_accts()
        cli_main = mock.MagicMock()
        cli_main.get_edit_page = mock.MagicMock(side_effect=AssertionError("should not HTML-sample when api_audit covers channel"))

        scanned_all = {
            "On Being 001-100": (
                {"Id": "cid-ob", "Name": "On Being 001-100", "Description": "Clean description."},
                102,
                [],
                set(),
                "main",
                [
                    {"mid": "m-proc", "title": "Processing Ep", "processing": True, "has_lrc": False},
                    {"mid": "m-miss1", "title": "Missing LRC 1", "processing": False, "has_lrc": False},
                    {"mid": "m-miss2", "title": "Missing LRC 2", "processing": False, "has_lrc": False},
                ],
            ),
            "Fleet Show 001-100": (
                {"Id": "cid-f65", "Name": "Fleet Show 001-100", "Description": "Clean description."},
                10,
                [],
                set(),
                "fleet6591",
                [{"mid": "m-f1", "title": "Non-VIP Ep", "processing": False, "has_lrc": False}],
            ),
        }
        api_audit = {
            "v": 1,
            "by_cid": {
                "cid-ob": {
                    "cid": "cid-ob",
                    "audited_articles": 102,
                    "has_audited": True,
                    "public_count": 70,
                    "private_count": 102,
                    "no_audio_mids": [{"mid": "m-orphan", "title": "Broken Audio"}],
                    "missing_lrc_mids": ["m-proc", "m-orphan", "m-miss1", "m-miss2"],
                },
                "cid-f65": {
                    "cid": "cid-f65",
                    "audited_articles": 10,
                    "missing_lrc_mids": ["m-f1"],
                },
            },
            "by_title": {"On Being 001-100": "cid-ob", "Fleet Show 001-100": "cid-f65"},
        }

        res = PT.plan_and_apply_p41(
            pol=pol,
            accts_state=accts,
            scanned_all=scanned_all,
            groups={},
            group_accts_map={},
            clients={"main": cli_main},
            prev_gr={},
            patrol_write=True,
            api_audit=api_audit,
        )
        # Shadow only: zero live writes for ai_subtitle_requeue
        self.assertEqual(res["executed_count"], 0)
        cli_main.get_edit_page.assert_not_called()

        sub_shadows = [x for x in res["shadowed"] if x["action"] == "ai_subtitle_requeue"]
        self.assertEqual(len(sub_shadows), 1)
        self.assertEqual(sub_shadows[0]["source"], "api_audit")
        self.assertEqual(sub_shadows[0]["sampled"], 102)
        self.assertEqual(sub_shadows[0]["missing_mids"], ["m-miss1", "m-miss2"])
        self.assertNotIn("m-proc", sub_shadows[0]["missing_mids"])
        self.assertNotIn("m-orphan", sub_shadows[0]["missing_mids"])

        non_vip_skips = [x for x in res["skipped"] if x.get("reason") == "non_vip_excluded"]
        self.assertEqual(len(non_vip_skips), 1)
        self.assertEqual(non_vip_skips[0]["acct"], "fleet6591")

    def test_p41_falls_back_to_html_sampling_when_api_audit_absent(self):
        pol = self._base_policy()
        accts = self._base_accts()
        cli_main = mock.MagicMock()
        cli_main.get_edit_page.return_value = {"lrc": ""}

        scanned_all = {
            "On Being 001-100": (
                {"Id": "cid-ob", "Name": "On Being 001-100", "Description": "Clean description."},
                10,
                [],
                set(),
                "main",
                [{"mid": "m-1", "title": "Ep 1", "processing": False, "has_lrc": False}],
            ),
        }
        res = PT.plan_and_apply_p41(
            pol=pol,
            accts_state=accts,
            scanned_all=scanned_all,
            groups={},
            group_accts_map={},
            clients={"main": cli_main},
            prev_gr={},
            patrol_write=True,
            api_audit={},
        )
        cli_main.get_edit_page.assert_called_once_with("cid-ob", "m-1")
        sub_shadows = [x for x in res["shadowed"] if x["action"] == "ai_subtitle_requeue"]
        self.assertEqual(len(sub_shadows), 1)
        self.assertEqual(sub_shadows[0]["source"], "html_sample")
        self.assertEqual(sub_shadows[0]["missing_mids"], ["m-1"])

    def test_patrol_main_flags_amber_on_no_audio_orphan_and_notes_unaudited_without_breaking_green(self):
        with tempfile.TemporaryDirectory() as td:
            audit_path = os.path.join(td, "ting_audit.json")
            state_path = os.path.join(td, "patrol-state.json")
            heal_path = os.path.join(td, "patrol-heal-log.json")

            def run_once(audit_payload):
                Path(audit_path).write_text(json.dumps(audit_payload), encoding="utf-8")
                fake_cli = mock.MagicMock()
                fake_sc = {
                    "On Being 001-100": (
                        {"Id": "cid-ob", "Name": "On Being 001-100", "Description": "Clean text.", "Thumb": "https://img/ok.jpg"},
                        10,
                        [],
                        set(),
                        "main",
                        [],
                    )
                }
                fake_gr = {
                    "On Being with Krista Tippett": {
                        "Id": "gid-ob",
                        "Name": "On Being with Krista Tippett",
                        "TotalMediaCount": 1,
                        "Description": "Clean group.",
                        "Thumb": "https://img/g.jpg",
                    }
                }
                pol = self._base_policy()
                pol["allocation"] = {"managed_accounts": ["main"]}
                with mock.patch.object(PT, "STATE_PATH", state_path), \
                     mock.patch.object(PT, "HEAL_LOG_PATH", heal_path), \
                     mock.patch.object(PT, "TING_AUDIT_PATH", audit_path), \
                     mock.patch.object(PT, "_load_policies", return_value=pol), \
                     mock.patch.object(PT, "_load_accounts", return_value=self._base_accts()), \
                     mock.patch.object(PT, "_scan_account", return_value=(fake_sc, fake_gr, fake_cli)), \
                     mock.patch.object(PT, "fleet_heartbeat", return_value=("ok", [])), \
                     mock.patch.object(PT, "pits_report", side_effect=lambda r, _p=None: r.__setitem__("pits", [])), \
                     mock.patch.object(PT, "shared_modules_drift", return_value={"eudic_slots.py": {"status": "ok"}}), \
                     mock.patch.object(PT, "slots_summary", return_value={"live": 0, "cap": 5, "by_acct": {}}), \
                     mock.patch.object(PT, "ntfy"), \
                     mock.patch.dict(os.environ, {"PATROL_WRITE": "0", "TING_AUDIT_PATH": audit_path}):
                    PT.main()
                return json.loads(Path(state_path).read_text(encoding="utf-8"))["runs"][0]

            # Case 1: HasAudited=false with 0 no-audio orphans -> GREEN (informational note only)
            r_green = run_once({
                "v": 1,
                "at": "2026-12-14T00:00:00Z",
                "by_cid": {
                    "cid-ob": {
                        "cid": "cid-ob",
                        "has_audited": False,
                        "public_count": 0,
                        "private_count": 10,
                        "audited_articles": 10,
                        "no_audio_mids": [],
                        "missing_lrc_mids": [],
                    }
                },
                "by_title": {"On Being 001-100": "cid-ob"},
            })
            self.assertEqual(r_green["verdict"], "GREEN")
            self.assertEqual(r_green["channels"]["On Being 001-100"]["api_audit"]["has_audited"], False)

            # Case 2: no_audio_mids present (Zoloth orphan!) -> AMBER
            r_amber = run_once({
                "v": 1,
                "at": "2026-12-14T00:00:00Z",
                "by_cid": {
                    "cid-ob": {
                        "cid": "cid-ob",
                        "has_audited": True,
                        "public_count": 9,
                        "private_count": 10,
                        "audited_articles": 10,
                        "no_audio_mids": [{"mid": "m-orphan", "title": "Zoloth Ep"}],
                        "missing_lrc_mids": ["m-orphan"],
                    }
                },
                "by_title": {"On Being 001-100": "cid-ob"},
            })
            self.assertEqual(r_amber["verdict"], "AMBER")
            self.assertEqual(r_amber["channels"]["On Being 001-100"]["api_audit"]["no_audio_count"], 1)

    def test_p41_falls_back_to_html_when_api_audit_partial_or_failed(self):
        pol = self._base_policy()
        accts = self._base_accts()
        cli_main = mock.MagicMock()
        cli_main.get_edit_page.return_value = {"lrc": ""}

        scanned_all = {
            "On Being 001-100": (
                {"Id": "cid-ob", "Name": "On Being 001-100", "Description": "Clean description."},
                10,
                [],
                set(),
                "main",
                [{"mid": "m-1", "title": "Ep 1", "processing": False, "has_lrc": False}],
            ),
        }
        partial_audit = {
            "v": 1,
            "by_cid": {
                "cid-ob": {
                    "cid": "cid-ob",
                    "fetch_ok": False,
                    "partial": True,
                    "audited_articles": 5,
                    "missing_lrc_mids": [],
                }
            },
        }
        res = PT.plan_and_apply_p41(
            pol=pol,
            accts_state=accts,
            scanned_all=scanned_all,
            groups={},
            group_accts_map={},
            clients={"main": cli_main},
            prev_gr={},
            patrol_write=True,
            api_audit=partial_audit,
        )
        cli_main.get_edit_page.assert_called_once_with("cid-ob", "m-1")
        sub_shadows = [x for x in res["shadowed"] if x["action"] == "ai_subtitle_requeue"]
        self.assertEqual(len(sub_shadows), 1)
        self.assertEqual(sub_shadows[0]["source"], "html_sample")

    def test_patrol_main_ignores_processing_episode_in_no_audio_mids_and_flags_partial(self):
        with tempfile.TemporaryDirectory() as td:
            audit_path = os.path.join(td, "ting_audit.json")
            state_path = os.path.join(td, "patrol-state.json")
            heal_path = os.path.join(td, "patrol-heal-log.json")
            Path(audit_path).write_text(json.dumps({
                "v": 1,
                "at": "2026-12-14T00:00:00Z",
                "by_cid": {
                    "cid-ob": {
                        "cid": "cid-ob",
                        "fetch_ok": False,
                        "partial": True,
                        "has_audited": True,
                        "public_count": 9,
                        "private_count": 10,
                        "audited_articles": 10,
                        "no_audio_mids": [{"mid": "m-proc", "title": "Still Transcoding"}],
                        "missing_lrc_mids": ["m-proc"],
                    }
                },
            }), encoding="utf-8")
            fake_cli = mock.MagicMock()
            fake_sc = {
                "On Being 001-100": (
                    {"Id": "cid-ob", "Name": "On Being 001-100", "Description": "Clean text.", "Thumb": "https://img/ok.jpg"},
                    10,
                    [],
                    set(),
                    "main",
                    [{"mid": "m-proc", "title": "Still Transcoding", "processing": True, "has_lrc": False}],
                )
            }
            fake_gr = {
                "On Being with Krista Tippett": {
                    "Id": "gid-ob",
                    "Name": "On Being with Krista Tippett",
                    "TotalMediaCount": 1,
                    "Description": "Clean group.",
                    "Thumb": "https://img/g.jpg",
                }
            }
            pol = self._base_policy()
            pol["allocation"] = {"managed_accounts": ["main"]}
            with mock.patch.object(PT, "STATE_PATH", state_path), \
                 mock.patch.object(PT, "HEAL_LOG_PATH", heal_path), \
                 mock.patch.object(PT, "TING_AUDIT_PATH", audit_path), \
                 mock.patch.object(PT, "_load_policies", return_value=pol), \
                 mock.patch.object(PT, "_load_accounts", return_value=self._base_accts()), \
                 mock.patch.object(PT, "_scan_account", return_value=(fake_sc, fake_gr, fake_cli)), \
                 mock.patch.object(PT, "fleet_heartbeat", return_value=("ok", [])), \
                 mock.patch.object(PT, "pits_report", side_effect=lambda r, _p=None: r.__setitem__("pits", [])), \
                 mock.patch.object(PT, "shared_modules_drift", return_value={"eudic_slots.py": {"status": "ok"}}), \
                 mock.patch.object(PT, "slots_summary", return_value={"live": 0, "cap": 5, "by_acct": {}}), \
                 mock.patch.object(PT, "ntfy"), \
                 mock.patch.dict(os.environ, {"PATROL_WRITE": "0", "TING_AUDIT_PATH": audit_path}):
                PT.main()
            run0 = json.loads(Path(state_path).read_text(encoding="utf-8"))["runs"][0]
            self.assertEqual(run0["verdict"], "GREEN")
            self.assertEqual(run0["channels"]["On Being 001-100"]["api_audit"]["no_audio_count"], 0)
            self.assertEqual(run0["channels"]["On Being 001-100"]["api_audit"]["missing_lrc_count"], 0)
            self.assertTrue(run0["channels"]["On Being 001-100"]["api_audit"]["partial"])

    def test_patrol_filters_deleted_api_cache_ghosts_when_web_scan_is_complete(self):
        with tempfile.TemporaryDirectory() as td:
            audit_path = os.path.join(td, "ting_audit.json")
            state_path = os.path.join(td, "patrol-state.json")
            heal_path = os.path.join(td, "patrol-heal-log.json")
            audit_payload = {
                "v": 1,
                "at": "2026-12-14T13:26:00Z",
                "by_cid": {
                    "cid-ob": {
                        "cid": "cid-ob",
                        "fetch_ok": True,
                        "partial": False,
                        "has_audited": True,
                        "public_count": 2,
                        "private_count": 3,
                        "audited_articles": 3,
                        "no_audio_mids": [{"mid": "m-deleted-orphan", "title": "Recently Deleted Orphan"}],
                        "missing_lrc_mids": ["m-deleted-lrc", "m-live-nolrc"],
                    }
                },
            }
            Path(audit_path).write_text(json.dumps(audit_payload), encoding="utf-8")
            fake_cli = mock.MagicMock()
            fake_sc = {
                "On Being 501-600": (
                    {"Id": "cid-ob", "Name": "On Being 501-600", "Description": "Clean text.", "Thumb": "https://img/ok.jpg"},
                    2,
                    [],
                    set(),
                    "main",
                    [
                        {"mid": "m-live-ok", "title": "Repaired Ep", "processing": False, "has_lrc": True},
                        {"mid": "m-live-nolrc", "title": "Live No LRC", "processing": False, "has_lrc": False},
                    ],
                )
            }
            fake_gr = {
                "On Being with Krista Tippett": {
                    "Id": "gid-ob",
                    "Name": "On Being with Krista Tippett",
                    "TotalMediaCount": 1,
                    "Description": "Clean group.",
                    "Thumb": "https://img/g.jpg",
                }
            }
            pol = self._base_policy()
            pol["allocation"] = {"managed_accounts": ["main"]}
            import io
            from contextlib import redirect_stdout

            buf = io.StringIO()
            with mock.patch.object(PT, "STATE_PATH", state_path), \
                 mock.patch.object(PT, "HEAL_LOG_PATH", heal_path), \
                 mock.patch.object(PT, "TING_AUDIT_PATH", audit_path), \
                 mock.patch.object(PT, "_load_policies", return_value=pol), \
                 mock.patch.object(PT, "_load_accounts", return_value=self._base_accts()), \
                 mock.patch.object(PT, "_scan_account", return_value=(fake_sc, fake_gr, fake_cli)), \
                 mock.patch.object(PT, "fleet_heartbeat", return_value=("ok", [])), \
                 mock.patch.object(PT, "pits_report", side_effect=lambda r, _p=None: r.__setitem__("pits", [])), \
                 mock.patch.object(PT, "shared_modules_drift", return_value={"eudic_slots.py": {"status": "ok"}}), \
                 mock.patch.object(PT, "slots_summary", return_value={"live": 0, "cap": 5, "by_acct": {}}), \
                 mock.patch.object(PT, "ntfy"), \
                 mock.patch.dict(os.environ, {"PATROL_WRITE": "0", "TING_AUDIT_PATH": audit_path}), \
                 redirect_stdout(buf):
                PT.main()
            run0 = json.loads(Path(state_path).read_text(encoding="utf-8"))["runs"][0]
            self.assertEqual(run0["verdict"], "GREEN")
            self.assertEqual(run0["channels"]["On Being 501-600"]["api_audit"]["no_audio_count"], 0)
            self.assertEqual(run0["channels"]["On Being 501-600"]["api_audit"]["missing_lrc_count"], 1)
            self.assertIn("已刪除快取殘留", buf.getvalue())

            # P4.1 must also drop deleted ghost from ai_subtitle_requeue candidates
            res = PT.plan_and_apply_p41(
                pol=pol,
                accts_state=self._base_accts(),
                scanned_all=fake_sc,
                groups=fake_gr,
                group_accts_map={},
                clients={"main": fake_cli},
                prev_gr={},
                patrol_write=True,
                api_audit=audit_payload,
            )
            sub_shadows = [x for x in res["shadowed"] if x["action"] == "ai_subtitle_requeue"]
            self.assertEqual(len(sub_shadows), 1)
            self.assertEqual(sub_shadows[0]["missing_mids"], ["m-live-nolrc"])

    def test_ting_ops_yml_defaults_products_empty_for_4unit_scheduled_checkin(self):
        doc = yaml.safe_load((ROOT / ".github/workflows/ting-ops.yml").read_text(encoding="utf-8"))
        on_blk = doc.get("on") or doc.get(True)
        self.assertEqual(on_blk["workflow_dispatch"]["inputs"]["products"]["default"], "")
        ops_step = next(s for s in doc["jobs"]["ops"]["steps"] if "ting_ops.cjs" in str(s.get("run", "")))
        self.assertNotIn("'a,b'", ops_step["env"]["TING_PRODUCTS"])
        self.assertIn("TING_SHARE_POST", ops_step["env"])

    def test_patrol_yml_wires_soft_node_sidecar_and_keeps_ephemeral_tmp_untracked(self):
        txt = (ROOT / ".github/workflows/patrol.yml").read_text(encoding="utf-8")
        doc = yaml.safe_load(txt)
        steps = doc["jobs"]["run"]["steps"]
        names = [s.get("name", "") for s in steps]
        self.assertIn("setup ting runtime", names)
        self.assertIn("ting private-channel JSON audit (read-only sidecar)", names)
        audit_step = next(s for s in steps if s.get("name") == "ting private-channel JSON audit (read-only sidecar)")
        self.assertTrue(audit_step.get("continue-on-error"))
        self.assertEqual(audit_step["env"]["TING_AUDIT_OUT"], "/tmp/ting_audit.json")
        self.assertEqual(audit_step["env"]["PROTECTED_CHANNEL_IDS"], "${{ secrets.PROTECTED_CHANNEL_IDS }}")
        keep_step = next(s for s in steps if s.get("name") == "keep")
        self.assertNotIn("ting_audit.json", keep_step["run"])

    def test_public_trail_files_sanitized_no_pii_or_raw_brand_hosts(self):
        hosts = [
            base64.b64decode(b"ZXVkaWMubmV0").decode(),
            base64.b64decode(b"ZXNkaWN0LmNu").decode(),
            base64.b64decode(b"ZnJkaWMuY29t").decode(),
            base64.b64decode(b"ZGVkaWMuY24=").decode(),
        ]
        for fn in ("ting_checkin.json", "ting_share.json", "ting_reward.json", "ting_export.json"):
            p = ROOT / "trail" / fn
            if not p.exists():
                continue
            txt = p.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"userid=[0-9a-f-]{16,40}", txt, re.I), f"{fn} leaks raw userid param")
            self.assertNotIn('"user_id"', txt, f"{fn} leaks user_id")
            self.assertNotIn('"nick_name"', txt, f"{fn} leaks nick_name")
            self.assertNotIn('"author_info"', txt, f"{fn} leaks author_info")
            for h in hosts:
                self.assertNotIn(h, txt, f"{fn} leaks upstream host")


if __name__ == "__main__":
    unittest.main()
