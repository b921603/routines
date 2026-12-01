#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe2.py — 分組成員名冊真相探針（11-30 用戶回報：
分組頁徽章「2個」但列表只見 001-100；App 端也只有 1-100）。
① 全欄位 dump 兩個頻道物件（找分組歸屬欄位）
② GetPrivateMedias?channelId={gid}（分組頁可能用這個渲染成員）
③ 重加 63de2485（101-200）→ 對比 count 與名冊變化（幽靈成員修復嘗試）
"""
import os, sys, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

GID = "0b0a37b9-7dcb-468d-a9f2-09469232f355"
C1 = "372fa0de-b091-4d19-89f8-571e3b33b546"   # 001-100
C2 = "63de2485-3726-4b37-be23-9bb835d4e20f"   # 101-200


def groups_snapshot():
    g = (OB.req("POST", f"{OB.BASE}/ting/GetPrivateGroups?withDefault=false",
                data="", timeout=40).json()
         .get("channelList", {}).get("UploadedChannels") or [])
    return {x.get("Id"): x for x in g}


def main():
    OB.login()
    print("[p2] ═══ 1. 頻道物件全欄位（找分組歸屬欄位）═══", flush=True)
    chs = (OB.req("GET", f"{OB.BASE}/ting/GetPrivateChannels", timeout=45).json()
           .get("channelList", {}).get("UploadedChannels") or [])
    for c in chs:
        if c.get("Id") in (C1, C2):
            print(f"  CH {c.get('Name')!r}:", json.dumps(c, ensure_ascii=False)[:1500], flush=True)

    print("[p2] ═══ 2. 分組頁渲染源候選 ═══", flush=True)
    for tag, url, data in [
        ("GetPrivateMedias?channelId=gid", f"{OB.BASE}/ting/GetPrivateMedias?sortby=0&page=0&channelId={GID}", None),
        ("GetPrivateChannels?groupId=gid", f"{OB.BASE}/ting/GetPrivateChannels?groupId={GID}", None),
    ]:
        try:
            r = OB.req("GET", url, timeout=45)
            boxes = len(r.text.split('<div class="dragBox">')) - 1
            names = [x[:40] for x in __import__("re").split(r'rl-title"[^>]*title="([^"]*)"', r.text)[1::2]][:8]
            print(f"  [{tag}] {r.status_code} dragBox={boxes} titles={names}", flush=True)
        except Exception as ex:
            print(f"  [{tag}] err {str(ex)[:80]}", flush=True)

    g0 = groups_snapshot()
    n0 = (g0.get(GID) or {}).get("TotalMediaCount")
    print(f"[p2] ═══ 3. 從乾淨狀態正式綁入 101-200（前 n={n0}）═══", flush=True)
    for attempt in (1, 2):
        r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
                   data=[("groupId", GID), ("channelIds", C2)], timeout=60)
        time.sleep(2.5)
        g1 = groups_snapshot()
        n1 = (g1.get(GID) or {}).get("TotalMediaCount")
        print(f"  add#{attempt}: {r.status_code} {(r.text or '')[:60]} | n→{n1}", flush=True)
        if (n1 or 0) > (n0 or 0):
            break
    # 名冊複查（GetPrivateMedias 路徑）
    try:
        r2 = OB.req("GET", f"{OB.BASE}/ting/GetPrivateMedias?sortby=0&page=0&channelId={GID}", timeout=45)
        names = __import__("re").split(r'rl-title"[^>]*title="([^"]*)"', r2.text)[1::2]
        print(f"  名冊 titles: {[x[:36] for x in names[:8]]}", flush=True)
    except Exception as ex:
        print(f"  名冊複查 err {str(ex)[:60]}", flush=True)
    print("[p2] done", flush=True)


if __name__ == "__main__":
    main()
