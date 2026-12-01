#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe10.py — 最後廉價實驗批。
① 批量修復舊組：AddChannels 逗號串 / 重複鍵 / Update?itemtype=7 帶 channelIds（整批重建假說）
② 刪除情報：垃圾空組 zz-del-p10 → 五形狀刪除矩陣（含 DELETE 動詞）
全程不動名稱、不動兩個正組。"""
import os, sys, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

OLD_GID = "0b0a37b9-7dcb-468d-a9f2-09469232f355"
TEST_GID = "e65f2190-ac43-4918-9b2d-36cd03af8ec4"
C1 = "372fa0de-b091-4d19-89f8-571e3b33b546"
C2 = "63de2485-3726-4b37-be23-9bb835d4e20f"


def groups_snapshot():
    g = (OB.req("POST", f"{OB.BASE}/ting/GetPrivateGroups?withDefault=false",
                data="", timeout=40).json()
         .get("channelList", {}).get("UploadedChannels") or [])
    return {x.get("Id"): x for x in g}


def n_of(gs, gid):
    return (gs.get(gid) or {}).get("TotalMediaCount")


def main():
    OB.login()
    gs = groups_snapshot()
    print(f"[p10] 現況: 舊組 n={n_of(gs, OLD_GID)} | 測試組 n={n_of(gs, TEST_GID)}", flush=True)

    print("[p10] ═══ 1. 批量修復舊組（三形狀）═══", flush=True)
    for tag, data in [
        ("逗號串", [("groupId", OLD_GID), ("channelIds", f"{C1},{C2}")]),
        ("重複鍵", [("groupId", OLD_GID), ("channelIds", C1), ("channelIds", C2)]),
    ]:
        r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup", data=data, timeout=60)
        time.sleep(2.5)
        n = n_of(groups_snapshot(), OLD_GID)
        print(f"  [{tag}]: {r.status_code} {(r.text or '')[:60]} | n={n}", flush=True)
        if (n or 0) >= 2:
            print("[p10] ✓✓✓ 舊組批量修復成功！", flush=True)
            return
    r = OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=7",
               data={"channelId": OLD_GID, "name": "On Being with Krista Tippett",
                     "channelType": "3",
                     "description": "動盪的年代，怎樣活得清醒而溫柔？（probe10 batch-heal 嘗試）",
                     "channelIds": f"{C1},{C2}"}, timeout=60)
    time.sleep(2.5)
    n = n_of(groups_snapshot(), OLD_GID)
    print(f"  [upd+channelIds]: {r.status_code} {(r.text or '')[:60]} | n={n}", flush=True)
    if (n or 0) >= 2:
        print("[p10] ✓✓✓ 舊組批量修復成功！", flush=True)
        return

    print("[p10] ═══ 2. 刪除情報（垃圾空組）═══", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/CreatePrivateChannel?itemtype=7",
               data={"name": "zz-del-p10", "thumb": "", "channelType": "3",
                     "description": "temp"}, timeout=45)
    print(f"  create: {r.status_code} {(r.text or '')[:70]}", flush=True)
    time.sleep(2.5)
    gs = groups_snapshot()
    tid = next((k for k, v in gs.items() if (v.get("Name") or "") == "zz-del-p10"), None)
    print(f"  垃圾組: {tid}", flush=True)
    if tid:
        for tag, method, url, data in [
            ("POST itemtype7 body", "POST", f"{OB.BASE}/ting/DeletePrivateChannel?itemtype=7", {"channelId": tid}),
            ("POST 純body", "POST", f"{OB.BASE}/ting/DeletePrivateChannel", {"channelId": tid}),
            ("POST query", "POST", f"{OB.BASE}/ting/DeletePrivateChannel?channelId={tid}&itemtype=7", ""),
            ("DELETE body", "DELETE", f"{OB.BASE}/ting/DeletePrivateChannel?itemtype=7", {"channelId": tid}),
            ("DELETE query", "DELETE", f"{OB.BASE}/ting/DeletePrivateChannel?channelId={tid}&itemtype=7", ""),
        ]:
            try:
                rd = OB.req(method, url, data=data, timeout=45)
                print(f"  del[{tag}]: {rd.status_code} {(rd.text or '')[:60]}", flush=True)
                if rd.status_code == 200 and '"success":true' in (rd.text or "").replace(" ", ""):
                    break
            except Exception as ex:
                print(f"  del[{tag}] err: {str(ex)[:60]}", flush=True)
        time.sleep(3)
        gone = tid not in groups_snapshot()
        print(f"  垃圾組消失: {gone}", flush=True)
    print("[p10] done", flush=True)


if __name__ == "__main__":
    main()
