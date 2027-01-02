#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests/test_milestone3_phase2.py — Unit tests for Milestone 3 (Phase 2A/2B/2C/2D)."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parent.parent
for _p in (ROOT / "podcast", ROOT / "jobs", ROOT / "lib"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import account_alloc as AL  # noqa: E402
import fleet_conductor as FC  # noqa: E402
import fleet_dedup as FD  # noqa: E402
import fleet_engine as FE  # noqa: E402
import gate as GATE  # noqa: E402
import media_core as MC  # noqa: E402
import ob_update as OB  # noqa: E402
import patrol as PT  # noqa: E402
import retire_podcast as RP  # noqa: E402


class TestPhase2APatrolDedupConductorDiscover(unittest.TestCase):
    def test_patrol_delta_guard_skips_unchanged_and_1_of_7_rolling_full_audit(self):
        # Deterministic 1/7 coverage: every cid hits exactly 1 of any 7 consecutive days
        for cid in ("cid-a", "cid-b", "cid-c", "838fcf33-1111-2222-3333-444444444444"):
            hits = [d for d in range(1, 8) if PT.is_rolling_full_audit_due(cid, d, modulo=7)]
            self.assertEqual(len(hits), 1, f"{cid} must be audited exactly once per 7 days")

        # Find a day_of_year where cid-steady is NOT due and cid-rolling IS due
        due_doy = next(d for d in range(1, 8) if PT.is_rolling_full_audit_due("cid-rolling", d, 7))
        skip_doy = next(d for d in range(1, 8) if not PT.is_rolling_full_audit_due("cid-steady", d, 7))
        # Ensure we test both cases cleanly
        fake_cli = mock.MagicMock()
        scan_calls = []

        def fake_scan(cli, cid, max_pages=None):
            scan_calls.append((cid, max_pages))
            return (100, [], set(), [{"mid": f"head-{cid}", "title": "ep"}])

        api_audit = {
            "by_cid": {
                "cid-steady": {
                    "cid": "cid-steady", "fetch_ok": True, "partial": False,
                    "audited_articles": 100, "latest_item_id": "head-steady",
                    "no_audio_mids": [], "missing_thumb_count": 0,
                },
                "cid-changed": {
                    "cid": "cid-changed", "fetch_ok": True, "partial": False,
                    "audited_articles": 101, "latest_item_id": "head-new",
                    "no_audio_mids": [], "missing_thumb_count": 0,
                },
                "cid-rolling": {
                    "cid": "cid-rolling", "fetch_ok": True, "partial": False,
                    "audited_articles": 80, "latest_item_id": "head-roll",
                    "no_audio_mids": [], "missing_thumb_count": 0,
                },
            }
        }
        fps = {
            "cid-steady": {"item_count": 100, "latest_item_id": "head-steady", "last_full_audit": "2026-12-20"},
            "cid-changed": {"item_count": 100, "latest_item_id": "head-old", "last_full_audit": "2026-12-20"},
            "cid-rolling": {"item_count": 80, "latest_item_id": "head-roll", "last_full_audit": "2026-12-20"},
        }
        # Test steady skip + changed 1-page spot check on skip_doy
        ships_1 = {
            "Show Steady": {"Id": "cid-steady", "Name": "Show Steady"},
            "Show Changed": {"Id": "cid-changed", "Name": "Show Changed"},
        }
        # Pick a day where cid-changed is also not rolling
        doy_no_roll = next(
            d for d in range(1, 50)
            if not PT.is_rolling_full_audit_due("cid-steady", d, 7)
            and not PT.is_rolling_full_audit_due("cid-changed", d, 7)
        )
        with mock.patch.object(PT, "_creds_for_acct", return_value=("u", "p", "")), \
             mock.patch.object(PT.MC, "MediaClient", return_value=fake_cli), \
             mock.patch.object(PT, "ships_and_groups", return_value=(ships_1, {})), \
             mock.patch.object(PT, "channel_scan", side_effect=fake_scan):
            sc, _gr, _cli = PT._scan_account(
                "main", {}, api_audit=api_audit, prev_ch={"Show Steady": {"count": 100}, "Show Changed": {"count": 100}},
                fingerprints=fps, day_of_year=doy_no_roll, today_iso="2026-12-27",
            )
        call_map = dict(scan_calls)
        self.assertNotIn("cid-steady", call_map, "Unchanged steady bucket must skip Web HTML scan")
        self.assertEqual(sc["Show Steady"][1], 100)
        self.assertEqual(call_map["cid-changed"], 1, "Changed clean bucket runs 1-page spot check")
        self.assertEqual(fps["cid-changed"]["item_count"], 101)
        self.assertEqual(fps["cid-changed"]["latest_item_id"], "head-new")

        # Test 1/7 rolling full audit on due_doy
        scan_calls.clear()
        ships_2 = {"Show Rolling": {"Id": "cid-rolling", "Name": "Show Rolling"}}
        with mock.patch.object(PT, "_creds_for_acct", return_value=("u", "p", "")), \
             mock.patch.object(PT.MC, "MediaClient", return_value=fake_cli), \
             mock.patch.object(PT, "ships_and_groups", return_value=(ships_2, {})), \
             mock.patch.object(PT, "channel_scan", side_effect=fake_scan):
            PT._scan_account(
                "main", {}, api_audit=api_audit, prev_ch={"Show Rolling": {"count": 80}},
                fingerprints=fps, day_of_year=due_doy, today_iso="2026-12-27",
            )
        self.assertEqual(dict(scan_calls)["cid-rolling"], PT.MAX_PAGES)
        self.assertEqual(fps["cid-rolling"]["last_full_audit"], "2026-12-27")
        _ = skip_doy

    def test_patrol_tz_offset_calibrates_from_general_article_times_for_cross_repo_shows(self):
        # Routines show has ZERO no_audio_mids, only normal article_times (+8h server tz skew);
        # cross-repo TFF show has a newly uploaded no_audio episode with +8h timestamp.
        true_utc_upload = 1798350000.0  # true UTC
        api_stamped_plus8 = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(true_utc_upload + 8 * 3600))
        api_audit = {
            "by_cid": {
                "cid-ob": {
                    "no_audio_mids": [],  # ZERO no_audio in routines!
                    "article_times": {"mid-ob-1": api_stamped_plus8},
                    "article_titles": {"mid-ob-1": "2026-12-27 Normal Routine Ep"},
                },
                "cid-tff": {
                    "no_audio_mids": [
                        {"mid": "mid-tff-new", "title": "TFF #901", "created_at": api_stamped_plus8}
                    ],
                },
            }
        }
        recent_uploads = {("cid-ob", "2026-12-27 normal routine ep"): true_utc_upload}
        offset = PT._infer_api_tz_offset_sec(api_audit, recent_uploads)
        self.assertEqual(offset, 8 * 3600.0)

        # Also test bare UUID mid matching
        offset_mid = PT._infer_api_tz_offset_sec(api_audit, {}, recent_by_mid={"mid-ob-1": true_utc_upload})
        self.assertEqual(offset_mid, 8 * 3600.0)

        # Now TFF new episode (10m after upload) passes transcode grace using calibrated +8h offset
        snap_ts = true_utc_upload + 600.0
        in_grace = PT._is_within_transcode_grace(
            {"mid": "mid-tff-new", "title": "TFF #901", "created_at": api_stamped_plus8},
            snapshot_ts=snap_ts,
            api_tz_offset_sec=offset,
        )
        self.assertTrue(in_grace)

    def test_fleet_dedup_app_json_delta_guard_and_1_of_14_rolling(self):
        for cid in ("cid-1", "cid-2", "cid-3"):
            hits = [d for d in range(1, 15) if FD.is_rolling_full_audit_due(cid, d, modulo=14)]
            self.assertEqual(len(hits), 1)

        with tempfile.TemporaryDirectory() as td:
            for sub in ("policies", "state", "trail", "podcast"):
                (Path(td) / sub).mkdir()
            (Path(td) / "policies/policies.json").write_text(json.dumps({
                "allocation": {"managed_accounts": ["main"]},
                "pipeline": {"pits": [{"family": "ob", "prefix": "On Being", "search": "On Being"}]},
            }), encoding="utf-8")
            (Path(td) / "state/channel_accounts.json").write_text(json.dumps({
                "channels": {
                    "cid-unchanged": {"acct": "main"},
                    "cid-fast": {"acct": "main"},
                    "cid-dup": {"acct": "main"},
                },
            }), encoding="utf-8")
            (Path(td) / "trail/ob_channels.json").write_text(json.dumps([
                {"cid": "cid-unchanged", "name": "On Being 001-100"},
                {"cid": "cid-fast", "name": "On Being 101-200"},
                {"cid": "cid-dup", "name": "On Being 201-300"},
            ]), encoding="utf-8")
            (Path(td) / "state/fleet-dedup-state.json").write_text(json.dumps({
                "channels": {
                    "cid-unchanged": {"last_dedup_head_id": "m-u1", "last_dedup_count": 2},
                }
            }), encoding="utf-8")

            doy_no_roll = next(
                d for d in range(1, 100)
                if not FD.is_rolling_full_audit_due("cid-unchanged", d, 14)
                and not FD.is_rolling_full_audit_due("cid-fast", d, 14)
                and not FD.is_rolling_full_audit_due("cid-dup", d, 14)
            )
            api_audit = {
                "by_cid": {
                    "cid-unchanged": {
                        "fetch_ok": True, "partial": False, "audited_articles": 2, "latest_item_id": "m-u1",
                        "articles": [{"mid": "m-u1", "title": "Ep 1"}, {"mid": "m-u2", "title": "Ep 2"}],
                    },
                    "cid-fast": {
                        "fetch_ok": True, "partial": False, "audited_articles": 2, "latest_item_id": "m-f1",
                        "articles": [{"mid": "m-f1", "title": "Ep A"}, {"mid": "m-f2", "title": "Ep B"}],
                    },
                    "cid-dup": {
                        "fetch_ok": True, "partial": False, "audited_articles": 2, "latest_item_id": "m-d1",
                        "articles": [{"mid": "m-d1", "title": "Same Ep"}, {"mid": "m-d2", "title": "Same Ep"}],
                    },
                }
            }
            web_scanned = []

            class _FakeCli:
                def list_channel_media(self, cid, sortbys=(0,), max_pages=50):
                    web_scanned.append(cid)
                    return [
                        {"mid": "m-d1", "title": "Same Ep", "processing": False, "bare": False},
                        {"mid": "m-d2", "title": "Same Ep", "processing": False, "bare": False},
                    ]

                def delete_private_media(self, mid):
                    return True

            class _FakePool:
                def client_for(self, acct):
                    return _FakeCli()

                def close_all(self):
                    pass

            rep = FD.run_fleet_dedup(
                dry_run=False, force=False, repo_root=td, pool=_FakePool(),
                send_ntfy=False, api_audit=api_audit, day_of_year=doy_no_roll, today_iso="2026-12-27",
            )
            self.assertEqual(rep["channels_skipped_delta"], 1)
            self.assertEqual(rep["channels_app_json_fast"], 1)
            self.assertEqual(web_scanned, ["cid-dup"], "Only duplicate bucket should hit Web HTML")
            self.assertEqual(rep["deleted"], 1)

    def test_fleet_conductor_skips_api_for_complete_paused_and_fleet_v2(self):
        self.assertFalse(FC.should_query_workflow_api("done_show", is_paused=False, true_missing=0, engine="legacy"))
        self.assertFalse(FC.should_query_workflow_api("paused_show", is_paused=True, true_missing=50, engine="legacy"))
        self.assertFalse(FC.should_query_workflow_api("v2_show", is_paused=False, true_missing=50, engine="fleet_v2"))
        self.assertTrue(FC.should_query_workflow_api("active_show", is_paused=False, true_missing=12, engine="legacy"))
        self.assertTrue(FC.should_query_workflow_api("day0_show", is_paused=False, true_missing=None, engine="legacy"))

    def test_discover_prunes_old_discovery_snapshots_over_8_weeks(self):
        with tempfile.TemporaryDirectory() as td:
            for fn in (
                "discovery-2026-W52.json",
                "discovery-2026-W46.json",  # ~6w old -> keep
                "discovery-2026-W40.json",  # ~12w old -> prune
                "discovery-2026-W30.json",  # ~22w old -> prune
                "candidates.json",          # non-discovery -> keep
            ):
                (Path(td) / fn).write_text("{}", encoding="utf-8")
            js = (
                "const D = require('./jobs/discover.cjs'); "
                f"const rem = D.pruneOldDiscoverySnapshots({json.dumps(td)}, 8, new Date('2026-12-27T00:00:00Z')); "
                "console.log(JSON.stringify(rem.sort()));"
            )
            out = subprocess.check_output(["node", "-e", js], cwd=str(ROOT), text=True)
            removed = json.loads(out.strip())
            self.assertEqual(removed, ["discovery-2026-W30.json", "discovery-2026-W40.json"])
            self.assertTrue((Path(td) / "discovery-2026-W52.json").exists())
            self.assertTrue((Path(td) / "discovery-2026-W46.json").exists())
            self.assertTrue((Path(td) / "candidates.json").exists())


class TestPhase2BCentralizedFleetEngine(unittest.TestCase):
    def test_declarative_configs_and_workflows_contracts(self):
        for slug in ("ob", "hardcore_lit", "the_rest_is_history", "mindscape"):
            cfg = FE.load_show_config("en", slug, repo_root=str(ROOT))
            expected_engine = "fleet_v2" if slug == "mindscape" else "legacy"
            self.assertEqual(cfg["engine"], expected_engine)
            self.assertEqual(cfg["slug"], slug)
            self.assertTrue(cfg["rss"].startswith("http"))
            # Verify 4-line fleet_v2 exit-0 guard on both legacy workflows
            for kind in ("daily", "backfill"):
                wf_p = ROOT / ".github" / "workflows" / f"{slug}-{kind}.yml"
                txt = wf_p.read_text(encoding="utf-8")
                self.assertIn(f"shows/en/{slug}/config.json", txt)
                self.assertIn("fleet_v2", txt)
                yaml.safe_load(txt)

        # Verify fleet-daily.yml and fleet-backfill.yml structure & atomic commit-state
        for wf_name in ("fleet-daily.yml", "fleet-backfill.yml"):
            txt = (ROOT / ".github" / "workflows" / wf_name).read_text(encoding="utf-8")
            doc = yaml.safe_load(txt)
            self.assertNotIn("--no-rebase -X ours", txt)
            self.assertNotIn("trail push deferred", txt)
            cs = doc["jobs"]["commit-state"]
            self.assertEqual(cs["concurrency"]["group"], "main-state-writer")
            self.assertFalse(cs["concurrency"]["cancel-in-progress"])
            self.assertIn("always()", str(cs.get("if", "")))

    def test_plan_daily_shards_and_backfill_per_account(self):
        with tempfile.TemporaryDirectory() as td:
            for lang, slug, eng, acct, miss in [
                ("en", "legacy_a", "legacy", "main", 0),
                ("en", "v2_one", "fleet_v2", "fleet6591", 50),
                ("en", "v2_two", "fleet_v2", "fleet6591", 120),
                ("en", "v2_three", "fleet_v2", "main", 30),
                ("en", "v2_done", "fleet_v2", "main", 0),
                ("en", "v2_paused", "fleet_v2", "main", 99),
            ]:
                p = Path(td) / "shows" / lang / slug / "config.json"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps({
                    "v": 1, "lang": lang, "slug": slug, "name": slug.title(),
                    "rss": f"https://example.com/{slug}.xml",
                    "assigned_acct": acct, "engine": eng,
                    "paused": (slug == "v2_paused"),
                }), encoding="utf-8")
                (Path(td) / "trail").mkdir(exist_ok=True)
                (Path(td) / "trail" / f"{slug}-pit.json").write_text(json.dumps({
                    "true_missing": miss, "status": "complete" if miss == 0 else "in_progress"
                }), encoding="utf-8")

            # Normal daily plan: fleet_v2 non-paused only (4 shows)
            p_norm = FE.plan_daily_shards(repo_root=td, max_shards=6, dry_run=False)
            self.assertTrue(p_norm["has_work"])
            self.assertEqual(p_norm["show_count"], 4)
            self.assertLessEqual(len(p_norm["shards"]), 6)

            # Dry-run daily plan: includes legacy_a too (5 shows)
            p_dry = FE.plan_daily_shards(repo_root=td, max_shards=2, dry_run=True)
            self.assertEqual(p_dry["show_count"], 5)
            self.assertEqual(len(p_dry["shards"]), 2)

            # Backfill plan: <= 1 job per account, picking highest backlog per account
            p_bf = FE.plan_backfill_jobs(repo_root=td)
            self.assertTrue(p_bf["has_work"])
            by_acct = {j["acct"]: j for j in p_bf["jobs"]}
            self.assertEqual(set(by_acct.keys()), {"main", "fleet6591"})
            self.assertEqual(by_acct["fleet6591"]["slug"], "v2_two")  # 120 > 50
            self.assertEqual(by_acct["main"]["slug"], "v2_three")     # 30 > 0, paused skipped

    def test_fleet_engine_isolation_and_lossless_artifact_merge(self):
        with tempfile.TemporaryDirectory() as td:
            for slug in ("good_show", "bad_show"):
                p = Path(td) / "shows" / "en" / slug / "config.json"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps({
                    "v": 1, "lang": "en", "slug": slug, "name": slug,
                    "rss": f"https://example.com/{slug}.xml",
                    "assigned_acct": "fleet6591", "engine": "fleet_v2",
                }), encoding="utf-8")
            (Path(td) / "trail").mkdir(exist_ok=True)
            (Path(td) / "trail/done_good_show.json").write_text(json.dumps({"g0": {"title": "old"}}), encoding="utf-8")

            def fake_main():
                if OB.SHOW_FAMILY_OVERRIDE == "bad_show":
                    raise RuntimeError("upstream RSS 503")
                # good_show writes a new guid to its ledger
                cur = json.loads(Path(OB.LEDGER).read_text(encoding="utf-8"))
                cur["g1"] = {"title": "new ep"}
                Path(OB.LEDGER).write_text(json.dumps(cur), encoding="utf-8")

            out_dir = os.path.join(td, "art_out")
            with mock.patch.object(OB, "main", side_effect=fake_main):
                results = FE.run_shard(
                    [{"lang": "en", "slug": "bad_show"}, {"lang": "en", "slug": "good_show"}],
                    mode="daily", delta_only=True, dry_run=False, out_dir=out_dir, repo_root=td,
                )
            self.assertEqual(len(results), 2)
            by_s = {r["slug"]: r for r in results}
            self.assertEqual(by_s["bad_show"]["status"], "error")
            self.assertEqual(by_s["good_show"]["status"], "ok")
            self.assertIn("trail/done_good_show.json", by_s["good_show"]["changed_files"])
            self.assertTrue(OB.DELTA_ONLY)
            self.assertTrue(OB.DISABLE_GIT_PROGRESS)

            # Simulate concurrent commit adding g_remote before atomic merge -> union preserves BOTH g0, g_remote, g1!
            (Path(td) / "trail/done_good_show.json").write_text(
                json.dumps({"g0": {"title": "old"}, "g_remote": {"title": "concurrent"}}),
                encoding="utf-8",
            )
            mres = FE.merge_shard_artifacts(out_dir, repo_root=td, dry_run=False, update_health=True)
            merged_done = json.loads((Path(td) / "trail/done_good_show.json").read_text(encoding="utf-8"))
            self.assertEqual(set(merged_done.keys()), {"g0", "g_remote", "g1"})
            health = json.loads((Path(td) / "state/fleet-health.json").read_text(encoding="utf-8"))
            self.assertTrue(health["commit_state_ok"])
            self.assertEqual(health["shows"]["bad_show"]["consec_daily_failures"], 1)
            self.assertEqual(health["shows"]["good_show"]["consec_daily_failures"], 0)
            self.assertEqual(mres["ok_count"], 1)
            self.assertEqual(mres["error_count"], 1)

    def test_retire_and_patrol_active_scope_support_fleet_v2(self):
        with tempfile.TemporaryDirectory() as td:
            for sub in ("policies", "state", "podcast", "state/ships", "shows/en/v2_demo"):
                (Path(td) / sub).mkdir(parents=True, exist_ok=True)
            pol = {
                "pipeline": {"pits": [
                    {"family": "v2_demo", "prefix": "V2 Demo", "search": "V2 Demo Show", "mode": "backlog"},
                    {"family": "ob", "prefix": "On Being", "search": "On Being with Krista Tippett", "mode": "backlog"},
                ]}
            }
            (Path(td) / "policies/policies.json").write_text(json.dumps(pol), encoding="utf-8")
            (Path(td) / "shows/en/v2_demo/config.json").write_text(json.dumps({
                "v": 1, "lang": "en", "slug": "v2_demo", "name": "V2 Demo Show",
                "rss": "https://example.com/v2.xml", "engine": "fleet_v2", "paused": False,
            }), encoding="utf-8")

            sc = PT.active_scope(pol, repo_root=td)
            wf_names = [w for w, _ in sc["fleet"]["routines"]]
            self.assertIn("fleet-daily", wf_names)
            self.assertNotIn("v2_demo-daily", wf_names)
            self.assertIn("ob-daily", wf_names)

            RP.retire_podcast("v2_demo", "test veto", repo_root=td, send_ntfy=False)
            cfg_after = json.loads((Path(td) / "shows/en/v2_demo/config.json").read_text(encoding="utf-8"))
            self.assertTrue(cfg_after["paused"])


class TestPhase2CTieredHealthGate(unittest.TestCase):
    def test_tier0_infra_hard_hold_signals(self):
        now = time.time()
        ok_runs = [{"at": time.strftime("%F %T", time.gmtime(now - 300)), "verdict": "GREEN",
                    "accounts_scanned": ["main"], "auth_failed": False, "timed_out": False,
                    "slots": {"stuck_leases": 0}}]
        self.assertTrue(GATE.evaluate_tier0_infra(ok_runs, fleet_health={"commit_state_ok": True}, now_ts=now)["ok"])

        # Stale patrol > 24h
        stale = [{"at": time.strftime("%F %T", time.gmtime(now - 26 * 3600)), "verdict": "GREEN"}]
        self.assertFalse(GATE.evaluate_tier0_infra(stale, now_ts=now)["ok"])
        # Timed out
        self.assertFalse(GATE.evaluate_tier0_infra([{"verdict": "GREEN", "timed_out": True}], now_ts=now)["ok"])
        # commit-state failed
        self.assertFalse(GATE.evaluate_tier0_infra(ok_runs, fleet_health={"commit_state_ok": False}, now_ts=now)["ok"])
        # Auth failed
        self.assertFalse(GATE.evaluate_tier0_infra([{"verdict": "GREEN", "auth_failed": True}], now_ts=now)["ok"])
        # Stuck leases > 0
        self.assertFalse(GATE.evaluate_tier0_infra([{"verdict": "GREEN", "slots": {"stuck_leases": 1}}], now_ts=now)["ok"])

    def test_tier1_slo_7d_and_auto_quarantine(self):
        now = time.time()
        today = time.strftime("%Y-%m-%d", time.gmtime(now))
        # 25 steady shows; 1 fails 3 consecutive daily runs -> quarantined (1/25 = 4% <= 5%), others 100% green -> Tier 1 PASS!
        steady = [{"family": f"show_{i}", "steady": True, "backfilling": False, "detail": "ok"} for i in range(25)]
        fh = {"shows": {
            f"show_{i}": {"consec_daily_failures": 0, "daily_history": {today: "green"}}
            for i in range(25)
        }}
        fh["shows"]["show_0"] = {"consec_daily_failures": 3, "last_error": "RSS 500", "daily_history": {today: "fail"}}
        gs = {}
        with mock.patch.object(GATE, "ntfy") as m_ntfy:
            t1 = GATE.evaluate_tier1_slo([{"verdict": "GREEN"}], steady, gs, fleet_health=fh, now_ts=now, send_ntfy=True)
            self.assertTrue(t1["ok"], t1)
            self.assertEqual(t1["quarantined"], ["show_0"])
            self.assertEqual(t1["slo_7d"], 1.0)
            self.assertEqual(m_ntfy.call_count, 1)
            # Second run must NOT re-spam ntfy
            GATE.evaluate_tier1_slo([{"verdict": "GREEN"}], steady, gs, fleet_health=fh, now_ts=now, send_ntfy=True)
            self.assertEqual(m_ntfy.call_count, 1)

        # Quarantine ratio > 5% (1 of 10 = 10%) -> HOLD
        steady_10 = steady[:10]
        t1_hi = GATE.evaluate_tier1_slo([{"verdict": "GREEN"}], steady_10, dict(gs), fleet_health=fh, now_ts=now, send_ntfy=False)
        self.assertFalse(t1_hi["ok"])
        self.assertTrue(any("quarantine_rate" in r for r in t1_hi["reasons"]))

        # SLO_7d < 0.97 among non-quarantined -> HOLD
        fh_low = {"shows": {
            "show_1": {"consec_daily_failures": 1, "daily_history": {today: "fail"}},
            "show_2": {"consec_daily_failures": 0, "daily_history": {today: "green"}},
        }}
        t1_low = GATE.evaluate_tier1_slo([{"verdict": "GREEN"}], steady[:3], {}, fleet_health=fh_low, now_ts=now, send_ntfy=False)
        self.assertFalse(t1_low["ok"])
        self.assertLess(t1_low["slo_7d"], 0.97)

    def test_tier2_per_account_pacing_unlimited_shows_and_milestones(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as td:
            for sub in ("policies", "state", "config", "trail"):
                (Path(td) / sub).mkdir()
            (Path(td) / "config/accounts.json").write_text((ROOT / "config/accounts.json").read_text(encoding="utf-8"), encoding="utf-8")
            pol = {
                "allocation": {
                    "managed_accounts": ["main", "fleet6591"],
                    "account_series_caps": {"main": None, "fleet6591": None},
                    "account_max_buckets": 80,
                },
                "pipeline": {
                    "fleet_max_active_shows": None,
                    "health_tiers": {"onboards_max_per_7d_per_account": 2, "milestone_active_shows": 60, "milestone_bucket_ratio": 0.75},
                    "pits": [],
                },
            }
            # fleet6591 already had 2 onboards in last 7d -> blocked; main has 0 -> eligible!
            gs = {
                "approvals": [
                    {"at": now - 2 * 86400, "assigned_acct": "fleet6591", "name": "S1"},
                    {"at": now - 4 * 86400, "assigned_acct": "fleet6591", "name": "S2"},
                ]
            }
            t2 = GATE.evaluate_tier2_accounts(pol, {"main": 0, "fleet6591": 0}, gs, repo_root=td, now_ts=now)
            self.assertEqual(t2["eligible_accounts"], ["main"])
            self.assertIn("onboards_7d", t2["rejected"]["fleet6591"])

            # Milestones fire once at >=60 shows and >=75% bucket capacity
            with mock.patch.object(GATE, "ntfy") as m_ntfy:
                fired1 = GATE._check_milestones(60, {"main": {"used": 60, "max": 80, "ratio": 0.75}}, gs, pol["pipeline"])
                self.assertEqual(len(fired1), 2)
                self.assertEqual(m_ntfy.call_count, 2)
                fired2 = GATE._check_milestones(61, {"main": {"used": 61, "max": 80, "ratio": 0.76}}, gs, pol["pipeline"])
                self.assertEqual(len(fired2), 0)
                self.assertEqual(m_ntfy.call_count, 2)


class TestPhase2DMultiAccountAndTieredRouting(unittest.TestCase):
    def test_accounts_json_and_policies_contracts(self):
        cfg = json.loads((ROOT / "config/accounts.json").read_text(encoding="utf-8"))
        m = cfg["accounts"]["main"]
        f = cfg["accounts"]["fleet6591"]
        self.assertEqual(m["routing_role"], "flagship")
        self.assertEqual(m["vip_by_lang"], {"en": True, "es": True})
        self.assertEqual(m["upload_enabled_by_lang"], {"en": True, "es": False})
        self.assertEqual(m["max_buckets_by_lang"], {"en": 80, "es": 80})
        self.assertEqual(m["max_backfill_slots"], 4)
        self.assertEqual(m["slot_pool_scope"], "account")

        self.assertEqual(f["routing_role"], "bulk")
        self.assertEqual(f["vip_by_lang"], {"en": False, "es": False})
        self.assertEqual(f["upload_enabled_by_lang"], {"en": True, "es": True})
        self.assertEqual(f["max_buckets_by_lang"], {"en": 80, "es": 80})
        self.assertEqual(f["max_backfill_slots"], 5)
        self.assertEqual(f["slot_pool_scope"], "account")

        pol = json.loads((ROOT / "policies/policies.json").read_text(encoding="utf-8"))
        self.assertEqual(pol["allocation"]["account_max_buckets"], 80)
        self.assertIsNone(pol["pipeline"]["fleet_max_active_shows"])

    def test_media_core_fleet_accts_json_and_legacy_fallback_and_3repo_sha(self):
        # Single-secret FLEET_ACCTS_JSON loader
        env_json = {
            "FLEET_ACCTS_JSON": json.dumps({
                "main": {"user": "u_main", "pass": "p_main", "cookie": "ck_main"},
                "fleet7777": {"user": "u_7777", "password": "p_7777"},
            })
        }
        self.assertEqual(MC.resolve_account_creds("main", env=env_json), ("u_main", "p_main", "ck_main"))
        self.assertEqual(MC.resolve_account_creds("fleet7777", env=env_json), ("u_7777", "p_7777", ""))
        self.assertTrue(AL.has_account_creds("fleet7777", env=env_json))

        # Individual env var takes precedence (100% legacy fallback preserved)
        env_mix = dict(env_json, SVC_USER="legacy_u", SVC_PASS="legacy_p", FLEET_ACCTS_JSON="{bad-json")
        self.assertEqual(MC.resolve_account_creds("main", env=env_mix), ("legacy_u", "legacy_p", ""))

        # Verify 3-repo byte-identical media_core.py if sibling repos exist in workspace
        tff_mc = ROOT.parent / "tf-engine" / "media_core.py"
        htf_mc = ROOT.parent / "htf-engine" / "media_core.py"
        if tff_mc.exists() and htf_mc.exists():
            h_main = hashlib.sha256((ROOT / "podcast/media_core.py").read_bytes()).hexdigest()
            self.assertEqual(h_main, hashlib.sha256(tff_mc.read_bytes()).hexdigest())
            self.assertEqual(h_main, hashlib.sha256(htf_mc.read_bytes()).hexdigest())

    def test_n4_routing_tier_and_account_alloc_routing_and_bucket_capacity(self):
        # Bucket capacity recommendations & <= 400 est articles/bucket invariant
        self.assertEqual(AL.recommend_bucket_capacity(20), 200)
        self.assertEqual(AL.recommend_bucket_capacity(35), 150)
        self.assertEqual(AL.recommend_bucket_capacity(55), 100)
        self.assertEqual(AL.recommend_bucket_capacity(None), 100)

        # Tiered routing via config/accounts.json
        with tempfile.TemporaryDirectory() as td:
            for sub in ("policies", "state", "config", "trail"):
                (Path(td) / sub).mkdir()
            (Path(td) / "config/accounts.json").write_text((ROOT / "config/accounts.json").read_text(encoding="utf-8"), encoding="utf-8")
            pol = {
                "allocation": {
                    "managed_accounts": ["main", "fleet6591"],
                    "account_series_caps": {"main": None, "fleet6591": None},
                    "account_max_buckets": 80,
                    "main_admits_new": True,
                },
                "pipeline": {"pits": []},
            }
            st = {"accounts": {"main": {"vip": True}, "fleet6591": {"vip": False}}, "channels": {}, "series_anchor": {}}
            # Flagship -> main even if main already has more shows than fleet6591
            st_heavy_main = {
                "accounts": {"main": {"vip": True}, "fleet6591": {"vip": False}},
                "channels": {},
                "series_anchor": {"Existing Main 1": "main", "Existing Main 2": "main"},
            }
            a_flag, det_f = AL.assign_new_dynamic(
                "Prestige Flagship Show", {"routing_tier": "flagship"}, policies=pol, state=st_heavy_main, repo_root=td
            )
            self.assertEqual(a_flag, "main", det_f)

            # Bulk -> fleet6591
            a_bulk, det_b = AL.assign_new_dynamic(
                "Catalog Bulk Show", {"routing_tier": "bulk"}, policies=pol, state=st, repo_root=td
            )
            self.assertEqual(a_bulk, "fleet6591", det_b)

            # Smooth fallback: flagship when main disallowed -> falls back to fleet6591
            a_fb, _ = AL.assign_new_dynamic(
                "Fallback Flagship", {"routing_tier": "flagship"}, policies=pol, state=st, repo_root=td,
                allowed_accounts=["fleet6591"],
            )
            self.assertEqual(a_fb, "fleet6591")

            # ES language respects upload_enabled_by_lang: main has es=false -> routes to fleet6591!
            a_es, det_es = AL.assign_new_dynamic(
                "Spanish Bulk Show", {"routing_tier": "bulk", "lang": "es"}, policies=pol, state=st, repo_root=td,
            )
            self.assertEqual(a_es, "fleet6591", det_es)
            self.assertIn("upload_disabled_for_lang(es)", det_es["rejected"].get("main", ""))

        # N4 node_taste schema & parsing
        survivors = [{
            "itunes_id": 999, "name": "Flagship Science", "artist": "Host",
            "entry_track": "s_tier_upgrade", "inferred_subcat": "3-1",
            "inferred_subcat_name": "Physics", "is_s_tier_archetype": True,
            "score": 88, "perennial": 14, "fleet_diversity_score": 9,
        }]
        captured_prompt = []

        def fake_net_call(key, model, prompt, tag, gs, demo=False):
            captured_prompt.append(prompt)
            return {
                "final_pick": 999, "selected_track": "s_tier_upgrade", "target_subcat": "3-1",
                "why_not_top_numeric": "S-tier flagship", "cooldown_override_reason": "",
                "five_year_case": "Evergreen", "taste_note": "Strong",
                "short_name": "Flagship Science", "slug": "flagship_science",
                "ch_desc": "深度科學對談節目，探討物理與哲學核心命題。",
                "routing_tier": "flagship", "routing_rationale": "S級核心原型，需主帳VIP精準AI字幕",
            }

        with mock.patch.object(GATE, "_net_call", side_effect=fake_net_call):
            t4 = GATE.node_taste("k", "m", survivors, {999: {"taste_score_100": 95}}, {})
        self.assertIn("routing_tier", captured_prompt[0])
        self.assertIn("routing_rationale", captured_prompt[0])
        self.assertEqual(t4["routing_tier"], "flagship")
        self.assertIn("VIP", t4["routing_rationale"])


class TestPhase2ReviewRegressions(unittest.TestCase):
    """Regression tests for critical multi-show, Tier 0/1, and fleet_upgrade bugs."""

    def test_non_ob_show_never_inherits_OB_CID_and_uses_show_family_and_lang(self):
        import fleet_engine as FE
        import ob_update as OB

        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "trail").mkdir()
            (p / "trail/demo_es_channel.json").write_text(
                json.dumps({"cid": "demo-es-real-cid", "name": "Demo ES"}), encoding="utf-8"
            )
            cfg = {
                "slug": "demo_es",
                "lang": "es",
                "name": "Demo Spanish Show",
                "short": "Demo ES",
                "rss": "https://example.invalid/es.xml",
                "engine": "fleet_v2",
            }
            orig_attrs = {
                k: getattr(OB, k)
                for k in (
                    "SHOW_FAMILY_OVERRIDE", "SHOW_LANG", "CID_ENV_KEY", "CHFILE",
                    "CH_NAME", "SERIES_NAME", "_REPAIR",
                )
            }
            try:
                FE.configure_ob_engine(OB, cfg, mode="daily", delta_only=True, repo_root=td)
                self.assertEqual(OB._eff_family(), "demo_es")
                self.assertEqual(OB._eff_label(), "Demo ES")
                self.assertTrue(OB._REPAIR.endswith("demo_es_repair.json"))
                # OB_CID present in env MUST NOT hijack non-ob show's channel_id()
                with mock.patch.dict(os.environ, {"OB_CID": "on-being-main-cid"}, clear=False):
                    os.environ.pop("DEMO_ES_CID", None)
                    self.assertEqual(OB.channel_id(), "demo-es-real-cid")
                # _acct_is_vip must forward SHOW_LANG="es" to AL.is_vip
                seen_lang = []
                def fake_is_vip(acct, st=None, lang="en", repo_root=None):
                    seen_lang.append((acct, lang))
                    return lang == "es" and acct == "main"
                with mock.patch.object(OB.AL, "is_vip", side_effect=fake_is_vip):
                    self.assertTrue(OB._acct_is_vip("main"))
                self.assertEqual(seen_lang, [("main", "es")])
            finally:
                for k, v in orig_attrs.items():
                    setattr(OB, k, v)

    def test_multi_show_shard_restores_env_and_clears_session_between_shows(self):
        import fleet_engine as FE
        import ob_update as OB

        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "shows/en/ship_a").mkdir(parents=True)
            (p / "shows/en/ship_b").mkdir(parents=True)
            (p / "trail").mkdir()
            (p / "shows/en/ship_a/config.json").write_text(json.dumps({
                "slug": "ship_a", "lang": "en", "name": "Ship A", "short": "Ship A",
                "rss": "https://example.invalid/a.xml", "engine": "fleet_v2",
            }), encoding="utf-8")
            (p / "shows/en/ship_b/config.json").write_text(json.dumps({
                "slug": "ship_b", "lang": "en", "name": "Ship B", "short": "Ship B",
                "rss": "https://example.invalid/b.xml", "engine": "fleet_v2",
            }), encoding="utf-8")

            observed = {}
            def fake_main():
                slug = OB.SHOW_FAMILY_OVERRIDE
                observed[slug] = {
                    "SVC_USER": os.environ.get("SVC_USER"),
                    "PODCAST_COOKIE": os.environ.get("PODCAST_COOKIE"),
                    "sess_acct": OB._SESS_ACCT[0],
                    "cookie_hdr": OB.SES.headers.get("Cookie"),
                }
                if slug == "ship_a":
                    # Simulate ensure_acct("fleet6591") mutating process env and session cookie
                    os.environ["SVC_USER"] = "fleet6591_user"
                    os.environ["SVC_PASS"] = "fleet6591_pass"
                    os.environ.pop("PODCAST_COOKIE", None)
                    OB.SES.headers["Cookie"] = "EudicWebSession=fleet6591_cookie"
                    OB._SESS_ACCT[0] = "fleet6591"

            base_env = {
                "SVC_USER": "main_user",
                "SVC_PASS": "main_pass",
                "PODCAST_COOKIE": "EudicWebSession=main_cookie",
            }
            with mock.patch.dict(os.environ, base_env, clear=False), \
                 mock.patch.object(OB, "main", side_effect=fake_main):
                res = FE.run_shard(
                    [{"lang": "en", "slug": "ship_a"}, {"lang": "en", "slug": "ship_b"}],
                    mode="daily", delta_only=True, dry_run=False, repo_root=td,
                )
            self.assertEqual([r["status"] for r in res], ["ok", "ok"])
            self.assertEqual(observed["ship_b"]["SVC_USER"], "main_user")
            self.assertEqual(observed["ship_b"]["PODCAST_COOKIE"], "EudicWebSession=main_cookie")
            self.assertEqual(observed["ship_b"]["sess_acct"], "")
            self.assertIsNone(observed["ship_b"]["cookie_hdr"])

    def test_fleet_upgrade_skips_fleet_v2_shows(self):
        import fleet_upgrade as FU

        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "podcast").mkdir()
            (p / "shows/en/new_v2").mkdir(parents=True)
            (p / "policies").mkdir()
            (p / "policies/policies.json").write_text(json.dumps({"pipeline": {"pits": []}}), encoding="utf-8")
            (p / "podcast/new_v2_onboard.json").write_text(json.dumps({
                "v": 2, "slug": "new_v2", "name": "New V2", "short": "New V2",
                "rss": "https://example.invalid/v2.xml", "engine": "fleet_v2", "paused": False,
            }), encoding="utf-8")
            (p / "shows/en/new_v2/config.json").write_text(json.dumps({
                "v": 1, "slug": "new_v2", "lang": "en", "engine": "fleet_v2",
            }), encoding="utf-8")
            with mock.patch.object(FU, "REPO", td), \
                 mock.patch.object(FU, "render", side_effect=AssertionError("must not render fleet_v2")), \
                 mock.patch.object(sys, "argv", ["fleet_upgrade.py", "--apply"]):
                rc = FU.main()
            self.assertEqual(rc, 0)
            self.assertFalse((p / "podcast/new_v2_update.py").exists())

    def test_patrol_stuck_leases_uses_at_field_and_tracks_secondary_auth_failure(self):
        import patrol as PT

        now = time.time()
        # 1) Local & slots-state lease with eudic_slots.py's actual "at" field (>6h ago)
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "upload_slots.json").write_text(json.dumps({
                "slots": [],
                "leases": [{
                    "lease_id": "L-mindscape-1", "owner": "mindscape", "acct": "fleet6591",
                    "at": int(now - 7 * 3600), "exp": int(now + 1200),
                }],
            }), encoding="utf-8")
            with mock.patch.dict(os.environ, {"GH_TOKEN": ""}, clear=False):
                sl = PT.slots_summary(td, pol={"allocation": {"managed_accounts": ["main", "fleet6591"]}})
            self.assertEqual(sl["leases"], 1)
            self.assertEqual(sl["stuck_leases"], 1)

        # 2) slots-state remote branch with eudic_slots.py "at" field
        import eudic_slots as ES
        def fake_get_state(tok, acct):
            if acct == "fleet6591":
                return ({
                    "slots": [],
                    "leases": [{"lease_id": "L-1", "owner": "mindscape", "at": int(now - 8 * 3600), "exp": int(now + 900)}],
                }, "sha1")
            return ({"slots": [], "leases": []}, "sha0")
        with mock.patch.object(ES, "_get_state", side_effect=fake_get_state):
            sl2 = PT.slots_summary(
                tempfile.gettempdir(),
                pol={"allocation": {"managed_accounts": ["main", "fleet6591"]}},
                token="fake-tok",
            )
        self.assertEqual(sl2["stuck_leases"], 1)

        # 3) patrol.main() sets auth_failed=True when secondary account fails login/scan
        with tempfile.TemporaryDirectory() as td:
            st_p = os.path.join(td, "patrol-state.json")
            hl_p = os.path.join(td, "patrol-heal-log.json")
            fp_p = os.path.join(td, "bucket_fingerprints.json")
            ac_p = os.path.join(td, "channel_accounts.json")
            Path(ac_p).write_text(json.dumps({
                "accounts": {"main": {"vip": True}, "fleet6591": {"vip": False}},
                "channels": {},
                "series_anchor": {"Mindscape": "fleet6591"},
            }), encoding="utf-8")
            pol = {
                "allocation": {"managed_accounts": ["main", "fleet6591"], "series_anchor": {}},
                "pipeline": {"pits": [
                    {"family": "ob", "prefix": "On Being", "mode": "backlog", "search": "On Being with Krista Tippett"},
                    {"family": "mindscape", "prefix": "Mindscape", "mode": "backlog", "search": "Mindscape"},
                ]},
                "patrol": {"write": False},
            }
            fake_cli = mock.MagicMock()
            def fake_scan(acct, scope, **kw):
                if acct == "fleet6591":
                    raise RuntimeError("login failed: 401 unauthorized")
                return ({"On Being": ({"Id": "c1", "Description": "ok", "Thumb": "http://x/c.jpg"}, 10, [], set(), "main", [])},
                        {"On Being with Krista Tippett": {"Id": "g1", "TotalMediaCount": 10, "Description": "ok", "Thumb": "http://x/g.jpg"}},
                        fake_cli)
            with mock.patch.object(PT, "STATE_PATH", st_p), \
                 mock.patch.object(PT, "HEAL_LOG_PATH", hl_p), \
                 mock.patch.object(PT, "BUCKET_FP_PATH", fp_p), \
                 mock.patch.object(PT, "ACCTS_PATH", ac_p), \
                 mock.patch.object(PT, "_load_policies", return_value=pol), \
                 mock.patch.object(PT, "load_ting_audit", return_value={}), \
                 mock.patch.object(PT, "_scan_account", side_effect=fake_scan), \
                 mock.patch.object(PT, "slots_summary", return_value={"live": 0, "leases": 0, "stuck_leases": 0, "cap": 10, "by_acct": {}}), \
                 mock.patch.object(PT, "fleet_heartbeat", return_value=({}, [])), \
                 mock.patch.object(PT, "pits_report", side_effect=lambda r, _p: r.setdefault("pits", [])), \
                 mock.patch.object(PT, "shared_modules_drift", return_value={}), \
                 mock.patch.object(PT, "ntfy", return_value=None):
                PT.main()
            saved = json.loads(Path(st_p).read_text(encoding="utf-8"))
            self.assertTrue(saved["runs"][0]["auth_failed"])
            self.assertEqual(saved["runs"][0]["auth_failed_accounts"], ["fleet6591"])

    def test_gate_tier1_deduplicates_same_day_patrol_runs_and_prevents_streak_starvation(self):
        import gate as GATE

        # 1) Same-day manual retries collapse to 1 latest verdict per UTC day
        runs_same_day = [
            {"at": "2026-12-27 10:50:00", "verdict": "GREEN"},
            {"at": "2026-12-27 08:00:00", "verdict": "AMBER"},  # earlier same day -> collapsed
            {"at": "2026-12-27 05:30:00", "verdict": "AMBER"},  # earlier same day -> collapsed
            {"at": "2026-12-26 05:30:00", "verdict": "GREEN"},
            {"at": "2026-12-25 05:30:00", "verdict": "GREEN"},
            {"at": "2026-12-24 05:30:00", "verdict": "GREEN"},
            {"at": "2026-12-23 05:30:00", "verdict": "GREEN"},
            {"at": "2026-12-22 05:30:00", "verdict": "GREEN"},
            {"at": "2026-12-21 05:30:00", "verdict": "GREEN"},
        ]
        steady = [{"family": "ob", "steady": True, "backfilling": False, "detail": "ok"}]
        t1 = GATE.evaluate_tier1_slo(runs_same_day, steady, {}, fleet_health={}, send_ntfy=False)
        self.assertTrue(t1["ok"])
        self.assertEqual(t1["green_show_days"], 7)
        self.assertEqual(t1["total_show_days"], 7)
        self.assertEqual(t1["slo_7d"], 1.0)

        # 2) Anti-starvation: under health_tiers, streak=1 (< audit_green_days=2) does NOT block
        #    when Tier 0 is GREEN and Tier 1 SLO_7d >= 0.97 across 10 steady shows
        now = time.time()
        days7 = [time.strftime("%Y-%m-%d", time.gmtime(now - d * 86400)) for d in range(7)]
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            for sub in ("policies", "state", "config", "trail"):
                (p / sub).mkdir()
            (p / "config/accounts.json").write_text((ROOT / "config/accounts.json").read_text(encoding="utf-8"), encoding="utf-8")
            pits_cfg = [
                {"family": f"sh{i}", "prefix": f"Show {i}", "mode": "backlog", "search": f"Show {i}"}
                for i in range(10)
            ]
            pol = {
                "allocation": {
                    "managed_accounts": ["main", "fleet6591"],
                    "account_series_caps": {"main": None, "fleet6591": None},
                    "account_max_buckets": 80,
                    "main_admits_new": True,
                },
                "pipeline": {
                    "backlog_wip_limit": 2,
                    "account_wip_limit": 1,
                    "onboard_cooldown_hours": 24,
                    "fleet_max_active_shows": None,
                    "monthly_pit_budget": 8,
                    "steady_criteria": {"completion_target": 1.0, "audit_green_days": 2, "fresh_sla_missing_max": 0},
                    "health_tiers": {
                        "patrol_max_age_hours": 24, "slo_window_days": 7, "slo_min_ratio": 0.97,
                        "quarantine_consec_failures": 3, "quarantine_max_ratio": 0.05,
                        "onboards_max_per_7d_per_account": 2,
                    },
                    "gate": {"mode": "llm_auto"},
                    "pits": pits_cfg,
                },
            }
            (p / "policies/policies.json").write_text(json.dumps(pol), encoding="utf-8")
            (p / "state/channel_accounts.json").write_text(json.dumps({"accounts": {"main": {"vip": True}, "fleet6591": {"vip": False}}, "channels": {}}), encoding="utf-8")
            # Today GREEN, yesterday AMBER -> streak == 1 < need_streak == 2
            p_pits = [
                {"family": f"sh{i}", "mode": "backlog", "source": "engine", "status": "complete",
                 "true_missing": 0, "completion": 1.0, "follow_lag_days": 0}
                for i in range(10)
            ]
            (p / "state/patrol-state.json").write_text(json.dumps({
                "runs": [
                    {"at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(now - 60)), "verdict": "GREEN",
                     "pits": p_pits, "accounts_scanned": ["main", "fleet6591"], "auth_failed": False,
                     "timed_out": False, "slots": {"stuck_leases": 0}},
                    {"at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(now - 86400)), "verdict": "AMBER",
                     "pits": p_pits},
                ]
            }), encoding="utf-8")
            # 69/70 green show-days -> SLO_7d = 98.57% >= 97%
            fh_shows = {}
            for i in range(10):
                hist = {d: "green" for d in days7}
                if i == 0:
                    hist[days7[1]] = "fail"
                fh_shows[f"sh{i}"] = {"consec_daily_failures": 0, "daily_history": hist}
            (p / "state/fleet-health.json").write_text(json.dumps({"v": 1, "commit_state_ok": True, "shows": fh_shows}), encoding="utf-8")
            (p / "state/gate-state.json").write_text(json.dumps({"last_open": False, "approvals": []}), encoding="utf-8")
            (p / "state/candidates.json").write_text(json.dumps({"items": {}}), encoding="utf-8")

            with mock.patch.object(GATE, "POL", str(p / "policies/policies.json")), \
                 mock.patch.object(GATE, "PSTATE", str(p / "state/patrol-state.json")), \
                 mock.patch.object(GATE, "GSTATE", str(p / "state/gate-state.json")), \
                 mock.patch.object(GATE, "CAND", str(p / "state/candidates.json")), \
                 mock.patch.object(GATE, "CTX", str(p / "state/candidate_context.json")), \
                 mock.patch.object(GATE, "WORK_ORDER", str(p / "state/pit-work-order.json")), \
                 mock.patch.object(GATE, "FLEET_HEALTH", str(p / "state/fleet-health.json")), \
                 mock.patch.object(GATE, "ntfy", return_value=None):
                GATE.main()
            gs_after = json.loads((p / "state/gate-state.json").read_text(encoding="utf-8"))
            self.assertTrue(gs_after["last_open"], f"Expected OPEN under Tier 1 SLO>=97% despite streak=1: {gs_after}")

    def test_merge_dirty_json_respects_post_sort_clear(self):
        import fleet_engine as FE

        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "trail").mkdir()
            (p / "art/trail").mkdir(parents=True)
            dst = p / "trail/demo_dirty.json"
            src = p / "art/trail/demo_dirty.json"
            dst.write_text(json.dumps({"cids": ["cid-1", "cid-2"], "at": "2026-12-27 10:00:00"}), encoding="utf-8")
            # 1) Normal pre-sort merge unions new CID
            src.write_text(json.dumps({"cids": ["cid-3"], "at": "2026-12-27 10:05:00"}), encoding="utf-8")
            self.assertTrue(FE._merge_trail_file(str(src), str(dst)))
            self.assertEqual(json.loads(dst.read_text(encoding="utf-8"))["cids"], ["cid-1", "cid-2", "cid-3"])
            # 2) Post-sort merge (with sorted_at) authoritatively clears sorted CIDs
            src.write_text(json.dumps({"cids": [], "sorted_at": "2026-12-27 10:06:00"}), encoding="utf-8")
            self.assertTrue(FE._merge_trail_file(str(src), str(dst)))
            self.assertEqual(json.loads(dst.read_text(encoding="utf-8"))["cids"], [])

    def test_plan_and_merge_work_without_requests_installed(self):
        import subprocess as _sp
        for flag in ("--plan-daily", "--plan-backfill"):
            code = (
                f"import sys, runpy; sys.modules['requests'] = None; "
                f"sys.argv = ['podcast/fleet_engine.py', '{flag}']; "
                f"runpy.run_path('podcast/fleet_engine.py', run_name='__main__')"
            )
            r = _sp.run([sys.executable, "-X", "utf8", "-B", "-c", code], cwd=str(ROOT), capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, msg=f"{flag} failed without requests: {r.stderr}")
            out = json.loads(r.stdout.strip())
            self.assertIn("has_work", out)


if __name__ == "__main__":
    unittest.main()
