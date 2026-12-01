#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe3.py — 分組 type 翻轉修復（11-30 根因：自建分組 channelType=2
拒收 type-3 頻道（101-200）→ success:false；TFF 分組 type=3 可裝 9 頻實證）。
① dump 分組現值 → ② UpdatePrivateChannel?itemtype=7 翻轉 type 2→3（同名同描述同圖）
→ ③ 驗證 → ④ 重綁 C1/C2 → ⑤ count 終值。"""
import os, sys, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

GID = "0b0a37b9-7dcb-468d-a9f2-09469232f355"
C1 = "372fa0de-b091-4d19-89f8-571e3b33b546"   # 001-100 (type 0)
C2 = "63de2485-3726-4b37-be23-9bb835d4e20f"   # 101-200 (type 3)


def groups_snapshot():
    g = (OB.req("POST", f"{OB.BASE}/ting/GetPrivateGroups?withDefault=false",
                data="", timeout=40).json()
         .get("channelList", {}).get("UploadedChannels") or [])
    return {x.get("Id"): x for x in g}


def main():
    OB.login()
    g0 = groups_snapshot()
    grp = g0.get(GID) or {}
    print(f"[p3] 分組現值: type={grp.get('ChannelType')} n={grp.get('TotalMediaCount')} "
          f"thumb={len(grp.get('Thumb') or '')}ch desc={len(grp.get('Description') or '')}ch", flush=True)
    print("[p3] ═══ 1. type 翻轉 2→3 ═══", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=7",
               data={"channelId": GID, "name": grp.get("Name") or "On Being with Krista Tippett",
                     "channelType": "3", "description": grp.get("Description") or "",
                     "thumb": grp.get("Thumb") or ""}, timeout=60)
    print(f"  flip: {r.status_code} {(r.text or '')[:80]}", flush=True)
    time.sleep(2.5)
    g1 = groups_snapshot()
    grp1 = g1.get(GID) or {}
    print(f"  after: type={grp1.get('ChannelType')} n={grp1.get('TotalMediaCount')} "
          f"thumb={len(grp1.get('Thumb') or '')}ch", flush=True)
    print("[p3] ═══ 2. 重綁雙頻 ═══", flush=True)
    for tag, cid in (("C1 001-100", C1), ("C2 101-200", C2)):
        r2 = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
                    data=[("groupId", GID), ("channelIds", cid)], timeout=60)
        time.sleep(2.5)
        g2 = groups_snapshot()
        n = (g2.get(GID) or {}).get("TotalMediaCount")
        print(f"  add {tag}: {r2.status_code} {(r2.text or '')[:50]} | n→{n}", flush=True)
    g3 = groups_snapshot()
    fin = g3.get(GID) or {}
    print(f"[p3] 終值: type={fin.get('ChannelType')} n={fin.get('TotalMediaCount')} "
          f"thumb={len(fin.get('Thumb') or '')}ch", flush=True)
    print("[p3] done", flush=True)


if __name__ == "__main__":
    main()
