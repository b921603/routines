#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/retire_podcast.py — 事後一鍵否決閉環（Stage #3 Q5）。

流程（嚴守 Bulwark 先例，零破壞性刪檔）：
  1. 保留目標平台上所有已上傳的頻道與集數（preserve_channels=True）
  2. 於 policies/policies.json#pipeline.pits 將該節目設為 status="paused" ＋ pause_note
  3. 於 sidecar（podcast/{slug}_onboard.json 與 state/ships/{slug}.json）寫入 paused: true
  4. 透過 GitHub API 停用該節目對應的 *-daily.yml 與 *-backfill.yml workflows
  5. 於 state/candidates.json 標記 vetoed: true（永久不再入選）
  6. 於 state/gate-state.json#vetoes[] 寫入結構化負面偏好記憶；若 refund_budget=True，
     將近 30 天對應核准紀錄標記 refunded: true 釋放當月開坑額度
  7. 透過 lib/ntfy.py 發送確認通知
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
import time
import unicodedata
import requests

_JOBS = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_JOBS)
for _p in (_JOBS, os.path.join(_REPO, "lib"), os.path.join(_REPO, "podcast")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ntfy as _NTFY  # noqa: E402


def _norm(s: str) -> str:
    nfc = unicodedata.normalize("NFC", s or "").lower()
    return re.sub(r"[\W_]+", " ", nfc, flags=re.UNICODE).strip()


def _slug_fold(s: str) -> str:
    nfkd = unicodedata.normalize("NFKD", s or "")
    stripped = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "_", stripped.lower()).strip("_")


def _rj(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _wj(path: str, obj) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.write("\n")


def _disable_workflows(slug: str, repo: str, token: str, repo_root: str = _REPO) -> list[str]:
    disabled = []
    if not token or not repo:
        return disabled
    hdrs = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    for suffix in ("daily", "backfill"):
        wf = f"{slug}-{suffix}.yml"
        if not os.path.exists(os.path.join(repo_root, ".github", "workflows", wf)):
            continue
        url = f"https://api.github.com/repos/{repo}/actions/workflows/{wf}/disable"
        try:
            r = requests.put(url, headers=hdrs, timeout=20)
            if r.status_code in (200, 204):
                disabled.append(wf)
            else:
                print(f"[retire] disable {wf}: HTTP {r.status_code} {(r.text or '')[:80]}", flush=True)
        except Exception as ex:
            print(f"[retire] disable {wf} err: {str(ex)[:80]}", flush=True)
    return disabled


def retire_podcast(
    slug: str,
    reason: str,
    *,
    refund_budget: bool = True,
    preserve_channels: bool = True,
    repo_root: str = _REPO,
    gh_token: str = "",
    gh_repo: str = "",
    send_ntfy: bool = True,
) -> dict:
    slug = (slug or "").strip().lower()
    reason = (reason or "用戶事後否決").strip()
    if not slug:
        raise ValueError("slug is required")

    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    now_ts = time.time()
    pol_p = os.path.join(repo_root, "policies", "policies.json")
    cand_p = os.path.join(repo_root, "state", "candidates.json")
    gs_p = os.path.join(repo_root, "state", "gate-state.json")
    sc1_p = os.path.join(repo_root, "podcast", f"{slug}_onboard.json")
    sc2_p = os.path.join(repo_root, "state", "ships", f"{slug}.json")

    title = slug
    genres: list[str] = []
    publisher = ""
    itunes_id = None

    # 1) Update policies.json#pipeline.pits
    pol = _rj(pol_p, {}) or {}
    pits = ((pol.get("pipeline") or {}).get("pits") or [])
    pit_updated = False
    for p in pits:
        if isinstance(p, dict) and (p.get("family") or "").lower() == slug:
            p["status"] = "paused"
            p["pause_note"] = f"{now_iso[:10]} 事後否決停更：{reason}（頻道與集數保留）"
            title = p.get("search") or p.get("prefix") or title
            pit_updated = True
    if pit_updated:
        _wj(pol_p, pol)

    # 2) Update sidecars + shows/{lang}/{slug}/config.json (防 fleet_upgrade / fleet_conductor / fleet_engine / shift_guard 復活)
    sidecar_updated = []
    show_cfgs = sorted(glob.glob(os.path.join(repo_root, "shows", "*", slug, "config.json")))
    for sp in (sc1_p, sc2_p, *show_cfgs):
        sc = _rj(sp)
        if isinstance(sc, dict):
            title = sc.get("name") or title
            sc["paused"] = True
            sc["retired_at"] = now_iso
            sc["retire_reason"] = reason
            _wj(sp, sc)
            sidecar_updated.append(sp)
    if not sidecar_updated:
        _wj(sc2_p, {
            "v": 2, "slug": slug, "name": title,
            "paused": True, "retired_at": now_iso, "retire_reason": reason,
        })
        sidecar_updated.append(sc2_p)

    # 2b) Fallback title resolution from gate-state approvals or pit-work-order (covers unlanded ghost shows)
    gs_pre = _rj(gs_p, {}) or {}
    if title == slug and isinstance(gs_pre, dict):
        for a in reversed(gs_pre.get("approvals") or []):
            if isinstance(a, dict) and (a.get("slug") or "").strip().lower() == slug and a.get("name"):
                title = str(a["name"]).strip()
                break
    wo_p_pre = os.path.join(repo_root, "state", "pit-work-order.json")
    if title == slug:
        wo_pre = _rj(wo_p_pre)
        if isinstance(wo_pre, dict) and (wo_pre.get("slug") or "").strip().lower() == slug:
            title = (wo_pre.get("name") or wo_pre.get("channel_name") or title).strip()

    # 3) Mark vetoed in state/candidates.json
    cand_db = _rj(cand_p)
    cand_matched = False
    if isinstance(cand_db, dict) and isinstance(cand_db.get("items"), dict):
        want_norm = _norm(title)
        for k, v in cand_db["items"].items():
            if not isinstance(v, dict):
                continue
            vname = v.get("name") or ""
            if _norm(vname) == want_norm or _norm(vname).replace(" ", "_") == slug or _slug_fold(vname) == slug:
                v["vetoed"] = True
                v["status"] = "vetoed"
                v["veto_reason"] = reason
                v["vetoed_at"] = now_iso
                itunes_id = int(k) if str(k).isdigit() else k
                genres = list(v.get("genres") or ([v.get("genre")] if v.get("genre") else []))
                publisher = v.get("artist") or v.get("publisher_class") or ""
                title = vname or title
                cand_matched = True
        if cand_matched:
            _wj(cand_p, cand_db)

    # 4) Record negative memory in state/gate-state.json#vetoes[] + optional budget refund
    gs = _rj(gs_p, {}) or {}
    vetoes = gs.setdefault("vetoes", [])
    veto_entry = {
        "slug": slug,
        "title": title,
        "itunes_id": itunes_id,
        "at": now_iso,
        "reason": reason,
        "genres": genres,
        "publisher": publisher,
        "preserve_channels": bool(preserve_channels),
    }
    vetoes.append(veto_entry)
    gs["vetoes"] = vetoes[-50:]

    refunded_count = 0
    if refund_budget:
        want_norm = _norm(title)
        for a in (gs.get("approvals") or []):
            if not isinstance(a, dict) or a.get("refunded"):
                continue
            if (now_ts - float(a.get("at") or 0)) > 30 * 86400:
                continue
            match_slug = (a.get("slug") or "").lower() == slug
            match_name = _norm(a.get("name") or "") == want_norm
            match_id = itunes_id is not None and str(a.get("itunes_id")) == str(itunes_id)
            if match_slug or match_name or match_id:
                a["refunded"] = True
                a["refunded_at"] = now_iso
                a["refund_reason"] = reason
                refunded_count += 1
    _wj(gs_p, gs)

    # 4b) Clear any matching unconsumed state/pit-work-order.json so gate.py is not deadlocked
    wo_p = os.path.join(repo_root, "state", "pit-work-order.json")
    wo_cleared = False
    wo = _rj(wo_p)
    if isinstance(wo, dict) and not wo.get("consumed"):
        wo_slug = (wo.get("slug") or "").strip().lower()
        wo_name = _norm(wo.get("name") or wo.get("channel_name") or "")
        if wo_slug == slug or (wo_name and wo_name == _norm(title)):
            wo["consumed"] = {"at": now_iso, "skip": "retired", "slug": slug, "reason": reason}
            _wj(wo_p, wo)
            wo_cleared = True

    # 4c) Clean matching series_anchor in state/channel_accounts.json and policies/policies.json
    want_norm = _norm(title)
    anchors_cleaned: list[str] = []

    def _clean_anchor_map(amap) -> list[str]:
        if not isinstance(amap, dict):
            return []
        removed = []
        for k in list(amap.keys()):
            if k.startswith("_"):
                continue
            kn = _norm(k)
            if (want_norm and kn == want_norm) or kn.replace(" ", "_") == slug or _slug_fold(k) == slug or k.strip().lower() == slug:
                amap.pop(k, None)
                removed.append(k)
        return removed

    ca_p = os.path.join(repo_root, "state", "channel_accounts.json")
    ca = _rj(ca_p)
    if isinstance(ca, dict):
        rem_ca = _clean_anchor_map(ca.get("series_anchor"))
        if rem_ca:
            ca["updated"] = int(now_ts)
            _wj(ca_p, ca)
            anchors_cleaned.extend(rem_ca)

    pol_cur = _rj(pol_p)
    if isinstance(pol_cur, dict) and isinstance(pol_cur.get("allocation"), dict):
        rem_pol = _clean_anchor_map(pol_cur["allocation"].get("series_anchor"))
        if rem_pol:
            _wj(pol_p, pol_cur)
            anchors_cleaned.extend(k for k in rem_pol if k not in anchors_cleaned)

    # 5) Disable GitHub Actions schedules for this show
    disabled_wfs = _disable_workflows(
        slug,
        gh_repo or os.environ.get("GITHUB_REPOSITORY", ""),
        gh_token or os.environ.get("GH_TOKEN", ""),
        repo_root=repo_root,
    )

    summary = {
        "slug": slug,
        "title": title,
        "reason": reason,
        "preserve_channels": bool(preserve_channels),
        "pit_updated": pit_updated,
        "sidecars_updated": len(sidecar_updated),
        "candidate_vetoed": cand_matched,
        "refunded_approvals": refunded_count,
        "work_order_cleared": wo_cleared,
        "series_anchor_cleaned": anchors_cleaned,
        "disabled_workflows": disabled_wfs,
        "at": now_iso,
    }
    print("[retire]", json.dumps(summary, ensure_ascii=False))

    if send_ntfy:
        _NTFY.send(
            f"已事後否決停更：{title}",
            f"slug={slug}｜原因：{reason}\n"
            f"已保留現有頻道與集數（preserve={preserve_channels}）、寫入負面記憶 vetoes、"
            f"停用排程 {disabled_wfs or '(本地/無需)'}、退還本月額度 {refunded_count} 筆。",
            prio=3,
            tags=["octagonal_sign", "podcast"],
        )
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description="Post-hoc veto and retire a podcast pit.")
    ap.add_argument("--slug", required=True)
    ap.add_argument("--reason", required=True)
    ap.add_argument("--refund_budget", default="true")
    ap.add_argument("--preserve_channels", default="true")
    ap.add_argument("--no-ntfy", action="store_true")
    args = ap.parse_args()
    retire_podcast(
        args.slug,
        args.reason,
        refund_budget=str(args.refund_budget).lower() != "false",
        preserve_channels=str(args.preserve_channels).lower() != "false",
        send_ntfy=not args.no_ntfy,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
