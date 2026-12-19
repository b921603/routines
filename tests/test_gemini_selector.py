"""Offline tests for unified Gemini model selector (lib/gemini_selector.py),
steward/model_select.py, podcast/gate.py, and jobs/grounding_probe.py.
Run: python3 -m unittest tests/test_gemini_selector.py -v
"""
import datetime
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _sub in ("lib", "podcast", "steward", "jobs"):
    _p = os.path.join(_ROOT, _sub)
    if _p not in sys.path:
        sys.path.insert(0, _p)

import gemini_selector as GS  # noqa: E402
import gate  # noqa: E402
import grounding_probe as GP  # noqa: E402


def _m(name, methods=("generateContent",), disp=""):
    return {"name": f"models/{name}", "displayName": disp or name,
            "supportedGenerationMethods": list(methods)}


REALISTIC_ROSTER = [
    _m("gemini-4-argon"),
    _m("gemini-4-carbon"),
    _m("gemini-4-neon"),
    _m("gemini-4-hydrogen"),
    _m("gemini-4-live"),
    _m("gemini-3.8-flash"),
    _m("gemini-3.7-flash"),
    _m("gemini-3.6-flash"),
    _m("gemini-3.5-flash"),
    _m("gemini-3.5-flash-lite"),
    _m("gemini-3.1-pro-preview"),
    _m("gemini-3.1-pro-preview-customtools"),
    _m("gemini-3.1-flash-lite"),
    _m("gemini-3.1-flash-lite-preview"),
    _m("gemini-3-flash-preview"),
    _m("gemini-flash-lite-latest"),
    _m("gemini-pro-latest"),
    _m("gemini-2.5-pro"),
    _m("gemini-2.5-flash"),
    _m("gemini-2.5-flash-preview-tts"),
    _m("gemini-3-pro-image"),
    _m("gemini-omni-1.2-flash"),
    _m("gemma-4-31b-it"),
    _m("gemma-4-26b-a4b-it"),
    _m("gemma-3-12b-it"),
    _m("text-embedding-004", methods=("embedContent",)),
    _m("lyria-3.5"),
]


class RankingTests(unittest.TestCase):
    def test_modality_filtering_and_deprecated_drop(self):
        prior_scores = {"gemini-4-carbon": 2, "gemini-4-neon": 2, "gemini-4-hydrogen": 1}
        deprecated = {"gemini-4-argon", "gemini-2.5-pro", "gemini-2.5-flash"}
        ranked = GS.rank_candidates(REALISTIC_ROSTER, prior_scores=prior_scores, deprecated=deprecated)
        # Non-text & deprecated excluded
        for bad in ("gemini-4-argon", "gemini-4-live", "gemini-3.1-pro-preview-customtools",
                    "gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.5-flash-preview-tts",
                    "gemini-3-pro-image", "gemini-omni-1.2-flash", "text-embedding-004", "lyria-3.5"):
            self.assertNotIn(bad, ranked)
        # Strongest-first capability order (NO [:10] cutoff!)
        self.assertEqual(ranked[0], "gemini-4-carbon")
        self.assertEqual(ranked[1], "gemini-4-neon")
        self.assertEqual(ranked[2], "gemini-4-hydrogen")
        self.assertLess(ranked.index("gemini-3.8-flash"), ranked.index("gemini-3.5-flash"))
        self.assertLess(ranked.index("gemini-3.1-pro-preview"), ranked.index("gemini-3.5-flash-lite"))
        self.assertLess(ranked.index("gemini-3.5-flash-lite"), ranked.index("gemini-3.1-flash-lite"))
        self.assertLess(ranked.index("gemini-3.1-flash-lite"), ranked.index("gemini-3.1-flash-lite-preview"))
        # Gemini > Gemma, and Gemma dense 31b > MoE 26b-a4b > 12b
        self.assertLess(ranked.index("gemini-3.1-flash-lite-preview"), ranked.index("gemma-4-31b-it"))
        self.assertLess(ranked.index("gemma-4-31b-it"), ranked.index("gemma-4-26b-a4b-it"))
        self.assertLess(ranked.index("gemma-4-26b-a4b-it"), ranked.index("gemma-3-12b-it"))
        # More than 10 candidates preserved (no [:10] truncation!)
        self.assertGreater(len(ranked), 12)

    def test_no_argon_alphabetical_bias_without_prior(self):
        # Even without prior.json, carbon/neon/hydrogen rank ahead of unclassified argon
        ranked = GS.rank_candidates([_m("gemini-4-argon"), _m("gemini-4-carbon"),
                                     _m("gemini-4-neon"), _m("gemini-4-hydrogen")])
        self.assertEqual(ranked[:3], ["gemini-4-carbon", "gemini-4-neon", "gemini-4-hydrogen"])

    def test_double_digit_minor_version_stays_below_next_major(self):
        v39, _ = GS._parse_version("gemini-3.9-flash")
        v310, _ = GS._parse_version("gemini-3.10-flash")
        v40, _ = GS._parse_version("gemini-4-flash")
        self.assertLess(v39, v310)
        self.assertLess(v310, v40)
        ranked = GS.rank_candidates([_m("gemini-3.10-flash"), _m("gemini-4-flash"), _m("gemini-3.9-flash")])
        self.assertEqual(ranked, ["gemini-4-flash", "gemini-3.10-flash", "gemini-3.9-flash"])

    def test_timeout_not_retried_twice(self):
        calls = []

        def fake_timeout(url, headers, body, timeout):
            calls.append(timeout)
            return 0, {"error": {"message": "TimeoutError"}}

        res = GS.probe_model("K", "gemini-3.7-flash", http_post=fake_timeout, sleep=lambda _: None)
        self.assertEqual(res["status"], "flaky")
        self.assertEqual(len(calls), 1)


class ProbeAndSelectTests(unittest.TestCase):
    def test_fast_skip_404_and_429_and_early_stop_top_k(self):
        sleeps = []
        probed = []
        available = {"gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.1-flash-lite-preview", "gemma-4-31b-it"}
        dead = {"gemini-4-argon", "gemini-3.6-flash"}

        def fake_get(url, headers, timeout):
            self.assertEqual(headers.get("x-goog-api-key"), "TEST_KEY")
            return 200, {"models": REALISTIC_ROSTER}

        def fake_post(url, headers, body, timeout):
            model = url.split("/models/")[1].split(":")[0]
            probed.append(model)
            if model in dead:
                return 404, {"error": {"message": "not found"}}
            if model in available:
                # Simulate thinking part before real JSON output
                return 200, {"modelVersion": model + "-001", "candidates": [
                    {"finishReason": "STOP", "content": {"parts": [
                        {"thought": True, "text": "thinking..."},
                        {"text": '{"ok": true}'},
                    ]}}
                ]}
            return 429, {"error": {"message": "quota exceeded"}}

        with tempfile.TemporaryDirectory() as d:
            prior_file = os.path.join(d, "prior.json")
            with open(prior_file, "w", encoding="utf-8") as f:
                json.dump({"scores": {"gemini-4-carbon": 2},
                           "evidence": {"gemini-4-argon": {"deprecated": True}}}, f)
            out = GS.select_best(
                "TEST_KEY", top_k=3, pace_s=0.1, prior_path=prior_file,
                http_get=fake_get, http_post=fake_post,
                sleep=lambda s: sleeps.append(s),
            )

        self.assertEqual(out["selector_version"], 2)
        self.assertEqual(out["selected"], "gemini-3.5-flash-lite")
        self.assertEqual(out["top5"], [
            "gemini-3.5-flash-lite",
            "gemini-3.1-flash-lite",
            "gemini-3.1-flash-lite-preview",
        ])
        self.assertFalse(out["provisional"])
        # Stopped early before probing Gemma models!
        self.assertNotIn("gemma-4-31b-it", probed)
        # Never slept 65s on 429!
        self.assertTrue(all(s < 5 for s in sleeps), sleeps)
        self.assertIn("gemini-4-carbon", out["quota_limited"])
        self.assertIn("gemini-3.6-flash", out["unavailable"])
        self.assertIn("gemini-4-argon", out["unavailable"])

    def test_bad_json_rejected_and_gemma_omits_json_mime(self):
        seen_bodies = {}

        def fake_post(url, headers, body, timeout):
            model = url.split("/models/")[1].split(":")[0]
            seen_bodies[model] = body
            if model == "gemini-3.5-flash-lite":
                return 200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "not json"}]}}]}
            return 200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '```json\n{"ok": true}\n```'}]}}]}

        r_bad = GS.probe_model("K", "gemini-3.5-flash-lite", http_post=fake_post, sleep=lambda _: None)
        self.assertEqual(r_bad["status"], "bad_output")
        self.assertEqual(seen_bodies["gemini-3.5-flash-lite"]["generationConfig"].get("responseMimeType"), "application/json")

        r_gemma = GS.probe_model("K", "gemma-4-31b-it", http_post=fake_post, sleep=lambda _: None)
        self.assertEqual(r_gemma["status"], "ok")
        self.assertNotIn("responseMimeType", seen_bodies["gemma-4-31b-it"]["generationConfig"])

    def test_selection_ttl_and_gemini_only_filter(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "selection.json")
            fresh_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"at": fresh_at, "selected": "gemma-4-31b-it",
                           "top5": ["gemma-4-31b-it", "gemini-3.5-flash-lite"],
                           "unavailable": []}, f)
            self.assertEqual(GS.selection_chain(p, gemini_only=False),
                             ["gemma-4-31b-it", "gemini-3.5-flash-lite"])
            self.assertEqual(GS.selection_chain(p, gemini_only=True),
                             ["gemini-3.5-flash-lite"])
            # Stale selection (> 7 days) returns empty
            old_at = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=10)).isoformat()
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"at": old_at, "selected": "gemini-3.5-flash-lite", "top5": ["gemini-3.5-flash-lite"]}, f)
            self.assertEqual(GS.selection_chain(p, max_age_days=7), [])

    def test_skip_paid_only_zero_token_and_override(self):
        roster = [
            _m("gemini-4-carbon"),       # free_tier: False -> pre-skipped (0 HTTP)
            _m("gemini-4-neon"),         # free_tier: False -> pre-skipped (0 HTTP)
            _m("gemini-4-hydrogen"),     # free_tier: True -> probed
            _m("gemini-helium"),         # free_tier: None -> probed (unknown/zero-day)
            _m("gemini-4-zeroday"),      # unlisted in prior.json -> probed
            _m("gemini-3.8-flash"),      # falsy non-bool free_tier: 0 -> strictly NOT False, still probed
        ]
        prior_data = {
            "models": {
                "gemini-4-carbon": {"gen": 4.0, "price_band": "frontier", "free_tier": False},
                "gemini-4-neon": {"gen": 4.0, "price_band": "pro", "free_tier": False},
                "gemini-4-hydrogen": {"gen": 4.0, "price_band": "mid", "free_tier": True},
                "gemini-helium": {"gen": 4.0, "price_band": "mid", "free_tier": None},
                "gemini-3.8-flash": {"gen": 3.0, "price_band": "mid", "free_tier": 0},
            }
        }

        with tempfile.TemporaryDirectory() as d:
            prior_file = os.path.join(d, "prior.json")
            with open(prior_file, "w", encoding="utf-8") as f:
                json.dump(prior_data, f)

            # 1) Default skip_paid_only=True: 0 HTTP calls for free_tier: false, normal probes for true/None/unlisted/non-bool
            probed_default = []
            sleeps_default = []
            logs_default = []

            def fake_post_default(url, headers, body, timeout):
                m = url.split("/models/")[1].split(":")[0]
                probed_default.append(m)
                return 200, {"modelVersion": m, "candidates": [
                    {"finishReason": "STOP", "content": {"parts": [{"text": '{"ok": true}'}]}}
                ]}

            out = GS.select_best(
                "TEST_KEY", top_k=5, pace_s=0.2, prior_path=prior_file,
                http_get=lambda u, h, t: (200, {"models": roster}),
                http_post=fake_post_default,
                sleep=lambda s: sleeps_default.append(s),
                log=logs_default.append,
            )

            self.assertNotIn("gemini-4-carbon", probed_default)
            self.assertNotIn("gemini-4-neon", probed_default)
            self.assertEqual(
                set(probed_default),
                {"gemini-4-hydrogen", "gemini-helium", "gemini-4-zeroday", "gemini-3.8-flash"},
            )
            # Only 3 inter-probe sleeps for 4 real HTTP probes (no sleep on pre-skipped paid models)
            self.assertEqual(len(sleeps_default), 3)

            by_name = {r["name"]: r for r in out["results"]}
            for paid in ("gemini-4-carbon", "gemini-4-neon"):
                self.assertEqual(by_name[paid]["status"], "paid_only_skipped")
                self.assertEqual(by_name[paid]["http"], 0)
                self.assertEqual(by_name[paid]["latency_s"], 0.0)
                self.assertIn(paid, out["paid_only_skipped"])
                self.assertNotIn(paid, out["quota_limited"])
                self.assertNotIn(paid, out["unavailable"])
                self.assertNotIn(paid, out["flaky"])
                self.assertNotIn(paid, out["available"])
                self.assertNotIn(paid, out["top5"])
            self.assertEqual(out["quota_limited"], [])
            self.assertNotIn(out["selected"], ("gemini-4-carbon", "gemini-4-neon"))
            self.assertTrue(any("paid_only_skipped" in line for line in logs_default))

            # 2) Explicit skip_paid_only=False: overrides and probes free_tier: false models normally
            probed_override = []

            def fake_post_override(url, headers, body, timeout):
                m = url.split("/models/")[1].split(":")[0]
                probed_override.append(m)
                if m in ("gemini-4-carbon", "gemini-4-neon"):
                    return 429, {"error": {"message": "quota exceeded"}}
                return 200, {"modelVersion": m, "candidates": [
                    {"finishReason": "STOP", "content": {"parts": [{"text": '{"ok": true}'}]}}
                ]}

            out_override = GS.select_best(
                "TEST_KEY", top_k=5, pace_s=0.0, prior_path=prior_file,
                http_get=lambda u, h, t: (200, {"models": roster}),
                http_post=fake_post_override,
                sleep=lambda _: None,
                skip_paid_only=False,
            )
            self.assertIn("gemini-4-carbon", probed_override)
            self.assertIn("gemini-4-neon", probed_override)
            self.assertEqual(out_override["paid_only_skipped"], [])
            self.assertEqual(set(out_override["quota_limited"]), {"gemini-4-carbon", "gemini-4-neon"})

    def test_limit_caps_probed_models_not_paid_only_skips(self):
        roster = [
            _m("gemini-4-carbon"),    # free_tier: False -> pre-skipped (0 probe budget used)
            _m("gemini-4-neon"),      # free_tier: False -> pre-skipped (0 probe budget used)
            _m("gemini-helium"),      # free_tier: True -> probed #1
            _m("gemini-4-hydrogen"),  # free_tier: True -> probed #2 -> limit=2 stops here
            _m("gemini-3.8-flash"),   # not reached due to limit=2
        ]
        prior_data = {
            "models": {
                "gemini-4-carbon": {"gen": 4.0, "price_band": "frontier", "free_tier": False},
                "gemini-4-neon": {"gen": 4.0, "price_band": "pro", "free_tier": False},
                "gemini-helium": {"gen": 4.0, "price_band": "mid", "free_tier": True, "featured": True},
                "gemini-4-hydrogen": {"gen": 4.0, "price_band": "mid", "free_tier": True},
                "gemini-3.8-flash": {"gen": 3.0, "price_band": "mid", "free_tier": True},
            }
        }
        with tempfile.TemporaryDirectory() as d:
            prior_file = os.path.join(d, "prior.json")
            with open(prior_file, "w", encoding="utf-8") as f:
                json.dump(prior_data, f)

            probed = []

            def fake_post(url, headers, body, timeout):
                m = url.split("/models/")[1].split(":")[0]
                probed.append(m)
                return 200, {"modelVersion": m, "candidates": [
                    {"finishReason": "STOP", "content": {"parts": [{"text": '{"ok": true}'}]}}
                ]}

            out = GS.select_best(
                "TEST_KEY", top_k=5, limit=2, pace_s=0.0, prior_path=prior_file,
                http_get=lambda u, h, t: (200, {"models": roster}),
                http_post=fake_post, sleep=lambda _: None,
            )
            self.assertEqual(probed, ["gemini-helium", "gemini-4-hydrogen"])
            self.assertEqual(out["selected"], "gemini-helium")
            self.assertEqual(out["paid_only_skipped"], ["gemini-4-carbon", "gemini-4-neon"])
            self.assertNotIn("gemini-3.8-flash", probed)

            # With skip_paid_only=False, limit=2 probes only the top 2 ranked models
            probed_override = []

            def fake_post_override(url, headers, body, timeout):
                m = url.split("/models/")[1].split(":")[0]
                probed_override.append(m)
                return 429, {"error": {"message": "quota"}}

            out2 = GS.select_best(
                "TEST_KEY", top_k=5, limit=2, pace_s=0.0, prior_path=prior_file,
                http_get=lambda u, h, t: (200, {"models": roster}),
                http_post=fake_post_override, sleep=lambda _: None,
                skip_paid_only=False,
            )
            self.assertEqual(probed_override, ["gemini-4-carbon", "gemini-4-neon"])
            self.assertEqual(out2["paid_only_skipped"], [])
            self.assertIsNone(out2["selected"])


class GateAndGroundingIntegrationTests(unittest.TestCase):
    def test_gate_uses_fresh_selection_json_without_wasted_probes(self):
        class Resp:
            status_code = 200
            def json(self):
                return {"models": [_m("gemini-4-carbon"), _m("gemini-3.5-flash-lite")]}

        with mock.patch.object(gate.requests, "get", return_value=Resp()), \
             mock.patch.object(gate.GS, "selection_chain", return_value=["gemini-3.5-flash-lite"]), \
             mock.patch.object(gate, "_probe_ok") as probe_mock:
            gs = {}
            picked = gate._llm_model("KEY", gs)
        self.assertEqual(picked, "gemini-3.5-flash-lite")
        probe_mock.assert_not_called()

    def test_gate_fallback_skips_429_and_picks_next_available(self):
        class Resp:
            status_code = 200
            def json(self):
                return {"models": [_m("gemini-4-carbon"), _m("gemini-3.8-flash"), _m("gemini-3.5-flash-lite")]}

        probed = []

        def fake_probe(key, model):
            probed.append(model)
            if model == "gemini-3.5-flash-lite":
                return True, ""
            return False, "http429"

        with mock.patch.object(gate.requests, "get", return_value=Resp()), \
             mock.patch.object(gate.GS, "selection_chain", return_value=[]), \
             mock.patch.object(gate, "_probe_ok", side_effect=fake_probe):
            gs = {}
            picked = gate._llm_model("KEY", gs)
        self.assertEqual(picked, "gemini-3.5-flash-lite")
        self.assertEqual(probed, ["gemini-4-carbon", "gemini-3.8-flash", "gemini-3.5-flash-lite"])

    def test_grounding_probe_uses_selection_json_gemini_models(self):
        with mock.patch.object(GP._GS, "selection_chain", return_value=["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]):
            picked, src = GP.pick_grounding_models(
                "KEY", ["gemini-4-carbon", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"], max_models=2
            )
        self.assertEqual(src, "selection.json")
        self.assertEqual(picked, ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"])

    def test_grounding_probe_fast_skips_429_without_65s_sleep(self):
        sleeps = []
        with mock.patch.object(GP, "_req", return_value=(429, {"error_message": "quota exceeded"})), \
             mock.patch.object(GP.time, "sleep", side_effect=lambda s: sleeps.append(s)):
            rec = GP.probe_model("KEY", "gemini-4-hydrogen", "test question")
        self.assertEqual(rec["http"], 429)
        self.assertEqual(sleeps, [])

    def test_model_select_only_merges_with_previous_selection(self):
        import model_select as MS
        prev = {
            "selected": "gemini-4-hydrogen",
            "top5": ["gemini-4-hydrogen", "gemini-3.6-flash"],
            "unavailable": ["gemini-4-argon"],
            "results": [
                {"name": "gemini-4-carbon", "status": "paid_only_skipped", "http": 0},
                {"name": "gemini-4-hydrogen", "status": "ok"},
                {"name": "gemini-3.6-flash", "status": "ok"},
            ],
        }
        fresh = {
            "selected": "gemini-3.5-flash",
            "top5": ["gemini-3.5-flash"],
            "unavailable": [],
            "results": [{"name": "gemini-3.5-flash", "status": "ok"}],
        }
        merged = MS._merge_only_results(fresh, prev, {"gemini-4-hydrogen": 1})
        self.assertEqual(merged["selected"], "gemini-4-hydrogen")
        self.assertEqual(merged["top5"], ["gemini-4-hydrogen", "gemini-3.6-flash", "gemini-3.5-flash"])
        self.assertIn("gemini-4-argon", merged["unavailable"])
        self.assertEqual(merged["paid_only_skipped"], ["gemini-4-carbon"])
        self.assertNotIn("gemini-4-carbon", merged["flaky"])
        self.assertNotIn("gemini-4-carbon", merged["quota_limited"])

    def test_model_select_merge_reclassifies_unavailable_and_paid_only_and_cli_flag(self):
        import model_select as MS
        # 1) Previously unavailable model revived to ok MUST be removed from unavailable
        prev_unavail = {
            "selected": "gemini-3.8-flash",
            "top5": ["gemini-3.8-flash"],
            "unavailable": ["gemini-4-carbon", "gemini-4-argon"],
            "results": [
                {"name": "gemini-4-carbon", "status": "unavailable", "http": 404},
                {"name": "gemini-3.8-flash", "status": "ok", "http": 200},
            ],
        }
        fresh_ok = {
            "selected": "gemini-4-carbon",
            "top5": ["gemini-4-carbon"],
            "unavailable": [],
            "results": [{"name": "gemini-4-carbon", "status": "ok", "http": 200}],
        }
        merged_ok = MS._merge_only_results(fresh_ok, prev_unavail, {})
        self.assertEqual(merged_ok["selected"], "gemini-4-carbon")
        self.assertNotIn("gemini-4-carbon", merged_ok["unavailable"])
        self.assertIn("gemini-4-argon", merged_ok["unavailable"])

        # 2) Previously unavailable model reclassified to paid_only_skipped MUST leave unavailable
        fresh_paid = {
            "selected": None,
            "top5": [],
            "unavailable": [],
            "results": [{"name": "gemini-4-carbon", "status": "paid_only_skipped", "http": 0}],
        }
        merged_paid = MS._merge_only_results(fresh_paid, prev_unavail, {})
        self.assertEqual(merged_paid["paid_only_skipped"], ["gemini-4-carbon"])
        self.assertNotIn("gemini-4-carbon", merged_paid["unavailable"])

        # 3) Previously paid_only_skipped overridden via --probe-paid-only to quota MUST leave paid_only_skipped
        fresh_quota = {
            "selected": None,
            "top5": [],
            "unavailable": [],
            "results": [{"name": "gemini-4-carbon", "status": "quota", "http": 429}],
        }
        merged_quota = MS._merge_only_results(fresh_quota, merged_paid, {})
        self.assertEqual(merged_quota["paid_only_skipped"], [])
        self.assertEqual(merged_quota["quota_limited"], ["gemini-4-carbon"])

        # 4) CLI flag --probe-paid-only wires skip_paid_only=False (default True)
        seen_skip_flags = []

        def fake_select_best(key, **kw):
            seen_skip_flags.append(kw.get("skip_paid_only"))
            return {"selector_version": 2, "selected": "gemini-4-hydrogen", "top5": ["gemini-4-hydrogen"],
                    "unavailable": [], "quota_limited": [], "paid_only_skipped": [], "provisional": False}

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "FAKE_KEY"}, clear=False), \
             mock.patch.object(MS.GS, "select_best", side_effect=fake_select_best):
            self.assertEqual(MS.main(["--dry"]), 0)
            self.assertEqual(MS.main(["--dry", "--probe-paid-only"]), 0)
        self.assertEqual(seen_skip_flags, [True, False])

    def test_gate_invalidates_cached_model_marked_paid_only_skipped(self):
        import time as _time
        now_ts = _time.time()
        sel_at = datetime.datetime.fromtimestamp(now_ts - 60, tz=datetime.timezone.utc).isoformat()
        sel = {
            "at": sel_at,
            "selected": "gemini-4-hydrogen",
            "top5": ["gemini-4-hydrogen"],
            "unavailable": [],
            "paid_only_skipped": ["gemini-4-carbon"],
        }

        class Resp:
            status_code = 200
            def json(self):
                return {"models": [_m("gemini-4-carbon"), _m("gemini-4-hydrogen")]}

        with mock.patch.object(gate.GS, "load_selection", return_value=sel), \
             mock.patch.object(gate.GS, "selection_chain", return_value=["gemini-4-hydrogen"]), \
             mock.patch.object(gate.GS, "load_prior", return_value=({}, set())), \
             mock.patch.object(gate.requests, "get", return_value=Resp()), \
             mock.patch.object(gate, "_probe_ok") as probe_mock:
            gs = {"llm_model": "gemini-4-carbon", "llm_model_at": now_ts}
            picked = gate._llm_model("KEY", gs)
        self.assertEqual(picked, "gemini-4-hydrogen")
        probe_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
