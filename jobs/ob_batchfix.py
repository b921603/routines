#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ob_batchfix — 錯位一次清理（12-05 用戶授權：批次刪除/轉移＝完整操作權限）。
端點＝my.eudic.net/js/common.min.js UI 同形實證（12-05 逆向）：
  刪除 POST /ting/DeletePriveteMedia      {mediaIds[]} → success==true
  轉移 POST /ting/MoveMedia2NewChannel    {mediaIds[], newChannelId, oldChannelId}
        → msg.error=='转移成功'
  （jQuery {mediaIds:[…]} 序列化＝mediaIds[]，requests 同形——ob_sort11-27 已實證）
順序防誤搬：① 先刪4個重複舊副本（v2 重貼後殘留；刪前驗證新副本已在正確頻道）
            → ② 全帳本×全頻道深掃定位 → 官方編號區間不符者按 (舊頻→新頻) 批次轉移。
寫 trail/ob_batchfix.json 供 workflow commit 審計。
"""
import os, re, sys, json, html, time
sys.path.insert(0, "podcast")
import ob_update as OB

def log(m):
    print(f"[batchfix] {m}", flush=True)

# v2 重貼後的舊副本（（lo=所屬錯位頻, key=集標題前綴）——12-04 三集實錘）
OLD_COPIES = [
    (301, "2026-12-03 Krista Tippett, with Rana el Kaliouby"),
    (1,   "2008-01-17 [Unedited] Cal DeWitt With Krista Tippett"),
    (101, "2007-11-01 [Unedited] Ingrid Jordt With Krista Tippett"),
]


def list_channel(cid, pages=40):
    """[(title, mid)] 深掃全分頁（heal 舊集在深頁；sortby=0）。"""
    out = []
    for pg in range(pages):
        try:
            rr = OB.req("GET", f"{OB.BASE}/ting/GetPrivateMedias"
                               f"?sortby=0&page={pg}&channelId={cid}", timeout=45)
        except Exception as ex:
            log(f"  list {cid[:8]} p{pg} err {str(ex)[:60]}")
            break
        segs = re.split(r'<div class="dragBox">', rr.text or "")[1:]
        if not segs:
            break
        for b in segs:
            tm = re.search(r'rl-title"[^>]*title="([^"]*)"', b)
            md = re.search(r'media_id"[^>]*data="([^"]+)"', b)
            if tm and md:
                out.append((html.unescape(tm.group(1)), md.group(1)))
    return out


def move_batch(mids, old_cid, new_cid):
    r = OB.req("POST", f"{OB.BASE}/ting/MoveMedia2NewChannel",
               data={"mediaIds[]": mids, "newChannelId": new_cid,
                     "oldChannelId": old_cid}, timeout=180)
    flat = (r.text or "").replace(" ", "")
    ok = "转移成功" in flat
    log(f"  move {len(mids)} {old_cid[:8]}→{new_cid[:8]}: {r.status_code} "
        f"{'✓' if ok else (r.text or '')[:90]}")
    return ok


def delete_batch(mids):
    r = OB.req("POST", f"{OB.BASE}/ting/DeletePriveteMedia",
               data={"mediaIds[]": mids}, timeout=180)
    flat = (r.text or "").replace(" ", "")
    ok = '"success":true' in flat
    log(f"  delete {len(mids)}: {r.status_code} {'✓' if ok else (r.text or '')[:90]}")
    return ok


def main():
    OB.login()
    reg = OB.rj(OB.OBCHS, []) or []
    ledger = OB.rj(OB.LEDGER, {}) or {}
    if not reg or not ledger:
        log("registry/ledger 空——中止")
        sys.exit(1)
    reg_lo = {r.get("lo"): r for r in reg if r.get("cid")}

    items = OB.rss_items()
    catalog = [e for e in items if e["url"]]
    for n, e in enumerate(sorted(catalog, key=lambda x: x["date"]), 1):
        e["num"] = n
    cat_by_guid = {e["guid"]: e for e in catalog if e.get("guid")}

    titles = {}
    for r in reg:
        cid = r["cid"]
        titles[cid] = list_channel(cid)
        log(f"list {r['name']}: {len(titles[cid])} items")

    def find_hits(cid, key):
        """頻道內標題前綴命中（分片 base 與 base（i/n）皆中）。"""
        return [(t, m) for (t, m) in titles[cid] if OB.norm(t).startswith(key)]

    def target_of(e):
        lo = ((e["num"] - 1) // OB.CH_CAP) * OB.CH_CAP + 1
        r = reg_lo.get(lo)
        return (r["cid"] if r else None), (r["name"] if r else f"lo={lo}(缺)")

    report = {"at": time.strftime("%F %T"), "deleted": [], "moved": [],
              "skipped": [], "notfound": []}

    # ── ① 刪4個重複舊副本（刪前驗證：新副本已在正確頻道）──
    for lo, key in OLD_COPIES:
        r_old = reg_lo.get(lo)
        if not r_old:
            report["skipped"].append({"t": key, "why": f"無 lo={lo} 頻道"})
            continue
        k = OB.norm(key)
        hits = find_hits(r_old["cid"], k)
        if not hits:
            log(f"① {key[:50]}：{r_old['name']} 無命中（已刪？）")
            continue
        # 找 catalog e → 正確頻道應已有新副本
        e = next((x for x in catalog if OB.norm(f'{x["date"]:%F} {x["title"]}').startswith(k)),
                 None)
        if not e:
            report["skipped"].append({"t": key, "why": "catalog 無此集"})
            continue
        exp_cid, exp_nm = target_of(e)
        if not exp_cid or not find_hits(exp_cid, k):
            report["skipped"].append({"t": key, "why": f"新副本不在 {exp_nm}——不刪"})
            log(f"① SKIP {key[:50]}：{exp_nm} 無新副本")
            continue
        if delete_batch([m for _, m in hits]):
            report["deleted"] += [t for t, _ in hits]
            log(f"① 刪 ✓ {len(hits)} 份 @ {r_old['name']}：{key[:56]}")
        else:
            report["skipped"].append({"t": key, "why": "刪除 API 未成功"})

    # ── ② 全帳本定位 × 編號區間 → 批次轉移（heal 期錯位主體）──
    deleted_keys = {OB.norm(t) for t in report["deleted"]}
    plan = {}          # (old_cid, new_cid) -> [mid]
    plan_titles = {}   # (old_cid, new_cid) -> [title]
    for guid, v in ledger.items():
        key = OB.norm(v.get("title") or "")
        if not key or key in deleted_keys:
            continue                      # 副本已刪者跳過（防 stale 清單誤判）
        e = cat_by_guid.get(guid)
        if not e:
            continue                      # feed 已 prune → 無官方編號可判
        exp_cid, exp_nm = target_of(e)
        if not exp_cid:
            report["skipped"].append({"t": v.get("title", "")[:60],
                                      "why": f"目標頻缺失 {exp_nm}"})
            continue
        loc = [cid for cid in titles if find_hits(cid, key)]
        if exp_cid in loc:
            extra = [c for c in loc if c != exp_cid]
            if extra:                     # 正確處已有＋他處殘留 → 只報告（不自動刪）
                report["skipped"].append(
                    {"t": v.get("title", "")[:60],
                     "why": "殘留副本@" + ",".join(c[:8] for c in extra)})
            continue
        if not loc:
            report["notfound"].append(v.get("title", "")[:60])
            continue
        for old in loc:
            mids = [m for t, m in find_hits(old, key)]
            plan.setdefault((old, exp_cid), []).extend(mids)
            plan_titles.setdefault((old, exp_cid), []).append(v.get("title", "")[:60])
    for (old, new), mids in sorted(plan.items()):
        exp_nm = next((r["name"] for r in reg if r["cid"] == new), new[:8])
        old_nm = next((r["name"] for r in reg if r["cid"] == old), old[:8])
        if move_batch(mids, old, new):
            report["moved"] += [{"t": t, "from": old_nm, "to": exp_nm}
                                for t in plan_titles[(old, new)]]
            log(f"② 轉移 ✓ {len(mids)} 集 {old_nm} → {exp_nm}")
        else:
            report["skipped"] += [{"t": t, "why": f"轉移 API 未成功 {old_nm}→{exp_nm}"}
                                  for t in plan_titles[(old, new)]]

    os.makedirs("trail", exist_ok=True)
    with open("trail/ob_batchfix.json", "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)

    msg = (f"批次錯位清理：刪 {len(report['deleted'])} 舊副本、"
           f"轉移 {len(report['moved'])} 集到正確區間。")
    if report["skipped"]:
        msg += "\n⚠ 跳過：" + "\n".join(
            f"• {s.get('t','')[:50]} — {s.get('why','')}" for s in report["skipped"][:6])
    if report["notfound"]:
        msg += f"\n找不到（平台無此集）：{len(report['notfound'])} 集"
    OB.ntfy("OB 批次錯位清理", msg, 1 if report["skipped"] else 3)
    log(f"done: deleted={len(report['deleted'])} moved={len(report['moved'])} "
        f"skipped={len(report['skipped'])} notfound={len(report['notfound'])}")


if __name__ == "__main__":
    main()
