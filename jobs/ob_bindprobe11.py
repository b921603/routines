#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe11.py — 收官：① 全景驗證舊組 n=2＋在冊旁證 ② 清空並刪除垃圾測試組
③ 錨定檔校準回真組。"""
import os, sys, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

OLD_GID = "0b0a37b9-7dcb-468d-a9f2-09469232f355"
TEST_GID = "e65f2190-ac43-4918-9b2d-36cd03af8ec4"
C1 = "372fa0de-b091-4d19-89f8-571e3b33b546"
C2 = "63de2485-3726-4b37-be23-9bb835d4e20f"
ANCHOR = os.path.join(OB.TRAIL, "ob_group.json")


def groups_snapshot():
    g = (OB.req("POST", f"{OB.BASE}/ting/GetPrivateGroups?withDefault=false",
                data="", timeout=40).json()
         .get("channelList", {}).get("UploadedChannels") or [])
    return {x.get("Id"): x for x in g}


def main():
    OB.login()
    print("[p11] ═══ 1. 全景驗證 ═══", flush=True)
    gs = groups_snapshot()
    for k, v in gs.items():
        print(f"  GRP {k[:8]} name={v.get('Name')!r} type={v.get('ChannelType')} n={v.get('TotalMediaCount')}", flush=True)
    n = (gs.get(OLD_GID) or {}).get("TotalMediaCount")
    print(f"  舊組 n={n}", flush=True)

    print("[p11] ═══ 2. 在冊旁證（單獨 add 應被拒）═══", flush=True)
    for tag, cid in (("C1", C1), ("C2", C2)):
        r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
                   data=[("groupId", OLD_GID), ("channelIds", cid)], timeout=60)
        print(f"  add {tag} 單獨: {r.status_code} {(r.text or '')[:60]}", flush=True)
        time.sleep(2)
    n2 = (groups_snapshot().get(OLD_GID) or {}).get("TotalMediaCount")
    print(f"  舊組 n 仍={n2}", flush=True)

    print("[p11] ═══ 3. 垃圾測試組清理 ═══", flush=True)
    if TEST_GID in groups_snapshot():
        # 先試整批重建為空/無效 → 讓它變空組
        for tag, data in [
            ("空串", [("groupId", TEST_GID), ("channelIds", "")]),
            ("假uuid", [("groupId", TEST_GID), ("channelIds", "00000000-0000-0000-0000-000000000000")]),
        ]:
            r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup", data=data, timeout=60)
            time.sleep(2)
            nn = (groups_snapshot().get(TEST_GID) or {}).get("TotalMediaCount")
            print(f"  清空[{tag}]: {r.status_code} {(r.text or '')[:50]} | n={nn}", flush=True)
            if nn == 0:
                break
        deleted = False
        for tag, method, url, data in [
            ("POST itemtype7 body", "POST", f"{OB.BASE}/ting/DeletePrivateChannel?itemtype=7", {"channelId": TEST_GID}),
            ("DELETE query", "DELETE", f"{OB.BASE}/ting/DeletePrivateChannel?channelId={TEST_GID}&itemtype=7", ""),
        ]:
            try:
                rd = OB.req(method, url, data=data, timeout=45)
                print(f"  del[{tag}]: {rd.status_code} {(rd.text or '')[:60]}", flush=True)
                if rd.status_code == 200 and '"success":true' in (rd.text or "").replace(" ", ""):
                    deleted = True
                    break
            except Exception as ex:
                print(f"  del[{tag}] err: {str(ex)[:60]}", flush=True)
        time.sleep(3)
        gone = TEST_GID not in groups_snapshot()
        print(f"  測試組消失: {gone} (API刪除={deleted})", flush=True)
        if not gone:
            print("  → 測試組留待 App 端手動刪除", flush=True)
    else:
        print("  測試組已不在", flush=True)

    print("[p11] ═══ 4. 錨定校準 ═══", flush=True)
    OB.wj(ANCHOR, {"gid": OLD_GID, "name": "On Being with Krista Tippett",
                   "at": time.strftime("%F %T"),
                   "note": "ghost row healed via batch channelIds rebuild (probe10); gid unchanged"})
    print(f"  anchor → {OLD_GID[:8]}", flush=True)
    print("[p11] done", flush=True)


if __name__ == "__main__":
    main()
