#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe8.py — 終局遷移（probe7 判決：C2 type0 後可綁任何新組；
真組幽靈列無藥救 → 測試組升格為正式組）。
① C1 補進測試組（n→2）② 舊組改名讓位 ③ 測試組升格（正式名/封面/簡介）
④ 錨定檔切換＋commit ⑤ 試刪舊組 ⑥ 全景驗證。任一步失敗即止並還原名。"""
import os, sys, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

OLD_GID = "0b0a37b9-7dcb-468d-a9f2-09469232f355"
TEST_GID = "e65f2190-ac43-4918-9b2d-36cd03af8ec4"
C1 = "372fa0de-b091-4d19-89f8-571e3b33b546"
C2 = "63de2485-3726-4b37-be23-9bb835d4e20f"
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


def upd_group(gid, name, desc, fid, ctype="3"):
    return OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=7",
                  data={"channelId": gid, "name": name, "channelType": ctype,
                        "description": desc, "thumb": fid}, timeout=60)


def main():
    OB.login()
    g0 = groups_snapshot()
    print(f"[p8] 現況: 舊組 n={(g0.get(OLD_GID) or {}).get('TotalMediaCount')} | 測試組 n={(g0.get(TEST_GID) or {}).get('TotalMediaCount')}", flush=True)

    print("[p8] ═══ 1. C1 補進測試組 ═══", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
               data=[("groupId", TEST_GID), ("channelIds", C1)], timeout=60)
    time.sleep(2.5)
    n = (groups_snapshot().get(TEST_GID) or {}).get("TotalMediaCount")
    print(f"  add C1→測試組: {r.status_code} {(r.text or '')[:50]} | n={n}", flush=True)
    if (n or 0) < 2:
        print("[p8] C1 未入——中止（狀態保留）", flush=True)
        return

    print("[p8] ═══ 2. 舊組改名讓位 ═══", flush=True)
    art = OB.feed_channel_art()
    fid = OB.upload_thumb(art) if art else ""
    print(f"  art fid: {fid or '(無)'}", flush=True)
    r = upd_group(OLD_GID, JUNK, DESC, fid)
    print(f"  rename old→junk: {r.status_code} {(r.text or '')[:70]}", flush=True)
    time.sleep(2.5)
    g1 = groups_snapshot()
    if (g1.get(OLD_GID) or {}).get("Name") != JUNK:
        print("[p8] 舊組未改名——中止（還原檢查）", flush=True)
        return

    print("[p8] ═══ 3. 測試組升格 ═══", flush=True)
    r = upd_group(TEST_GID, NAME, DESC, fid)
    print(f"  upgrade test→official: {r.status_code} {(r.text or '')[:70]}", flush=True)
    time.sleep(2.5)
    g2 = groups_snapshot()
    t = g2.get(TEST_GID) or {}
    print(f"  升格後: name={t.get('Name')!r} type={t.get('ChannelType')} n={t.get('TotalMediaCount')} thumb={len(t.get('Thumb') or '')}ch", flush=True)
    if t.get("Name") != NAME or (t.get("TotalMediaCount") or 0) < 2:
        print("[p8] 升格失敗——舊組名還原", flush=True)
        upd_group(OLD_GID, NAME, DESC, fid)
        return

    print("[p8] ═══ 4. 錨定檔切換＋commit ═══", flush=True)
    OB.wj(ANCHOR, {"gid": TEST_GID, "name": NAME, "at": time.strftime("%F %T"),
                   "note": "migrated from ghost-locked group; old group renamed/deleted"})
    print(f"  anchor: {json.dumps(OB.rj(ANCHOR, {}), ensure_ascii=False)[:120]}", flush=True)

    print("[p8] ═══ 5. 試刪舊組 ═══", flush=True)
    rd = OB.req("POST", f"{OB.BASE}/ting/DeletePrivateChannel?itemtype=7",
                data={"channelId": OLD_GID}, timeout=45)
    print(f"  delete old: {rd.status_code} {(rd.text or '')[:60]}", flush=True)
    time.sleep(2.5)

    print("[p8] ═══ 6. 全景驗證 ═══", flush=True)
    for k, v in groups_snapshot().items():
        print(f"  GRP {k[:8]} name={v.get('Name')!r} type={v.get('ChannelType')} n={v.get('TotalMediaCount')}", flush=True)
    print("[p8] done", flush=True)


if __name__ == "__main__":
    main()
