import datetime
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT / "podcast"), str(ROOT / "jobs"), str(ROOT / "lib")):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ.setdefault("SVC_USER", "smoke")
os.environ.setdefault("SVC_PASS", "smoke")

import ob_sort as OSORT  # noqa: E402
import onboard_podcast as ONB  # noqa: E402
import ob_update as OB  # noqa: E402
import shift_guard as SG  # noqa: E402


class _Resp:
    def __init__(self, status_code=200, text="", json_data=None):
        self.status_code = status_code
        self.text = text if text else (json.dumps(json_data) if json_data is not None else "")
        self._json = json_data

    def json(self):
        if self._json is not None:
            return self._json
        return json.loads(self.text)


class TestObSortPhaseB(unittest.TestCase):
    def test_multiparts_ascending_dates_descending_and_dateless_bottom(self):
        titles = [
            "Bonus Without Date",
            "2024-05-01 Same Day B",
            "2024-05-01 Same Day A（3/3）",
            "2024-05-01 Same Day A（1/3）",
            "2024-05-01 Same Day A（2/3）",
            "2025-01-15 Newer Ep (2/2)",
            "2025-01-15 Newer Ep (1/2)",
            "2023-11-20 Older Ep",
        ]
        got_desc = sorted(titles, key=lambda t: OSORT.sort_key(t, desc=True))
        self.assertEqual(got_desc, [
            "2025-01-15 Newer Ep (1/2)",
            "2025-01-15 Newer Ep (2/2)",
            "2024-05-01 Same Day A（1/3）",
            "2024-05-01 Same Day A（2/3）",
            "2024-05-01 Same Day A（3/3）",
            "2024-05-01 Same Day B",
            "2023-11-20 Older Ep",
            "Bonus Without Date",
        ])

        got_asc = sorted(titles, key=lambda t: OSORT.sort_key(t, desc=False))
        self.assertEqual(got_asc, [
            "2023-11-20 Older Ep",
            "2024-05-01 Same Day A（1/3）",
            "2024-05-01 Same Day A（2/3）",
            "2024-05-01 Same Day A（3/3）",
            "2024-05-01 Same Day B",
            "2025-01-15 Newer Ep (1/2)",
            "2025-01-15 Newer Ep (2/2)",
            "Bonus Without Date",
        ])

    def test_sort_channel_accepts_spaced_json_success(self):
        eps = [
            ("2024-01-01 Ep（2/2）", "m2", False),
            ("2024-01-01 Ep（1/2）", "m1", False),
        ]
        posted = {}

        def fake_req(method, url, data=None, timeout=None):
            posted["data"] = data
            return _Resp(200, '{"success": true}')

        with mock.patch.object(OSORT.FM, "list_media", return_value=eps), \
             mock.patch.object(OSORT.OB, "req", side_effect=fake_req):
            res = OSORT.sort_channel("cid-1", "OB 101-200")
        self.assertTrue(res["ok"])
        self.assertEqual(posted["data"]["mediaIds[]"], ["m1", "m2"])
        self.assertEqual(res["first"], "2024-01-01 Ep（1/2）")
        self.assertEqual(res["last"], "2024-01-01 Ep（2/2）")

    def test_main_dynamic_direction_label(self):
        ntfy_calls = []
        with mock.patch.object(OSORT, "DESC", False), \
             mock.patch.object(OSORT, "QUIET", False), \
             mock.patch.object(OSORT.OB, "login"), \
             mock.patch.object(OSORT.OB, "rj", return_value=[{"cid": "c1", "name": "OB"}]), \
             mock.patch.object(OSORT.OB, "channel_id", return_value="c1"), \
             mock.patch.object(OSORT, "sort_channel", return_value={"cid": "c1", "name": "OB", "n": 2, "ok": True, "first": "a", "last": "b"}), \
             mock.patch.object(OSORT.OB, "wj"), \
             mock.patch.object(OSORT.OB, "ntfy", side_effect=lambda *a: ntfy_calls.append(a)):
            OSORT.main()
        self.assertEqual(len(ntfy_calls), 1)
        self.assertIn("最舊→最新", ntfy_calls[0][0])
        self.assertIn("最舊→最新", ntfy_calls[0][1])

    def test_sort_key_dynamic_desc_default_and_non200_rejected(self):
        with mock.patch.object(OSORT, "DESC", False):
            got = sorted(["2025-01-01 New", "2024-01-01 Old"], key=OSORT.sort_key)
        self.assertEqual(got, ["2024-01-01 Old", "2025-01-01 New"])

        eps = [("2024-01-01 Ep", "m1", False)]
        with mock.patch.object(OSORT.FM, "list_media", return_value=eps), \
             mock.patch.object(OSORT.OB, "req", return_value=_Resp(500, '{"success":true}')):
            res = OSORT.sort_channel("cid-1", "OB")
        self.assertFalse(res["ok"])


class TestBackfillGateAndOnboardPhaseB(unittest.TestCase):
    def test_ob_backfill_yml_has_completion_gate(self):
        txt = (ROOT / ".github/workflows/ob-backfill.yml").read_text(encoding="utf-8")
        doc = yaml.safe_load(txt)
        steps = doc["jobs"]["backfill"]["steps"]
        self.assertEqual(steps[1].get("id"), "gate")
        self.assertEqual(steps[1].get("if"), "github.event_name == 'schedule'")
        self.assertIn("trail/ob-pit.json", steps[1]["run"])
        self.assertIn('status") == "complete"', steps[1]["run"])
        self.assertIn('true_missing") == 0', steps[1]["run"])
        for st in steps[2:]:
            self.assertIn("steps.gate.outputs.skip != 'true'", st.get("if", ""), f"step {st.get('name')} missing gate guard")

    def test_transform_yml_ob_pit_and_idempotent_schedule_strip(self):
        tmpl = (ROOT / ".github/workflows/ob-backfill.yml").read_text(encoding="utf-8")
        t = {"slug": "demo", "slugu": "DEMO", "name": "Demo Show", "sha": "abc1234", "slot": 1}
        out1 = ONB.transform_yml(tmpl, t, "backfill", standalone=False)
        self.assertIn("trail/demo-pit.json", out1)
        self.assertNotIn("ob-pit", out1)
        self.assertNotIn("schedule:", out1)
        self.assertIn("workflow_dispatch:", out1)

        # Idempotent: even if schedule: is already removed from ob-backfill.yml in the future
        no_sched = tmpl.replace(
            '  schedule:\n    # 11-26 用戶裁定「敢死隊式補齊」：drain 每 3h 一班（8 班/日×12 集=96/日 → 986 集 ~10 天補完）\n    - cron: "30 1,4,7,10,13,16,19,22 * * *"\n',
            "",
        )
        out2 = ONB.transform_yml(no_sched, t, "backfill", standalone=False)
        self.assertIn("trail/demo-pit.json", out2)
        self.assertIn("workflow_dispatch:", out2)


class TestObUpdateFastSkipAnd504PhaseB(unittest.TestCase):
    def test_req_retries_504(self):
        calls = []

        def fake_req(method, url, **kw):
            calls.append(url)
            if len(calls) == 1:
                return _Resp(504, "gateway timeout")
            return _Resp(200, '{"ok": true}')

        with mock.patch.object(OB.SES, "request", side_effect=fake_req), \
             mock.patch.object(OB.time, "sleep"):
            OB._last_req[0] = 0.0
            r = OB.req("GET", f"{OB.BASE}/ting/GetPrivateChannels", tries=3)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(calls), 2)

    def test_ob_daily_fast_skip_skips_login_when_no_new_and_no_misplaced(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        old_ep = {
            "title": "Old Ep",
            "date": now - datetime.timedelta(days=30),
            "url": "https://example.invalid/old.mp3",
            "guid": "g-old",
            "desc": "",
            "img": "",
        }
        with mock.patch.object(OB, "BACKFILL", False), \
             mock.patch.object(OB, "rj", side_effect=lambda p, d=None: {"cid": "cid-main"} if p == OB.CHFILE else {"g-old": {"title": "Old"}}), \
             mock.patch.object(OB, "rss_items", return_value=[old_ep]), \
             mock.patch.object(OB, "find_misplaced_local", return_value={}), \
             mock.patch.object(OB, "emit_pit", return_value={"completed_eps": 1, "official_available": 1, "true_missing": 0}) as m_pit, \
             mock.patch.object(OB, "ntfy") as m_ntfy, \
             mock.patch.object(OB, "login") as m_login:
            OB.main()
        m_login.assert_not_called()
        m_pit.assert_called_once()
        m_ntfy.assert_called_once()
        self.assertEqual(m_ntfy.call_args[0][2], 1)

    def test_ob_daily_does_not_fast_skip_when_misplaced_exists(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        old_ep = {
            "title": "Old Ep",
            "date": now - datetime.timedelta(days=30),
            "url": "https://example.invalid/old.mp3",
            "guid": "g-old",
            "desc": "",
            "img": "",
        }
        with mock.patch.object(OB, "BACKFILL", False), \
             mock.patch.object(OB, "rj", side_effect=lambda p, d=None: {"cid": "cid-main"} if p == OB.CHFILE else {"g-old": {"title": "Old"}}), \
             mock.patch.object(OB, "rss_items", return_value=[old_ep]), \
             mock.patch.object(OB, "find_misplaced_local", return_value={"g-old": old_ep}), \
             mock.patch.object(OB, "login", side_effect=RuntimeError("entered-login")) as m_login:
            with self.assertRaisesRegex(RuntimeError, "entered-login"):
                OB.main()
        m_login.assert_called_once()

    def test_ob_daily_does_not_fast_skip_when_new_ship_has_no_cid(self):
        with mock.patch.object(OB, "BACKFILL", False), \
             mock.patch.dict(os.environ, {"OB_CID": ""}), \
             mock.patch.object(OB, "rj", return_value={}), \
             mock.patch.object(OB, "rss_items", side_effect=AssertionError("should login before RSS on new ship")), \
             mock.patch.object(OB, "login", side_effect=RuntimeError("entered-login-new-ship")) as m_login:
            with self.assertRaisesRegex(RuntimeError, "entered-login-new-ship"):
                OB.main()
        m_login.assert_called_once()


class TestShiftGuardAndConductorPhaseB(unittest.TestCase):
    def test_fleet_conductor_uses_timegm(self):
        src = (ROOT / "jobs/fleet_conductor.py").read_text(encoding="utf-8")
        self.assertIn("calendar.timegm", src)
        self.assertNotIn("time.mktime", src)

    def test_shift_guard_guards_conductor_when_sidecar_has_backlog(self):
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "podcast"), exist_ok=True)
            os.makedirs(os.path.join(td, "trail"), exist_ok=True)
            Path(td, "podcast", "demo_onboard.json").write_text(json.dumps({"slug": "demo"}), encoding="utf-8")
            Path(td, "trail", "demo-pit.json").write_text(json.dumps({"true_missing": 42}), encoding="utf-8")

            stale = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 8 * 3600))
            calls = []

            def fake_gh(path, method="GET", **kw):
                calls.append((method, path))
                if method == "GET":
                    return _Resp(200, json_data={"workflow_runs": [{
                        "status": "completed",
                        "run_started_at": stale,
                        "created_at": stale,
                    }]})
                return _Resp(204, "")

            with mock.patch.object(SG, "_REPO", td), \
                 mock.patch.object(SG, "gh", side_effect=fake_gh), \
                 mock.patch.object(SG, "NTFY", "https://ntfy.sh/test-topic"), \
                 mock.patch.object(SG._NTFY, "send") as m_send:
                ok, disp = SG.guard_conductor()
            self.assertTrue(ok)
            self.assertTrue(disp)
            self.assertEqual(len(calls), 2)
            self.assertIn("fleet-conductor.yml/runs", calls[0][1])
            self.assertEqual(calls[1][0], "POST")
            self.assertIn("fleet-conductor.yml/dispatches", calls[1][1])
            m_send.assert_called_once()

    def test_shift_guard_zero_api_when_no_sidecar(self):
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "podcast"), exist_ok=True)
            with mock.patch.object(SG, "_REPO", td), \
                 mock.patch.object(SG, "gh") as m_gh:
                self.assertEqual(SG.guard_conductor(), (True, False))
            m_gh.assert_not_called()

    def test_shift_guard_ob_uses_repo_path_isolates_api_errors_and_rejects_bool_backlog(self):
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "trail"), exist_ok=True)
            os.makedirs(os.path.join(td, "podcast"), exist_ok=True)
            Path(td, "trail", "ob-pit.json").write_text(
                json.dumps({"status": "complete", "true_missing": 0}), encoding="utf-8"
            )
            # Malformed bool true_missing must not count as int backlog
            Path(td, "podcast", "bad_onboard.json").write_text(json.dumps({"slug": "bad"}), encoding="utf-8")
            Path(td, "trail", "bad-pit.json").write_text(json.dumps({"true_missing": True}), encoding="utf-8")

            with mock.patch.object(SG, "_REPO", td), \
                 mock.patch.object(SG, "gh", side_effect=AssertionError("must not call GH")):
                self.assertEqual(SG.guard_ob(), (True, False))
                self.assertEqual(SG._active_sidecar_backlogs(), [])

            # API failure in guard_ob must be caught gracefully (never crash main / block guard_conductor)
            Path(td, "trail", "ob-pit.json").write_text(
                json.dumps({"status": "in_progress", "true_missing": 10}), encoding="utf-8"
            )
            with mock.patch.object(SG, "_REPO", td), \
                 mock.patch.object(SG, "gh", side_effect=RuntimeError("502 gateway")):
                self.assertEqual(SG.guard_ob(), (True, False))


class TestWorkflowsPoliciesAndStatePhaseB(unittest.TestCase):
    def test_shared_sync_gate_has_paths_filter(self):
        doc = yaml.safe_load((ROOT / ".github/workflows/shared-sync-gate.yml").read_text(encoding="utf-8"))
        on_blk = doc.get("on") or doc.get(True)
        for ev in ("push", "pull_request"):
            paths = on_blk[ev].get("paths") or []
            self.assertIn("podcast/eudic_slots.py", paths)
            self.assertIn("podcast/shared_sync_gate.py", paths)
            self.assertIn("policies/policies.json", paths)

    def test_five_bot_workflows_have_skip_ci(self):
        for wf in ("cron.yml", "discover.yml", "fleet-conductor.yml", "patrol.yml", "account-fleet.yml"):
            txt = (ROOT / ".github/workflows" / wf).read_text(encoding="utf-8")
            self.assertIn("[skip ci]", txt, f"{wf} missing [skip ci] in bot commit")

    def test_patrol_invokes_shift_guard_and_conductor_relieved(self):
        patrol = (ROOT / ".github/workflows/patrol.yml").read_text(encoding="utf-8")
        self.assertIn("jobs/shift_guard.py", patrol)

        fc = (ROOT / ".github/workflows/fleet-conductor.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "17 */3 * * *"', fc)
        self.assertNotIn('cron: "7,37 * * * *"', fc)

    def test_ubuntu_migration_and_runtime_cache(self):
        for wf in ("cron.yml", "discover.yml", "ting-ops.yml"):
            txt = (ROOT / ".github/workflows" / wf).read_text(encoding="utf-8")
            doc = yaml.safe_load(txt)
            self.assertIsInstance(doc, dict)
            self.assertIn("runs-on: ubuntu-latest", txt, f"{wf} not on ubuntu-latest")
            self.assertNotIn("windows-latest", txt, f"{wf} still references windows-latest")
            self.assertNotIn("architecture: x86", txt, f"{wf} still has architecture: x86")
            self.assertNotIn("shell: pwsh", txt, f"{wf} still has shell: pwsh")
            self.assertIn("actions/cache@v5", txt, f"{wf} missing cache@v5")
            self.assertIn("ting-runtime-linux-v26.11.1", txt, f"{wf} missing runtime cache key")
            self.assertIn("node lib/setup-runtime.cjs", txt, f"{wf} missing setup-runtime.cjs")

    def test_policies_no_duplicate_genre_bonus(self):
        pol = json.loads((ROOT / "policies/policies.json").read_text(encoding="utf-8"))
        self.assertIn("genre_bonus", pol.get("discovery", {}))
        self.assertNotIn("genre_bonus", pol.get("pipeline", {}))

    def test_state_channel_accounts_and_fleet_aligned(self):
        ca = json.loads((ROOT / "state/channel_accounts.json").read_text(encoding="utf-8"))
        chs = ca["channels"]
        self.assertNotIn("ae364342-2978-4649-8fbb-181eb9971326", chs)
        self.assertIn("d22488da-c69f-4ab9-a549-e4e02e956443", chs)
        self.assertEqual(chs["d22488da-c69f-4ab9-a549-e4e02e956443"]["source"], "test")
        for cid in (
            "dad172df-e133-47ca-a5be-0f0fdb50ab55",
            "d36c2252-9978-4a78-b3d6-e10b29139a1f",
            "346652a8-a67d-4a64-bf18-96205e9980ed",
        ):
            self.assertTrue(chs[cid].get("name"), f"{cid} missing name")
            self.assertEqual(chs[cid].get("series"), "On Being with Krista Tippett")

        fl = json.loads((ROOT / "state/fleet.json").read_text(encoding="utf-8"))
        by_acct = {x["account"]: x for x in fl["fleet"]}
        self.assertEqual(by_acct["echo0417"]["status"], "phone_locked")
        self.assertEqual(by_acct["tingfleet6591"]["role"], "worker")
        self.assertIn("d22488da-c69f-4ab9-a549-e4e02e956443", by_acct["tingfleet6591"]["channels"])

    def test_public_repo_sanitized_stage_2(self):
        for rel in (
            "lib/native/core-a.node",
            "lib/native/core-b.node",
            "lib/native/core-linux.node",
            "state/fleet.enc",
        ):
            self.assertFalse((ROOT / rel).exists(), f"public repo must not track {rel}")

        af = (ROOT / ".github/workflows/account-fleet.yml").read_text(encoding="utf-8")
        self.assertIn("actions/upload-artifact@v6", af)
        self.assertIn("retention-days: 7", af)
        self.assertNotIn("git add state/fleet.enc", af)
        self.assertIn("type: choice", af)
        self.assertNotIn("fleet_${{ inputs.action }}", af)

        gp = (ROOT / "jobs/git_push.sh").read_text(encoding="utf-8")
        self.assertNotIn("core-linux.node", gp)

        # fleet_report.cjs must display shadow fleet.json cleanly even without FLEET_KEY when .enc absent
        import subprocess
        env = {k: v for k, v in os.environ.items() if k not in ("FLEET_KEY", "FLEET_ENC_PATH")}
        proc = subprocess.run(
            ["node", "jobs/fleet_report.cjs"],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f"fleet_report failed without FLEET_KEY: {proc.stdout} {proc.stderr}")
        self.assertIn("shadow fleet.json entries:", proc.stdout)

    def test_pages_workflow_and_discover_dispatch_guard(self):
        pages_path = ROOT / ".github/workflows/pages.yml"
        self.assertTrue(pages_path.exists(), "pages.yml missing")
        pdoc = yaml.safe_load(pages_path.read_text(encoding="utf-8"))
        self.assertIsInstance(pdoc, dict)
        on_blk = pdoc.get("on") or pdoc.get(True) or {}
        self.assertIn("workflow_dispatch", on_blk)
        push_blk = on_blk.get("push") or {}
        self.assertIn("main", push_blk.get("branches") or [])
        self.assertEqual(push_blk.get("paths"), ["docs/**"])

        perms = pdoc.get("permissions") or {}
        self.assertEqual(perms.get("contents"), "read")
        self.assertEqual(perms.get("pages"), "write")
        self.assertEqual(perms.get("id-token"), "write")

        conc = pdoc.get("concurrency") or {}
        self.assertEqual(conc.get("group"), "pages")
        self.assertIs(conc.get("cancel-in-progress"), False)

        deploy = (pdoc.get("jobs") or {}).get("deploy") or {}
        self.assertEqual((deploy.get("environment") or {}).get("name"), "github-pages")
        steps = deploy.get("steps") or []
        uses_list = [s.get("uses") for s in steps if isinstance(s, dict) and s.get("uses")]
        self.assertIn("actions/checkout@v6", uses_list)
        self.assertIn("actions/configure-pages@v6", uses_list)
        self.assertIn("actions/upload-pages-artifact@v5", uses_list)
        self.assertIn("actions/deploy-pages@v5", uses_list)
        up_step = next(s for s in steps if isinstance(s, dict) and s.get("uses") == "actions/upload-pages-artifact@v5")
        self.assertEqual((up_step.get("with") or {}).get("path"), "docs")

        disc_txt = (ROOT / ".github/workflows/discover.yml").read_text(encoding="utf-8")
        ddoc = yaml.safe_load(disc_txt)
        self.assertEqual((ddoc.get("permissions") or {}).get("actions"), "write")
        self.assertIn("[skip ci]", disc_txt)
        self.assertIn("git diff --cached --quiet -- docs/", disc_txt)
        self.assertIn("actions/workflows/pages.yml/dispatches", disc_txt)


if __name__ == "__main__":
    unittest.main()
