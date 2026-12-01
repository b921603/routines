#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe21.py — 決策樹：
① 單補 C1 → n=2？（缺席者＝C1；槽位是 C2）
② 單補 C2 → n=2？（缺席者＝C2）
③ 處女頻道 C3 → 分組層/頻道層分類
④ 必要時刪組重建（DeletePrivateGroup 已證可用）
⑤ 測試頻道刪除（DeletePrivateChannel?itemtype=1 能力驗證）"""
import os, sys, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

PURE = "e69d5b16-2fcd-475b-9305-cffc5ca22c12"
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


def n_of():
    return ((snap().get(PURE) or {}).get("TotalMediaCount") or 0)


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


def add(cid, tag):
    r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
               data=[("groupId", PURE), ("channelIds", cid)], timeout=60)
    print(f"  add {tag}: {r.status_code} {(r.text or '')[:45]}", flush=True)
    return delayed()


def main():
    OB.login()
    print(f"[p21] 起始 n={n_of()}", flush=True)

    print("[p21] ═══ 1. 單補 C1（缺席分類）═══", flush=True)
    if (n_of() or 0) == 0:
        add(C2, "C2 先補底")
    if add(C1, "C1") >= 2:
        print("[p21] ✓✓✓ n=2！缺席者＝C1，現已到位", flush=True)
        return
    print("[p21] ═══ 2. 單補 C2 ═══", flush=True)
    if add(C2, "C2") >= 2:
        print("[p21] ✓✓✓ n=2！缺席者＝C2，現已到位", flush=True)
        return

    print("[p21] ═══ 3. 處女頻道 C3 測試 ═══", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/CreatePrivateChannel?itemtype=1",
               data={"name": "zz-ch-p21", "thumb": "", "channelType": "0",
                     "description": "temp"}, timeout=45)
    print(f"  create C3: {r.status_code} {(r.text or '')[:80]}", flush=True)
    time.sleep(2.5)
    c3 = None
    rr = OB.req("POST", f"{OB.BASE}/ting/GetPrivateChannels?withDefault=false", data="", timeout=45)
    try:
        c3 = next((x.get("Id") for x in (rr.json().get("channelList", {}).get("UploadedChannels") or [])
                   if x.get("Name") == "zz-ch-p21"), None)
    except Exception:
        pass
    print(f"  C3 id: {c3}", flush=True)
    c3_joined = False
    if c3:
        c3_joined = add(c3, "C3→正式組") >= n_of() and n_of() >= 2
        if c3_joined:
            print("[p21] C3 可入＝分組表健康、C1+C2 頻道層雙雙中毒", flush=True)
        else:
            print("[p21] C3 也進不去＝分組表已毒 → 刪組重建", flush=True)

    if not c3_joined:
        print("[p21] ═══ 4. 刪組重建 ═══", flush=True)
        rd = OB.req("POST", f"{OB.BASE}/ting/DeletePrivateGroup", data={"groupId": PURE}, timeout=45)
        print(f"  del 組: {rd.status_code} {(rd.text or '')[:50]}", flush=True)
        time.sleep(3)
        art = OB.feed_channel_art()
        fid = OB.upload_thumb(art) if art else ""
        r = OB.req("POST", f"{OB.BASE}/ting/CreatePrivateChannel?itemtype=7",
                   data={"name": NAME, "thumb": fid or "", "channelType": "3",
                         "description": DESC}, timeout=45)
        print(f"  create 組: {r.status_code} {(r.text or '')[:80]}", flush=True)
        time.sleep(3)
        gid = next((k for k, v in snap().items() if (v.get("Name") or "") == NAME), None)
        print(f"  新組 gid: {gid}", flush=True)
        if gid:
            global PURE
            PURE = gid
            for tag, cid in (("C3", c3), ("C1", C1), ("C2", C2)):
                if not cid:
                    continue
                if add(cid, f"{tag}→新組") >= 2:
                    print(f"[p21] ✓✓✓ n=2（{tag} 是最後入席）", flush=True)
                    break

    print("[p21] ═══ 5. 測試頻道刪除能力 ═══", flush=True)
    if c3:
        rd = OB.req("POST", f"{OB.BASE}/ting/DeletePrivateChannel?itemtype=1",
                    data={"channelId": c3}, timeout=45)
        print(f"  del C3(itemtype=1): {rd.status_code} {(rd.text or '')[:50]}", flush=True)
    print("[p21] ═══ 終態全景 ═══", flush=True)
    for k, v in snap().items():
        print(f"  GRP {k[:8]} name={v.get('Name')!r} type={v.get('ChannelType')} n={v.get('TotalMediaCount')}", flush=True)
    print("[p21] done", flush=True)


if __name__ == "__main__":
    main()
