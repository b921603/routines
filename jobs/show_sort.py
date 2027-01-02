#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/show_sort.py — 全艦泛化頻道集序排序器（Stage #3 多帳通用版）。

用法：
  python3 jobs/show_sort.py --slug <slug|all> [--all] [--desc 1|0] [--quiet]

特性：
  - 使用共用 media_core.MediaClient ＋ account_alloc.resolve(cid)，依頻道歸屬帳號
    動態建立獨立 Session（main / fleet6591 及未來新帳互不污染）
  - 排序鍵：標題開頭 ISO 日期降冪（預設最新在前）＋同日多段 (1/n)→(n/n) 嚴格升冪＋無日期置底
  - 增量模式：預設只排 trail/{slug}_dirty.json 內異動頻道；異常失敗的 CID 保留供下輪重試
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
import time

_JOBS = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_JOBS)
for _p in (_JOBS, os.path.join(_REPO, "podcast"), os.path.join(_REPO, "lib")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import account_alloc as AL  # noqa: E402
import media_core as MC  # noqa: E402
import ntfy as _NTFY  # noqa: E402

TRAIL = os.path.join(_REPO, "trail")


def log(m: str) -> None:
    print(f"[show-sort] {m}", flush=True)


def _rj(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _wj(path: str, data) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def sort_key(title: str, desc: bool = True):
    """日期降冪（desc=True）＋同集分段 (1/n)→(n/n) 升冪＋無日期置底。"""
    t = title or ""
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", t)
    has_date = 0 if m else 1
    date_ord = (
        -(int(m.group(1)) * 10000 + int(m.group(2)) * 100 + int(m.group(3)))
        if desc
        else (int(m.group(1)) * 10000 + int(m.group(2)) * 100 + int(m.group(3)))
    ) if m else 0
    pm = re.search(r"[（(](\d+)\s*/\s*(\d+)[）)]\s*$", t)
    base = t[:pm.start()].strip() if pm else t.strip()
    total = int(pm.group(2)) if pm else 0
    part = int(pm.group(1)) if pm else 0
    return (has_date, date_ord, base.lower(), total, part, t)


def _creds_for_acct(acct: str) -> tuple[str, str, str]:
    return MC.resolve_account_creds(acct or "main")


def _resolve_acct_offline(cid: str, accts_state: dict, default: str = "main") -> str:
    hit = ((accts_state or {}).get("channels") or {}).get(cid)
    if isinstance(hit, dict) and hit.get("acct"):
        return str(hit["acct"])
    return default


def _load_managed_ids_for_repo(repo_root: str = _REPO):
    mc_path = os.path.join(repo_root, "state", "managed_channels.json")
    if not os.path.isfile(mc_path):
        return None
    extra = set()
    for tp in sorted(glob.glob(os.path.join(repo_root, "trail", "*_channels.json"))) + sorted(
        glob.glob(os.path.join(repo_root, "trail", "*_group.json"))
    ):
        td = _rj(tp)
        if isinstance(td, dict):
            for k in ("cid", "gid"):
                v = str(td.get(k) or "").strip().lower()
                if v:
                    extra.add(v)
        elif isinstance(td, list):
            for it in td:
                if isinstance(it, dict):
                    v = str(it.get("cid") or it.get("gid") or "").strip().lower()
                    if v:
                        extra.add(v)
    return MC.load_managed_channel_ids(mc_path, extra=extra)


class AccountSessionPool:
    """Lazily authenticates and caches one isolated MediaClient per (account, lang)."""

    def __init__(
        self,
        accts_state: dict | None = None,
        client_factory=None,
        *,
        managed_ids=None,
        repo_root: str = _REPO,
    ):
        self._clients: dict[tuple[str, str], MC.MediaClient] = {}
        self._accts_state = accts_state if accts_state is not None else (_rj(AL.LOCAL_STATE_FILE, {}) or {})
        self._managed_ids = managed_ids if managed_ids is not None else _load_managed_ids_for_repo(repo_root)
        self._custom_factory = client_factory
        self._factory = client_factory or (
            lambda acct, u, p, ck, lang="en": MC.MediaClient(
                user=u,
                password=p,
                cookie=ck,
                lang=lang,
                managed_ids=self._managed_ids,
                log_fn=log,
            )
        )

    def acct_for_cid(self, cid: str, default: str = "main") -> str:
        acct = _resolve_acct_offline(cid, self._accts_state, default="")
        if acct:
            return acct
        try:
            got = AL.resolve(cid, current=default)
            if got:
                return got
        except Exception:
            pass
        return default

    def client_for(self, acct: str, lang: str = "en") -> MC.MediaClient:
        acct = acct or "main"
        lang_k = str(lang or "en").strip().lower()
        if lang_k not in ("en", "es"):
            lang_k = "en"
        key = (acct, lang_k)
        if key in self._clients:
            return self._clients[key]
        u, p, ck = _creds_for_acct(acct)
        if not (u or ck):
            raise RuntimeError(f"missing credentials for account '{acct}'")
        if self._custom_factory is not None:
            try:
                cli = self._custom_factory(acct, u, p, ck, lang=lang_k)
            except TypeError:
                cli = self._custom_factory(acct, u, p, ck)
        else:
            cli = self._factory(acct, u, p, ck, lang=lang_k)
        cli.login(user=u, password=p, cookie=ck)
        self._clients[key] = cli
        log(f"authenticated account session: {acct} (lang={lang_k})")
        return cli

    def close_all(self) -> None:
        for c in self._clients.values():
            try:
                c.close()
            except Exception:
                pass
        self._clients.clear()


def discover_show_channels(slug: str, repo_root: str = _REPO) -> list[tuple[str, str]]:
    """Return [(cid, name)] for a routines show slug from trail/{slug}_channels.json & _channel.json."""
    trail_dir = os.path.join(repo_root, "trail")
    chs: list[tuple[str, str]] = []
    seen = set()
    reg = _rj(os.path.join(trail_dir, f"{slug}_channels.json"), []) or []
    if isinstance(reg, list):
        for x in reg:
            if isinstance(x, dict) and x.get("cid") and x["cid"] not in seen:
                seen.add(x["cid"])
                chs.append((x["cid"], x.get("name") or ""))
    single = _rj(os.path.join(trail_dir, f"{slug}_channel.json"), {}) or {}
    if isinstance(single, dict) and single.get("cid") and single["cid"] not in seen:
        seen.add(single["cid"])
        chs.append((single["cid"], single.get("name") or ""))
    return chs


def active_routines_slugs(repo_root: str = _REPO) -> list[str]:
    pol = _rj(os.path.join(repo_root, "policies", "policies.json"), {}) or {}
    slugs = []
    for p in ((pol.get("pipeline") or {}).get("pits") or []):
        if not isinstance(p, dict) or p.get("status") == "paused":
            continue
        fam = (p.get("family") or "").strip()
        if fam and fam not in ("tff", "htf"):
            slugs.append(fam)
    for sc_p in sorted(glob.glob(os.path.join(repo_root, "podcast", "*_onboard.json"))):
        sc = _rj(sc_p, {}) or {}
        sl = sc.get("slug") or os.path.basename(sc_p)[:-len("_onboard.json")]
        if sl and not sc.get("paused") and sl not in slugs:
            slugs.append(sl)
    for cfg_p in sorted(glob.glob(os.path.join(repo_root, "shows", "*", "*", "config.json"))):
        cfg = _rj(cfg_p, {}) or {}
        sl = str(cfg.get("slug") or "").strip().lower()
        if sl and not cfg.get("paused") and sl not in slugs:
            slugs.append(sl)
    return slugs or ["ob"]


def sort_channel(pool: AccountSessionPool, cid: str, name: str = "",
                 desc: bool = True, default_acct: str = "main", lang: str = "en") -> dict | None:
    acct = pool.acct_for_cid(cid, default=default_acct)
    try:
        cli = pool.client_for(acct, lang=lang)
    except TypeError:
        cli = pool.client_for(acct)
    items = cli.list_channel_media(cid, sortbys=(0,), max_pages=50)
    if not items:
        log(f"[{acct}/{lang}] {name or cid[:8]}: 0 集——跳過")
        return None
    ordered = sorted(items, key=lambda it: sort_key(it["title"], desc=desc))
    mids = [it["mid"] for it in ordered]
    ok = cli.order_private_media(cid, mids, style="brackets")
    log(f"[{acct}/{lang}] {name or cid[:8]}: {len(mids)} 集 → {'✓' if ok else '✗'}")
    return {
        "cid": cid,
        "acct": acct,
        "lang": lang,
        "name": name,
        "n": len(mids),
        "ok": ok,
        "first": ordered[0]["title"],
        "last": ordered[-1]["title"],
    }


def sort_show(
    slug: str,
    *,
    sort_all: bool = False,
    desc: bool = True,
    quiet: bool = False,
    repo_root: str = _REPO,
    pool: AccountSessionPool | None = None,
) -> tuple[bool, list[dict]]:
    trail_dir = os.path.join(repo_root, "trail")
    dirty_file = os.path.join(trail_dir, f"{slug}_dirty.json")
    dirty_cids = None
    if not sort_all:
        dirty_raw = _rj(dirty_file, None)
        if isinstance(dirty_raw, dict) and isinstance(dirty_raw.get("cids"), list):
            dirty_cids = set(dirty_raw["cids"])
            if not dirty_cids:
                log(f"{slug}: 無異動頻道（{slug}_dirty.json 空）——跳過")
                return True, []

    chs = discover_show_channels(slug, repo_root=repo_root)
    if dirty_cids is not None:
        by_cid = {c: nm for c, nm in chs}
        chs = [(c, by_cid.get(c, "")) for c in sorted(dirty_cids)]
        log(f"{slug}: 增量排序 {len(chs)} 個異動頻道（desc={desc}）")
    else:
        log(f"{slug}: 全量排序 {len(chs)} 個頻道（desc={desc}）")
    if not chs:
        log(f"{slug}: 無頻道可排——跳過")
        return True, []

    # Resolve default account & lang for this show (shows config / sidecar > policies/state series_anchor > default)
    sc = {}
    for cfg_p in sorted(glob.glob(os.path.join(repo_root, "shows", "*", slug, "config.json"))):
        sc = _rj(cfg_p, {}) or {}
        if sc:
            break
    if not sc:
        sc = _rj(os.path.join(repo_root, "podcast", f"{slug}_onboard.json"), {}) or {}
    pol = _rj(os.path.join(repo_root, "policies", "policies.json"), {}) or {}
    accts_st = _rj(os.path.join(repo_root, "state", "channel_accounts.json"), {}) or {}
    series_nm = (sc.get("name") or "").strip()
    pit_lang = ""
    for pit in ((pol.get("pipeline") or {}).get("pits") or []):
        if isinstance(pit, dict) and pit.get("family") == slug:
            if not series_nm:
                series_nm = (pit.get("search") or pit.get("prefix") or "").strip()
            pit_lang = str(pit.get("lang") or "").strip().lower()
            break
    show_lang = str(sc.get("lang") or pit_lang or "en").strip().lower()
    if show_lang not in ("en", "es"):
        show_lang = "en"
    p_anch = ((pol.get("allocation") or {}).get("series_anchor") or {})
    s_anch = (accts_st.get("series_anchor") or {})
    anchored = (p_anch.get(series_nm) or s_anch.get(series_nm)) if series_nm else None
    default_acct = (sc.get("assigned_acct") or anchored or ("main" if slug == "ob" else "fleet6591"))

    own_pool = pool is None
    pool = pool or AccountSessionPool(repo_root=repo_root)
    results = []
    failed_cids = set()
    try:
        for cid, name in chs:
            try:
                r = sort_channel(pool, cid, name, desc=desc, default_acct=default_acct, lang=show_lang)
                if r:
                    results.append(r)
                    if not r.get("ok"):
                        failed_cids.add(cid)
            except Exception as ex:
                log(f"{slug}/{cid[:8]} sort err: {str(ex)[:90]}")
                failed_cids.add(cid)
                results.append({"cid": cid, "name": name, "n": 0, "ok": False, "error": str(ex)[:90]})
    finally:
        if own_pool:
            pool.close_all()

    if not results:
        return True, []

    ok = all(r["ok"] for r in results) and not failed_cids
    _wj(os.path.join(trail_dir, f"{slug}_sort.json"),
        {"at": time.strftime("%F %T"), "slug": slug, "lang": show_lang, "desc": desc, "channels": results})
    if dirty_cids is not None:
        _wj(dirty_file, {"cids": sorted(failed_cids), "sorted_at": time.strftime("%F %T")})

    if not (quiet and ok):
        dir_lbl = "最新→最舊" if desc else "最舊→最新"
        _NTFY.send(
            f"{slug.upper()} 頻道排序（{dir_lbl}）{'✓' if ok else '✗'}",
            "；".join(f"{r.get('name') or r['cid'][:8]} {r['n']} 集" for r in results),
            prio=3 if ok else 4,
            tags=["podcast"],
            log=log,
        )
    return ok, results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Generalized multi-account podcast channel sorter.")
    ap.add_argument("--slug", default="ob", help="Show slug (e.g. ob) or 'all'")
    ap.add_argument("--all", dest="sort_all", action="store_true",
                    default=(os.environ.get("SHOW_SORT_ALL", "") == "1" or os.environ.get("OB_SORT_ALL", "") == "1"))
    ap.add_argument("--desc", default=os.environ.get("SHOW_SORT_DESC", os.environ.get("OB_SORT_DESC", "1")))
    ap.add_argument("--quiet", action="store_true",
                    default=(os.environ.get("SHOW_SORT_QUIET", "") == "1" or os.environ.get("OB_SORT_QUIET", "") == "1"))
    args = ap.parse_args(argv)

    desc = str(args.desc) != "0"
    slugs = active_routines_slugs() if args.slug == "all" else [args.slug]
    pool = AccountSessionPool()
    all_ok = True
    try:
        for sl in slugs:
            ok, _ = sort_show(sl, sort_all=args.sort_all, desc=desc, quiet=args.quiet, pool=pool)
            if not ok:
                all_ok = False
    finally:
        pool.close_all()
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
