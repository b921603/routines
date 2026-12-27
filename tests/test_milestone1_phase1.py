"""Milestone 1 (Phase 1) comprehensive offline regression tests:
- patrol.py: fleet_heartbeat per_page=100 + Link rel="next" pagination (33+ workflows),
  TRANSCODE_GRACE_SEC=2700 PENDING_TRANSCODE vs orphan, App-JSON-first _scan_account &
  anomaly fallback, pits_report local-first for routines, P4.1 ai_subtitle_requeue 3-attempt
  backoff (24h -> 72h -> dead_letter) & resolved cleanup.
- gate.py: open_gate steady-only health + per-account backfill WIP gating + backlog_wip_limit=0
  compat, LLM_BUDGET_MONTHLY externalized to policies.json#pipeline.llm_budget_monthly &
  429/503 retries excluded from n (tracked in retries), onboard_cooldown_hours=24.
- eudic_slots.py v4 (upload_slots v2): slots-state branch, per-account slots/{acct}.json,
  slot/lease dual mode, main 4/5 hard fast-lane reservation vs fleet6591 5/5, ob_update lease wiring.
- workflows & policies: ob-backfill.yml, slots-gc.yml, patrol.yml, discover.yml, policies.json,
  state/upload_slots.json tombstone.
"""
import base64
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
for _p in (str(ROOT / "podcast"), str(ROOT / "jobs"), str(ROOT / "lib")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import eudic_slots as ES  # noqa: E402
import gate as GATE  # noqa: E402
import ob_update as OB  # noqa: E402
import patrol as PT  # noqa: E402


class _Resp:
    def __init__(self, status_code=200, data=None, headers=None, text=""):
        self.status_code = status_code
        self._data = data
        self.headers = headers or {}
        self.text = text or (json.dumps(data) if data is not None else "")

    def json(self):
        return self._data


class TestPatrolMilestone1(unittest.TestCase):
    def test_fleet_heartbeat_paginates_per_page_100_and_link_next(self):
        page1_wfs = [{"name": f"wf-{i}", "id": i} for i in range(1, 32)]
        page2_wfs = [{"name": "the_rest_is_history-daily", "id": 35}]
        seen_urls = []
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600))

        def fake_get(url, headers=None, timeout=30):
            seen_urls.append(url)
            if url.endswith("/actions/workflows?per_page=100"):
                return _Resp(
                    200,
                    {"total_count": 35, "workflows": page1_wfs},
                    headers={"Link": '<https://api.github.com/repos/b921603/routines/actions/workflows?per_page=100&page=2>; rel="next"'},
                )
            if "page=2" in url:
                return _Resp(200, {"total_count": 35, "workflows": page2_wfs}, headers={})
            if "/workflows/35/runs" in url:
                return _Resp(200, {"workflow_runs": [{"status": "completed", "conclusion": "success", "created_at": now_iso}]})
            return _Resp(200, {"workflow_runs": []})

        with mock.patch.object(PT.requests, "get", side_effect=fake_get):
            summary, amber = PT.fleet_heartbeat({"routines": [("the_rest_is_history-daily", 36)]})
        self.assertEqual(amber, [])
        self.assertIn("the_rest_is_history-daily✓", summary)
        self.assertTrue(any("per_page=100" in u for u in seen_urls))
        self.assertTrue(any("page=2" in u for u in seen_urls))

    def test_transcode_grace_pending_vs_permanent_orphan(self):
        snap_ts = 1798340000.0
        snap_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(snap_ts))
        recent_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(snap_ts - 900))   # 15m (<45m)
        old_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(snap_ts - 3600))     # 60m (>45m)

        self.assertEqual(PT.TRANSCODE_GRACE_SEC, 2700)
        self.assertTrue(PT._is_within_transcode_grace({"mid": "m1", "created_at": recent_iso}, snap_ts))
        self.assertFalse(PT._is_within_transcode_grace({"mid": "m2", "created_at": old_iso}, snap_ts))
        self.assertFalse(PT._is_within_transcode_grace({"mid": "m3"}, snap_ts))
        self.assertTrue(PT._is_within_transcode_grace("m4", snap_ts, article_times={"m4": recent_iso}))
        # Fallback 2: local trail/*_parts.jsonl exact upload timestamp when App API omits created_at
        recent_ups = {("cid-m", "2018-07-01 welcome"): snap_ts - 600}
        self.assertTrue(PT._is_within_transcode_grace(
            {"mid": "m5", "title": "2018-07-01 Welcome"}, snap_ts, cid="cid-m", recent_uploads=recent_ups,
        ))
        old_ups = {("cid-m", "2018-07-01 old ep"): snap_ts - 4000}
        self.assertFalse(PT._is_within_transcode_grace(
            {"mid": "m6", "title": "2018-07-01 Old Ep"}, snap_ts, cid="cid-m", recent_uploads=old_ups,
        ))
        # Fallback 3: first_seen 45m grace ONLY when channel/account is actively uploading (idle -> immediate AMBER)
        fs = {}
        self.assertFalse(PT._is_within_transcode_grace({"mid": "m-idle"}, snap_ts, first_seen_map=fs, channel_active_upload=False))
        self.assertNotIn("m-idle", fs)
        self.assertTrue(PT._is_within_transcode_grace({"mid": "m-act"}, snap_ts, first_seen_map=fs, channel_active_upload=True))
        self.assertEqual(fs["m-act"], snap_ts)
        # Same mid 20m later -> still PENDING_TRANSCODE; 50m later -> promoted to permanent orphan (False)
        self.assertTrue(PT._is_within_transcode_grace({"mid": "m-act"}, snap_ts + 1200, first_seen_map=fs, channel_active_upload=True))
        self.assertFalse(PT._is_within_transcode_grace({"mid": "m-act"}, snap_ts + 3000, first_seen_map=fs, channel_active_upload=True))
        # Real-world Eudic +7h server-local-as-UTC skew calibration (04:55:57 UTC returned as 11:55:56Z!)
        skew_iso_recent = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(snap_ts - 773 + 7 * 3600))
        skew_iso_old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(snap_ts - 3600 + 7 * 3600))
        cal_audit = {"by_cid": {"cid-m": {"no_audio_mids": [{"mid": "m5", "title": "2018-07-01 Welcome", "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(snap_ts - 600 + 7 * 3600))}]}}}
        inferred = PT._infer_api_tz_offset_sec(cal_audit, recent_ups)
        self.assertEqual(inferred, 7 * 3600.0)
        self.assertTrue(PT._is_within_transcode_grace(
            {"mid": "m-uncommitted", "title": "Just Uploaded", "created_at": skew_iso_recent},
            snap_ts, cid="cid-m", recent_uploads=recent_ups, api_tz_offset_sec=inferred,
        ))
        self.assertFalse(PT._is_within_transcode_grace(
            {"mid": "m-old-skew", "title": "Old Skewed Ep", "created_at": skew_iso_old},
            snap_ts, cid="cid-m", recent_uploads=recent_ups, api_tz_offset_sec=inferred,
        ))

        with tempfile.TemporaryDirectory() as td:
            audit_path = os.path.join(td, "ting_audit.json")
            state_path = os.path.join(td, "patrol-state.json")
            heal_path = os.path.join(td, "patrol-heal-log.json")
            pol = {
                "allocation": {"managed_accounts": ["main"]},
                "patrol": {"write": False, "p41": {"live_actions": [], "shadow_actions": []}},
                "pipeline": {"pits": [{"family": "ob", "prefix": "On Being", "search": "On Being with Krista Tippett", "mode": "backlog"}]},
            }
            fake_cli = mock.MagicMock()
            fake_sc = {
                "On Being 001-100": (
                    {"Id": "cid-ob", "Name": "On Being 001-100", "Description": "Clean text.", "Thumb": "https://img/ok.jpg"},
                    10, [], set(), "main", [],
                )
            }
            fake_gr = {
                "On Being with Krista Tippett": {
                    "Id": "gid-ob", "Name": "On Being with Krista Tippett",
                    "TotalMediaCount": 1, "Description": "Clean.", "Thumb": "https://img/g.jpg",
                }
            }

            # Case 1: created 15m before snapshot -> PENDING_TRANSCODE -> GREEN
            Path(audit_path).write_text(json.dumps({
                "v": 1, "snapshot_started_at": snap_iso, "at": snap_iso,
                "by_cid": {
                    "cid-ob": {
                        "cid": "cid-ob", "audited_articles": 10, "has_audited": True,
                        "no_audio_mids": [{"mid": "m-fresh", "title": "Just Uploaded", "created_at": recent_iso}],
                        "missing_lrc_mids": [],
                    }
                },
            }), encoding="utf-8")
            with mock.patch.object(PT, "STATE_PATH", state_path), \
                 mock.patch.object(PT, "HEAL_LOG_PATH", heal_path), \
                 mock.patch.object(PT, "TING_AUDIT_PATH", audit_path), \
                 mock.patch.object(PT, "_load_policies", return_value=pol), \
                 mock.patch.object(PT, "_load_accounts", return_value={"accounts": {"main": {"vip": True}}}), \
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
            self.assertEqual(run0["channels"]["On Being 001-100"]["api_audit"]["pending_transcode_count"], 1)

            # Case 2: created 60m before snapshot -> real orphan -> AMBER
            Path(audit_path).write_text(json.dumps({
                "v": 1, "snapshot_started_at": snap_iso, "at": snap_iso,
                "by_cid": {
                    "cid-ob": {
                        "cid": "cid-ob", "audited_articles": 10, "has_audited": True,
                        "no_audio_mids": [{"mid": "m-old", "title": "Broken Audio", "created_at": old_iso}],
                        "missing_lrc_mids": [],
                    }
                },
            }), encoding="utf-8")
            with mock.patch.object(PT, "STATE_PATH", state_path), \
                 mock.patch.object(PT, "HEAL_LOG_PATH", heal_path), \
                 mock.patch.object(PT, "TING_AUDIT_PATH", audit_path), \
                 mock.patch.object(PT, "_load_policies", return_value=pol), \
                 mock.patch.object(PT, "_load_accounts", return_value={"accounts": {"main": {"vip": True}}}), \
                 mock.patch.object(PT, "_scan_account", return_value=(fake_sc, fake_gr, fake_cli)), \
                 mock.patch.object(PT, "fleet_heartbeat", return_value=("ok", [])), \
                 mock.patch.object(PT, "pits_report", side_effect=lambda r, _p=None: r.__setitem__("pits", [])), \
                 mock.patch.object(PT, "shared_modules_drift", return_value={"eudic_slots.py": {"status": "ok"}}), \
                 mock.patch.object(PT, "slots_summary", return_value={"live": 0, "cap": 5, "by_acct": {}}), \
                 mock.patch.object(PT, "ntfy"), \
                 mock.patch.dict(os.environ, {"PATROL_WRITE": "0", "TING_AUDIT_PATH": audit_path}):
                PT.main()
            run1 = json.loads(Path(state_path).read_text(encoding="utf-8"))["runs"][0]
            self.assertEqual(run1["verdict"], "AMBER")
            self.assertEqual(run1["channels"]["On Being 001-100"]["api_audit"]["no_audio_count"], 1)

    def test_scan_account_app_json_first_and_anomaly_escalation(self):
        fake_cli = mock.MagicMock()
        fake_ships = {
            "On Being 001-100": {"Id": "cid-ok", "Name": "On Being 001-100"},
            "On Being 101-200": {"Id": "cid-anom", "Name": "On Being 101-200"},
            "On Being 201-300": {"Id": "cid-drop", "Name": "On Being 201-300"},
            "On Being 301-400": {"Id": "cid-thumb", "Name": "On Being 301-400"},
        }
        scan_calls = []

        def fake_scan(cli, cid, max_pages=None):
            scan_calls.append((cid, max_pages))
            return (10 if max_pages == 1 else 120, [], set(), [])

        api_audit = {
            "by_cid": {
                "cid-ok": {"cid": "cid-ok", "fetch_ok": True, "partial": False, "audited_articles": 140, "no_audio_mids": [], "missing_thumb_count": 0},
                "cid-anom": {"cid": "cid-anom", "fetch_ok": True, "partial": False, "audited_articles": 120, "no_audio_mids": [{"mid": "m1"}]},
                "cid-drop": {"cid": "cid-drop", "fetch_ok": True, "partial": False, "audited_articles": 110, "no_audio_mids": []},
                "cid-thumb": {"cid": "cid-thumb", "fetch_ok": True, "partial": False, "audited_articles": 120, "no_audio_mids": [], "missing_thumb_count": 1},
            }
        }
        prev_ch = {"On Being 001-100": {"count": 140}, "On Being 201-300": {"count": 120}, "On Being 301-400": {"count": 120}}
        with mock.patch.object(PT, "_creds_for_acct", return_value=("u", "p", "")), \
             mock.patch.object(PT.MC, "MediaClient", return_value=fake_cli), \
             mock.patch.object(PT, "ships_and_groups", return_value=(fake_ships, {})), \
             mock.patch.object(PT, "channel_scan", side_effect=fake_scan):
            sc, _gr, _cli = PT._scan_account("main", {}, api_audit=api_audit, prev_ch=prev_ch)

        call_map = dict(scan_calls)
        self.assertEqual(call_map["cid-ok"], 1)                    # Fast App JSON path: 1-page spot check only
        self.assertEqual(sc["On Being 001-100"][1], 140)           # Count from App JSON
        self.assertEqual(call_map["cid-anom"], PT.MAX_PAGES)       # Escalated due to no_audio_mids
        self.assertEqual(call_map["cid-drop"], PT.MAX_PAGES)       # Escalated due to count shrink
        self.assertEqual(call_map["cid-thumb"], PT.MAX_PAGES)      # Escalated due to missing_thumb_count > 0

    def test_pits_report_reads_routines_locally_without_http(self):
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "trail"), exist_ok=True)
            Path(td, "trail", "ob-pit.json").write_text(json.dumps({
                "protocol": "pit-status/1", "family": "ob", "status": "complete",
                "completion": 1.0, "true_missing": 0, "completed_eps": 988,
                "official_available": 988, "updated_at": "2026-12-27T00:00:00Z",
            }), encoding="utf-8")
            pol = {"pipeline": {"pits": [
                {"family": "ob", "prefix": "On Being", "mode": "backlog"},
                {"family": "tff", "prefix": "The Tim Ferriss Show #", "mode": "backlog"},
            ]}}
            rep = {"channels": {"On Being 001-100": {"count": 100}, "The Tim Ferriss Show #001-100": {"count": 100}}}
            urls = []

            def fake_get(url, timeout=30):
                urls.append(url)
                return _Resp(200, {"protocol": "pit-status/1", "status": "complete", "completion": 1.0, "true_missing": 0})

            with mock.patch.object(PT.requests, "get", side_effect=fake_get):
                PT.pits_report(rep, pol=pol, repo_root=td)

        self.assertEqual(len(urls), 1)
        self.assertIn("tf-engine", urls[0])
        by_fam = {p["family"]: p for p in rep["pits"]}
        self.assertEqual(by_fam["ob"]["source"], "engine")
        self.assertEqual(by_fam["ob"]["true_missing"], 0)
        self.assertEqual(by_fam["tff"]["source"], "engine")

    def test_p41_ai_subtitle_requeue_backoff_24h_72h_dead_letter_and_cleanup(self):
        pol = {
            "patrol": {"write": True, "p41": {
                "live_actions": ["ai_subtitle_requeue"],
                "shadow_actions": [],
                "max_heals_per_run": 10,
            }},
            "pipeline": {"pits": [{"family": "ob", "prefix": "On Being", "search": "On Being with Krista Tippett"}]},
        }
        accts = {"accounts": {"main": {"vip": True}}}
        cli = mock.MagicMock()
        cli.batch_ai_subtitle.return_value = True
        scanned_all = {
            "On Being 101-200": (
                {"Id": "cid-101", "Name": "On Being 101-200", "Description": "Clean."},
                10, [], set(), "main",
                [{"mid": "m-stubborn", "title": "Stubborn", "processing": False, "has_lrc": False}],
            )
        }
        audit_missing = {
            "v": 1, "by_cid": {
                "cid-101": {"cid": "cid-101", "fetch_ok": True, "partial": False,
                            "audited_articles": 10, "no_audio_mids": [], "missing_lrc_mids": ["m-stubborn"]}
            }
        }
        tracker = {}
        t0 = 1798340000.0

        # Attempt 1 -> schedules 24h backoff
        r1 = PT.plan_and_apply_p41(
            pol=pol, accts_state=accts, scanned_all=scanned_all, groups={}, group_accts_map={},
            clients={"main": cli}, prev_gr={}, patrol_write=True, api_audit=audit_missing,
            subtitle_attempts=tracker, now_ts=t0,
        )
        self.assertEqual(r1["executed_count"], 1)
        self.assertEqual(tracker["m-stubborn"]["attempts"], 1)
        self.assertEqual(tracker["m-stubborn"]["status"], "pending")
        self.assertEqual(tracker["m-stubborn"]["next_retry_ts"], t0 + 24 * 3600)

        # +12h (<24h) -> skipped due to backoff
        r_skip1 = PT.plan_and_apply_p41(
            pol=pol, accts_state=accts, scanned_all=scanned_all, groups={}, group_accts_map={},
            clients={"main": cli}, prev_gr={}, patrol_write=True, api_audit=audit_missing,
            subtitle_attempts=tracker, now_ts=t0 + 12 * 3600,
        )
        self.assertEqual(r_skip1["executed_count"], 0)
        self.assertTrue(any(x.get("reason") == "subtitle_backoff" for x in r_skip1["skipped"]))

        # +25h (>=24h) -> Attempt 2 -> schedules 72h backoff
        t2 = t0 + 25 * 3600
        r2 = PT.plan_and_apply_p41(
            pol=pol, accts_state=accts, scanned_all=scanned_all, groups={}, group_accts_map={},
            clients={"main": cli}, prev_gr={}, patrol_write=True, api_audit=audit_missing,
            subtitle_attempts=tracker, now_ts=t2,
        )
        self.assertEqual(r2["executed_count"], 1)
        self.assertEqual(tracker["m-stubborn"]["attempts"], 2)
        self.assertEqual(tracker["m-stubborn"]["next_retry_ts"], t2 + 72 * 3600)

        # +48h after attempt 2 (<72h) -> skipped
        r_skip2 = PT.plan_and_apply_p41(
            pol=pol, accts_state=accts, scanned_all=scanned_all, groups={}, group_accts_map={},
            clients={"main": cli}, prev_gr={}, patrol_write=True, api_audit=audit_missing,
            subtitle_attempts=tracker, now_ts=t2 + 48 * 3600,
        )
        self.assertEqual(r_skip2["executed_count"], 0)

        # Temporarily processing=True while still missing LRC in API audit MUST preserve attempt count (not wipe it!)
        scanned_proc = {
            "On Being 101-200": (
                {"Id": "cid-101", "Name": "On Being 101-200", "Description": "Clean."},
                10, [], set(), "main",
                [{"mid": "m-stubborn", "title": "Stubborn", "processing": True, "has_lrc": False}],
            )
        }
        r_proc = PT.plan_and_apply_p41(
            pol=pol, accts_state=accts, scanned_all=scanned_proc, groups={}, group_accts_map={},
            clients={"main": cli}, prev_gr={}, patrol_write=True, api_audit=audit_missing,
            subtitle_attempts=tracker, now_ts=t2 + 50 * 3600,
        )
        self.assertEqual(r_proc["executed_count"], 0)
        self.assertEqual(tracker["m-stubborn"]["attempts"], 2)

        # +73h after attempt 2 -> Attempt 3 -> dead_letter
        t3 = t2 + 73 * 3600
        r3 = PT.plan_and_apply_p41(
            pol=pol, accts_state=accts, scanned_all=scanned_all, groups={}, group_accts_map={},
            clients={"main": cli}, prev_gr={}, patrol_write=True, api_audit=audit_missing,
            subtitle_attempts=tracker, now_ts=t3,
        )
        self.assertEqual(r3["executed_count"], 1)
        self.assertEqual(tracker["m-stubborn"]["attempts"], 3)
        self.assertEqual(tracker["m-stubborn"]["status"], "dead_letter")
        self.assertIsNone(tracker["m-stubborn"]["next_retry_ts"])

        # +1000h later -> permanently skipped as dead_letter
        r4 = PT.plan_and_apply_p41(
            pol=pol, accts_state=accts, scanned_all=scanned_all, groups={}, group_accts_map={},
            clients={"main": cli}, prev_gr={}, patrol_write=True, api_audit=audit_missing,
            subtitle_attempts=tracker, now_ts=t3 + 1000 * 3600,
        )
        self.assertEqual(r4["executed_count"], 0)
        self.assertTrue(any(x.get("reason") == "subtitle_dead_letter" for x in r4["skipped"]))
        self.assertEqual(cli.batch_ai_subtitle.call_count, 3)

        # Once LRC is resolved in complete audit, tracker entry is evicted cleanly
        audit_clean = {
            "v": 1, "by_cid": {
                "cid-101": {"cid": "cid-101", "fetch_ok": True, "partial": False,
                            "audited_articles": 10, "no_audio_mids": [], "missing_lrc_mids": []}
            }
        }
        PT.plan_and_apply_p41(
            pol=pol, accts_state=accts, scanned_all=scanned_all, groups={}, group_accts_map={},
            clients={"main": cli}, prev_gr={}, patrol_write=True, api_audit=audit_clean,
            subtitle_attempts=tracker, now_ts=t3 + 1001 * 3600,
        )
        self.assertNotIn("m-stubborn", tracker)


class TestGateMilestone1(unittest.TestCase):
    def _run_gate_case(self, pol_dict, ps_dict, gs_dict, wo_dict=None):
        with tempfile.TemporaryDirectory() as td:
            old_cwd = os.getcwd()
            os.chdir(td)
            try:
                os.makedirs("policies", exist_ok=True)
                os.makedirs("state", exist_ok=True)
                os.makedirs("podcast", exist_ok=True)
                Path("policies/policies.json").write_text(json.dumps(pol_dict), encoding="utf-8")
                Path("state/patrol-state.json").write_text(json.dumps(ps_dict), encoding="utf-8")
                Path("state/gate-state.json").write_text(json.dumps(gs_dict), encoding="utf-8")
                Path("state/channel_accounts.json").write_text(json.dumps({
                    "accounts": {"main": {"vip": True}, "fleet6591": {"vip": False}},
                    "channels": {}, "series_anchor": {"The Rest Is History": "fleet6591"},
                }), encoding="utf-8")
                if wo_dict is not None:
                    Path("state/pit-work-order.json").write_text(json.dumps(wo_dict), encoding="utf-8")

                seen_alloc_pol = {}

                def fake_assign(series, cand_meta=None, policies=None, **kw):
                    seen_alloc_pol["managed"] = list((policies.get("allocation") or {}).get("managed_accounts") or [])
                    managed = seen_alloc_pol["managed"]
                    return (managed[0], {"reason": "mock"}) if managed else (None, {"reason": "none"})

                with mock.patch.object(GATE, "POL", "policies/policies.json"), \
                     mock.patch.object(GATE, "PSTATE", "state/patrol-state.json"), \
                     mock.patch.object(GATE, "GSTATE", "state/gate-state.json"), \
                     mock.patch.object(GATE, "WORK_ORDER", "state/pit-work-order.json"), \
                     mock.patch.object(GATE, "eligible_top", return_value=[]), \
                     mock.patch.object(GATE, "ntfy"), \
                     mock.patch.object(GATE.AL, "assign_new_dynamic", side_effect=fake_assign), \
                     mock.patch.dict(os.environ, {"GATE_NET_DEMO": "", "GEMINI_API_KEY": ""}):
                    GATE.main()
                gs_out = json.loads(Path("state/gate-state.json").read_text(encoding="utf-8"))
                return gs_out, seen_alloc_pol
            finally:
                os.chdir(old_cwd)

    def test_open_gate_per_account_wip_and_steady_only_health(self):
        base_pol = {
            "allocation": {"managed_accounts": ["main", "fleet6591"], "default_new": "fleet6591",
                           "series_anchor": {"On Being with Krista Tippett": "main", "The Rest Is History": "fleet6591"}},
            "pipeline": {
                "backlog_wip_limit": 2, "account_wip_limit": 1, "onboard_cooldown_hours": 24,
                "fleet_max_active_shows": 12, "monthly_pit_budget": 8, "gate_autonomy": "propose",
                "steady_criteria": {"audit_green_days": 2},
                "pits": [
                    {"family": "ob", "prefix": "On Being", "search": "On Being with Krista Tippett", "mode": "backlog"},
                    {"family": "the_rest_is_history", "prefix": "The Rest Is History", "search": "The Rest Is History", "mode": "backlog"},
                ],
            },
        }
        # 1) ob steady healthy, trih backfilling on fleet6591 -> main idle -> OPEN & only main eligible!
        ps_one_bf = {"runs": [
            {"verdict": "GREEN", "pits": [
                {"family": "ob", "mode": "backlog", "source": "engine", "status": "complete", "true_missing": 0, "follow_lag_days": 0.5},
                {"family": "the_rest_is_history", "mode": "backlog", "source": "engine", "status": "in_progress", "true_missing": 200},
            ]},
            {"verdict": "GREEN", "pits": []},
        ]}
        gs1, alloc1 = self._run_gate_case(base_pol, ps_one_bf, {"approvals": []})
        self.assertTrue(gs1["last_open"])
        self.assertEqual(alloc1["managed"], ["main"])

        # 2) Both main (ob) and fleet6591 (trih) backfilling -> total=2 >= backlog_wip_limit=2 -> HOLD
        ps_two_bf = {"runs": [
            {"verdict": "GREEN", "pits": [
                {"family": "ob", "mode": "backlog", "source": "engine", "status": "in_progress", "true_missing": 50},
                {"family": "the_rest_is_history", "mode": "backlog", "source": "engine", "status": "in_progress", "true_missing": 200},
            ]},
            {"verdict": "GREEN", "pits": []},
        ]}
        gs2, _ = self._run_gate_case(base_pol, ps_two_bf, {"approvals": []})
        self.assertFalse(gs2["last_open"])

        # 3) Steady show ob unhealthy (follow_lag_days=12 > 7) -> all_steady_healthy=False -> HOLD
        ps_unhealthy_steady = {"runs": [
            {"verdict": "GREEN", "pits": [
                {"family": "ob", "mode": "backlog", "source": "engine", "status": "complete", "true_missing": 0, "follow_lag_days": 12.0},
                {"family": "the_rest_is_history", "mode": "backlog", "source": "engine", "status": "in_progress", "true_missing": 200},
            ]},
            {"verdict": "GREEN", "pits": []},
        ]}
        gs3, _ = self._run_gate_case(base_pol, ps_unhealthy_steady, {"approvals": []})
        self.assertFalse(gs3["last_open"])

        # 4) Legacy backlog_wip_limit=0: 1 active backfill -> HOLD; 0 active backfills -> OPEN
        pol_zero = json.loads(json.dumps(base_pol))
        pol_zero["pipeline"]["backlog_wip_limit"] = 0
        gs4a, _ = self._run_gate_case(pol_zero, ps_one_bf, {"approvals": []})
        self.assertFalse(gs4a["last_open"])
        ps_all_done = {"runs": [
            {"verdict": "GREEN", "pits": [
                {"family": "ob", "mode": "backlog", "source": "engine", "status": "complete", "true_missing": 0},
                {"family": "the_rest_is_history", "mode": "backlog", "source": "engine", "status": "complete", "true_missing": 0},
            ]},
            {"verdict": "GREEN", "pits": []},
        ]}
        gs4b, _ = self._run_gate_case(pol_zero, ps_all_done, {"approvals": []})
        self.assertTrue(gs4b["last_open"])

    def test_onboard_cooldown_hours_respects_non_refunded_approvals_and_wo(self):
        pol = {
            "allocation": {"managed_accounts": ["main", "fleet6591"]},
            "pipeline": {
                "backlog_wip_limit": 2, "account_wip_limit": 1, "onboard_cooldown_hours": 24,
                "fleet_max_active_shows": 12, "monthly_pit_budget": 8, "gate_autonomy": "propose",
                "steady_criteria": {"audit_green_days": 2},
                "pits": [{"family": "ob", "prefix": "On Being", "mode": "backlog"}],
            },
        }
        ps = {"runs": [
            {"verdict": "GREEN", "pits": [{"family": "ob", "mode": "backlog", "source": "engine", "status": "complete", "true_missing": 0}]},
            {"verdict": "GREEN", "pits": []},
        ]}
        now = time.time()
        # 10h ago non-refunded approval -> HOLD
        gs_cd, _ = self._run_gate_case(pol, ps, {"approvals": [{"at": now - 10 * 3600, "name": "Recent"}]})
        self.assertFalse(gs_cd["last_open"])

        # 10h ago REFUNDED approval -> cooldown ignored -> OPEN
        gs_ref, _ = self._run_gate_case(pol, ps, {"approvals": [{"at": now - 10 * 3600, "name": "Retried", "refunded": True}]})
        self.assertTrue(gs_ref["last_open"])

        # 25h ago non-refunded approval -> cooldown elapsed -> OPEN
        gs_ok, _ = self._run_gate_case(pol, ps, {"approvals": [{"at": now - 25 * 3600, "name": "Older"}]})
        self.assertTrue(gs_ok["last_open"])

        # Consumed work order 6h ago (flat consumed_at) -> HOLD
        wo_recent = {"slug": "newshow", "name": "New Show", "consumed": True, "consumed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 6 * 3600))}
        gs_wo, _ = self._run_gate_case(pol, ps, {"approvals": []}, wo_dict=wo_recent)
        self.assertFalse(gs_wo["last_open"])

        # Consumed work order 6h ago (nested dict schema written by onboard.yml) -> HOLD
        wo_recent_nested = {"slug": "newshow", "name": "New Show", "consumed": {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 6 * 3600)), "onboarded": True}}
        gs_wo2, _ = self._run_gate_case(pol, ps, {"approvals": []}, wo_dict=wo_recent_nested)
        self.assertFalse(gs_wo2["last_open"])

    def test_real_account_alloc_enforces_wip_allowed_accounts(self):
        """Regression: real AL.assign_new_dynamic MUST NOT re-admit WIP-busy accounts from state/caps."""
        with tempfile.TemporaryDirectory() as td:
            old_cwd = os.getcwd()
            os.chdir(td)
            try:
                os.makedirs("policies", exist_ok=True)
                os.makedirs("state", exist_ok=True)
                os.makedirs("podcast", exist_ok=True)
                # fleet6591 is day0-backfilling mindscape (no pit file yet), main is at cap 1/1 -> MUST HOLD!
                pol_full_main = {
                    "allocation": {
                        "managed_accounts": ["main", "fleet6591"],
                        "default_new": "fleet6591",
                        "account_series_caps": {"main": 1, "fleet6591": 6},
                        "account_max_buckets": 45,
                        "series_anchor": {"On Being with Krista Tippett": "main", "Mindscape": "fleet6591"},
                    },
                    "pipeline": {
                        "backlog_wip_limit": 2, "account_wip_limit": 1, "onboard_cooldown_hours": 24,
                        "fleet_max_active_shows": 12, "monthly_pit_budget": 8, "gate_autonomy": "propose",
                        "steady_criteria": {"audit_green_days": 2},
                        "pits": [
                            {"family": "ob", "prefix": "On Being", "search": "On Being with Krista Tippett", "mode": "backlog"},
                            {"family": "mindscape", "prefix": "Mindscape", "search": "Mindscape", "mode": "backlog"},
                        ],
                    },
                }
                ps = {"runs": [
                    {"verdict": "GREEN", "pits": [
                        {"family": "ob", "mode": "backlog", "source": "engine", "status": "complete", "true_missing": 0},
                        {"family": "mindscape", "mode": "backlog", "source": "day0-pending", "true_missing": None},
                    ]},
                    {"verdict": "GREEN", "pits": []},
                ]}
                st_accts = {
                    "accounts": {"main": {"vip": True}, "fleet6591": {"vip": False}},
                    "channels": {},
                    "series_anchor": {"On Being with Krista Tippett": "main", "Mindscape": "fleet6591"},
                }
                Path("policies/policies.json").write_text(json.dumps(pol_full_main), encoding="utf-8")
                Path("state/patrol-state.json").write_text(json.dumps(ps), encoding="utf-8")
                Path("state/gate-state.json").write_text(json.dumps({"approvals": []}), encoding="utf-8")
                Path("state/channel_accounts.json").write_text(json.dumps(st_accts), encoding="utf-8")

                # Case A: main at cap (1/1) while fleet6591 backfilling -> MUST HOLD (not bypass to fleet6591!)
                with mock.patch.object(GATE, "POL", "policies/policies.json"), \
                     mock.patch.object(GATE, "PSTATE", "state/patrol-state.json"), \
                     mock.patch.object(GATE, "GSTATE", "state/gate-state.json"), \
                     mock.patch.object(GATE, "WORK_ORDER", "state/pit-work-order.json"), \
                     mock.patch.object(GATE, "eligible_top", return_value=[]), \
                     mock.patch.object(GATE, "ntfy"), \
                     mock.patch.dict(os.environ, {"GATE_NET_DEMO": "", "GEMINI_API_KEY": ""}):
                    GATE.main()
                gs_a = json.loads(Path("state/gate-state.json").read_text(encoding="utf-8"))
                self.assertFalse(gs_a["last_open"])

                # Case B: main has room (cap=6) while fleet6591 backfilling -> assign_new_dynamic MUST choose main!
                pol_room_main = json.loads(json.dumps(pol_full_main))
                pol_room_main["allocation"]["account_series_caps"]["main"] = 6
                chosen, _detail = GATE.AL.assign_new_dynamic(
                    "Brand New Show", {}, policies=pol_room_main, state=st_accts,
                    persist=False, check_env=False, repo_root=td, allowed_accounts=["main"],
                )
                self.assertEqual(chosen, "main")
            finally:
                os.chdir(old_cwd)

    def test_llm_budget_externalized_and_retries_not_charged_to_n(self):
        self.assertEqual(GATE._llm_budget_monthly({"pipeline": {"llm_budget_monthly": 250}}), 250)
        self.assertEqual(GATE._llm_budget_monthly({"llm_budget_monthly": 42}), 42)

        ym = time.strftime("%Y-%m")
        gs = {"llm_calls": {"ym": ym, "n": 0}, "_llm_budget_monthly": 10}
        seq = [(False, "http429:quota"), (False, "http503:overloaded"), (True, '{"shortlist": [111], "note": "ok"}')]
        with mock.patch.object(GATE, "_net_model_chain", return_value=["m1", "m2"]), \
             mock.patch.object(GATE, "_llm_call", side_effect=seq), \
             mock.patch.object(GATE.time, "sleep"):
            out = GATE._net_call("k", "m1", "p", "N1_screen", gs, demo=False)
        self.assertEqual(out["shortlist"], [111])
        self.assertEqual(gs["llm_calls"]["n"], 1)         # Only the HTTP 200 completed node charged
        self.assertEqual(gs["llm_calls"]["retries"], 2)   # 429 + 503 tracked separately in retries

        # At budget cap (n == 10), zero HTTP calls attempted
        gs_full = {"llm_calls": {"ym": ym, "n": 10}, "_llm_budget_monthly": 10}
        with mock.patch.object(GATE, "_net_model_chain", return_value=["m1"]), \
             mock.patch.object(GATE, "_llm_call", side_effect=AssertionError("must not call when exhausted")):
            out2 = GATE._net_call("k", "m1", "p", "N1_screen", gs_full, demo=False)
        self.assertIsNone(out2)
        self.assertIn("monthly_llm_budget_exhausted", gs_full.get("_net_exhausted_reason", ""))


class TestUploadSlotsV2AndWorkflows(unittest.TestCase):
    def test_slots_state_branch_per_account_paths_and_main_fast_lane(self):
        # 1) _get_state / _put_state hit slots/{acct}.json on slots-state branch
        seen = []

        def fake_req(method, url, token, payload=None, timeout=40):
            seen.append((method, url, payload))
            if method == "GET":
                body = {"v": 2, "acct": "fleet6591", "slots": [], "leases": [], "updated": 1}
                return _Resp(200, {"sha": "sha1", "content": base64.b64encode(json.dumps(body).encode()).decode()})
            return _Resp(200, {})

        with mock.patch.object(ES, "_req", side_effect=fake_req):
            st, sha = ES._get_state("tok", "fleet6591")
            ok, code = ES._put_state(st, sha, "tok", "fleet6591")
        self.assertTrue(ok)
        self.assertEqual(code, 200)
        self.assertIn("/contents/slots/fleet6591.json?ref=slots-state", seen[0][1])
        self.assertIn("/contents/slots/fleet6591.json", seen[1][1])
        self.assertEqual(seen[1][2]["branch"], "slots-state")

        # 2) main lease cap hard-locked to 4/5 even when requesting 5; fleet6591 gets 5/5
        self.assertEqual(ES.lease_cap_for("main"), 4)
        self.assertEqual(ES.lease_cap_for("fleet6591"), 5)

        store = {
            "main": {"v": 2, "acct": "main", "slots": [], "leases": []},
            "fleet6591": {"v": 2, "acct": "fleet6591", "slots": [], "leases": []},
        }

        def get_mem(tok, acct="main"):
            return json.loads(json.dumps(store[acct])), "sha-mem"

        def put_mem(st_in, sha_in, tok, acct="main"):
            store[acct] = json.loads(json.dumps(st_in))
            return True, 200

        with mock.patch.object(ES, "_get_state", side_effect=get_mem), \
             mock.patch.object(ES, "_put_state", side_effect=put_mem):
            le_main = ES.acquire_lease("ob", "tok", acct="main", slots_requested=5, ttl=1200)
            self.assertIsNotNone(le_main)
            self.assertEqual(le_main["slots"], 4)
            self.assertEqual(le_main["cap"], 4)

            le_f65 = ES.acquire_lease("trih", "tok", acct="fleet6591", slots_requested=5, ttl=1200)
            self.assertIsNotNone(le_f65)
            self.assertEqual(le_f65["slots"], 5)

            # Fast lane: while ob holds 4/5 lease on main, tff can STILL claim its 1 reserved slot immediately!
            tff_sid = ES.claim("tff", "ep1.mp3", "tok", wait_min=0, ttl=300, acct="main")
            self.assertIsNotNone(tff_sid)

            # A 2nd concurrent slot claim (htf) while 4 leased + 1 tff slot = 5/5 sees full and degrades after wait_min=0
            htf_sid = ES.claim("htf", "ep2.mp3", "tok", wait_min=0, ttl=300, acct="main")
            self.assertIsNone(htf_sid)

            # Renew & release lifecycle
            self.assertTrue(ES.renew_lease("ob", le_main["lease_id"], "tok", acct="main", ttl=1200))
            self.assertTrue(ES.release_lease("ob", le_main["lease_id"], "tok", acct="main"))
            self.assertEqual(store["main"]["leases"], [])
            self.assertTrue(ES.release("tff", tff_sid, "tok", acct="main"))
            self.assertEqual(store["main"]["slots"], [])

    def test_ob_update_lease_mode_helpers_and_ctrl_cap(self):
        old_bf = OB.BACKFILL
        old_leases = dict(OB._ACTIVE_LEASES)
        old_ctrls = dict(OB._SLOT_CTRLS)
        try:
            OB.BACKFILL = True
            OB._ACTIVE_LEASES.clear()
            OB._SLOT_CTRLS.clear()
            with mock.patch.dict(os.environ, {"GH_TOKEN": "tok", "SLOTS_MODE": "lease"}), \
                 mock.patch.object(ES, "acquire_lease", return_value={"lease_id": "L-ob-1", "slots": 4, "cap": 4}) as m_acq, \
                 mock.patch.object(ES, "renew_lease", return_value=True) as m_ren, \
                 mock.patch.object(ES, "release_lease", return_value=True) as m_rel:
                self.assertEqual(OB._effective_slots_mode(), "lease")
                rec = OB._ensure_shift_lease("main")
                self.assertEqual(rec["slots"], 4)
                m_acq.assert_called_once()
                ctrl = OB._get_slot_ctrl("main")
                self.assertEqual(ctrl.max_slots, 4)

                # Before 10m elapsed -> no renew HTTP call
                OB._maybe_renew_shift_lease("main")
                m_ren.assert_not_called()

                # Simulate >10m elapsed -> renew called once
                OB._ACTIVE_LEASES["main"]["last_renew"] = time.time() - 700
                OB._maybe_renew_shift_lease("main")
                m_ren.assert_called_once()

                # Simulate transient renew failure + transient reacquire failure -> must recover 60s later!
                OB._ACTIVE_LEASES["main"]["last_renew"] = time.time() - 700
                m_ren.return_value = False
                m_acq.return_value = None
                OB._maybe_renew_shift_lease("main")
                self.assertNotIn("main", OB._ACTIVE_LEASES)
                # After 60s backoff expires, next episode triggers re-acquire instead of running unleased forever
                OB._LEASE_RETRY_AFTER["main"] = time.time() - 1
                m_acq.return_value = {"lease_id": "L-ob-2", "slots": 4, "cap": 4}
                OB._maybe_renew_shift_lease("main")
                self.assertEqual(OB._ACTIVE_LEASES["main"]["lease_id"], "L-ob-2")

                OB._release_all_shift_leases()
                m_rel.assert_called_once_with("ob", "L-ob-2", "tok", acct="main", log=OB.log)
                self.assertEqual(OB._ACTIVE_LEASES, {})
        finally:
            OB.BACKFILL = old_bf
            OB._ACTIVE_LEASES.clear()
            OB._ACTIVE_LEASES.update(old_leases)
            OB._LEASE_RETRY_AFTER.clear()
            OB._SLOT_CTRLS.clear()
            OB._SLOT_CTRLS.update(old_ctrls)

    def test_policies_workflows_and_tombstone_contracts(self):
        pol = json.loads((ROOT / "policies/policies.json").read_text(encoding="utf-8"))
        pipe = pol["pipeline"]
        self.assertEqual(pipe["monthly_pit_budget"], 8)
        self.assertEqual(pipe["backlog_wip_limit"], 2)
        self.assertEqual(pipe["account_wip_limit"], 1)
        self.assertEqual(pipe["onboard_cooldown_hours"], 24)
        self.assertEqual(pipe["llm_budget_monthly"], 250)
        self.assertEqual(pipe["steady_criteria"]["audit_green_days"], 2)

        tomb = json.loads((ROOT / "state/upload_slots.json").read_text(encoding="utf-8"))
        self.assertTrue(tomb.get("deprecated"))
        self.assertEqual(tomb.get("migrated_to"), "slots-state:slots/{acct}.json")
        self.assertEqual(tomb.get("slots"), [])

        ob_wf_txt = (ROOT / ".github/workflows/ob-backfill.yml").read_text(encoding="utf-8")
        ob_wf = yaml.safe_load(ob_wf_txt)
        on_blk = ob_wf.get("on") or ob_wf.get(True)
        self.assertNotIn("schedule", on_blk)
        self.assertIn("workflow_dispatch", on_blk)
        self.assertNotIn("schedule:", ob_wf_txt)
        self.assertIn('SLOTS_MODE: "lease"', ob_wf_txt)

        gc_wf = yaml.safe_load((ROOT / ".github/workflows/slots-gc.yml").read_text(encoding="utf-8"))
        gc_on = gc_wf.get("on") or gc_wf.get(True)
        self.assertIn("schedule", gc_on)
        self.assertIn("workflow_dispatch", gc_on)
        self.assertEqual(gc_wf["concurrency"]["group"], "slots-gc")
        self.assertFalse(gc_wf["concurrency"]["cancel-in-progress"])

        for wf_name in ("patrol.yml", "discover.yml"):
            doc = yaml.safe_load((ROOT / ".github/workflows" / wf_name).read_text(encoding="utf-8"))
            keep_step = next(s for s in doc["jobs"]["run"]["steps"] if s.get("name") == "keep")
            self.assertIn("git fetch origin main", keep_step["run"])
            self.assertIn("git reset --hard origin/main", keep_step["run"])
            self.assertNotIn("git pull --rebase", keep_step["run"])


if __name__ == "__main__":
    unittest.main()
