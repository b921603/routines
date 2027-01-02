#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression tests for P2 (Phase 3C Stage 1) security guards, EN/ES isolation, and ES demo allowlist."""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "podcast", ROOT / "jobs", ROOT / "lib"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import auto_onboard as AO  # noqa: E402
import fleet_dedup as FD  # noqa: E402
import fleet_engine as FE  # noqa: E402
import media_core as MC  # noqa: E402
import patrol as PT  # noqa: E402
import show_sort as SS  # noqa: E402
import slot_controller as SC  # noqa: E402


class TestP2Stage1SafetyAndIsolation(unittest.TestCase):
    def test_write_workflows_mount_protected_channel_ids(self):
        # 1) fleet-daily.yml
        fd_txt = (ROOT / ".github/workflows/fleet-daily.yml").read_text(encoding="utf-8")
        self.assertGreaterEqual(fd_txt.count("PROTECTED_CHANNEL_IDS: ${{ secrets.PROTECTED_CHANNEL_IDS }}"), 2)
        # 2) fleet-backfill.yml (backfill + sort + commit-state)
        fb_txt = (ROOT / ".github/workflows/fleet-backfill.yml").read_text(encoding="utf-8")
        self.assertGreaterEqual(fb_txt.count("PROTECTED_CHANNEL_IDS: ${{ secrets.PROTECTED_CHANNEL_IDS }}"), 3)
        # 3) patrol.yml (ting_audit EN + patrol EN + ting_audit ES + patrol ES + hygiene)
        pt_txt = (ROOT / ".github/workflows/patrol.yml").read_text(encoding="utf-8")
        self.assertGreaterEqual(pt_txt.count("PROTECTED_CHANNEL_IDS: ${{ secrets.PROTECTED_CHANNEL_IDS }}"), 4)
        self.assertIn("--lang es", pt_txt)
        self.assertIn("state/patrol_es.json", pt_txt)
        # 4) fleet-dedup.yml (ting_audit + fleet_dedup.py)
        dd_txt = (ROOT / ".github/workflows/fleet-dedup.yml").read_text(encoding="utf-8")
        self.assertGreaterEqual(dd_txt.count("PROTECTED_CHANNEL_IDS: ${{ secrets.PROTECTED_CHANNEL_IDS }}"), 2)
        # 5) discover-es.yml allows shadow|demo|canary|full
        de_txt = (ROOT / ".github/workflows/discover-es.yml").read_text(encoding="utf-8")
        self.assertIn('"demo"', de_txt)
        self.assertIn('"full"', de_txt)

    def test_patrol_active_scope_and_pits_strictly_isolate_en_and_es(self):
        pol = {
            "allocation": {"series_anchor": {"On Being with Krista Tippett": "main", "A hombros de gigantes": "fleet6591"}},
            "pipeline": {
                "pits": [
                    {"family": "ob", "prefix": "On Being", "mode": "backlog", "search": "On Being with Krista Tippett"},
                    {"family": "a_hombros_de_gigantes", "lang": "es", "prefix": "A hombros de gigantes", "mode": "backlog", "search": "A hombros de gigantes"},
                ]
            },
        }
        en_scope = PT.active_scope(pol, lang="en")
        es_scope = PT.active_scope(pol, lang="es")

        self.assertIn("On Being", en_scope["prefixes"])
        self.assertNotIn("A hombros de gigantes", en_scope["prefixes"])
        self.assertNotIn("A hombros de gigantes", en_scope["groups"])

        self.assertEqual(es_scope["prefixes"], ("A hombros de gigantes",))
        self.assertEqual(es_scope["groups"], ("A hombros de gigantes",))
        self.assertNotIn("On Being", es_scope["prefixes"])

        rep_en = {"channels": {}}
        PT.pits_report(rep_en, pol, lang="en")
        self.assertEqual([p["family"] for p in rep_en["pits"]], ["ob"])

        rep_es = {"channels": {}}
        PT.pits_report(rep_es, pol, lang="es")
        self.assertEqual([p["family"] for p in rep_es["pits"]], ["a_hombros_de_gigantes"])

    def test_es_patrol_never_touches_main_web_and_respects_word_count_day0_grace(self):
        with tempfile.TemporaryDirectory() as td:
            for sub in ("config", "policies", "state", "shows/es/demo_es", "trail"):
                (Path(td) / sub).mkdir(parents=True)
            (Path(td) / "config/accounts.json").write_text(
                (ROOT / "config/accounts.json").read_text(encoding="utf-8"), encoding="utf-8"
            )
            now_str = time.strftime("%F %T", time.gmtime())
            (Path(td) / "shows/es/demo_es/config.json").write_text(
                json.dumps({"slug": "demo_es", "lang": "es", "name": "Demo ES", "assigned_acct": "fleet6591", "created_at": now_str}),
                encoding="utf-8",
            )
            aud_p = Path(td) / "audit_es.json"
            cid = "11111111-1111-1111-1111-111111111111"
            aud_p.write_text(json.dumps({
                "unit": "b",
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "accounts": {
                    "main": {"ok": True, "uploads_total": 0, "protected_filtered": 40, "fleet_channels": 0},
                    "fleet6591": {"ok": True, "uploads_total": 1, "protected_filtered": 0, "fleet_channels": 1},
                },
                "by_cid": {
                    cid: {
                        "cid": cid,
                        "title": "Demo ES",
                        "audited_articles": 2,
                        "latest_item_id": "m2",
                        "no_audio_mids": [],
                        "missing_lrc_mids": ["m1", "m2"],
                        "missing_thumb_count": 0,
                        "fetch_ok": True,
                        "partial": False,
                    }
                },
                "by_title": {"Demo ES": cid},
            }), encoding="utf-8")
            pol = {
                "allocation": {"managed_accounts": ["main", "fleet6591"], "series_anchor": {"Demo ES": "fleet6591"}},
                "pipeline": {
                    "es_autonomy": "demo",
                    "es_demo_allowlist": ["demo_es"],
                    "pits": [{"family": "demo_es", "lang": "es", "prefix": "Demo ES", "mode": "backlog", "search": "Demo ES"}],
                },
            }
            scanned_accts = []

            def fake_scan(acct, scope, **kw):
                scanned_accts.append((acct, kw.get("lang")))
                fake_cli = mock.MagicMock()
                sc = {"Demo ES": ({"Id": cid, "Name": "Demo ES", "Description": "Descripción limpia", "Thumb": "https://img/ok.jpg"}, 2, [], set(), acct, [])}
                gr = {"Demo ES": {"Id": "22222222-2222-2222-2222-222222222222", "Name": "Demo ES", "TotalMediaCount": 1, "Description": "Descripción limpia", "Thumb": "https://img/ok.jpg"}}
                return sc, gr, fake_cli

            with mock.patch.object(PT, "_scan_account", side_effect=fake_scan):
                rep = PT.run_es_patrol(
                    pol=pol,
                    audit_path=str(aud_p),
                    state_path=str(Path(td) / "state/patrol_es.json"),
                    repo_root=td,
                    patrol_write=False,
                )
            self.assertEqual(scanned_accts, [("fleet6591", "es")], "ES patrol must NEVER Web-login main while main.es=false")
            self.assertEqual(rep["verdict"], "GREEN")
            self.assertEqual(rep["accounts"]["main"]["protected_filtered"], 40)
            self.assertEqual(rep["channels"]["Demo ES"]["api_audit"]["pending_word_count_grace"], 2)
            self.assertEqual(rep["channels"]["Demo ES"]["api_audit"]["missing_lrc_count"], 0)

    def test_fleet_engine_es_demo_allowlist_and_plan_backfill_lang_filter(self):
        with tempfile.TemporaryDirectory() as td:
            for sub in ("policies", "shows/en/en_show", "shows/es/es_ok", "shows/es/es_blocked", "state", "trail"):
                (Path(td) / sub).mkdir(parents=True)
            (Path(td) / "policies/policies.json").write_text(json.dumps({
                "pipeline": {
                    "es_autonomy": "demo",
                    "es_demo_allowlist": ["es_ok"],
                }
            }), encoding="utf-8")
            (Path(td) / "shows/en/en_show/config.json").write_text(json.dumps({
                "lang": "en", "slug": "en_show", "name": "EN Show", "rss": "https://example.com/en.xml", "assigned_acct": "main", "engine": "fleet_v2",
            }), encoding="utf-8")
            (Path(td) / "shows/es/es_ok/config.json").write_text(json.dumps({
                "lang": "es", "slug": "es_ok", "name": "ES Ok", "rss": "https://example.com/es1.xml", "assigned_acct": "fleet6591", "engine": "fleet_v2",
            }), encoding="utf-8")
            (Path(td) / "shows/es/es_blocked/config.json").write_text(json.dumps({
                "lang": "es", "slug": "es_blocked", "name": "ES Blocked", "rss": "https://example.com/es2.xml", "assigned_acct": "fleet6591", "engine": "fleet_v2",
            }), encoding="utf-8")

            # Blocked ES slug refused on live run_single_show
            res_blk = FE.run_single_show("es", "es_blocked", dry_run=False, repo_root=td)
            self.assertEqual(res_blk["status"], "error")
            self.assertIn("es_demo_allowlist", res_blk["error"])

            # plan_backfill_jobs respects --lang and es_demo_allowlist
            plan_es = FE.plan_backfill_jobs(repo_root=td, lang="es", dry_run=False)
            self.assertEqual([j["slug"] for j in plan_es["jobs"]], ["es_ok"])

            plan_en = FE.plan_backfill_jobs(repo_root=td, lang="en", dry_run=False)
            self.assertEqual([j["slug"] for j in plan_en["jobs"]], ["en_show"])

            plan_all = FE.plan_backfill_jobs(repo_root=td, lang="all", dry_run=False)
            self.assertEqual(sorted(j["slug"] for j in plan_all["jobs"]), ["en_show", "es_ok"])

    def test_es_transcode_ttl_at_least_9s_per_min(self):
        ttl_60_es = SC.estimate_ttl_s(3600.0, ai_sub=False, lang="es")
        ttl_60_en = SC.estimate_ttl_s(3600.0, ai_sub=False, lang="en")
        self.assertGreaterEqual(ttl_60_es / 60.0, 9.0, "ES TTL must reserve >= 9.0 s/min")
        self.assertGreater(ttl_60_es, ttl_60_en)

    def test_show_sort_and_fleet_dedup_support_es_and_cid_guard(self):
        with tempfile.TemporaryDirectory() as td:
            for sub in ("policies", "state", "trail", "shows/es/es_demo"):
                (Path(td) / sub).mkdir(parents=True)
            cid_ok = "33333333-3333-3333-3333-333333333333"
            cid_prot = "44444444-4444-4444-4444-444444444444"
            (Path(td) / "policies/policies.json").write_text(json.dumps({
                "allocation": {"managed_accounts": ["main", "fleet6591"]},
                "pipeline": {
                    "es_autonomy": "demo",
                    "es_demo_allowlist": ["es_demo"],
                    "pits": [{"family": "es_demo", "lang": "es", "prefix": "ES Demo", "mode": "backlog", "search": "ES Demo"}],
                },
            }), encoding="utf-8")
            (Path(td) / "shows/es/es_demo/config.json").write_text(json.dumps({
                "slug": "es_demo", "lang": "es", "name": "ES Demo", "assigned_acct": "fleet6591", "rss": "https://example.com/rss",
            }), encoding="utf-8")
            (Path(td) / "state/channel_accounts.json").write_text(json.dumps({
                "channels": {cid_ok: {"acct": "fleet6591"}}
            }), encoding="utf-8")
            (Path(td) / "state/managed_channels.json").write_text(json.dumps({
                "v": 1, "channels": {cid_ok: {"lang": "es", "acct": "fleet6591"}}, "groups": {}
            }), encoding="utf-8")
            (Path(td) / "trail/es_demo_channels.json").write_text(json.dumps([{"cid": cid_ok, "name": "ES Demo"}]), encoding="utf-8")

            # 1) show_sort passes lang='es' to pool
            seen_langs = []

            class FakeESCli:
                def __init__(self, lang): self.lang = lang
                def login(self, **kw): return "ck"
                def list_channel_media(self, cid, **kw):
                    return [
                        {"title": "2026-12-01 Ep", "mid": "m1", "bare": False, "processing": False},
                        {"title": "2026-12-01 Ep", "mid": "m2", "bare": True, "processing": False},
                    ]
                def order_private_media(self, cid, mids, **kw): return True
                def delete_private_media(self, mid, cid=None):
                    MC.assert_writable_channel(cid, managed_ids={cid_ok}, action="delete_private_media")
                    seen_langs.append(("del", self.lang, cid, mid))
                    return True
                def close(self): pass

            def factory(acct, u, p, ck, lang="en"):
                seen_langs.append(("init", acct, lang))
                return FakeESCli(lang)

            pool = SS.AccountSessionPool(
                accts_state={"channels": {cid_ok: {"acct": "fleet6591"}}},
                client_factory=factory,
                repo_root=td,
            )
            with mock.patch.dict(os.environ, {"SVC_USER__FLEET6591": "u", "SVC_PASS__FLEET6591": "p", "PROTECTED_CHANNEL_IDS": cid_prot}), \
                 mock.patch.object(SS._NTFY, "send"):
                ok, res = SS.sort_show("es_demo", sort_all=True, repo_root=td, pool=pool, quiet=True)
                self.assertTrue(ok)
                self.assertEqual(res[0]["lang"], "es")

                rep = FD.run_fleet_dedup(dry_run=False, force=True, lang="es", repo_root=td, pool=pool, send_ntfy=False)
                self.assertEqual(rep["lang"], "es")
                self.assertEqual(rep["unit"], "b")
                self.assertEqual(rep["deleted"], 1)
                self.assertIn(("del", "es", cid_ok, "m2"), seen_langs)
            self.assertIn(("init", "fleet6591", "es"), seen_langs)

    def test_auto_onboard_mark_onboarded_updates_candidates_es_for_es_lang(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "state").mkdir()
            (Path(td) / "state/candidates_es.json").write_text(json.dumps({
                "items": {
                    "99999": {
                        "name": "A hombros de gigantes",
                        "feed_url": "https://api.rtve.es/api/programas/1873/audios.rss",
                        "status": "candidate",
                        "coverage": {},
                    }
                }
            }), encoding="utf-8")
            res = AO.mark_onboarded(
                "a_hombros_de_gigantes",
                "A hombros de gigantes",
                assigned_acct="fleet6591",
                lang="es",
                repo_root=td,
            )
            self.assertEqual(res["lang"], "es")
            self.assertEqual(res["candidates_updated"], 1)
            cdb = json.loads((Path(td) / "state/candidates_es.json").read_text(encoding="utf-8"))
            self.assertEqual(cdb["items"]["99999"]["status"], "active")
            self.assertEqual(cdb["items"]["99999"]["onboarded_slug"], "a_hombros_de_gigantes")

    def test_en_gate_never_globs_es_shows_into_en_wip(self):
        src = (ROOT / "podcast/gate.py").read_text(encoding="utf-8")
        self.assertIn('os.path.join(_active_repo, "shows", "en", "*", "config.json")', src)
        self.assertNotIn('os.path.join(_active_repo, "shows", "*", "*", "config.json")', src)


if __name__ == "__main__":
    unittest.main()
