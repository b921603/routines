#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Comprehensive offline tests for Post-Ignition Recovery (C1-C4).

Covers:
  - C1: freshness.py 5-doc parsing, promo date pricing, circuit breaker + ntfy alert,
        gemini_selector.py zero-hardcode ranking (gemini-helium > gemini-4-hydrogen > 3.8-flash),
        deprecated & auto_routed_to filtering, resolve_thinking_config, should_omit_temperature,
        probe_model HTTP 400 retry without thinkingConfig, select_best modelVersion dedup (top_k=5),
        gate.py _llm_model #1 recovery, thinkingConfig injection, empty_answer_only_thought fix,
        _net_call 429 fast-skip, 503/timeout single retry, zero sticky downgrade, safe hold + prio-4 ntfy.
  - C2: onboard.yml & fleet-upgrade.yml checkout@v6 token (no extraheader hack), patrol.yml ordering,
        auto_onboard.py dispatched vs consumed + mark_onboarded atomic reconciliation,
        gate.py _pending_work_order hard lock, auto-reconcile, >2h stale alert, and approval exclusion.
  - C3: Ghost states purged, ob_update.py ensure_channel_cover cached GetPrivateChannels fix,
        retire_podcast.py + retire.yml series_anchor cleanup, P4.1 ai_subtitle_requeue live promotion.
  - C4: ntfy.py 3-attempt retry (0s/2s/5s, timeout=15s) on RequestException/5xx/429, no retry on 4xx.
"""
from __future__ import annotations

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
for _sub in ("lib", "podcast", "steward", "jobs"):
    _p = str(ROOT / _sub)
    if _p not in sys.path:
        sys.path.insert(0, _p)

import freshness as FR  # noqa: E402
import gemini_selector as GS  # noqa: E402
import gate as GATE  # noqa: E402
import auto_onboard as AO  # noqa: E402
import retire_podcast as RP  # noqa: E402
import ob_update as OB  # noqa: E402
import ntfy as NTFY  # noqa: E402


SAMPLE_MODELS_MD = """
## Gemini 4 {#gemini-4}

Gemini Carbon — Our strongest reasoning model for complex software engineering.
*   *Model code* `gemini-4-carbon`

Gemini Neon — Frontier-level intelligence with fast task completion.
*   *Model code* `gemini-4-neon`

Gemini Helium — Best-in-class intelligence with speed and efficiency for high-volume workloads.
*   *Model code* `gemini-helium`

## All Gemini 4 models {#all-gemini-4-models}
> `gemini-4-argon` is [deprecated](/docs/deprecations#gemini-4-models). Effective December 15, 2026, API requests to `gemini-4-argon` from existing projects automatically route to [`gemini-4-carbon`](/docs/models/gemini-4-carbon).

<table><tbody>
<tr><td>[Gemini Carbon](/docs/models/gemini-4-carbon)</td><td>`gemini-4-carbon`</td></tr>
<tr><td>[Gemini Neon](/docs/models/gemini-4-neon)</td><td>`gemini-4-neon`</td></tr>
<tr><td>[Gemini Helium](/docs/models/gemini-helium)</td><td>`gemini-helium`</td></tr>
<tr><td>[Gemini Hydrogen](/docs/models/gemini-4-hydrogen)</td><td>`gemini-4-hydrogen`</td></tr>
</tbody></table>

## Gemini 3 {#gemini-3}
[Gemini 3.8 Flash](/docs/models/gemini-3.8-flash) — Stable — Previous-gen Flash.
[Gemini 3.6 Flash](/docs/models/gemini-3.6-flash) — Stable — Balanced Flash.
[Gemini 3.5 Flash-Lite](/docs/models/gemini-3.5-flash-lite) — Stable — Fastest lite.
[Gemini 3.1 Flash-Lite](/docs/models/gemini-3.1-flash-lite) — Stable — Earlier lite.

## Gemini 2.5 Flash-Lite {#gemini-25-flash-lite}
<table><tbody><tr><td>`gemini-2.5-flash-lite`</td></tr></tbody></table>
"""

SAMPLE_CHOOSING_MD = """
## General-purpose and reasoning models {#reasoning-models}
| Model | Speed | Thinking levels | Price per 1M tokens (input / output) |
| :--- | :--- | :--- | :--- |
| [`gemini-4-carbon`](/docs/models/gemini-4-carbon) | Deliberate | `low`, `medium` (default), `high` | $4.00 / $20.00 |
| [`gemini-4-neon`](/docs/models/gemini-4-neon) | Moderate | `low`, `medium`, `high` (default), `xhigh` | $3.00 / $15.00 |
| [`gemini-helium`](/docs/models/gemini-helium) | Fast | `minimal`, `low`, `medium`, `high` (default), `xhigh` | $1.50 / $7.50 |
| [`gemini-3.5-flash-lite`](/docs/models/gemini-3.5-flash-lite) | Fastest | `minimal` (default), `low`, `medium`, `high` | $0.30 / $2.50 |
"""

SAMPLE_DEPRECATIONS_MD = """
## Gemini 4 models {#gemini-4-models}
<table><tbody>
<tr><td>`gemini-helium`</td><td>December 18, 2026</td><td>No shutdown date announced</td><td></td></tr>
<tr><td>`gemini-4-neon`</td><td>November 18, 2026</td><td>No shutdown date announced</td><td></td></tr>
<tr><td>`gemini-4-hydrogen`</td><td>November 12, 2026</td><td>No shutdown date announced</td><td></td></tr>
<tr><td>`gemini-4-carbon`</td><td>November 10, 2026</td><td>No shutdown date announced</td><td></td></tr>
</tbody></table>
### Deprecated models {#gemini-4-deprecated-models}
<table><tbody>
<tr><td>`gemini-4-argon`</td><td>October 13, 2026</td><td>December 15, 2026</td><td>`gemini-4-carbon` (automatically route to `gemini-4-carbon`)</td></tr>
</tbody></table>

## Gemini 3 models {#gemini-3-models}
<table><tbody>
<tr><td>`gemini-3.8-flash`</td><td>September 2, 2026</td><td>No shutdown date announced</td><td></td></tr>
<tr><td>`gemini-3.7-flash`</td><td>August 13, 2026</td><td>N/A</td><td>`gemini-3.8-flash` (`gemini-3.7-flash` automatically routes API requests to `gemini-3.8-flash`)</td></tr>
<tr><td>`gemini-3.6-flash`</td><td>July 21, 2026</td><td>No shutdown date announced</td><td></td></tr>
<tr><td>`gemini-3.5-flash-lite`</td><td>July 21, 2026</td><td>No shutdown date announced</td><td></td></tr>
<tr><td>`gemini-3.5-flash`</td><td>May 19, 2026</td><td>N/A</td><td>`gemini-3.6-flash` (`gemini-3.5-flash` automatically routes API requests to `gemini-3.6-flash`)</td></tr>
<tr><td>`gemini-3.1-flash-lite`</td><td>May 7, 2026</td><td>May 7, 2027</td><td>`gemini-3.5-flash-lite`</td></tr>
</tbody></table>
### Deprecated models {#gemini-3-deprecated-models}
<table><tbody>
<tr><td>`gemini-3.1-flash-lite-preview`</td><td>March 3, 2026</td><td>May 25, 2026</td><td>`gemini-3.1-flash-lite`</td></tr>
</tbody></table>

## Gemini 2.5 Pro models {#gemini-2.5-pro-models}
> `gemini-2.5-pro` is deprecated. API requests to `gemini-2.5-pro` automatically route to the replacement model, [`gemini-3.8-flash`](/docs/models/gemini-3.8-flash).

## Gemini 2.5 Flash models {#gemini-2.5-flash-models}
> `gemini-2.5-flash` is deprecated. API requests to `gemini-2.5-flash` automatically route to the replacement model, [`gemini-3.5-flash-lite`](/docs/models/gemini-3.5-flash-lite).
"""

SAMPLE_THINKING_MD = """
| Model | Default Thinking | Levels Supported |
| --- | --- | --- |
| gemini-4-carbon | On (medium) | low, medium, high |
| gemini-4-neon | On (high) | low, medium, high, xhigh |
| gemini-helium | On (high) | minimal, low, medium, high, xhigh |
| gemini-4-hydrogen | On (high) | low, medium, high, xhigh |
| gemini-3.8-flash | On (medium) | low, medium, high |
| gemini-3.6-flash | On (medium) | minimal, low, medium, high |
| gemini-3.5-flash-lite | On (minimal) | minimal, low, medium, high |
| gemini-3.1-flash-lite | On (minimal) | minimal, low, medium, high |
| gemini-2.5-flash-lite | Off | low, medium, high |
"""

SAMPLE_PRICING_MD = """
## Gemini Carbon {#gemini-4-carbon}
<table><tbody>
<tr><td>Input price</td><td>Not available</td><td>$4.00</td></tr>
<tr><td>Output price (including thinking tokens)</td><td>Not available</td><td>$20.00</td></tr>
</tbody></table>

## Gemini Neon {#gemini-4-neon}
<table><tbody>
<tr><td>Input price</td><td>Not available</td><td>$3.00</td></tr>
<tr><td>Output price (including thinking tokens)</td><td>Not available</td><td>$15.00</td></tr>
</tbody></table>

## Gemini Helium {#gemini-helium}
<table><tbody>
<tr><td>Input price</td><td>Free of charge</td><td>$1.50</td></tr>
<tr><td>Output price (including thinking tokens)</td><td>Free of charge</td><td>$7.50</td></tr>
</tbody></table>

## Gemini Hydrogen {#gemini-4-hydrogen}
<table><tbody>
<tr><td>Input price</td><td>Free of charge</td><td>$1.50</td></tr>
<tr><td>Output price (including thinking tokens)</td><td>Free of charge</td><td>$7.50</td></tr>
</tbody></table>

## Gemini 3.8 Flash {#gemini-3.8-flash}
<table><tbody>
<tr><td>Input price</td><td>Free of charge</td><td>$0.75 through December 31, 2026. $1.50 starting January 1, 2027.</td></tr>
<tr><td>Output price (including thinking tokens)</td><td>Free of charge</td><td>$3.75 through December 31, 2026. $7.50 starting January 1, 2027.</td></tr>
</tbody></table>

## Gemini 3.6 Flash {#gemini-3.6-flash}
<table><tbody>
<tr><td>Output price (including thinking tokens)</td><td>Free of charge</td><td>$3.75 through December 31, 2026. $7.50 starting January 1, 2027.</td></tr>
</tbody></table>

## Gemini 3.5 Flash-Lite {#gemini-3.5-flash-lite}
<table><tbody>
<tr><td>Output price (including thinking tokens)</td><td>Free of charge</td><td>$2.50</td></tr>
</tbody></table>

## Gemini 3.1 Flash-Lite {#gemini-3.1-flash-lite}
<table><tbody>
<tr><td>Output price (including thinking tokens)</td><td>Free of charge</td><td>$1.50</td></tr>
</tbody></table>

## Gemini 2.5 Flash-Lite {#gemini-2.5-flash-lite}
<table><tbody>
<tr><td>Output price (including thinking tokens)</td><td>Free of charge</td><td>$0.40</td></tr>
</tbody></table>
"""


def _m(name, methods=("generateContent",)):
    return {"name": f"models/{name}", "displayName": name, "supportedGenerationMethods": list(methods)}


class _FakeResp:
    def __init__(self, code, body):
        self.status_code = code
        self._body = body

    def json(self):
        return json.loads(self._body) if isinstance(self._body, str) else self._body

    @property
    def text(self):
        return self._body if isinstance(self._body, str) else json.dumps(self._body)


class TestC1FreshnessSelectorAndGateThinking(unittest.TestCase):
    def _sample_docs(self):
        return {
            "models": SAMPLE_MODELS_MD,
            "choosing": SAMPLE_CHOOSING_MD,
            "deprecations": SAMPLE_DEPRECATIONS_MD,
            "thinking": SAMPLE_THINKING_MD,
            "pricing": SAMPLE_PRICING_MD,
        }

    def test_freshness_parses_5_docs_aliases_and_promo_pricing_dates(self):
        d_2026 = datetime.date(2026, 12, 19)
        d_2027 = datetime.date(2027, 1, 2)
        parsed = FR.parse_docs(self._sample_docs(), today=d_2026)

        # Gen-4 codename-only gemini-helium parsed completely without hardcoding
        he = parsed["gemini-helium"]
        self.assertEqual(he["gen"], 4.0)
        self.assertTrue(he["featured"])
        self.assertEqual(he["release_date"], "2026-12-18")
        self.assertEqual(he["thinking_default"], "high")
        self.assertEqual(he["thinking_levels"], ["minimal", "low", "medium", "high", "xhigh"])
        self.assertTrue(he["free_tier"])
        self.assertEqual(he["output_price_usd"], 7.5)
        self.assertEqual(he["price_band"], "mid")

        # All 6 deprecated / auto_routed_to aliases accurately extracted
        expected_routes = {
            "gemini-3.7-flash": "gemini-3.8-flash",
            "gemini-3.5-flash": "gemini-3.6-flash",
            "gemini-4-argon": "gemini-4-carbon",
            "gemini-2.5-pro": "gemini-3.8-flash",
            "gemini-2.5-flash": "gemini-3.5-flash-lite",
            "gemini-3.1-flash-lite-preview": "gemini-3.1-flash-lite",
        }
        for src, dst in expected_routes.items():
            self.assertEqual(parsed[src]["auto_routed_to"], dst, f"{src} auto_routed_to mismatch")

        # Promo date pricing: $3.75 in Dec 2026 -> $7.50 in Jan 2027, both in 'mid' band
        self.assertEqual(parsed["gemini-3.8-flash"]["output_price_usd"], 3.75)
        self.assertEqual(parsed["gemini-3.8-flash"]["price_band"], "mid")
        parsed_2027 = FR.parse_docs(self._sample_docs(), today=d_2027)
        self.assertEqual(parsed_2027["gemini-3.8-flash"]["output_price_usd"], 7.5)
        self.assertEqual(parsed_2027["gemini-3.8-flash"]["price_band"], "mid")

    def test_freshness_circuit_breaker_refuses_overwrite_on_low_count_or_50pct_drop(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "prior.json")
            orig = {
                "schema_version": 2,
                "models": {f"gemini-4-m{i}": {"deprecated": False, "auto_routed_to": ""} for i in range(20)},
            }
            Path(p).write_text(json.dumps(orig), encoding="utf-8")

            # Case 1: active < 5 -> refuse overwrite and send ntfy alert
            tiny_docs = "## Gemini 4\n*Model code* `gemini-helium`\n"
            with mock.patch.object(FR, "_alert") as m_alert:
                FR.main(fetch_fn=lambda u: tiny_docs if "models.md" in u else "", prior_path=p)
            self.assertEqual(json.loads(Path(p).read_text(encoding="utf-8")), orig)
            m_alert.assert_called_once()

            # Case 2: active == 6 (< 50% of prev 20) -> refuse overwrite and alert
            six_docs = "## Gemini 4\n" + "\n".join(f"*Model code* `gemini-4-x{i}`" for i in range(6))
            with mock.patch.object(FR, "_alert") as m_alert2:
                FR.main(fetch_fn=lambda u: six_docs if "models.md" in u else "", prior_path=p)
            self.assertEqual(json.loads(Path(p).read_text(encoding="utf-8")), orig)
            m_alert2.assert_called_once()

            # Case 3: single core doc (deprecations.md) fetch fails while other 4 succeed -> refuse overwrite & alert
            sample = self._sample_docs()
            def fetch_dep_fail(url):
                if "deprecations.md" in url:
                    raise TimeoutError("deprecations timeout")
                for k, u in FR.DOCS.items():
                    if u == url:
                        return sample[k]
                return ""
            with mock.patch.object(FR, "_alert") as m_alert3:
                FR.main(fetch_fn=fetch_dep_fail, prior_path=p)
            self.assertEqual(json.loads(Path(p).read_text(encoding="utf-8")), orig)
            m_alert3.assert_called_once()

    def test_zero_hardcode_ranking_puts_helium_ahead_of_hydrogen_and_filters_aliases(self):
        parsed = FR.parse_docs(self._sample_docs(), today=datetime.date(2026, 12, 19))
        payload = FR.build_prior_payload(self._sample_docs(), parsed)
        prior_meta = payload["models"]
        prior_scores = payload["scores"]
        dep = {k for k, v in prior_meta.items() if v.get("deprecated") or v.get("auto_routed_to")}

        roster = [
            _m("gemini-4-argon"),
            _m("gemini-4-carbon"),
            _m("gemini-4-neon"),
            _m("gemini-helium"),
            _m("gemini-4-hydrogen"),
            _m("gemini-3.8-flash"),
            _m("gemini-3.7-flash"),
            _m("gemini-3.6-flash"),
            _m("gemini-3.5-flash"),
            _m("gemini-3.5-flash-lite"),
            _m("gemini-3.1-flash-lite"),
            _m("gemini-3.1-flash-lite-preview"),
            _m("gemini-2.5-pro"),
            _m("gemini-2.5-flash"),
            _m("gemini-2.5-flash-lite"),
            _m("gemini-flash-latest"),
            _m("gemini-flash-lite-latest"),
            _m("gemma-4-31b-it"),
        ]
        ranked = GS.rank_candidates(roster, prior_scores=prior_scores, deprecated=dep, prior_meta=prior_meta)
        # All 6 deprecated/auto-routed aliases excluded
        for bad in ("gemini-4-argon", "gemini-3.7-flash", "gemini-3.5-flash",
                    "gemini-3.1-flash-lite-preview", "gemini-2.5-pro", "gemini-2.5-flash"):
            self.assertNotIn(bad, ranked)

        # Codename-only gemini-helium ranks #3 overall (ahead of hydrogen & 3.8-flash), NEVER #19/21!
        self.assertEqual(ranked[:5], [
            "gemini-4-carbon",
            "gemini-4-neon",
            "gemini-helium",
            "gemini-4-hydrogen",
            "gemini-3.8-flash",
        ])
        self.assertLess(ranked.index("gemini-3.8-flash"), ranked.index("gemini-3.6-flash"))
        self.assertLess(ranked.index("gemini-3.6-flash"), ranked.index("gemini-flash-latest"))
        self.assertLess(ranked.index("gemini-3.5-flash-lite"), ranked.index("gemini-3.1-flash-lite"))
        self.assertLess(ranked.index("gemini-3.1-flash-lite"), ranked.index("gemini-flash-lite-latest"))
        self.assertLess(ranked.index("gemini-flash-lite-latest"), ranked.index("gemini-2.5-flash-lite"))
        self.assertLess(ranked.index("gemini-2.5-flash-lite"), ranked.index("gemma-4-31b-it"))

    def test_thinking_config_and_omit_temperature_rules(self):
        parsed = FR.parse_docs(self._sample_docs(), today=datetime.date(2026, 12, 19))
        pm = FR.build_prior_payload(self._sample_docs(), parsed)["models"]

        # Gemini 4 / helium: omit temperature = True; thinkingLevel emitted
        self.assertTrue(GS.should_omit_temperature("gemini-helium", prior_meta=pm))
        self.assertTrue(GS.should_omit_temperature("gemini-4-hydrogen", prior_meta=pm))
        self.assertFalse(GS.should_omit_temperature("gemini-3.8-flash", prior_meta=pm))
        self.assertFalse(GS.should_omit_temperature("gemini-2.5-flash-lite", prior_meta=pm))
        self.assertFalse(GS.should_omit_temperature("gemma-4-31b-it", prior_meta=pm))

        # resolve_thinking_config: ONLY for Gemini 3+/4+, NEVER Gemini 2.5 or Gemma
        self.assertEqual(GS.resolve_thinking_config("gemini-helium", "high", pm), {"thinkingLevel": "HIGH"})
        self.assertEqual(GS.resolve_thinking_config("gemini-helium", "minimal", pm), {"thinkingLevel": "MINIMAL"})
        # gemini-4-hydrogen doesn't support minimal -> clamps to LOW
        self.assertEqual(GS.resolve_thinking_config("gemini-4-hydrogen", "minimal", pm), {"thinkingLevel": "LOW"})
        self.assertEqual(GS.resolve_thinking_config("gemini-3.8-flash", "high", pm), {"thinkingLevel": "HIGH"})
        self.assertIsNone(GS.resolve_thinking_config("gemini-2.5-flash-lite", "high", pm))
        self.assertIsNone(GS.resolve_thinking_config("gemma-4-31b-it", "high", pm))
        self.assertIsNone(GS.resolve_thinking_config("mockjudge-x-9.9-pro", "high", pm))

    def test_probe_model_http400_retries_without_thinking_and_select_best_dedups_model_version(self):
        parsed = FR.parse_docs(self._sample_docs(), today=datetime.date(2026, 12, 19))
        pm = FR.build_prior_payload(self._sample_docs(), parsed)["models"]

        # 1) probe_model retries once without thinkingConfig on HTTP 400
        seen = []
        def fake_post_400(url, headers, body, timeout):
            seen.append(dict(body["generationConfig"]))
            if "thinkingConfig" in body["generationConfig"]:
                return 400, {"error": {"message": "thinkingConfig unsupported"}}
            return 200, {"modelVersion": "gemini-helium-001", "candidates": [
                {"finishReason": "STOP", "content": {"parts": [{"text": '{"ok": true}'}]}}
            ]}

        res = GS.probe_model("K", "gemini-helium", http_post=fake_post_400, sleep=lambda _: None, prior_meta=pm)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(len(seen), 2)
        self.assertIn("thinkingConfig", seen[0])
        self.assertNotIn("temperature", seen[0])
        self.assertEqual(seen[0]["maxOutputTokens"], 2048)
        self.assertNotIn("thinkingConfig", seen[1])

        # 2) select_best deduplicates aliases sharing same modelVersion so top_k=5 gets 5 distinct tiers
        mv_map = {
            "gemini-helium": "gemini-helium",
            "gemini-4-hydrogen": "gemini-4-hydrogen",
            "gemini-3.8-flash": "gemini-3.8-flash",
            "gemini-3.6-flash": "gemini-3.6-flash",
            "gemini-flash-latest": "gemini-3.8-flash",        # duplicate backing version!
            "gemini-3.5-flash-lite": "gemini-3.5-flash-lite",
            "gemini-flash-lite-latest": "gemini-3.5-flash-lite",  # duplicate backing version!
            "gemini-3.1-flash-lite": "gemini-3.1-flash-lite",
        }
        with tempfile.TemporaryDirectory() as td:
            prior_p = os.path.join(td, "prior.json")
            Path(prior_p).write_text(json.dumps(FR.build_prior_payload(self._sample_docs(), parsed)), encoding="utf-8")

            def fake_get(url, headers, timeout):
                return 200, {"models": [_m(k) for k in mv_map.keys()]}

            def fake_post(url, headers, body, timeout):
                m = url.split("/models/")[1].split(":")[0]
                return 200, {"modelVersion": mv_map[m], "candidates": [
                    {"finishReason": "STOP", "content": {"parts": [{"text": '{"ok": true}'}]}}
                ]}

            out = GS.select_best("K", top_k=5, pace_s=0, prior_path=prior_p, http_get=fake_get, http_post=fake_post, sleep=lambda _: None)

        self.assertEqual(out["selected"], "gemini-helium")
        self.assertEqual(out["top5"], [
            "gemini-helium",
            "gemini-4-hydrogen",
            "gemini-3.8-flash",
            "gemini-3.6-flash",
            "gemini-3.5-flash-lite",
        ])
        self.assertNotIn("gemini-flash-latest", out["top5"])

    def test_gate_llm_model_recovers_primary_and_empty_thought_and_quota_resilience(self):
        parsed = FR.parse_docs(self._sample_docs(), today=datetime.date(2026, 12, 19))
        pm = FR.build_prior_payload(self._sample_docs(), parsed)["models"]

        # 1) _llm_model always prefers sel_chain[0] over a downgraded cached gs["llm_model"]
        now = time.time()
        gs_downgraded = {"llm_model": "gemini-3.5-flash-lite", "llm_model_at": now - 60}
        with mock.patch.object(GATE.GS, "selection_chain", return_value=["gemini-helium", "gemini-4-hydrogen", "gemini-3.5-flash-lite"]), \
             mock.patch.object(GATE, "_selection_timestamp", return_value=now - 3600), \
             mock.patch.object(GATE.GS, "load_prior_meta", return_value=pm), \
             mock.patch.object(GATE.requests, "get", return_value=_FakeResp(200, {"models": [_m("gemini-helium"), _m("gemini-3.5-flash-lite")]})):
            picked = GATE._llm_model("K", gs_downgraded)
        self.assertEqual(picked, "gemini-helium")

        # 2) _llm_call_raw rejects thought-only response (never leaks thought text!)
        thought_only = _FakeResp(200, {
            "modelVersion": "gemini-helium",
            "candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"thought": True, "text": "secret thought"}]}}],
        })
        seen_req = []
        def fake_post_thought(url, **kw):
            seen_req.append(kw)
            return thought_only
        with mock.patch.object(GATE.GS, "load_prior_meta", return_value=pm), \
             mock.patch.object(GATE.requests, "post", side_effect=fake_post_thought):
            ok, res = GATE._llm_call_raw("K", "gemini-helium", "prompt", probe=False, node="N2_deep")
        self.assertFalse(ok)
        self.assertEqual(res, "empty_answer_only_thought")
        cfg_sent = seen_req[0]["json"]["generationConfig"]
        self.assertEqual(cfg_sent["thinkingConfig"], {"thinkingLevel": "HIGH"})
        self.assertNotIn("temperature", cfg_sent)
        self.assertEqual(cfg_sent["maxOutputTokens"], 16384)
        self.assertEqual(seen_req[0]["timeout"], 120)

        # 3) _net_call fast-skips 429 immediately, retries 503 once, falls back with HIGH thinking, NEVER writes gs["llm_model"]
        calls = []
        sleeps = []
        def fake_post_chain(url, **kw):
            m = url.split("/models/")[1].split(":")[0]
            tcfg = kw["json"]["generationConfig"].get("thinkingConfig")
            calls.append((m, tcfg))
            if m == "gemini-helium":
                return _FakeResp(429, {"error": {"message": "quota"}})
            if m == "gemini-4-hydrogen":
                return _FakeResp(503, {"error": {"message": "overloaded"}})
            return _FakeResp(200, {
                "modelVersion": "gemini-3.8-flash",
                "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '{"veto": false, "fatal_risks": "", "hardening": "ok"}'}]}}],
            })

        gs_net = {"llm_model": "gemini-helium", "llm_model_at": now}
        with mock.patch.object(GATE.GS, "load_prior_meta", return_value=pm), \
             mock.patch.object(GATE.GS, "selection_chain", return_value=["gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash"]), \
             mock.patch.object(GATE.requests, "post", side_effect=fake_post_chain), \
             mock.patch.object(GATE.time, "sleep", side_effect=lambda s: sleeps.append(s)):
            out = GATE._net_call("K", "gemini-helium", "p", "N3_redteam", gs_net, demo=False)
        self.assertEqual(out, {"veto": False, "fatal_risks": "", "hardening": "ok"})
        # helium called ONCE (429 fast-skip, no sleep), hydrogen called TWICE (503 brief retry once), 3.8-flash succeeded with HIGH!
        self.assertEqual([c[0] for c in calls], ["gemini-helium", "gemini-4-hydrogen", "gemini-4-hydrogen", "gemini-3.8-flash"])
        self.assertEqual(calls[-1][1], {"thinkingLevel": "HIGH"})
        self.assertEqual(sleeps, [5])
        # ZERO sticky downgrade: gs["llm_model"] remains #1 primary!
        self.assertEqual(gs_net["llm_model"], "gemini-helium")
        self.assertEqual(gs_net["_net_active_model"], "gemini-3.8-flash")

        # 3b) Within-run _net_failed_models: if N1 failed m1->m2 and N2 fails m2, jump straight to m3 (never re-try m1!)
        n2_calls = []
        def fake_post_n2(url, **kw):
            m = url.split("/models/")[1].split(":")[0]
            n2_calls.append(m)
            if m == "gemini-3.8-flash":
                return _FakeResp(429, {"error": {"message": "quota"}})
            return _FakeResp(200, {
                "modelVersion": "gemini-3.6-flash",
                "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '{"veto": false, "fatal_risks": "", "hardening": "ok"}'}]}}],
            })
        with mock.patch.object(GATE.GS, "load_prior_meta", return_value=pm), \
             mock.patch.object(GATE.GS, "selection_chain", return_value=["gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash"]), \
             mock.patch.object(GATE.requests, "post", side_effect=fake_post_n2), \
             mock.patch.object(GATE.time, "sleep"):
            out2 = GATE._net_call("K", "gemini-helium", "p", "N3_redteam", gs_net, demo=False)
        self.assertEqual(out2, {"veto": False, "fatal_risks": "", "hardening": "ok"})
        self.assertEqual(n2_calls, ["gemini-3.8-flash", "gemini-3.6-flash"])
        self.assertNotIn("gemini-helium", n2_calls)
        self.assertNotIn("gemini-4-hydrogen", n2_calls)

        # 3c) _llm_call_raw HTTP 400 "API key not valid" exits in 1 POST (no wasted thinking step-down retries)
        bad_key_posts = []
        with mock.patch.object(GATE.GS, "load_prior_meta", return_value=pm), \
             mock.patch.object(GATE.requests, "post", side_effect=lambda u, **kw: bad_key_posts.append(u) or _FakeResp(400, {"error": {"message": "API key not valid. Please pass a valid API key."}})):
            ok_bk, err_bk = GATE._llm_call_raw("BAD", "gemini-helium", "p", probe=False, node="N2_deep")
        self.assertFalse(ok_bk)
        self.assertIn("API key not valid", err_bk)
        self.assertEqual(len(bad_key_posts), 1)

        # 3d) _llm_model invalidates deprecated/unavailable cached model even if llm_model_at > selection.json timestamp
        gs_dep_cache = {"llm_model": "gemini-2.5-flash", "llm_model_at": now + 60}
        with mock.patch.object(GATE.GS, "load_selection", return_value={"selected": "gemini-helium", "unavailable": ["gemini-2.5-flash"], "at": "2026-12-19T00:00:00Z"}), \
             mock.patch.object(GATE.GS, "selection_chain", return_value=["gemini-helium", "gemini-4-hydrogen"]), \
             mock.patch.object(GATE.GS, "load_prior", return_value=({}, {"gemini-2.5-flash"})), \
             mock.patch.object(GATE.GS, "load_prior_meta", return_value=pm), \
             mock.patch.object(GATE, "_selection_timestamp", return_value=now - 3600), \
             mock.patch.object(GATE.requests, "get", return_value=_FakeResp(200, {"models": [_m("gemini-helium"), _m("gemini-2.5-flash")]})):
            picked_dep = GATE._llm_model("K", gs_dep_cache)
        self.assertEqual(picked_dep, "gemini-helium")

        # 3e) Real net_decide() all-429 quota exhaustion -> safe HOLD immediately (NEVER falls into _fallback_decide / llm_decide!)
        tried_exhaust = []
        sleeps_exhaust = []
        fake_cands = [{"itunes_id": 101, "name": "Show A", "artist": "Host A", "score": 90, "cadence": 1, "median_min": 50, "desc": "deep"}]
        gs_ex = {"llm_model": "gemini-helium", "llm_model_at": now}
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "FAKE"}, clear=False), \
             mock.patch.object(GATE.GS, "load_prior_meta", return_value=pm), \
             mock.patch.object(GATE.GS, "selection_chain", return_value=["gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash"]), \
             mock.patch.object(GATE, "_llm_model", return_value="gemini-helium"), \
             mock.patch.object(GATE, "_fallback_decide", side_effect=AssertionError("must NEVER call _fallback_decide on quota exhaustion")), \
             mock.patch.object(GATE.requests, "post", side_effect=lambda u, **kw: tried_exhaust.append(u.split("/models/")[1].split(":")[0]) or _FakeResp(429, {"error": {"message": "quota"}})), \
             mock.patch.object(GATE.time, "sleep", side_effect=lambda s: sleeps_exhaust.append(s)):
            dec_ex = GATE.net_decide([], [], fake_cands, {}, gs_ex, demo=False)
        self.assertIsNone(dec_ex)
        self.assertEqual(tried_exhaust, ["gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash"])
        self.assertEqual(sleeps_exhaust, [])
        self.assertIn("http429", gs_ex.get("_net_exhausted_reason", ""))

        # 3f) Real net_decide() N4 quota exhaustion -> safe HOLD (NEVER approves survivors[0] when N4 exhausted!)
        gs_n4ex = {"llm_model": "gemini-helium", "llm_model_at": now}
        def fake_n4_exhaust_post(url, **kw):
            txt = kw["json"]["contents"][0]["parts"][0]["text"]
            if "N4_taste" in txt:
                return _FakeResp(429, {"error": {"message": "quota"}})
            if "N3_redteam" in txt:
                out_j = '{"veto": false, "fatal_risks": "", "hardening": "ok"}'
            elif "N2_deep" in txt:
                out_j = '{"ranked": [{"itunes_id": 101, "intellectual_density": 22, "five_year_evergreen": 22, "craft_and_voice": 22, "complementarity_or_spark": 22, "taste_score_100": 88, "archetype_comparison": "ok"}], "note": "n2"}'
            else:
                out_j = '{"shortlist": [101], "note": "n1", "track_balance_note": "ok"}'
            return _FakeResp(200, {"modelVersion": "gemini-helium", "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": out_j}]}}]})
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "FAKE"}, clear=False), \
             mock.patch.object(GATE.GS, "load_prior_meta", return_value=pm), \
             mock.patch.object(GATE.GS, "selection_chain", return_value=["gemini-helium", "gemini-4-hydrogen"]), \
             mock.patch.object(GATE, "_llm_model", return_value="gemini-helium"), \
             mock.patch.object(GATE.requests, "post", side_effect=fake_n4_exhaust_post), \
             mock.patch.object(GATE.time, "sleep"):
            dec_n4ex = GATE.net_decide([], [], fake_cands, {}, gs_n4ex, demo=False)
        self.assertIsNone(dec_n4ex)
        self.assertIn("http429", gs_n4ex.get("_net_exhausted_reason", ""))

        # 4) All models exhausted -> safe HOLD + priority-4 ntfy (0 approvals, 0 work order)
        with tempfile.TemporaryDirectory() as td:
            st = Path(td) / "state"
            st.mkdir()
            pol_p = Path(td) / "policies.json"
            ps_p = st / "patrol-state.json"
            gs_p = st / "gate-state.json"
            wo_p = st / "pit-work-order.json"
            pol_p.write_text(json.dumps({
                "pipeline": {
                    "backlog_wip_limit": 0, "fleet_max_active_shows": 12,
                    "monthly_pit_budget": 2, "gate_autonomy": "full",
                    "steady_criteria": {"audit_green_days": 7},
                }
            }), encoding="utf-8")
            run_ok = {"verdict": "GREEN", "pits": [{"family": "ob", "mode": "backlog", "source": "engine", "status": "complete", "completion": 1.0, "true_missing": 0, "follow_lag_days": 0}]}
            ps_p.write_text(json.dumps({"runs": [run_ok] * 8}), encoding="utf-8")
            gs_p.write_text(json.dumps({"last_open": True, "approvals": []}), encoding="utf-8")

            ntfy_calls = []
            old = (GATE.POL, GATE.PSTATE, GATE.GSTATE, GATE.WORK_ORDER, os.getcwd())
            try:
                os.chdir(td)
                GATE.POL, GATE.PSTATE, GATE.GSTATE, GATE.WORK_ORDER = str(pol_p), str(ps_p), str(gs_p), str(wo_p)
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "FAKE"}, clear=False), \
                     mock.patch.object(GATE, "eligible_top", return_value=[{"itunes_id": 1, "name": "S", "artist": "A", "score": 80, "cadence": 1, "median_min": 40}]), \
                     mock.patch.object(GATE, "net_decide", side_effect=lambda *a, **kw: a[4].__setitem__("_net_exhausted_reason", "gemini-helium:http429") or None), \
                     mock.patch.object(GATE, "ntfy", side_effect=lambda *a, **kw: ntfy_calls.append((a, kw))):
                    GATE.main()
            finally:
                os.chdir(old[4])
                GATE.POL, GATE.PSTATE, GATE.GSTATE, GATE.WORK_ORDER = old[:4]

            gs_after = json.loads(gs_p.read_text(encoding="utf-8"))
            self.assertEqual(gs_after.get("approvals"), [])
            self.assertFalse(wo_p.exists())
            self.assertTrue(any(a[2] == 4 and "額度耗盡" in a[0] for a, _ in ntfy_calls), ntfy_calls)

            # 5) main() passes repo_root=_active_repo to _pending_work_order (sandbox work order for real-repo slug holds HOLD!)
            wo_p.write_text(json.dumps({"name": "Hardcore Literature", "slug": "hardcore_lit"}), encoding="utf-8")
            old2 = (GATE.POL, GATE.PSTATE, GATE.GSTATE, GATE.WORK_ORDER, os.getcwd())
            try:
                os.chdir(td)
                GATE.POL, GATE.PSTATE, GATE.GSTATE, GATE.WORK_ORDER = str(pol_p), str(ps_p), str(gs_p), str(wo_p)
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False), \
                     mock.patch.object(GATE, "eligible_top", return_value=[]), \
                     mock.patch.object(GATE, "ntfy"):
                    GATE.main()
            finally:
                os.chdir(old2[4])
                GATE.POL, GATE.PSTATE, GATE.GSTATE, GATE.WORK_ORDER = old2[:4]
            self.assertFalse(json.loads(wo_p.read_text(encoding="utf-8")).get("consumed"),
                             "sandbox pending_wo must NOT falsely auto-reconcile against real _REPO sidecar")
            self.assertFalse(json.loads(gs_p.read_text(encoding="utf-8")).get("last_open"))


class TestC2AtomicOnboardAndWorkflowHardening(unittest.TestCase):
    def test_workflows_use_checkout_v6_token_no_extraheader_hack_and_patrol_order(self):
        onb = (ROOT / ".github/workflows/onboard.yml").read_text(encoding="utf-8")
        self.assertIn("token: ${{ secrets.ONBOARD_TOKEN }}", onb)
        self.assertNotIn("extraheader", onb)
        self.assertNotIn("base64 -w0", onb)
        self.assertIn("--mark-onboarded", onb)
        self.assertIn("if: failure()", onb)
        yaml.safe_load(onb)

        fu = (ROOT / ".github/workflows/fleet-upgrade.yml").read_text(encoding="utf-8")
        self.assertIn("secrets.ONBOARD_TOKEN || github.token", fu)
        self.assertIn("if: ${{ github.event_name == 'workflow_dispatch' && inputs.dry_run == false }}", fu)
        self.assertNotIn("extraheader", fu)
        self.assertNotIn("base64 -w0", fu)
        yaml.safe_load(fu)

        pat = yaml.safe_load((ROOT / ".github/workflows/patrol.yml").read_text(encoding="utf-8"))
        names = [s.get("name", "") for s in pat["jobs"]["run"]["steps"]]
        self.assertLess(names.index("keep"), names.index("auto-onboard (work order → onboard dispatch)"))
        self.assertLess(names.index("auto-onboard (work order → onboard dispatch)"), names.index("keep-dispatch (push pit-work-order dispatched state)"))
        kd_step = next(s for s in pat["jobs"]["run"]["steps"] if s.get("name") == "keep-dispatch (push pit-work-order dispatched state)")
        self.assertIn("wo.get(\"consumed\")", kd_step["run"])
        self.assertIn("wo_dispatched.json", kd_step["run"])

        st_wf = yaml.safe_load((ROOT / ".github/workflows/steward-select.yml").read_text(encoding="utf-8"))
        on_blk = st_wf.get("on") or st_wf.get(True)
        self.assertEqual(on_blk["schedule"][0]["cron"], "20 3 * * 1,4")

    def test_grounding_probe_workflow_manual_only_no_schedule(self):
        gp_text = (ROOT / ".github/workflows/grounding-probe.yml").read_text(encoding="utf-8")
        gp_wf = yaml.safe_load(gp_text)
        on_blk = gp_wf.get("on") if "on" in gp_wf else gp_wf.get(True)
        self.assertIsInstance(on_blk, dict)
        self.assertIn("workflow_dispatch", on_blk)
        self.assertNotIn("schedule", on_blk)
        # Ensure no uncommented schedule: or cron: trigger remains
        active_lines = [ln.strip() for ln in gp_text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        self.assertFalse(any(ln.startswith("schedule:") or ln.startswith("- cron:") for ln in active_lines))

    def test_auto_onboard_dispatched_not_consumed_and_atomic_mark_onboarded(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "state").mkdir()
            (Path(td) / "podcast").mkdir()
            wo_p = Path(td) / "state/pit-work-order.json"
            gs_p = Path(td) / "state/gate-state.json"
            wo_p.write_text(json.dumps({
                "name": "Deep Science Pod", "slug": "deep_science",
                "feed_url": "https://example.org/rss.xml", "assigned_acct": "fleet6591",
            }), encoding="utf-8")
            gs_p.write_text(json.dumps({
                "approvals": [{"at": time.time(), "itunes_id": 555, "name": "Deep Science Pod", "slug": "deep_science", "status": "pending_onboard"}]
            }), encoding="utf-8")

            dispatched = []
            with mock.patch.object(sys, "argv", ["auto_onboard.py", "--file", str(wo_p)]), \
                 mock.patch.dict(os.environ, {"GH_TOKEN": "tok", "GITHUB_REPOSITORY": "b921603/routines"}), \
                 mock.patch.object(AO, "post_dispatch", side_effect=lambda t, r, p: dispatched.append(p) or (204, "")), \
                 mock.patch.object(AO, "ntfy"):
                self.assertEqual(AO.main(), 0)
            self.assertEqual(len(dispatched), 1)
            wo_mid = json.loads(wo_p.read_text(encoding="utf-8"))
            self.assertTrue(wo_mid.get("dispatched"))
            self.assertFalse(wo_mid.get("consumed"), "auto_onboard must write dispatched, NOT consumed")

            # Re-running auto_onboard skips already-dispatched work order
            with mock.patch.object(sys, "argv", ["auto_onboard.py", "--file", str(wo_p)]), \
                 mock.patch.dict(os.environ, {"GH_TOKEN": "tok", "GITHUB_REPOSITORY": "b921603/routines"}), \
                 mock.patch.object(AO, "post_dispatch", side_effect=lambda *a: self.fail("must skip dispatched")), \
                 mock.patch.object(AO, "ntfy"):
                self.assertEqual(AO.main(), 0)

            # _pending_work_order still HARD-LOCKS HOLD while sidecar missing, and alerts once if >2h stale
            # Also verify ISO-8601 UTC 'at' parsing when 'ts' is absent
            wo_mid["dispatched"] = {"at": "2020-01-01T00:00:00Z", "slug": "deep_science"}
            wo_p.write_text(json.dumps(wo_mid), encoding="utf-8")
            alerts = []
            with mock.patch.object(GATE, "ntfy", side_effect=lambda *a, **kw: alerts.append(a)):
                pending = GATE._pending_work_order(str(wo_p), repo_root=td)
                pending2 = GATE._pending_work_order(str(wo_p), repo_root=td)
            self.assertIsNotNone(pending)
            self.assertIsNotNone(pending2)
            self.assertEqual(len(alerts), 1, "stale >2h alert must fire exactly once")
            self.assertEqual(alerts[0][2], 4)

            # Atomic mark_onboarded flips consumed + approval status=onboarded
            res = AO.mark_onboarded("deep_science", "Deep Science Pod", assigned_acct="fleet6591", run_id="999", repo_root=td)
            self.assertTrue(res["wo_updated"])
            self.assertEqual(res["approvals_updated"], 1)
            wo_done = json.loads(wo_p.read_text(encoding="utf-8"))
            self.assertTrue(wo_done["consumed"]["onboarded"])
            gs_done = json.loads(gs_p.read_text(encoding="utf-8"))
            self.assertEqual(gs_done["approvals"][0]["status"], "onboarded")
            self.assertIsNone(GATE._pending_work_order(str(wo_p), repo_root=td))

    def test_pending_work_order_auto_reconciles_when_sidecar_exists_and_collect_excludes_recent_approvals(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "state").mkdir()
            (Path(td) / "podcast").mkdir()
            wo_p = Path(td) / "state/pit-work-order.json"
            wo_p.write_text(json.dumps({"name": "Landed Show", "slug": "landed_show"}), encoding="utf-8")
            (Path(td) / "podcast/landed_show_onboard.json").write_text('{"slug": "landed_show"}', encoding="utf-8")
            gs = {"approvals": [{"at": time.time(), "itunes_id": 888, "name": "Landed Show", "slug": "landed_show", "status": "pending_onboard"}]}
            self.assertIsNone(GATE._pending_work_order(str(wo_p), gs=gs, repo_root=td))
            self.assertTrue(json.loads(wo_p.read_text(encoding="utf-8")).get("consumed", {}).get("reconciled"))
            self.assertEqual(gs["approvals"][0]["status"], "onboarded")

        # _collect_eligible excludes recent non-refunded approvals
        elig, *_ = GATE._collect_eligible(
            pol={"pipeline": {"pits": [], "curation": {"funnel_v3": {}}}},
            gs={"approvals": [{"at": time.time() - 600, "itunes_id": 777, "name": "Already Approved", "slug": "already_approved"}]},
            taste_profile={},
            entries_override={
                "777": {"name": "Already Approved", "rss": {"eps_week": 1.0, "median_min": 40, "items": 50},
                        "coverage": {"2026-W51": {"status": "absent"}}, "score": {"v2": {"total": 90}}},
                "778": {"name": "Fresh Candidate", "rss": {"eps_week": 1.0, "median_min": 40, "items": 50},
                        "coverage": {"2026-W51": {"status": "absent"}}, "score": {"v2": {"total": 85}}},
            },
            ctx_override={},
        )
        self.assertEqual([c["itunes_id"] for c in elig], [778])


class TestC3GhostCleanupCoverAndRetire(unittest.TestCase):
    def test_repo_ghost_states_and_p41_live_policy(self):
        pol = json.loads((ROOT / "policies/policies.json").read_text(encoding="utf-8"))
        active_names = {
            str(p.get("search") or "").strip()
            for p in ((pol.get("pipeline") or {}).get("pits") or [])
            if isinstance(p, dict) and p.get("status") != "paused"
        } | set(((pol.get("podcast") or {}).get("owners") or {}).keys())
        # Only shows NOT legitimately onboarded into policies.json are ghosts
        ghosts = tuple(g for g in ("Short History Of...", "The Peter Attia Drive") if g not in active_names)
        self.assertIn("Short History Of...", ghosts)
        gs = json.loads((ROOT / "state/gate-state.json").read_text(encoding="utf-8"))
        for ghost in ghosts:
            self.assertFalse(any(a.get("name") == ghost for a in (gs.get("approvals") or [])))
        for dead_k in ("tier_map", "tier_fp", "tier_model", "tier_scores"):
            self.assertNotIn(dead_k, gs)
        self.assertNotEqual(gs.get("llm_model"), "gemini-3.5-flash-lite")

        ca = json.loads((ROOT / "state/channel_accounts.json").read_text(encoding="utf-8"))
        for ghost in ghosts:
            self.assertNotIn(ghost, ca.get("series_anchor") or {})

        aa = json.loads((ROOT / "state/account-alloc.json").read_text(encoding="utf-8"))
        for ghost in ghosts:
            self.assertFalse(any(d.get("series") == ghost for d in (aa.get("decisions") or [])))

        wo_p = ROOT / "state/pit-work-order.json"
        if wo_p.exists():
            wo = json.loads(wo_p.read_text(encoding="utf-8"))
            self.assertNotIn(wo.get("name"), ghosts)

        p41 = pol["patrol"]["p41"]
        self.assertIn("ai_subtitle_requeue", p41["live_actions"])
        self.assertNotIn("ai_subtitle_requeue", p41["shadow_actions"])
        self.assertIn("episode_cover_repost", p41["shadow_actions"])
        self.assertEqual(p41["max_heals_per_run"], 10)

    def test_ensure_channel_cover_uses_cached_get_private_channels_when_single_endpoint_omits_thumb(self):
        OB._PRIV_CH_CACHE = {"acct": None, "req_id": None, "by_id": None}
        calls = []

        def fake_req(method, url, **kw):
            calls.append(url)
            if "GetPrivateChannel?" in url:
                # Real platform bug: GetPrivateChannel returns channelInfo WITHOUT Thumb!
                return _FakeResp(200, {"success": True, "channelInfo": {"Id": "cid-1", "Name": "On Being"}})
            if url.endswith("GetPrivateChannels"):
                return _FakeResp(200, {"channelList": {"UploadedChannels": [
                    {"Id": "cid-1", "Name": "On Being 001-100", "Thumb": "https://cdn/real-cover.jpg"},
                    {"Id": "cid-2", "Name": "On Being 101-200", "Thumb": "https://cdn/real-cover-2.jpg"},
                ]}})
            raise AssertionError(f"unexpected upload/update call: {url}")

        with mock.patch.object(OB, "req", side_effect=fake_req):
            self.assertTrue(OB.ensure_channel_cover("cid-1", "On Being 001-100"))
            self.assertTrue(OB.ensure_channel_cover("cid-2", "On Being 101-200"))
        # GetPrivateChannels fetched ONCE across both channels, zero UpdatePrivateChannel calls!
        self.assertEqual(sum(1 for u in calls if u.endswith("GetPrivateChannels")), 1)
        self.assertEqual(sum(1 for u in calls if "UpdatePrivateChannel" in u), 0)

    def test_retire_podcast_cleans_series_anchor_and_retire_yml_stages_channel_accounts(self):
        with tempfile.TemporaryDirectory() as td:
            for sub in ("policies", "state", "podcast", "trail"):
                (Path(td) / sub).mkdir()
            (Path(td) / "policies/policies.json").write_text(json.dumps({
                "allocation": {"series_anchor": {"Demo Anchor Show": "fleet6591", "Keep Show": "main"}},
                "pipeline": {"pits": [{"family": "demo_anchor", "search": "Demo Anchor Show", "mode": "backlog"}]},
            }), encoding="utf-8")
            (Path(td) / "state/channel_accounts.json").write_text(json.dumps({
                "series_anchor": {"Demo Anchor Show": "fleet6591", "Keep Show": "main"},
                "channels": {},
            }), encoding="utf-8")
            (Path(td) / "state/gate-state.json").write_text(json.dumps({"approvals": []}), encoding="utf-8")

            res = RP.retire_podcast("demo_anchor", "test retire", repo_root=td, send_ntfy=False)
            self.assertIn("Demo Anchor Show", res["series_anchor_cleaned"])
            ca = json.loads((Path(td) / "state/channel_accounts.json").read_text(encoding="utf-8"))
            pol = json.loads((Path(td) / "policies/policies.json").read_text(encoding="utf-8"))
            self.assertNotIn("Demo Anchor Show", ca["series_anchor"])
            self.assertIn("Keep Show", ca["series_anchor"])
            self.assertNotIn("Demo Anchor Show", pol["allocation"]["series_anchor"])

        # Also test retiring an unlanded ghost show where slug ("ghost_lit") != _norm(title) ("Ghost Literature")
        with tempfile.TemporaryDirectory() as td2:
            for sub in ("policies", "state", "podcast", "trail"):
                (Path(td2) / sub).mkdir()
            (Path(td2) / "policies/policies.json").write_text(json.dumps({
                "allocation": {"series_anchor": {"Ghost Literature": "fleet6591", "Keep Show": "main"}},
                "pipeline": {"pits": []},
            }), encoding="utf-8")
            (Path(td2) / "state/channel_accounts.json").write_text(json.dumps({
                "series_anchor": {"Ghost Literature": "fleet6591", "Keep Show": "main"},
                "channels": {},
            }), encoding="utf-8")
            (Path(td2) / "state/candidates.json").write_text(json.dumps({
                "items": {"9991": {"name": "Ghost Literature", "genres": ["Books"]}}
            }), encoding="utf-8")
            (Path(td2) / "state/gate-state.json").write_text(json.dumps({
                "approvals": [{"at": time.time(), "itunes_id": 9991, "name": "Ghost Literature", "slug": "ghost_lit", "status": "pending_onboard"}]
            }), encoding="utf-8")
            (Path(td2) / "state/pit-work-order.json").write_text(json.dumps({
                "name": "Ghost Literature", "slug": "ghost_lit"
            }), encoding="utf-8")

            res2 = RP.retire_podcast("ghost_lit", "ghost cleanup", repo_root=td2, send_ntfy=False)
            self.assertEqual(res2["title"], "Ghost Literature")
            self.assertTrue(res2["candidate_vetoed"])
            self.assertIn("Ghost Literature", res2["series_anchor_cleaned"])
            ca2 = json.loads((Path(td2) / "state/channel_accounts.json").read_text(encoding="utf-8"))
            self.assertNotIn("Ghost Literature", ca2["series_anchor"])
            self.assertIn("Keep Show", ca2["series_anchor"])

        ret_yml = (ROOT / ".github/workflows/retire.yml").read_text(encoding="utf-8")
        self.assertIn("state/channel_accounts.json", ret_yml)


class TestC4NtfyRetry(unittest.TestCase):
    def test_ntfy_retries_5xx_429_and_request_exception_but_not_400(self):
        sleeps = []
        seq = iter([
            NTFY.requests.ConnectionError("dns fail"),
            _FakeResp(502, "bad gateway"),
            _FakeResp(200, '{"id":"ok"}'),
        ])
        def fake_post(url, **kw):
            self.assertEqual(kw.get("timeout"), 15)
            v = next(seq)
            if isinstance(v, Exception):
                raise v
            return v
        with mock.patch.object(NTFY.requests, "post", side_effect=fake_post):
            ok = NTFY.send("title", "body", url="https://ntfy.sh/test-topic", sleep=lambda s: sleeps.append(s))
        self.assertTrue(ok)
        self.assertEqual(sleeps, [2, 5])

        # HTTP 400 fails immediately without retries
        sleeps2 = []
        calls = []
        def fake_400(url, **kw):
            calls.append(1)
            return _FakeResp(400, "bad req")
        with mock.patch.object(NTFY.requests, "post", side_effect=fake_400):
            ok400 = NTFY.send("t", "b", url="https://ntfy.sh/test-topic", sleep=lambda s: sleeps2.append(s))
        self.assertFalse(ok400)
        self.assertEqual(len(calls), 1)
        self.assertEqual(sleeps2, [])

        # Exhausted 429 returns False after 3 attempts
        sleeps3 = []
        calls3 = []
        with mock.patch.object(NTFY.requests, "post", side_effect=lambda u, **kw: calls3.append(1) or _FakeResp(429, "limit")):
            ok429 = NTFY.send("t", "b", url="https://ntfy.sh/test-topic", sleep=lambda s: sleeps3.append(s))
        self.assertFalse(ok429)
        self.assertEqual(len(calls3), 3)
        self.assertEqual(sleeps3, [2, 5])


if __name__ == "__main__":
    unittest.main()
