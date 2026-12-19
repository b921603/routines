"""Offline regression tests for Phase A fixes in routines:
- A1: lib/ntfy.py (3-contract, Unicode/emoji, URL & bare topic, invalid URL guard,
      non-SES Cookie isolation across all callers + ob_update standalone fallback)
- A2: cron.yml / ting-ops.yml schedule guard (zero ticks in 16:00-18:59 UTC)
      & cron.yml rebase-push retry loop
- A3: onboard.yml zero secret/token prefix printing
- A4: gate.py (no month_decided deadlock, 30-day rolling window, log[-60:]),
      onboard_podcast.py (dynamic sanitized CH_DESC, zero Krista Tippett, zero 搬運,
      standalone bundles lib/ntfy.py),
      ob_update.py (ensure_ob_group uploads cover & passes non-empty thumb,
      idempotent ensure_group_cover),
      auto_onboard.py (inputs.first_run == "true" string)
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

import yaml

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _sub in ("lib", "podcast", "jobs"):
    _p = os.path.join(_ROOT, _sub)
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ntfy as NTFY  # noqa: E402
import ob_update as OB  # noqa: E402
import bulwark_update as BW  # noqa: E402
import engine_kit as EK  # noqa: E402
import fleet_conductor as FC  # noqa: E402
import shift_guard as SG  # noqa: E402
import triage as TR  # noqa: E402
import account_alloc as AL  # noqa: E402
import gate as GATE  # noqa: E402
import onboard_podcast as ONB  # noqa: E402
import auto_onboard as AO  # noqa: E402
import patrol as PT  # noqa: E402


class _Resp:
    def __init__(self, status=200, text="ok", json_data=None):
        self.status_code = status
        self.text = text if isinstance(text, str) else json.dumps(text)
        self._json = json_data

    def json(self):
        if self._json is not None:
            return self._json
        return json.loads(self.text)


class PhaseANtfyTests(unittest.TestCase):
    def test_split_ntfy_url_matrix(self):
        self.assertEqual(
            NTFY.split_ntfy_url("https://ntfy.sh/my-topic"),
            ("https://ntfy.sh/", "my-topic"),
        )
        self.assertEqual(
            NTFY.split_ntfy_url("https://ntfy.sh/my-topic/"),
            ("https://ntfy.sh/", "my-topic"),
        )
        self.assertEqual(
            NTFY.split_ntfy_url("https://push.example.org/sub/my-topic"),
            ("https://push.example.org/sub/", "my-topic"),
        )
        self.assertEqual(
            NTFY.split_ntfy_url("bare-topic"),
            ("https://ntfy.sh/", "bare-topic"),
        )
        self.assertEqual(NTFY.split_ntfy_url("https://ntfy.sh/"), ("", ""))
        self.assertEqual(NTFY.split_ntfy_url("https://ntfy.sh"), ("", ""))
        self.assertEqual(NTFY.split_ntfy_url(""), ("", ""))
        self.assertEqual(NTFY.split_ntfy_url("bad/nested"), ("", ""))
        self.assertEqual(NTFY.split_ntfy_url("ftp://ntfy.sh/my-topic"), ("", ""))
        self.assertEqual(
            NTFY.split_ntfy_url("https://ntfy.sh/my-topic?poll=1#frag"),
            ("https://ntfy.sh/", "my-topic"),
        )
        # Bool priority must default to 3, not coerce True->1 / False->1
        self.assertEqual(NTFY._normalize_prio(True), 3)
        self.assertEqual(NTFY._normalize_prio(False), 3)
        self.assertEqual(NTFY._normalize_prio("not-a-num"), 3)

    def test_send_3contract_unicode_and_error_handling(self):
        captured = []

        def fake_post(url, json=None, timeout=None, **kw):
            captured.append((url, json, timeout, kw))
            return _Resp(200, '{"id":"1"}')

        with mock.patch.object(NTFY.requests, "post", side_effect=fake_post):
            ok = NTFY.send(
                "🤖 全權自動上艦：節目",
                "中文內文＋emoji 🎉",
                prio="4",
                tags=["podcast", "rocket"],
                url="https://ntfy.sh/secret-topic",
            )
        self.assertTrue(ok)
        self.assertEqual(len(captured), 1)
        url, body, timeout, kw = captured[0]
        self.assertEqual(url, "https://ntfy.sh/")
        self.assertEqual(body["topic"], "secret-topic")
        self.assertEqual(body["title"], "🤖 全權自動上艦：節目")
        self.assertEqual(body["message"], "中文內文＋emoji 🎉")
        self.assertIs(type(body["priority"]), int)
        self.assertEqual(body["priority"], 4)
        self.assertEqual(body["tags"], ["podcast", "rocket"])
        self.assertNotIn("headers", kw)

        # Bare topic & priority clamping
        captured.clear()
        with mock.patch.object(NTFY.requests, "post", side_effect=fake_post):
            ok2 = NTFY.send("t", "b", prio=99, url="bare-t")
        self.assertTrue(ok2)
        self.assertEqual(captured[0][0], "https://ntfy.sh/")
        self.assertEqual(captured[0][1]["topic"], "bare-t")
        self.assertEqual(captured[0][1]["priority"], 5)

        # Non-200 logs cleanly and does not raise
        logs = []
        with mock.patch.object(NTFY.requests, "post", return_value=_Resp(400, "bad json")):
            ok3 = NTFY.send("t", "b", url="https://ntfy.sh/top", log=logs.append)
        self.assertFalse(ok3)
        self.assertTrue(any("HTTP 400" in x for x in logs))

        # Transport error logs cleanly and does not raise
        logs.clear()
        with mock.patch.object(NTFY.requests, "post", side_effect=RuntimeError("boom")):
            ok4 = NTFY.send("t", "b", url="https://ntfy.sh/top", log=logs.append)
        self.assertFalse(ok4)
        self.assertTrue(any("boom" in x for x in logs))

        # Empty NTFY_URL is silent no-op
        with mock.patch.dict(os.environ, {"NTFY_URL": ""}), \
             mock.patch.object(NTFY.requests, "post") as mp:
            self.assertFalse(NTFY.send("t", "b"))
            mp.assert_not_called()

    def test_zero_cookie_leak_all_callers_use_standalone_requests_post(self):
        # Poison authenticated Eudic sessions and trap SES.post
        old_ob_ck = OB.SES.headers.get("Cookie")
        old_bw_ck = BW.SES.headers.get("Cookie")
        old_ek_ck = EK.SES.headers.get("Cookie")
        OB.SES.headers["Cookie"] = "EudicWebSession=TOP_SECRET_OB"
        BW.SES.headers["Cookie"] = "EudicWebSession=TOP_SECRET_BW"
        EK.SES.headers["Cookie"] = "EudicWebSession=TOP_SECRET_EK"

        def forbid_ses_post(*a, **kw):
            raise AssertionError("Authenticated SES.post MUST NEVER be used for ntfy!")

        sent = []

        def capture_post(url, json=None, timeout=None, **kw):
            sent.append((url, json, kw))
            return _Resp(200, "ok")

        try:
            with mock.patch.dict(os.environ, {"NTFY_URL": "https://ntfy.sh/fleet-topic"}), \
                 mock.patch.object(OB.SES, "post", side_effect=forbid_ses_post), \
                 mock.patch.object(BW.SES, "post", side_effect=forbid_ses_post), \
                 mock.patch.object(EK.SES, "post", side_effect=forbid_ses_post), \
                 mock.patch.object(NTFY.requests, "post", side_effect=capture_post):
                OB.ntfy("OB 中文通知 🚀", "內容 A", 3)
                BW.ntfy("BW 中文通知", "內容 B", 4)
                EK.ntfy("EK 中文通知", "內容 C", 2)
                FC.ntfy("FC 擁塞告警", "內容 D", 3)
                AO.ntfy("🤖 自動上艦", "內容 E", 3)
                AL._ntfy("AL 告警", "內容 F", 4)
                old_tr = TR.NTFY
                TR.NTFY = "https://ntfy.sh/fleet-topic"
                try:
                    TR.ntfy("TR 診斷", "內容 G", 4)
                finally:
                    TR.NTFY = old_tr
                # Also verify ob_update & account_alloc standalone fallbacks (when _NTFY is None)
                with mock.patch.object(OB, "_NTFY", None):
                    OB.ntfy("Standalone 中文 🛰", "無 lib 降級", 99)
                with mock.patch.object(AL, "_NTFY", None), \
                     mock.patch.dict(os.environ, {"NTFY_URL": "https://ntfy.sh/fleet-topic?poll=1"}):
                    AL._ntfy("Standalone AL", "降級 query", True)

            self.assertEqual(len(sent), 9)
            for url, payload, kw in sent:
                self.assertEqual(url, "https://ntfy.sh/")
                self.assertEqual(payload["topic"], "fleet-topic")
                self.assertIs(type(payload["priority"]), int)
                self.assertTrue(1 <= payload["priority"] <= 5)
                self.assertNotIn("EudicWebSession", json.dumps(payload))
                self.assertNotIn("headers", kw)
            # Standalone fallback priority clamping & bool guard
            self.assertEqual(sent[-2][1]["priority"], 5)
            self.assertEqual(sent[-1][1]["priority"], 3)
        finally:
            for ses, old in ((OB.SES, old_ob_ck), (BW.SES, old_bw_ck), (EK.SES, old_ek_ck)):
                if old is None:
                    ses.headers.pop("Cookie", None)
                else:
                    ses.headers["Cookie"] = old

    def test_shift_guard_uses_pure_topic_via_lib_ntfy(self):
        sent = []

        def fake_post(url, json=None, timeout=None, **kw):
            sent.append((url, json))
            return _Resp(200, "ok")

        def fake_gh(path, method="GET", **kw):
            if method == "GET":
                return _Resp(200, json_data={
                    "workflow_runs": [{
                        "status": "completed",
                        "run_started_at": "2020-01-01T00:00:00Z",
                        "created_at": "2020-01-01T00:00:00Z",
                    }]
                })
            return _Resp(204, "")

        old_ntfy = SG.NTFY
        SG.NTFY = "https://ntfy.sh/guard-topic"
        try:
            with mock.patch.object(SG, "gh", side_effect=fake_gh), \
                 mock.patch.object(SG.os.path, "exists", return_value=False), \
                 mock.patch.object(SG, "_active_sidecar_backlogs", return_value=[]), \
                 mock.patch.object(NTFY.requests, "post", side_effect=fake_post):
                with self.assertRaises(SystemExit) as cm:
                    SG.main()
            self.assertEqual(cm.exception.code, 0)
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0][0], "https://ntfy.sh/")
            self.assertEqual(sent[0][1]["topic"], "guard-topic")
            self.assertEqual(sent[0][1]["tags"], ["alarm_clock"])
        finally:
            SG.NTFY = old_ntfy

    def test_shift_guard_uses_utc_timegm_not_local_mktime(self):
        # A run started 1 hour ago UTC must NEVER be miscalculated as stale
        now_utc = time.time()
        recent = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_utc - 3600))
        calls = []

        def fake_gh(path, method="GET", **kw):
            calls.append(method)
            return _Resp(200, json_data={
                "workflow_runs": [{
                    "status": "completed",
                    "run_started_at": recent,
                    "created_at": recent,
                }]
            })

        with mock.patch.object(SG, "gh", side_effect=fake_gh), \
             mock.patch.object(SG.os.path, "exists", return_value=False), \
             mock.patch.object(SG, "_active_sidecar_backlogs", return_value=[]):
            SG.main()
        self.assertEqual(calls, ["GET"], "1h-old UTC run must not trigger backfill dispatch")


class PhaseAWorkflowSecurityTests(unittest.TestCase):
    def _load_wf(self, name: str):
        p = os.path.join(_ROOT, ".github", "workflows", name)
        txt = open(p, encoding="utf-8").read()
        return txt, yaml.safe_load(txt)

    def test_onboard_yml_no_secret_prefix_or_extraheader_dump(self):
        txt, doc = self._load_wf("onboard.yml")
        self.assertIsInstance(doc, dict)
        self.assertNotIn("ONB_TOKEN prefix", txt)
        self.assertNotIn("ONB_TOKEN:0:", txt)
        self.assertNotIn("extraheader residue", txt)

    def test_podcast_backfill_yml_uses_lib_ntfy(self):
        txt, doc = self._load_wf("podcast-backfill.yml")
        self.assertIsInstance(doc, dict)
        self.assertIn("import ntfy", txt)
        self.assertIn("ntfy.send(", txt)
        self.assertNotIn('"topic": os.environ["NTFY_URL"]', txt)

    def test_checkin_schedules_avoid_00_to_03_tpe_danger_window(self):
        for wf in ("cron.yml", "ting-ops.yml"):
            txt, doc = self._load_wf(wf)
            # PyYAML 1.1 loads bare `on:` as boolean True
            on_block = doc.get("on") or doc.get(True)
            crons = [item["cron"] for item in on_block["schedule"]]
            self.assertTrue(crons, f"{wf} missing schedule")
            for expr in crons:
                parts = expr.split()
                hour = int(parts[1])
                # 16:00-18:59 UTC == 00:00-02:59 TPE (Eudic cutoff danger window)
                self.assertNotIn(
                    hour, (16, 17, 18),
                    f"{wf} cron {expr!r} falls in 00:00-02:59 TPE danger window",
                )
            if wf == "cron.yml":
                self.assertIn("git pull --rebase", txt)
                self.assertIn("for i in 1 2 3", txt)


class PhaseAAutoOnboardLandmineTests(unittest.TestCase):
    def test_gate_no_month_decided_deadlock_and_keeps_newest_60_logs(self):
        with tempfile.TemporaryDirectory() as d:
            st_dir = os.path.join(d, "state")
            os.makedirs(st_dir, exist_ok=True)
            pol_path = os.path.join(d, "policies.json")
            ps_path = os.path.join(st_dir, "patrol-state.json")
            gs_path = os.path.join(st_dir, "gate-state.json")

            json.dump({
                "pipeline": {
                    "wip_limit": 4,
                    "monthly_pit_budget": 1,
                    "gate_autonomy": "full",
                    "steady_criteria": {"audit_green_days": 7, "completion_target": 0.95},
                }
            }, open(pol_path, "w", encoding="utf-8"))

            green_run = {
                "verdict": "GREEN",
                "pits": [{"family": "ob", "mode": "backlog", "source": "engine",
                          "status": "complete", "completion": 1.0,
                          "true_missing": 0, "follow_lag_days": 0}],
            }
            json.dump({"runs": [green_run] * 7}, open(ps_path, "w", encoding="utf-8"))

            # Seed stale month_decided=True, expired approval (35 days ago), and 65 log entries
            old_ts = time.time() - 35 * 86400
            json.dump({
                "last_open": False,
                "month_decided": True,
                "approvals": [{"at": old_ts, "itunes_id": 100, "name": "Old Pit"}],
                "log": [{"at": f"2026-01-{i:02d}", "seq": i} for i in range(65)],
            }, open(gs_path, "w", encoding="utf-8"))

            cand = [{
                "itunes_id": 999, "name": "Pit Two", "artist": "Host",
                "score": 88.0, "perennial": 14, "legal": "independent",
                "cadence": 1.0, "median_min": 45,
            }]
            fake_dec = {
                "recommend": 999, "valid": True, "reasons": "great",
                "risks": "low", "done_when": "100%", "evidence": "rss",
                "confidence": "high", "model": "mock-model", "net": {},
            }

            old_cwd = os.getcwd()
            old_paths = (GATE.POL, GATE.PSTATE, GATE.GSTATE)
            try:
                os.chdir(d)
                GATE.POL, GATE.PSTATE, GATE.GSTATE = pol_path, ps_path, gs_path
                with mock.patch.object(GATE, "eligible_top", return_value=cand), \
                     mock.patch.object(GATE, "net_decide", return_value=fake_dec) as m_dec, \
                     mock.patch.object(GATE, "_emit_work_order", return_value=True), \
                     mock.patch.object(GATE, "ntfy"):
                    GATE.main()
                    self.assertEqual(m_dec.call_count, 1, "Pit #2 must NOT be deadlocked by month_decided")

                gs1 = json.load(open(gs_path, encoding="utf-8"))
                self.assertNotIn("month_decided", gs1)
                self.assertEqual(len(gs1["approvals"]), 2)
                self.assertEqual(gs1["approvals"][-1]["name"], "Pit Two")
                self.assertEqual(len(gs1["log"]), 60)
                # Newest entry (appended by main()) must be at the tail, not discarded by [:60]
                self.assertEqual(gs1["log"][-1]["decision"], {"recommend": 999, "valid": True})
                self.assertEqual(gs1["log"][0].get("seq"), 6)

                # Immediately re-running within 30 days MUST be blocked by rolling window budget
                with mock.patch.object(GATE, "eligible_top", return_value=cand), \
                     mock.patch.object(GATE, "net_decide", return_value=fake_dec) as m_dec2, \
                     mock.patch.object(GATE, "_emit_work_order", return_value=True), \
                     mock.patch.object(GATE, "ntfy"):
                    GATE.main()
                    self.assertEqual(m_dec2.call_count, 0, "30-day rolling window must block 2nd pit within month")
            finally:
                os.chdir(old_cwd)
                GATE.POL, GATE.PSTATE, GATE.GSTATE = old_paths

    def test_onboard_podcast_dynamic_desc_sanitization_and_no_banned_cands(self):
        # Sanitization removes HTML, CDATA, URLs, and patrol banned words
        dirty = ("<![CDATA[<p>Deep history stories with RSS 同步 &amp; AI 字幕 "
                 "and 官方同步 搬運. Visit https://example.org/promo for more.</p>]]>")
        clean = ONB.sanitize_desc(dirty, "The Rest Is History")
        self.assertIn("Deep history stories", clean)
        self.assertIsNone(PT.BANNED.search(clean))
        self.assertNotIn("https://", clean)
        self.assertNotIn("<p>", clean)

        # Empty / all-banned input falls back cleanly
        fb = ONB.sanitize_desc("RSS 同步 AI 字幕 搬運", "History Extra")
        self.assertIn("History Extra", fb)
        self.assertIsNone(PT.BANNED.search(fb))

        # RSS fetch parses <channel><description> and stops before <item>
        rss_bytes = (
            b"<rss><channel><title>Show</title>"
            b"<description><![CDATA[Conversations on science, art &amp; philosophy.]]></description>"
            b"<item><description>Episode desc should be ignored</description></item>"
            b"</channel></rss>"
        )

        class _FakeStream:
            status_code = 200
            def iter_content(self, chunk_size=16384):
                yield rss_bytes
            def close(self):
                pass

        with mock.patch("requests.get", return_value=_FakeStream()):
            got = ONB.resolve_show_desc("Science Talk", "https://feeds.realshow.org/rss.xml")
        self.assertEqual(got, "Conversations on science, art & philosophy.")

        # Standard RSS 2.0 HTML-escaped tags (&lt;p&gt;...&lt;/p&gt;) and double-escaped tags must be stripped
        escaped = (
            '&lt;p&gt;Welcome to &lt;em&gt;The Rest Is History&lt;/em&gt;! '
            '&amp;lt;b&amp;gt;Bold&amp;lt;/b&amp;gt; '
            '&lt;a href="https://example.org/join"&gt;Join us&lt;/a&gt; '
            'with "quotes" and C:\\path.&lt;/p&gt;'
        )
        clean_esc = ONB.sanitize_desc(escaped, "The Rest Is History")
        self.assertNotIn("<p>", clean_esc)
        self.assertNotIn("<em>", clean_esc)
        self.assertNotIn("<b>", clean_esc)
        self.assertNotIn("<a", clean_esc)
        self.assertNotIn("https://", clean_esc)
        self.assertIn("Welcome to The Rest Is History!", clean_esc)
        self.assertIn("Join us", clean_esc)

        # RSS description containing FORBIDDEN tokens (e.g. "On Being", "Krista Tippett") must not trip residue scan
        tricky = 'Conversations inspired by On Being and Krista Tippett with "quotes" & C:\\ref about science.'
        clean_tricky = ONB.sanitize_desc(tricky, "Soul Science")
        for tok in ONB.FORBIDDEN:
            self.assertNotIn(tok, clean_tricky)
        self.assertIn("science", clean_tricky)

        # Empty CDATA <description> must fall through to <itunes:summary>, and stream must close on non-200
        rss_empty_desc = (
            b"<rss><channel><title>Rome</title>"
            b"<description><![CDATA[   ]]></description>"
            b"<itunes:summary>Deep dives into ancient Rome &amp; Mediterranean history.</itunes:summary>"
            b"<ITEM><description>Ignored item</description></ITEM></channel></rss>"
        )
        closed = []

        class _Stream2:
            def __init__(self, status, payload):
                self.status_code = status
                self._payload = payload
            def iter_content(self, chunk_size=16384):
                yield self._payload
            def close(self):
                closed.append(self.status_code)

        with mock.patch("requests.get", return_value=_Stream2(200, rss_empty_desc)):
            got2 = ONB.resolve_show_desc("Rome Pod", "https://feeds.rome.org/rss.xml")
        self.assertEqual(got2, "Deep dives into ancient Rome & Mediterranean history.")

        with mock.patch("requests.get", return_value=_Stream2(503, b"err")):
            got_err = ONB.fetch_rss_desc("https://feeds.rome.org/rss.xml")
        self.assertEqual(got_err, "")
        self.assertEqual(closed, [200, 503])

        # transform_engine with quotes/backslashes/forbidden tokens in desc produces valid Python with zero residue
        tpl = open(os.path.join(_ROOT, "podcast", "ob_update.py"), encoding="utf-8").read()
        T_tricky = {
            "slug": "soul_sci", "slugu": "SOUL_SCI",
            "name": "Soul Science", "short": "Soul Science",
            "short_l": "soul science", "rss": "https://feeds.realshow.org/rss.xml",
            "desc": tricky, "sha": "abc1234", "slot": 1,
        }
        eng_tricky = ONB.transform_engine(tpl, T_tricky)
        compile(eng_tricky, "soul_sci_update.py", "exec")
        for tok in ONB.FORBIDDEN:
            self.assertNotIn(tok, eng_tricky)

        # transform_engine replaces CH_DESC, strips Krista Tippett, removes "搬運"
        tpl = open(os.path.join(_ROOT, "podcast", "ob_update.py"), encoding="utf-8").read()
        T = {
            "slug": "hist_show", "slugu": "HIST_SHOW",
            "name": "The History Show", "short": "History Show",
            "short_l": "history show", "rss": "https://feeds.realshow.org/rss.xml",
            "desc": got, "sha": "abc1234", "slot": 1,
        }
        eng = ONB.transform_engine(tpl, T)
        self.assertNotIn("Krista Tippett", eng)
        self.assertNotIn("SES.post", eng)
        m_cands = re.search(r"^CH_NAME_CANDS = (\[[^\n]+\])", eng, re.M)
        self.assertIsNotNone(m_cands)
        cands_val = json.loads(m_cands.group(1))
        self.assertTrue(cands_val)
        for cand in cands_val:
            self.assertNotIn("搬運", cand)
            self.assertIsNone(PT.BANNED.search(cand))
        m_desc = re.search(r'^CH_DESC = ("(?:\\.|[^"\\])*")', eng, re.M)
        self.assertIsNotNone(m_desc)
        desc_val = json.loads(m_desc.group(1))
        self.assertEqual(desc_val, got)
        self.assertIsNone(PT.BANNED.search(desc_val))

    def test_ob_update_ensure_ob_group_and_ensure_group_cover(self):
        with tempfile.TemporaryDirectory() as d:
            old_g, old_b = OB.OB_GANCHOR, OB.BINDS
            OB.OB_GANCHOR = os.path.join(d, "ob_group.json")
            OB.BINDS = os.path.join(d, "ob_binds.json")
            try:
                # 1) New group creation uploads cover and passes non-empty thumb;
                #    if server still returns empty Thumb after create, ensure_group_cover patches it!
                state = {"created": False, "patched": False}
                create_payloads = []
                update_payloads = []

                def fake_req(method, url, **kw):
                    if "UploadTingFile" in url:
                        return _Resp(200, json_data={"success": True, "fileId": "fid-cover-1"})
                    if "CreatePrivateChannel" in url and "itemtype=7" in url:
                        state["created"] = True
                        create_payloads.append(kw.get("data") or {})
                        return _Resp(200, '{"success":true}')
                    if "UpdatePrivateChannel" in url and "itemtype=7" in url:
                        state["patched"] = True
                        update_payloads.append(kw.get("data") or {})
                        return _Resp(200, '{"success":true}')
                    if "GetPrivateGroups" in url:
                        if not state["created"]:
                            return _Resp(200, json_data={"channelList": {"UploadedChannels": []}})
                        thumb_url = "https://static.eudic.net/fid-cover-1.jpg" if state["patched"] else ""
                        return _Resp(200, json_data={"channelList": {"UploadedChannels": [{
                            "Id": "gid-new", "Name": OB.OB_GROUP,
                            "ChannelType": "2", "TotalMediaCount": 1,
                            "Thumb": thumb_url, "Description": OB.CH_DESC,
                        }]}})
                    if "AddChannelsToPrivateGroup" in url:
                        return _Resp(200, '{"success":true}')
                    return _Resp(200, '{"success":true}')

                with mock.patch.object(OB, "req", side_effect=fake_req), \
                     mock.patch.object(OB, "feed_channel_art", return_value=b"\xff\xd8jpg-bytes") as m_art, \
                     mock.patch.object(OB.time, "sleep"):
                    OB.ensure_ob_group("cid-1")

                self.assertEqual(len(create_payloads), 1)
                self.assertEqual(create_payloads[0]["thumb"], "fid-cover-1")
                self.assertEqual(len(update_payloads), 1)
                self.assertEqual(update_payloads[0]["thumb"], "fid-cover-1")
                # Pre-uploaded fid reused without fetching RSS a second time
                self.assertEqual(m_art.call_count, 1)

                # 2) Idempotency: group already has valid Thumb -> zero uploads/updates
                with mock.patch.object(OB, "req") as m_req, \
                     mock.patch.object(OB, "feed_channel_art") as m_art2:
                    ok = OB.ensure_group_cover("gid-new", grp={
                        "Id": "gid-new", "Name": OB.OB_GROUP,
                        "Thumb": "https://static.eudic.net/existing.jpg",
                    })
                self.assertTrue(ok)
                m_req.assert_not_called()
                m_art2.assert_not_called()

                # 3) CreatePrivateChannel rejects non-empty thumb -> fallback thumb="" + ensure_group_cover patches
                st3 = {"created": False, "patched": False}
                c3, u3 = [], []
                up_idx = [0]

                def fake_req_fallback(method, url, **kw):
                    if "UploadTingFile" in url:
                        up_idx[0] += 1
                        return _Resp(200, json_data={"success": True, "fileId": f"fid-{up_idx[0]}"})
                    if "CreatePrivateChannel" in url and "itemtype=7" in url:
                        d_in = kw.get("data") or {}
                        c3.append(d_in.get("thumb", ""))
                        if d_in.get("thumb"):
                            return _Resp(200, '{"success":false,"error":"上传文件路径不合法"}')
                        st3["created"] = True
                        return _Resp(200, '{"success":true}')
                    if "UpdatePrivateChannel" in url and "itemtype=7" in url:
                        u3.append((kw.get("data") or {}).get("thumb", ""))
                        st3["patched"] = True
                        return _Resp(200, '{"success":true}')
                    if "GetPrivateGroups" in url:
                        if not st3["created"]:
                            return _Resp(200, json_data={"channelList": {"UploadedChannels": []}})
                        th = "https://static.eudic.net/fid-2.jpg" if st3["patched"] else ""
                        return _Resp(200, json_data={"channelList": {"UploadedChannels": [{
                            "Id": "gid-fb", "Name": OB.OB_GROUP,
                            "ChannelType": "2", "TotalMediaCount": 0,
                            "Thumb": th, "Description": OB.CH_DESC,
                        }]}})
                    return _Resp(200, '{"success":true}')

                OB.OB_GANCHOR = os.path.join(d, "ob_group_fb.json")
                OB.BINDS = os.path.join(d, "ob_binds_fb.json")
                with mock.patch.object(OB, "req", side_effect=fake_req_fallback), \
                     mock.patch.object(OB, "feed_channel_art", return_value=b"\xff\xd8jpg-bytes"), \
                     mock.patch.object(OB.time, "sleep"):
                    OB.ensure_ob_group("cid-fb")
                self.assertEqual(c3, ["fid-1", ""], "must retry create with empty thumb if thumb rejected")
                self.assertEqual(u3, ["fid-2"], "ensure_group_cover must upload fresh fid and patch")

                # 4) Pre-uploaded fid consumed by CreatePrivateChannel -> ensure_group_cover re-uploads fresh fid
                u4 = []
                patched4 = [False]

                def fake_req_consumed(method, url, **kw):
                    if "UploadTingFile" in url:
                        return _Resp(200, json_data={"success": True, "fileId": "fid-fresh"})
                    if "UpdatePrivateChannel" in url and "itemtype=7" in url:
                        th_in = (kw.get("data") or {}).get("thumb", "")
                        u4.append(th_in)
                        if th_in == "fid-stale":
                            return _Resp(200, '{"success":false,"error":"上传文件路径不合法"}')
                        patched4[0] = True
                        return _Resp(200, '{"success":true}')
                    if "GetPrivateGroups" in url:
                        th = "https://static.eudic.net/fid-fresh.jpg" if patched4[0] else ""
                        return _Resp(200, json_data={"channelList": {"UploadedChannels": [{
                            "Id": "gid-c", "Name": OB.OB_GROUP, "Thumb": th,
                        }]}})
                    return _Resp(200, '{"success":true}')

                with mock.patch.object(OB, "req", side_effect=fake_req_consumed), \
                     mock.patch.object(OB, "feed_channel_art", return_value=b"\xff\xd8jpg-bytes"):
                    ok4 = OB.ensure_group_cover("gid-c", grp={
                        "Id": "gid-c", "Name": OB.OB_GROUP, "Thumb": "",
                    }, pre_fid="fid-stale")
                self.assertTrue(ok4)
                self.assertIn("fid-stale", u4)
                self.assertEqual(u4[-1], "fid-fresh")
            finally:
                OB.OB_GANCHOR, OB.BINDS = old_g, old_b

    def test_auto_onboard_passes_first_run_as_string_true(self):
        with tempfile.TemporaryDirectory() as d:
            wo_path = os.path.join(d, "wo.json")
            json.dump({
                "name": "Fresh History Pod",
                "feed_url": "https://feeds.example.org/fresh.xml",
            }, open(wo_path, "w", encoding="utf-8"))

            dispatched = []

            def fake_dispatch(token, repo, payload):
                dispatched.append(payload)
                return 204, ""

            with mock.patch.object(sys, "argv", ["auto_onboard.py", "--file", wo_path]), \
                 mock.patch.dict(os.environ, {"GH_TOKEN": "tok", "GITHUB_REPOSITORY": "b921603/routines"}), \
                 mock.patch.object(AO, "post_dispatch", side_effect=fake_dispatch), \
                 mock.patch.object(AO, "ntfy"):
                rc = AO.main()

            self.assertEqual(rc, 0)
            self.assertEqual(len(dispatched), 1)
            first_run = dispatched[0]["inputs"]["first_run"]
            self.assertIs(type(first_run), str)
            self.assertEqual(first_run, "true")


if __name__ == "__main__":
    unittest.main()
