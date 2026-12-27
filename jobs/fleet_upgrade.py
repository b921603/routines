#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fleet_upgrade.py — P2/Stage #3 全艦重生：模板修復「修一次全艦生效」。

硬保護（Stage #3）：
  - 嚴格跳過 paused: true（sidecar 或 policies.pipeline.pits status=='paused'），絕不復活已停更／遭否決節目
  - 保留 sidecar 中的 assigned_acct、slot、desc、paused 欄位
  - routines 生成船同步啟用 jobs/show_sort.py 收尾排序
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
        except Exception:
            pass
    return (sha or "unknown")[:12]


def show_engine_for(slug: str, repo_root: str = REPO) -> str:
    for p in sorted(glob.glob(os.path.join(repo_root, "shows", "*", slug, "config.json"))):
        try:
            d = json.load(open(p, encoding="utf-8"))
            if isinstance(d, dict) and d.get("engine"):
                return str(d["engine"]).strip().lower()
        except Exception:
            pass
    return ""


def paused_families(repo_root: str = REPO) -> set[str]:
    p = os.path.join(repo_root, "policies", "policies.json")
    out = set()
    try:
        if os.path.exists(p):
            pol = json.load(open(p, encoding="utf-8"))
            for pit in ((pol.get("pipeline") or {}).get("pits") or []):
                if isinstance(pit, dict) and pit.get("status") == "paused" and pit.get("family"):
                    out.add(str(pit["family"]))
    except Exception:
        pass
    return out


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
    sc.update({"v": 2, "slug": T["slug"], "name": T["name"],
               "short": T["short"], "rss": T["rss"],
               "desc": T.get("desc") or sc.get("desc") or "",
               "assigned_acct": T.get("assigned_acct") or sc.get("assigned_acct") or "",
               "paused": bool(sc.get("paused", False)),
               "mode": "routines", "slot": T["slot"], "sha": T["sha"]})
    sc_txt = json.dumps(sc, ensure_ascii=False, indent=1) + "\n"
    return {
        "podcast/%s_update.py" % T["slug"]: eng,
        ".github/workflows/%s-daily.yml" % T["slug"]: daily,
        ".github/workflows/%s-backfill.yml" % T["slug"]: backfill,
        "podcast/ONBOARD-%s.md" % T["slug"]: onboard_md(T),
        "podcast/%s_onboard.json" % T["slug"]: sc_txt,
        "state/ships/%s.json" % T["slug"]: sc_txt,
    }


def main() -> int:
    apply = "--apply" in sys.argv[1:]
    sha = template_sha()
    sidecars = sorted(glob.glob(os.path.join(REPO, "podcast",
                                             "*_onboard.json")))
    if not sidecars:
        print("fleet_upgrade: 無生成船（0 sidecar）——no-op")
        return 0

    paused_pol = paused_families(REPO)
    changed_total, ship_reports = 0, []
    for sc_path in sidecars:
        try:
            with open(sc_path, encoding="utf-8") as f:
                sc = json.load(f)
        except Exception as ex:
            print("  ✗ %s: sidecar 讀取失敗 %s" % (sc_path, ex))
            return 1
        slug = sc.get("slug") or ""
        if not slug:
            print("  ✗ %s: 缺 slug" % sc_path)
            return 1
        # 防復活閘：paused 船隻（sidecar 或 policies.json）嚴禁重生／覆寫 workflow
        if sc.get("paused") or slug in paused_pol:
            ship_reports.append("%s: skipped (paused — anti-resurrection guard)" % slug)
            continue
        # Phase 2B 零複製閘：fleet_v2 節目由 podcast/fleet_engine.py 集中執行，嚴禁生成 legacy 程式碼／workflow
        eng_mode = show_engine_for(slug, REPO) or str(sc.get("engine") or "legacy").strip().lower()
        if eng_mode == "fleet_v2":
            ship_reports.append("%s: skipped (fleet_v2 — declarative zero-copy engine)" % slug)
            continue
        T = {"slug": slug, "slugu": slug.upper(),
             "name": sc.get("name") or slug, "short": sc.get("short") or slug,
             "short_l": (sc.get("short") or slug).lower(),
             "rss": sc.get("rss") or "", "desc": sc.get("desc") or "",
             "assigned_acct": sc.get("assigned_acct") or "",
             "mode": "routines", "sha": sha, "slot": int(sc.get("slot") or 1),
             "sidecar": sc}
        files = render(T)
        diffs = []
        for rel, new in files.items():
            p = os.path.join(REPO, rel)
            cur = read(p) if os.path.exists(p) else None
            if cur != new:
                diffs.append(rel)
        if not diffs:
            ship_reports.append("%s: up-to-date (sha=%s)" % (slug, sha))
            continue
        verify(T, files)
        if apply:
            for rel in diffs:
                dst = os.path.join(REPO, rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with open(dst, "w", encoding="utf-8") as f:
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
