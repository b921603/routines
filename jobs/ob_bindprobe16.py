#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe16.py — 重現 probe10 成功序列（probe9 改名舞蹈→批量）＋備援。
A: 改名舞（JUNK→NAME）→ batch[C1,C2] → 延遲讀（probe9+10 的確切順序重放）
B: 失敗→ C2 type 0→3 → 單補 → 延遲讀 →（失敗翻回 0）
C: 仍敗→ 組 type 3→2（原力組同型且能裝員）→ 單補 → 延遲讀 →（失敗翻回 3）
每步延遲讀到 50s，防異步誤判。防護網：任何時刻 n=0 就單補 C1。"""
import os, sys, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

GID = "0b0a37b9-7dcb-468d-a9f2-09469232f355"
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


def n_of(gid=None):
    return (groups_snapshot().get(gid or GID) or {}).get("TotalMediaCount")


def delayed(marks=(3, 10, 25, 50)):
    out, prev = [], 0
    for t in marks:
        time.sleep(t - prev)
        prev = t
        out.append((t, n_of()))
    print(f"  延遲讀 n: {out}", flush=True)
    return max(x[1] or 0 for x in out)


def guard():
    if (n_of() or 0) == 0:
        OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
               data=[("groupId", GID), ("channelIds", C1)], timeout=60)
        time.sleep(3)
        print(f"  [防護] 單補 C1 → n={n_of()}", flush=True)


def main():
    OB.login()
    art = OB.feed_channel_art()
    fid = OB.upload_thumb(art) if art else ""
    print(f"[p16] 起始 n={n_of()} | 封面 fid={fid or '(無)'}", flush=True)

    print("[p16] ═══ A. 改名舞＋批量（重放 probe9+10 成功序列）═══", flush=True)
    for nm in (JUNK, NAME):
        r = OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=7",
                   data={"channelId": GID, "name": nm, "channelType": "3",
                         "description": DESC, "thumb": fid}, timeout=60)
        print(f"  rename→{nm[:16]}…: {r.status_code} {(r.text or '')[:45]}", flush=True)
        time.sleep(2.5)
    r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
               data=[("groupId", GID), ("channelIds", f"{C1},{C2}")], timeout=60)
    print(f"  batch[C1,C2]: {r.status_code} {(r.text or '')[:50]}", flush=True)
    guard()
    if delayed() >= 2:
        print("[p16] ✓✓✓ A 線成功：改名舞＋批量重現修復 n=2！", flush=True)
        print(f"[p16] 終態 snapshot: name={(groups_snapshot().get(GID) or {}).get('Name')!r} n={n_of()}", flush=True)
        return

    print("[p16] ═══ B. C2 type 0→3 → 單補 ═══", flush=True)
    r0 = OB.req("POST", f"{OB.BASE}/ting/GetPrivateChannels?withDefault=false", data="", timeout=45)
    c2 = next((x for x in (r0.json().get("channelList", {}).get("UploadedChannels") or [])
               if x.get("Id") == C2), {})
    r = OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=1",
               data={"channelId": C2, "name": c2.get("Name") or "",
                     "description": c2.get("Description") or "", "channelType": "3"}, timeout=60)
    print(f"  C2→type3: {r.status_code}", flush=True)
    time.sleep(2.5)
    r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
               data=[("groupId", GID), ("channelIds", C2)], timeout=60)
    print(f"  single C2: {r.status_code} {(r.text or '')[:50]}", flush=True)
    guard()
    if delayed() >= 2:
        print("[p16] ✓✓✓ B 線成功：C2 type3＋單補 n=2！", flush=True)
        return
    r = OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=1",
               data={"channelId": C2, "name": c2.get("Name") or "",
                     "description": c2.get("Description") or "", "channelType": "0"}, timeout=60)
    print(f"  C2→type0 還原: {r.status_code}", flush=True)
    time.sleep(2.5)

    print("[p16] ═══ C. 組 type 3→2 → 單補 ═══", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=7",
               data={"channelId": GID, "name": NAME, "channelType": "2",
                     "description": DESC, "thumb": fid}, timeout=60)
    print(f"  組→type2: {r.status_code}", flush=True)
    time.sleep(2.5)
    r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
               data=[("groupId", GID), ("channelIds", C2)], timeout=60)
    print(f"  single C2: {r.status_code} {(r.text or '')[:50]}", flush=True)
    guard()
    if delayed() >= 2:
        print("[p16] ✓✓✓ C 線成功：組 type2＋單補 n=2（組維持 type2）！", flush=True)
        return
    r = OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=7",
               data={"channelId": GID, "name": NAME, "channelType": "3",
                     "description": DESC, "thumb": fid}, timeout=60)
    print(f"  組→type3 還原: {r.status_code}", flush=True)
    guard()
    print("[p16] A/B/C 全數落空——終態快照", flush=True)
    for k, v in groups_snapshot().items():
        if k in (GID, "e65f2190-ac43-4918-9b2d-36cd03af8ec4", "e69d5b16-2fcd-475b-9305-cffc5ca22c12"):
            print(f"  GRP {k[:8]} name={v.get('Name')!r} type={v.get('ChannelType')} n={v.get('TotalMediaCount')}", flush=True)
    print("[p16] done", flush=True)


if __name__ == "__main__":
    main()
