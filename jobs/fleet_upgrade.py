#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fleet_upgrade.py — P2 全艦重生：模板修復「修一次全艦生效」（2026-12-04 用戶裁 P2）

原理：生成＝確定性變換（ob 模板＋token 表）＋四重驗證＋金絲雀守門——
所以升級不必等 engine_kit 主迴圈，直接**以當前模板重生所有生成船**：
  讀 sidecar `podcast/{slug}_onboard.json`（配置真相源：name/rss/slot）
  → 重跑 transform（sha 更新、slot 保留＝cron 不漂）→ verify → diff
  → --apply 寫入（CI fleet-upgrade.yml：金絲雀綠燈後才 commit/push）

範圍：routines 船（sidecar 存在者）。ob/bulwark 無 sidecar＝非生成船，自動排除。
standalone 樹（_onboard/）v1 不管（部署在他倉，另行升級）。

用法：python3 jobs/fleet_upgrade.py [--apply]   （預設 dry-run 只報表）
"""

from __future__ import annotations

import glob
import json
import os
import subprocess
import sys

_JOBS = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_JOBS)
sys.path.insert(0, _JOBS)

from onboard_podcast import (  # noqa: E402
    REPO, onboard_md, read, transform_engine, transform_yml, verify)


def template_sha() -> str:
    sha = (os.environ.get("GITHUB_SHA") or "").strip()
    if not sha:
        try:
            r = subprocess.run(["git", "rev-parse", "--short=12", "HEAD"],
                               cwd=REPO, capture_output=True, text=True,
                               timeout=10)
            if r.returncode == 0:
                sha = r.stdout.strip()
        except Exception:                                    # noqa: BLE001
            pass
    return (sha or "unknown")[:12]


def render(T: dict) -> dict:
    """以當前模板渲染該船全部生成檔（routines 形制）。"""
    eng = transform_engine(read(os.path.join(REPO, "podcast",
                                             "ob_update.py")), T)
    daily = transform_yml(read(os.path.join(REPO, ".github", "workflows",
                                            "ob-daily.yml")),
                          T, "daily", standalone=False)
    backfill = transform_yml(read(os.path.join(REPO, ".github", "workflows",
                                               "ob-backfill.yml")),
                             T, "backfill", standalone=False)
    sc = dict(T.get("sidecar") or {})
    sc.update({"v": 1, "slug": T["slug"], "name": T["name"],
               "short": T["short"], "rss": T["rss"],
               "desc": T.get("desc") or sc.get("desc") or "",
               "mode": "routines", "slot": T["slot"], "sha": T["sha"]})
    return {
        "podcast/%s_update.py" % T["slug"]: eng,
        ".github/workflows/%s-daily.yml" % T["slug"]: daily,
        ".github/workflows/%s-backfill.yml" % T["slug"]: backfill,
        "podcast/ONBOARD-%s.md" % T["slug"]: onboard_md(T),
        "podcast/%s_onboard.json" % T["slug"]:
            json.dumps(sc, ensure_ascii=False, indent=1) + "\n",
    }


def main() -> int:
    apply = "--apply" in sys.argv[1:]
    sha = template_sha()
    sidecars = sorted(glob.glob(os.path.join(REPO, "podcast",
                                             "*_onboard.json")))
    if not sidecars:
        print("fleet_upgrade: 無生成船（0 sidecar）——no-op")
        return 0

    changed_total, ship_reports = 0, []
    for sc_path in sidecars:
        try:
            sc = json.load(open(sc_path, encoding="utf-8"))
        except Exception as ex:                              # noqa: BLE001
            print("  ✗ %s: sidecar 讀取失敗 %s" % (sc_path, ex))
            return 1
        slug = sc.get("slug") or ""
        if not slug:
            print("  ✗ %s: 缺 slug" % sc_path)
            return 1
        T = {"slug": slug, "slugu": slug.upper(),
             "name": sc.get("name") or slug, "short": sc.get("short") or slug,
             "short_l": (sc.get("short") or slug).lower(),
             "rss": sc.get("rss") or "", "desc": sc.get("desc") or "",
             "mode": "routines", "sha": sha, "slot": int(sc.get("slot") or 1),
             "sidecar": sc}
        files = render(T)
        # 與磁碟現況 diff
        diffs = []
        for rel, new in files.items():
            p = os.path.join(REPO, rel)
            cur = read(p) if os.path.exists(p) else None
            if cur != new:
                diffs.append(rel)
        if not diffs:
            ship_reports.append("%s: up-to-date (sha=%s)" % (slug, sha))
            continue
        # 有變更 → 先過四重驗證（殘留/pyflakes/yaml/import）
        verify(T, files)
        if apply:
            for rel in diffs:
                with open(os.path.join(REPO, rel), "w",
                          encoding="utf-8") as f:
                    f.write(files[rel])
        changed_total += len(diffs)
        ship_reports.append("%s: %d files %s (sha %s→%s)"
                            % (slug, len(diffs),
                               "updated" if apply else "would-update",
                               (sc.get("sha") or "?")[:12], sha))

    for line in ship_reports:
        print("  " + line)
    print("fleet_upgrade: %d ship(s), %d file(s) %s"
          % (len(sidecars), changed_total,
             "updated" if apply else "pending（--apply 寫入）"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
