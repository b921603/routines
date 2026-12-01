#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe22.py — 冷卻時間假說終驗。
① 刪幽靈槽組 ② 全新組（官方名+封面+簡介+type3）③ add C1（第一席）
④ sleep 15 分 ⑤ add C2 → n=2？⑥ 未達→再等 10 分重試一次 ⑦ 快照＋gid 供錨定。"""
import os, sys, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

CURSED = "568facb6-8c4b-48e8-a7c3-aea51821fed4"
C1 = "372fa0de-b091-4d19-89f8-571e3b33b546"
C2 = "63de2485-3726-4b37-be23-9bb835d4e20f"
NAME = "On Being with Krista Tippett"
DESC = ("動盪的年代，怎樣活得清醒而溫柔？\n\n"
        "每週一場慢訪談：詩人、科學家、神學家、社會運動者，圍繞信仰、科學、修復與意義長談。"
        "Krista Tippett 主持超過二十年，從 Mary Oliver 到這個時代最安靜也最重要的聲音。\n\n"
        "完整存檔，逐集附逐字稿字幕：邊聽邊跟，複習時直接跳到想重聽的那一段。持續更新中。\n\n"
        "不必從第一集聽起——挑一個你此刻需要的問題進場就好。")


def snap():
    for _ in range(4):
        r = OB.req("POST", f"{OB.BASE}/ting/GetPrivateGroups?withDefault=false", data="", timeout=40)
        try:
            return {x.get("Id"): x for x in (r.json().get("channelList", {}).get("UploadedChannels") or [])}
        except Exception:
            time.sleep(20)
    return {}


def delayed(gid, marks=(3, 10, 25, 50, 90)):
    out, prev, mx = [], 0, 0
    for t in marks:
        time.sleep(t - prev)
        prev = t
        v = ((snap().get(gid) or {}).get("TotalMediaCount") or 0)
        out.append((t, v))
        mx = max(mx, v)
    print(f"  延遲讀: {out}", flush=True)
    return mx


def main():
    OB.login()
    print("[p22] ═══ 1. 刪幽靈槽組 ═══", flush=True)
    rd = OB.req("POST", f"{OB.BASE}/ting/DeletePrivateGroup", data={"groupId": CURSED}, timeout=45)
    print(f"  del: {rd.status_code} {(rd.text or '')[:50]}", flush=True)
    time.sleep(3)

    print("[p22] ═══ 2. 全新組（官方名）═══", flush=True)
    art = OB.feed_channel_art()
    fid = OB.upload_thumb(art) if art else ""
    r = OB.req("POST", f"{OB.BASE}/ting/CreatePrivateChannel?itemtype=7",
               data={"name": NAME, "thumb": fid or "", "channelType": "3",
                     "description": DESC}, timeout=45)
    print(f"  create: {r.status_code} {(r.text or '')[:80]}", flush=True)
    time.sleep(3)
    gid = next((k for k, v in snap().items() if (v.get("Name") or "") == NAME), None)
    print(f"  新組 gid: {gid}", flush=True)
    if not gid or gid == CURSED:
        print("[p22] 組建失敗——abort", flush=True)
        return

    print("[p22] ═══ 3. add C1（第一席）═══", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
               data=[("groupId", gid), ("channelIds", C1)], timeout=60)
    print(f"  add C1: {r.status_code} {(r.text or '')[:45]}", flush=True)
    n1 = delayed(gid)
    print(f"[p22] 第一席 n={n1}", flush=True)

    print("[p22] ═══ 4. 冷卻等待 15 分 ═══", flush=True)
    for i in range(15):
        time.sleep(60)
        if (i + 1) % 5 == 0:
            print(f"  …{i+1} min", flush=True)

    print("[p22] ═══ 5. add C2 ═══", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
               data=[("groupId", gid), ("channelIds", C2)], timeout=60)
    print(f"  add C2: {r.status_code} {(r.text or '')[:45]}", flush=True)
    n2 = delayed(gid)
    if n2 >= 2:
        print(f"[p22] ✓✓✓ 冷卻論證實＋修復達成！gid={gid} n=2", flush=True)
        print(f"[p22] FINAL_GID={gid}", flush=True)
        return
    print("[p22] ═══ 6. 再等 10 分重試 C2 ═══", flush=True)
    for i in range(10):
        time.sleep(60)
    r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
               data=[("groupId", gid), ("channelIds", C2)], timeout=60)
    print(f"  add C2(二試): {r.status_code} {(r.text or '')[:45]}", flush=True)
    n3 = delayed(gid)
    print(f"[p22] {'✓✓✓ 25 分冷卻後成功！FINAL_GID=' + gid + ' n=2' if n3 >= 2 else '冷卻論不成立（n=' + str(n3) + '）——App 手動路線'}", flush=True)
    print(f"[p22] FINAL_GID={gid}", flush=True)
    print("[p22] done", flush=True)


if __name__ == "__main__":
    main()
