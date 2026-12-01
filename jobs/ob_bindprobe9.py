#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe9.py — move 語法驗證＋終局遷移。
核心假設（probe8 實證）：頻道單一分組歸屬；AddChannels 對已屬組頻道＝success:true no-op；
UpdatePrivateChannel?itemtype=1+groupId＝move 語法（probe6 對 C2 no-op 因為本來就在該組）。
① move C1 groupId→測試組 → 驗 n ② 升格測試組（正式名/封面/簡介）③ 舊組改名＋三形狀刪除
④ 錨定切換 ⑤ 全景驗證。"""
import os, sys, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

OLD_GID = "0b0a37b9-7dcb-468d-a9f2-09469232f355"
TEST_GID = "e65f2190-ac43-4918-9b2d-36cd03af8ec4"
C1 = "372fa0de-b091-4d19-89f8-571e3b33b546"
NAME = "On Being with Krista Tippett"
JUNK = NAME + "（舊待刪）"
DESC = ("動盪的年代，怎樣活得清醒而溫柔？\n\n"
        "每週一場慢訪談：詩人、科學家、神學家、社會運動者，圍繞信仰、科學、修復與意義長談。"
        "Krista Tippett 主持超過二十年，從 Mary Oliver 到這個時代最安靜也最重要的聲音。\n\n"
        "完整存檔，逐集附逐字稿字幕：邊聽邊跟，複習時直接跳到想重聽的那一段。持續更新中。\n\n"
        "不必從第一集聽起——挑一個你此刻需要的問題進場就好。")
ANCHOR = os.path.join(OB.TRAIL, "ob_group.json")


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


def upd_group(gid, name, fid, ctype="3"):
    return OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=7",
                  data={"channelId": gid, "name": name, "channelType": ctype,
                        "description": DESC, "thumb": fid}, timeout=60)


def main():
    OB.login()
    g0 = groups_snapshot()
    print(f"[p9] 現況: 舊組 n={(g0.get(OLD_GID) or {}).get('TotalMediaCount')} | 測試組 n={(g0.get(TEST_GID) or {}).get('TotalMediaCount')}", flush=True)

    print("[p9] ═══ 1. move C1 → 測試組 ═══", flush=True)
    c1 = ch_roster().get(C1) or {}
    r = OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=1",
               data={"channelId": C1, "name": c1.get("Name") or "",
                     "description": c1.get("Description") or "",
                     "channelType": "0", "groupId": TEST_GID}, timeout=60)
    print(f"  move C1: {r.status_code} {(r.text or '')[:70]}", flush=True)
    time.sleep(3)
    g1 = groups_snapshot()
    nt = (g1.get(TEST_GID) or {}).get("TotalMediaCount")
    no = (g1.get(OLD_GID) or {}).get("TotalMediaCount")
    print(f"  move 後: 測試組 n={nt} | 舊組 n={no}", flush=True)
    if (nt or 0) < 2:
        print("[p9] move 未生效——改走刪舊組線", flush=True)
        art = OB.feed_channel_art()
        fid = OB.upload_thumb(art) if art else ""
        rj = upd_group(OLD_GID, JUNK, fid)
        print(f"  舊組→junk: {rj.status_code} {(rj.text or '')[:60]}", flush=True)
        time.sleep(2.5)
        for tag, url, data in [
            ("itemtype=7 body", f"{OB.BASE}/ting/DeletePrivateChannel?itemtype=7", {"channelId": OLD_GID}),
            ("純body", f"{OB.BASE}/ting/DeletePrivateChannel", {"channelId": OLD_GID}),
            ("query參數", f"{OB.BASE}/ting/DeletePrivateChannel?channelId={OLD_GID}&itemtype=7", ""),
        ]:
            rd = OB.req("POST", url, data=data, timeout=45)
            print(f"  del[{tag}]: {rd.status_code} {(rd.text or '')[:60]}", flush=True)
            if rd.status_code == 200 and '"success":true' in (rd.text or "").replace(" ", ""):
                break
        time.sleep(3)
        g2 = groups_snapshot()
        if OLD_GID not in g2:
            print("[p9] 舊組已刪 → C1 自由 → add C1→測試組", flush=True)
            r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
                       data=[("groupId", TEST_GID), ("channelIds", C1)], timeout=60)
            time.sleep(3)
            g3 = groups_snapshot()
            nt = (g3.get(TEST_GID) or {}).get("TotalMediaCount")
            print(f"  add C1: {r.status_code} {(r.text or '')[:50]} | n={nt}", flush=True)
        else:
            print("[p9] 舊組刪不掉且 move 無效——還原名稱，留待 App 端手動", flush=True)
            upd_group(OLD_GID, NAME, fid)
            return
    if (groups_snapshot().get(TEST_GID) or {}).get("TotalMediaCount", 0) < 2:
        print("[p9] 測試組未達 n=2——中止", flush=True)
        return

    print("[p9] ═══ 2. 升格測試組 ═══", flush=True)
    art = OB.feed_channel_art()
    fid = OB.upload_thumb(art) if art else ""
    r = upd_group(TEST_GID, NAME, fid)
    print(f"  upgrade: {r.status_code} {(r.text or '')[:70]}", flush=True)
    time.sleep(2.5)
    t = (groups_snapshot().get(TEST_GID) or {})
    print(f"  升格後: name={t.get('Name')!r} type={t.get('ChannelType')} n={t.get('TotalMediaCount')} thumb={len(t.get('Thumb') or '')}ch", flush=True)
    if t.get("Name") != NAME:
        print("[p9] 升格失敗——中止", flush=True)
        return

    print("[p9] ═══ 3. 錨定切換 ═══", flush=True)
    OB.wj(ANCHOR, {"gid": TEST_GID, "name": NAME, "at": time.strftime("%F %T"),
                   "note": "migrated; ghost-locked old group renamed/deleted"})
    print(f"  anchor → {TEST_GID[:8]}", flush=True)

    print("[p9] ═══ 4. 舊組清理（若仍在）═══", flush=True)
    g4 = groups_snapshot()
    if OLD_GID in g4 and (g4.get(OLD_GID) or {}).get("Name") != JUNK:
        art = OB.feed_channel_art()
        fid = OB.upload_thumb(art) if art else ""
        upd_group(OLD_GID, JUNK, fid)
        time.sleep(2)
    if OLD_GID in groups_snapshot():
        for tag, url, data in [
            ("itemtype=7 body", f"{OB.BASE}/ting/DeletePrivateChannel?itemtype=7", {"channelId": OLD_GID}),
            ("query參數", f"{OB.BASE}/ting/DeletePrivateChannel?channelId={OLD_GID}&itemtype=7", ""),
        ]:
            rd = OB.req("POST", url, data=data, timeout=45)
            print(f"  del[{tag}]: {rd.status_code} {(rd.text or '')[:60]}", flush=True)
            if rd.status_code == 200 and '"success":true' in (rd.text or "").replace(" ", ""):
                break

    print("[p9] ═══ 5. 全景驗證 ═══", flush=True)
    for k, v in groups_snapshot().items():
        print(f"  GRP {k[:8]} name={v.get('Name')!r} type={v.get('ChannelType')} n={v.get('TotalMediaCount')}", flush=True)
    print("[p9] done", flush=True)


if __name__ == "__main__":
    main()
