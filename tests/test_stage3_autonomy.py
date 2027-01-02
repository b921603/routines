"""Offline comprehensive test matrix for Stage #3 (autonomy, dynamic dual-account
allocation, context enrichment, Gate v2, post-hoc veto, multi-account maintenance,
P4.1 guarded self-healing, and low-profile anti-crawler stealth).
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for _sub in ("podcast", "jobs", "lib"):
    _p = str(ROOT / _sub)
    if _p not in sys.path:
        sys.path.insert(0, _p)

os.environ.setdefault("SVC_USER", "smoke")
os.environ.setdefault("SVC_PASS", "smoke")

import account_alloc as AL  # noqa: E402
import auto_onboard as AO  # noqa: E402
import context_enrich as CE  # noqa: E402
import fleet_dedup as FD  # noqa: E402
import fleet_upgrade as FU  # noqa: E402
import gate as GATE  # noqa: E402
import media_core as MC  # noqa: E402
import ntfy as NTFY  # noqa: E402
import ob_update as OB  # noqa: E402
import patrol as PT  # noqa: E402
import retire_podcast as RP  # noqa: E402
import shared_sync_gate as SSG  # noqa: E402
import shift_guard as SG  # noqa: E402
import show_sort as SS  # noqa: E402
import weekly_report as WR  # noqa: E402


class _Resp:
    def __init__(self, status_code=200, text="", json_data=None):
        self.status_code = status_code
        self.text = text if text else (json.dumps(json_data) if json_data is not None else "")
        self._json = json_data

    def json(self):
        if self._json is not None:
            return self._json
        return json.loads(self.text)


class TestComponent1SharedCore(unittest.TestCase):
    def test_media_core_superset_edit_page_and_anti_spoof_badge(self):
        html_doc = (
            '<input class="media_name" value="Ep &amp; 1" />'
            '<textarea id="media_textarea">[00:00]Hi&#xA;[00:05]There</textarea>'
            '<textarea class="add_channel_textarea_last"> Show desc </textarea>'
            '<div class="ueditor_text"><p>Intro</p></div>'
            '<img class="channel_img_img_last" src="https://cdn/cover.jpg" />'
            '<div class="text_add_img_last" data-fileid="fid-99"></div>'
        )
        parsed = MC.parse_edit_page(html_doc)
        self.assertEqual(parsed["title"], "Ep & 1")
        self.assertIn("[00:00]Hi\n[00:05]There", parsed["lrc"])
        self.assertEqual(parsed["desc"], "Show desc")
        self.assertEqual(parsed["intros"], "<p>Intro</p>")
        self.assertEqual(parsed["intros_html"], "<p>Intro</p>")
        self.assertEqual(parsed["thumb_fid"], "fid-99")
        self.assertEqual(parsed["thumb_fileid"], "fid-99")
        self.assertEqual(parsed["thumb_data_src"], "https://cdn/cover.jpg")

        # Anti-spoofing processing badge
        self.assertTrue(MC.is_processing_box('<a class="rl-title" title="处理完成">处理完成</a><span class="badge">正在处理</span>'))
        self.assertFalse(MC.is_processing_box('<a class="rl-title" title="正在处理">正在处理</a><span class="badge">处理完成</span>'))
        self.assertFalse(MC.is_processing_box('<a class="rl-title" title="正在处理">正在处理</a>'))

        # Bare bool + dict banned words
        self.assertTrue(MC.parse_banned_response(True))
        self.assertFalse(MC.parse_banned_response(False))
        self.assertTrue(MC.parse_banned_response({"success": False}))
        self.assertFalse(MC.parse_banned_response({"success": True}))

        # VIP create payload contract
        p_vip = MC.build_upload_media_payload("c1", "T", "tf", "mf", "D", ai_sub=True, acct_is_vip=True)
        self.assertEqual(p_vip["needAISubtitle"], "true")
        self.assertEqual(p_vip["needMachineTranslation"], "true")
        self.assertNotIn("allowMachineTranslation", p_vip)
        p_free = MC.build_upload_media_payload("c1", "T", "tf", "mf", "D", ai_sub=False, acct_is_vip=False)
        self.assertEqual(p_free["needAISubtitle"], "false")
        self.assertEqual(p_free["needMachineTranslation"], "false")

    def test_ntfy_click_and_dual_lane_and_shared_sync_dict_peers(self):
        sent = []
        with mock.patch.object(NTFY.requests, "post", side_effect=lambda u, json=None, timeout=30: sent.append((u, json)) or _Resp(200)):
            with mock.patch.dict(os.environ, {"NTFY_PROGRESS_TOPIC": "prog-lane", "NTFY_URL": "https://ntfy.sh/ctrl-lane"}):
                ok = NTFY.send("Title", "Body", prio=3, click="https://example.org/report", progress=True)
        self.assertTrue(ok)
        self.assertEqual(sent[0][1]["topic"], "prog-lane")
        self.assertEqual(sent[0][1]["click"], "https://example.org/report")

        # shared_sync_gate supports dict peers (v6 schema)
        pol = json.loads((ROOT / "policies/policies.json").read_text(encoding="utf-8"))
        cfg = {"shared_modules": pol["shared_modules"]["modules"], "mode": "block"}
        v_red, _, code_red = SSG.check(["podcast/media_core.py"], ["feat: update"], cfg)
        self.assertEqual((v_red, code_red), ("RED", 1))
        v_ok, _, code_ok = SSG.check(["podcast/media_core.py", "lib/ntfy.py"], ["feat\nSYNC: tff=synced\nSYNC: htf=synced"], cfg)
        self.assertEqual((v_ok, code_ok), ("GREEN", 0))

    def test_patrol_and_gate_decoupled_from_bulwark_update(self):
        for rel in ("podcast/patrol.py", "podcast/gate.py"):
            src = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("bulwark_update", src)
        fu_yml = (ROOT / ".github/workflows/fleet-upgrade.yml").read_text(encoding="utf-8")
        self.assertNotIn("curl -s -H", fu_yml)
        self.assertIn("import ntfy", fu_yml)


class TestComponent2ContextAndWeeklyReport(unittest.TestCase):
    def test_context_enrich_full_pipeline_and_diversity_score(self):
        fake_rss = (
            "<rss><channel><title>Deep History</title>"
            "<description><![CDATA[Exploring ancient civilizations and philosophy across centuries.]]></description>"
            "<itunes:author>Dr. Jane Historian</itunes:author><itunes:type>episodic</itunes:type><language>en-us</language>"
            + "".join(
                f"<item><title>Ep {i}: Ancient Rome Part {i}</title>"
                f"<pubDate>Mon, 0{(i % 8) + 1} Jan {2019 + (i % 7)} 10:00:00 +0000</pubDate>"
                f"<itunes:duration>48:00</itunes:duration>"
                f"<description>Detailed historical narrative {i}.</description></item>"
                for i in range(1, 12)
            )
            + "</channel></rss>"
        )
        fake_lookup = json.dumps({"results": [{
            "primaryGenreName": "History",
            "genres": ["History", "Education", "Podcasts"],
            "contentAdvisoryRating": "Clean",
            "trackCount": 12,
            "artistName": "Dr. Jane Historian",
            "artworkUrl600": "https://img/600.jpg",
        }]})
        fake_reviews = json.dumps({"feed": {"entry": [
            {"im:rating": {"label": "5"}, "title": {"label": "Superb storytelling"},
             "content": {"label": "Clear British accent, timeless episodes."}},
        ]}})
        fake_wiki_search = json.dumps({"query": {"search": [{"title": "Deep History", "snippet": "A history podcast hosted by Jane"}]}})
        fake_wiki_sum = json.dumps({"title": "Deep History", "description": "History podcast", "extract": "Award-winning history podcast."})

        def fake_get(url, timeout=20):
            if "itunes.apple.com/lookup" in url:
                return 200, fake_lookup
            if "customerreviews" in url:
                return 200, fake_reviews
            if "w/api.php" in url:
                return 200, fake_wiki_search
            if "rest_v1/page/summary" in url:
                return 200, fake_wiki_sum
            if "feeds.example.org" in url:
                return 200, fake_rss
            return 404, ""

        profile = {
            "user_topic_counts": {"history": 15, "science": 10},
            "fleet_topic_counts": {"interview_biography": 3, "philosophy": 1},
            "active_shows": ["TFF", "HTF", "On Being"],
            "top_user_topics": ["history", "science"],
        }
        item = {
            "name": "Deep History", "artist": "Dr. Jane Historian", "genre": "History",
            "feed_url": "https://feeds.example.org/dh.xml", "track_count": 12,
            "rss": {"items": 11, "median_min": 48},
            "coverage": {"2026-W50": {"status": "absent", "present": False, "hits": 0, "gap_summary": "尚無頻道"}},
        }
        doss = CE.enrich_one("123456", item, profile, http_get=fake_get, now_ts=1797200000)
        self.assertEqual(doss["rss_items"], 11)
        self.assertEqual(len(doss["sampled_episodes"]), 8)
        self.assertEqual(doss["wikipedia"]["title"], "Deep History")
        self.assertEqual(len(doss["apple_reviews"]), 1)
        self.assertIn("history", doss["complementary_topics"])
        self.assertGreaterEqual(doss["fleet_diversity_score"], 7.0)
        self.assertFalse(doss["rss_truncated_suspect"])

    def test_weekly_report_stealth_and_zero_brand_leak(self):
        with tempfile.TemporaryDirectory() as td:
            db = {"items": {
                "1001": {
                    "name": "Timeless Science", "artist": "Host A", "genre": "Science",
                    "description": "Deep science conversations (\u5029\u8a00 / \u6b50\u8def / " + "eu" + "dic" + ").",
                    "rss": {"items": 120, "median_min": 52, "eps_week": 1.0},
                    "score": {"v2": {"total": 86.5, "perennial": 14, "learning": 14}},
                    "coverage": {"2026-W50": {"status": "absent", "present": False, "gap_summary": "目標平台空缺"}},
                    "est_backfill_days": 0.2,
                },
                "1002": {
                    "name": "Daily Politics Noise", "artist": "Host B", "genre": "Politics",
                    "rss": {"items": 500, "median_min": 25, "eps_week": 5.0},
                    "score": {"v2": {"total": 60.0, "perennial": 3, "learning": 5}},
                    "hard_reject_reason": "news_or_politics:politics",
                    "coverage": {"2026-W50": {"status": "absent", "present": False}},
                },
            }}
            cand_p = Path(td) / "candidates.json"
            ctx_p = Path(td) / "context.json"
            gs_p = Path(td) / "gs.json"
            ps_p = Path(td) / "ps.json"
            docs_d = Path(td) / "docs"
            cand_p.write_text(json.dumps(db), encoding="utf-8")
            ctx_p.write_text(json.dumps({"items": {}}), encoding="utf-8")
            gs_p.write_text(json.dumps({"vetoes": [{"slug": "bad", "title": "Bad Show", "at": "2026-12-10", "reason": "太像閒聊"}]}), encoding="utf-8")
            ps_p.write_text(json.dumps({"runs": []}), encoding="utf-8")

            stats = WR.generate_weekly_report(
                week="2026-W50",
                cand_path=str(cand_p),
                ctx_path=str(ctx_p),
                pol_path=str(ROOT / "policies/policies.json"),
                gstate_path=str(gs_p),
                pstate_path=str(ps_p),
                accts_path=str(ROOT / "state/channel_accounts.json"),
                docs_dir=str(docs_d),
                notify=False,
            )
            self.assertEqual(stats["actionable"], 1)
            self.assertEqual(stats["rejected"], 1)
            self.assertEqual((docs_d / "robots.txt").read_text(encoding="utf-8").strip(), "User-agent: *\nDisallow: /")
            self.assertTrue((docs_d / ".nojekyll").exists())
            idx_root = (docs_d / "index.html").read_text(encoding="utf-8")
            self.assertIn("noindex, nofollow", idx_root)
            latest_html = (docs_d / "reports/latest.html").read_text(encoding="utf-8")
            self.assertIn("noindex, nofollow", latest_html)
            self.assertIn("Timeless Science", latest_html)
            self.assertIn("Daily Politics Noise", latest_html)
            self.assertIn("Bad Show", latest_html)
            # Zero vendor/brand keywords & zero external CDN script/link tags (built via escapes for stealth)
            brand_re = re.compile(
                "|".join([
                    "\u6b50\u8def", "\u6b27\u8def", "\u5029\u8a00",
                    "\u6bcf\u65e5\u82f1\u8a9e\u807d\u529b", "\u6bcf\u65e5\u82f1\u8bed\u542c\u529b",
                    "eu" + "dic", "fr" + "dic", "eu" + "soft",
                ]),
                re.I,
            )
            self.assertIsNone(brand_re.search(latest_html))
            self.assertNotIn("https://cdn", latest_html)

    def test_public_docs_low_profile_guards(self):
        self.assertTrue((ROOT / "docs/robots.txt").exists())
        self.assertIn("Disallow: /", (ROOT / "docs/robots.txt").read_text(encoding="utf-8"))
        self.assertTrue((ROOT / "docs/.nojekyll").exists())
        self.assertIn("noindex", (ROOT / "docs/index.html").read_text(encoding="utf-8"))
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        doc_brand_re = re.compile(
            "|".join([
                "\u6b50\u8def", "\u6b27\u8def", "\u5029\u8a00",
                "\u6bcf\u65e5\u82f1\u8a9e\u807d\u529b", "\u6bcf\u65e5\u82f1\u8bed\u542c\u529b",
                "Eu" + "dic",
            ])
        )
        self.assertIsNone(doc_brand_re.search(readme))
        self.assertIn("MECHANISMS.md", readme)


class TestComponent3DynamicAllocGateAndVeto(unittest.TestCase):
    def test_managed_fleet_load_ignores_79_personal_channels_and_balances_3_to_3(self):
        # Use real repo policies + state/channel_accounts.json (which has ~79 personal channels on main!),
        # isolated to a baseline 0-fleet6591 snapshot so the 3:3 balance test stays hermetic as real ships onboard.
        pol = json.loads((ROOT / "policies/policies.json").read_text(encoding="utf-8"))
        st = json.loads((ROOT / "state/channel_accounts.json").read_text(encoding="utf-8"))
        # Live repo invariant: main ignores all ~79 personal channels (only counts managed pits & buckets)
        ml_live = AL.managed_fleet_load()
        total_main_raw = sum(
            1 for m in (st.get("channels") or {}).values()
            if isinstance(m, dict) and m.get("acct") == "main"
        )
        self.assertGreaterEqual(ml_live["main"]["active_shows"], 3)
        self.assertLess(ml_live["main"]["managed_buckets"], max(35, total_main_raw - 40))

        # Strip post-ignition onboarded fleet6591 ships in a temp copy to test 0 -> 3 -> VIP tie-break cleanly
        pol["pipeline"]["pits"] = [p for p in (pol["pipeline"].get("pits") or []) if p.get("family") in ("tff", "htf", "bulwark", "ob")]
        pol["allocation"]["series_anchor"] = {
            k: v for k, v in (pol["allocation"].get("series_anchor") or {}).items()
            if k.startswith("_") or v == "main"
        }
        st["series_anchor"] = {}
        st["channels"] = {
            cid: meta for cid, meta in (st.get("channels") or {}).items()
            if meta.get("acct") == "main" or meta.get("source") == "test"
        }
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "state"), exist_ok=True)
            os.makedirs(os.path.join(td, "trail"), exist_ok=True)
            os.makedirs(os.path.join(td, "policies"), exist_ok=True)
            Path(td, "policies/policies.json").write_text(json.dumps(pol), encoding="utf-8")
            Path(td, "state/channel_accounts.json").write_text(json.dumps(st), encoding="utf-8")
            Path(td, "state/fleet.json").write_text(json.dumps({"fleet": []}), encoding="utf-8")
            ml = AL.managed_fleet_load(policies=pol, state=st, repo_root=td)
            self.assertEqual(ml["main"]["active_shows"], 3)
            self.assertEqual(ml["fleet6591"]["active_shows"], 0)
            self.assertLessEqual(ml["main"]["managed_buckets"], 25)
            self.assertEqual(ml["fleet6591"]["managed_buckets"], 0)
            picks = []
            for idx in range(1, 4):
                acct, _ = AL.assign_new_dynamic(f"New Show {idx}", {"median_min": 50}, policies=pol, state=st, persist=True, repo_root=td)
                picks.append(acct)
            self.assertEqual(picks, ["fleet6591", "fleet6591", "fleet6591"])

            # Now both main and fleet6591 have 3 shows; equalize buckets to test VIP tie-break
            st["channels"] = {}
            acct4, _ = AL.assign_new_dynamic("Deep Long Interview 4", {"median_min": 65, "perennial": 14}, policies=pol, state=st, persist=True, repo_root=td)
            self.assertEqual(acct4, "main", "At 3:3 tie, deep interview should route to VIP main")

            # Immutable series_anchor check: anchored show always returns its anchor
            acct_ob, _ = AL.assign_new_dynamic("On Being with Krista Tippett", {}, policies=pol, state=st, repo_root=td)
            self.assertEqual(acct_ob, "main")

    def test_gate_v2_blocks_unknown_coverage_allows_major_and_incomplete_and_forces_n3(self):
        with tempfile.TemporaryDirectory() as td:
            cand_p = Path(td) / "candidates.json"
            ctx_p = Path(td) / "ctx.json"
            gs_p = Path(td) / "gs.json"
            cand_p.write_text(json.dumps({"items": {
                "101": {
                    "name": "Unknown Probe Show", "artist": "Ind", "genre": "Science",
                    "publisher_class": "independent", "rss": {"eps_week": 1.0, "median_min": 40, "items": 50},
                    "coverage": {"2026-W50": {"present": None, "hits": 0}},
                    "score": {"v2": {"total": 99.0, "perennial": 15}},
                },
                "102": {
                    "name": "In Our Time", "artist": "BBC Radio 4", "genre": "History",
                    "publisher_class": "major", "rss": {"eps_week": 1.0, "median_min": 45, "items": 900},
                    "coverage": {"2026-W50": {"status": "incomplete_or_stale", "present": True, "best_ratio": 0.25}},
                    "score": {"v2": {"total": 88.0, "perennial": 15}},
                },
                "103": {
                    "name": "The Bulwark Daily", "artist": "Bulwark", "genre": "Politics",
                    "publisher_class": "independent", "rss": {"eps_week": 5.0, "median_min": 45, "items": 500},
                    "coverage": {"2026-W50": {"status": "absent", "present": False}},
                    "score": {"v2": {"total": 95.0, "perennial": 5}},
                },
                "104": {
                    "name": "Already Vetoed Show", "artist": "X", "genre": "Science",
                    "publisher_class": "independent", "rss": {"eps_week": 1.0, "median_min": 40, "items": 50},
                    "coverage": {"2026-W50": {"status": "absent", "present": False}},
                    "score": {"v2": {"total": 92.0, "perennial": 13}},
                },
            }}), encoding="utf-8")
            ctx_p.write_text(json.dumps({"items": {}}), encoding="utf-8")
            gs_p.write_text(json.dumps({"vetoes": [{"title": "Already Vetoed Show", "reason": "not my taste"}]}), encoding="utf-8")

            old_c, old_x, old_g = GATE.CAND, GATE.CTX, GATE.GSTATE
            try:
                GATE.CAND, GATE.CTX, GATE.GSTATE = str(cand_p), str(ctx_p), str(gs_p)
                top = GATE.eligible_top(n=5)
            finally:
                GATE.CAND, GATE.CTX, GATE.GSTATE = old_c, old_x, old_g

            ids = [c["itunes_id"] for c in top]
            self.assertEqual(ids, [102], f"Only open-RSS major incomplete_or_stale 102 should pass; got {ids}")

        # Verify N3_redteam ALWAYS runs even when N2 returns only 1 single candidate!
        rt_called = []
        fake_cands = [{"itunes_id": 102, "name": "In Our Time", "score": 88.0, "perennial": 15, "cadence": 1.0, "median_min": 45}]
        gs_demo = {"llm_calls": {"ym": time.strftime("%Y-%m"), "n": 47}, "vetoes": [{"title": "Bad", "reason": "too chatty"}]}
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key", "GEMINI_MODEL": "mock-m"}), \
             mock.patch.object(GATE, "node_screen", return_value={"ids": [102], "note": "ok"}), \
             mock.patch.object(GATE, "node_deep", return_value={"ranked": [{"itunes_id": 102, "score_100": 92, "learn": "L", "perennial_arg": "P", "risk": "R"}], "note": "ok"}), \
             mock.patch.object(GATE, "node_redteam", side_effect=lambda *a, **kw: rt_called.append(a[2]["itunes_id"]) or {"veto": False, "fatal_risks": "", "hardening": "ok"}), \
             mock.patch.object(GATE, "node_taste", return_value={"final_pick": 102, "five_year_case": "5y", "taste_note": "t", "short_name": "In Our Time", "slug": "in_our_time", "ch_desc": "BBC 深度人文歷史對談精選。"}):
            dec = GATE.net_decide([], [], fake_cands, {}, gs_demo, demo=True)
        self.assertEqual(rt_called, [102], "N3_redteam MUST NOT be bypassed when only 1 survivor exists!")
        self.assertEqual(dec["recommend"], 102)
        self.assertEqual(dec["slug"], "in_our_time")
        self.assertEqual(gs_demo["llm_calls"]["n"], 47, "demo=True must NEVER consume production llm_calls")

    def test_gate_holds_on_true_missing_or_pending_work_order_and_respects_veto_refund(self):
        with tempfile.TemporaryDirectory() as td:
            st_dir = Path(td) / "state"
            st_dir.mkdir()
            pol_p = Path(td) / "policies.json"
            ps_p = st_dir / "patrol-state.json"
            gs_p = st_dir / "gate-state.json"
            wo_p = st_dir / "pit-work-order.json"

            pol_p.write_text(json.dumps({
                "pipeline": {
                    "backlog_wip_limit": 0, "fleet_max_active_shows": 12,
                    "monthly_pit_budget": 1, "gate_autonomy": "propose",
                    "steady_criteria": {"audit_green_days": 7},
                }
            }), encoding="utf-8")

            # Case 1: true_missing > 0 must HOLD even if status says complete!
            run_missing = {"verdict": "GREEN", "pits": [{"family": "ob", "mode": "backlog", "source": "engine", "status": "complete", "completion": 0.99, "true_missing": 3, "follow_lag_days": 0}]}
            ps_p.write_text(json.dumps({"runs": [run_missing] * 8}), encoding="utf-8")
            gs_p.write_text(json.dumps({}), encoding="utf-8")

            old = (GATE.POL, GATE.PSTATE, GATE.GSTATE, GATE.WORK_ORDER, os.getcwd())
            try:
                os.chdir(td)
                GATE.POL, GATE.PSTATE, GATE.GSTATE, GATE.WORK_ORDER = str(pol_p), str(ps_p), str(gs_p), str(wo_p)
                with mock.patch.object(GATE, "eligible_top", return_value=[{"itunes_id": 1, "name": "S", "artist": "A", "score": 80, "cadence": 1, "median_min": 40}]), \
                     mock.patch.object(GATE, "net_decide") as m_dec, \
                     mock.patch.object(GATE, "ntfy"):
                    GATE.main()
                m_dec.assert_not_called()

                # Case 2: true_missing==0, but pending unconsumed work order -> MUST HOLD!
                run_done = {"verdict": "GREEN", "pits": [{"family": "ob", "mode": "backlog", "source": "engine", "status": "complete", "completion": 1.0, "true_missing": 0, "follow_lag_days": 0}]}
                ps_p.write_text(json.dumps({"runs": [run_done] * 8}), encoding="utf-8")
                wo_p.write_text(json.dumps({"name": "Pending Show", "feed_url": "https://x/rss"}), encoding="utf-8")
                with mock.patch.object(GATE, "eligible_top", return_value=[{"itunes_id": 1, "name": "S", "artist": "A", "score": 80, "cadence": 1, "median_min": 40}]), \
                     mock.patch.object(GATE, "net_decide") as m_dec2, \
                     mock.patch.object(GATE, "ntfy"):
                    GATE.main()
                m_dec2.assert_not_called()

                # Case 3: Remove pending WO; seed 1 refunded approval inside 30d -> budget NOT consumed -> OPEN!
                wo_p.unlink()
                gs_p.write_text(json.dumps({"approvals": [{"at": time.time() - 3600, "itunes_id": 55, "name": "Vetoed", "refunded": True}]}), encoding="utf-8")
                with mock.patch.object(GATE, "eligible_top", return_value=[{"itunes_id": 1, "name": "S", "artist": "A", "score": 80, "cadence": 1, "median_min": 40}]), \
                     mock.patch.object(GATE, "net_decide", return_value=None) as m_dec3, \
                     mock.patch.object(GATE, "ntfy"):
                    GATE.main()
                self.assertEqual(m_dec3.call_count, 1, "Refunded approval must not block monthly budget")
            finally:
                os.chdir(old[4])
                GATE.POL, GATE.PSTATE, GATE.GSTATE, GATE.WORK_ORDER = old[:4]

    def test_slugify_word_boundary_and_retire_podcast_and_anti_resurrection(self):
        # Never chops mid-word ("betwixt_the_sheets" instead of "betwixt_the_sheets_th")
        self.assertEqual(AO.slugify("Betwixt The Sheets: The History of Sex, Scandal & Society"), "betwixt_the_sheets")
        self.assertEqual(AO.slugify("The Rest Is History"), "the_rest_is_history")
        self.assertLessEqual(len(AO.slugify("Very Long Documentary Title With Many Words")), 21)
        self.assertFalse(AO.slugify("Obscure Tales").startswith("ob"))

        # retire_podcast end-to-end
        with tempfile.TemporaryDirectory() as td:
            for sub in ("policies", "state", "podcast", "trail"):
                (Path(td) / sub).mkdir()
            (Path(td) / "policies/policies.json").write_text(json.dumps({
                "pipeline": {"pits": [{"family": "demo_show", "prefix": "Demo", "search": "Demo Show", "mode": "backlog"}]}
            }), encoding="utf-8")
            (Path(td) / "podcast/demo_show_onboard.json").write_text(json.dumps({"slug": "demo_show", "name": "Demo Show", "paused": False}), encoding="utf-8")
            (Path(td) / "state/candidates.json").write_text(json.dumps({"items": {
                "777": {"name": "Demo Show", "genre": "History", "artist": "Host", "status": "candidate"}
            }}), encoding="utf-8")
            (Path(td) / "state/gate-state.json").write_text(json.dumps({
                "approvals": [{"at": time.time() - 600, "itunes_id": 777, "slug": "demo_show", "name": "Demo Show"}]
            }), encoding="utf-8")

            res = RP.retire_podcast("demo_show", "口音不適應", refund_budget=True, repo_root=td, send_ntfy=False)
            self.assertTrue(res["pit_updated"])
            self.assertTrue(res["candidate_vetoed"])
            self.assertEqual(res["refunded_approvals"], 1)

            pol_after = json.loads((Path(td) / "policies/policies.json").read_text(encoding="utf-8"))
            self.assertEqual(pol_after["pipeline"]["pits"][0]["status"], "paused")
            sc_after = json.loads((Path(td) / "podcast/demo_show_onboard.json").read_text(encoding="utf-8"))
            self.assertTrue(sc_after["paused"])
            gs_after = json.loads((Path(td) / "state/gate-state.json").read_text(encoding="utf-8"))
            self.assertEqual(gs_after["vetoes"][-1]["reason"], "口音不適應")
            self.assertTrue(gs_after["approvals"][0]["refunded"])

            # shift_guard & fleet_upgrade respect paused=True (anti-resurrection)
            with mock.patch.object(SG, "_REPO", td):
                self.assertEqual(SG._active_sidecar_backlogs(), [])
            self.assertIn("demo_show", FU.paused_families(td))

    def test_ob_update_ensure_ob_group_checks_banned_words(self):
        with tempfile.TemporaryDirectory() as td:
            old_g, old_b, old_grp, old_cands = OB.OB_GANCHOR, OB.BINDS, OB.OB_GROUP, list(OB.CH_NAME_CANDS)
            OB.OB_GANCHOR = os.path.join(td, "g.json")
            OB.BINDS = os.path.join(td, "b.json")
            OB.OB_GROUP = "History of Sex & Scandal"
            OB.CH_NAME_CANDS = ["Betwixt The Sheets"]
            created_names = []

            def fake_req(method, url, **kw):
                if "IsBannedWords" in url:
                    nm = (kw.get("data") or {}).get("name", "")
                    return _Resp(200, json_data=("Sex" in nm))
                if "CreatePrivateChannel" in url:
                    created_names.append((kw.get("data") or {}).get("name"))
                    return _Resp(200, '{"success":true}')
                if "GetPrivateGroups" in url:
                    if not created_names:
                        return _Resp(200, json_data={"channelList": {"UploadedChannels": []}})
                    return _Resp(200, json_data={"channelList": {"UploadedChannels": [
                        {"Id": "gid-clean", "Name": created_names[-1], "TotalMediaCount": 1, "Thumb": "https://ok/c.jpg"}
                    ]}})
                return _Resp(200, '{"success":true}')

            try:
                with mock.patch.object(OB, "req", side_effect=fake_req), \
                     mock.patch.object(OB, "feed_channel_art", return_value=None), \
                     mock.patch.object(OB.time, "sleep"):
                    OB.ensure_ob_group("cid-1")
                self.assertEqual(created_names, ["Betwixt The Sheets"])
            finally:
                OB.OB_GANCHOR, OB.BINDS, OB.OB_GROUP, OB.CH_NAME_CANDS = old_g, old_b, old_grp, old_cands


class TestComponent4FleetMaintenance(unittest.TestCase):
    def test_show_sort_multi_account_and_retains_failed_cid(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "trail").mkdir()
            (Path(td) / "podcast").mkdir()
            (Path(td) / "trail/demo_channels.json").write_text(json.dumps([
                {"cid": "cid-ok", "name": "Demo 001-100"},
                {"cid": "cid-fail", "name": "Demo 101-200"},
            ]), encoding="utf-8")
            (Path(td) / "trail/demo_dirty.json").write_text(json.dumps({"cids": ["cid-ok", "cid-fail"]}), encoding="utf-8")
            (Path(td) / "podcast/demo_onboard.json").write_text(json.dumps({"slug": "demo", "assigned_acct": "fleet6591"}), encoding="utf-8")

            class FakeClient:
                def __init__(self, acct):
                    self.acct = acct
                    self.ordered = []
                def login(self, **kw): return "ck"
                def list_channel_media(self, cid, **kw):
                    if cid == "cid-fail":
                        raise RuntimeError("timeout")
                    return [
                        {"title": "2024-01-01 Ep (2/2)", "mid": "m2"},
                        {"title": "2024-01-01 Ep (1/2)", "mid": "m1"},
                    ]
                def order_private_media(self, cid, mids, **kw):
                    self.ordered.append((self.acct, cid, mids))
                    return True
                def close(self): pass

            clients = {}
            pool = SS.AccountSessionPool(
                accts_state={"channels": {"cid-ok": {"acct": "fleet6591"}, "cid-fail": {"acct": "fleet6591"}}},
                client_factory=lambda acct, u, p, ck: clients.setdefault(acct, FakeClient(acct)),
            )
            with mock.patch.dict(os.environ, {"SVC_USER__FLEET6591": "u", "SVC_PASS__FLEET6591": "p"}), \
                 mock.patch.object(SS._NTFY, "send"):
                ok, _ = SS.sort_show("demo", repo_root=td, pool=pool, quiet=True)
            self.assertFalse(ok)
            self.assertEqual(clients["fleet6591"].ordered, [("fleet6591", "cid-ok", ["m1", "m2"])])
            dirty_after = json.loads((Path(td) / "trail/demo_dirty.json").read_text(encoding="utf-8"))
            self.assertEqual(dirty_after["cids"], ["cid-fail"], "Failed CID must be retained for next retry")

    def test_fleet_dedup_bare_uuid_vs_mp3_and_zombie_slot_guard(self):
        # .mp3 fileId in done_ob.json must be ignored; bare UUID kept; processing NEVER deleted
        self.assertEqual(FD.media_group_key("2025-01-01 Hello (1/2)"), ("20250101hello", 1, 2))
        self.assertNotEqual(FD.media_group_key("2025-01-01 Hello (1/2)"), FD.media_group_key("2025-01-01 Hello (2/2)"))

        copies = [
            {"title": "2025-01-01 Ep", "mid": "m-proc", "bare": False, "processing": True},
            {"title": "2025-01-01 Ep", "mid": "m-new-nocover", "bare": True, "processing": False},
            {"title": "2025-01-01 Ep", "mid": "m-old-good", "bare": False, "processing": False},
        ]
        keep = FD.choose_canonical_copy(copies, set())
        self.assertEqual(keep["mid"], "m-old-good", "Must keep oldest completed copy with cover")

        # Full run across main + fleet6591 verifying skipped_processing preserves last_scan_at
        with tempfile.TemporaryDirectory() as td:
            for sub in ("policies", "state", "trail", "podcast"):
                (Path(td) / sub).mkdir()
            (Path(td) / "policies/policies.json").write_text(json.dumps({
                "allocation": {"managed_accounts": ["main", "fleet6591"]},
                "pipeline": {"pits": [
                    {"family": "ob", "mode": "backlog"},
                    {"family": "newshow", "mode": "backlog"},
                ]},
            }), encoding="utf-8")
            (Path(td) / "state/channel_accounts.json").write_text(json.dumps({
                "channels": {"cid-m": {"acct": "main"}, "cid-f": {"acct": "fleet6591"}}
            }), encoding="utf-8")
            (Path(td) / "trail/ob_channels.json").write_text(json.dumps([{"cid": "cid-m", "name": "OB"}]), encoding="utf-8")
            (Path(td) / "trail/newshow_channels.json").write_text(json.dumps([{"cid": "cid-f", "name": "NS"}]), encoding="utf-8")

            deleted = []
            class FakeDedupCli:
                def __init__(self, acct): self.acct = acct
                def login(self, **kw): return "ck"
                def list_channel_media(self, cid, **kw):
                    return copies if cid == "cid-f" else [{"title": "2025-01-01 Unique", "mid": "u1", "bare": False, "processing": False}]
                def delete_private_media(self, mid):
                    deleted.append((self.acct, mid))
                    return True
                def close(self): pass

            pool = SS.AccountSessionPool(
                accts_state={"channels": {"cid-m": {"acct": "main"}, "cid-f": {"acct": "fleet6591"}}},
                client_factory=lambda acct, u, p, ck: FakeDedupCli(acct),
            )
            with mock.patch.dict(os.environ, {"SVC_USER": "u1", "SVC_USER__FLEET6591": "u2"}):
                rep = FD.run_fleet_dedup(dry_run=False, force=True, repo_root=td, pool=pool, send_ntfy=False)
            self.assertEqual(sorted(rep["accounts_scanned"]), ["fleet6591", "main"])
            self.assertEqual(deleted, [("fleet6591", "m-new-nocover")])
            self.assertEqual(rep["skipped_processing"], 1)
            st_after = json.loads((Path(td) / "state/fleet-dedup-state.json").read_text(encoding="utf-8"))
            self.assertNotIn("last_scan_at", st_after, "Skipped processing must not advance cooldown baseline")

    def test_patrol_day0_grace_and_p41_live_vs_shadow_vip_guard(self):
        # Day-0 48h grace period
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "state/ships").mkdir(parents=True)
            recent_iso = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - 3600))
            (Path(td) / "state/ships/fresh.json").write_text(json.dumps({"slug": "fresh", "generated_at": recent_iso}), encoding="utf-8")
            scope = {"group_to_fam": {"Fresh Show": "fresh"}}
            self.assertTrue(PT.is_in_day0_grace("Fresh Show", scope, repo_root=td))

            old_iso = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - 72 * 3600))
            (Path(td) / "state/ships/fresh.json").write_text(json.dumps({"slug": "fresh", "generated_at": old_iso}), encoding="utf-8")
            self.assertFalse(PT.is_in_day0_grace("Fresh Show", scope, repo_root=td))

        # P4.1 live vs shadow + VIP-only ai_subtitle_requeue
        writes = []
        class FakePatrolCli:
            def __init__(self, acct): self.acct = acct
            def update_private_channel(self, cid, name, desc, **kw):
                writes.append(("desc", self.acct, cid, desc))
                return True
            def add_channels_to_group(self, gid, cids):
                writes.append(("rebind", self.acct, gid, cids))
                return True

        pol = {"patrol": {"p41": {
            "live_actions": ["channel_desc_rewrite", "group_member_rebind"],
            "shadow_actions": ["episode_cover_repost", "ai_subtitle_requeue"],
            "max_heals_per_run": 10,
        }}}
        accts_st = {"accounts": {"main": {"vip": True}, "fleet6591": {"vip": False}}}
        scanned = {
            "On Being 001-100": (
                {"Id": "cid-ob", "Name": "On Being 001-100", "Description": "RSS 同步搬運"},
                2, [("m-cov", "Ep1", False), ("m-proc", "Ep2", True)], set(), "main",
                [{"mid": "m-cov", "processing": False}, {"mid": "m-proc", "processing": True}],
            ),
            "Fleet Show 001-100": (
                {"Id": "cid-fl", "Name": "Fleet Show 001-100", "Description": "Clean description here."},
                1, [], set(), "fleet6591",
                [{"mid": "m-fl", "processing": False}],
            ),
        }
        groups = {"On Being with Krista Tippett": {"Id": "gid-ob", "Name": "On Being with Krista Tippett", "TotalMediaCount": 0, "Description": "Valid desc"}}
        prev_gr = {"On Being with Krista Tippett": {"members": 1}}
        res = PT.plan_and_apply_p41(
            pol=pol,
            accts_state=accts_st,
            scanned_all=scanned,
            groups=groups,
            group_accts_map={"On Being with Krista Tippett": "main"},
            clients={"main": FakePatrolCli("main"), "fleet6591": FakePatrolCli("fleet6591")},
            prev_gr=prev_gr,
            patrol_write=True,
        )
        # Live writes: channel_desc_rewrite + group_member_rebind ONLY (never media shadow actions!)
        self.assertEqual(len(writes), 2)
        self.assertEqual(writes[0][0], "desc")
        self.assertNotIn("RSS", writes[0][3])
        self.assertEqual(writes[1][0], "rebind")
        # Shadow actions: episode_cover_repost (skipping m-proc!) + ai_subtitle_requeue for main ONLY
        shadow_acts = [(x["action"], x.get("acct"), x.get("mid")) for x in res["shadowed"]]
        self.assertIn(("episode_cover_repost", "main", "m-cov"), shadow_acts)
        self.assertNotIn(("episode_cover_repost", "main", "m-proc"), shadow_acts)
        self.assertIn(("ai_subtitle_requeue", "main", None), shadow_acts)
        self.assertFalse(any(x["action"] == "ai_subtitle_requeue" and x.get("acct") == "fleet6591" for x in res["shadowed"]))
        self.assertTrue(any(x["action"] == "ai_subtitle_requeue" and x.get("acct") == "fleet6591" and x["reason"] == "non_vip_excluded" for x in res["skipped"]))

    def test_shift_guard_sweep_8d_watchdog(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / ".github/workflows").mkdir(parents=True)
            (Path(td) / ".github/workflows/discover.yml").write_text("name: sweep\n", encoding="utf-8")
            stale_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 10 * 86400))
            calls = []

            def fake_gh(path, method="GET", **kw):
                calls.append((method, path))
                if method == "GET":
                    return _Resp(200, json_data={"workflow_runs": [
                        {"status": "completed", "conclusion": "success", "run_started_at": stale_iso, "created_at": stale_iso}
                    ]})
                return _Resp(204, "")

            with mock.patch.object(SG, "_REPO", td), \
                 mock.patch.object(SG, "gh", side_effect=fake_gh), \
                 mock.patch.object(SG._NTFY, "send"):
                ok, disp = SG.guard_sweep()
            self.assertTrue(ok)
            self.assertTrue(disp)
            self.assertEqual(calls[1][0], "POST")
            self.assertIn("discover.yml/dispatches", calls[1][1])

    def test_patrol_multi_account_ghost_group_cannot_clobber_owner_and_wiki_filter(self):
        # 1) Ghost OB group/channel on non-owning fleet6591 MUST NOT overwrite main's real OB group/channel
        scanned_all, groups, notes = {}, {}, []
        grp_accts = {"On Being with Krista Tippett": "main", "New Fleet Show": "fleet6591"}
        pref_accts = {"On Being": "main", "New Fleet": "fleet6591"}

        PT.merge_account_scan(
            "main",
            {"On Being 001-100": ({"Id": "cid-main-1"}, 100, [], set(), "main", [])},
            {"On Being with Krista Tippett": {"Id": "gid-main", "TotalMediaCount": 10}},
            scanned_all=scanned_all,
            groups=groups,
            grp_accts=grp_accts,
            prefix_accts=pref_accts,
            notes=notes,
        )
        PT.merge_account_scan(
            "fleet6591",
            {
                "On Being 001-100": ({"Id": "cid-ghost"}, 1, [], set(), "fleet6591", []),
                "New Fleet 001-100": ({"Id": "cid-fl-1"}, 50, [], set(), "fleet6591", []),
            },
            {
                "On Being with Krista Tippett": {"Id": "gid-ghost", "TotalMediaCount": 1},
                "New Fleet Show": {"Id": "gid-fl", "TotalMediaCount": 1},
            },
            scanned_all=scanned_all,
            groups=groups,
            grp_accts=grp_accts,
            prefix_accts=pref_accts,
            notes=notes,
        )
        self.assertEqual(groups["On Being with Krista Tippett"]["Id"], "gid-main")
        self.assertEqual(groups["On Being with Krista Tippett"]["TotalMediaCount"], 10)
        self.assertEqual(groups["New Fleet Show"]["Id"], "gid-fl")
        self.assertEqual(scanned_all["On Being 001-100"][0]["Id"], "cid-main-1")
        self.assertEqual(scanned_all["New Fleet 001-100"][0]["Id"], "cid-fl-1")
        self.assertTrue(any("忽略非主屬帳號 [fleet6591]" in x for x in notes))

        # 2) Wikipedia title relevance filter rejects unrelated podcasts like Short History -> The Rest Is History
        self.assertFalse(CE._wiki_title_relevant("The Rest Is History (podcast)", "Short History Of", "Noiser"))
        self.assertTrue(CE._wiki_title_relevant("The Rest Is History (podcast)", "The Rest Is History", "Goalhanger"))
        self.assertTrue(CE._wiki_title_relevant("Tim Harford", "Cautionary Tales", "Tim Harford"))

        # 3) GATE_NET_DEMO=1 MUST stay demo-only even when open_gate=True and autonomy='full'
        with tempfile.TemporaryDirectory() as td:
            old_cwd = os.getcwd()
            os.chdir(td)
            try:
                Path("policies").mkdir(parents=True)
                Path("state").mkdir(parents=True)
                pol = {
                    "allocation": {"managed_accounts": ["main", "fleet6591"], "account_series_caps": {"main": 6, "fleet6591": 6}, "account_max_buckets": 45},
                    "pipeline": {
                        "backlog_wip_limit": 0, "fleet_max_active_shows": 12, "monthly_pit_budget": 2,
                        "gate_autonomy": "full",
                        "steady_criteria": {"completion_target": 1.0, "audit_green_days": 7},
                        "pits": [{"family": "ob", "mode": "backlog", "prefix": "On Being", "search": "On Being"}],
                    },
                }
                Path("policies/policies.json").write_text(json.dumps(pol), encoding="utf-8")
                run_ok = {"verdict": "GREEN", "pits": [{"family": "ob", "completion": 1.0, "true_missing": 0, "follow_lag_days": 0.0, "source": "engine"}]}
                Path("state/patrol-state.json").write_text(json.dumps({"runs": [run_ok] * 8}), encoding="utf-8")
                Path("state/gate-state.json").write_text(json.dumps({"llm_calls": {"ym": "2026-12", "n": 10}, "approvals": []}), encoding="utf-8")
                fake_top = [{"itunes_id": 1537788786, "name": "The Rest Is History", "artist": "Goalhanger", "score": 102, "perennial": 15, "coverage_status": "incomplete_or_stale", "est_backfill_days": 2.5, "median_min": 60, "feed_url": "https://feeds.megaphone.fm/test"}]
                seen_demo_flags = []

                def fake_net_decide(pits, steady, top, p, gs, *, demo=False):
                    seen_demo_flags.append(demo)
                    return {"recommend": 1537788786, "valid": True, "confidence": "high", "model": "mock", "reasons": "ok", "risks": "", "done_when": "", "evidence": "", "short_name": "The Rest Is History", "slug": "rest_is_history", "ch_desc": "desc"}

                with mock.patch.object(GATE, "POL", "policies/policies.json"), \
                     mock.patch.object(GATE, "PSTATE", "state/patrol-state.json"), \
                     mock.patch.object(GATE, "GSTATE", "state/gate-state.json"), \
                     mock.patch.object(GATE, "eligible_top", return_value=fake_top), \
                     mock.patch.object(GATE, "net_decide", side_effect=fake_net_decide), \
                     mock.patch.object(GATE, "ntfy"), \
                     mock.patch.dict(os.environ, {"GATE_NET_DEMO": "1", "GEMINI_API_KEY": ""}):
                    GATE.main()

                self.assertEqual(seen_demo_flags, [True])
                self.assertFalse(Path("state/pit-work-order.json").exists())
                gs_after = json.loads(Path("state/gate-state.json").read_text(encoding="utf-8"))
                self.assertEqual(gs_after.get("approvals"), [])
                self.assertEqual(gs_after["llm_calls"]["n"], 10)
            finally:
                os.chdir(old_cwd)

    def test_p41_group_rebind_no_the_article_collision_and_post_verify(self):
        rebinds = []

        class FakeCli:
            def __init__(self):
                self.members = 0
            def add_channels_to_group(self, gid, cids):
                rebinds.append((gid, list(cids)))
                self.members = len(cids)
                return True
            def list_groups(self):
                return [{"Id": "gid-trih", "TotalMediaCount": self.members}]

        pol = {
            "pipeline": {"pits": [
                {"family": "rest_is_history", "prefix": "The Rest Is History", "search": "The Rest Is History"},
                {"family": "ancients", "prefix": "The Ancients", "search": "The Ancients"},
            ]},
            "patrol": {"p41": {
                "live_actions": ["group_member_rebind"],
                "shadow_actions": [],
                "max_heals_per_run": 10,
            }},
        }
        accts_st = {"accounts": {"fleet6591": {"vip": False}}}
        scanned = {
            "The Rest Is History 001-100": ({"Id": "cid-trih-1", "Name": "The Rest Is History 001-100", "Description": "History show"}, 100, [], set(), "fleet6591", []),
            "The Rest Is History 101-200": ({"Id": "cid-trih-2", "Name": "The Rest Is History 101-200", "Description": "History show"}, 50, [], set(), "fleet6591", []),
            "The Ancients 001-100": ({"Id": "cid-anc-1", "Name": "The Ancients 001-100", "Description": "Ancient history"}, 80, [], set(), "fleet6591", []),
        }
        groups = {
            "The Rest Is History": {"Id": "gid-trih", "Name": "The Rest Is History", "TotalMediaCount": 1, "Description": "Valid desc"},
        }
        prev_gr = {"The Rest Is History": {"members": 2}}
        res = PT.plan_and_apply_p41(
            pol=pol,
            accts_state=accts_st,
            scanned_all=scanned,
            groups=groups,
            group_accts_map={"The Rest Is History": "fleet6591"},
            clients={"fleet6591": FakeCli()},
            prev_gr=prev_gr,
            patrol_write=True,
        )
        self.assertEqual(rebinds, [("gid-trih", ["cid-trih-1", "cid-trih-2"])])
        self.assertEqual(res["executed_count"], 1)
        self.assertTrue(res["executed"][0]["verified"])
        # Also verify fallback matcher (without pits) does not collide on leading "The"
        self.assertFalse(PT._group_channel_matches("The Ancients 001-100", "The Rest Is History"))
        self.assertTrue(PT._group_channel_matches("The Rest Is History 001-100", "The Rest Is History"))

    def test_p41_ai_subtitle_requeue_edit_page_lrc_filter_and_live_batch(self):
        edit_calls = []
        batch_calls = []

        class FakeSubCli:
            def __init__(self, acct):
                self.acct = acct
            def get_edit_page(self, cid, mid):
                edit_calls.append((self.acct, cid, mid))
                if mid == "m-has-lrc":
                    return {"lrc": "[00:01.00]Hello world"}
                return {"lrc": ""}
            def batch_ai_subtitle(self, cid, mids):
                batch_calls.append((self.acct, cid, list(mids)))
                return True

        accts_st = {"accounts": {"main": {"vip": True}, "fleet6591": {"vip": False}}}
        scanned = {
            "Show Main 001-100": (
                {"Id": "cid-m", "Name": "Show Main 001-100", "Description": "Clean desc"},
                3, [], set(), "main",
                [
                    {"mid": "m-has-lrc", "processing": False},
                    {"mid": "m-empty-lrc", "processing": False},
                    {"mid": "m-proc", "processing": True},
                ],
            ),
            "Show Fleet 001-100": (
                {"Id": "cid-f", "Name": "Show Fleet 001-100", "Description": "Clean desc"},
                1, [], set(), "fleet6591",
                [{"mid": "m-fl", "processing": False}],
            ),
        }
        # 1) Shadow mode: only m-empty-lrc is flagged (m-has-lrc skipped, m-proc skipped, fleet6591 never inspected)
        pol_shadow = {"patrol": {"p41": {
            "live_actions": [], "shadow_actions": ["ai_subtitle_requeue"], "max_heals_per_run": 10,
        }}}
        res_s = PT.plan_and_apply_p41(
            pol=pol_shadow, accts_state=accts_st, scanned_all=scanned, groups={},
            group_accts_map={}, clients={"main": FakeSubCli("main"), "fleet6591": FakeSubCli("fleet6591")},
            prev_gr={}, patrol_write=True,
        )
        self.assertEqual(len(res_s["shadowed"]), 1)
        self.assertEqual(res_s["shadowed"][0]["missing_mids"], ["m-empty-lrc"])
        self.assertEqual(res_s["shadowed"][0]["eligible_count"], 1)
        self.assertEqual(batch_calls, [])
        self.assertFalse(any(a == "fleet6591" for a, _, _ in edit_calls))

        # 2) Live mode (zero-code switch via policies.json): calls batch_ai_subtitle ONLY on missing VIP mid
        pol_live = {"patrol": {"p41": {
            "live_actions": ["ai_subtitle_requeue"], "shadow_actions": [], "max_heals_per_run": 10,
        }}}
        res_l = PT.plan_and_apply_p41(
            pol=pol_live, accts_state=accts_st, scanned_all=scanned, groups={},
            group_accts_map={}, clients={"main": FakeSubCli("main"), "fleet6591": FakeSubCli("fleet6591")},
            prev_gr={}, patrol_write=True,
        )
        self.assertEqual(batch_calls, [("main", "cid-m", ["m-empty-lrc"])])
        self.assertEqual(res_l["executed_count"], 1)
        self.assertTrue(res_l["executed"][0]["ok"])

    def test_ob_channel_id_pre_aligns_anchored_account_before_main_lookup(self):
        import ob_update as OB
        switched = []
        queried_on = []

        def fake_ensure_acct(acct):
            switched.append(acct)
            OB._SESS_ACCT[0] = acct
            return acct

        def fake_req(method, url, **kw):
            queried_on.append((OB._SESS_ACCT[0], method, url))
            if "GetPrivateChannels" in url:
                if OB._SESS_ACCT[0] == "main":
                    return _Resp(200, json_data={"channelList": {"UploadedChannels": [
                        {"Id": "cid-wrong-main", "Name": "Anchored Show"}
                    ]}})
                return _Resp(200, json_data={"channelList": {"UploadedChannels": [
                    {"Id": "cid-right-fleet", "Name": "Anchored Show"}
                ]}})
            return _Resp(200, '{"success":true}')

        with tempfile.TemporaryDirectory() as td:
            chf = os.path.join(td, "ch.json")
            old_acct = OB._SESS_ACCT[0]
            OB._SESS_ACCT[0] = "main"
            try:
                with mock.patch.dict(os.environ, {"OB_CID": ""}), \
                     mock.patch.object(OB, "CHFILE", chf), \
                     mock.patch.object(OB, "SERIES_NAME", "Anchored Show"), \
                     mock.patch.object(OB, "CH_NAME_CANDS", ["Anchored Show"]), \
                     mock.patch.object(OB.AL, "series_anchor_of", return_value="fleet6591"), \
                     mock.patch.object(OB, "ensure_acct", side_effect=fake_ensure_acct), \
                     mock.patch.object(OB, "req", side_effect=fake_req):
                    got_cid = OB.channel_id()
            finally:
                OB._SESS_ACCT[0] = old_acct

        self.assertEqual(switched, ["fleet6591"])
        self.assertEqual(got_cid, "cid-right-fleet")
        self.assertEqual(queried_on[0][0], "fleet6591", "Must switch to anchored fleet6591 BEFORE querying GetPrivateChannels")

    def test_media_core_update_and_batch_ai_subtitle_contract(self):
        cli = MC.MediaClient(cookie="EudicWebSession=ok")
        calls = []

        def fake_req(method, url, data=None, **kw):
            calls.append((method, url, data))
            if "BatchAiSubtitle" in url:
                return _Resp(200, '{"success":true}')
            # First call returns HTML error page (must reject!), second returns valid JSON
            if isinstance(data, dict) and "channelId" in data:
                return _Resp(200, "<html>error</html>")
            return _Resp(200, '{"success":true}')

        with mock.patch.object(cli, "req", side_effect=fake_req):
            ok_upd = cli.update_private_channel("cid-1", "Name", "Desc", thumb=None)
            ok_sub = cli.batch_ai_subtitle("cid-1", ["m1", "m2"])
        self.assertTrue(ok_upd)
        self.assertTrue(ok_sub)
        sub_call = [c for c in calls if "BatchAiSubtitle" in c[1]][0]
        self.assertEqual(sub_call[2], {"mediaIds[]": ["m1", "m2"], "channelId": "cid-1"})

    def test_fleet_dedup_respects_series_anchor_without_sidecar_acct(self):
        with tempfile.TemporaryDirectory() as td:
            for sub in ("policies", "state", "trail", "podcast"):
                (Path(td) / sub).mkdir()
            (Path(td) / "policies/policies.json").write_text(json.dumps({
                "allocation": {
                    "managed_accounts": ["main", "fleet6591"],
                    "series_anchor": {"Anchored Main Show": "main"},
                },
                "pipeline": {"pits": [{"family": "amshow", "search": "Anchored Main Show", "mode": "backlog"}]},
            }), encoding="utf-8")
            (Path(td) / "state/channel_accounts.json").write_text(json.dumps({"channels": {}}), encoding="utf-8")
            (Path(td) / "podcast/amshow_onboard.json").write_text(json.dumps({"slug": "amshow", "name": "Anchored Main Show", "assigned_acct": ""}), encoding="utf-8")
            (Path(td) / "trail/amshow_channels.json").write_text(json.dumps([{"cid": "cid-am", "name": "Anchored Main Show"}]), encoding="utf-8")
            targets = FD.discover_fleet_targets(repo_root=td)
            self.assertEqual(len(targets), 1)
            self.assertEqual(targets[0]["acct"], "main")

    def test_wiki_relevance_rejects_dota_for_the_ancients_and_unrelated_domains(self):
        # Single-token show "The Ancients" must NEVER match "Defense of the Ancients" (DotA)
        self.assertFalse(CE._wiki_title_relevant("Defense of the Ancients", "The Ancients", "History Hit"))
        self.assertFalse(CE._wiki_title_relevant("The Ancients (video game)", "The Ancients", "History Hit"))
        self.assertTrue(CE._wiki_title_relevant("The Ancients (podcast)", "The Ancients", "History Hit"))
        # Host name inside show title still matches (contiguous phrase inside target)
        self.assertTrue(CE._wiki_title_relevant("Dan Snow", "Dan Snow's History Hit", "History Hit"))
        self.assertTrue(CE._wiki_title_relevant("Tim Harford", "Cautionary Tales with Tim Harford", "Pushkin"))
        # Summary-level unrelated domain guard
        def fake_get(url, timeout=15):
            if "w/api.php" in url:
                return 200, json.dumps({"query": {"search": [{"title": "The Ancients"}]}})
            return 200, json.dumps({
                "title": "The Ancients",
                "description": "2020 video game",
                "extract": "The Ancients is a multiplayer online video game.",
            })
        self.assertEqual(CE.fetch_wikipedia_summary("The Ancients", artist="History Hit", http_get=fake_get), {})

    def test_patrol_yml_keep_stages_context_uses_autostash_and_passes_acct_env_to_gate(self):
        yml = (ROOT / ".github/workflows/patrol.yml").read_text(encoding="utf-8")
        self.assertIn("state/candidate_context.json", yml)
        self.assertIn("git pull --rebase --autostash origin main", yml)
        gate_blk = yml.split("- name: gate", 1)[1].split("- name: auto-onboard", 1)[0]
        self.assertIn("GH_TOKEN:", gate_blk)
        self.assertIn("SVC_USER__FLEET6591:", gate_blk)

    def test_ob_update_rss_items_attrs_single_quotes_naive_utc_and_bad_date_isolation(self):
        import ob_update as OB
        sample_xml = """<?xml version="1.0"?>
        <rss><channel>
          <item xml:lang="en">
            <title type="text">Ep 1 Megaphone Naive</title>
            <pubDate>Thu, 10 Dec 2026 00:05:00 -0000</pubDate>
            <enclosure url='https://cdn.example/ep1.mp3' type='audio/mpeg'/>
            <guid>g1</guid>
          </item>
          <item>
            <title><![CDATA[Ep 2 Aware]]></title>
            <pubDate>Fri, 11 Dec 2026 01:00:00 +0000</pubDate>
            <enclosure url="https://cdn.example/ep2.mp3" type="audio/mpeg"/>
            <guid>g2</guid>
          </item>
          <item>
            <title>Ep 3 Bad Date</title>
            <pubDate>not-a-valid-rfc2822-date</pubDate>
            <enclosure url="https://cdn.example/ep3.mp3" type="audio/mpeg"/>
            <guid>g3</guid>
          </item>
        </channel></rss>"""
        with mock.patch.object(OB, "retry", return_value=_Resp(200, sample_xml)):
            items = OB.rss_items()
        self.assertEqual(len(items), 2)
        self.assertTrue(all(it["date"].tzinfo is not None for it in items))
        ordered = sorted(items, key=lambda x: x["date"])
        self.assertEqual([x["guid"] for x in ordered], ["g1", "g2"])

    def test_ob_update_routed_acct_never_grandfathers_anchored_fleet_to_main(self):
        import ob_update as OB
        seen_current = []
        switched = []

        def fake_resolve(cid, current=None, source=""):
            seen_current.append(current)
            return current

        def fake_ensure(acct):
            switched.append(acct)
            OB._SESS_ACCT[0] = acct
            return acct

        old_acct = OB._SESS_ACCT[0]
        OB._SESS_ACCT[0] = "main"
        try:
            with mock.patch.object(OB, "SERIES_NAME", "Anchored Fleet Show"), \
                 mock.patch.object(OB.AL, "series_anchor_of", return_value="fleet6591"), \
                 mock.patch.object(OB.AL, "resolve", side_effect=fake_resolve), \
                 mock.patch.object(OB, "ensure_acct", side_effect=fake_ensure):
                res = OB.routed_acct("cid-fleet-1", source="afshow")
        finally:
            OB._SESS_ACCT[0] = old_acct

        self.assertEqual(seen_current, ["fleet6591"], "Must NEVER pass current='main' for a fleet6591-anchored show")
        self.assertEqual(res, "fleet6591")
        self.assertEqual(switched, ["fleet6591"])

    def test_onboard_scaffolder_renames_ob_repair_and_verify_checks_in_memory_files(self):
        import onboard_podcast as OP
        T = {
            "slug": "canary_hist", "slugu": "CANARY_HIST",
            "name": "Canary History", "short": "Canary History",
            "short_l": "canary history", "rss": "https://example.com/feed.xml",
            "desc": "Canary History deep dive.", "assigned_acct": "fleet6591",
            "mode": "routines", "sha": "abc123456789", "slot": 1,
        }
        eng = OP.transform_engine(OP.read(str(ROOT / "podcast/ob_update.py")), T)
        self.assertNotIn("ob_repair", eng)
        self.assertIn("canary_hist_repair.json", eng)
        self.assertNotIn("ob_ffmpeg", eng)
        self.assertIn("canary_hist_ffmpeg", eng)
        # verify() must catch undefined name in in-memory files WITHOUT touching disk
        broken = {"podcast/canary_hist_update.py": "def main():\n    return UNDEFINED_BOOM_VAR\ndef emit_pit(): pass\n"}
        with self.assertRaises(SystemExit) as cm:
            OP.verify(T, broken)
        self.assertEqual(cm.exception.code, 1)

    def test_patrol_recognizes_anchored_and_short_name_fallback_groups(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "trail").mkdir()
            (Path(td) / "trail/betwixt_group.json").write_text(
                json.dumps({"gid": "gid-bx", "name": "Betwixt The Sheets"}), encoding="utf-8"
            )
            pol = {"pipeline": {"pits": [{
                "family": "betwixt",
                "prefix": "Betwixt The Sheets",
                "search": "Betwixt The Sheets: The History of Sex, Scandal & Society",
                "mode": "backlog",
            }]}}
            scope = PT.active_scope(pol, repo_root=td)

            class FakeCli:
                def list_channels(self):
                    return [{"Id": "c1", "Name": "Betwixt The Sheets"}]
                def list_groups(self):
                    return [{"Id": "gid-bx", "Name": "Betwixt The Sheets", "TotalMediaCount": 1}]

            ships, groups = PT.ships_and_groups(FakeCli(), scope)
            self.assertIn("Betwixt The Sheets", ships)
            self.assertIn("Betwixt The Sheets: The History of Sex, Scandal & Society", groups)
            self.assertEqual(groups["Betwixt The Sheets: The History of Sex, Scandal & Society"]["Id"], "gid-bx")

    def test_account_alloc_persists_series_anchor_and_counts_remote_patrol_backfills(self):
        pol = json.loads((ROOT / "policies/policies.json").read_text(encoding="utf-8"))
        st = {"accounts": {"main": {"vip": True}, "fleet6591": {"vip": False}}, "channels": {}, "series_anchor": {}}
        with tempfile.TemporaryDirectory() as td:
            for sub in ("policies", "state", "trail"):
                (Path(td) / sub).mkdir()
            (Path(td) / "policies/policies.json").write_text(json.dumps(pol), encoding="utf-8")
            (Path(td) / "state/channel_accounts.json").write_text(json.dumps(st), encoding="utf-8")
            (Path(td) / "state/fleet.json").write_text(json.dumps({"fleet": []}), encoding="utf-8")
            (Path(td) / "state/patrol-state.json").write_text(json.dumps({
                "runs": [{"pits": [{"family": "tff", "true_missing": 4}]}]
            }), encoding="utf-8")

            ml = AL.managed_fleet_load(policies=pol, state=st, repo_root=td)
            self.assertGreaterEqual(ml["main"]["active_backfills"], 1, "Remote tff backfill in patrol-state must count")

            acct, _ = AL.assign_new_dynamic("Persisted Anchor Show", {"median_min": 50}, policies=pol, state=st, persist=True, repo_root=td)
            self.assertEqual(acct, "fleet6591")
            saved_ca = json.loads((Path(td) / "state/channel_accounts.json").read_text(encoding="utf-8"))
            self.assertEqual(saved_ca["series_anchor"].get("Persisted Anchor Show"), "fleet6591")

    def test_retire_podcast_clears_matching_unconsumed_work_order(self):
        with tempfile.TemporaryDirectory() as td:
            for sub in ("policies", "state", "podcast", "state/ships"):
                (Path(td) / sub).mkdir(parents=True)
            (Path(td) / "policies/policies.json").write_text(json.dumps({
                "pipeline": {"pits": [{"family": "demo_ret", "prefix": "Demo Ret", "search": "Demo Ret Show", "mode": "backlog"}]}
            }), encoding="utf-8")
            (Path(td) / "state/pit-work-order.json").write_text(json.dumps({
                "v": 2, "slug": "demo_ret", "name": "Demo Ret Show", "feed_url": "https://example.com/rss"
            }), encoding="utf-8")
            res = RP.retire_podcast("demo_ret", "not evergreen", repo_root=td, send_ntfy=False)
            self.assertTrue(res["work_order_cleared"])
            wo = json.loads((Path(td) / "state/pit-work-order.json").read_text(encoding="utf-8"))
            self.assertEqual((wo.get("consumed") or {}).get("skip"), "retired")

    def test_gate_net_call_falls_back_to_selection_chain_on_429(self):
        tried = []

        def fake_llm_call(key, model, prompt, probe=False, node="llm", schema=None):
            tried.append(model)
            if model == "gemini-4-hydrogen":
                return False, "http429"
            return True, json.dumps({"veto": False, "fatal_risks": "none", "hardening": "ok"})

        gs = {}
        with mock.patch.object(GATE.GS, "selection_chain", return_value=["gemini-4-hydrogen", "gemini-3.6-flash"]), \
             mock.patch.object(GATE, "_llm_call", side_effect=fake_llm_call), \
             mock.patch.object(GATE.time, "sleep"):
            res = GATE._net_call("k", "gemini-4-hydrogen", "prompt", "N3_redteam", gs, demo=True)
        self.assertEqual(res, {"veto": False, "fatal_risks": "none", "hardening": "ok"})
        # Decision 1A: fast-skip HTTP 429 immediately to next model in selection_chain() without retrying same model
        self.assertEqual(tried, ["gemini-4-hydrogen", "gemini-3.6-flash"])


if __name__ == "__main__":
    unittest.main()
