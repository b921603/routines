#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe4.py — fid 翻轉修復（probe3 教訓：thumb 欄位吃 fid 不吃 URL）。
① feed art → UploadTingFile → fid ② UpdatePrivateChannel?itemtype=7（channelType=3+thumb=fid）
③ 驗證 type ④ add C2 → count ⑤ 補 C1/縮圖復原。"""
import os, sys, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

GID = "0b0a37b9-7dcb-468d-a9f2-09469232f355"
C1 = "372fa0de-b091-4d19-89f8-571e3b33b546"
C2 = "63de2485-3726-4b37-be23-9bb835d4e20f"


def groups_snapshot():
    g = (OB.req("POST", f"{OB.BASE}/ting/GetPrivateGroups?withDefault=false",
                data="", timeout=40).json()
         .get("channelList", {}).get("UploadedChannels") or [])
    return {x.get("Id"): x for x in g}


def main():
    OB.login()
    g0 = groups_snapshot()
    grp = g0.get(GID) or {}
    print(f"[p4] 現值: type={grp.get('ChannelType')} n={grp.get('TotalMediaCount')}", flush=True)
    print("[p4] ═══ 1. art→fid ═══", flush=True)
    art = OB.feed_channel_art()
    fid = OB.upload_thumb(art) if art else None
    print(f"  fid: {fid}", flush=True)
    if not fid:
        print("  art/fid 不可得——本輪中止（下輪再試）", flush=True)
        return
    print("[p4] ═══ 2. 翻轉（thumb=fid, channelType=3）═══", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=7",
               data={"channelId": GID, "name": grp.get("Name") or "On Being with Krista Tippett",
                     "channelType": "3", "description": grp.get("Description") or "",
                     "thumb": fid}, timeout=60)
    print(f"  flip: {r.status_code} {(r.text or '')[:90]}", flush=True)
    time.sleep(2.5)
    g1 = groups_snapshot()
    grp1 = g1.get(GID) or {}
    print(f"  after: type={grp1.get('ChannelType')} n={grp1.get('TotalMediaCount')} thumb={len(grp1.get('Thumb') or '')}ch", flush=True)
    if str(grp1.get("ChannelType")) == "3":
        print("[p4] ═══ 3. type=3 達成 → 重綁 ═══", flush=True)
        for tag, cid in (("C2", C2), ("C1", C1)):
            r2 = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
                        data=[("groupId", GID), ("channelIds", cid)], timeout=60)
            time.sleep(2.5)
            g2 = groups_snapshot()
            n = (g2.get(GID) or {}).get("TotalMediaCount")
            print(f"  add {tag}: {r2.status_code} {(r2.text or '')[:50]} | n→{n}", flush=True)
            if (n or 0) >= 2:
                break
    g3 = groups_snapshot()
    fin = g3.get(GID) or {}
    print(f"[p4] 終值: type={fin.get('ChannelType')} n={fin.get('TotalMediaCount')} thumb={len(fin.get('Thumb') or '')}ch", flush=True)
    if not (fin.get("Thumb") or ""):
        print("  縮圖流失 → art fid 復原", flush=True)
        art2 = OB.feed_channel_art()
        fid2 = OB.upload_thumb(art2) if art2 else None
        if fid2:
            OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=7",
                   data={"channelId": GID, "name": fin.get("Name") or "",
                         "channelType": str(fin.get("ChannelType") or "3"),
                         "description": fin.get("Description") or "", "thumb": fid2}, timeout=60)
            print("  thumb 復原 POST 已送", flush=True)
    print("[p4] done", flush=True)


if __name__ == "__main__":
    main()
