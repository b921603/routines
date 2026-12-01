#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe13.py — 細粒度修復：每個操作後立即快照 n，找出真正能把 C2
送進組的形狀。步驟：① 單補 C2 ② 批量單id[C2] ③ 批量[C1,C2] 重試 ④ 清空→批量
⑤ 最後防護：確保 C1 在冊。全程單頻可恢復，最壞退回 n=1 C1 在冊態。"""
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


def n():
    return (groups_snapshot().get(GID) or {}).get("TotalMediaCount")


def add(data, tag):
    r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup", data=data, timeout=60)
    time.sleep(3)
    print(f"  [{tag}] {r.status_code} {(r.text or '')[:55]} | n={n()}", flush=True)
    return n()


def main():
    OB.login()
    print(f"[p13] 起始 n={n()}", flush=True)

    print("[p13] ═══ 1. 單補 C2 ═══", flush=True)
    if add([("groupId", GID), ("channelIds", C2)], "single C2") == 2:
        print("[p13] ✓✓✓ C2 單補成功 n=2", flush=True)
        return

    print("[p13] ═══ 2. 批量單id [C2]（delete+insert 假說）═══", flush=True)
    if add([("groupId", GID), ("channelIds", C2)], "batch[C2]") == 2:
        print("[p13] ✓✓✓ 批量單id 成功 n=2", flush=True)
        return

    print("[p13] ═══ 3. 批量 [C1,C2] 重試（probe10 勝利形狀）═══", flush=True)
    nv = add([("groupId", GID), ("channelIds", f"{C1},{C2}")], "batch[C1,C2]")
    if nv == 2:
        print("[p13] ✓✓✓ 批量重試成功 n=2", flush=True)
        return
    if nv == 0:
        print("  n=0 → 防護：單補 C1", flush=True)
        add([("groupId", GID), ("channelIds", C1)], "restore C1")

    print("[p13] ═══ 4. 清空→批量[C1,C2]→單補缺 ═══", flush=True)
    add([("groupId", GID), ("channelIds", "")], "clear")
    nv = add([("groupId", GID), ("channelIds", f"{C1},{C2}")], "batch after clear")
    if nv < 1:
        add([("groupId", GID), ("channelIds", C1)], "single C1")
    if (n() or 0) < 2:
        add([("groupId", GID), ("channelIds", C2)], "single C2")

    print("[p13] ═══ 5. 終態＋防護 ═══", flush=True)
    fin = n()
    if (fin or 0) == 0:
        add([("groupId", GID), ("channelIds", C1)], "final restore C1")
        fin = n()
    print(f"[p13] 終態 n={fin}（目標 2；n=1 = C1 在冊穩態）", flush=True)
    print("[p13] done", flush=True)


if __name__ == "__main__":
    main()
