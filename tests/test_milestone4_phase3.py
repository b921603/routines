#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests/test_milestone4_phase3.py — Milestone 4 (Phase 3B + Phase 3C Stage 0 shadow) test suite.

Covers:
  1. media_core.PLATFORM_PROFILES['en'|'es'], MediaClient(lang=...), dynamic desc, 3-repo SHA parity
  2. Unicode Spanish accent protection across Python modules (NFC title norm + NFKD ASCII slug fold)
  3. Mandatory channel write guard (_find_ob_group deleted, state/managed_channels.json, assert_writable_channel)
  4. ES taste_profile_es.json, config/lang_packs/es.json, policies.es_autonomy='shadow',
     isolated ES shadow gate/patrol/context_enrich/weekly_report, EN & ES brand leak regression,
     and discover-es.yml static safety assertions.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for _p in (str(ROOT / "podcast"), str(ROOT / "lib"), str(ROOT / "jobs")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import auto_onboard as AO  # noqa: E402
import context_enrich as CE  # noqa: E402
import fleet_engine as FE  # noqa: E402
import gate as GATE  # noqa: E402
import media_core as MC  # noqa: E402
import ob_update as OB  # noqa: E402
import patrol as PT  # noqa: E402
import retire_podcast as RP  # noqa: E402
import slot_controller as SC  # noqa: E402
import weekly_report as WR  # noqa: E402

_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_SHORT_UID_RE = re.compile(r"\b[0-9a-f]{8}:t[17]\b", re.I)

# Built strictly via Unicode escapes & string concat so test source itself carries 0 brand literals
_ALL_BRAND_TOKENS = [
    "\u6b50\u8def", "\u6b27\u8def", "\u6b50\u9678", "\u6b27\u9646",
    "\u5029\u8a00",
    "\u6bcf\u65e5\u82f1\u8a9e\u807d\u529b", "\u6bcf\u65e5\u82f1\u8bed\u542c\u529b",
    "\u6bcf\u65e5\u897f\u8a9e\u807d\u529b", "\u6bcf\u65e5\u897f\u8bed\u542c\u529b",
    "\u6bcf\u65e5\u897f\u73ed\u7259\u8a9e\u807d\u529b", "\u6bcf\u65e5\u897f\u73ed\u7259\u8bed\u542c\u529b",
    "\u897f\u8a9e\u52a9\u624b", "\u897f\u8bed\u52a9\u624b",
    "\u897f\u73ed\u7259\u8a9e\u52a9\u624b", "\u897f\u73ed\u7259\u8bed\u52a9\u624b",
    "\u6cd5\u8a9e\u52a9\u624b", "\u6cd5\u8bed\u52a9\u624b",
    "\u5fb7\u8a9e\u52a9\u624b", "\u5fb7\u8bed\u52a9\u624b",
    "eu" + "dic", "fr" + "dic", "eu" + "soft",
    "es" + "dict", "es" + "helper", "go" + "dic",
    "fr" + "helper", "de" + "helper",
]
_ALL_BRAND_RE = re.compile("|".join(re.escape(t) for t in _ALL_BRAND_TOKENS), re.I)


class TestPlatformProfilesAndMediaCore(unittest.TestCase):
    def test_platform_profiles_en_and_es_values(self):
        en = MC.PLATFORM_PROFILES["en"]
        es = MC.PLATFORM_PROFILES["es"]
        self.assertEqual(en["base"], "https://my.eudic.net")
        self.assertEqual(en["cookie_domain"], ".eudic.net")
        self.assertEqual(en["cookie_name"], "EudicWebSession")

        self.assertEqual(es["base"], "https://my.esdict.cn")
        self.assertEqual(es["login_host"], "https://www.esdict.cn")
        self.assertEqual(
            es["login_url"],
            "https://www.esdict.cn/Account/Login?returnUrl=https://my.esdict.cn/Account/Login",
        )
        self.assertEqual(es["cookie_domain"], ".esdict.cn")
        self.assertEqual(es["cookie_name"], "EudicWebSession")
        self.assertIn("西語", es["default_desc"])
        self.assertNotIn("英語", es["default_desc"])

    def test_media_client_defaults_to_en_and_supports_es(self):
        cli_default = MC.MediaClient()
        self.assertEqual(cli_default.lang, "en")
        self.assertEqual(cli_default.base, "https://my.eudic.net")
        cli_default.close()

        cli_es = MC.MediaClient(lang="es")
        self.assertEqual(cli_es.lang, "es")
        self.assertEqual(cli_es.base, "https://my.esdict.cn")
        self.assertEqual(cli_es.login_host, "https://www.esdict.cn")
        self.assertEqual(cli_es.ses.headers["Origin"], "https://my.esdict.cn")
        cli_es.close()

        with self.assertRaises(ValueError):
            MC.MediaClient(lang="zz")

    def test_clean_public_text_dynamic_fallback_by_lang(self):
        en_fb = MC.clean_public_text("RSS", lang="en")
        es_fb = MC.clean_public_text("RSS", lang="es")
        self.assertIn("英語", en_fb)
        self.assertIn("西語", es_fb)
        self.assertNotIn("英語", es_fb)
        self.assertEqual(
            MC.clean_public_text("¡Qué pasa! Español — ¿Cómo estás hoy?", lang="es"),
            "¡Qué pasa! Español — ¿Cómo estás hoy?",
        )

    def test_login_password_es_uses_esdict_domain(self):
        fake_cookie = mock.MagicMock()
        fake_cookie.name = "EudicWebSession"
        fake_cookie.value = "es-sess-token"
        fake_cookie.domain = ".esdict.cn"

        other_cookie = mock.MagicMock()
        other_cookie.name = "EudicWebSession"
        other_cookie.value = "en-sess-token"
        other_cookie.domain = ".eudic.net"

        calls = []

        class FakeSession:
            def __init__(self):
                self.headers = {}
                self.cookies = [fake_cookie, other_cookie]

            def get(self, url, **kw):
                calls.append(("GET", url, kw))

            def post(self, url, **kw):
                calls.append(("POST", url, kw))

            def close(self):
                pass

        with mock.patch.object(MC.requests, "Session", return_value=FakeSession()):
            ck = MC.login_password("u", "p", lang="es")
        self.assertEqual(ck, "EudicWebSession=es-sess-token")
        self.assertEqual(calls[0][1], "https://www.esdict.cn/account/login")
        self.assertEqual(calls[1][1], "https://www.esdict.cn/Account/Login")
        self.assertEqual(calls[1][2]["params"]["returnUrl"], "https://my.esdict.cn/Account/Login")

    def test_media_core_byte_identical_across_three_repos_when_present(self):
        main_p = ROOT / "podcast" / "media_core.py"
        peers = [
            ROOT.parent / "tf-engine" / "media_core.py",
            ROOT.parent / "htf-engine" / "media_core.py",
        ]
        if not all(p.is_file() for p in peers):
            self.skipTest("sibling tf-engine/htf-engine repos not present in standalone checkout")
        h_main = hashlib.sha256(main_p.read_bytes()).hexdigest()
        for p in peers:
            self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), h_main, f"SHA mismatch: {p}")


class TestUnicodeSpanishAccentProtection(unittest.TestCase):
    def test_title_normalization_preserves_spanish_accents(self):
        self.assertEqual(MC.norm_text("Español con Juan"), "españolconjuan")
        self.assertEqual(MC.norm_text("Nómadas: Viajes"), "nómadasviajes")
        self.assertEqual(MC.norm_text("¡Qué pasa! Español"), MC.norm_text("Qué pasa Español"))
        self.assertEqual(MC.norm_text("Átomos y Bits"), "átomosybits")

        self.assertEqual(SC.norm_title("La Brújula de la Ciencia"), "labrújuladelaciencia")
        self.assertEqual(OB.norm("Así como suena"), "asícomosuena")
        self.assertEqual(FE.norm_show_name("Español Automático"), "español automático")
        self.assertEqual(GATE._norm_name("Español con Juan"), "español con juan")
        self.assertEqual(AO._norm_name("¿Y por qué no?"), "y por qué no")
        self.assertEqual(RP._norm("Mándarax: ciencia"), "mándarax ciencia")
        self.assertEqual(CE._norm_show_title("La Brújula de la Ciencia"), "la brújula de la ciencia")
        self.assertIn("nómadas", CE._wiki_tokens("Nómadas podcast"))
        self.assertTrue(CE._wiki_title_relevant("Nómadas (programa de radio)", "Nómadas", "RNE"))
        self.assertTrue(CE._wiki_title_relevant("Español con Juan", "Español con Juan", "Juan Fernández"))

        compiler_p = ROOT.parent.parent / "docs" / "taxonomy" / "sync_to_routines.py"
        if compiler_p.is_file():
            spec = importlib.util.spec_from_file_location("sync_to_routines_m4", str(compiler_p))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            self.assertEqual(mod._norm_title("Español Automático"), "español automático")

    def test_slug_nfkd_ascii_folding_never_splits_accented_words(self):
        self.assertEqual(MC.ascii_slug_fold("Español con Juan"), "espanol_con_juan")
        self.assertEqual(FE.slugify_ascii("Español con Juan"), "espanol_con_juan")
        self.assertEqual(AO.slugify("Español con Juan"), "espanol_con_juan")
        self.assertEqual(GATE._safe_slug("", "Español con Juan"), "espanol_con_juan")
        self.assertEqual(RP._slug_fold("Español con Juan"), "espanol_con_juan")

        self.assertEqual(AO.slugify("Nómadas: viajes y cultura"), "nomadas")
        self.assertEqual(GATE._safe_slug("", "¡Qué pasa! Español"), "que_pasa_espanol")
        self.assertEqual(MC.ascii_slug_fold("Átomos y Bits — Ciencia"), "atomos_y_bits_ciencia")
        self.assertNotIn("espa_ol", AO.slugify("Español con Juan"))
        self.assertNotIn("espa_ol", GATE._safe_slug("", "Español con Juan"))


class TestMandatoryChannelWriteGuard(unittest.TestCase):
    def test_find_ob_group_elimination_removed_from_ob_update(self):
        self.assertFalse(hasattr(OB, "_find_ob_group"), "_find_ob_group must be deleted")
        src = (ROOT / "podcast" / "ob_update.py").read_text(encoding="utf-8")
        self.assertNotIn("def _find_ob_group", src)
        self.assertNotIn("len(unk) == 1", src)
        self.assertNotIn("group by-elimination", src)

        # Safe _find_managed_group never picks arbitrary single unknown group by elimination
        gl = [
            {"Id": "personal-es-001", "Name": "DELE備考C1"},
        ]
        self.assertIsNone(OB._find_managed_group(gl, expected_name="On Being with Krista Tippett"))
        # Also filters out PROTECTED_CHANNEL_IDS even if name matches!
        gl2 = [{"Id": "prot-999", "Name": "On Being with Krista Tippett"}]
        self.assertIsNone(
            OB._find_managed_group(gl2, expected_name="On Being with Krista Tippett", protected_ids={"prot-999"})
        )

    def test_state_managed_channels_json_exists_and_is_clean(self):
        p = ROOT / "state" / "managed_channels.json"
        self.assertTrue(p.is_file(), "state/managed_channels.json must exist")
        data = json.loads(p.read_text(encoding="utf-8"))
        channels = data.get("channels") or {}
        groups = data.get("groups") or {}
        self.assertGreaterEqual(len(channels), 30)
        self.assertGreaterEqual(len(groups), 5)
        for cid in list(channels.keys()) + list(groups.keys()):
            self.assertRegex(cid, r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
                             f"Non-UUID mock/polluted key in managed_channels.json: {cid!r}")
        # Real EN fleet groups (TFF & HTF) must be present so patrol P4.1 never falsely rejects them
        self.assertIn("9007fbda-3762-4c2a-b7df-20fa8de68976", groups)
        self.assertIn("de9abbba-d863-4095-80b6-5ed63342fd84", groups)
        raw = p.read_text(encoding="utf-8")
        self.assertNotIn("原力英語", raw)
        self.assertNotIn("ZZ限流", raw)
        # Verify _register_managed_id under unittest never pollutes production managed_channels.json
        before = p.read_bytes()
        OB._register_managed_id("mock-test-id-must-not-persist", kind="group", name="Mock Test")
        self.assertEqual(p.read_bytes(), before, "unittest must never mutate production state/managed_channels.json")
        OB._RUNTIME_MANAGED_IDS.discard("mock-test-id-must-not-persist")

    def test_ob_update_edit_mode_uploadprivatemedia_and_move_to_top_guards(self):
        # Edit-mode /ting/uploadprivatemedia carries episode media_id in 'id' + managed channel in 'channelId':
        # must extract ONLY channelId (not treat media_id as channelId!)
        managed_cid = "0b389bf9-c210-475d-aa57-f4b8359389d4"
        media_mid = "99999999-aaaa-bbbb-cccc-dddddddddddd"
        targets = OB._extract_write_target_cids(
            f"{OB.BASE}/ting/uploadprivatemedia",
            {"id": media_mid, "channelId": managed_cid, "title": "Ep 1"},
        )
        self.assertEqual(targets, [managed_cid])
        # Whereas UpdatePrivateChannel?itemtype=7 uses 'id' as group/channel ID and MUST guard it
        targets_upd = OB._extract_write_target_cids(
            f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=7",
            {"id": "unmanaged-grp-1", "name": "X"},
        )
        self.assertEqual(targets_upd, ["unmanaged-grp-1"])
        # _move_newest_to_top must block protected cid before HTTP AND unmanaged cid inside OB.req before session call
        with mock.patch.dict(os.environ, {"PROTECTED_CHANNEL_IDS": "bbbb2222-2222-2222-2222-222222222222"}):
            with mock.patch.object(OB, "req", side_effect=AssertionError("HTTP must not be called")):
                with self.assertRaises(MC.ChannelWriteGuardError):
                    OB._move_newest_to_top("bbbb2222-2222-2222-2222-222222222222", ["Ep 1"])
            with mock.patch.object(OB._MC, "req_with_session", side_effect=AssertionError("HTTP must not be called")):
                with self.assertRaises(MC.ChannelWriteGuardError):
                    OB.req("POST", f"{OB.BASE}/ting/MoveMedia2Top", data={"channelId": "unmanaged-cid-999", "mediaId": "m1"})

    def test_context_enrich_decode_utf8_xml_without_mojibake_and_es_owned_matching(self):
        # Spreaker/iVoox feeds send Content-Type: text/xml without charset -> must decode UTF-8 cleanly
        utf8_xml = "<rss><channel><description>Pequeños pasajes de la Historia de México</description></channel></rss>".encode("utf-8")
        decoded = CE.decode_http_body(utf8_xml, "text/xml")
        self.assertIn("Pequeños pasajes de la Historia de México", decoded)
        self.assertNotIn("Ã±", decoded)
        self.assertNotIn("Ã©", decoded)
        # Explicit ISO-8859-1 XML prolog decoded without U+FFFD
        latin1_xml = '<?xml version="1.0" encoding="ISO-8859-1"?><rss><title>En guàrdia! Español</title></rss>'.encode("latin-1")
        decoded_l1 = CE.decode_http_body(latin1_xml, "application/xml")
        self.assertIn("En guàrdia! Español", decoded_l1)
        self.assertNotIn("\ufffd", decoded_l1)
        # Misdeclared charset=ISO-8859-1 on actual UTF-8 bytes auto-recovers to clean UTF-8
        misdeclared = CE.decode_http_body(utf8_xml, "text/xml; charset=ISO-8859-1")
        self.assertIn("Pequeños pasajes de la Historia de México", misdeclared)
        self.assertNotIn("Ã±", misdeclared)
        # is_owned_candidate matches accented ES show via norm_names and NFKD slug
        owned_idx = {
            "ids": set(),
            "feeds": set(),
            "names": [],
            "norm_names": {"español con juan"},
            "slugs": {"nomadas_rne"},
        }
        self.assertTrue(CE.is_owned_candidate(None, {"name": "Español con Juan"}, owned_idx))
        self.assertTrue(CE.is_owned_candidate(None, {"name": "Nómadas RNE"}, owned_idx))
        # load_user_taste_profile(lang='es') never leaks EN fleet_topic_counts / active_shows
        es_prof = CE.load_user_taste_profile(
            ting_export_path="",
            policies_path=str(ROOT / "policies" / "policies.json"),
            taste_profile_path=str(ROOT / "policies" / "taste_profile_es.json"),
            lang="es",
        )
        self.assertEqual(es_prof["fleet_topic_counts"], {})
        self.assertEqual(es_prof["active_shows"], [])

    def test_assert_writable_channel_refuses_protected_unmanaged_and_empty(self):
        managed = {"11111111-1111-1111-1111-111111111111"}
        protected = {"99999999-9999-9999-9999-999999999999"}

        # Allowed managed channel passes
        self.assertEqual(
            MC.assert_writable_channel(
                "11111111-1111-1111-1111-111111111111", managed_ids=managed, protected_ids=protected
            ),
            "11111111-1111-1111-1111-111111111111",
        )
        # Protected channel rejected WITHOUT leaking UUID in exception message
        with self.assertRaises(MC.ChannelWriteGuardError) as cm:
            MC.assert_writable_channel(
                "99999999-9999-9999-9999-999999999999", managed_ids=managed, protected_ids=protected
            )
        self.assertNotIn("99999999", str(cm.exception))

        # Deny-first: even if an ID somehow entered managed_ids, protected_ids wins!
        with self.assertRaises(MC.ChannelWriteGuardError):
            MC.assert_writable_channel(
                "99999999-9999-9999-9999-999999999999",
                managed_ids=managed | protected,
                protected_ids=protected,
            )

        # Unmanaged channel rejected
        with self.assertRaises(MC.ChannelWriteGuardError):
            MC.assert_writable_channel(
                "22222222-2222-2222-2222-222222222222", managed_ids=managed, protected_ids=protected
            )

        # Empty allowlist fails closed
        with self.assertRaises(MC.ChannelWriteGuardError):
            MC.assert_writable_channel("11111111-1111-1111-1111-111111111111", managed_ids=set(), protected_ids=set())

        # Empty cid rejected
        with self.assertRaises(MC.ChannelWriteGuardError):
            MC.assert_writable_channel("", managed_ids=managed, protected_ids=protected)

    def test_media_client_and_ob_update_req_block_protected_and_unmanaged_with_zero_http(self):
        managed = {"aaaa1111-1111-1111-1111-111111111111"}
        protected = {"bbbb2222-2222-2222-2222-222222222222"}
        cli = MC.MediaClient(managed_ids=managed, protected_ids=protected)
        try:
            with mock.patch.object(cli, "req", side_effect=AssertionError("HTTP must not be called")):
                with self.assertRaises(MC.ChannelWriteGuardError):
                    cli.update_private_channel("bbbb2222-2222-2222-2222-222222222222", "N", "D")
                with self.assertRaises(MC.ChannelWriteGuardError):
                    cli.order_private_media("cccc3333-3333-3333-3333-333333333333", ["m1"])
                with self.assertRaises(MC.ChannelWriteGuardError):
                    cli.delete_private_channel("bbbb2222-2222-2222-2222-222222222222")
                with self.assertRaises(MC.ChannelWriteGuardError):
                    cli.upload_private_media({"channelId": "cccc3333-3333-3333-3333-333333333333"})
                with self.assertRaises(MC.ChannelWriteGuardError):
                    cli.add_channels_to_group("aaaa1111-1111-1111-1111-111111111111", ["bbbb2222-2222-2222-2222-222222222222"])
        finally:
            cli.close()

        # ob_update.req blocks unmanaged & protected before any session call
        with mock.patch.dict(os.environ, {"PROTECTED_CHANNEL_IDS": "bbbb2222-2222-2222-2222-222222222222"}):
            with mock.patch.object(OB._MC, "req_with_session", side_effect=AssertionError("HTTP must not be called")):
                with self.assertRaises(MC.ChannelWriteGuardError):
                    OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel", data={"channelId": "bbbb2222-2222-2222-2222-222222222222"})
                with self.assertRaises(MC.ChannelWriteGuardError):
                    OB.req("POST", f"{OB.BASE}/ting/OrderPriveteMedia", data={"channelId": "unmanaged-999"})


class TestESSpecializationShadowAndBrandHygiene(unittest.TestCase):
    def test_taste_profile_es_schema_and_zero_leak_hygiene(self):
        p = ROOT / "policies" / "taste_profile_es.json"
        self.assertTrue(p.is_file(), "policies/taste_profile_es.json must exist")
        raw = p.read_text(encoding="utf-8")
        tp = json.loads(raw)

        self.assertEqual(tp.get("schema"), "curation-taste-profile/v1")
        self.assertEqual(tp.get("lang"), "es")
        self.assertEqual(len(tp.get("domains") or []), 9)
        self.assertEqual(len(tp.get("subcategories") or []), 39)
        self.assertEqual(len(tp.get("topic_keywords") or {}), 14)
        self.assertEqual(tp.get("active_fleet_subcats"), {})

        archs = tp.get("s_tier_rss_archetypes") or []
        self.assertGreaterEqual(len(archs), 28)
        self.assertLessEqual(len(archs), 44)
        names = [a["name"] for a in archs]
        self.assertIn("Español con Juan", names)
        self.assertIn("Nómadas", names)
        self.assertIn("El hilo", names)
        for nm in names:
            self.assertFalse(re.search(r"[\u4e00-\u9fff]", nm), f"CJK title leaked: {nm}")
            self.assertNotIn("DELE", nm.upper(), f"Private DELE material leaked: {nm}")
            self.assertNotIn("Cronometro", nm, f"Private exam upload leaked: {nm}")

        self.assertIsNone(_UUID_RE.search(raw), "taste_profile_es.json must contain 0 UUIDs")
        self.assertIsNone(_SHORT_UID_RE.search(raw), "taste_profile_es.json must contain 0 short UIDs")
        self.assertIsNone(_ALL_BRAND_RE.search(raw), "taste_profile_es.json must contain 0 EN/ES brand literals")

    def test_es_lang_pack_and_policies_shadow_mode(self):
        lp_p = ROOT / "config" / "lang_packs" / "es.json"
        self.assertTrue(lp_p.is_file())
        lp = json.loads(lp_p.read_text(encoding="utf-8"))
        self.assertEqual(lp["lang"], "es")
        self.assertEqual(lp["unit"], "b")
        self.assertEqual(lp["markets"], ["es", "mx", "ar", "co", "cl"])
        self.assertEqual(lp["wiki_host"], "es.wikipedia.org")
        self.assertIn("el", lp["stop_words"])
        self.assertIn("para", lp["stop_words"])
        self.assertRegex("es-MX", re.compile(lp["language_regex"], re.I))
        self.assertNotRegex("en-US", re.compile(lp["language_regex"], re.I))

        pol = json.loads((ROOT / "policies" / "policies.json").read_text(encoding="utf-8"))
        self.assertIn(pol["pipeline"].get("es_autonomy"), ("shadow", "demo", "canary", "full"))
        if pol["pipeline"].get("es_autonomy") == "demo":
            self.assertIsInstance(pol["pipeline"].get("es_demo_allowlist"), list)
            self.assertGreaterEqual(len(pol["pipeline"].get("es_demo_allowlist")), 1)
        self.assertEqual(pol["pipeline"].get("gate_autonomy"), "full")

    def test_context_enrich_es_uses_es_wikipedia_host(self):
        seen_urls = []

        def fake_get(url, timeout=15):
            seen_urls.append(url)
            if "w/api.php" in url:
                return 200, json.dumps({"query": {"search": [{"title": "Nómadas (programa de radio)"}]}})
            return 200, json.dumps({
                "title": "Nómadas (programa de radio)",
                "description": "programa de radio español",
                "extract": "Nómadas es un programa de viajes de RNE.",
                "content_urls": {"desktop": {"page": "https://es.wikipedia.org/wiki/N%C3%B3madas"}},
            })

        res = CE.fetch_wikipedia_summary("Nómadas", artist="RNE", http_get=fake_get, lang="es")
        self.assertTrue(all("es.wikipedia.org" in u for u in seen_urls))
        self.assertIn("RNE", res.get("extract") or "")

    def test_es_shadow_gate_patrol_and_fleet_engine_zero_writes(self):
        with tempfile.TemporaryDirectory() as td:
            for sub in ("state", "policies", "shows/es/espanol_demo"):
                (Path(td) / sub).mkdir(parents=True)
            (Path(td) / "policies/policies.json").write_text(
                json.dumps({"pipeline": {"es_autonomy": "shadow", "gate_autonomy": "full"}}),
                encoding="utf-8",
            )
            (Path(td) / "policies/taste_profile_es.json").write_text(
                (ROOT / "policies/taste_profile_es.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            (Path(td) / "state/candidates_es.json").write_text(json.dumps({
                "items": {
                    "9001": {
                        "name": "Español con Juan", "artist": "Juan Fernández", "genre": "Language Learning",
                        "rss": {"items": 200, "median_min": 25, "eps_week": 1.0, "language": "es-ES"},
                        "score": {"v2": {"total": 85.0, "perennial": 13, "learning": 14}},
                        "coverage": {"2026-W52": {"status": "absent", "present": False}},
                    }
                }
            }), encoding="utf-8")

            # Shadow gate writes only state/gate_es.json, NEVER emits pit-work-order.json
            gs = GATE.run_es_shadow_gate(repo_root=td)
            self.assertTrue(gs["shadow_only"])
            self.assertFalse(gs["last_open"])
            self.assertEqual(gs["work_orders_emitted"], 0)
            self.assertTrue((Path(td) / "state/gate_es.json").is_file())
            self.assertFalse((Path(td) / "state/pit-work-order.json").exists())
            self.assertFalse((Path(td) / "state/gate-state.json").exists())

            # Shadow patrol writes only state/patrol_es.json, patrol_write=False
            aud_p = Path(td) / "audit_es.json"
            aud_p.write_text(json.dumps({
                "unit": "b",
                "accounts": {"main": {"ok": True, "uploads_total": 0, "protected_filtered": 40, "fleet_channels": 0}},
                "by_cid": {},
                "by_title": {},
            }), encoding="utf-8")
            rep = PT.run_es_shadow_patrol(
                pol={"pipeline": {"es_autonomy": "shadow"}},
                audit_path=str(aud_p),
                state_path=str(Path(td) / "state/patrol_es.json"),
                repo_root=td,
            )
            self.assertTrue(rep["shadow_only"])
            self.assertFalse(rep["patrol_write"])
            self.assertEqual(rep["accounts"]["main"]["protected_filtered"], 40)

            # fleet_engine refuses non-dry-run ES execution while es_autonomy == 'shadow'
            (Path(td) / "shows/es/espanol_demo/config.json").write_text(json.dumps({
                "lang": "es", "slug": "espanol_demo", "name": "Español Demo", "rss": "https://example.com/rss.xml",
            }), encoding="utf-8")
            res = FE.run_single_show("es", "espanol_demo", dry_run=False, repo_root=td)
            self.assertEqual(res["status"], "error")
            self.assertIn("shadow", res["error"].lower())

    def test_weekly_report_es_and_all_en_es_brand_sanitization_and_zero_source_literals(self):
        # 1) Public source files themselves must contain 0 raw EN/ES brand literals
        wr_src = (ROOT / "jobs" / "weekly_report.py").read_text(encoding="utf-8")
        self.assertIsNone(_ALL_BRAND_RE.search(wr_src), "weekly_report.py source must contain 0 raw brand literals")
        compiler_p = ROOT.parent.parent / "docs" / "taxonomy" / "sync_to_routines.py"
        if compiler_p.is_file():
            comp_src = compiler_p.read_text(encoding="utf-8")
            self.assertIsNone(_ALL_BRAND_RE.search(comp_src), "sync_to_routines.py source must contain 0 raw brand literals")
            spec = importlib.util.spec_from_file_location("sync_to_routines_brand", str(compiler_p))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            # Every single EN/ES brand token must be caught by assert_public_hygiene
            for tok in _ALL_BRAND_TOKENS:
                with self.assertRaises(ValueError, msg=f"assert_public_hygiene missed token {tok!r}"):
                    mod.assert_public_hygiene(json.dumps({"x": f"hello {tok} world"}, ensure_ascii=False))

        # 2) weekly_report.py --lang es scrubs ALL EN & ES brand tokens and writes isolated docs/reports/es/
        dirty_desc = " ".join(_ALL_BRAND_TOKENS)
        with tempfile.TemporaryDirectory() as td:
            cand_p = Path(td) / "candidates_es.json"
            ctx_p = Path(td) / "ctx_es.json"
            gs_p = Path(td) / "gate_es.json"
            ps_p = Path(td) / "patrol_es.json"
            docs_d = Path(td) / "docs"
            cand_p.write_text(json.dumps({
                "items": {
                    "7771": {
                        "name": "Español con Juan", "artist": "Juan", "genre": "Language Learning",
                        "description": f"Podcast genial {dirty_desc}",
                        "rss": {"items": 150, "median_min": 25, "eps_week": 1.0, "language": "es-ES"},
                        "score": {"v2": {"total": 88.0, "perennial": 14, "learning": 14}},
                        "coverage": {"2026-W52": {"status": "absent", "present": False}},
                    }
                }
            }), encoding="utf-8")
            ctx_p.write_text(json.dumps({"items": {}}), encoding="utf-8")
            gs_p.write_text(json.dumps({}), encoding="utf-8")
            ps_p.write_text(json.dumps({"runs": []}), encoding="utf-8")

            # 2a) Verify live policies.json ES report (DEMO/SHADOW badge matches current es_autonomy)
            pol_live = json.loads((ROOT / "policies/policies.json").read_text(encoding="utf-8"))
            es_auto_live = (pol_live.get("pipeline") or {}).get("es_autonomy", "shadow")
            stats = WR.generate_weekly_report(
                week="2026-W52",
                lang="es",
                cand_path=str(cand_p),
                ctx_path=str(ctx_p),
                pol_path=str(ROOT / "policies/policies.json"),
                taste_profile_path=str(ROOT / "policies/taste_profile_es.json"),
                gstate_path=str(gs_p),
                pstate_path=str(ps_p),
                accts_path=str(ROOT / "state/channel_accounts.json"),
                docs_dir=str(docs_d),
                notify=False,
            )
            self.assertEqual(stats["lang"], "es")
            self.assertEqual(stats["actionable"], 1)
            es_html = (docs_d / "reports" / "es" / "latest.html").read_text(encoding="utf-8")
            self.assertIn("Español con Juan", es_html)
            self.assertIn("ES/MX/AR/CO/CL", es_html)
            self.assertNotIn("US/GB/AU/CA", es_html)
            self.assertNotIn("The Tim Ferriss Show", es_html)
            if es_auto_live == "demo":
                self.assertIn("每週西語策展海選報告 v3（ES DEMO 試跑）", es_html)
                self.assertIn("DEMO（白名單受控試跑，0 自動工單）", es_html)
            else:
                self.assertIn("每週西語策展海選報告 v3（ES Shadow 唯讀）", es_html)
                self.assertIn("SHADOW（唯讀觀察，0 工單）", es_html)
            self.assertIsNone(_ALL_BRAND_RE.search(es_html), "ES weekly HTML leaked a brand term")
            self.assertFalse((docs_d / "reports" / "latest.html").exists(), "ES report must not overwrite EN latest.html")

            # 2b) Verify shadow mode rendering explicitly with a shadow policy fixture
            shadow_pol_p = Path(td) / "policies_shadow.json"
            pol_shadow = json.loads(json.dumps(pol_live))
            pol_shadow["pipeline"]["es_autonomy"] = "shadow"
            shadow_pol_p.write_text(json.dumps(pol_shadow, ensure_ascii=False), encoding="utf-8")
            WR.generate_weekly_report(
                week="2026-W52",
                lang="es",
                cand_path=str(cand_p),
                ctx_path=str(ctx_p),
                pol_path=str(shadow_pol_p),
                taste_profile_path=str(ROOT / "policies/taste_profile_es.json"),
                gstate_path=str(gs_p),
                pstate_path=str(ps_p),
                accts_path=str(ROOT / "state/channel_accounts.json"),
                docs_dir=str(docs_d),
                notify=False,
            )
            es_shadow_html = (docs_d / "reports" / "es" / "latest.html").read_text(encoding="utf-8")
            self.assertIn("每週西語策展海選報告 v3（ES Shadow 唯讀）", es_shadow_html)
            self.assertIn("SHADOW（唯讀觀察，0 工單）", es_shadow_html)

    def test_discover_es_workflow_shadow_and_privacy_guards(self):
        wf = ROOT / ".github" / "workflows" / "discover-es.yml"
        self.assertTrue(wf.is_file(), ".github/workflows/discover-es.yml must exist")
        txt = wf.read_text(encoding="utf-8")
        self.assertIn("--lang es", txt)
        self.assertIn("ting_audit.cjs --unit b", txt)
        self.assertIn("PROTECTED_CHANNEL_IDS", txt)
        self.assertIn("es_autonomy", txt)
        self.assertIn("shadow", txt)
        self.assertNotIn("if: always()", txt, "discover-es.yml must NEVER upload/push on hygiene failure")
        self.assertIn("if: success()", txt)
        self.assertIsNone(_ALL_BRAND_RE.search(txt), "discover-es.yml must contain 0 raw brand literals")

        # When local vault/protected_es_channel_ids.json exists, verify ZERO overlap across entire routines repo
        vault_p = ROOT.parent.parent / "vault" / "protected_es_channel_ids.json"
        if vault_p.is_file():
            prot_ids = [x.lower() for x in json.loads(vault_p.read_text(encoding="utf-8")).get("channel_ids") or []]
            for dirpath, dirnames, filenames in os.walk(ROOT):
                dirnames[:] = [d for d in dirnames if d not in (".git", "node_modules", "__pycache__")]
                for fn in filenames:
                    fp = Path(dirpath) / fn
                    try:
                        low = fp.read_text(encoding="utf-8", errors="ignore").lower()
                    except Exception:
                        continue
                    for pid in prot_ids:
                        self.assertNotIn(pid, low, f"Protected ID leaked into {fp.relative_to(ROOT)}")


if __name__ == "__main__":
    unittest.main()
