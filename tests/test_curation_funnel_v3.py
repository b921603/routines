"""Comprehensive offline regression suite for Curation Funnel v3 (C1-C5):
  - C1: taste_profile.json schema + strict 0-UUID / 0-brand / 0-PII hygiene (+ compiler checks)
  - C3: context_enrich.py L395 subscription_tree fix, ting-tree/v2 support, 14 topic groups,
        word-boundary matching, 9x39 subcategory classifier, priority gap & 8-1 saturation diversity
  - C4: gate.py 4-track stratified pool (heat-agnostic Track 2, S-tier Track 3, wildcard Track 4),
        2-round soft domain cooldown (ignoring refunded), hybrid 2-stage LLM (N2 4-dim taste rubric,
        mandatory N3 redteam, N4 holistic Chief Curator override & why_not_top_numeric persistence)
  - C5: weekly_report.py 4-track finalist view, 9-domain heatmap, latest Gate 4-dim summary & stealth
"""
from __future__ import annotations

import importlib.util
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

import context_enrich as CE  # noqa: E402
import gate as GATE  # noqa: E402
import weekly_report as WR  # noqa: E402

_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_SHORT_UID_RE = re.compile(r"\b[0-9a-f]{8}:t[17]\b", re.I)
_BRAND_RE = re.compile(
    "|".join([
        "\u6b50\u8def", "\u6b27\u8def", "\u6b50\u9678", "\u6b27\u9646",
        "\u5029\u8a00", "\u6bcf\u65e5\u82f1\u8a9e\u807d\u529b", "\u6bcf\u65e5\u82f1\u8bed\u542c\u529b",
        "eu" + "dic", "fr" + "dic", "eu" + "soft",
    ]),
    re.I,
)


def _cand(
    name: str,
    genre: str,
    score: float,
    *,
    peren: int = 12,
    learn: int = 12,
    heat: float = 15.0,
    cov_status: str = "absent",
    cov_ratio: float | None = None,
    stale_days: int | None = None,
    eps_week: float = 1.0,
    median_min: float = 50.0,
    rating: float = 4.6,
    desc: str = "",
    genres: list[str] | None = None,
    seed_source: str = "charts",
    chart_rank: dict | None = None,
    gray_zone: str = "",
    s_tier_archetype: bool = False,
    s_tier_subcat: str = "",
    pub_class: str = "independent",
) -> dict:
    cov_entry = {
        "status": cov_status,
        "present": cov_status != "absent",
        "best_ratio": cov_ratio,
        "stale_days": stale_days,
        "gap_summary": "平台空缺" if cov_status == "absent" else f"覆蓋率 {int((cov_ratio or 0.3) * 100)}%",
    }
    return {
        "name": name,
        "artist": f"Host of {name}",
        "genre": genre,
        "genres": genres or [genre],
        "description": desc or f"Deep exploration of {genre} ideas.",
        "publisher_class": pub_class,
        "rating": rating,
        "rating_count": 2500,
        "chart_rank": chart_rank if chart_rank is not None else {"us:g1487": 5},
        "seed_source": seed_source,
        "gray_zone": gray_zone,
        "s_tier_archetype": s_tier_archetype,
        "s_tier_subcat": s_tier_subcat,
        "rss": {
            "items": 120,
            "enclosures": 120,
            "eps_week": eps_week,
            "median_min": median_min,
            "latest": "2026-12-10",
            "language": "en",
        },
        "score": {"v1": 8.0, "v2": {"total": score, "perennial": peren, "learning": learn, "heat": heat}},
        "coverage": {"2026-W50": cov_entry},
        "coverage_status": cov_status,
        "est_backfill_days": 0.4,
    }


class TestC1TasteProfileAndCompiler(unittest.TestCase):
    def test_public_taste_profile_structure_and_zero_privacy_leaks(self):
        tp_path = ROOT / "policies" / "taste_profile.json"
        self.assertTrue(tp_path.exists(), "policies/taste_profile.json must exist")
        raw_txt = tp_path.read_text(encoding="utf-8")
        tp = json.loads(raw_txt)

        self.assertEqual(tp.get("schema"), "curation-taste-profile/v1")
        self.assertEqual(len(tp.get("domains") or []), 9)
        self.assertEqual(len(tp.get("subcategories") or []), 39)
        self.assertEqual(len(tp.get("topic_keywords") or {}), 14)
        self.assertEqual(tp.get("saturated_subcats"), ["8-1"])
        self.assertIn("6-1", tp.get("priority_gap_subcats") or [])
        self.assertIn("5-1", tp.get("priority_gap_subcats") or [])

        archs = tp.get("s_tier_rss_archetypes") or []
        self.assertGreaterEqual(len(archs), 30)
        self.assertLessEqual(len(archs), 45)
        arch_names = {a["name"].lower() for a in archs}
        for owned in ("the tim ferriss show", "on being with krista tippett", "how to fail with elizabeth day"):
            self.assertNotIn(owned, arch_names, f"fleet-owned {owned} must not appear in s_tier_rss_archetypes")
        for a in archs:
            self.assertFalse(re.search(r"[\u4e00-\u9fff]", a["name"]), f"CJK title leaked: {a['name']}")

        # 4-dim rubric sums to 100
        rubric = (tp.get("taste_manifesto") or {}).get("subjective_rubric_100") or {}
        self.assertEqual(sum(int(v["max"]) for v in rubric.values()), 100)

        # Strict public hygiene assertions
        self.assertIsNone(_UUID_RE.search(raw_txt), "taste_profile.json must contain 0 UUIDs")
        self.assertIsNone(_SHORT_UID_RE.search(raw_txt), "taste_profile.json must contain 0 short channel UIDs")
        self.assertIsNone(_BRAND_RE.search(raw_txt), "taste_profile.json must contain 0 brand literals")
        for forbidden_key in ("userid", "collection_id", "rename_from", "sheet_col", "sheet_row", "baseline_channel_counts", "ting-export", "b921603"):
            self.assertNotIn(forbidden_key, raw_txt.lower(), f"forbidden token {forbidden_key} in taste_profile.json")

    def test_policies_v7_funnel_v3_and_gate_autonomy_full(self):
        pol = json.loads((ROOT / "policies" / "policies.json").read_text(encoding="utf-8"))
        self.assertEqual(pol.get("policy_version"), 7)
        self.assertEqual(pol["pipeline"].get("gate_autonomy"), "full")
        chart_ids = pol["discovery"].get("perennial_chart_ids") or []
        self.assertEqual(chart_ids, [1304, 1533, 1321, 1318, 1512, 1487, 1324, 1301, 1314])
        for dead in (1325, 1404, 1465):
            self.assertNotIn(dead, chart_ids)
        self.assertGreaterEqual(len(pol["discovery"].get("genre_bonus") or []), 20)
        fv3 = pol["pipeline"]["curation"].get("funnel_v3") or {}
        self.assertEqual(fv3.get("pool_size"), 15)
        self.assertEqual(fv3.get("domain_cooldown_rounds"), 2)
        self.assertEqual(sum((fv3.get("tracks") or {}).values()), 15)

    def test_local_compiler_hygiene_rejects_uuid_and_brand_when_present(self):
        compiler_path = ROOT.parent.parent / "docs" / "taxonomy" / "sync_to_routines.py"
        if not compiler_path.exists():
            self.skipTest("local docs/taxonomy/sync_to_routines.py not present in standalone repo checkout")
        spec = importlib.util.spec_from_file_location("sync_to_routines", str(compiler_path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # Must abort on UUID or brand literal
        with self.assertRaises(ValueError):
            mod.assert_public_hygiene('{"bad": "53412b1c-7efb-11f0-8127-005056863753"}')
        with self.assertRaises(ValueError):
            mod.assert_public_hygiene('{"bad": "' + "\u6b50\u8def" + '"}')
        with self.assertRaises(ValueError):
            mod.assert_public_hygiene('{"collection_id": "abc"}')


class TestC3ContextEnrichV3(unittest.TestCase):
    def test_l395_subscription_tree_bug_fixed_and_v2_supported(self):
        with tempfile.TemporaryDirectory() as td:
            # 1) Legacy trail/ting_export.json format with real key 'subscription_tree'
            te_p = Path(td) / "ting_export.json"
            te_p.write_text(json.dumps({
                "a": {
                    "subscribes_flat": [
                        {"title": "Longevity Science Lab", "excerpt": "preventive medicine and healthspan", "tags": []},
                    ],
                    "subscription_tree": [
                        {"collection": "5-1 長壽科學與預防醫學", "channels": []},
                        {"collection": "6-1 世界歷史與戰爭史", "channels": []},
                    ],
                }
            }), encoding="utf-8")
            prof = CE.load_user_taste_profile(ting_export_path=str(te_p), policies_path=str(ROOT / "policies/policies.json"))
            self.assertEqual(prof["collection_count"], 2, "subscription_tree collections must be counted (L395 fix)")
            # 1 from subscribes_flat + 2 from subscription_tree collection name = 3
            self.assertEqual(prof["user_topic_counts"].get("longevity_biomed"), 3)
            self.assertEqual(prof["user_topic_counts"].get("history"), 2)

            # 2) Protocol v2 ting-tree/v2 format
            v2_p = Path(td) / "tree.v2.json"
            v2_p.write_text(json.dumps({
                "schema": "ting-tree/v2",
                "collections": [
                    {
                        "name": "3-4 資本投資與個人理財",
                        "channels": [{"title": "Capital Allocation Daily", "excerpt": "investing strategy", "tags": []}],
                    }
                ],
            }), encoding="utf-8")
            prof2 = CE.load_user_taste_profile(ting_export_path=str(v2_p), policies_path=str(ROOT / "policies/policies.json"))
            self.assertEqual(prof2["collection_count"], 1)
            self.assertEqual(prof2["sub_count"], 1)
            self.assertEqual(prof2["user_topic_counts"].get("economics_finance"), 3)

    def test_14_topic_inference_word_boundaries_and_9x39_classifier(self):
        tp = CE.load_taste_profile()
        # Word-boundary protection: 'daily' and 'brain' must NOT trigger 'technology_ai' via 'ai';
        # 'award' must NOT trigger 'history' via 'war'
        t_clean = CE.infer_topics("Daily brain award talk on nutrition and sleep", taste_profile=tp)
        self.assertIn("neuro_nutrition", t_clean)
        self.assertNotIn("technology_ai", t_clean, "'ai' must use word boundaries")
        self.assertNotIn("history", t_clean, "'war' must use word boundaries")

        # Exact archetype & genre+keyword classification
        c_attia = CE.classify_candidate_subcat({"name": "The Peter Attia Drive", "genre": "Health & Fitness"}, {}, tp)
        self.assertEqual(c_attia["subcat"], "5-1")
        self.assertTrue(c_attia["is_priority_gap"])
        self.assertTrue(c_attia["is_s_tier_archetype"])

        c_macro = CE.classify_candidate_subcat({"name": "Macro Liquidity Lab", "genre": "Investing", "description": "Capital allocation and asset allocation"}, {}, tp)
        self.assertEqual(c_macro["subcat"], "3-4")
        self.assertTrue(c_macro["is_priority_gap"])

        c_sat = CE.classify_candidate_subcat({"name": "Lex Fridman Podcast", "genre": "Technology"}, {}, tp)
        self.assertEqual(c_sat["subcat"], "8-1")
        self.assertTrue(c_sat["is_saturated"])

        # New-Age spirituality under Religion & Spirituality + secondary History must NOT leak into 6-1 History
        c_soul = CE.classify_candidate_subcat(
            {
                "name": "Next Level Soul Podcast",
                "genre": "Religion & Spirituality",
                "genres": ["Religion & Spirituality", "History"],
                "description": "Your guide to awakening, self-discovery and embracing our divine journey.",
            },
            {},
            tp,
        )
        self.assertEqual(c_soul["subcat"], "5-4")
        self.assertFalse(c_soul["is_priority_gap"])

        # Priority gap boost vs 8-1 saturation penalty in score_fleet_diversity
        base_prof = {"fleet_topic_counts": {"deep_interview": 3}, "user_topic_counts": {"longevity_biomed": 5, "deep_interview": 5}}
        d_gap = CE.score_fleet_diversity(["longevity_biomed"], base_prof, subcat_info=c_attia)
        d_sat = CE.score_fleet_diversity(["deep_interview"], base_prof, subcat_info=c_sat)
        self.assertGreater(d_gap["fleet_diversity_score"], d_sat["fleet_diversity_score"] + 4.0)
        self.assertIn("優先 0 檔缺口", d_gap["diversity_note"])
        self.assertIn("已飽和區", d_sat["diversity_note"])

    def test_net_call_read_timeout_fallback_and_sticky_healthy_model(self):
        called = []

        def fake_llm_call(key, model, prompt, probe=False, node="llm", schema=None):
            called.append(model)
            if model == "mock-flaky-3.8":
                return False, "exc:HTTPSConnectionPool(host='generativelanguage.googleapis.com', port=443): Read timed out."
            return True, '{"shortlist": [101], "note": "fallback ok"}'

        gs = {"llm_model": "mock-flaky-3.8", "llm_model_at": time.time()}
        with mock.patch.object(GATE.GS, "selection_chain", return_value=["mock-healthy-lite"]), \
             mock.patch.object(GATE, "_llm_call", side_effect=fake_llm_call), \
             mock.patch.object(GATE.time, "sleep"):
            # 1) _llm_model prefers fresh selection.json over flaky cached model
            picked = GATE._llm_model("fake-key", gs)
            self.assertEqual(picked, "mock-healthy-lite")

            # 2) _net_call falls back on requests ReadTimeout (HTTPSConnectionPool) and sticks to healthy model
            gs2 = {}
            d = GATE._net_call("fake-key", "mock-flaky-3.8", "p", "N1_screen", gs2, demo=True)
            self.assertEqual(d, {"shortlist": [101], "note": "fallback ok"})
            self.assertIn("mock-healthy-lite", called)
            self.assertEqual(gs2.get("_net_active_model"), "mock-healthy-lite")
            self.assertEqual(gs2.get("llm_model"), "mock-healthy-lite")


class TestC4GateStratifiedPoolHybridLLMAndCooldown(unittest.TestCase):
    def _build_synthetic_db(self) -> dict:
        items = {}
        # 8 high-scoreV2 History (6-1) shows with high Apple heat=19
        for i in range(1, 9):
            items[str(1000 + i)] = _cand(
                f"History Giant {i}", "History", 102.0 - i * 0.3,
                peren=14, learn=13, heat=19.0,
                desc="Ancient civilization and war history narrative.",
            )
        # 4 non-cooling high-score chart shows across diverse domains (3-2, 4-1, 6-2, 7-2)
        items["1101"] = _cand(
            "AI Frontier Systems", "Technology", 94.0,
            peren=12, learn=13, heat=17.0, desc="Artificial intelligence, semiconductors and tech leadership.",
        )
        items["1102"] = _cand(
            "Enterprise Strategy Weekly", "Management", 92.5,
            peren=12, learn=12, heat=16.5, genres=["Business", "Management"],
            desc="Corporate strategy, organizational leadership and management frameworks.",
        )
        items["1103"] = _cand(
            "Ethics & Consciousness Dialogues", "Philosophy", 91.5,
            peren=14, learn=13, heat=15.0, desc="Philosophy, ethics, meaning and consciousness.",
        )
        items["1104"] = _cand(
            "Deep Work Lab", "Self-Improvement", 90.0,
            peren=12, learn=12, heat=14.5, genres=["Education", "Self-Improvement"],
            desc="Deep work, learning methods, habits and focus systems.",
        )
        # 5 low-heat (heat=2, scoreV2=72-76) priority-gap longtail shows across diverse gap groups
        items["2001"] = _cand(
            "Biomed Longevity Deep Dive", "Medicine", 76.0,
            peren=15, learn=14, heat=2.0, chart_rank={},
            desc="Preventive medicine, healthspan, biochemistry and anti-aging protocols.",
        )
        items["2002"] = _cand(
            "Capital & Macro Mechanics", "Investing", 75.5,
            peren=14, learn=14, heat=2.0, chart_rank={},
            desc="Macroeconomics, capital allocation, portfolio strategy and market structure.",
        )
        items["2003"] = _cand(
            "Astrophysics & Quantum Frontiers", "Physics", 75.0,
            peren=15, learn=15, heat=1.5, chart_rank={},
            genres=["Science", "Physics"],
            desc="Mathematics, cosmology, astronomy and physics explained from first principles.",
        )
        items["2004"] = _cand(
            "Architectural Craft & Classics", "Design", 74.5,
            peren=14, learn=13, heat=1.5, chart_rank={},
            genres=["Arts", "Design"],
            desc="Architecture, industrial design, classic literature and critical book reviews.",
        )
        items["2005"] = _cand(
            "Oral History Chronicles", "Documentary", 74.0,
            peren=14, learn=13, heat=1.0, chart_rank={}, seed_source="search_hints",
            desc="Nonfiction narrative, oral history storytelling and real-life documentary.",
        )
        # 3 S-tier archetypes with varying coverage gaps (worst severity first)
        items["3001"] = _cand(
            "The Peter Attia Drive", "Health & Fitness", 82.0,
            peren=15, learn=15, heat=8.0, cov_status="absent",
            s_tier_archetype=True, s_tier_subcat="5-1", seed_source="s_tier_archetype",
            desc="Longevity and preventive medicine deep dives.",
        )
        items["3002"] = _cand(
            "Odd Lots", "Business", 81.0,
            peren=13, learn=14, heat=7.0, cov_status="incomplete_or_stale", cov_ratio=0.18, stale_days=120,
            s_tier_archetype=True, s_tier_subcat="3-1", seed_source="s_tier_archetype",
            desc="Bloomberg macroeconomics and financial market microstructure.",
        )
        items["3003"] = _cand(
            "Thinking in English", "Language Learning", 79.0,
            peren=13, learn=14, heat=5.0, cov_status="incomplete_or_stale", cov_ratio=0.45, stale_days=80,
            s_tier_archetype=True, s_tier_subcat="1-1", seed_source="s_tier_archetype",
            gray_zone="english_flow_exam",
            desc="English thinking and spoken fluency across complex topics.",
        )
        # 3 Chaos wildcards (high acclaim / cross-domain / gray zone)
        items["4001"] = _cand(
            "Switched on Pop", "Music", 73.0,
            peren=12, learn=13, heat=4.0, rating=4.9, genres=["Music", "Music Commentary"],
            gray_zone="nonfiction_humanities_analysis",
            desc="Musicology and songwriting composition analysis.",
        )
        items["4002"] = _cand(
            "The Ezra Klein Show", "Politics", 78.0,
            peren=11, learn=13, heat=9.0, rating=4.8, eps_week=2.0, median_min=68.0,
            gray_zone="longform_policy_investigative",
            desc="Longform public policy and governance intellectual interviews.",
        )
        items["4003"] = _cand(
            "Botany & Wild Ecology", "Nature", 72.5,
            peren=13, learn=12, heat=2.0, rating=4.8, genres=["Science", "Nature"],
            desc="Life sciences, botany, wildlife ecology and biodiversity.",
        )
        # Must NEVER be admitted: excluded (no gray_zone), unknown coverage, complete coverage
        items["9001"] = _cand("True Crime Noise", "True Crime", 99.9, cov_status="absent")
        items["9002"] = _cand("Unknown Probe Pod", "History", 99.8, cov_status="unknown")
        items["9003"] = _cand("Complete Show", "History", 99.7, cov_status="complete")
        return items

    def test_stratified_pool_four_tracks_dedup_heat_agnostic_and_cooldown(self):
        pol = json.loads((ROOT / "policies" / "policies.json").read_text(encoding="utf-8"))
        tp = CE.load_taste_profile()
        items = self._build_synthetic_db()

        # Cooldown test: refunded approval must be ignored; only last 2 effective count
        gs_cool = {
            "approvals": [
                {"at": time.time() - 90000, "target_subcat": "4-3"},
                {"at": time.time() - 60000, "target_subcat": "6-1"},
                {"at": time.time() - 30000, "target_subcat": "3-1", "refunded": True},
                {"at": time.time() - 10000, "target_subcat": "5-2"},
            ]
        }
        cool = GATE.active_cooldown_subcats(gs_cool, rounds=2)
        self.assertEqual(cool, ["5-2", "6-1"], "Refunded 3-1 must be ignored and older 4-3 expired")

        pool = GATE.build_stratified_pool(
            pol=pol, gs=gs_cool, taste_profile=tp,
            entries_override=items, ctx_override={},
        )
        self.assertEqual(len(pool), 15)
        ids = [c["itunes_id"] for c in pool]
        self.assertEqual(len(ids), len(set(ids)), "Pool must have 0 duplicate candidates")
        for forbidden in (9001, 9002, 9003):
            self.assertNotIn(forbidden, ids, f"Forbidden candidate {forbidden} leaked into pool")

        by_track = {}
        for c in pool:
            by_track.setdefault(c["entry_track"], []).append(c)

        # All 4 tracks hit exact configured quotas (5 + 5 + 3 + 2 = 15)
        self.assertEqual(len(by_track.get("overall") or []), 5)
        self.assertEqual(len(by_track.get("gap_longtail") or []), 5)
        self.assertEqual(len(by_track.get("s_tier_upgrade") or []), 3)
        self.assertEqual(len(by_track.get("chaos_wildcard") or []), 2)
        wc_subs = {c["inferred_subcat"] for c in by_track["chaos_wildcard"] if c["inferred_subcat"]}
        self.assertEqual(len(wc_subs), 2, "Chaos wildcards should come from 2 distinct subcategories")

        # 6-1 is cooling -> capped strictly <= 2 in Track 1 and excluded from Track 2
        t1_61 = [c for c in by_track["overall"] if c["inferred_subcat"] == "6-1"]
        self.assertLessEqual(len(t1_61), 2)
        self.assertTrue(all(c["domain_cooldown"] for c in t1_61))
        t2_61 = [c for c in by_track["gap_longtail"] if c["inferred_subcat"] == "6-1"]
        self.assertEqual(len(t2_61), 0, "Cooling subcat 6-1 must not consume Track 2 gap slots")

        # Track 2 includes low-heat priority gap longtails (2001..2005) despite lower scoreV2
        t2_ids = {c["itunes_id"] for c in by_track["gap_longtail"]}
        self.assertTrue(t2_ids & {2001, 2002, 2003, 2004, 2005}, f"Track 2 should lift low-heat gaps, got {t2_ids}")

        # Track 3 includes S-tier archetypes ordered by coverage severity (absent 3001 before 0.18 3002 before 0.45 3003)
        t3_ids = [c["itunes_id"] for c in by_track["s_tier_upgrade"]]
        if 3001 in t3_ids and 3002 in t3_ids:
            self.assertLess(t3_ids.index(3001), t3_ids.index(3002))
        if 3002 in t3_ids and 3003 in t3_ids:
            self.assertLess(t3_ids.index(3002), t3_ids.index(3003))

        # Gray-zone shows (4001 musicology / 4002 Ezra Klein) are eligible and can enter wildcard/overall
        self.assertTrue(set(ids) & {4001, 4002}, "Q3 gray-zone gems should be reachable in stratified pool")

    def test_hybrid_two_stage_llm_4dim_rubric_and_n4_holistic_override_and_persistence(self):
        cands = [
            {
                "itunes_id": 1001, "name": "Top Numeric History", "artist": "H", "score": 101.0,
                "perennial": 14, "learning": 13, "cadence": 1.0, "median_min": 55,
                "entry_track": "overall", "inferred_subcat": "6-1", "inferred_subcat_name": "世界歷史",
                "is_priority_gap": True, "domain_cooldown": False, "coverage_status": "absent",
                "est_backfill_days": 1.2, "fleet_diversity_score": 9.0, "feed_url": "https://a/rss",
            },
            {
                "itunes_id": 4001, "name": "Design & Craft Wildcard", "artist": "W", "score": 76.0,
                "perennial": 15, "learning": 14, "cadence": 1.0, "median_min": 48,
                "entry_track": "chaos_wildcard", "inferred_subcat": "6-4", "inferred_subcat_name": "設計與書評",
                "is_priority_gap": True, "domain_cooldown": False, "coverage_status": "absent",
                "est_backfill_days": 0.5, "fleet_diversity_score": 9.4, "feed_url": "https://b/rss",
            },
        ]

        rt_calls = []

        def fake_net_call(key, model, prompt, node, gs, *, demo=False):
            if node == "N1_screen":
                return {"shortlist": [1001, 4001], "note": "跨軌保留綜合與野卡", "track_balance_note": "兼顧秩序與混沌"}
            if node == "N2_deep":
                # Deliberately pass 27 to verify 0..25 clamping!
                return {
                    "ranked": [
                        {
                            "itunes_id": 1001,
                            "intellectual_density": 24, "five_year_evergreen": 24,
                            "craft_and_voice": 22, "complementarity_or_spark": 21,
                            "taste_score_100": 91, "archetype_comparison": "接近 The Rest Is History",
                            "learn": "系統通史", "perennial_arg": "長青", "risk": "集數多",
                        },
                        {
                            "itunes_id": 4001,
                            "intellectual_density": 27, "five_year_evergreen": 22,
                            "craft_and_voice": 23, "complementarity_or_spark": 18,
                            "taste_score_100": 99, "archetype_comparison": "呼應 99% Invisible，遠離 C 級閒聊",
                            "learn": "設計美學", "perennial_arg": "5 年雋永", "risk": "小眾",
                        },
                    ],
                    "note": "完成 4 維主觀品味打分",
                }
            if node == "N3_redteam":
                rt_calls.append(prompt)
                return {"veto": False, "fatal_risks": "", "hardening": "公開 MP3 完整可回填"}
            if node == "N4_taste":
                # Chief Curator overrides top numeric 1001 (91) to pick chaos_wildcard 4001 (88)!
                return {
                    "final_pick": 4001,
                    "selected_track": "chaos_wildcard",
                    "target_subcat": "6-4",
                    "why_not_top_numeric": "1001 雖為最高數值分，但 4001 填補 6-4 設計人文空白且聲音敘事工藝更具跨界靈感火花。",
                    "cooldown_override_reason": "",
                    "five_year_case": "設計建築與經典閱讀拆解歷久彌新。",
                    "taste_note": "以混沌野卡打開全新審美維度。",
                    "short_name": "Design Craft",
                    "slug": "design_craft",
                    "ch_desc": "探索建築設計與經典人文思想的深度英語節目。",
                }
            return None

        gs = {"llm_calls": {"ym": time.strftime("%Y-%m"), "n": 10}}
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake", "GEMINI_MODEL": "mock-m"}), \
             mock.patch.object(GATE, "_net_call", side_effect=fake_net_call):
            dec = GATE.net_decide([], [], cands, {}, gs, demo=True)

        self.assertIsNotNone(dec)
        self.assertEqual(len(rt_calls), 2, "Mandatory N3 redteam must run on both survivors")
        self.assertEqual(dec["recommend"], 4001, "N4 must be allowed to override top numeric 1001")
        self.assertEqual(dec["selected_track"], "chaos_wildcard")
        self.assertEqual(dec["target_subcat"], "6-4")
        self.assertIn("設計人文空白", dec["why_not_top_numeric"])
        self.assertEqual(gs["llm_calls"]["n"], 10, "demo=True must not touch production llm_calls")
        # Verify clamping of intellectual_density=27 -> 25 -> sum = 25+22+23+18 = 88
        n2_4001 = next(r for r in dec["net"]["N2_ranked"] if r["itunes_id"] == 4001)
        self.assertEqual(n2_4001["intellectual_density"], 25)
        self.assertEqual(n2_4001["taste_score_100"], 88)

        # Verify full-autonomy GATE.main() persists target_subcat & selected_track into approvals + work order
        with tempfile.TemporaryDirectory() as td:
            old_cwd = os.getcwd()
            os.chdir(td)
            try:
                Path("policies").mkdir()
                Path("state").mkdir()
                pol = {
                    "pipeline": {
                        "backlog_wip_limit": 0, "fleet_max_active_shows": 12,
                        "monthly_pit_budget": 2, "gate_autonomy": "full",
                        "steady_criteria": {"audit_green_days": 7},
                        "curation": {"funnel_v3": {"pool_size": 15, "domain_cooldown_rounds": 2}},
                        "pits": [{"family": "ob", "mode": "backlog", "prefix": "On Being", "search": "On Being"}],
                    }
                }
                Path("policies/policies.json").write_text(json.dumps(pol), encoding="utf-8")
                run_ok = {"verdict": "GREEN", "pits": [{"family": "ob", "mode": "backlog", "source": "engine", "status": "complete", "completion": 1.0, "true_missing": 0, "follow_lag_days": 0}]}
                Path("state/patrol-state.json").write_text(json.dumps({"runs": [run_ok] * 8}), encoding="utf-8")
                Path("state/gate-state.json").write_text(json.dumps({"approvals": []}), encoding="utf-8")
                Path("state/candidates.json").write_text(json.dumps({"items": {"4001": {"feed_url": "https://b/rss", "genre": "Design"}}}), encoding="utf-8")

                with mock.patch.object(GATE, "POL", "policies/policies.json"), \
                     mock.patch.object(GATE, "PSTATE", "state/patrol-state.json"), \
                     mock.patch.object(GATE, "GSTATE", "state/gate-state.json"), \
                     mock.patch.object(GATE, "CAND", "state/candidates.json"), \
                     mock.patch.object(GATE, "WORK_ORDER", "state/pit-work-order.json"), \
                     mock.patch.object(GATE, "AL", None), \
                     mock.patch.object(GATE, "eligible_top", return_value=cands), \
                     mock.patch.object(GATE, "net_decide", return_value=dec), \
                     mock.patch.object(GATE, "ntfy"), \
                     mock.patch.dict(os.environ, {"GATE_NET_DEMO": "", "GEMINI_API_KEY": ""}):
                    GATE.main()

                gs_saved = json.loads(Path("state/gate-state.json").read_text(encoding="utf-8"))
                self.assertEqual(len(gs_saved["approvals"]), 1)
                self.assertEqual(gs_saved["approvals"][0]["target_subcat"], "6-4")
                self.assertEqual(gs_saved["approvals"][0]["selected_track"], "chaos_wildcard")
                self.assertIn("設計人文空白", gs_saved["approvals"][0]["why_not_top_numeric"])
                self.assertEqual(gs_saved["latest_decision"]["target_subcat"], "6-4")

                wo_saved = json.loads(Path("state/pit-work-order.json").read_text(encoding="utf-8"))
                self.assertEqual(wo_saved["target_subcat"], "6-4")
                self.assertEqual(wo_saved["selected_track"], "chaos_wildcard")
                self.assertEqual(wo_saved["approved_by"], "gate-net-v3")

                md_txt = Path("state/gate-decision.md").read_text(encoding="utf-8")
                self.assertIn("四維主觀品味量表", md_txt)
                self.assertIn("why_not_top_numeric", md_txt)
                self.assertIn("混沌野卡", md_txt)
            finally:
                os.chdir(old_cwd)


class TestC5WeeklyReportV3(unittest.TestCase):
    def test_weekly_report_v3_renders_4tracks_9domain_heatmap_4dim_decision_and_zero_leaks(self):
        items = {
            "1001": _cand("History Anchor", "History", 98.0, peren=14, learn=13, heat=18.0),
            "2001": _cand("Longevity Longtail", "Medicine", 74.0, peren=15, learn=14, heat=1.5, chart_rank={}, desc="Longevity healthspan preventive medicine"),
            "3001": _cand("The Peter Attia Drive", "Health & Fitness", 82.0, peren=15, learn=15, heat=7.0, cov_status="absent", s_tier_archetype=True, s_tier_subcat="5-1"),
            "4001": _cand("Switched on Pop", "Music", 73.0, peren=12, learn=13, heat=4.0, rating=4.9, gray_zone="nonfiction_humanities_analysis", desc="Musicology and songwriting analysis"),
        }
        gstate = {
            "approvals": [{"at": time.time() - 3600, "name": "Recent History", "target_subcat": "6-1"}],
            "latest_decision": {
                "at": "2026-12-16 03:00:00",
                "demo": True,
                "model": "mock-judge",
                "recommend": 3001,
                "name": "The Peter Attia Drive",
                "valid": True,
                "selected_track": "s_tier_upgrade",
                "target_subcat": "5-1",
                "why_not_top_numeric": "6-1 處於 2 輪冷卻，優先以 S 級長壽醫學填補 5-1 空白。",
                "five_year_case": "實證預防醫學 5 年不過時。",
                "taste_note": "精準填補長壽缺口。",
                "slug": "peter_attia_drive",
                "assigned_acct": "fleet6591",
                "n2_ranked": [
                    {
                        "itunes_id": 3001, "name": "The Peter Attia Drive", "track": "s_tier_upgrade", "subcat": "5-1",
                        "intellectual_density": 24, "five_year_evergreen": 23, "craft_and_voice": 21,
                        "complementarity_or_spark": 25, "taste_score_100": 93, "archetype_comparison": "S 級原典",
                    }
                ],
                "redteam": [{"pick": 3001, "name": "The Peter Attia Drive", "veto": False, "hardening": "公開 MP3 正常"}],
            },
            "vetoes": [],
            "log": [{"at": "2026-12-16 03:00:00", "open": False, "streak": 2, "budget_used": 0}],
        }

        with tempfile.TemporaryDirectory() as td:
            cand_p = Path(td) / "candidates.json"
            ctx_p = Path(td) / "context.json"
            gs_p = Path(td) / "gs.json"
            ps_p = Path(td) / "ps.json"
            docs_d = Path(td) / "docs"
            cand_p.write_text(json.dumps({"items": items}), encoding="utf-8")
            ctx_p.write_text(json.dumps({"items": {}}), encoding="utf-8")
            gs_p.write_text(json.dumps(gstate), encoding="utf-8")
            ps_p.write_text(json.dumps({"runs": []}), encoding="utf-8")

            stats = WR.generate_weekly_report(
                week="2026-W51",
                cand_path=str(cand_p),
                ctx_path=str(ctx_p),
                pol_path=str(ROOT / "policies/policies.json"),
                taste_profile_path=str(ROOT / "policies/taste_profile.json"),
                gstate_path=str(gs_p),
                pstate_path=str(ps_p),
                accts_path=str(ROOT / "state/channel_accounts.json"),
                docs_dir=str(docs_d),
                notify=False,
            )
            html_txt = (docs_d / "reports" / "latest.html").read_text(encoding="utf-8")
            self.assertEqual(stats["actionable"], 4)
            self.assertIn("noindex, nofollow", html_txt)
            # 4-track finalist view
            for lbl in ("綜合高分", "缺口長尾", "S 級補完", "混沌野卡"):
                self.assertIn(lbl, html_txt)
            # 9-domain heatmap & cooldown
            self.assertIn("D1", html_txt)
            self.assertIn("D9", html_txt)
            self.assertIn("冷卻中 6-1", html_txt)
            # Gate 4-dim taste scores & N4 why_not_top_numeric
            self.assertIn("思想密度", html_txt)
            self.assertIn("24/25", html_txt)
            self.assertIn("why_not_top_numeric", html_txt)
            self.assertIn("填補 5-1 空白", html_txt)
            # Stealth: 0 brand literals, 0 UUIDs, 0 external CDN
            self.assertIsNone(_BRAND_RE.search(html_txt))
            self.assertIsNone(_UUID_RE.search(html_txt))
            self.assertNotIn("https://cdn", html_txt)


if __name__ == "__main__":
    unittest.main()
