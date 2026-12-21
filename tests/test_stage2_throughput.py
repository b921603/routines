"""Offline regression tests for Stage #2 (High-Throughput Backfill Engine + Web RE):
- eudic_slots v3: [skip ci], non-409 PUT degrade (no infinite loop), release() 409 retry,
  update_exp() TTL anchor with 409 retry, configurable poll_s, peek_slots()
- slot_controller: empirical hold/TTL curve, dual-sensor HTML badge & #checkLimitedTip parsing,
  AdaptiveUploadGate (off-peak K=1, peak ramp 1->2->3, storm drop to 1 for 300s, env override,
  2s stagger), SlotController (badge release -> eudic_slots.release, #checkLimitedTip guard,
  AIMD 5->4->5, foreign slot deduction, fallback TTL, fresh-FID ordering)
- ob_update: ff_boot shutil.which, balanced plan_segments, post() VIP needMachineTranslation &
  no dead allowMachineTranslation & no pre-POST _exists & immediate SlotBusyError,
  _process_episode AuthError re-raise & SlotBusyError 0 consec_fail & no hot-loop BatchAiSubtitle
  & no sleep(3), batched _maybe_git_progress, thread-isolated worker Session & pool reset,
  _THUMB post-upload ts & _EPART 60s TTL, O(1) get_private_channel & _move_newest_to_top
- ob_sort: incremental ob_dirty.json, empty dirty early-skip, OB_SORT_ALL=1, sortbys=(0,),
  multi-account OB.routed_acct
- ob-backfill.yml & onboard_podcast: OB_BACKFILL_MAX=180, actions:write, fleet creds on sort,
  guarded continuation step, generated routines ship dispatches fleet-conductor.yml
- fleet_conductor: per-account admission (main + fleet6591 concurrent!) & account resolution
"""
from __future__ import annotations

import datetime
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import requests
import yaml

ROOT = Path(__file__).resolve().parent.parent
for _p in (str(ROOT / "podcast"), str(ROOT / "jobs"), str(ROOT / "lib")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

os.environ.setdefault("SVC_USER", "smoke")
os.environ.setdefault("SVC_PASS", "smoke")

import eudic_slots as ES  # noqa: E402
import slot_controller as SC  # noqa: E402
import ob_update as OB  # noqa: E402
import ob_sort as OSORT  # noqa: E402
import fleet_conductor as FC  # noqa: E402
import onboard_podcast as ONB  # noqa: E402


class _Resp:
    def __init__(self, status_code=200, text="", json_data=None):
        self.status_code = status_code
        self.text = text if text else (json.dumps(json_data) if json_data is not None else "")
        self._json = json_data

    def json(self):
        if self._json is not None:
            return self._json
        return json.loads(self.text)


class _FakeClock:
    def __init__(self, t0=1000.0):
        self.t = float(t0)
        self.slept = []

    def now(self):
        return self.t

    def sleep(self, dt):
        self.slept.append(dt)
        self.t += float(dt)


class TestEudicSlotsV3(unittest.TestCase):
    def test_put_state_includes_skip_ci_and_handles_exception(self):
        captured = {}

        def fake_req(method, url, token, payload=None, timeout=40):
            captured["payload"] = payload
            return _Resp(200, "{}")

        with mock.patch.object(ES, "_req", side_effect=fake_req):
            ok, code = ES._put_state({"v": 1, "slots": [{"slot": 1}]}, "sha-x", "tok")
        self.assertTrue(ok)
        self.assertEqual(code, 200)
        self.assertEqual(captured["payload"]["message"], "slots: 1 active [skip ci]")

        with mock.patch.object(ES, "_req", side_effect=requests.exceptions.ConnectionError("net")):
            ok2, code2 = ES._put_state({"v": 1, "slots": []}, "sha-x", "tok")
        self.assertEqual((ok2, code2), (False, 0))

    def test_claim_non_409_degrades_cleanly_without_infinite_loop(self):
        # Permanent 403 -> degrades on 1st PUT failure
        puts = []
        with mock.patch.object(ES, "_get_state", return_value=({"v": 1, "slots": []}, "s1")), \
             mock.patch.object(ES, "_put_state", side_effect=lambda *a: puts.append(1) or (False, 403)), \
             mock.patch.object(ES.time, "sleep"):
            self.assertIsNone(ES.claim("ob", "m1", "tok", wait_min=5, ttl=300, poll_s=15))
        self.assertEqual(len(puts), 1)

        # Transient 500 -> backs off and degrades after 4 tries (never infinite tight loop)
        puts.clear()
        sleeps = []
        with mock.patch.object(ES, "_get_state", return_value=({"v": 1, "slots": []}, "s1")), \
             mock.patch.object(ES, "_put_state", side_effect=lambda *a: puts.append(1) or (False, 500)), \
             mock.patch.object(ES.time, "sleep", side_effect=sleeps.append):
            self.assertIsNone(ES.claim("ob", "m1", "tok", wait_min=5, ttl=300, poll_s=15))
        self.assertEqual(len(puts), 4)
        self.assertEqual(len(sleeps), 3)

    def test_claim_configurable_poll_s_and_deadline_respect(self):
        clk = _FakeClock(1000.0)
        full_slots = [{"slot": i, "owner": "tff", "acct": "main", "exp": 5000.0} for i in range(1, 6)]
        with mock.patch.object(ES, "_get_state", side_effect=lambda tok: ({"v": 1, "slots": list(full_slots)}, "s")), \
             mock.patch.object(ES, "_slots_for", return_value=5), \
             mock.patch.object(ES.time, "time", side_effect=clk.now), \
             mock.patch.object(ES.time, "sleep", side_effect=clk.sleep):
            sid = ES.claim("ob", "m1", "tok", wait_min=0.5, ttl=300, poll_s=12)
        self.assertIsNone(sid)
        # 30s deadline with 12s poll -> sleeps 12, 12, 6
        self.assertEqual(clk.slept, [12.0, 12.0, 6.0])

    def test_release_retries_409_up_to_4_times(self):
        puts = [(False, 409), (False, 409), (False, 409), (True, 200)]
        with mock.patch.object(ES, "_get_state", side_effect=lambda tok: (
            {"v": 1, "slots": [{"slot": 2, "owner": "ob", "acct": "main", "exp": time.time() + 300}]}, "sha"
        )), \
             mock.patch.object(ES, "_put_state", side_effect=puts) as m_put, \
             mock.patch.object(ES.time, "sleep"):
            self.assertTrue(ES.release("ob", "o2", "tok", acct="main"))
        self.assertEqual(m_put.call_count, 4)

        # Exhausted after 4 x 409 -> returns False
        with mock.patch.object(ES, "_get_state", side_effect=lambda tok: (
            {"v": 1, "slots": [{"slot": 2, "owner": "ob", "acct": "main", "exp": time.time() + 300}]}, "sha"
        )), \
             mock.patch.object(ES, "_put_state", return_value=(False, 409)) as m_put2, \
             mock.patch.object(ES.time, "sleep"):
            self.assertFalse(ES.release("ob", "o2", "tok", acct="main"))
        self.assertEqual(m_put2.call_count, 4)

    def test_update_exp_anchors_ttl_with_409_retry(self):
        clk = _FakeClock(2000.0)
        written = []
        seq = [(False, 409), (True, 200)]

        def fake_put(st, sha, tok):
            written.append(json.loads(json.dumps(st)))
            return seq.pop(0)

        with mock.patch.object(ES, "_get_state", side_effect=lambda tok: (
            {"v": 1, "slots": [{"slot": 3, "owner": "ob", "acct": "main", "at": 1900, "exp": 2100}]}, "sha"
        )), \
             mock.patch.object(ES, "_put_state", side_effect=fake_put), \
             mock.patch.object(ES.time, "time", side_effect=clk.now), \
             mock.patch.object(ES.time, "sleep", side_effect=clk.sleep):
            ok = ES.update_exp("ob", "o3", 485, "tok", acct="main")
        self.assertTrue(ok)
        slot_out = written[-1]["slots"][0]
        self.assertEqual(slot_out["anchored_at"], 2001)
        self.assertEqual(slot_out["exp"], 2001 + 485)

    def test_peek_slots_filters_by_acct_and_sweeps_expired(self):
        now = time.time()
        st = {"v": 1, "slots": [
            {"slot": 1, "owner": "tff", "acct": "main", "exp": now + 200},
            {"slot": 2, "owner": "htf", "acct": "main", "exp": now - 10},
            {"slot": 1, "owner": "show", "acct": "fleet6591", "exp": now + 200},
        ]}
        with mock.patch.object(ES, "_get_state", return_value=(st, "sha")):
            main_rows = ES.peek_slots("tok", acct="main")
            fleet_rows = ES.peek_slots("tok", acct="fleet6591")
        self.assertEqual(len(main_rows), 1)
        self.assertEqual(main_rows[0]["owner"], "tff")
        self.assertEqual(len(fleet_rows), 1)
        self.assertEqual(fleet_rows[0]["owner"], "show")


class TestSlotControllerAndAdaptiveGate(unittest.TestCase):
    def test_empirical_ttl_and_hold_curves(self):
        self.assertEqual(SC.estimate_ttl_s(0), 60)
        self.assertEqual(SC.estimate_ttl_s(90), 60)
        self.assertEqual(SC.estimate_ttl_s(600), 125)
        self.assertEqual(SC.estimate_ttl_s(1800), 285)
        self.assertEqual(SC.estimate_ttl_s(2400), 365)
        self.assertEqual(SC.estimate_ttl_s(3300), 485)
        self.assertEqual(SC.estimate_ttl_s(3600), 525)
        self.assertEqual(SC.estimate_ttl_s(None), 360)
        self.assertAlmostEqual(SC.estimate_hold_s(1800), 16.0 + 6.79 * 30.0, places=2)

    def test_badge_and_index_parsers(self):
        html_doc = (
            '<div class="dragBox"><a class="rl-title" title="2025-01-01 Ep A"></a>'
            '<div class="media_id" data="id1"></div><span class="badge">正在处理</span></div>'
            '<div class="dragBox"><a class="rl-title" title="2025-01-02 Ep B"></a>'
            '<div class="media_id" data="id2"></div><span class="badge">处理完成</span></div>'
            '<div class="dragBox"><a class="rl-title" title="Episode about 正在处理"></a>'
            '<div class="media_id" data="id3"></div><span class="badge">处理完成</span></div>'
        )
        res = SC.parse_processing_badges(html_doc)
        self.assertEqual(res["processing_count"], 1)
        self.assertIn(SC.norm_title("2025-01-01 Ep A"), res["processing_titles"])
        self.assertIn(SC.norm_title("2025-01-02 Ep B"), res["completed_titles"])
        self.assertIn(SC.norm_title("Episode about 正在处理"), res["completed_titles"])
        self.assertNotIn(SC.norm_title("Episode about 正在处理"), res["processing_titles"])

        self.assertTrue(SC.parse_index_limited_tip('<div id="checkLimitedTip">5个资源进程</div>'))
        self.assertFalse(SC.parse_index_limited_tip('<div class="channels">ok</div>'))

    def test_adaptive_upload_gate_ramp_offpeak_storm_and_override(self):
        clk = _FakeClock(500.0)
        gate = SC.AdaptiveUploadGate(clock=clk.now, sleep=clk.sleep, stagger_s=2.0)
        self.assertEqual(gate.current_k(), 1)

        # Peak CN speed (~80 KB/s < 150 KB/s): ramps 1 -> 2 -> 3
        gate.record_success(800 * 1024, 10.0)
        self.assertEqual(gate.current_k(), 2)
        gate.record_success(850 * 1024, 10.0)
        self.assertEqual(gate.current_k(), 3)
        gate.record_success(850 * 1024, 10.0)
        self.assertEqual(gate.current_k(), 3)

        # Storm error -> instant drop to 1 for 300s
        self.assertTrue(SC.is_storm_error(requests.exceptions.SSLError("SSLEOFError")))
        self.assertTrue(SC.is_storm_error(ConnectionResetError(10054, "reset")))
        gate.record_storm_error(requests.exceptions.SSLError("SSLEOFError"))
        self.assertEqual(gate.current_k(), 1)
        # During 300s cooldown, slow success does NOT ramp back up
        clk.t += 120.0
        gate.record_success(800 * 1024, 10.0)
        self.assertEqual(gate.current_k(), 1)
        # After 300s cooldown expires, slow success ramps again
        clk.t += 200.0
        gate.record_success(800 * 1024, 10.0)
        self.assertEqual(gate.current_k(), 2)

        # Off-peak burst (>=300 KB/s) -> drops back to 1
        for _ in range(4):
            gate.record_success(2000 * 1024, 1.0)
        self.assertEqual(gate.current_k(), 1)

        # Stagger check (2s between starts)
        gate.configure_override("2")
        self.assertEqual(gate.current_k(), 2)
        gate.acquire()
        gate.acquire()
        self.assertEqual(clk.slept, [2.0])
        gate.release()
        gate.release()

    def test_slot_controller_badge_release_aimd_and_zombie_guard(self):
        clk = _FakeClock(1000.0)
        released_sids = []
        anchored = []

        class _FakeSlots:
            @staticmethod
            def peek_slots(tok, acct="main"):
                return []

            @staticmethod
            def release(owner, sid, tok, log=None, acct="main"):
                released_sids.append((owner, sid, acct))
                return True

            @staticmethod
            def update_exp(owner, sid, ttl, tok, acct="main", log=None):
                anchored.append((owner, sid, ttl, acct))
                return True

        # State of backend badges changes over time
        backend = {"done": set(), "index_tip": False}

        def fetch_medias(cid):
            boxes = []
            for idx in range(1, 6):
                title = f"2025-01-0{idx} Ep {idx}"
                badge = "处理完成" if idx in backend["done"] else "正在处理"
                boxes.append(
                    f'<div class="dragBox"><a class="rl-title" title="{title}"></a>'
                    f'<div class="media_id" data="m{idx}"></div>'
                    f'<span class="badge">{badge}</span></div>'
                )
            return "".join(boxes)

        def fetch_index():
            return '<div id="checkLimitedTip">5</div>' if backend["index_tip"] else "<div>ok</div>"

        ctrl = SC.SlotController(
            owner="ob", acct="main", max_slots=5, poll_interval_s=12.0,
            aimd_pause_s=20.0, aimd_hold_s=180.0, preupload_eta_s=20.0,
            fetch_medias_fn=fetch_medias, fetch_index_fn=fetch_index,
            slots_mod=_FakeSlots, gh_token_fn=lambda: "tok",
            clock=clk.now, sleep=clk.sleep,
        )

        # Fill 5/5 slots and anchor TTLs after post
        permits = []
        for idx in range(1, 6):
            p = ctrl.acquire_upload_gate("c1", f"2025-01-0{idx} Ep {idx}", 1800)
            ctrl.attach_sid(p, f"o{idx}")
            ctrl.mark_posted(p, ttl_s=285)
            permits.append(p)
        self.assertEqual(len(anchored), 5)
        self.assertEqual(ctrl.stats()["inflight_processing"], 5)

        # Poll while all 5 still 正在处理 -> 0 released
        clk.t += 15.0
        r1 = ctrl.poll_sensors("c1", force=False)
        self.assertEqual(r1["released"], 0)
        self.assertEqual(ctrl.stats()["inflight_processing"], 5)

        # Badge #1 flips to 处理完成 -> next poll immediately releases local + eudic_slots!
        backend["done"].add(1)
        clk.t += 15.0
        r2 = ctrl.poll_sensors("c1", force=False)
        self.assertEqual(r2["released"], 1)
        self.assertEqual(ctrl.stats()["inflight_processing"], 4)
        self.assertEqual(released_sids, [("ob", "o1", "main")])

        # SlotBusyError -> AIMD drops target 5 -> 4, pauses 20s, releases sid, forces poll
        p6 = ctrl.acquire_upload_gate("c1", "2025-01-06 Ep 6", 600)
        ctrl.attach_sid(p6, "o6")
        backend["index_tip"] = True
        ctrl.on_slot_busy(p6, "c1")
        self.assertEqual(ctrl.target_inflight, 4)
        self.assertTrue(ctrl.index_limited)
        self.assertIn(("ob", "o6", "main"), released_sids)

        # After 180s hold + index clears, AIMD probes back up 4 -> 5!
        backend["index_tip"] = False
        backend["done"].update({2, 3, 4, 5})
        clk.t += 185.0
        ctrl.poll_sensors("c1", force=True)
        self.assertEqual(ctrl.target_inflight, 5)
        self.assertFalse(ctrl.index_limited)
        self.assertEqual(ctrl.stats()["inflight_processing"], 0)

    def test_slot_controller_deducts_foreign_slots(self):
        clk = _FakeClock(1000.0)

        class _ForeignSlots:
            @staticmethod
            def peek_slots(tok, acct="main"):
                return [
                    {"slot": 1, "owner": "tff", "acct": "main", "exp": 9999},
                    {"slot": 2, "owner": "htf", "acct": "main", "exp": 9999},
                ]

        ctrl = SC.SlotController(
            owner="ob", acct="main", max_slots=5,
            fetch_medias_fn=lambda c: "",
            slots_mod=_ForeignSlots, gh_token_fn=lambda: "tok",
            clock=clk.now, sleep=clk.sleep,
        )
        ctrl.poll_sensors("c1", force=True)
        self.assertEqual(ctrl.foreign_active, 2)
        self.assertEqual(ctrl.stats()["effective_cap"], 3)

    def test_slot_controller_acquire_blocks_until_badge_flip_and_index_clear(self):
        clk = _FakeClock(1000.0)
        state = {"polls": 0, "done": set(), "index_tip": True}

        def fetch_medias(cid):
            state["polls"] += 1
            # On poll 2, badge #1 flips to 处理完成 and #checkLimitedTip clears
            if state["polls"] >= 2:
                state["done"].add(1)
                state["index_tip"] = False
            boxes = []
            for idx in range(1, 6):
                badge = "处理完成" if idx in state["done"] else "正在处理"
                boxes.append(
                    f'<div class="dragBox"><a class="rl-title" title="Ep {idx}"></a>'
                    f'<div class="media_id" data="m{idx}"></div><span class="badge">{badge}</span></div>'
                )
            return "".join(boxes)

        def fetch_index():
            return '<div id="checkLimitedTip">5</div>' if state["index_tip"] else "<div>ok</div>"

        ctrl = SC.SlotController(
            owner="ob", acct="main", max_slots=5, poll_interval_s=12.0,
            preupload_eta_s=0.0,  # disable preupload so 5/5 strictly blocks until release
            fetch_medias_fn=fetch_medias, fetch_index_fn=fetch_index,
            clock=clk.now, sleep=clk.sleep,
        )
        for idx in range(1, 6):
            p = ctrl.acquire_upload_gate("c1", f"Ep {idx}", 1800)
            ctrl.mark_posted(p, ttl_s=285)

        # 6th acquire MUST block until poll 2 flips Ep 1 to 处理完成 & clears #checkLimitedTip
        p6 = ctrl.acquire_upload_gate("c1", "Ep 6", 1800, wait_s=120.0)
        self.assertIsNotNone(p6)
        self.assertGreaterEqual(state["polls"], 2)
        self.assertFalse(ctrl.index_limited)
        self.assertEqual(ctrl.stats()["completed_releases"], 1)

    def test_slot_controller_fallback_ttl_releases_without_sensor(self):
        clk = _FakeClock(1000.0)
        ctrl = SC.SlotController(
            owner="ob", acct="main", max_slots=1, poll_interval_s=10.0,
            preupload_eta_s=0.0, fetch_medias_fn=None, fetch_index_fn=None,
            clock=clk.now, sleep=clk.sleep,
        )
        p1 = ctrl.acquire_upload_gate("c1", "Short Ep", 60)
        ctrl.mark_posted(p1, ttl_s=60)
        # 2nd acquire blocks until TTL=60s expires at t=1060
        p2 = ctrl.acquire_upload_gate("c1", "Next Ep", 60, wait_s=120.0)
        self.assertIsNotNone(p2)
        self.assertGreaterEqual(clk.t, 1060.0)
        self.assertEqual(ctrl.stats()["ttl_releases"], 1)


class TestObUpdateStage2(unittest.TestCase):
    def test_balanced_segmentation_eliminates_short_tail_stubs(self):
        self.assertEqual(OB.plan_segments(0), (1, 0))
        self.assertEqual(OB.plan_segments(3579), (1, 3579))
        self.assertEqual(OB.plan_segments(3580), (1, 3580))
        self.assertEqual(OB.plan_segments(3581), (2, 1791))
        self.assertEqual(OB.plan_segments(3601), (2, 1801))
        # 120m02s -> 3 x 40m01s (never 2 x 60m + 2s stub!)
        self.assertEqual(OB.plan_segments(7202), (3, 2401))
        self.assertEqual(OB.plan_segments(10800), (4, 2700))

    def test_ff_boot_prefers_system_ffmpeg(self):
        with mock.patch.object(OB.shutil, "which", return_value="/usr/bin/ffmpeg"), \
             mock.patch.object(OB, "_ff_fetch", side_effect=AssertionError("must not download")):
            self.assertEqual(OB.ff_boot(), "/usr/bin/ffmpeg")

    def test_prep_audio_handles_non_utf8_ffmpeg_stderr(self):
        import subprocess as _sp
        import bulwark_update as BW

        real_run = _sp.run
        probe_py = (
            "import sys; sys.stderr.buffer.write("
            "b'Metadata:\\n  comment: bad \\xc2\\x00 tag\\n  Duration: 00:45:12.34, start: 0.0\\n')"
        )

        def fake_run(cmd, *a, **kw):
            return real_run([sys.executable, "-c", probe_py], *a, **kw)

        with tempfile.TemporaryDirectory() as td:
            # 1) ob_update (template for all scaffolded ships)
            dst = os.path.join(td, "ep1_32.mp3")
            with open(dst, "wb") as f:
                f.write(b"\x00" * 600_000)
            with mock.patch.object(OB, "AUD", td), \
                 mock.patch.object(OB, "ff_boot", return_value="/usr/bin/ffmpeg"), \
                 mock.patch.object(OB.subprocess, "run", side_effect=fake_run):
                parts = OB.prep_audio("https://example.com/a.mp3", "ep1")
            self.assertEqual(parts, [(dst, 1, 1)])
            self.assertAlmostEqual(OB._PART_DURS.get(dst), 45 * 60 + 12.34, places=2)

            # 2) bulwark_update
            raw = os.path.join(td, "ep2.mp3")
            dst2 = os.path.join(td, "ep2_32.mp3")
            with open(raw, "wb") as f:
                f.write(b"\x00" * 1_100_000)
            with open(dst2, "wb") as f:
                f.write(b"\x00" * 600_000)
            with mock.patch.object(BW, "AUD", td), \
                 mock.patch.object(BW, "ff_boot", return_value="/usr/bin/ffmpeg"), \
                 mock.patch.object(BW.subprocess, "run", side_effect=fake_run):
                parts2 = BW.prep_audio("https://example.com/b.mp3", "ep2")
            self.assertEqual(parts2, [(dst2, 1, 1)])

    def test_post_vip_mt_no_dead_key_no_pre_exists_and_slot_busy_raises_immediately(self):
        calls = []

        def fake_req(method, url, **kw):
            calls.append((method, url, kw.get("data")))
            return _Resp(200, '{"code":200,"message":"保存成功"}')

        with mock.patch.object(OB, "req", side_effect=fake_req):
            ok = OB.post("cid-1", "2025-01-01 Ep", "tf1", "mf1", "desc", ai_sub=True, acct_is_vip=True)
        self.assertTrue(ok)
        # Zero pre-POST GetPrivateMedias _exists() calls — strictly 1 POST!
        self.assertEqual(len(calls), 1)
        self.assertIn("uploadprivatemedia", calls[0][1])
        payload = calls[0][2]
        self.assertNotIn("allowMachineTranslation", payload)
        self.assertEqual(payload["needMachineTranslation"], "true")
        self.assertEqual(payload["needAISubtitle"], "true")

        # Non-VIP or multi-part (ai_sub=False) -> needMachineTranslation == "false"
        calls.clear()
        with mock.patch.object(OB, "req", side_effect=fake_req):
            OB.post("cid-1", "2025-01-01 Ep", "tf1", "mf1", "desc", ai_sub=True, acct_is_vip=False)
            OB.post("cid-1", "2025-01-01 Ep (1/2)", "tf1", "mf1", "desc", ai_sub=False, acct_is_vip=True)
        self.assertEqual(calls[0][2]["needMachineTranslation"], "false")
        self.assertEqual(calls[1][2]["needMachineTranslation"], "false")

        # SLOT_BUSY raises SlotBusyError immediately (0 _exists loops, 0 sleeps!)
        calls.clear()
        busy_resp = _Resp(200, '{"code":500,"message":"你已有 5 个资源进程在上传，请等待处理完成再上传"}')
        with mock.patch.object(OB, "req", side_effect=lambda m, u, **kw: calls.append(u) or busy_resp), \
             mock.patch.object(OB.time, "sleep", side_effect=AssertionError("must not sleep on SLOT_BUSY")):
            with self.assertRaises(OB.SlotBusyError):
                OB.post("cid-1", "2025-01-01 Ep", "tf1", "mf1", "desc", ai_sub=False, acct_is_vip=False)
        self.assertEqual(len(calls), 1)

    def test_process_episode_auth_error_reraises_and_non_vip_skips_batch_ai(self):
        ep = {
            "guid": "g-auth",
            "date": datetime.datetime(2025, 1, 1, tzinfo=datetime.timezone.utc),
            "title": "Auth Test Ep",
            "url": "https://example.invalid/ep.mp3",
            "desc": "hello",
            "img": "",
        }
        old_relogin = OB._RELOGIN[0]
        OB._RELOGIN[0] = 0
        try:
            state = {"synced": 0, "failed": [], "consec_fail": 0, "deferred": 0}
            with mock.patch.object(OB, "prep_audio", return_value=[("/tmp/fake.mp3", 1, 1)]), \
                 mock.patch.object(OB, "upload_media", return_value="mf-1"), \
                 mock.patch.object(OB, "ep_thumb_fid", return_value="tf-1"), \
                 mock.patch.object(OB, "post", side_effect=OB.AuthError("cookie dead")), \
                 mock.patch.object(OB, "login") as m_login, \
                 mock.patch.dict(os.environ, {"GH_TOKEN": ""}):
                ok = OB._process_episode(ep, "cid-1", b"", set(), set(), {}, state)
            self.assertFalse(ok)
            # AuthError MUST NOT be swallowed -> mid-run login() MUST be called!
            m_login.assert_called_once()
        finally:
            OB._RELOGIN[0] = old_relogin

        # Non-VIP single-part succeeds WITHOUT calling BatchAiSubtitle and WITHOUT time.sleep(3)
        ep2 = dict(ep, guid="g-nonvip", title="NonVIP Ep")
        old_acct = OB._SESS_ACCT[0]
        OB._SESS_ACCT[0] = "fleet6591"
        req_urls = []
        with tempfile.TemporaryDirectory() as td:
            old_parts, old_led = OB.PARTS, OB.LEDGER
            OB.PARTS = os.path.join(td, "parts.jsonl")
            OB.LEDGER = os.path.join(td, "done.json")
            try:
                state2 = {"synced": 0, "failed": [], "consec_fail": 0, "deferred": 0}
                with mock.patch.object(OB, "BACKFILL", False), \
                     mock.patch.object(OB, "prep_audio", return_value=[(os.path.join(td, "a.mp3"), 1, 1)]), \
                     mock.patch.object(OB, "upload_media", return_value="mf-2"), \
                     mock.patch.object(OB, "ep_thumb_fid", return_value="tf-2"), \
                     mock.patch.object(OB, "post", return_value=True), \
                     mock.patch.object(OB, "req", side_effect=lambda m, u, **kw: req_urls.append(u) or _Resp(200, "{}")), \
                     mock.patch.object(OB.time, "sleep", side_effect=AssertionError("must not sleep(3) after part")), \
                     mock.patch.dict(os.environ, {"GH_TOKEN": ""}):
                    ok2 = OB._process_episode(ep2, "cid-f", b"", set(), set(), {}, state2)
                self.assertTrue(ok2)
                self.assertFalse(any("BatchAiSubtitle" in u for u in req_urls))
                self.assertIn("cid-f", state2["dirty_cids"])
            finally:
                OB.PARTS, OB.LEDGER = old_parts, old_led
                OB._SESS_ACCT[0] = old_acct

    def test_process_episode_slot_busy_does_not_increment_consec_fail(self):
        ep = {
            "guid": "g-busy",
            "date": datetime.datetime(2025, 1, 1, tzinfo=datetime.timezone.utc),
            "title": "Busy Test Ep",
            "url": "https://example.invalid/ep.mp3",
            "desc": "hello",
            "img": "",
        }
        clk = _FakeClock(1000.0)
        ctrl = SC.SlotController(
            owner="ob", acct="main", max_slots=5, poll_interval_s=12.0,
            aimd_pause_s=20.0, fetch_medias_fn=lambda c: "",
            fetch_index_fn=lambda: "", clock=clk.now, sleep=clk.sleep,
        )
        post_calls = [0]

        def flaky_post(*a, **kw):
            post_calls[0] += 1
            if post_calls[0] == 1:
                raise OB.SlotBusyError("5 个资源进程")
            return True

        with tempfile.TemporaryDirectory() as td:
            old_parts, old_led = OB.PARTS, OB.LEDGER
            OB.PARTS = os.path.join(td, "parts.jsonl")
            OB.LEDGER = os.path.join(td, "done.json")
            try:
                state = {"synced": 0, "failed": [], "consec_fail": 0, "deferred": 0, "_ctrl": ctrl}
                with mock.patch.object(OB, "BACKFILL", False), \
                     mock.patch.object(OB, "prep_audio", return_value=[(os.path.join(td, "b.mp3"), 1, 1)]), \
                     mock.patch.object(OB, "upload_media", return_value="mf-b"), \
                     mock.patch.object(OB, "ep_thumb_fid", return_value="tf-b"), \
                     mock.patch.object(OB, "post", side_effect=flaky_post), \
                     mock.patch.dict(os.environ, {"GH_TOKEN": ""}):
                    ok = OB._process_episode(ep, "cid-1", b"", set(), set(), {}, state)
                self.assertTrue(ok)
                self.assertEqual(post_calls[0], 2)
                self.assertEqual(state["consec_fail"], 0)
                self.assertEqual(ctrl.target_inflight, 4)
            finally:
                OB.PARTS, OB.LEDGER = old_parts, old_led

    def test_thumb_ts_after_upload_and_epart_60s_ttl(self):
        clk = _FakeClock(1000.0)
        old_thumb = dict(OB._THUMB)
        old_epart = dict(OB._EPART)
        try:
            OB._THUMB.update({"fid": "", "ts": 0.0})
            OB._EPART.clear()

            def slow_upload(img):
                clk.t += 40.0   # Upload took 40s; ts MUST be recorded at 1040, not 1000!
                return f"fid-{int(clk.t)}"

            with mock.patch.object(OB, "upload_thumb", side_effect=slow_upload), \
                 mock.patch.object(OB.time, "time", side_effect=clk.now):
                f1 = OB.thumb_fid(b"x" * 6000)
                self.assertEqual(f1, "fid-1040")
                self.assertEqual(OB._THUMB["ts"], 1040.0)
                # At t=1090 (50s after completion, 90s after start): still cached!
                clk.t = 1090.0
                self.assertEqual(OB.thumb_fid(b"x" * 6000), "fid-1040")
                # At t=1105 (65s after completion): refreshed!
                clk.t = 1105.0
                self.assertEqual(OB.thumb_fid(b"x" * 6000), "fid-1145")

            # _EPART 60s TTL expiration
            up_n = [0]
            with mock.patch.object(OB.requests, "get", return_value=mock.Mock(content=b"\xff\xd8" + b"a" * 6000)), \
                 mock.patch.object(OB, "upload_thumb", side_effect=lambda img: up_n.__setitem__(0, up_n[0] + 1) or f"ep-{up_n[0]}"), \
                 mock.patch.object(OB.time, "time", side_effect=clk.now):
                clk.t = 2000.0
                self.assertEqual(OB.ep_thumb_fid({"img": "https://x/1.jpg"}, None), "ep-1")
                clk.t = 2030.0
                self.assertEqual(OB.ep_thumb_fid({"img": "https://x/1.jpg"}, None), "ep-1")
                clk.t = 2065.0
                self.assertEqual(OB.ep_thumb_fid({"img": "https://x/1.jpg"}, None), "ep-2")
        finally:
            OB._THUMB.clear()
            OB._THUMB.update(old_thumb)
            OB._EPART.clear()
            OB._EPART.update(old_epart)

    def test_worker_thread_session_isolation_and_batch_git_progress(self):
        # Worker thread gets isolated requests.Session with copied Cookie header
        old_ck = OB.SES.headers.get("Cookie")
        OB.SES.headers["Cookie"] = "EudicWebSession=test-iso"
        OB._SES_GEN[0] += 1
        got = {}

        def worker():
            s = OB._get_session()
            got["ses"] = s
            got["cookie"] = s.headers.get("Cookie")
            OB._reset_session_pool(s)
            got["after_reset"] = getattr(OB._WORKER_TLS, "ses", "present")

        try:
            t = threading.Thread(target=worker)
            t.start()
            t.join(timeout=5)
            self.assertIsNot(got["ses"], OB.SES)
            self.assertEqual(got["cookie"], "EudicWebSession=test-iso")
            self.assertIsNone(got["after_reset"])
        finally:
            if old_ck is None:
                OB.SES.headers.pop("Cookie", None)
            else:
                OB.SES.headers["Cookie"] = old_ck

        # _maybe_git_progress batches every 5 episodes or 300s + final force flush
        clk = _FakeClock(3000.0)
        old_gs = dict(OB._GIT_STATE)
        OB._GIT_STATE.update({"pending": 0, "last_ts": 3000.0})
        try:
            with mock.patch.object(OB, "_git_progress") as m_gp, \
                 mock.patch.object(OB.time, "time", side_effect=clk.now):
                for _ in range(4):
                    self.assertFalse(OB._maybe_git_progress(force=False))
                self.assertEqual(m_gp.call_count, 0)
                self.assertTrue(OB._maybe_git_progress(force=False))  # 5th triggers flush
                self.assertEqual(m_gp.call_count, 1)
                self.assertFalse(OB._maybe_git_progress(force=False))
                self.assertTrue(OB._maybe_git_progress(force=True))   # final flush
                self.assertEqual(m_gp.call_count, 2)
                self.assertFalse(OB._maybe_git_progress(force=True))  # 0 pending -> no-op
                self.assertEqual(m_gp.call_count, 2)
        finally:
            OB._GIT_STATE.update(old_gs)

    def test_move_newest_to_top_reverses_multipart_order(self):
        page = (
            '<div class="dragBox"><a class="rl-title" title="2026-12-13 Ep（1/2）"></a>'
            '<div class="media_id" data="mid-1"></div></div>'
            '<div class="dragBox"><a class="rl-title" title="2026-12-13 Ep（2/2）"></a>'
            '<div class="media_id" data="mid-2"></div></div>'
        )
        moved = []

        def fake_req(m, u, **kw):
            if "GetPrivateMedias" in u:
                return _Resp(200, page)
            if "MoveMedia2Top" in u:
                moved.append(kw["data"]["mediaId"])
                return _Resp(200, '{"success":true}')
            return _Resp(200, "{}")

        with mock.patch.object(OB, "req", side_effect=fake_req):
            ok = OB._move_newest_to_top("cid-900", ["2026-12-13 Ep（1/2）", "2026-12-13 Ep（2/2）"])
        self.assertTrue(ok)
        # 2/2 moved to top first, then 1/2 moved to top -> final order [1/2, 2/2]
        self.assertEqual(moved, ["mid-2", "mid-1"])

    def test_req_uses_gap_read_for_get_gap_for_post_and_scalar_timeout(self):
        slept = []
        seen_timeouts = []
        clk = _FakeClock(5000.0)

        def fake_request(method, url, data=None, timeout=None, **kw):
            seen_timeouts.append((method, timeout))
            return _Resp(200, '{"ok":true}')

        with mock.patch.object(OB.SES, "request", side_effect=fake_request), \
             mock.patch.object(OB.time, "time", side_effect=clk.now), \
             mock.patch.object(OB.time, "sleep", side_effect=lambda s: slept.append(round(s, 2)) or clk.sleep(s)):
            OB._last_req[0] = 5000.0
            # GET right after _last_req -> waits GAP_READ (0.8) + 0.15 = 0.95
            OB.req("GET", f"{OB.BASE}/ting/GetPrivateChannel?channelId=c1", timeout=(10, 45))
            # POST right after -> waits GAP (2.4) + 0.15 = 2.55
            OB.req("POST", f"{OB.BASE}/ting/MoveMedia2Top", data={"mediaId": "m1"}, timeout=45)
        self.assertEqual(OB.GAP, 2.4)
        self.assertEqual(OB.GAP_READ, 0.8)
        self.assertEqual(slept, [0.95, 2.55])
        # Tuple timeout (10, 45) converted to scalar float 45.0!
        self.assertEqual(seen_timeouts[0], ("GET", 45.0))
        self.assertEqual(seen_timeouts[1], ("POST", 45))

    def test_post_ambiguous_5xx_still_uses_exists_recovery(self):
        calls = []

        def fake_req(method, url, **kw):
            calls.append(url)
            if "uploadprivatemedia" in url:
                return _Resp(500, "<html>500 internal error</html>")
            return _Resp(200, '<div class="dragBox"><a class="rl-title" title="2025-01-01 Async Ep"></a></div>')

        with mock.patch.object(OB, "req", side_effect=fake_req), \
             mock.patch.object(OB.time, "sleep"):
            ok = OB.post("cid-1", "2025-01-01 Async Ep", "tf", "mf", "desc", ai_sub=False, acct_is_vip=False)
        self.assertTrue(ok)
        self.assertTrue(any("GetPrivateMedias" in u for u in calls))

    def test_process_episode_exhausted_slot_busy_defers_with_zero_consec_fail(self):
        ep = {
            "guid": "g-busy-all",
            "date": datetime.datetime(2025, 1, 1, tzinfo=datetime.timezone.utc),
            "title": "Always Busy Ep",
            "url": "https://example.invalid/ep.mp3",
            "desc": "hello",
            "img": "",
        }
        clk = _FakeClock(1000.0)
        ctrl = SC.SlotController(
            owner="ob", acct="main", max_slots=5, poll_interval_s=12.0,
            aimd_pause_s=20.0, fetch_medias_fn=lambda c: "",
            fetch_index_fn=lambda: "", clock=clk.now, sleep=clk.sleep,
        )
        state = {"synced": 0, "failed": [], "consec_fail": 0, "deferred": 0, "_ctrl": ctrl}
        with mock.patch.object(OB, "prep_audio", return_value=[("/tmp/x.mp3", 1, 1)]), \
             mock.patch.object(OB, "upload_media", return_value="mf-x"), \
             mock.patch.object(OB, "ep_thumb_fid", return_value="tf-x"), \
             mock.patch.object(OB, "post", side_effect=OB.SlotBusyError("5 个资源进程")), \
             mock.patch.dict(os.environ, {"GH_TOKEN": ""}):
            ok = OB._process_episode(ep, "cid-1", b"", set(), set(), {}, state)
        self.assertFalse(ok)
        self.assertEqual(state["consec_fail"], 0)
        self.assertEqual(state["deferred"], 1)
        self.assertEqual(state["failed"], [])

    def test_backfill_targeted_startup_scans_only_active_bucket(self):
        base_dt = datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc)
        # 250 episodes -> 3 buckets (001-100, 101-200, 201-300); only #205 is missing (bucket 201-300)!
        items = [
            {
                "guid": f"g-{i}",
                "date": base_dt + datetime.timedelta(days=i),
                "title": f"Ep {i}",
                "url": f"https://example.invalid/{i}.mp3",
                "desc": "d",
                "img": "",
            }
            for i in range(1, 251)
        ]
        ledger = {f"g-{i}": {"title": f"Ep {i}"} for i in range(1, 251) if i != 205}
        obchs = [
            {"cid": "cid-001", "name": "On Being 001-100", "lo": 1, "hi": 100},
            {"cid": "cid-101", "name": "On Being 101-200", "lo": 101, "hi": 200},
            {"cid": "cid-201", "name": "On Being 201-300", "lo": 201, "hi": 300},
        ]
        scanned_have = []
        covered_cids = []
        with tempfile.TemporaryDirectory() as td:
            old_paths = (OB.LEDGER, OB.PIT, OB.CHFILE, OB.PARTS, OB.OBCHS, OB.BINDS, OB.DIRTY_FILE, OB.RUN_STATUS_FILE)
            OB.LEDGER = os.path.join(td, "done_ob.json")
            OB.PIT = os.path.join(td, "ob-pit.json")
            OB.CHFILE = os.path.join(td, "ob_channel.json")
            OB.PARTS = os.path.join(td, "ob_parts.jsonl")
            OB.OBCHS = os.path.join(td, "ob_channels.json")
            OB.BINDS = os.path.join(td, "ob_binds.json")
            OB.DIRTY_FILE = os.path.join(td, "ob_dirty.json")
            OB.RUN_STATUS_FILE = os.path.join(td, "ob_run_status.json")
            OB.wj(OB.LEDGER, ledger)
            OB.wj(OB.OBCHS, obchs)
            OB.wj(OB.CHFILE, {"cid": "cid-201", "name": "On Being 201-300"})

            def fake_proc(e, cid, cover, have, marked, led, st):
                st["synced"] += 1
                st["dirty_cids"].add(cid)
                led[e["guid"]] = {"title": e["title"]}
                return True

            try:
                with mock.patch.object(OB, "BACKFILL", True), \
                     mock.patch.object(OB, "BACKFILL_MAX", 180), \
                     mock.patch.object(OB, "login"), \
                     mock.patch.object(OB, "channel_id", return_value="cid-201"), \
                     mock.patch.object(OB, "routed_acct", return_value="main"), \
                     mock.patch.object(OB, "rss_items", return_value=items), \
                     mock.patch.object(OB, "ensure_ob_group"), \
                     mock.patch.object(OB, "ensure_channel_cover", side_effect=lambda c, n: covered_cids.append(c)), \
                     mock.patch.object(OB, "order_ob_group"), \
                     mock.patch.object(OB, "channel_cover_bytes", return_value=b""), \
                     mock.patch.object(OB, "have_titles", side_effect=lambda c: scanned_have.append(c) or set()), \
                     mock.patch.object(OB, "repair_misplaced", return_value=(0, [])), \
                     mock.patch.object(OB, "_process_episode", side_effect=fake_proc), \
                     mock.patch.object(OB, "_maybe_git_progress") as m_git, \
                     mock.patch.object(OB, "audit", return_value=(5, 0)), \
                     mock.patch.object(OB, "ntfy"), \
                     mock.patch.dict(os.environ, {"OB_FULL_SCAN": ""}):
                    OB.main()
                # Only bucket 201-300 scanned — 001-100 and 101-200 skipped!
                self.assertEqual(scanned_have, ["cid-201"])
                self.assertEqual(covered_cids, ["cid-201"])
                self.assertEqual(OB.rj(OB.DIRTY_FILE)["cids"], ["cid-201"])
                self.assertEqual(OB.rj(OB.RUN_STATUS_FILE)["synced"], 1)
                self.assertEqual(OB.rj(OB.RUN_STATUS_FILE)["true_missing"], 0)
                m_git.assert_called_with(force=True)
            finally:
                (OB.LEDGER, OB.PIT, OB.CHFILE, OB.PARTS, OB.OBCHS, OB.BINDS, OB.DIRTY_FILE, OB.RUN_STATUS_FILE) = old_paths


class TestObSortAndBackfillWorkflowStage2(unittest.TestCase):
    def test_ob_sort_incremental_dirty_and_empty_skip_and_sortby0(self):
        # 1) Empty ob_dirty.json skips login and sorting completely
        with mock.patch.object(OSORT, "SORT_ALL", False), \
             mock.patch.object(OSORT.OB, "rj", return_value={"cids": []}), \
             mock.patch.object(OSORT.OB, "login") as m_login:
            OSORT.main()
        m_login.assert_not_called()

        # 2) Dirty list filters to only modified channel & calls routed_acct + sortbys=(0,)
        sorted_cids = []
        routed = []

        def fake_rj(path, default=None):
            if path == OSORT.DIRTY_FILE:
                return {"cids": ["cid-dirty"]}
            return [{"cid": "cid-old", "name": "OB 001-100"}, {"cid": "cid-dirty", "name": "OB 801-900"}]

        def fake_list(cid, sortbys=(0, 1)):
            self.assertEqual(sortbys, (0,))
            sorted_cids.append(cid)
            return [("2025-01-01 Ep", "m1", False)]

        written = {}
        with mock.patch.object(OSORT, "SORT_ALL", False), \
             mock.patch.object(OSORT, "QUIET", True), \
             mock.patch.object(OSORT.OB, "login"), \
             mock.patch.object(OSORT.OB, "rj", side_effect=fake_rj), \
             mock.patch.object(OSORT.OB, "channel_id", return_value="cid-old"), \
             mock.patch.object(OSORT.OB, "routed_acct", side_effect=lambda c: routed.append(c) or "main"), \
             mock.patch.object(OSORT.FM, "list_media", side_effect=fake_list), \
             mock.patch.object(OSORT.OB, "req", return_value=_Resp(200, '{"success":true}')), \
             mock.patch.object(OSORT.OB, "wj", side_effect=lambda p, d: written.__setitem__(p, d)):
            OSORT.main()
        self.assertEqual(sorted_cids, ["cid-dirty"])
        self.assertEqual(routed, ["cid-dirty"])
        self.assertEqual(written[OSORT.DIRTY_FILE]["cids"], [])

    def test_ob_backfill_workflow_stage2_contract_and_onboard_relay(self):
        txt = (ROOT / ".github/workflows/ob-backfill.yml").read_text(encoding="utf-8")
        doc = yaml.safe_load(txt)
        self.assertEqual(doc["permissions"].get("actions"), "write")
        self.assertEqual(doc["permissions"].get("contents"), "write")
        steps = doc["jobs"]["backfill"]["steps"]
        bf_step = next(s for s in steps if (s.get("name") or "").startswith("backfill ("))
        self.assertEqual(bf_step["env"]["OB_BACKFILL_MAX"], "180")
        sort_step = next(s for s in steps if (s.get("name") or "").startswith("sort channel"))
        self.assertIn("SVC_USER__FLEET6591", sort_step["env"])
        self.assertIn("SVC_PASS__FLEET6591", sort_step["env"])
        cont_step = next(s for s in steps if (s.get("name") or "").startswith("continuation relay"))
        self.assertIn("steps.gate.outputs.skip != 'true'", cont_step["if"])
        self.assertEqual(cont_step["env"]["CHAIN_WORKFLOW"], "ob-backfill.yml")
        self.assertEqual(cont_step["env"]["SELF_WORKFLOW"], "ob-backfill.yml")
        self.assertIn("vars.OB_CHAIN_ENABLED", cont_step["env"]["OB_CHAIN_ENABLED"])
        self.assertIn("'1'", cont_step["env"]["OB_CHAIN_ENABLED"])
        self.assertEqual(bf_step["env"]["RUN_STATUS_FILE"], cont_step["env"]["RUN_STATUS_FILE"])

        # Generated routines workflow MUST dispatch fleet-conductor.yml (never bypass conductor)
        t = {"slug": "hist", "slugu": "HIST", "name": "History Show", "sha": "abc1234", "slot": 1}
        out_r = ONB.transform_yml(txt, t, "backfill", standalone=False)
        self.assertIn('CHAIN_WORKFLOW: "fleet-conductor.yml"', out_r)
        self.assertIn('SELF_WORKFLOW: "hist-backfill.yml"', out_r)
        self.assertNotIn('CHAIN_WORKFLOW: "hist-backfill.yml"', out_r)
        self.assertIn("HIST_CHAIN_ENABLED", out_r)
        self.assertIn("finishing_run_id", out_r)
        self.assertNotIn("ob_run_status", out_r)
        # Standalone dispatches itself (no fleet-conductor in standalone repo)
        out_s = ONB.transform_yml(txt, t, "backfill", standalone=True)
        self.assertIn('CHAIN_WORKFLOW: "hist-backfill.yml"', out_s)
        self.assertIn('SELF_WORKFLOW: "hist-backfill.yml"', out_s)


class TestFleetConductorPerAccountAdmission(unittest.TestCase):
    def test_resolve_ship_account_and_dual_account_parallel_admission(self):
        pol = {
            "allocation": {
                "default_new": "fleet6591",
                "main_admits_new": False,
                "series_anchor": {"On Being with Krista Tippett": "main"},
            },
            "pipeline": {
                "pits": [
                    {"family": "ob", "prefix": "On Being", "search": "On Being with Krista Tippett"},
                    {"family": "trih", "prefix": "TRIH", "search": "The Rest Is History"},
                ]
            },
        }
        acct_st = {
            "series_anchor": {"The Rest Is History": "fleet6591"},
            "channels": {
                "cid-lex": {"acct": "fleet9999", "source": "lex"},
            },
        }
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "podcast"), exist_ok=True)
            os.makedirs(os.path.join(td, "trail"), exist_ok=True)
            Path(td, "podcast", "trih_onboard.json").write_text(
                json.dumps({"slug": "trih", "name": "The Rest Is History"}), encoding="utf-8"
            )
            self.assertEqual(FC.resolve_ship_account("ob", td, pol, acct_st), "main")
            self.assertEqual(FC.resolve_ship_account("trih", td, pol, acct_st), "fleet6591")
            self.assertEqual(FC.resolve_ship_account("lex", td, pol, acct_st), "fleet9999")
            self.assertEqual(FC.resolve_ship_account("brand_new", td, pol, acct_st), "fleet6591")

        # Main is busy running ob-backfill (load=1), fleet6591 is idle (load=0) with 2 ships waiting!
        all_wf = [
            ("ob-backfill.yml", "main"),
            ("trih-backfill.yml", "fleet6591"),
            ("phil-backfill.yml", "fleet6591"),
            ("main2-backfill.yml", "main"),
        ]
        active = {"ob-backfill.yml": 1, "trih-backfill.yml": 0, "phil-backfill.yml": 0, "main2-backfill.yml": 0}
        scored = [
            (400, "trih", "trih-backfill.yml", "fleet6591"),
            (250, "main2", "main2-backfill.yml", "main"),
            (150, "phil", "phil-backfill.yml", "fleet6591"),
        ]
        picks, load_by, free_by, congested = FC.plan_per_account_dispatches(
            all_wf, active, scored, per_acct_limit=1
        )
        # fleet6591 admits top-backlog ship 'trih' EVEN THOUGH 'main' is busy!
        # 'main2' is blocked because 'main' is busy (congested=['main']).
        # 'phil' waits because 'fleet6591' took its 1 slot (not congested because load was 0).
        self.assertEqual(picks, [(400, "trih", "trih-backfill.yml", "fleet6591")])
        self.assertEqual(load_by, {"main": 1, "fleet6591": 0})
        self.assertEqual(free_by, {"main": 0, "fleet6591": 1})
        self.assertEqual(congested, ["main"])

    def test_in_progress_count_excludes_finishing_run_id_and_conductor_yml_contract(self):
        # Finishing run calling fleet-conductor.yml must NOT self-lock its own account
        def fake_api(method, url, token, body=None):
            if "status=in_progress" in url:
                return 200, {"total_count": 1, "workflow_runs": [{"id": 999001}]}
            return 200, {"total_count": 0, "workflow_runs": []}

        with mock.patch.object(FC, "api", side_effect=fake_api):
            self.assertEqual(FC.in_progress_count("canary-backfill.yml", "tok", "o/r"), 1)
            self.assertEqual(
                FC.in_progress_count("canary-backfill.yml", "tok", "o/r", ignore_run_id="999001"),
                0,
            )
            self.assertEqual(
                FC.in_progress_count("canary-backfill.yml", "tok", "o/r", ignore_run_id="888888"),
                1,
            )

        fc_yml = yaml.safe_load((ROOT / ".github/workflows/fleet-conductor.yml").read_text(encoding="utf-8"))
        # PyYAML parses bare YAML 'on:' as boolean True
        on_block = fc_yml.get("on") or fc_yml.get(True) or {}
        self.assertIn("finishing_run_id", on_block["workflow_dispatch"]["inputs"])
        self.assertFalse(fc_yml["concurrency"]["cancel-in-progress"])


class TestStage2AdversarialRegressions(unittest.TestCase):
    def test_await_post_slot_and_retry_reserve_posting_atomically(self):
        clk = _FakeClock(1000.0)
        ctrl = SC.SlotController(
            owner="ob", acct="main", max_slots=5,
            clock=clk.now, sleep=clk.sleep,
        )
        # Fill 4/5 processing slots
        for i in range(4):
            p = ctrl.acquire_upload_gate("c1", f"ep{i}", 600)
            ctrl.mark_posted(p)
        # 2 concurrent workers want the SINGLE remaining slot (cap=5, proc=4)
        p5 = ctrl.acquire_upload_gate("c1", "ep5", 600)
        p6 = SC.SlotPermit("ob-extra", "c1", "ep6", 600, "main", clk.now())
        ctrl._inflight[p6.key] = p6

        # First worker atomically reserves state="posting" -> succeeds immediately
        self.assertTrue(ctrl.await_post_slot(p5, "c1", wait_s=1.0))
        self.assertEqual(p5.state, "posting")
        self.assertEqual(ctrl.stats()["inflight_posting"], 1)
        # Second worker MUST block (returns False on short wait_s=1.0) instead of racing POST!
        self.assertFalse(ctrl.await_post_slot(p6, "c1", wait_s=1.0))
        # Retry permit also honors posting reservation
        ctrl.cancel_permit(p6)
        # Once p5 finishes posting (canceled), retry permit gets the slot atomically as state="posting"
        ctrl.cancel_permit(p5)
        pr = ctrl.acquire_post_retry_permit("c1", "ep7", 600, wait_s=1.0)
        self.assertEqual(pr.state, "posting")
        self.assertEqual(ctrl.stats()["inflight_posting"], 1)

    def test_on_slot_busy_coalesces_concurrent_burst_within_pause_window(self):
        clk = _FakeClock(2000.0)
        released = []

        class _FS:
            @staticmethod
            def release(owner, sid, tok, log=None, acct="main"):
                released.append(sid)
                return True

        ctrl = SC.SlotController(
            owner="ob", acct="main", max_slots=5, aimd_pause_s=20.0, aimd_hold_s=180.0,
            fetch_medias_fn=lambda c: "", fetch_index_fn=lambda: "",
            slots_mod=_FS, gh_token_fn=lambda: "tok",
            clock=clk.now, sleep=clk.sleep,
        )
        p1 = ctrl.acquire_upload_gate("c1", "e1", 600)
        p2 = ctrl.acquire_upload_gate("c1", "e2", 600)
        p3 = ctrl.acquire_upload_gate("c1", "e3", 600)
        ctrl.attach_sid(p1, "o1")
        ctrl.attach_sid(p2, "o2")
        ctrl.attach_sid(p3, "o3")

        # 3 workers collide on the SAME saturation burst (1s apart) -> target drops ONCE (5->4, NOT 5->2!)
        ctrl.on_slot_busy(p1, "c1")
        clk.t += 1.0
        ctrl.on_slot_busy(p2, "c1")
        clk.t += 1.0
        ctrl.on_slot_busy(p3, "c1")
        self.assertEqual(ctrl.target_inflight, 4)
        self.assertEqual(ctrl.busy_events, 3)
        self.assertEqual(released, ["o1", "o2", "o3"])

        # After pause window expires (t + 25s), a genuinely NEW busy wave drops 4->3
        clk.t += 25.0
        ctrl.on_slot_busy(None, "c1")
        self.assertEqual(ctrl.target_inflight, 3)

    def test_vip_ttl_headroom_live_processing_renewal_and_waf_empty_html_safety(self):
        # 1) VIP ai_sub=True gets higher TTL than non-VIP while non-VIP keeps exact formula
        self.assertEqual(SC.estimate_ttl_s(3060), 453)
        self.assertGreater(SC.estimate_ttl_s(3060, ai_sub=True), 600)

        # 2) Live server confirming '正在处理' extends local exp_at -> NEVER prematurely evicted
        clk = _FakeClock(1000.0)
        released = []

        class _FS:
            @staticmethod
            def release(owner, sid, tok, log=None, acct="main"):
                released.append(sid)
                return True

        live_proc = (
            '<div class="dragBox"><a class="rl-title" title="VIP Ep">VIP Ep</a>'
            '<div class="media_id" data="m1"></div><span class="badge">正在处理</span></div>'
        )
        ctrl = SC.SlotController(
            owner="ob", acct="main", max_slots=5, clock=clk.now, sleep=clk.sleep,
            fetch_medias_fn=lambda c: live_proc, slots_mod=_FS, gh_token_fn=lambda: "tok",
        )
        p = ctrl.acquire_upload_gate("c1", "VIP Ep", 3060, ai_sub=False)
        ctrl.attach_sid(p, "o1")
        ctrl.mark_posted(p)
        clk.t += 460.0  # past 453s TTL, but server STILL says '正在处理'!
        ctrl.poll_sensors("c1", force=True)
        self.assertEqual(ctrl.stats()["inflight_processing"], 1)
        self.assertEqual(released, [])

        # 3) Empty/WAF HTML with 0 dragBox items NEVER wipes active permits!
        ctrl._fetch_medias = lambda c: "<html><body>WAF challenge</body></html>"
        clk.t += 30.0
        ctrl.poll_sensors("c1", force=True)
        self.assertEqual(ctrl.stats()["inflight_processing"], 1)
        self.assertEqual(released, [])

        # 4) Once genuinely stale & expired in acquire_upload_gate, distributed sid IS released
        clk.t += 2000.0
        ctrl.acquire_upload_gate("c1", "Next Ep", 600)
        self.assertEqual(released, ["o1"])

    def test_badge_parser_resists_rl_title_body_spoofing(self):
        # Title text contains '处理完成' while actual badge is '正在处理' -> MUST be processing!
        h1 = (
            '<div class="dragBox"><a class="rl-title" title="Talk about 处理完成">Talk about 处理完成</a>'
            '<div class="media_id" data="m1"></div><span class="badge">正在处理</span></div>'
        )
        r1 = SC.parse_processing_badges(h1)
        self.assertEqual(r1["processing_count"], 1)
        self.assertIn(SC.norm_title("Talk about 处理完成"), r1["processing_titles"])

        # Title text contains '正在处理' while actual badge is '处理完成' -> MUST be completed!
        h2 = (
            '<div class="dragBox"><a class="rl-title" title="Talk about 正在处理">Talk about 正在处理</a>'
            '<div class="media_id" data="m2"></div><span class="badge">处理完成</span></div>'
        )
        r2 = SC.parse_processing_badges(h2)
        self.assertEqual(r2["processing_count"], 0)
        self.assertIn(SC.norm_title("Talk about 正在处理"), r2["completed_titles"])

    def test_upload_media_triggers_storm_breaker_on_first_ssl_error(self):
        gate = SC.AdaptiveUploadGate()
        gate.k_up = 3
        calls = [0]

        def fake_ses_req(method, url, **kw):
            calls[0] += 1
            if calls[0] == 1:
                raise requests.exceptions.SSLError("SSLEOFError")
            return _Resp(200, '{"success":true,"fileId":"fid-ok"}')

        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tf:
            tf.write(b"x" * 2048)
            mp3 = tf.name
        try:
            with mock.patch.object(OB, "_UP_GATE", gate), \
                 mock.patch.object(OB.SES, "request", side_effect=fake_ses_req), \
                 mock.patch.object(OB.time, "sleep"), \
                 mock.patch.object(OB, "_last_req", [0.0]):
                fid = OB.upload_media(mp3)
            self.assertEqual(fid, "fid-ok")
            self.assertEqual(gate.storm_events, 1)
            self.assertEqual(gate.current_k(), 1)
        finally:
            os.unlink(mp3)

    def test_process_episode_cleans_permit_and_sid_on_ep_thumb_auth_error(self):
        released = []
        relogins = []

        class _FS:
            @staticmethod
            def claim(*a, **kw):
                return "o1"

            @staticmethod
            def release(owner, sid, tok, log=None, acct="main"):
                released.append(sid)
                return True

        ctrl = SC.SlotController(
            owner="ob", acct="main", max_slots=5,
            slots_mod=_FS, gh_token_fn=lambda: "tok",
        )
        ep = {"guid": "g-auth-thumb", "title": "Auth Thumb", "date": datetime.datetime(2025, 1, 1),
              "url": "u", "desc": "", "img": ""}
        st = {"synced": 0, "failed": [], "consec_fail": 0, "deferred": 0, "_ctrl": ctrl}
        with mock.patch.dict(os.environ, {"GH_TOKEN": "tok"}), \
             mock.patch.object(OB, "prep_audio", return_value=[("p1.mp3", 1, 1)]), \
             mock.patch.object(OB, "upload_media", return_value="mf1"), \
             mock.patch.object(OB, "eudic_slots", _FS), \
             mock.patch.object(OB, "ep_thumb_fid", side_effect=OB.AuthError("401")), \
             mock.patch.object(OB, "login", side_effect=lambda **kw: relogins.append(kw)), \
             mock.patch.object(OB, "_RELOGIN", [0]):
            ok = OB._process_episode(ep, "c1", b"img", set(), set(), {}, st)
        self.assertFalse(ok)
        self.assertEqual(ctrl.stats()["inflight_uploading"], 0)
        self.assertEqual(ctrl.stats()["inflight_posting"], 0)
        self.assertEqual(released, ["o1"])
        self.assertEqual(relogins, [{"force_password": True}])

    def test_ob_sort_preserves_errored_cid_in_dirty_file_and_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as td:
            df = os.path.join(td, "ob_dirty.json")
            with open(df, "w", encoding="utf-8") as f:
                json.dump({"cids": ["cid_A", "cid_B"]}, f)

            def fake_sort(cid, name=""):
                if cid == "cid_B":
                    raise TimeoutError("read timeout")
                return {"cid": cid, "name": name, "n": 10, "ok": True, "first": "a", "last": "b"}

            def _read_j(p, d=None):
                if not os.path.exists(p):
                    return d
                with open(p, encoding="utf-8") as fh:
                    return json.load(fh)

            with mock.patch.object(OSORT, "DIRTY_FILE", df), \
                 mock.patch.object(OSORT, "SORT_ALL", False), \
                 mock.patch.object(OSORT, "QUIET", True), \
                 mock.patch.object(OSORT.OB, "TRAIL", td), \
                 mock.patch.object(OSORT.OB, "login"), \
                 mock.patch.object(OSORT.OB, "ntfy"), \
                 mock.patch.object(OSORT.OB, "rj", side_effect=_read_j), \
                 mock.patch.object(OSORT.OB, "channel_id", return_value="cid_A"), \
                 mock.patch.object(OSORT, "sort_channel", side_effect=fake_sort):
                with self.assertRaises(SystemExit) as cm:
                    OSORT.main()
            self.assertEqual(cm.exception.code, 1)
            with open(df, encoding="utf-8") as fh:
                after = json.load(fh)
            self.assertEqual(after["cids"], ["cid_B"])

    def test_multithread_await_post_slot_grants_exactly_one_for_single_free_slot(self):
        ctrl = SC.SlotController(owner="ob", acct="main", max_slots=5)
        for i in range(4):
            p = ctrl.acquire_upload_gate("c1", f"ep{i}", 600)
            ctrl.mark_posted(p)
        # 3 concurrent threads race for the 1 remaining slot
        permits = [SC.SlotPermit(f"ob-t{i}", "c1", f"race{i}", 600, "main", time.time()) for i in range(3)]
        for p in permits:
            ctrl._inflight[p.key] = p
        barrier = threading.Barrier(3)
        results = []
        rlock = threading.Lock()

        def worker(p):
            barrier.wait()
            ok = ctrl.await_post_slot(p, "c1", wait_s=0.15)
            with rlock:
                results.append(ok)

        threads = [threading.Thread(target=worker, args=(p,)) for p in permits]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        # Exactly 1 thread succeeded before timeout; the other 2 timed out (False) instead of colliding!
        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), 2)

    def test_multithread_auth_error_serializes_relogin_once(self):
        barrier = threading.Barrier(3)
        relogin_started = threading.Event()
        relogin_calls = []

        def fake_login(force_password=False):
            relogin_calls.append(force_password)
            relogin_started.set()
            time.sleep(0.05)

        def fake_prep(url, key):
            barrier.wait()
            raise OB.AuthError("401 expired")

        st = {"synced": 0, "failed": [], "consec_fail": 0, "deferred": 0}
        eps = [
            {"guid": f"g-mt-{i}", "title": f"MT {i}", "date": datetime.datetime(2025, 1, i + 1),
             "url": "u", "desc": "", "img": ""}
            for i in range(3)
        ]
        done_times = []
        with mock.patch.object(OB, "prep_audio", side_effect=fake_prep), \
             mock.patch.object(OB, "login", side_effect=fake_login), \
             mock.patch.object(OB, "_RELOGIN", [0]):
            t0 = time.time()
            threads = [
                threading.Thread(
                    target=lambda e=ep: (OB._process_episode(e, "c1", b"", set(), set(), {}, st), done_times.append(time.time() - t0))
                )
                for ep in eps
            ]
            for th in threads:
                th.start()
            for th in threads:
                th.join()
        # Relogin ran exactly once with force_password=True, and ALL 3 threads waited for it to complete
        self.assertEqual(relogin_calls, [True])
        self.assertEqual(len(done_times), 3)
        self.assertTrue(all(dt >= 0.04 for dt in done_times), f"threads returned before relogin finished: {done_times}")

    def test_eudic_slots_release_sweeps_expired_zombies(self):
        written = []
        with mock.patch.object(ES, "_get_state", return_value=(
            {"v": 1, "slots": [
                {"slot": 1, "owner": "ob", "acct": "main", "exp": time.time() + 300},
                {"slot": 2, "owner": "ob", "acct": "main", "exp": time.time() - 60},
            ]}, "sha"
        )), \
             mock.patch.object(ES, "_put_state", side_effect=lambda st, sha, tok: written.append(json.loads(json.dumps(st))) or (True, 200)):
            self.assertTrue(ES.release("ob", "o1", "tok", acct="main"))
        self.assertEqual(written[-1]["slots"], [])


if __name__ == "__main__":
    unittest.main()
