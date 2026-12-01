#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe26.py — 網頁端原版形狀決戰（probe25 JS 逆向結果）：
Remove：POST /ting/RemoveChannelsToPrivateGroup {groupId, channelIds 重複鍵}
Add：   POST /ting/AddChannelsToPrivateGroup  {groupId, channelIds 重複鍵}（jQuery 陣列序列化）
① Remove C1（驗證 Remove 有效性）② Add [C1,C2] 重複鍵一次綁 ③ 驗證 n=2 ④ 失敗防護"""
import os, sys, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

GID = "03e9492a-7706-47ac-9761-5aff8c171609"
C1 = "372fa0de-b091-4d19-89f8-571e3b33b546"
C2 = "63de2485-3726-4b37-be23-9bb835d4e20f"


def snap():
    for _ in range(4):
        r = OB.req("POST", f"{OB.BASE}/ting/GetPrivateGroups?withDefault=false", data="", timeout=40)
        try:
            return {x.get("Id"): x for x in (r.json().get("channelList", {}).get("UploadedChannels") or [])}
        except Exception:
            time.sleep(20)
    return {}


def n_of(gid=GID):
    return ((snap().get(gid) or {}).get("TotalMediaCount") or 0)


def delayed(marks=(3, 10, 25, 50)):
    out, prev, mx = [], 0, 0
    for t in marks:
        time.sleep(t - prev)
        prev = t
        v = n_of()
        out.append((t, v))
        mx = max(mx, v)
    print(f"  延遲讀: {out}", flush=True)
    return mx


def main():
    OB.login()
    print(f"[p26] 起始 n={n_of()}", flush=True)

    print("[p26] ═══ 1. Remove C1（網頁端 Remove 端點首驗）═══", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/RemoveChannelsToPrivateGroup",
               data=[("groupId", GID), ("channelIds", C1)], timeout=60)
    print(f"  remove C1: {r.status_code} {(r.text or '')[:60]}", flush=True)
    n0 = delayed()
    if n0 == 0:
        print("  ✓ Remove 有效（n→0）——幽靈清道夫到手", flush=True)
    else:
        print(f"  Remove 未變動 n（n={n0}）——繼續", flush=True)

    print("[p26] ═══ 2. Add [C1,C2] 重複鍵（jQuery 原版形狀）═══", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
               data=[("groupId", GID), ("channelIds", C1), ("channelIds", C2)], timeout=60)
    print(f"  add×2: {r.status_code} {(r.text or '')[:60]}", flush=True)
    n1 = delayed()
    if n1 >= 2:
        print(f"[p26] ✓✓✓✓ 網頁端形狀成功！n=2——C1+C2 全員到齊！", flush=True)
        print("[p26] FINAL: gid=03e9492a n=2", flush=True)
        return

    print("[p26] ═══ 3. 防護＋重試矩陣 ═══", flush=True)
    if n1 == 0:
        r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
                   data=[("groupId", GID), ("channelIds", C1)], timeout=60)
        print(f"  restore C1: {r.status_code} | n={delayed((3, 10))}", flush=True)
    if n_of() < 2:
        r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
                   data=[("groupId", GID), ("channelIds", C2)], timeout=60)
        print(f"  single C2: {r.status_code} {(r.text or '')[:50]}", flush=True)
        n2 = delayed()
        if n2 >= 2:
            print(f"[p26] ✓✓✓ Remove 後單補 C2 成功！n=2", flush=True)
            return
    print(f"[p26] 終態 n={n_of()}（詳情見上方）", flush=True)
    print("[p26] done", flush=True)


if __name__ == "__main__":
    main()
