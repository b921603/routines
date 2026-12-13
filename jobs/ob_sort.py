#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ob_sort — 頻道「拖曳排序」＝依集數日期（用戶 11-27 指定，GA 自動化）。
端點 /ting/OrderPriveteMedia（min.js 實證）：POST form {mediaIds[]: 有序 mids, channelId}
→ success:true。jQuery 的 {mediaIds: [...]} 序列化即 mediaIds[]=，requests 同形。
排序鍵＝標題開頭的 ISO 日期（"2003-10-30 Laurie Zoloth — …"），
預設降冪＝最新→最舊（用戶 11-27 裁定）；OB_SORT_DESC=0 可反轉為舊→新；
無日期前綴排最後。全 OB 輪轉頻道逐一處理。
trail/ob_sort.json 落盤（workflow bot commit）。drain 每班收尾自動重排——
上傳順序是「上傳時間序」，不自排的話公開頻道永遠新上傳在前（＝播出順序倒反）。"""
import os, re, sys
sys.path.insert(0, "podcast")
import ob_update as OB
import ob_face_maint as FM

DESC = os.environ.get("OB_SORT_DESC", "1") != "0"   # 預設最新→最舊（用戶 11-27）
QUIET = os.environ.get("OB_SORT_QUIET", "") == "1"      # drain 內嵌：成功不發通知（免 12/日轟炸）
SORT_ALL = os.environ.get("OB_SORT_ALL", "") == "1"     # 手動全排；否則讀 trail/ob_dirty.json 增量排序
DIRTY_FILE = os.path.join(OB.TRAIL, "ob_dirty.json")

def log(m):
    print(f"[sort] {m}", flush=True)


def sort_key(title, desc=None):
    if desc is None:
        desc = DESC
    t = title or ""
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", t)
    has_date = 0 if m else 1
    date_ord = (-(int(m.group(1)) * 10000 + int(m.group(2)) * 100 + int(m.group(3)))
                if desc else
                (int(m.group(1)) * 10000 + int(m.group(2)) * 100 + int(m.group(3)))) if m else 0
    pm = re.search(r"[（(](\d+)\s*/\s*(\d+)[）)]\s*$", t)
    base = t[:pm.start()].strip() if pm else t.strip()
    total = int(pm.group(2)) if pm else 0
    part = int(pm.group(1)) if pm else 0
    return (has_date, date_ord, base.lower(), total, part, t)


def sort_channel(cid, name=""):
    if hasattr(OB, "routed_acct"):
        OB.routed_acct(cid)
    eps = [(t[0], t[1]) for t in FM.list_media(cid, sortbys=(0,))]   # 單用 sortby=0 省半數 GET
    if not eps:
        log(f"{name or cid[:8]}: 0 集——跳過")
        return None
    ordered = sorted(eps, key=lambda t: sort_key(t[0], desc=DESC))
    mids = [mid for _, mid in ordered]
    r = OB.req("POST", f"{OB.BASE}/ting/OrderPriveteMedia",
               data={"mediaIds[]": mids, "channelId": cid}, timeout=120)
    ok = r.status_code == 200 and '"success":true' in (r.text or "").replace(" ", "")
    log(f"{name or cid[:8]}: {len(mids)} 集 POST → HTTP {r.status_code} "
        f"{'✓ success' if ok else (r.text or '')[:90]}")
    log(f"  首集: {ordered[0][0][:56]!r}")
    log(f"  末集: {ordered[-1][0][:56]!r}")
    return {"cid": cid, "name": name, "n": len(mids), "ok": ok,
            "first": ordered[0][0], "last": ordered[-1][0]}


def main():
    dirty_cids = None
    if not SORT_ALL:
        dirty_raw = OB.rj(DIRTY_FILE, None)
        if isinstance(dirty_raw, dict) and isinstance(dirty_raw.get("cids"), list):
            dirty_cids = set(dirty_raw["cids"])
            if not dirty_cids:
                log("無異動頻道（ob_dirty.json 空）——跳過登入與排序")
                return
    OB.login()
    if hasattr(OB, "_SESS_ACCT") and isinstance(OB._SESS_ACCT, list) and OB._SESS_ACCT:
        OB._SESS_ACCT[0] = "main"
    chs = []
    for x in (OB.rj(OB.OBCHS, []) or []):
        if x.get("cid"):
            chs.append((x["cid"], x.get("name") or ""))
    cur = OB.channel_id()
    if not any(c == cur for c, _ in chs):
        chs.append((cur, ""))

    if dirty_cids is not None:
        by_cid = {c: nm for c, nm in chs}
        chs = [(c, by_cid.get(c, "")) for c in sorted(dirty_cids)]
        log(f"增量排序（ob_dirty.json）：{len(chs)} 個異動頻道（desc={DESC}）")
    else:
        log(f"全量排序：頻道 {len(chs)} 個（desc={DESC}）")
    results = []
    failed_cids = set()
    for cid, name in chs:
        try:
            r = sort_channel(cid, name)
            if r:
                results.append(r)
                if not r.get("ok"):
                    failed_cids.add(cid)
        except Exception as ex:
            log(f"{cid[:8]} sort err: {str(ex)[:90]}")
            failed_cids.add(cid)
            results.append({"cid": cid, "name": name, "n": 0, "ok": False, "error": str(ex)[:90]})
    if not results:
        log("無頻道可排——結束")
        return
    ok = all(r["ok"] for r in results) and not failed_cids
    OB.wj(os.path.join(OB.TRAIL, "ob_sort.json"),
          {"at": OB.time.strftime("%F %T"), "desc": DESC, "channels": results})
    if dirty_cids is not None:
        OB.wj(DIRTY_FILE, {"cids": sorted(failed_cids), "sorted_at": OB.time.strftime("%F %T")})
    if QUIET and ok:
        log("sort ok（drain 內嵌靜音模式——只報失敗）")
        return
    dir_lbl = "最新→最舊" if DESC else "最舊→最新"
    OB.ntfy(f"OB 頻道排序（{dir_lbl}）{'✓' if ok else '✗'}",
            "；".join(f"{r.get('name') or r['cid'][:8]} {r['n']} 集" for r in results)
            + f"——拖曳排序已寫入（依日期：{dir_lbl}，同集分段升冪）。", 3 if ok else 4)
    if not ok:
        log("done (exit 1: sort failed)")
        sys.exit(1)
    log("done")


if __name__ == "__main__":
    main()
