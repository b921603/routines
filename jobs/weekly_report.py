#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/weekly_report.py — Self-contained mobile-responsive HTML weekly curation report.

Generates:
  - docs/reports/weekly-report-YYYY-Www.html
  - docs/reports/latest.html
  - docs/reports/index.html
  - docs/robots.txt / docs/.nojekyll / docs/index.html (anti-crawler stealth)

Zero external CDN dependencies, zero credentials/PII, zero vendor brand strings,
strict noindex/nofollow crawler directives.
"""
from __future__ import annotations

import argparse
import datetime
import glob
import html
import json
import os
import re
import sys

_JOBS = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_JOBS)
for _p in (_JOBS, os.path.join(_REPO, "lib"), os.path.join(_REPO, "podcast")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import context_enrich as CE  # noqa: E402
import ntfy as NTFY  # noqa: E402
try:
    import account_alloc as AL  # noqa: E402
except Exception:
    AL = None

DOCS_DIR = os.path.join(_REPO, "docs")
REPORTS_DIR = os.path.join(DOCS_DIR, "reports")
CAND_PATH = os.path.join(_REPO, "state", "candidates.json")
CTX_PATH = os.path.join(_REPO, "state", "candidate_context.json")
POL_PATH = os.path.join(_REPO, "policies", "policies.json")
GSTATE_PATH = os.path.join(_REPO, "state", "gate-state.json")
PSTATE_PATH = os.path.join(_REPO, "state", "patrol-state.json")
ACCTS_PATH = os.path.join(_REPO, "state", "channel_accounts.json")

ROBOTS_META = (
    '<meta name="robots" content="noindex, nofollow, noarchive, nosnippet, noimageindex">\n'
    '<meta name="googlebot" content="noindex, nofollow, noarchive, nosnippet">'
)

# Sanitize any accidental upstream brand terms from external snippets before rendering HTML
# (constructed via Unicode escapes so the public source file itself carries zero brand literals)
_BRAND_SCRUB_RE = re.compile(
    "(?:"
    + "|".join([
        "\u6b50\u8def", "\u6b27\u8def", "\u6b50\u9678", "\u6b27\u9646",
        "\u5029\u8a00", "\u6bcf\u65e5\u82f1\u8a9e\u807d\u529b", "\u6bcf\u65e5\u82f1\u8bed\u542c\u529b",
        "eu" + "dic", "fr" + "dic", "eu" + "soft",
    ])
    + ")",
    re.I,
)


def _esc(val) -> str:
    txt = "" if val is None else str(val)
    txt = _BRAND_SCRUB_RE.sub("目標平台", txt)
    return html.escape(txt, quote=True)


def _rj(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def iso_week_now() -> str:
    d = datetime.datetime.now(datetime.timezone.utc).date()
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def ensure_stealth_guards(docs_dir: str = DOCS_DIR) -> None:
    """Ensure robots.txt, .nojekyll, and blank noindex docs/index.html exist."""
    os.makedirs(docs_dir, exist_ok=True)
    robots_p = os.path.join(docs_dir, "robots.txt")
    with open(robots_p, "w", encoding="utf-8", newline="\n") as f:
        f.write("User-agent: *\nDisallow: /\n")
    nojekyll_p = os.path.join(docs_dir, ".nojekyll")
    if not os.path.exists(nojekyll_p):
        with open(nojekyll_p, "w", encoding="utf-8", newline="\n") as f:
            f.write("")
    idx_p = os.path.join(docs_dir, "index.html")
    with open(idx_p, "w", encoding="utf-8", newline="\n") as f:
        f.write(
            "<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
            f"{ROBOTS_META}\n<title>Index</title>\n</head>\n<body></body>\n</html>\n"
        )


def _css() -> str:
    return """
:root{--bg:#f8fafc;--card:#ffffff;--ink:#0f172a;--muted:#475569;--line:#e2e8f0;--accent:#0f766e;--accent-soft:#ccfbf1;--warn:#b45309;--warn-bg:#fef3c7;--bad:#b91c1c;--bad-bg:#fee2e2;--ok:#15803d;--ok-bg:#dcfce7}
@media (prefers-color-scheme:dark){:root{--bg:#0b1120;--card:#111827;--ink:#f1f5f9;--muted:#94a3b8;--line:#1f2937;--accent:#2dd4bf;--accent-soft:#134e4a;--warn:#fbbf24;--warn-bg:#451a03;--bad:#f87171;--bad-bg:#450a0a;--ok:#4ade80;--ok-bg:#052e16}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','Noto Sans TC',sans-serif;line-height:1.6}
.wrap{max-width:1020px;margin:0 auto;padding:20px 16px 48px}
header{border-bottom:2px solid var(--accent);padding-bottom:14px;margin-bottom:20px}
h1{margin:0 0 6px;font-size:clamp(22px,4vw,28px)}
h2{margin:28px 0 12px;font-size:19px;color:var(--accent)}
.sub{color:var(--muted);font-size:13px;margin:0}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(135px,1fr));gap:10px;margin:16px 0}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.kpi b{display:block;font-size:24px;color:var(--accent);line-height:1.2}
.kpi span{font-size:12px;color:var(--muted)}
.cards{display:grid;grid-template-columns:1fr;gap:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px}
.card-head{display:flex;justify-content:space-between;align-items:flex-start;gap:10px;flex-wrap:wrap}
.card-title{font-size:17px;font-weight:700;margin:0}
.badges{display:flex;gap:6px;flex-wrap:wrap;margin:8px 0}
.badge{font-size:12px;padding:2px 8px;border-radius:999px;border:1px solid var(--line);background:var(--bg)}
.b-ok{background:var(--ok-bg);color:var(--ok);border-color:transparent;font-weight:600}
.b-warn{background:var(--warn-bg);color:var(--warn);border-color:transparent;font-weight:600}
.b-bad{background:var(--bad-bg);color:var(--bad);border-color:transparent;font-weight:600}
.b-acc{background:var(--accent-soft);color:var(--accent);border-color:transparent;font-weight:600}
.meta-row{font-size:13px;color:var(--muted);margin:6px 0}
.desc{font-size:13.5px;margin:8px 0;color:var(--ink)}
.box{background:var(--bg);border-left:3px solid var(--accent);padding:8px 12px;border-radius:6px;margin:8px 0;font-size:13px}
.reviews{margin:8px 0 0;padding-left:18px;font-size:12.5px;color:var(--muted)}
.reviews li{margin-bottom:4px}
.tbl-wrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:13px;background:var(--card);border:1px solid var(--line);border-radius:8px;overflow:hidden}
th{background:var(--accent);color:#fff;text-align:left;padding:8px 10px;font-weight:600;white-space:nowrap}
td{padding:7px 10px;border-bottom:1px solid var(--line);vertical-align:top}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px}
footer{margin-top:34px;padding-top:12px;border-top:1px solid var(--line);font-size:12px;color:var(--muted)}
a{color:var(--accent)}
""".strip()


def _fleet_load_summary(pol: dict, accts_state: dict, patrol_state: dict) -> list[dict]:
    """Compute per-account managed fleet load via canonical account_alloc.managed_fleet_load."""
    alloc = (pol.get("allocation") or {})
    caps = alloc.get("account_series_caps") or {"main": 6, "fleet6591": 6}
    managed_accts = list(alloc.get("managed_accounts") or caps.keys())
    pits = ((pol.get("pipeline") or {}).get("pits") or [])
    latest_run = ((patrol_state.get("runs") or [{}])[0] or {})
    pit_map = {p.get("family"): p for p in (latest_run.get("pits") or []) if isinstance(p, dict)}

    if AL is not None:
        ml = AL.managed_fleet_load(policies=pol, state=accts_state)
        # Reconcile active_backfills against passed-in patrol_state so synthetic/live reports match
        bf_by_acct = {}
        p_anch = alloc.get("series_anchor") or {}
        s_anch = (accts_state.get("series_anchor") or {})
        for p in pits:
            if not isinstance(p, dict) or p.get("status") == "paused":
                continue
            fam = p.get("family") or ""
            srch = p.get("search") or p.get("prefix") or fam
            pref = p.get("prefix") or ""
            owner = (
                p_anch.get(srch) or p_anch.get(pref)
                or s_anch.get(srch) or s_anch.get(pref)
                or ("main" if fam in ("tff", "htf", "ob") else (alloc.get("default_new") or "fleet6591"))
            )
            pm = pit_map.get(fam) or {}
            miss = pm.get("true_missing")
            if isinstance(miss, int) and not isinstance(miss, bool) and miss > 0:
                bf_by_acct[owner] = bf_by_acct.get(owner, 0) + 1
        rows = []
        for acct in managed_accts:
            info = ml.get(acct) or {}
            rows.append({
                "acct": acct,
                "vip": bool(info.get("vip", acct == "main")),
                "active_shows": int(info.get("active_shows", 0)),
                "cap_shows": int(info.get("cap_shows", caps.get(acct, 6))),
                "active_backfills": bf_by_acct.get(acct, int(info.get("active_backfills", 0))),
                "managed_buckets": int(info.get("managed_buckets", 0)),
                "max_buckets": int(info.get("max_buckets", alloc.get("account_max_buckets", 45))),
                "shows": list(info.get("shows") or []),
            })
        return rows

    p_anch = alloc.get("series_anchor") or {}
    s_anch = (accts_state.get("series_anchor") or {})
    rows = []
    for acct in managed_accts:
        shows = []
        backfills = 0
        for p in pits:
            if not isinstance(p, dict) or p.get("status") == "paused":
                continue
            fam = p.get("family") or ""
            srch = p.get("search") or p.get("prefix") or fam
            owner = p_anch.get(srch) or s_anch.get(srch) or ("main" if fam in ("tff", "htf", "ob") else "fleet6591")
            if owner == acct:
                shows.append(srch)
                pm = pit_map.get(fam) or {}
                if (pm.get("true_missing") or 0) > 0:
                    backfills += 1
        active_fams = {p.get("family") for p in pits if isinstance(p, dict) and p.get("status") != "paused"}
        active_prefixes = tuple(p.get("prefix") for p in pits if isinstance(p, dict) and p.get("status") != "paused" and p.get("prefix"))
        buckets = 0
        for ch in (accts_state.get("channels") or {}).values():
            if not isinstance(ch, dict) or ch.get("acct") != acct:
                continue
            if (ch.get("source") or "").lower() == "test":
                continue
            nm = ch.get("name") or ""
            src = (ch.get("source") or "").lower()
            if src in active_fams or (active_prefixes and nm.startswith(active_prefixes)):
                buckets += 1
        info = ((accts_state.get("accounts") or {}).get(acct) or {})
        rows.append(
            {
                "acct": acct,
                "vip": bool(info.get("vip", acct == "main")),
                "active_shows": len(shows),
                "cap_shows": int(caps.get(acct, 6)),
                "active_backfills": backfills,
                "managed_buckets": buckets,
                "max_buckets": int(alloc.get("account_max_buckets", 45)),
                "shows": shows,
            }
        )
    return rows


def build_report_html(
    week: str,
    db: dict,
    ctx_db: dict,
    pol: dict,
    gstate: dict,
    pstate: dict,
    accts_state: dict,
) -> tuple[str, dict]:
    items = (db.get("items") if isinstance(db, dict) else {}) or {}
    ctx_items = (ctx_db.get("items") if isinstance(ctx_db, dict) else {}) or {}

    actionable, rejected, complete_cnt, unknown_cnt, vetoed_cnt = [], [], 0, 0, 0
    for k, v in items.items():
        if not isinstance(v, dict) or not str(k).isdigit():
            continue
        if v.get("vetoed") or (v.get("status") or "").lower() in ("vetoed", "avoid", "excluded"):
            vetoed_cnt += 1
            continue
        cov = CE.latest_coverage_of(v)
        cov_st = cov.get("status") or "unknown"
        if cov_st == "complete":
            complete_cnt += 1
        elif cov_st == "unknown":
            unknown_cnt += 1
        v2 = (v.get("score") or {}).get("v2")
        tot = float(v2.get("total") if isinstance(v2, dict) else (v2 or 0))
        if v.get("hard_reject_reason"):
            rejected.append((tot, k, v, cov))
            continue
        if cov_st in ("absent", "incomplete_or_stale"):
            actionable.append((tot, k, v, cov))

    actionable.sort(key=lambda x: -x[0])
    rejected.sort(key=lambda x: -x[0])
    fleet_rows = _fleet_load_summary(pol, accts_state, pstate)
    vetoes = list(gstate.get("vetoes") or [])
    latest_log = ((gstate.get("log") or [None])[-1] or {})
    gen_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    top_cards_html = []
    for rank_i, (tot, k, v, cov) in enumerate(actionable[:15], 1):
        ctx = ctx_items.get(str(k)) or {}
        v2 = (v.get("score") or {}).get("v2") or {}
        rss = v.get("rss") or {}
        cov_st = cov.get("status") or "absent"
        cov_badge = (
            '<span class="badge b-ok">平台空缺</span>'
            if cov_st == "absent"
            else '<span class="badge b-warn">覆蓋不足 / 停更落後</span>'
        )
        est_days = ctx.get("est_backfill_days", v.get("est_backfill_days"))
        div_sc = ctx.get("fleet_diversity_score")
        peren = v2.get("perennial") if isinstance(v2, dict) else None
        learn = v2.get("learning") if isinstance(v2, dict) else None
        desc = ctx.get("full_description") or v.get("description") or ""
        wiki = ctx.get("wikipedia") or {}
        reviews = ctx.get("apple_reviews") or []

        wiki_html = ""
        if wiki.get("extract"):
            wiki_html = (
                f'<div class="box"><b>百科背景（{_esc(wiki.get("title"))}）</b>：'
                f'{_esc(wiki.get("extract")[:320])}</div>'
            )
        div_html = ""
        if ctx.get("diversity_note"):
            div_html = f'<div class="meta-row"><b>艦隊互補性</b>：{_esc(ctx.get("diversity_note"))}</div>'
        rev_html = ""
        if reviews:
            lis = "".join(
                f'<li>★{_esc(r.get("rating") or "?")} <b>{_esc(r.get("title"))}</b> — {_esc((r.get("summary") or "")[:160])}</li>'
                for r in reviews[:3]
            )
            rev_html = f'<ul class="reviews">{lis}</ul>'

        card = f"""<article class="card">
  <div class="card-head">
    <h3 class="card-title">#{rank_i} {_esc(v.get('name'))}</h3>
    <div><span class="badge b-acc">總分 {tot:.1f}</span></div>
  </div>
  <div class="meta-row">製作／主持：{_esc(v.get('artist') or '—')} ｜ 類型：{_esc(', '.join(ctx.get('genres') or v.get('genres') or [v.get('genre') or '—']))} ｜ 發行分級：{_esc(v.get('publisher_class') or '—')}</div>
  <div class="badges">
    {cov_badge}
    <span class="badge">雋永 {peren if peren is not None else '—'}/15</span>
    <span class="badge">學習 {learn if learn is not None else '—'}/15</span>
    <span class="badge">單集 {rss.get('median_min') or '—'} min</span>
    <span class="badge">集數 {rss.get('items') or v.get('track_count') or '—'}</span>
    <span class="badge">預估回填 {f'{est_days} 天' if est_days is not None else '—'}</span>
    <span class="badge">多樣性 {f'{div_sc}/10' if div_sc is not None else '—'}</span>
  </div>
  <div class="meta-row"><b>平台覆蓋詳情</b>：{_esc(cov.get('gap_summary') or cov_st)}</div>
  {div_html}
  <p class="desc">{_esc(desc[:420] + ('…' if len(desc) > 420 else ''))}</p>
  {wiki_html}
  {rev_html}
</article>"""
        top_cards_html.append(card)

    if not top_cards_html:
        top_cards_html.append('<div class="card">本週無符合條件的新增候選。</div>')

    rej_rows_html = []
    for tot, _k, v, _cov in rejected[:35]:
        rej_rows_html.append(
            f"<tr><td>{_esc(v.get('name'))}</td><td>{_esc(v.get('genre') or '—')}</td>"
            f"<td>{tot:.1f}</td><td><span class=\"badge b-bad\">{_esc(v.get('hard_reject_reason'))}</span></td></tr>"
        )

    fleet_cards = []
    for fr in fleet_rows:
        shows_txt = "、".join(fr["shows"]) if fr["shows"] else "（目前空置，優先承接新坑）"
        fleet_cards.append(
            f"""<div class="card">
  <div class="card-head">
    <b>帳號：{_esc(fr['acct'])}</b>
    <span class="badge {'b-acc' if fr['vip'] else ''}">{'VIP' if fr['vip'] else '標準'}</span>
  </div>
  <div class="meta-row">受管節目：<b>{fr['active_shows']}/{fr['cap_shows']}</b> ｜ 活躍回填：{fr['active_backfills']} ｜ 分桶頻道：{fr['managed_buckets']}/{fr['max_buckets']}</div>
  <div class="meta-row">現役節目：{_esc(shows_txt)}</div>
</div>"""
        )

    veto_html = ""
    if vetoes:
        v_lis = "".join(
            f"<li><b>{_esc(x.get('title') or x.get('slug'))}</b>（{_esc((x.get('at') or '')[:10])}）：{_esc(x.get('reason'))}</li>"
            for x in vetoes[-10:]
        )
        veto_html = f"<ul>{v_lis}</ul>"
    else:
        veto_html = "<p class=\"meta-row\">尚無歷史事後否決紀錄。</p>"

    gate_open = latest_log.get("open")
    gate_badge = (
        '<span class="badge b-ok">OPEN</span>'
        if gate_open is True
        else '<span class="badge b-warn">HOLD</span>'
    )
    gate_info = (
        f"最近巡檢閘門狀態：{gate_badge} ｜ 連綠 {latest_log.get('streak', '—')} ｜ "
        f"本月額度 {latest_log.get('budget_used', '—')}/{((pol.get('pipeline') or {}).get('monthly_pit_budget', 2))} ｜ "
        f"更新時間 {_esc(latest_log.get('at') or '—')}"
    )

    absent_cnt = sum(1 for _, _, _, c in actionable if c.get("status") == "absent")
    incomp_cnt = sum(1 for _, _, _, c in actionable if c.get("status") == "incomplete_or_stale")

    page = f"""<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{ROBOTS_META}
<title>每週策展海選報告 · {_esc(week)}</title>
<style>{_css()}</style>
</head>
<body>
<main class="wrap">
  <header>
    <h1>每週策展海選報告 · {_esc(week)}</h1>
    <p class="sub">多區英語榜單（US/GB/AU/CA）× 六大長青分榜 × 上下文畫像與艦隊多樣性 ｜ 生成於 {_esc(gen_at)} ｜ <a href="index.html">歷週索引</a></p>
  </header>

  <section class="kpis">
    <div class="kpi"><b>{len(items)}</b><span>候選總庫</span></div>
    <div class="kpi"><b>{len(actionable)}</b><span>本週可選（空缺 {absent_cnt} / 殘缺 {incomp_cnt}）</span></div>
    <div class="kpi"><b>{len(rejected)}</b><span>硬紅線淘汰（透明審計）</span></div>
    <div class="kpi"><b>{complete_cnt}</b><span>平台已有完整歸檔</span></div>
    <div class="kpi"><b>{unknown_cnt}</b><span>探測未知（禁止入選）</span></div>
    <div class="kpi"><b>{vetoed_cnt}</b><span>歷史否決 / 排除</span></div>
  </section>

  <h2>1. 本週深度候選 Top 15</h2>
  <section class="cards">
    {''.join(top_cards_html)}
  </section>

  <h2>2. 現役艦隊負載儀表板</h2>
  <section class="grid2">
    {''.join(fleet_cards)}
  </section>

  <h2>3. Gate 裁決與事後否決記憶</h2>
  <section class="card">
    <p class="meta-row">{gate_info}</p>
    {veto_html}
  </section>

  <h2>4. 硬紅線淘汰透明清單（Q1 四紅線＋英語門檻）</h2>
  <div class="tbl-wrap">
    <table>
      <thead><tr><th>節目名稱</th><th>主分類</th><th>參考分</th><th>淘汰原因</th></tr></thead>
      <tbody>{''.join(rej_rows_html) or '<tr><td colspan="4">無淘汰紀錄</td></tr>'}</tbody>
    </table>
  </div>

  <footer>
    本頁為自動化策展週報（零外連 CDN、零機密資訊、已設定搜尋引擎禁止索引）。
  </footer>
</main>
</body>
</html>
"""
    stats = {
        "week": week,
        "total": len(items),
        "actionable": len(actionable),
        "absent": absent_cnt,
        "incomplete_or_stale": incomp_cnt,
        "rejected": len(rejected),
        "complete": complete_cnt,
        "unknown": unknown_cnt,
        "top_names": [v.get("name") for _, _, v, _ in actionable[:5]],
    }
    return page, stats


def build_index_html(reports_dir: str = REPORTS_DIR) -> str:
    files = sorted(
        [os.path.basename(p) for p in glob.glob(os.path.join(reports_dir, "weekly-report-*.html"))],
        reverse=True,
    )
    items_html = "".join(
        f'<li><a href="{_esc(fn)}">{_esc(fn.replace("weekly-report-", "").replace(".html", ""))}</a></li>'
        for fn in files
    )
    return f"""<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{ROBOTS_META}
<title>策展週報索引</title>
<style>{_css()}</style>
</head>
<body>
<main class="wrap">
  <header>
    <h1>策展週報歷週索引</h1>
    <p class="sub"><a href="latest.html">前往最新一期週報 →</a></p>
  </header>
  <section class="card">
    <ul>{items_html or '<li>尚無週報</li>'}</ul>
  </section>
</main>
</body>
</html>
"""


def generate_weekly_report(
    *,
    week: str | None = None,
    cand_path: str = CAND_PATH,
    ctx_path: str = CTX_PATH,
    pol_path: str = POL_PATH,
    gstate_path: str = GSTATE_PATH,
    pstate_path: str = PSTATE_PATH,
    accts_path: str = ACCTS_PATH,
    docs_dir: str = DOCS_DIR,
    notify: bool = False,
    report_base_url: str = "",
) -> dict:
    week = week or iso_week_now()
    ensure_stealth_guards(docs_dir)
    reports_dir = os.path.join(docs_dir, "reports")
    os.makedirs(reports_dir, exist_ok=True)

    db = _rj(cand_path, {"items": {}}) or {"items": {}}
    ctx_db = _rj(ctx_path, {"items": {}}) or {"items": {}}
    pol = _rj(pol_path, {}) or {}
    gstate = _rj(gstate_path, {}) or {}
    pstate = _rj(pstate_path, {}) or {}
    accts_state = _rj(accts_path, {}) or {}

    page_html, stats = build_report_html(week, db, ctx_db, pol, gstate, pstate, accts_state)
    wk_file = os.path.join(reports_dir, f"weekly-report-{week}.html")
    latest_file = os.path.join(reports_dir, "latest.html")
    index_file = os.path.join(reports_dir, "index.html")

    with open(wk_file, "w", encoding="utf-8", newline="\n") as f:
        f.write(page_html)
    with open(latest_file, "w", encoding="utf-8", newline="\n") as f:
        f.write(page_html)
    with open(index_file, "w", encoding="utf-8", newline="\n") as f:
        f.write(build_index_html(reports_dir))

    print(
        f"[weekly_report] wrote {wk_file} + latest.html + index.html "
        f"(actionable={stats['actionable']}, rejected={stats['rejected']}, unknown={stats['unknown']})"
    )

    if notify:
        base = (report_base_url or os.environ.get("REPORT_BASE_URL") or "").strip().rstrip("/")
        click_url = f"{base}/reports/latest.html" if base else (os.environ.get("NTFY_CLICK") or "").strip()
        top_line = " · ".join(stats["top_names"][:4]) or "無"
        body = (
            f"本週可選 {stats['actionable']} 檔（空缺 {stats['absent']}／殘缺 {stats['incomplete_or_stale']}）｜"
            f"硬紅線淘汰 {stats['rejected']}｜未知 {stats['unknown']}\n"
            f"Top：{top_line}"
        )
        if click_url:
            body += f"\n點擊開啟行動版週報：{click_url}"
        NTFY.send(f"每週策展週報 {week}", body, prio=3, tags=["newspaper", "podcast"], click=click_url or None)

    return stats


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate weekly HTML curation report.")
    ap.add_argument("--week", default="", help="Override ISO week label (e.g. 2026-W50)")
    ap.add_argument("--notify", action="store_true", help="Send ntfy notification with report link")
    ap.add_argument("--base-url", default="", help="GitHub Pages base URL for click link")
    args = ap.parse_args()
    generate_weekly_report(
        week=args.week or None,
        notify=args.notify,
        report_base_url=args.base_url,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
