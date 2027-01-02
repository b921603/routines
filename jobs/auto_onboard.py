#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""auto_onboard.py — work order 消費者：gate 全權自動化鏈的最後一哩（Stage #3）。

鏈路（全自動，事後可經 retire.yml 否決）：
    sweep 海選 → gate v2（政策硬門＋4 節點上下文 LLM 裁決＋動態配帳）
      → state/pit-work-order.json（含 short_name/slug/ch_desc/assigned_acct）
      → 本腳本 dispatch onboard.yml（生成＋上線＋first_run 首跑）
      → ntfy 通知（附 retire.yml 否決通道）
"""

from __future__ import annotations

import datetime
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request

_JOBS = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_JOBS)
for _p in (_JOBS, os.path.join(_REPO, "lib"), os.path.join(_REPO, "podcast")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    from onboard_podcast import SLUG_RE, RESERVED
except Exception:
    SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{2,20}$")
    RESERVED = {"ob", "podcast", "triage", "jobs", "cron", "discover",
                "account", "fleet", "face", "patrol", "onboard", "keepalive",
                "daily", "backfill", "sync"}

import ntfy as _NTFY  # noqa: E402


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def ntfy(title, body, prio=3):
    _NTFY.send(title, body, prio=prio, tags=["podcast"], log=log)


WO_DEFAULT = os.path.join(_REPO, "state", "pit-work-order.json")
ONBOARD_WF = "onboard.yml"


def slugify(name: str) -> str:
    """Word-boundary safe ASCII slugify with NFKD diacritic folding (3-21 chars, never chops words)."""
    # Strip subtitle after colon/dash/pipe first
    base = re.split(r"\s*(?:[:：|—–]| - )\s*", (name or "").strip())[0].strip() or (name or "")
    nfkd = unicodedata.normalize("NFKD", base)
    folded = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    words = [w for w in re.split(r"[^a-z0-9]+", folded.lower()) if w]
    if not words:
        return ""
    if not words[0][0].isalpha():
        words.insert(0, "show")
    out = ""
    for w in words:
        cand = f"{out}_{w}" if out else w
        if len(cand) <= 21:
            out = cand
        elif not out:
            out = w[:21]
            break
        else:
            break
    out = out.strip("_")
    if out.startswith("ob"):
        out = ("pod_" + out)[:21].rstrip("_")
    return out


def _norm_name(s: str) -> str:
    nfc = unicodedata.normalize("NFC", s or "").lower()
    return re.sub(r"[\W_]+", " ", nfc, flags=re.UNICODE).strip()


def mark_consumed(path: str, wo: dict, extra: dict) -> None:
    wo["consumed"] = dict({"at": time.strftime("%F %T")}, **extra)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(wo, f, ensure_ascii=False, indent=1)


def mark_dispatched(path: str, wo: dict, extra: dict) -> None:
    wo["dispatched"] = dict({"at": time.strftime("%F %T"), "ts": time.time()}, **extra)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(wo, f, ensure_ascii=False, indent=1)


def mark_onboarded(
    slug: str,
    show_name: str = "",
    *,
    assigned_acct: str = "",
    run_id: str = "",
    lang: str = "",
    repo_root: str = _REPO,
) -> dict:
    """Atomically mark matching work order consumed + flip gate approval to 'onboarded' + mark candidates(_es).json active."""
    slug_l = (slug or "").strip().lower()
    want_norm = _norm_name(show_name)
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    wo_updated = False
    appr_updated = 0
    cand_updated = 0
    matched_iid = ""
    matched_feed = ""
    eff_lang = (lang or "").strip().lower()

    wo_p = os.path.join(repo_root, "state", "pit-work-order.json")
    if os.path.exists(wo_p):
        try:
            with open(wo_p, encoding="utf-8") as f:
                wo = json.load(f)
            if isinstance(wo, dict):
                wo_slug = (wo.get("slug") or "").strip().lower()
                wo_name = _norm_name(wo.get("channel_name") or wo.get("name") or "")
                if (slug_l and wo_slug == slug_l) or (want_norm and wo_name == want_norm):
                    if wo.get("itunes_id"):
                        matched_iid = str(wo["itunes_id"]).strip()
                    if wo.get("feed_url"):
                        matched_feed = str(wo["feed_url"]).strip()
                    if not eff_lang and wo.get("lang"):
                        eff_lang = str(wo["lang"]).strip().lower()
                    if not wo.get("consumed"):
                        wo["consumed"] = {
                            "at": now_iso,
                            "slug": slug_l or wo_slug,
                            "assigned_acct": assigned_acct or wo.get("assigned_acct") or "",
                            "onboarded": True,
                            **({"run_id": str(run_id)} if run_id else {}),
                        }
                        with open(wo_p, "w", encoding="utf-8") as f:
                            json.dump(wo, f, ensure_ascii=False, indent=1)
                        wo_updated = True
        except Exception as ex:
            log(f"mark_onboarded wo err: {str(ex)[:80]}")

    # Also read sidecar / shows config RSS & lang if available for exact feed matching
    if slug_l and (not matched_feed or not eff_lang):
        candidates_sc = [
            os.path.join(repo_root, "shows", "es", slug_l, "config.json"),
            os.path.join(repo_root, "shows", "en", slug_l, "config.json"),
            os.path.join(repo_root, "podcast", f"{slug_l}_onboard.json"),
            os.path.join(repo_root, "state", "ships", f"{slug_l}.json"),
        ]
        for sc_p in candidates_sc:
            if os.path.exists(sc_p):
                try:
                    with open(sc_p, encoding="utf-8") as f:
                        sc = json.load(f)
                    if isinstance(sc, dict):
                        if not matched_feed and sc.get("rss"):
                            matched_feed = str(sc["rss"]).strip()
                        if not eff_lang and sc.get("lang"):
                            eff_lang = str(sc["lang"]).strip().lower()
                        if matched_feed and eff_lang:
                            break
                except Exception:
                    pass
    if eff_lang not in ("en", "es"):
        eff_lang = "en"

    gs_p = os.path.join(repo_root, "state", "gate-state.json")
    if os.path.exists(gs_p):
        try:
            with open(gs_p, encoding="utf-8") as f:
                gs = json.load(f)
            if isinstance(gs, dict):
                changed = False
                for a in (gs.get("approvals") or []):
                    if not isinstance(a, dict) or a.get("refunded"):
                        continue
                    a_slug = (a.get("slug") or "").strip().lower()
                    a_name = _norm_name(a.get("name") or "")
                    if (slug_l and a_slug == slug_l) or (want_norm and a_name == want_norm):
                        if not matched_iid and a.get("itunes_id"):
                            matched_iid = str(a["itunes_id"]).strip()
                        if a.get("status") != "onboarded":
                            a["status"] = "onboarded"
                            a["onboarded_at"] = now_iso
                            if run_id:
                                a["onboard_run_id"] = str(run_id)
                            changed = True
                            appr_updated += 1
                if changed:
                    with open(gs_p, "w", encoding="utf-8") as f:
                        json.dump(gs, f, ensure_ascii=False, indent=1)
        except Exception as ex:
            log(f"mark_onboarded gs err: {str(ex)[:80]}")

    # Mark matching candidate active/complete in state/candidates(_es).json immediately upon onboarding
    cand_fname = "candidates_es.json" if eff_lang == "es" else "candidates.json"
    cand_p = os.path.join(repo_root, "state", cand_fname)
    if os.path.exists(cand_p):
        try:
            with open(cand_p, encoding="utf-8") as f:
                cdb = json.load(f)
            items = cdb.get("items") if isinstance(cdb, dict) else None
            if isinstance(items, dict):
                norm_feed = re.sub(r"^https?://(?:www\.)?", "", matched_feed, flags=re.I).rstrip("/").lower() if matched_feed else ""
                d_now = datetime.datetime.now(datetime.timezone.utc).date()
                y_iso, w_iso, _ = d_now.isocalendar()
                cur_wk = f"{y_iso}-W{w_iso:02d}"
                today_s = d_now.isoformat()
                for k, v in items.items():
                    if not isinstance(v, dict):
                        continue
                    v_norm = _norm_name(v.get("name") or "")
                    v_feed = re.sub(r"^https?://(?:www\.)?", "", str(v.get("feed_url") or ""), flags=re.I).rstrip("/").lower()
                    hit = (
                        (matched_iid and str(k) == matched_iid)
                        or (norm_feed and v_feed and v_feed == norm_feed)
                        or (want_norm and v_norm == want_norm)
                        or (slug_l and v_norm and v_norm.replace(" ", "_") == slug_l)
                    )
                    if hit:
                        v["status"] = "active"
                        v["coverage_status"] = "complete"
                        v["onboarded_slug"] = slug_l
                        v["onboarded_at"] = now_iso
                        cov = v.setdefault("coverage", {})
                        if isinstance(cov, dict):
                            cov[cur_wk] = {
                                "present": True,
                                "hits": 1,
                                "status": "complete",
                                "best_ratio": 1,
                                "best_ep_count": (v.get("rss") or {}).get("items") or v.get("track_count") or None,
                                "stale_days": 0,
                                "latest_update": today_s,
                                "gap_summary": "艦隊既有維護節目（跳過）",
                            }
                        cand_updated += 1
                if cand_updated:
                    cdb["updated"] = now_iso
                    with open(cand_p, "w", encoding="utf-8") as f:
                        json.dump(cdb, f, ensure_ascii=False)
        except Exception as ex:
            log(f"mark_onboarded cand err: {str(ex)[:80]}")

    return {
        "wo_updated": wo_updated,
        "approvals_updated": appr_updated,
        "candidates_updated": cand_updated,
        "lang": eff_lang,
        "slug": slug_l,
    }


def post_dispatch(token: str, repo: str, payload: dict):
    req = urllib.request.Request(
        "https://api.github.com/repos/%s/actions/workflows/%s/dispatches"
        % (repo, ONBOARD_WF),
        data=json.dumps(payload).encode(), method="POST",
        headers={"Authorization": "Bearer " + token,
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, ""
    except urllib.error.HTTPError as e:
        return e.code, (e.read() or b"").decode()[:300]


def main() -> int:
    args = sys.argv[1:]
    if "--mark-onboarded" in args:
        def _arg(flag: str, default: str = "") -> str:
            return args[args.index(flag) + 1] if flag in args and args.index(flag) + 1 < len(args) else default
        res = mark_onboarded(
            _arg("--slug"),
            _arg("--show-name"),
            assigned_acct=_arg("--acct"),
            run_id=_arg("--run-id"),
            lang=_arg("--lang"),
            repo_root=_arg("--repo-root", _REPO),
        )
        log("auto_onboard mark-onboarded: %s" % json.dumps(res, ensure_ascii=False))
        return 0

    dry = "--dry-run" in args
    path = WO_DEFAULT
    if "--file" in args:
        path = args[args.index("--file") + 1]

    if not os.path.exists(path):
        log("auto_onboard: 無 work order（%s）——skip" % path)
        return 0
    with open(path, encoding="utf-8") as f:
        wo = json.load(f)
    if wo.get("consumed"):
        log("auto_onboard: 已消費（%s）——skip"
            % (wo["consumed"].get("slug") or wo["consumed"].get("skip")))
        return 0
    if wo.get("dispatched"):
        log("auto_onboard: 已派發待落地（%s @ %s）——skip"
            % (wo["dispatched"].get("slug") or wo.get("slug"), wo["dispatched"].get("at")))
        return 0

    name = (wo.get("channel_name") or wo.get("name") or "").strip()
    rss = (wo.get("feed_url") or "").strip()
    if not name:
        mark_consumed(path, wo, {"skip": "no_name"})
        log("auto_onboard: work order 缺 name——已標記跳過")
        return 0
    if not rss.startswith(("http://", "https://")):
        mark_consumed(path, wo, {"skip": "no_feed", "name": name})
        ntfy("auto_onboard: 無效 feed",
             "%s 的 feed_url 缺或非 http(s)——已標記跳過（work order: %s）"
             % (name, rss[:80]), 4)
        return 0

    raw_slug = (wo.get("slug") or "").strip().lower()
    slug = raw_slug if (raw_slug and SLUG_RE.match(raw_slug) and raw_slug not in RESERVED and not raw_slug.startswith("ob")) else slugify(name)
    if not SLUG_RE.match(slug) or slug in RESERVED or slug.startswith("ob"):
        mark_consumed(path, wo, {"skip": "bad_slug", "slug": slug, "name": name})
        ntfy("auto_onboard: slug 不合法",
             "「%s」→ %r 無法作為模組名——已標記跳過，需人工處理" % (name, slug), 4)
        return 0

    lang = (wo.get("lang") or "en").strip().lower()
    if lang not in ("en", "es"):
        lang = "en"
    for rel in (
        "shows/%s/%s/config.json" % (lang, slug),
        "podcast/%s_update.py" % slug,
        ".github/workflows/%s-daily.yml" % slug,
    ):
        if os.path.exists(os.path.join(_REPO, rel)):
            mark_consumed(path, wo, {"skip": "collision", "slug": slug})
            ntfy("auto_onboard: 節目已存在",
                 "「%s」（%s）基建已在庫——標記跳過，不重派" % (name, slug), 3)
            return 0

    short_name = (wo.get("short_name") or "").strip()
    if not short_name:
        short_name = re.split(r"\s*(?:[:：|—–]| - )\s*", name)[0].strip()[:48]
    ch_desc = (wo.get("ch_desc") or "").strip()[:280]
    assigned_acct = (wo.get("assigned_acct") or "").strip()
    routing_tier = (wo.get("routing_tier") or "bulk").strip().lower()
    if routing_tier not in ("flagship", "bulk"):
        routing_tier = "bulk"
    bucket_capacity = str(int(wo.get("bucket_capacity") or 100))

    inputs = {
        "slug": slug,
        "show_name": name,
        "rss": rss,
        "short_name": short_name,
        "ch_desc": ch_desc,
        "assigned_acct": assigned_acct,
        "lang": lang,
        "routing_tier": routing_tier,
        "bucket_capacity": bucket_capacity,
        "mode": "routines",
        "first_run": "true",
    }
    payload = {"ref": "main", "inputs": inputs}

    if dry:
        print("auto_onboard: DRY-RUN dispatch payload:")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    token = os.environ.get("GH_TOKEN") or ""
    repo = os.environ.get("GITHUB_REPOSITORY") or ""
    if not token or not repo:
        ntfy("auto_onboard: 缺環境變數",
             "GH_TOKEN/GITHUB_REPOSITORY 未設——work order 未消費（會重試）", 4)
        return 0

    st, body = post_dispatch(token, repo, payload)
    if st == 204:
        mark_dispatched(path, wo, {"slug": slug, "first_run": True,
                                   "assigned_acct": assigned_acct, "dispatch": st})
        ntfy("🤖 全權自動上艦：%s" % name,
             "slug=%s｜短名=%s｜配帳=%s｜onboard dispatched（待 onboard.yml 落地標記 consumed＋first_run 首跑）\n"
             "事後否決通道：GitHub Actions → retire.yml（slug=%s）。"
             % (slug, short_name, assigned_acct or "auto", slug), 3)
        log("auto_onboard: dispatched %s (204) slug=%s acct=%s (pending onboard landing)" % (name, slug, assigned_acct))
        return 0

    ntfy("auto_onboard: dispatch 失敗（將重試）",
         "「%s」→ onboard.yml HTTP %s：%s" % (name, st, body[:150]), 4)
    log("auto_onboard: dispatch failed st=%s body=%s" % (st, body[:200]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
