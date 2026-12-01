#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe7.py — 決策樹修復（probe6 教訓：type-2 組也正常裝頻道；
唯一異常＝C2 本體 type 3）。步驟：
① C2 type 翻轉 3→0（UpdatePrivateChannel?itemtype=1+channelType）
② 全新測試組 zz-bindtest-p7 → add C2 → 分離「C2 中毒」vs「幽靈列鎖」
③ 成功→ add 回真組（n=2 即修復，刪測試組）；④ 失敗→ 全新組遷移線。"""
import os, sys, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

GID = "0b0a37b9-7dcb-468d-a9f2-09469232f355"
C1 = "372fa0de-b091-4d19-89f8-571e3b33b546"
C2 = "63de2485-3726-4b37-be23-9bb835d4e20f"
NAME = "On Being with Krista Tippett"


def groups_snapshot():
    g = (OB.req("POST", f"{OB.BASE}/ting/GetPrivateGroups?withDefault=false",
                data="", timeout=40).json()
         .get("channelList", {}).get("UploadedChannels") or [])
    return {x.get("Id"): x for x in g}


def ch_roster():
    r = OB.req("POST", f"{OB.BASE}/ting/GetPrivateChannels?withDefault=false", data="", timeout=45)
    try:
        return {x.get("Id"): x for x in (r.json().get("channelList", {}).get("UploadedChannels") or [])}
    except Exception:
        return {}


def add(cid, gid):
    return OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
                  data=[("groupId", gid), ("channelIds", cid)], timeout=60)


def main():
    OB.login()
    print("[p7] ═══ 0. 現況 ═══", flush=True)
    g0 = groups_snapshot(); r0 = ch_roster()
    print(f"  真組: type={(g0.get(GID) or {}).get('ChannelType')} n={(g0.get(GID) or {}).get('TotalMediaCount')} | C2 type={(r0.get(C2) or {}).get('ChannelType')}", flush=True)

    print("[p7] ═══ 1. C2 type 翻轉 3→0 ═══", flush=True)
    c2 = r0.get(C2) or {}
    r = OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=1",
               data={"channelId": C2, "name": c2.get("Name") or "",
                     "description": c2.get("Description") or "", "channelType": "0"}, timeout=60)
    print(f"  flip C2: {r.status_code} {(r.text or '')[:70]}", flush=True)
    time.sleep(2.5)
    t = (ch_roster().get(C2) or {}).get("ChannelType")
    print(f"  C2 type → {t}", flush=True)

    print("[p7] ═══ 2. 全新測試組試綁 ═══", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/CreatePrivateChannel?itemtype=7",
               data={"name": "zz-bindtest-p7", "thumb": "", "channelType": "3",
                     "description": "temp"}, timeout=45)
    print(f"  create: {r.status_code} {(r.text or '')[:80]}", flush=True)
    time.sleep(2.5)
    g1 = groups_snapshot()
    tid = None
    for k, v in g1.items():
        if (v.get("Name") or "") == "zz-bindtest-p7":
            tid = k
    print(f"  測試組 gid: {tid}", flush=True)
    ok_test = False
    if tid:
        r2 = add(C2, tid)
        time.sleep(2.5)
        g2 = groups_snapshot()
        nt = (g2.get(tid) or {}).get("TotalMediaCount")
        print(f"  add C2→測試組: {r2.status_code} {(r2.text or '')[:50]} | n={nt}", flush=True)
        ok_test = (nt or 0) >= 1

    if ok_test:
        print("[p7] ═══ 3. C2 可綁！→ add 回真組 ═══", flush=True)
        r3 = add(C2, GID)
        time.sleep(2.5)
        g3 = groups_snapshot()
        n = (g3.get(GID) or {}).get("TotalMediaCount")
        print(f"  add C2→真組: {r3.status_code} {(r3.text or '')[:50]} | n={n}", flush=True)
        if (n or 0) >= 2:
            print("[p7] ✓✓✓ 修復達成：真組 n=2（C1+C2）", flush=True)
            if tid:
                rd = OB.req("POST", f"{OB.BASE}/ting/DeletePrivateChannel?itemtype=7",
                            data={"channelId": tid}, timeout=45)
                print(f"  刪測試組: {rd.status_code} {(rd.text or '')[:50]}", flush=True)
        else:
            print("  真組仍拒——幽靈列鎖定真組 → 建議遷移線（下輪）", flush=True)
    else:
        print("[p7] C2 連全新組都拒——type 翻轉無效", flush=True)
        rr = OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=1",
                    data={"channelId": C2, "name": c2.get("Name") or "",
                          "description": c2.get("Description") or "", "channelType": "3"}, timeout=60)
        print(f"  C2 type 回復 3: {rr.status_code}", flush=True)
    print("[p7] done", flush=True)


if __name__ == "__main__":
    main()
