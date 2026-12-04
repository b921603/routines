#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""auto_onboard.py — work order 消費者：gate 全權自動化鏈的最後一哩（2026-12-04 用戶改裁）

鏈路（全自動，人類握事後否決權）：
    sweep 海選 → gate（政策硬約束＋LLM 裁決，autonomy=full）
      → state/pit-work-order.json（gate._emit_work_order 發射）
      → 本腳本 dispatch onboard.yml（生成＋上線＋first_run 首跑）
      → ntfy 通知（「停更 <name>」＝否決通道）

冪等與自癒：
  · consumed 標記僅在 dispatch 204 後寫入（patrol keep 步驟會連同提交）
  · dispatch 失敗不留標記 → 次日 patrol 自動重試
  · slug 碰撞（節目已存在）→ consumed=collision＋ntfy，不重派
  · feed_url 缺/非法 → consumed=no_feed＋ntfy（避免日日重播告警）

用法：python3 jobs/auto_onboard.py [--dry-run] [--file <work order 路徑>]
env  ：GH_TOKEN（=GITHUB_TOKEN，patrol 需 actions:write）、NTFY_URL、GITHUB_REPOSITORY
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

_JOBS = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_JOBS)
sys.path.insert(0, _JOBS)
sys.path.insert(0, os.path.join(_REPO, "podcast"))

try:
    from onboard_podcast import SLUG_RE, RESERVED          # slug 規則單一來源
except Exception:                                          # noqa: BLE001
    SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{2,20}$")
    RESERVED = {"ob", "podcast", "triage", "jobs", "cron", "discover",
                "account", "fleet", "face", "patrol", "onboard", "keepalive",
                "daily", "backfill", "sync"}

try:
    from bulwark_update import ntfy, log                   # gate 同款通知
except Exception:                                          # noqa: BLE001
    def ntfy(title, body, prio=3):
        print("[ntfy p%d] %s: %s" % (prio, title, body))

    def log(msg):
        print(msg)


WO_DEFAULT = os.path.join(_REPO, "state", "pit-work-order.json")
ONBOARD_WF = "onboard.yml"


def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (name or "").lower())
    s = re.sub(r"_+", "_", s).strip("_")
    if not s:
        return ""
    if not s[0].isalpha():
        s = "show_" + s
    return s[:21].rstrip("_")


def mark_consumed(path: str, wo: dict, extra: dict) -> None:
    wo["consumed"] = dict({"at": time.strftime("%F %T")}, **extra)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(wo, f, ensure_ascii=False, indent=1)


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

    slug = slugify(name)
    if not SLUG_RE.match(slug) or slug in RESERVED or slug.startswith("ob"):
        # 極罕見：名稱轉不出合法 slug（保留字/開頭 ob/過短）
        mark_consumed(path, wo, {"skip": "bad_slug", "slug": slug, "name": name})
        ntfy("auto_onboard: slug 不合法",
             "「%s」→ %r 無法作為模組名——已標記跳過，需人工處理" % (name, slug), 4)
        return 0

    # 碰撞＝已存在（前次成功或手動開過）
    for rel in ("podcast/%s_update.py" % slug,
                ".github/workflows/%s-daily.yml" % slug):
        if os.path.exists(os.path.join(_REPO, rel)):
            mark_consumed(path, wo, {"skip": "collision", "slug": slug})
            ntfy("auto_onboard: 節目已存在",
                 "「%s」（%s）基建已在庫——標記跳過，不重派" % (name, slug), 3)
            return 0

    payload = {"ref": "main",
               "inputs": {"slug": slug, "show_name": name, "rss": rss,
                          "short_name": "", "mode": "routines",
                          "first_run": True}}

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
        mark_consumed(path, wo, {"slug": slug, "first_run": True,
                                 "dispatch": st})
        ntfy("🤖 全權自動上艦：%s" % name,
             "slug=%s｜onboard dispatched（生成→上線→first_run 首跑）\n"
             "gate work order 已消費。事後否決通道：對話說「停更 %s」即撤。"
             % (slug, name), 3)
        log("auto_onboard: dispatched %s (204) slug=%s" % (name, slug))
        return 0

    # 失敗：不留標記 → 次日 patrol 重試；先告警
    ntfy("auto_onboard: dispatch 失敗（將重試）",
         "「%s」→ onboard.yml HTTP %s：%s" % (name, st, body[:150]), 4)
    log("auto_onboard: dispatch failed st=%s body=%s" % (st, body[:200]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
