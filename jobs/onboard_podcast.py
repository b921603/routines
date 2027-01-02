#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""onboard_podcast.py — 新節目一鍵上艦 scaffolder（比照 ob 形制，2026-10-27 用戶裁定 build）

用法（onboard.yml 呼叫，或本地直跑）:
    python3 jobs/onboard_podcast.py --slug the_rest_is_history \
        --show_name "The Rest Is History" --rss "https://feeds..../rss.xml" \
        [--short_name "TRIH"] [--mode routines|standalone]

routines（預設，寫入本 repo）:
    podcast/{slug}_update.py               引擎（ob_update.py token 替換）
    .github/workflows/{slug}-daily.yml     每日新集
    .github/workflows/{slug}-backfill.yml  敢死隊補檔
    policies/policies.json                 podcast.owners 增補
    podcast/ONBOARD-{slug}.md              上線手冊（secrets/首跑/停更）
standalone（寫入 _onboard/{slug}/ 整棵樹）:
    上述引擎+兩 yml + {slug}-keepalive.yml + eudic_slots.py + account_alloc.py + README.md
    （triage/preflight/sort 步驟省略——依賴 routines 的 jobs/，獨立倉另辦）

生成後強制驗證：殘留 token 掃描 + pyflakes + yaml 解析 + import smoke。
設計要點見 docs/ 或會話記錄：token 表（OB_→{SLUG}_、On Being→新名、檔名前綴、
group 三層查找的層2 標死＋層3 改全名匹配＋排除表加 ob gid 03e9492a）。
"""

from __future__ import annotations

import argparse
import html as _html
import json
import os
import re
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{2,20}$")
RESERVED = {"ob", "podcast", "triage", "jobs", "cron", "discover", "account",
            "fleet", "face", "patrol", "onboard", "keepalive", "daily",
            "backfill", "sync"}

# 生成物中絕不可殘留的源 token（.py/.yml 掃描；.md 手冊不掃）
FORBIDDEN = [
    "ob_update", "On Being", "Krista Tippett", "done_ob", "ob_parts", "ob_audio",
    "ob_channels", "ob_binds", "ob_group", "ob-pit", "ob_channel",
    "ob_dirty", "ob_run_status", "ob_repair", "ob_ffmpeg",
    "OB_", "OBCHS", "ob_sort", "ob-bot",
    'claim("ob"', 'release("ob"', 'family": "ob"', "preflight (",
]

# 與 patrol.py BANNED 同步（大小寫不敏感，更嚴格）：確保生成簡介永不踩巡檢禁語
BANNED_DESC_RE = re.compile(
    r"(RSS|同步|AI ?字幕|AI ?逐字稿|逐字稿|搬运|搬運|"
    r"uploadprivatemedia|needAISubtitle|官方同步)",
    re.I,
)
_NO_FETCH_HOSTS = ("example.com", "example.invalid", "localhost", "127.0.0.1")


def _strip_forbidden(text: str) -> str:
    """移除任何會觸發 scaffolder 殘留掃描（FORBIDDEN / bare ob|OB）的字串。"""
    s = text or ""
    for tok in FORBIDDEN:
        if tok in s:
            s = s.replace(tok, " ")
    s = re.sub(r"\b(?:ob|OB)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def sanitize_desc(raw: str, show_name: str, max_len: int = 280) -> str:
    """清理節目簡介：去 CDATA/HTML（含逸出標籤）/URL/patrol 禁語/模板殘留詞，過短則退回乾淨聽眾向簡介。"""
    s = raw or ""
    s = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", s, flags=re.S)
    # 標準 RSS 2.0 常以 HTML entity 逸出標籤（&lt;p&gt;...&lt;/p&gt;），甚至雙重逸出——先反逸出再去標籤
    for _ in range(2):
        unesc = _html.unescape(s)
        if unesc == s:
            break
        s = unesc
    s = re.sub(r"<[^>]+>", " ", s)
    s = _html.unescape(s)
    s = re.sub(r"https?://\S+", "", s)
    s = BANNED_DESC_RE.sub("", s)
    s = _strip_forbidden(s)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"\s+([,.!?;:])", r"\1", s).strip(" \t\r\n-|•·")
    if len(s) > max_len:
        cut = s[:max_len].rsplit(" ", 1)[0].strip()
        s = (cut if len(cut) >= max_len // 2 else s[:max_len].strip()).rstrip(",;:") + "…"
    has_forbidden = any(tok in s for tok in FORBIDDEN) or bool(re.search(r"\b(?:ob|OB)\b", s))
    if len(s) < 12 or BANNED_DESC_RE.search(s) or has_forbidden:
        clean_name = _strip_forbidden(BANNED_DESC_RE.sub("", show_name or "")) or "Podcast"
        return f"{clean_name}：英語原聲 Podcast 精選節目，適合精聽與跟讀。"
    return s


def _has_text_content(fragment: str) -> bool:
    """判斷 RSS XML 片段去除 CDATA/HTML 標籤與空白後是否仍有實質文字。"""
    s = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", fragment or "", flags=re.S)
    s = _html.unescape(s)
    s = re.sub(r"<[^>]+>", " ", s)
    return bool(s.strip())


def fetch_rss_desc(rss_url: str, timeout: int = 8) -> str:
    """盡力抓取 RSS <channel> 的 <description>/<itunes:summary>/<subtitle>（最多讀 64KB，失敗靜默回空）。"""
    if not rss_url or any(h in rss_url for h in _NO_FETCH_HOSTS):
        return ""
    try:
        import requests
        r = requests.get(rss_url, headers={"User-Agent": "Mozilla/5.0"},
                         timeout=timeout, stream=True)
        try:
            if r.status_code != 200:
                return ""
            chunks, total = [], 0
            for chunk in r.iter_content(chunk_size=16384):
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total >= 65536 or b"<item" in chunk.lower():
                    break
        finally:
            close_fn = getattr(r, "close", None)
            if callable(close_fn):
                close_fn()
        text = b"".join(chunks).decode("utf-8", errors="ignore")
        head = re.split(r"<(?:item|entry)\b", text, maxsplit=1, flags=re.I)[0]
        for pat in (r"<description[^>]*>(.*?)</description>",
                    r"<itunes:summary[^>]*>(.*?)</itunes:summary>",
                    r"<subtitle[^>]*>(.*?)</subtitle>"):
            m = re.search(pat, head, re.S | re.I)
            if m and _has_text_content(m.group(1)):
                return m.group(1)
    except Exception:  # noqa: BLE001
        return ""
    return ""


def resolve_show_desc(name: str, rss_url: str, explicit: str = "") -> str:
    """依序從明示參數 → RSS <channel> → 通用聽眾向簡介產生乾淨且過 patrol 審的 CH_DESC。"""
    raw = (explicit or "").strip() or fetch_rss_desc(rss_url)
    return sanitize_desc(raw, name)


def die(msg: str) -> None:
    print("onboard: FAIL — %s" % msg, file=sys.stderr)
    sys.exit(1)


def log(msg: str) -> None:
    print("onboard: %s" % msg)


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def write(path: str, content: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


def sub(src: str, old: str, new: str, required: bool = True) -> str:
    n = src.count(old)
    if n == 0:
        if required:
            die("token 未命中: %r" % old)
        return src
    return src.replace(old, new)


def dedupe(seq):
    out = []
    for x in seq:
        if x and x not in out:
            out.append(x)
    return out


def sweep_bare_ob(src: str, repl: str, required: bool = True) -> str:
    """bare `ob`（word-boundary）→新 slug：涵蓋 claim/release/commit msg/註解。"""
    n = len(re.findall(r"\bob\b", src))
    if n == 0:
        if required:
            die("bare 'ob' 掃描為 0——來源結構與預期不符")
        return src
    return re.sub(r"\bob\b", repl, src)


def clean_short_name(raw_short: str, show_name: str) -> str:
    """產出乾淨無副標、無禁語之頻道前綴／群組候選短名。"""
    s = (raw_short or "").strip()
    if not s:
        s = re.split(r"\s*(?:[:：|—–]| - )\s*", (show_name or "").strip())[0].strip()
    s = BANNED_DESC_RE.sub("", s)
    s = _strip_forbidden(s)
    s = re.sub(r"\s+", " ", s).strip(" -|•·:")
    return (s or _strip_forbidden(show_name) or "Podcast")[:48]


# ── 引擎轉換 ──────────────────────────────────────────────────────────────
def transform_engine(src: str, T: dict) -> str:
    # 1) CH_NAME_CANDS 整行重生成（依乾淨短名建立，避免冗長副標帶進敏感詞或禁語）
    short_clean = clean_short_name(T.get("short") or "", T["name"])
    cands = dedupe([short_clean, T["name"] if ":" not in T["name"] else short_clean,
                    short_clean + " Podcast", short_clean + " Show",
                    short_clean + " Audio"])
    line = "CH_NAME_CANDS = [" + ", ".join(
        json.dumps(x, ensure_ascii=False) for x in cands) + "]"
    src, n = re.subn(r"CH_NAME_CANDS = \[[^\]]*\]", line, src, count=1)
    if n != 1:
        die("CH_NAME_CANDS 行未命中")

    # 2) 節目名稱（長→短）
    src = sub(src, "On Being with Krista Tippett", T["name"])
    src = sub(src, "On Being", T["short"])

    # 3) group 查找加固：ob_update.py 已刪除危險的 _find_ob_group() 消去法改用 _find_managed_group()；
    #    對舊模板保留防呆降級（required=False），確保任何生成物均無 len(unk)==1 消去法。
    src = sub(
        src,
        '    if len(unk) == 1:\n'
        '        log(f"  group by-elimination: {unk[0].get(\'Name\')!r}")\n'
        '        return unk[0]\n',
        '    if False:  # scaffolder: elimination 層多新節目後會誤綁他組——錨定+層1+層3 已足\n'
        '        return unk[0]\n',
        required=False,
    )
    src = sub(src, '"87c5aed8"))', '"87c5aed8", "03e9492a"))', required=False)
    src = sub(src, '"being"', 'OB_GROUP.lower()', required=False)

    # 4) 專屬 token（長前綴在前）
    pairs = [
        ("ob_update", "%s_update" % T["slug"]),
        ("done_ob", "done_%s" % T["slug"]),
        ("ob_parts", "%s_parts" % T["slug"]),
        ("ob_audio", "%s_audio" % T["slug"]),
        ("ob_channels", "%s_channels" % T["slug"]),
        ("ob_channel", "%s_channel" % T["slug"]),
        ("ob_binds", "%s_binds" % T["slug"]),
        ("ob_group", "%s_group" % T["slug"]),
        ("ob_dirty", "%s_dirty" % T["slug"]),
        ("ob_run_status", "%s_run_status" % T["slug"]),
        ("ob_repair", "%s_repair" % T["slug"]),
        ("ob_ffmpeg", "%s_ffmpeg" % T["slug"]),
        ("ob-pit", "%s-pit" % T["slug"]),
        ("ob-bot", "%s-bot" % T["slug"]),
        ("OBCHS", "%s_CHS" % T["slugu"]),
        ('family": "ob"', 'family": "%s"' % T["slug"]),
    ]
    for old, new in pairs:
        src = sub(src, old, new)

    # 5) env 前綴 OB_ → {SLUG}_（OB_GROUP/OB_CID/OB_BACKFILL... 全系）
    src = sub(src, "OB_", T["slugu"] + "_")

    # 6) bare ob / OB 收尾（claim/release/commit 訊息/中文註解「OB 組」）
    src = sweep_bare_ob(src, T["slug"])
    src = re.sub(r"\bOB\b", T["slugu"], src)
    src = sub(src, "名含 being", "名含本節目全名", required=False)

    # 7) CH_DESC 與 FEED 最後替換（防 sweep 破壞新簡介/URL）＋模板溯源常數（P0 溯源層）
    desc = sanitize_desc(T.get("desc") or "", T["name"])
    desc_line = "CH_DESC = " + json.dumps(desc, ensure_ascii=False)
    src, n_desc = re.subn(
        r'^CH_DESC = (?:\((?:\s*"(?:\\.|[^"\\])*"\s*)+\)|"(?:\\.|[^"\\])*")',
        lambda _: desc_line,
        src,
        count=1,
        flags=re.M,
    )
    if n_desc != 1:
        die("CH_DESC 行未命中")

    prov = 'GENERATED_FROM = "engine-template@%s"' % T.get("sha", "unknown")
    src, n = re.subn(r'FEED = "[^"]+"',
                     lambda _: prov + "\nFEED = " + json.dumps(T["rss"]),
                     src, count=1)
    if n != 1:
        die("FEED 行未命中")
    return src


# ── yml 轉換 ──────────────────────────────────────────────────────────────
def cut_step(src: str, name_prefix: str, required: bool = True):
    """刪除 `      - name: {prefix}...` 整步（到下一個 - name: 前）。"""
    key = "      - name: " + name_prefix
    i = src.find(key)
    if i < 0:
        if required:
            die("step 未命中: %r" % name_prefix)
        return src, False
    j = src.find("\n      - name: ", i + 1)
    if j < 0:
        # 最後一步 → 刪到結尾（src[:i] 已含前一行的換行）
        return src[:i], True
    return src[:i] + src[j + 1:], True


def transform_yml(src: str, T: dict, kind: str, standalone: bool) -> str:
    # 刪 ob 專屬步驟：preflight（ob 傷疤夾具）；standalone 另刪 sort 與 triage（依賴 routines jobs/）
    if standalone:
        src, _ = cut_step(src, "sort channel by episode date", required=False)
    elif kind == "backfill":
        # routines 生成船啟用全艦泛化排序器 jobs/show_sort.py --slug {slug}
        src = sub(src, "python jobs/ob_sort.py",
                  "python jobs/show_sort.py --slug %s" % T["slug"], required=False)
        src = sub(src, "python3 jobs/ob_sort.py",
                  "python3 jobs/show_sort.py --slug %s" % T["slug"], required=False)
        src = sub(src, "OB_SORT_QUIET", "SHOW_SORT_QUIET", required=False)
    src, _ = cut_step(src, "preflight (", required=True)
    if standalone:
        src, _ = cut_step(src, "triage+notify on failure", required=True)
    elif kind == "backfill":
        # routines 生成船接力一律派發 fleet-conductor.yml（絕不繞過 conductor 分帳準入與擁塞告警）
        src = sub(src, 'CHAIN_WORKFLOW: "ob-backfill.yml"',
                  'CHAIN_WORKFLOW: "fleet-conductor.yml"', required=False)

    src = sub(src, "ob-%s" % kind, "%s-%s" % (T["slug"], kind))
    src = sub(src, "ob-pit", "%s-pit" % T["slug"], required=False)
    src = sub(src, "ob_run_status", "%s_run_status" % T["slug"], required=False)
    src = sub(src, "ob_update", "%s_update" % T["slug"])
    if kind == "daily":
        src = sub(src, "ob daily trail", "%s daily trail" % T["slug"])
    else:
        src = sub(src, "ob trail", "%s trail" % T["slug"])
    src = sub(src, "ob-bot", "%s-bot" % T["slug"])
    src = sub(src, "OB_", T["slugu"] + "_")
    src = sub(src, "On Being", T["name"], required=False)  # cron 註解等
    src = sweep_bare_ob(src, T["slug"], required=False)
    src = re.sub(r"\bOB\b", T["slugu"], src)

    # P0-3 排程錯峰：新船按 slot 偏移，避開 ob（14:45Z）與他船同時起跑
    # daily：slot=1 → 15:05Z，+7分/船（公式不可達 16:40，ting-ops/cron 主窗安全）
    # P1：backfill 改 fleet-conductor 派發制——剝 schedule（保 workflow_dispatch）
    k = int(T.get("slot") or 1)
    if kind == "daily":
        total = 5 + 7 * (k - 1)
        hour, minute = (15 + total // 60) % 24, total % 60
        src, n = re.subn(r'- cron: "\d+ \d+ \* \* \*"',
                         '- cron: "%d %d * * *"' % (minute, hour),
                         src, count=1)
        if n != 1:
            die("daily cron 行未命中（模板漂移？）")
        src = sub(src, "# 22:45 台北",
                  "# %02d:%02d 台北" % ((hour + 8) % 24, minute),
                  required=False)
    else:
        # 剝 `  schedule:` + 其下 4 空格縮排行（含註解），留 workflow_dispatch（冪等：模板已無 schedule 時放行）
        if re.search(r"^  schedule:\n", src, re.M):
            src, n = re.subn(r"  schedule:\n(?:    .*\n)+", "", src, count=1)
            if n != 1:
                die("backfill schedule 塊未命中（模板漂移？）")
        elif "workflow_dispatch:" not in src:
            die("backfill 缺少 workflow_dispatch（模板漂移？）")

    # P0-2 溯源標頭（避免 bare ob token——掃描器會擋）
    src = ("# engine-template@%s · generated by onboard scaffolder\n"
           % T.get("sha", "unknown")) + src
    return src


KEEPALIVE_YML = """\
name: {slug}-keepalive
# GA keepalive：6h 心跳 commit（>60 天無活動 GA 停用排程；獨立倉無 trail 活動時必備）

on:
  schedule:
    - cron: "41 */6 * * *"
  workflow_dispatch:

permissions:
  contents: write

concurrency:
  group: {slug}-keepalive
  cancel-in-progress: false

jobs:
  ka:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@v6
      - name: heartbeat commit
        run: |
          set -euo pipefail
          git config user.name "{slug}-bot"
          git config user.email "b921603@users.noreply.github.com"
          date -u +'%Y-%m-%dT%H:%M:%SZ heartbeat {slug}' > .heartbeat
          git add .heartbeat
          if git diff --cached --quiet; then
            echo "no change"
            exit 0
          fi
          git commit -m "keepalive: {slug} GA heartbeat"
          for i in 1 2 3; do
            git push origin HEAD && exit 0
            git pull --rebase --autostash origin main || {{ git rebase --abort 2>/dev/null || true; echo "conflict — abort"; exit 1; }}
          done
          echo "push failed after retries"; exit 1
"""


# ── 手冊 / README ─────────────────────────────────────────────────────────
def onboard_md(T: dict) -> str:
    return """\
# {name}（`{slug}`）上線手冊

> scaffolder 生成；形制比照既有模板（daily + backfill + show_sort 收尾排序）。
> 模板溯源：`engine-template@{sha}`（生成器改動請跑 `jobs/scaffolder_selftest.py` 金絲雀）。
> 預配帳號：`{acct}`

## Secrets（repo Actions secrets）

| key | 必要性 | 說明 |
|---|---|---|
| `PODCAST_COOKIE` / `SVC_USER` / `SVC_PASS` | 共享（已有） | 目標平台主帳 API 憑證 |
| `FLEET6591_SVC_USER` / `FLEET6591_SVC_PASS` | 共享（已有） | 艦隊副帳 API 憑證 |
| `NTFY_URL` | 共享（已有） | 失敗/同步通知 |
| `{U}_CID` | **可選** | 頻道 CID。不設＝引擎首跑自動建頻道並寫 `trail/{slug}_channel.json` |

## 首跑

1. Actions → `{slug}-backfill` → Run workflow（或 onboard 勾選 first_run 自動觸發）
2. 驗收三件：run `success` + ntfy `sync` 訊 + `trail/` commit（`{slug} progress:`）
3. 排程：daily 每日錯峰（15:05Z 起 +7分/船）；**backfill 無排程**——由 `fleet-conductor` 分帳準入派發，收尾自動呼叫 `jobs/show_sort.py --slug {slug}` 維持日期降冪集序。

## 停更／事後否決

於 GitHub Actions 執行 `retire.yml`（輸入 `slug={slug}` 與否決理由）：保留既有已上傳頻道與集數、停用自動化排程、預設退還當月開坑額度，並將偏好寫入負面記憶。
""".format(name=T["name"], slug=T["slug"], U=T["slugu"],
          sha=T.get("sha", "unknown"), acct=T.get("assigned_acct") or "auto")


def standalone_readme(T: dict) -> str:
    return """\
# {name}（`{slug}`）— 獨立同步引擎部署樹

由中樞 `onboard.yml`（mode=standalone）生成。

**Plan A（PAT 全自動部署，建議維持 Private 與低調零公開標籤）**
1. `gh repo create <owner>/{slug} --private --source=_onboard/{slug} --push`
2. 設 secrets：`PODCAST_COOKIE` `SVC_USER` `SVC_PASS` `NTFY_URL` ＋ 可選 `{slugu}_CID`
3. Actions 啟用：開 `{slug}-backfill` 首跑、`{slug}-daily` 隨排程、`{slug}-keepalive` 心跳

**Plan B（zip 手動）**：打包本目錄 → 新倉上傳 → 同上設 secrets。

注意：獨立倉內含 `media_core.py`、`eudic_slots.py`、`slot_controller.py`、`account_alloc.py` 與 `lib/ntfy.py`。
""".format(name=T["name"], slug=T["slug"], slugu=T["slugu"])


# ── policies 增補（字串手術，保原縮排）──────────────────────────────────
def policies_add(T: dict) -> str:
    path = os.path.join(REPO, "policies", "policies.json")
    txt = read(path)
    data = json.loads(txt)
    owners = (data.get("podcast") or {}).get("owners") or {}
    if T["name"] in owners:
        die("policies podcast.owners 已有同名 %r" % T["name"])
    is_v2 = (T.get("engine") or "fleet_v2") == "fleet_v2"
    writer = "podcast/fleet_engine.py" if is_v2 else ("podcast/%s_update.py" % T["slug"])
    if not is_v2 and any((v or {}).get("writer") == writer for v in owners.values()):
        die("policies 已有同 writer: %s" % writer)

    pi = txt.find('"podcast"')
    if pi < 0:
        die("policies 無 podcast 節")
    oi = txt.find('"owners": {', pi)
    if oi < 0:
        die("policies 無 podcast.owners 節")
    ins = oi + len('"owners": {')
    # owners 是否空塊？
    j = ins
    while j < len(txt) and txt[j] in " \n\r\t":
        j += 1
    trailing = "" if txt[j:j + 1] == "}" else ","
    entry = ('\n   %s: {\n    "repo": "routines",\n    "writer": %s,\n'
             '    "patrol": "read-only"\n   }%s'
             % (json.dumps(T["name"], ensure_ascii=False),
                json.dumps(writer), trailing))
    new_txt = txt[:ins] + entry + txt[ins:]
    # 同步註冊到 pipeline.pits（讓 gate.py 與 patrol.py 立即納管 WIP 與補庫債）
    pits = (data.get("pipeline") or {}).get("pits") or []
    if not any((p or {}).get("family") == T["slug"] for p in pits):
        pli = new_txt.find('"pipeline"')
        pti = new_txt.find('"pits": [', pli) if pli >= 0 else -1
        if pti >= 0:
            pins = pti + len('"pits": [')
            k = pins
            while k < len(new_txt) and new_txt[k] in " \n\r\t":
                k += 1
            ptrail = "" if new_txt[k:k + 1] == "]" else ","
            pit_entry = (
                '\n   {\n'
                '    "family": %s,\n'
                '    "lang": %s,\n'
                '    "prefix": %s,\n'
                '    "mode": "backlog",\n'
                '    "search": %s,\n'
                '    "status_report": "pit-status/1"\n'
                '   }%s'
                % (json.dumps(T["slug"], ensure_ascii=False),
                   json.dumps((T.get("lang") or "en").strip().lower(), ensure_ascii=False),
                   json.dumps(T["short"], ensure_ascii=False),
                   json.dumps(T["name"], ensure_ascii=False),
                   ptrail)
            )
            new_txt = new_txt[:pins] + pit_entry + new_txt[pins:]
    # 同步寫入 allocation.series_anchor（Day-0 鎖定預配帳號，杜絕首跑漂移）
    acct = (T.get("assigned_acct") or "").strip()
    if acct:
        cur_data = json.loads(new_txt)
        anchors = ((cur_data.get("allocation") or {}).get("series_anchor") or {})
        if T["name"] not in anchors:
            ai = new_txt.find('"allocation"')
            sai = new_txt.find('"series_anchor": {', ai) if ai >= 0 else -1
            if sai >= 0:
                sins = sai + len('"series_anchor": {')
                m = sins
                while m < len(new_txt) and new_txt[m] in " \n\r\t":
                    m += 1
                strail = "" if new_txt[m:m + 1] == "}" else ","
                anc_entry = "\n   %s: %s%s" % (
                    json.dumps(T["name"], ensure_ascii=False),
                    json.dumps(acct, ensure_ascii=False),
                    strail,
                )
                new_txt = new_txt[:sins] + anc_entry + new_txt[sins:]
    json.loads(new_txt)  # 手術後必須仍是合法 JSON
    write(path, new_txt)
    return "policies/policies.json (+1 owner & pit: %s%s)" % (
        T["name"], f", anchor={acct}" if acct else ""
    )


# ── 驗證 ──────────────────────────────────────────────────────────────────
def verify(T: dict, files: dict) -> None:
    problems = []
    shared_verbatim = {"eudic_slots.py", "media_core.py", "slot_controller.py", "account_alloc.py", "ntfy.py"}
    for rel, content in files.items():
        if not rel.endswith((".py", ".yml")):
            continue
        if os.path.basename(rel) in shared_verbatim:
            continue  # 共用函式庫原樣複製進 standalone，不適用 ob 模板殘留掃描
        for tok in FORBIDDEN:
            if tok in content:
                problems.append("%s: 殘留 %r" % (rel, tok))
        if re.search(r"\bob\b", content):
            m = re.findall(r".{0,30}\bob\b.{0,30}", content)
            problems.append("%s: 殘留 bare 'ob' → %s" % (rel, m[:3]))
        if re.search(r"\bOB\b", content):
            problems.append("%s: 殘留 bare 'OB'" % rel)
    if problems:
        die("殘留掃描未過：\n  " + "\n  ".join(problems))

    # pyflakes + import smoke：一律對記憶體中最新渲染的 files 內容做沙箱驗證
    # （修正 fleet_upgrade.py dry-run / pre-write 時誤驗舊檔之漏洞）
    # Validate any generated shows/*/*/config.json
    for rel, content in files.items():
        if rel.endswith("/config.json"):
            try:
                cfg = json.loads(content)
                for req_k in ("slug", "name", "rss", "lang", "engine"):
                    if not cfg.get(req_k):
                        die("show config 缺必要欄位 %s: %s" % (req_k, rel))
            except Exception as e:  # noqa: BLE001
                die("show config JSON 失敗 %s: %s" % (rel, e))

    has_py_or_yml = any(r.endswith((".py", ".yml")) for r in files)
    if not has_py_or_yml:
        log("verify: fleet_v2 config-only 驗證全綠（0 程式碼複製、0 workflow 新增）")
        return

    with tempfile.TemporaryDirectory() as td:
        for rel, content in files.items():
            if rel.endswith(".py"):
                dst_tmp = os.path.join(td, rel)
                os.makedirs(os.path.dirname(dst_tmp), exist_ok=True)
                with open(dst_tmp, "w", encoding="utf-8") as f:
                    f.write(content)

        for rel, content in files.items():
            if not rel.endswith("_update.py"):
                continue
            p = os.path.join(td, rel)
            r = subprocess.run([sys.executable, "-m", "pyflakes", p],
                               capture_output=True, text=True)
            out = (r.stdout or "") + (r.stderr or "")
            if "No module named pyflakes" in out:
                # 驗證降級＝放行——拒絕在無 lint狀態下生成（金絲雀抓到的洞，2026-12-04）
                die("pyflakes 未安裝——驗證不可降級（pip install pyflakes）")
            if "undefined name" in out:
                die("pyflakes undefined name（%s）:\n%s" % (rel, out))
            if out.strip():
                log("pyflakes 警告（%s）: %s" % (rel, out.strip()[:200]))

        # yaml 解析
        try:
            import yaml
        except ImportError:
            die("PyYAML 未安裝（pip install pyyaml）")
        for rel, content in files.items():
            if rel.endswith(".yml"):
                try:
                    yaml.safe_load(content)
                except Exception as e:  # noqa: BLE001
                    die("yaml 解析失敗 %s: %s" % (rel, e))

        # import smoke（模組級可導入＋入口存在；掃掉 OB_* env）——routines/standalone 皆適用
        eng_rels = [r for r in files if r.endswith("_update.py")]
        if eng_rels:
            eng_rel = eng_rels[0]
            env = {k: v for k, v in os.environ.items() if not k.startswith("OB_")}
            py_dirs = [os.path.join(td, os.path.dirname(eng_rel))]
            if T.get("mode") != "standalone":
                py_dirs.extend([os.path.join(REPO, "podcast"), os.path.join(REPO, "lib")])
            env["PYTHONPATH"] = os.pathsep.join(py_dirs)
            code = ("import %s_update as m; "
                    "assert callable(m.main) and callable(m.emit_pit); "
                    "print('import OK')" % T["slug"])
            r = subprocess.run([sys.executable, "-c", code], cwd=td, env=env,
                               capture_output=True, text=True)
            if r.returncode != 0:
                die("import smoke 失敗:\n%s%s" % (r.stdout, r.stderr))
            log("import smoke: %s" % r.stdout.strip())

    log("verify: 殘留掃描/pyflakes/yaml 全綠")


# ── 生成器 ────────────────────────────────────────────────────────────────
def gen_routines(T: dict) -> dict:
    engine = (T.get("engine") or "fleet_v2").strip().lower()
    lang = (T.get("lang") or "en").strip().lower()
    routing_tier = (T.get("routing_tier") or "bulk").strip().lower()
    if routing_tier not in ("flagship", "bulk"):
        routing_tier = "bulk"
    bucket_cap = max(50, min(200, int(T.get("bucket_capacity") or 100)))
    now_str = time.strftime("%F %T")

    sidecar_obj = {
        "v": 2, "slug": T["slug"], "lang": lang, "name": T["name"],
        "short": T["short"], "rss": T["rss"], "desc": T.get("desc") or "",
        "assigned_acct": T.get("assigned_acct") or "",
        "routing_tier": routing_tier,
        "bucket_capacity": bucket_cap,
        "engine": engine,
        "paused": False,
        "mode": "routines", "slot": T["slot"], "sha": T["sha"],
        "generated_at": now_str,
    }
    sidecar_txt = json.dumps(sidecar_obj, ensure_ascii=False, indent=1) + "\n"

    show_cfg_obj = {
        "v": 1,
        "lang": lang,
        "slug": T["slug"],
        "name": T["name"],
        "short": T["short"],
        "rss": T["rss"],
        "desc": T.get("desc") or "",
        "assigned_acct": T.get("assigned_acct") or "",
        "routing_tier": routing_tier,
        "bucket_capacity": bucket_cap,
        "engine": engine,
        "paused": False,
        "days_window": 4,
        "max_per_run": 2,
        "backfill_max": 180,
        "par_workers": 3,
        "time_budget_min": 240,
        "cid_env": "%s_CID" % T["slugu"],
        "created_at": now_str,
    }
    show_cfg_txt = json.dumps(show_cfg_obj, ensure_ascii=False, indent=1) + "\n"

    if engine == "fleet_v2":
        # O(1) Phase 2B zero-copy onboarding: declarative config ONLY (0 engine copy, 0 new .yml)
        files = {
            "shows/%s/%s/config.json" % (lang, T["slug"]): show_cfg_txt,
            "podcast/ONBOARD-%s.md" % T["slug"]: onboard_md(T),
            "podcast/%s_onboard.json" % T["slug"]: sidecar_txt,
            "state/ships/%s.json" % T["slug"]: sidecar_txt,
        }
    else:
        eng = transform_engine(read(os.path.join(REPO, "podcast", "ob_update.py")), T)
        daily = transform_yml(read(os.path.join(REPO, ".github", "workflows",
                                                 "ob-daily.yml")), T, "daily",
                              standalone=False)
        backfill = transform_yml(read(os.path.join(REPO, ".github", "workflows",
                                                    "ob-backfill.yml")), T,
                                 "backfill", standalone=False)
        files = {
            "shows/%s/%s/config.json" % (lang, T["slug"]): show_cfg_txt,
            "podcast/%s_update.py" % T["slug"]: eng,
            ".github/workflows/%s-daily.yml" % T["slug"]: daily,
            ".github/workflows/%s-backfill.yml" % T["slug"]: backfill,
            "podcast/ONBOARD-%s.md" % T["slug"]: onboard_md(T),
            # P2 sidecar：全艦重生（fleet_upgrade）與 Day-0 寬限的配置真相源
            "podcast/%s_onboard.json" % T["slug"]: sidecar_txt,
            "state/ships/%s.json" % T["slug"]: sidecar_txt,
        }
    for rel in files:
        if os.path.exists(os.path.join(REPO, rel)):
            die("目標已存在（先移除）: %s" % rel)
    return files


def gen_standalone(T: dict) -> dict:
    base = "_onboard/%s" % T["slug"]
    if os.path.exists(os.path.join(REPO, base)):
        die("目標已存在（先移除）: %s/" % base)
    eng = transform_engine(read(os.path.join(REPO, "podcast", "ob_update.py")), T)
    daily = transform_yml(read(os.path.join(REPO, ".github", "workflows",
                                             "ob-daily.yml")), T, "daily",
                          standalone=True)
    backfill = transform_yml(read(os.path.join(REPO, ".github", "workflows",
                                                "ob-backfill.yml")), T,
                             "backfill", standalone=True)
    keepalive = KEEPALIVE_YML.format(slug=T["slug"])
    files = {
        "%s/podcast/%s_update.py" % (base, T["slug"]): eng,
        "%s/.github/workflows/%s-daily.yml" % (base, T["slug"]): daily,
        "%s/.github/workflows/%s-backfill.yml" % (base, T["slug"]): backfill,
        "%s/.github/workflows/%s-keepalive.yml" % (base, T["slug"]): keepalive,
        "%s/podcast/eudic_slots.py" % base:
            read(os.path.join(REPO, "podcast", "eudic_slots.py")),
        "%s/podcast/media_core.py" % base:
            read(os.path.join(REPO, "podcast", "media_core.py")),
        "%s/podcast/slot_controller.py" % base:
            read(os.path.join(REPO, "podcast", "slot_controller.py")),
        "%s/podcast/account_alloc.py" % base:
            read(os.path.join(REPO, "podcast", "account_alloc.py")),
        "%s/lib/ntfy.py" % base:
            read(os.path.join(REPO, "lib", "ntfy.py")),
        "%s/README.md" % base: standalone_readme(T),
        "%s/trail/.gitkeep" % base: "",
        "%s/.gitignore" % base: "__pycache__/\n*.log\n.env\n",
    }
    return files


def main() -> None:
    ap = argparse.ArgumentParser(description="新節目一鍵上艦 scaffolder")
    ap.add_argument("--slug", required=True,
                    help="小寫+底線，模組名：{slug}_update.py")
    ap.add_argument("--show_name", required=True, help="節目全名（平台顯示名）")
    ap.add_argument("--rss", required=True, help="節目 RSS feed URL")
    ap.add_argument("--short_name", default="",
                    help="短名（IsBannedWords 全名被拒時的候選；預設=全名）")
    ap.add_argument("--desc", default="",
                    help="頻道簡介（留空則自 RSS 擷取並過濾禁語，失敗退回通用簡介）")
    ap.add_argument("--assigned_acct", default="",
                    help="預配帳號（寫入 sidecar 與 policies.allocation.series_anchor）")
    ap.add_argument("--lang", choices=["en", "es"], default="en",
                    help="語言軌道（預設 en）")
    ap.add_argument("--routing_tier", choices=["flagship", "bulk"], default="bulk",
                    help="海選分級路由（flagship | bulk）")
    ap.add_argument("--bucket_capacity", type=int, default=100,
                    help="單桶集數上限（長集 100；短集 <45m 可 150-200）")
    ap.add_argument("--engine", choices=["fleet_v2", "legacy"], default="fleet_v2",
                    help="routines 模式引擎（預設 fleet_v2 零複製宣告式）")
    ap.add_argument("--mode", choices=["routines", "standalone"],
                    default="routines")
    a = ap.parse_args()

    slug = a.slug.strip().lower()
    if not SLUG_RE.match(slug):
        die("slug 不合法（小寫字母起、[a-z0-9_]、3-21 字元）: %r" % a.slug)
    if slug in RESERVED or slug.startswith("ob"):
        die("slug 保留: %r" % slug)
    name = a.show_name.strip()
    if not name:
        die("show_name 為空")
    rss = a.rss.strip()
    if not rss.startswith(("http://", "https://")):
        die("rss 非 http(s): %r" % rss)
    short = clean_short_name(a.short_name, name)

    # P0-2 模板溯源：生成當下模板 commit（CI=GITHUB_SHA；本地=git HEAD）
    sha = (os.environ.get("GITHUB_SHA") or "").strip()
    if not sha:
        try:
            r = subprocess.run(["git", "rev-parse", "--short=12", "HEAD"],
                               cwd=REPO, capture_output=True, text=True,
                               timeout=10)
            if r.returncode == 0:
                sha = r.stdout.strip()
        except Exception:  # noqa: BLE001
            pass
    # P0-3 slot 序：現存 *-daily.yml 數＝下一個新船的錯峰序號（ob-daily=1 起）
    wf_dir = os.path.join(REPO, ".github", "workflows")
    slot = 1
    if os.path.isdir(wf_dir):
        slot = max(1, sum(1 for f in os.listdir(wf_dir)
                          if f.endswith("-daily.yml")))

    desc = resolve_show_desc(name, rss, explicit=a.desc)
    eff_engine = "legacy" if a.mode == "standalone" else a.engine
    T = {"slug": slug, "slugu": slug.upper(), "name": name, "short": short,
         "short_l": short.lower(), "rss": rss, "desc": desc,
         "assigned_acct": (a.assigned_acct or "").strip(),
         "lang": a.lang, "routing_tier": a.routing_tier,
         "bucket_capacity": a.bucket_capacity, "engine": eff_engine,
         "mode": a.mode,
         "sha": (sha or "unknown")[:12], "slot": slot}

    if a.mode == "routines":
        files = gen_routines(T)
    else:
        files = gen_standalone(T)

    for rel, content in files.items():
        write(os.path.join(REPO, rel), content)
        log("wrote %s (%d B)" % (rel, len(content.encode())))

    notes = []
    if a.mode == "routines":
        notes.append(policies_add(T))

    verify(T, files)

    log("✅ generated (%s) — slug=%s" % (a.mode, slug))
    for n in notes:
        log("  %s" % n)
    log("NEXT: secrets %s_CID（可選）→ dispatch %s-backfill → 驗收 ntfy+trail"
        % (T["slugu"], slug))


if __name__ == "__main__":
    main()
