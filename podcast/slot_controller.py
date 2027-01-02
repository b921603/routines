#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""slot_controller.py — 3-stage dual-sensor 5-slot AIMD backpressure & adaptive upload gate.

Empirically calibrated from Stage #2 Phase 2A sandbox experiments (2026-12-13):
  - Slot-hold linear law: T_hold(D_min) ~= 16 + 6.79 * D_min s (R^2 = 0.99998)
  - Safe distributed fallback TTL: max(60, ceil(45 + 8.0 * D_min)) s
  - Dual live sensors (1:1 zero-lag sync with backend 5-slot release):
      1. GET /ting/GetPrivateMedias?sortby=0&page=0&channelId=<cid>
         ('正在处理' -> '处理完成' badge flip releases slot within <5s)
      2. GET /ting/index ('#checkLimitedTip' account-global 5/5 & zombie-slot guard)
  - Fresh-FID ordering: confirm free slot (or imminent <=20s release) BEFORE
    uploading media/thumb so thumb_fid (~80s GC) and media_fid (~900s GC) stay fresh.
  - AIMD 5-slot controller: steady target=5 (minus foreign-repo active slots on same
    account); on SlotBusyError -> immediate 20s POST pause, force dual-sensor poll,
    drop target 5 -> 4 for 180s, then probe back up to 5.
  - Adaptive upload concurrency gate K_up in {1, 2, 3} with 2s connect stagger:
      * Off-peak (EMA >= 300 KB/s) -> K_up = 1
      * Peak CN bottleneck (EMA < 150 KB/s, healthy) -> ramp 1 -> 2 -> 3 (2.86x verified)
      * Storm circuit breaker: any SSLError/ConnectionResetError/ConnectTimeout
        immediately drops K_up = 1 for 300s cooldown.

Zero show-specific tokens; safe to share verbatim across routines and standalone ships.
"""
from __future__ import annotations

import contextlib
import html as _html
import math
import os
import re
import threading
import time
import unicodedata

_RL_TITLE_TAG_RE = re.compile(
    r'<([a-zA-Z0-9]+)[^>]*class="[^"]*rl-title[^"]*"[^>]*>.*?</\1>',
    re.S,
)
_PROC_TAG_RE = re.compile(
    r'<([a-zA-Z0-9]+)[^>]*>[^<]*(正在处理|处理完成|处理失败)[^<]*</\1>'
)
_BADGE_RE = re.compile(
    r'<span[^>]*class="[^"]*(?:badge|label|state|status)[^"]*"[^>]*>([^<]+)<'
)
_STORM_TOKENS = (
    "ssleoferror",
    "sslerror",
    "connectionreseterror",
    "connecttimeout",
    "connection aborted",
    "remotedisconnected",
    "eof occurred in violation",
    "10054",
    "timed out",
)


def norm_title(s: str) -> str:
    nfc = unicodedata.normalize("NFC", s or "").lower()
    return re.sub(r"[\W_]+", "", nfc, flags=re.UNICODE)


def estimate_hold_s(dur_s: float) -> float:
    """Empirical backend slot hold time (seconds): T_hold(D_min) ~= 16 + 6.79 * D_min."""
    if dur_s is None:
        return 240.0
    dur_min = max(0.0, float(dur_s)) / 60.0
    return 16.0 + 6.79 * dur_min


def estimate_ttl_s(dur_s, ai_sub: bool = False, lang: str = "en") -> int:
    """Safe fallback distributed slot TTL (seconds):
    - Non-VIP EN transcode: max(60, ceil(45 + 8.0 * D_min))
    - Non-VIP ES transcode: max(90, ceil(60 + 9.5 * D_min)) (>= 9.0 s/min; P1 60m ~ 8.43 s/min)
    - VIP AI subtitle + machine translation: max(90, ceil(90 + 10.5 * D_min))
      (live ob-backfill #81 proved 51m VIP AI+MT exceeds 452s non-VIP TTL)."""
    lang_k = str(lang or "en").strip().lower()
    if dur_s is None:
        if ai_sub:
            return 540
        return 420 if lang_k == "es" else 360
    dur_min = max(0.0, float(dur_s)) / 60.0
    if ai_sub:
        return max(90, math.ceil(90.0 + 10.5 * dur_min))
    if lang_k == "es":
        return max(90, math.ceil(60.0 + 9.5 * dur_min))
    return max(60, math.ceil(45.0 + 8.0 * dur_min))


def parse_processing_badges(html_text: str) -> dict:
    """Parse GetPrivateMedias?sortby=0&page=0 HTML for live transcode status badges.
    Prioritizes explicit badge spans and strips rl-title elements/title attributes so
    episode titles containing 正在处理/处理完成 cannot spoof badge status."""
    items = []
    proc_titles = set()
    done_titles = set()
    fail_titles = set()
    for b in re.split(r'<div class="dragBox">', html_text or "")[1:]:
        m_id = (re.search(r'media_id"[^>]*data="([^"]+)"', b)
                or re.search(r'data-id="([^"]+)"', b))
        m_title = re.search(r'rl-title"[^>]*title="([^"]*)"', b)
        title = _html.unescape(m_title.group(1)).strip() if m_title else ""
        nt = norm_title(title)

        badge = ""
        explicit_status = False
        for m_badge in _BADGE_RE.finditer(b):
            cand = _html.unescape(m_badge.group(1)).strip()
            if not badge:
                badge = cand
            if "正在处理" in cand:
                badge = "正在处理"
                explicit_status = True
                break
            if "处理完成" in cand:
                badge = "处理完成"
                explicit_status = True
                break
            if "处理失败" in cand or "失败" in cand:
                badge = "处理失败"
                explicit_status = True
                break

        cleaned = _RL_TITLE_TAG_RE.sub("", b)
        cleaned = re.sub(r'title="[^"]*"', "", cleaned)
        if explicit_status:
            processing = badge == "正在处理"
            completed = badge == "处理完成"
            failed = badge == "处理失败"
        else:
            m_tag = _PROC_TAG_RE.search(cleaned)
            if m_tag:
                badge = _html.unescape(m_tag.group(2)).strip()
                processing = badge == "正在处理"
                completed = badge == "处理完成"
                failed = badge == "处理失败"
            else:
                processing = (badge == "正在处理") or ("正在处理" in cleaned)
                completed = (badge == "处理完成") or (not processing and "处理完成" in cleaned)
                failed = (badge == "处理失败") or ("失败" in badge) or ("处理失败" in cleaned)

        items.append({
            "id": m_id.group(1) if m_id else "",
            "title": title,
            "norm_title": nt,
            "badge": badge,
            "processing": processing,
            "completed": completed,
            "failed": failed,
        })
        if nt:
            if processing:
                proc_titles.add(nt)
            elif completed:
                done_titles.add(nt)
            elif failed:
                fail_titles.add(nt)

    return {
        "items": items,
        "processing_titles": proc_titles,
        "completed_titles": done_titles,
        "failed_titles": fail_titles,
        "processing_count": sum(1 for it in items if it["processing"]),
    }


def parse_index_limited_tip(html_text: str) -> bool:
    """Detect account-global 5/5 slot saturation marker on /ting/index."""
    return "checkLimitedTip" in (html_text or "")


def is_storm_error(exc: BaseException) -> bool:
    """Return True if exc indicates a cross-sea TLS/TCP connection storm error."""
    if exc is None:
        return False
    cls_names = {c.__name__.lower() for c in type(exc).__mro__}
    if cls_names & {"sslerror", "connectionerror", "connecttimeout",
                    "connectionreseterror", "brokenpipeerror", "timeouterror"}:
        return True
    msg = str(exc).lower()
    return any(tok in msg for tok in _STORM_TOKENS)


class AdaptiveUploadGate:
    """Adaptive upload concurrency gate K_up in {1, 2, 3} with 2s connect stagger
    and instant 300s storm circuit-breaker fallback to K_up=1."""

    def __init__(
        self,
        env_override=None,
        *,
        min_k: int = 1,
        max_k: int = 3,
        stagger_s: float = 2.0,
        ema_alpha: float = 0.35,
        offpeak_kbps: float = 300.0,
        peak_kbps: float = 150.0,
        storm_cooldown_s: float = 300.0,
        log=None,
        clock=None,
        sleep=None,
    ):
        self.min_k = max(1, int(min_k))
        self.max_k = max(self.min_k, int(max_k))
        self.stagger_s = max(0.0, float(stagger_s))
        self.ema_alpha = float(ema_alpha)
        self.offpeak_kbps = float(offpeak_kbps)
        self.peak_kbps = float(peak_kbps)
        self.storm_cooldown_s = max(0.0, float(storm_cooldown_s))
        self._log = log or (lambda m: None)
        self._clock = clock or time.time
        self._sleep = sleep or time.sleep
        self._custom_sleep = sleep is not None

        self._fixed_k = self._parse_override(env_override)
        self.k_up = self._fixed_k if self._fixed_k is not None else self.min_k
        self.ema_kbps = None
        self.healthy_streak = 0
        self.storm_until = 0.0
        self.storm_events = 0

        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._active = 0
        self._last_start = 0.0

    def _parse_override(self, raw):
        if raw is None:
            return None
        s = str(raw).strip().lower()
        if not s or s == "auto":
            return None
        try:
            v = int(s)
            return max(self.min_k, min(self.max_k, v))
        except (TypeError, ValueError):
            return None

    def configure_override(self, raw) -> None:
        with self._cond:
            self._fixed_k = self._parse_override(raw)
            if self._fixed_k is not None:
                self.k_up = self._fixed_k
            self._cond.notify_all()

    def _effective_k_locked(self, now: float) -> int:
        if now < self.storm_until:
            return self.min_k
        if self._fixed_k is not None:
            return self._fixed_k
        return max(self.min_k, min(self.max_k, self.k_up))

    def current_k(self) -> int:
        with self._cond:
            return self._effective_k_locked(self._clock())

    def acquire(self) -> None:
        wait_s = 0.0
        with self._cond:
            while True:
                now = self._clock()
                eff_k = self._effective_k_locked(now)
                if self._active < eff_k:
                    if self._last_start > 0.0 and self.stagger_s > 0.0:
                        wait_s = max(0.0, self._last_start + self.stagger_s - now)
                    else:
                        wait_s = 0.0
                    self._last_start = now + wait_s
                    self._active += 1
                    break
                self._cond.wait(timeout=1.0)
        if wait_s > 0.0:
            self._sleep(wait_s)

    def release(self) -> None:
        with self._cond:
            if self._active > 0:
                self._active -= 1
            self._cond.notify_all()

    @contextlib.contextmanager
    def slot(self):
        self.acquire()
        try:
            yield
        finally:
            self.release()

    def record_success(self, nbytes: int, dt_s: float) -> dict:
        if dt_s <= 0 or nbytes <= 0:
            return self.snapshot()
        kbps = (float(nbytes) / 1024.0) / float(dt_s)
        with self._cond:
            now = self._clock()
            if self.ema_kbps is None:
                self.ema_kbps = kbps
            else:
                self.ema_kbps = self.ema_alpha * kbps + (1.0 - self.ema_alpha) * self.ema_kbps
            self.healthy_streak += 1
            old_k = self.k_up
            if self._fixed_k is None and now >= self.storm_until:
                if self.ema_kbps >= self.offpeak_kbps:
                    self.k_up = self.min_k
                elif self.ema_kbps < self.peak_kbps:
                    if self.k_up < self.max_k:
                        self.k_up += 1
            if self.k_up != old_k:
                self._log(
                    f"  upload gate: K_up {old_k}->{self.k_up} "
                    f"(last={kbps:.1f} KB/s, ema={self.ema_kbps:.1f} KB/s)"
                )
                self._cond.notify_all()
            return self._snapshot_locked(now)

    def record_storm_error(self, exc: BaseException) -> int:
        with self._cond:
            now = self._clock()
            old_k = self._effective_k_locked(now)
            self.k_up = self.min_k
            self.storm_until = now + self.storm_cooldown_s
            self.healthy_streak = 0
            self.storm_events += 1
            self._log(
                f"  upload storm breaker: K_up {old_k}->{self.min_k} for "
                f"{int(self.storm_cooldown_s)}s ({type(exc).__name__}: {str(exc)[:60]})"
            )
            self._cond.notify_all()
            return self.min_k

    def _snapshot_locked(self, now: float) -> dict:
        return {
            "k_up": self.k_up,
            "effective_k": self._effective_k_locked(now),
            "fixed_k": self._fixed_k,
            "ema_kbps": round(self.ema_kbps, 1) if self.ema_kbps is not None else None,
            "active": self._active,
            "storm_events": self.storm_events,
            "in_storm_cooldown": now < self.storm_until,
        }

    def snapshot(self) -> dict:
        with self._cond:
            return self._snapshot_locked(self._clock())


class SlotPermit:
    """Tracks a single segment through Stage 2 (upload) and Stage 3 (server processing)."""

    __slots__ = (
        "key",
        "cid",
        "title",
        "norm_title",
        "dur_s",
        "acct",
        "lang",
        "ai_sub",
        "state",
        "reserved_at",
        "posted_at",
        "ttl_s",
        "exp_at",
        "sid",
        "seen_processing",
    )

    def __init__(self, key: str, cid: str, title: str, dur_s, acct: str, now: float,
                 ai_sub: bool = False, state: str = "uploading", lang: str = "en"):
        self.key = key
        self.cid = cid
        self.title = title
        self.norm_title = norm_title(title)
        self.dur_s = dur_s
        self.acct = acct
        self.lang = str(lang or "en").strip().lower()
        self.ai_sub = bool(ai_sub)
        self.state = state
        self.reserved_at = now
        self.posted_at = 0.0
        self.ttl_s = estimate_ttl_s(dur_s, ai_sub=self.ai_sub, lang=self.lang)
        self.exp_at = now + 2100.0
        self.sid = None
        self.seen_processing = False


class SlotController:
    """3-stage dual-sensor 5-slot AIMD backpressure controller for one Eudic account."""

    def __init__(
        self,
        *,
        owner: str = "podcast",
        acct: str = "main",
        lang: str = "en",
        max_slots: int = 5,
        poll_interval_s: float = 12.0,
        aimd_pause_s: float = 20.0,
        aimd_hold_s: float = 180.0,
        preupload_eta_s: float = 20.0,
        fetch_medias_fn=None,
        fetch_index_fn=None,
        slots_mod=None,
        gh_token_fn=None,
        log=None,
        clock=None,
        sleep=None,
    ):
        self.owner = owner
        self.acct = acct
        self.lang = str(lang or "en").strip().lower()
        self.max_slots = max(1, int(max_slots))
        self.target_inflight = self.max_slots
        self.poll_interval_s = max(1.0, float(poll_interval_s))
        self.aimd_pause_s = max(0.0, float(aimd_pause_s))
        self.aimd_hold_s = max(0.0, float(aimd_hold_s))
        self.preupload_eta_s = max(0.0, float(preupload_eta_s))

        self._fetch_medias = fetch_medias_fn
        self._fetch_index = fetch_index_fn
        self._slots_mod = slots_mod
        self._gh_token_fn = gh_token_fn or (lambda: os.environ.get("GH_TOKEN") or "")
        self._log = log or (lambda m: None)
        self._clock = clock or time.time
        self._sleep = sleep or time.sleep
        self._custom_sleep = sleep is not None

        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._poll_lock = threading.Lock()

        self._seq = 0
        self._inflight = {}          # key -> SlotPermit
        self.foreign_active = 0
        self.index_limited = False
        self.pause_until = 0.0
        self.aimd_restore_at = 0.0
        self._last_busy_drop_at = 0.0
        self._last_poll_at = 0.0
        self._last_foreign_at = 0.0

        self.polls = 0
        self.busy_events = 0
        self.completed_releases = 0
        self.ttl_releases = 0

    def _gh_token(self) -> str:
        try:
            return self._gh_token_fn() or ""
        except Exception:
            return ""

    def _effective_cap_locked(self) -> int:
        return max(1, min(self.target_inflight, self.max_slots - self.foreign_active))

    def _counts_locked(self):
        proc = sum(1 for p in self._inflight.values() if p.state == "processing")
        posting = sum(1 for p in self._inflight.values() if p.state == "posting")
        up = sum(1 for p in self._inflight.values() if p.state == "uploading")
        return proc, posting, up

    def _soonest_eta_locked(self, now: float):
        etas = []
        for p in self._inflight.values():
            if p.state == "processing" and p.posted_at > 0.0:
                rem = (p.posted_at + estimate_hold_s(p.dur_s)) - now
                etas.append(max(0.0, rem))
        return min(etas) if etas else None

    def _expire_stale_locked(self, now: float) -> list:
        expired = []
        for k, p in list(self._inflight.items()):
            if p.state == "processing" and now >= p.exp_at:
                p.state = "released"
                self._inflight.pop(k, None)
                self.ttl_releases += 1
                expired.append(p)
            elif p.state in ("uploading", "posting") and (now - p.reserved_at) >= 2100.0:
                p.state = "released"
                self._inflight.pop(k, None)
                expired.append(p)
        if (self.target_inflight < self.max_slots
                and self.aimd_restore_at > 0.0
                and now >= self.aimd_restore_at):
            old_t = self.target_inflight
            self.target_inflight = min(self.max_slots, self.target_inflight + 1)
            self.aimd_restore_at = (
                now + self.aimd_hold_s if self.target_inflight < self.max_slots else 0.0
            )
            self._log(f"  slot AIMD probe: target_inflight {old_t}->{self.target_inflight}")
        return expired

    def _release_distributed(self, permits: list) -> None:
        if not self._slots_mod or not permits:
            return
        token = self._gh_token()
        if not token:
            return
        for p in permits:
            if p.sid:
                try:
                    self._slots_mod.release(
                        self.owner, p.sid, token, log=self._log, acct=p.acct
                    )
                except Exception as ex:
                    self._log(f"  slot release err ({p.sid}): {str(ex)[:60]}")
                p.sid = None

    def _refresh_foreign_slots(self, now: float, force: bool = False) -> None:
        if not self._slots_mod or not hasattr(self._slots_mod, "peek_slots"):
            return
        if not force and (now - self._last_foreign_at) < 30.0:
            return
        token = self._gh_token()
        if not token:
            return
        try:
            rows = self._slots_mod.peek_slots(token, acct=self.acct)
            if rows is not None:
                foreign = sum(1 for s in rows if s.get("owner") != self.owner)
                with self._lock:
                    self.foreign_active = foreign
                    self._last_foreign_at = now
        except Exception:
            pass

    def poll_sensors(self, cid: str = "", force: bool = False, check_index=None) -> dict:
        """Poll GetPrivateMedias page=0 badges + optional /ting/index #checkLimitedTip,
        immediately releasing completed local & distributed slots."""
        with self._poll_lock:
            now = self._clock()
            skipped_expired = None
            with self._lock:
                if not force and self._last_poll_at > 0.0 and (now - self._last_poll_at) < self.poll_interval_s:
                    skipped_expired = self._expire_stale_locked(now)
                    if skipped_expired:
                        self._cond.notify_all()
                else:
                    cids = sorted({
                        p.cid for p in self._inflight.values()
                        if p.state == "processing" and p.cid
                    } | ({cid} if cid else set()))
                    want_index = (
                        bool(check_index)
                        if check_index is not None
                        else (force or self.index_limited or self.foreign_active > 0)
                    )
            if skipped_expired is not None:
                self._release_distributed(skipped_expired)
                return {"skipped": True, "released": len(skipped_expired)}

            self._refresh_foreign_slots(now, force=force)

            parsed_by_cid = {}
            max_proc_seen = 0
            if self._fetch_medias:
                for c in cids:
                    try:
                        body = self._fetch_medias(c)
                        info = parse_processing_badges(body or "")
                        parsed_by_cid[c] = info
                        max_proc_seen = max(max_proc_seen, info["processing_count"])
                    except Exception as ex:
                        if type(ex).__name__ == "AuthError":
                            raise
                        self._log(f"  sensor medias err ({c[:8]}): {str(ex)[:60]}")

            if check_index is None and not want_index:
                with self._lock:
                    if max_proc_seen >= max(1, self.target_inflight - 1):
                        want_index = True

            idx_limited = None
            if want_index and self._fetch_index:
                try:
                    idx_html = self._fetch_index()
                    idx_limited = parse_index_limited_tip(idx_html or "")
                except Exception as ex:
                    if type(ex).__name__ == "AuthError":
                        raise
                    self._log(f"  sensor index err: {str(ex)[:60]}")

            now2 = self._clock()
            released_permits = []
            with self._cond:
                self._last_poll_at = now2
                self.polls += 1
                if idx_limited is not None:
                    self.index_limited = idx_limited

                for k, p in list(self._inflight.items()):
                    if p.state != "processing":
                        continue
                    info = parsed_by_cid.get(p.cid)
                    if not info or not info.get("items"):
                        # Empty/WAF HTML with 0 dragBox items must NEVER release active permits
                        continue
                    nt = p.norm_title
                    if nt in info["processing_titles"]:
                        p.seen_processing = True
                        # Live server confirmed item is STILL '正在处理' -> never let fallback TTL evict it
                        hard_cap = (p.posted_at if p.posted_at else p.reserved_at) + max(
                            float(p.ttl_s) * 2.0, 1200.0
                        )
                        p.exp_at = max(p.exp_at, min(hard_cap, now2 + 120.0))
                    elif nt in info["completed_titles"] or nt in info["failed_titles"]:
                        p.state = "released"
                        self._inflight.pop(k, None)
                        self.completed_releases += 1
                        released_permits.append(p)
                        dt_hold = now2 - p.posted_at if p.posted_at else 0.0
                        self._log(
                            f"  sensor release ✓ ({dt_hold:.0f}s): {p.title[:46]}"
                        )
                    elif (p.seen_processing
                          and (now2 - p.posted_at) >= 15.0
                          and info["processing_count"] < self.target_inflight):
                        p.state = "released"
                        self._inflight.pop(k, None)
                        self.completed_releases += 1
                        released_permits.append(p)
                        dt_hold = now2 - p.posted_at if p.posted_at else 0.0
                        self._log(
                            f"  sensor release (left proc, {dt_hold:.0f}s): {p.title[:46]}"
                        )

                expired = self._expire_stale_locked(now2)
                released_permits.extend(expired)
                self._cond.notify_all()

            self._release_distributed(released_permits)
            return {
                "skipped": False,
                "released": len(released_permits),
                "index_limited": self.index_limited,
                "max_proc_seen": max_proc_seen,
            }

    def _new_permit_locked(
        self, cid: str, title: str, dur_s, acct: str, now: float,
        *, ai_sub: bool = False, state: str = "uploading"
    ) -> SlotPermit:
        self._seq += 1
        key = f"{self.owner}-{self._seq}"
        p = SlotPermit(key, cid, title, dur_s, acct or self.acct, now, ai_sub=ai_sub, state=state, lang=self.lang)
        self._inflight[key] = p
        return p

    def _wait_step(self, sleep_for: float) -> None:
        if sleep_for <= 0.0:
            return
        if self._custom_sleep:
            self._sleep(sleep_for)
        else:
            with self._cond:
                self._cond.wait(timeout=sleep_for)

    def acquire_upload_gate(
        self, cid: str, title: str, dur_s, acct: str = "", wait_s: float = 600.0,
        ai_sub: bool = False
    ) -> SlotPermit:
        """Fresh-FID gate: wait until a slot is free (or imminent <=20s release) BEFORE upload."""
        acct = acct or self.acct
        deadline = self._clock() + max(0.0, float(wait_s))
        while True:
            need_poll = False
            sleep_for = 0.0
            expired = []
            granted = None
            with self._cond:
                now = self._clock()
                expired = self._expire_stale_locked(now)
                cap = self._effective_cap_locked()
                proc, posting, up = self._counts_locked()
                eta = self._soonest_eta_locked(now)
                paused = now < self.pause_until
                can_enter = (
                    not paused
                    and not self.index_limited
                    and (
                        (proc + posting + up) < cap
                        or (
                            self.preupload_eta_s > 0.0
                            and up < 1
                            and posting == 0
                            and proc > 0
                            and eta is not None
                            and eta <= self.preupload_eta_s
                        )
                    )
                )
                if can_enter or now >= deadline:
                    if not can_enter and now >= deadline:
                        self._log(f"  slot gate wait timeout ({int(wait_s)}s) — degrade proceed")
                    granted = self._new_permit_locked(
                        cid, title, dur_s, acct, now, ai_sub=ai_sub, state="uploading"
                    )
                elif (now - self._last_poll_at) >= self.poll_interval_s:
                    need_poll = True
                else:
                    next_poll = max(0.2, self._last_poll_at + self.poll_interval_s - now)
                    pause_rem = max(0.0, self.pause_until - now) if paused else next_poll
                    sleep_for = min(next_poll, max(0.2, pause_rem), max(0.1, deadline - now))
            if expired:
                self._release_distributed(expired)
            if granted is not None:
                return granted
            if need_poll:
                self.poll_sensors(cid, force=False)
            elif sleep_for > 0.0:
                self._wait_step(sleep_for)

    def await_post_slot(self, permit: SlotPermit, cid: str, wait_s: float = 600.0) -> bool:
        """Atomically reserve an actual server processing slot (state='posting') before post()."""
        deadline = self._clock() + max(0.0, float(wait_s))
        while True:
            need_poll = False
            sleep_for = 0.0
            expired = []
            outcome = None
            with self._cond:
                now = self._clock()
                expired = self._expire_stale_locked(now)
                cap = self._effective_cap_locked()
                proc, posting, _up = self._counts_locked()
                other_posting = posting - (
                    1 if (permit is not None and permit.state == "posting") else 0
                )
                paused = now < self.pause_until
                if not paused and not self.index_limited and (proc + other_posting) < cap:
                    if permit is not None:
                        permit.state = "posting"
                        self._inflight[permit.key] = permit
                    outcome = True
                elif now >= deadline:
                    self._log(f"  post slot wait timeout ({int(wait_s)}s) — degrade proceed")
                    if permit is not None:
                        permit.state = "posting"
                        self._inflight[permit.key] = permit
                    outcome = False
                elif (now - self._last_poll_at) >= self.poll_interval_s:
                    need_poll = True
                else:
                    next_poll = max(0.2, self._last_poll_at + self.poll_interval_s - now)
                    pause_rem = max(0.0, self.pause_until - now) if paused else next_poll
                    sleep_for = min(next_poll, max(0.2, pause_rem), max(0.1, deadline - now))
            if expired:
                self._release_distributed(expired)
            if outcome is not None:
                return outcome
            if need_poll:
                self.poll_sensors(cid, force=False)
            elif sleep_for > 0.0:
                self._wait_step(sleep_for)

    def acquire_post_retry_permit(
        self, cid: str, title: str, dur_s, acct: str = "", wait_s: float = 600.0,
        ai_sub: bool = False
    ) -> SlotPermit:
        """Re-enter gate for retrying POST after SlotBusyError, atomically reserving state='posting'."""
        acct = acct or self.acct
        deadline = self._clock() + max(0.0, float(wait_s))
        while True:
            need_poll = False
            sleep_for = 0.0
            expired = []
            granted = None
            with self._cond:
                now = self._clock()
                expired = self._expire_stale_locked(now)
                cap = self._effective_cap_locked()
                proc, posting, _up = self._counts_locked()
                paused = now < self.pause_until
                if (not paused and not self.index_limited and (proc + posting) < cap) or now >= deadline:
                    granted = self._new_permit_locked(
                        cid, title, dur_s, acct, now, ai_sub=ai_sub, state="posting"
                    )
                elif (now - self._last_poll_at) >= self.poll_interval_s:
                    need_poll = True
                else:
                    next_poll = max(0.2, self._last_poll_at + self.poll_interval_s - now)
                    pause_rem = max(0.0, self.pause_until - now) if paused else next_poll
                    sleep_for = min(next_poll, max(0.2, pause_rem), max(0.1, deadline - now))
            if expired:
                self._release_distributed(expired)
            if granted is not None:
                return granted
            if need_poll:
                self.poll_sensors(cid, force=False)
            elif sleep_for > 0.0:
                self._wait_step(sleep_for)

    def attach_sid(self, permit: SlotPermit, sid) -> None:
        if permit is not None:
            with self._lock:
                permit.sid = sid

    def mark_posted(self, permit: SlotPermit, ttl_s=None) -> bool:
        """Anchor permit & distributed TTL AFTER uploadprivatemedia returns 200."""
        if permit is None:
            return False
        now = self._clock()
        ttl_eff = int(ttl_s if ttl_s and ttl_s > 0 else permit.ttl_s)
        with self._cond:
            permit.state = "processing"
            permit.posted_at = now
            permit.ttl_s = ttl_eff
            permit.exp_at = now + ttl_eff
            self._inflight[permit.key] = permit
            sid = permit.sid
            acct = permit.acct
            self._cond.notify_all()
        if sid and self._slots_mod and hasattr(self._slots_mod, "update_exp"):
            token = self._gh_token()
            if token:
                try:
                    self._slots_mod.update_exp(
                        self.owner, sid, ttl_eff, token, acct=acct, log=self._log
                    )
                except Exception as ex:
                    self._log(f"  slot anchor err ({sid}): {str(ex)[:60]}")
        return True

    def on_slot_busy(self, permit: SlotPermit, cid: str) -> dict:
        """AIMD reaction on SlotBusyError: release distributed slot, pause 20s,
        drop target_inflight 5->4 for 180s (coalescing concurrent burst collisions within the
        same pause window so 3 workers never collapse 5->2 in 1s), force immediate dual-sensor refresh."""
        now = self._clock()
        to_release = []
        with self._cond:
            if permit is not None:
                permit.state = "released"
                self._inflight.pop(permit.key, None)
                if permit.sid:
                    to_release.append(permit)
            old_t = self.target_inflight
            should_drop = (
                now >= self.pause_until
                or self._last_busy_drop_at <= 0.0
                or (now - self._last_busy_drop_at) >= max(1.0, self.aimd_pause_s)
            )
            if should_drop:
                self.target_inflight = max(1, min(self.target_inflight, self.max_slots) - 1)
                self._last_busy_drop_at = now
            self.pause_until = max(self.pause_until, now + self.aimd_pause_s)
            self.aimd_restore_at = max(self.aimd_restore_at, now + self.aimd_hold_s)
            self.busy_events += 1
            if should_drop:
                self._log(
                    f"  slot AIMD backoff: target {old_t}->{self.target_inflight}, "
                    f"pause {int(self.aimd_pause_s)}s, hold {int(self.aimd_hold_s)}s"
                )
            else:
                self._log(
                    f"  slot AIMD coalesced (within active pause): target stays {self.target_inflight}"
                )
            self._cond.notify_all()

        self._release_distributed(to_release)
        sensor = self.poll_sensors(cid, force=True, check_index=True)
        return {
            "target_inflight": self.target_inflight,
            "pause_until": self.pause_until,
            "sensor": sensor,
        }

    def cancel_permit(self, permit: SlotPermit) -> None:
        if permit is None:
            return
        to_release = []
        with self._cond:
            permit.state = "released"
            self._inflight.pop(permit.key, None)
            if permit.sid:
                to_release.append(permit)
            self._cond.notify_all()
        self._release_distributed(to_release)

    def stats(self) -> dict:
        with self._lock:
            proc, posting, up = self._counts_locked()
            return {
                "owner": self.owner,
                "acct": self.acct,
                "target_inflight": self.target_inflight,
                "effective_cap": self._effective_cap_locked(),
                "inflight_processing": proc,
                "inflight_posting": posting,
                "inflight_uploading": up,
                "foreign_active": self.foreign_active,
                "index_limited": self.index_limited,
                "polls": self.polls,
                "busy_events": self.busy_events,
                "completed_releases": self.completed_releases,
                "ttl_releases": self.ttl_releases,
            }
