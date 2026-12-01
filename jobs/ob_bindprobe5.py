#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe5.py — 終局修復（probe4 教訓：type-3 翻轉成功但 C2 仍被拒＝
T8 幽靈半成員鎖）。兩段式：
① 清除嘗試：RemoveChannelsFromPrivateGroup 形狀探險（對 C2）
② 若仍拒：全新建組（type 3＋art 封面＋同名）→ add C1+C2 → 驗 count=2
   → 錨定檔 trail/ob_group.json 切換到新 gid（管線自動跟隨）。
"""
import os, sys, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

OLD_GID = "0b0a37b9-7dcb-468d-a9f2-09469232f355"
C1 = "372fa0de-b091-4d19-89f8-571e3b33b546"
C2 = "63de2485-3726-4b37-be23-9bb835d4e20f"
NAME = "On Being with Krista Tippett"
ANCHOR = os.path.join(OB.TRAIL, "ob_group.json")


def groups_snapshot():
    g = (OB.req("POST", f"{OB.BASE}/ting/GetPrivateGroups?withDefault=false",
                data="", timeout=40).json()
         .get("channelList", {}).get("UploadedChannels") or [])
    return {x.get("Id"): x for x in g}


def add(cid, gid):
    return OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
                  data=[("groupId", gid), ("channelIds", cid)], timeout=60)


def main():
    OB.login()
    g0 = groups_snapshot()
    grp = g0.get(OLD_GID) or {}
    desc = grp.get("Description") or OB.CH_DESC
    print(f"[p5] 舊組: type={grp.get('ChannelType')} n={grp.get('TotalMediaCount')}", flush=True)

    print("[p5] ═══ 1. C2 清除嘗試（形狀探險）═══", flush=True)
    removed = False
    for tag, url, data in [
        ("RemoveChannels(複數)", f"{OB.BASE}/ting/RemoveChannelsFromPrivateGroup",
         [("groupId", OLD_GID), ("channelIds", C2)]),
        ("RemoveChannel(單數)", f"{OB.BASE}/ting/RemoveChannelFromPrivateGroup",
         [("groupId", OLD_GID), ("channelId", C2)]),
    ]:
        try:
            r = OB.req("POST", url, data=data, timeout=45)
            print(f"  [{tag}] {r.status_code} {(r.text or '')[:70]}", flush=True)
            if r.status_code == 200 and '"success":true' in (r.text or "").replace(" ", ""):
                removed = True
                break
        except Exception as ex:
            print(f"  [{tag}] err {str(ex)[:70]}", flush=True)
    time.sleep(2)
    g1 = groups_snapshot()
    n1 = (g1.get(OLD_GID) or {}).get("TotalMediaCount")
    print(f"  清除後舊組 n={n1}", flush=True)
    r2 = add(C2, OLD_GID)
    time.sleep(2.5)
    g2 = groups_snapshot()
    n2 = (g2.get(OLD_GID) or {}).get("TotalMediaCount")
    print(f"  re-add C2: {r2.status_code} {(r2.text or '')[:50]} | n={n2}", flush=True)
    if (n2 or 0) >= 2:
        print("[p5] ✓✓✓ 舊組修復成功（n=2）——錨定不變", flush=True)
        return

    print("[p5] ═══ 2. 全新組重建（type 3＋封面）═══", flush=True)
    art = OB.feed_channel_art()
    fid = OB.upload_thumb(art) if art else ""
    print(f"  封面 fid: {fid or '(無——空 thumb 建立）'}", flush=True)
    r3 = OB.req("POST", f"{OB.BASE}/ting/CreatePrivateChannel?itemtype=7",
                data={"name": NAME, "thumb": fid or "", "channelType": "3",
                      "description": desc}, timeout=45)
    print(f"  create: {r3.status_code} {(r3.text or '')[:70]}", flush=True)
    time.sleep(2.5)
    g3 = groups_snapshot()
    # 找最新建立的同名組（排除舊 gid）
    cands = [(v.get("TotalMediaCount"), k, v) for k, v in g3.items()
             if (v.get("Name") or "") == NAME and k != OLD_GID]
    if not cands:
        print("  新組未現身——abort（下輪重試）", flush=True)
        return
    cands.sort(key=lambda x: -(x[0] or 0))
    new_gid = cands[0][1]
    print(f"  新組 gid: {new_gid}", flush=True)
    for tag, cid in (("C1", C1), ("C2", C2)):
        r4 = add(cid, new_gid)
        time.sleep(2.5)
        g4 = groups_snapshot()
        n = (g4.get(new_gid) or {}).get("TotalMediaCount")
        print(f"  add {tag}: {r4.status_code} {(r4.text or '')[:50]} | 新組 n→{n}", flush=True)
    g5 = groups_snapshot()
    nfin = (g5.get(new_gid) or {}).get("TotalMediaCount")
    tp = (g5.get(new_gid) or {}).get("ChannelType")
    print(f"[p5] 新組終值: gid={new_gid} type={tp} n={nfin}", flush=True)
    if (nfin or 0) >= 2:
        OB.wj(ANCHOR, {"gid": new_gid, "name": NAME, "at": time.strftime("%F %T"),
                       "note": "rebuilt type-3 group after T8 phantom lock; old group pending manual delete"})
        # binds 帳本重置（兩頻都在新組）
        OB.wj(OB.BINDS, sorted([C1, C2]))
        print("[p5] ✓✓✓ 新組建成 n=2——錨定檔已切換、binds 已同步。舊組請手動刪除。", flush=True)
    else:
        print("[p5] 新組綁定未達 2——狀態保留供診斷", flush=True)


if __name__ == "__main__":
    main()
