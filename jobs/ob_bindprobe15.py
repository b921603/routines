#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe15.py — 決斷實驗：雙重成員資格假說。
① C1 加進空測試組 → 延遲讀 ② C2 加進測試組 → 延遲讀
③ 測試組 n=2 → 改名舞蹈（舊組→垃圾名 → 測試組→正式名+封面+簡介）→ 全景驗證。
舊組本體不動（僅改名），最壞退回現狀。"""
import os, sys, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

GID = "0b0a37b9-7dcb-468d-a9f2-09469232f355"
TEST = "e65f2190-ac43-4918-9b2d-36cd03af8ec4"
C1 = "372fa0de-b091-4d19-89f8-571e3b33b546"
C2 = "63de2485-3726-4b37-be23-9bb835d4e20f"
NAME = "On Being with Krista Tippett"
JUNK = NAME + "（舊待刪）"
DESC = ("動盪的年代，怎樣活得清醒而溫柔？\n\n"
        "每週一場慢訪談：詩人、科學家、神學家、社會運動者，圍繞信仰、科學、修復與意義長談。"
        "Krista Tippett 主持超過二十年，從 Mary Oliver 到這個時代最安靜也最重要的聲音。\n\n"
        "完整存檔，逐集附逐字稿字幕：邊聽邊跟，複習時直接跳到想重聽的那一段。持續更新中。\n\n"
        "不必從第一集聽起——挑一個你此刻需要的問題進場就好。")


def groups_snapshot():
    g = (OB.req("POST", f"{OB.BASE}/ting/GetPrivateGroups?withDefault=false",
                data="", timeout=40).json()
         .get("channelList", {}).get("UploadedChannels") or [])
    return {x.get("Id"): x for x in g}


def n_of(gid):
    return (groups_snapshot().get(gid) or {}).get("TotalMediaCount")


def delayed(gid, span=(3, 10, 25, 50)):
    out, prev = [], 0
    for t in span:
        time.sleep(t - prev)
        prev = t
        out.append((t, n_of(gid)))
    print(f"  延遲讀: {out}", flush=True)
    return max(x[1] or 0 for x in out)


def add(cid, gid, tag):
    r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
               data=[("groupId", gid), ("channelIds", cid)], timeout=60)
    print(f"  add {tag}: {r.status_code} {(r.text or '')[:50]}", flush=True)
    return delayed(gid)


def main():
    OB.login()
    print(f"[p15] 起始: 舊組 n={n_of(GID)} | 測試組 n={n_of(TEST)}", flush=True)

    print("[p15] ═══ 1. C1 → 測試組（雙重成員資格決斷）═══", flush=True)
    if add(C1, TEST, "C1→測試組") < 1:
        print("[p15] C1 進不了測試組＝單一成員資格 → 只剩 App 手動路線", flush=True)
        return

    print("[p15] ═══ 2. C2 → 測試組 ═══", flush=True)
    if add(C2, TEST, "C2→測試組") < 2:
        print("[p15] C2 進不了——狀態保留", flush=True)
        return

    print("[p15] ✓✓✓ 測試組雙頻到位 → 改名舞蹈", flush=True)
    art = OB.feed_channel_art()
    fid = OB.upload_thumb(art) if art else ""
    for gid, nm in ((GID, JUNK), (TEST, NAME)):
        r = OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=7",
                   data={"channelId": gid, "name": nm, "channelType": "3",
                         "description": DESC, "thumb": fid}, timeout=60)
        print(f"  rename {gid[:8]}→{nm[:12]}…: {r.status_code} {(r.text or '')[:50]}", flush=True)
        time.sleep(2.5)
    g = groups_snapshot()
    print(f"  驗證: 舊組名={ (g.get(GID) or {}).get('Name')!r} | 測試組名={(g.get(TEST) or {}).get('Name')!r} n={n_of(TEST)}", flush=True)
    if (g.get(TEST) or {}).get("Name") == NAME:
        print(f"[p15] ✓✓✓ 遷移完成！新正式組 gid={TEST} n={n_of(TEST)}——錨定待沙盒端 commit", flush=True)
    else:
        print("[p15] 改名未生效——還原", flush=True)
        for gid, nm in ((TEST, "zz-bindtest-p7"), (GID, NAME)):
            OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=7",
                   data={"channelId": gid, "name": nm, "channelType": "3",
                         "description": DESC, "thumb": fid}, timeout=60)
    print("[p15] done", flush=True)


if __name__ == "__main__":
    main()
