#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe14.py — ① 靜置讀 n（異步計數器假說）② 單補 C2 後延遲讀
③ 垃圾空組刪除矩陣（probe10 提前 return 從未測過）④ 可刪→刪舊組→全新組
乾淨重建（官方名+封面+簡介，probe7 已證全新組單頻可綁）⑤ 錨定/帳本由沙盒端收尾。"""
import os, sys, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

GID = "0b0a37b9-7dcb-468d-a9f2-09469232f355"
C1 = "372fa0de-b091-4d19-89f8-571e3b33b546"
C2 = "63de2485-3726-4b37-be23-9bb835d4e20f"
NAME = "On Being with Krista Tippett"
DESC = ("動盪的年代，怎樣活得清醒而溫柔？\n\n"
        "每週一場慢訪談：詩人、科學家、神學家、社會運動者，圍繞信仰、科學、修復與意義長談。"
        "Krista Tippett 主持超過二十年，從 Mary Oliver 到這個時代最安靜也最重要的聲音。\n\n"
        "完整存檔，逐集附逐字稿字幕：邊聽邊跟，複習時直接跳到想重聽的那一段。持續更新中。\n\n"
        "不必從第一集聽起——挑一個你此刻需要的問題進場就好。")


def groups_snapshot():
    g = (OB.req("POST", f"{OB.BASE}/ting/GetPrivateGroups?withDefault=false",
                data="", timeout=40).json()
         .get("channelList", {}).get("UploadedChannels") or [])
    return {x.get("Id"): x for x in g}


def n_of(gid=None):
    return (groups_snapshot().get(gid or GID) or {}).get("TotalMediaCount")


def delayed_reads(gid, marks=(5, 15, 45, 90)):
    out = []
    for t in marks:
        time.sleep(t if t == marks[0] else marks[marks.index(t)] - marks[marks.index(t) - 1])
        out.append((t, n_of(gid)))
    print(f"  延遲讀 n: {out}", flush=True)
    return max(x[1] or 0 for x in out)


def try_delete(gid, tag):
    shapes = [
        ("POST itemtype7 body", "POST", f"{OB.BASE}/ting/DeletePrivateChannel?itemtype=7", {"channelId": gid}),
        ("POST 純body", "POST", f"{OB.BASE}/ting/DeletePrivateChannel", {"channelId": gid}),
        ("POST query", "POST", f"{OB.BASE}/ting/DeletePrivateChannel?channelId={gid}&itemtype=7", ""),
        ("DELETE body", "DELETE", f"{OB.BASE}/ting/DeletePrivateChannel?itemtype=7", {"channelId": gid}),
        ("DELETE query", "DELETE", f"{OB.BASE}/ting/DeletePrivateChannel?channelId={gid}&itemtype=7", ""),
    ]
    for name, m, u, d in shapes:
        try:
            r = OB.req(m, u, data=d, timeout=45)
            print(f"  del[{tag}/{name}]: {r.status_code} {(r.text or '')[:55]}", flush=True)
            if r.status_code == 200 and '"success":true' in (r.text or "").replace(" ", ""):
                time.sleep(3)
                return gid not in groups_snapshot()
        except Exception as ex:
            print(f"  del[{tag}/{name}] err {str(ex)[:50]}", flush=True)
    time.sleep(3)
    return gid not in groups_snapshot()


def main():
    OB.login()
    print("[p14] ═══ 1. 靜置讀 n（距 probe13 已數分鐘）═══", flush=True)
    print(f"  舊組 n={n_of()} | 測試組 n={n_of('e65f2190-ac43-4918-9b2d-36cd03af8ec4')}", flush=True)

    print("[p14] ═══ 2. 單補 C2＋異步提交追蹤 ═══", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
               data=[("groupId", GID), ("channelIds", C2)], timeout=60)
    print(f"  single C2: {r.status_code} {(r.text or '')[:50]}", flush=True)
    nmax = delayed_reads(GID)
    if nmax >= 2:
        print("[p14] ✓ C2 已實際入組（之前全是計數器延遲假象）——請用戶刷新驗證顯示", flush=True)
        return

    print("[p14] ═══ 3. 垃圾空組刪除矩陣 ═══", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/CreatePrivateChannel?itemtype=7",
               data={"name": "zz-del-p14", "thumb": "", "channelType": "3",
                     "description": "temp"}, timeout=45)
    print(f"  create: {r.status_code} {(r.text or '')[:70]}", flush=True)
    time.sleep(2.5)
    tid = next((k for k, v in groups_snapshot().items() if (v.get("Name") or "") == "zz-del-p14"), None)
    print(f"  垃圾組: {tid}", flush=True)
    del_works = False
    if tid:
        del_works = try_delete(tid, "p14")
        print(f"  垃圾組刪除成功: {del_works}", flush=True)

    if not del_works:
        print("[p14] 空組也刪不掉——刪除路線封死。舊組保持 C1 穩態，收工。", flush=True)
        return

    print("[p14] ═══ 4. 刪除路線開通 → 刪舊組（先清實列再刪）═══", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
               data=[("groupId", GID), ("channelIds", "")], timeout=60)
    time.sleep(3)
    print(f"  clear 舊組: {r.status_code} | n={n_of()}", flush=True)
    gone = try_delete(GID, "舊組")
    print(f"  舊組已刪: {gone}", flush=True)
    if not gone:
        print("[p14] 舊組刪不掉——回 C1 穩態收工", flush=True)
        OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
               data=[("groupId", GID), ("channelIds", C1)], timeout=60)
        return

    print("[p14] ═══ 5. 全新組重建（官方名＋封面＋簡介）═══", flush=True)
    art = OB.feed_channel_art()
    fid = OB.upload_thumb(art) if art else ""
    print(f"  封面 fid: {fid or '(無)'}", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/CreatePrivateChannel?itemtype=7",
               data={"name": NAME, "thumb": fid or "", "channelType": "3",
                     "description": DESC}, timeout=45)
    print(f"  create: {r.status_code} {(r.text or '')[:80]}", flush=True)
    time.sleep(3)
    ng = next((k for k, v in groups_snapshot().items()
               if (v.get("Name") or "") == NAME), None)
    print(f"  新組 gid: {ng}", flush=True)
    if not ng:
        print("[p14] 新組未現身——C1 需手動重綁，收工", flush=True)
        return
    for tag, cid in (("C1", C1), ("C2", C2)):
        rr = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
                    data=[("groupId", ng), ("channelIds", cid)], timeout=60)
        time.sleep(3)
        print(f"  add {tag}: {rr.status_code} {(rr.text or '')[:50]} | n={n_of(ng)}", flush=True)
    nfin = delayed_reads(ng)
    print(f"[p14] 新組終值 n={nfin}", flush=True)
    if nfin < 2:
        print("  未達 2——狀態保留診斷", flush=True)
    else:
        print("[p14] ✓✓✓ 全新組 n=2——錨定/帳本待沙盒端收尾", flush=True)
    print("[p14] done", flush=True)


if __name__ == "__main__":
    main()
