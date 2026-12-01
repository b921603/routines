#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe17.py — 終局：① C2 → 處女組 zz-del-p14（分類毒源）
② DeletePrivateGroup 矩陣（HTF 實證存在的正確刪除端點）③ 真刪舊組（幽靈列焚毀）
④ 處女組升格正式組＋雙頻 ⑤ 全景快照。"""
import os, sys, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

GID = "0b0a37b9-7dcb-468d-a9f2-09469232f355"      # 舊組（幽靈表）
TEST = "e65f2190-ac43-4918-9b2d-36cd03af8ec4"      # zz-bindtest-p7（含 C1 列）
PURE = "e69d5b16-2fcd-475b-9305-cffc5ca22c12"      # zz-del-p14（處女組）
C1 = "372fa0de-b091-4d19-89f8-571e3b33b546"
C2 = "63de2485-3726-4b37-be23-9bb835d4e20f"
NAME = "On Being with Krista Tippett"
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


def delayed(gid, marks=(3, 10, 25, 50)):
    out, prev = [], 0
    for t in marks:
        time.sleep(t - prev)
        prev = t
        out.append((t, n_of(gid)))
    print(f"  延遲讀 n: {out}", flush=True)
    return max(x[1] or 0 for x in out)


def del_group(gid, tag):
    shapes = [
        ("POST groupId body", "POST", f"{OB.BASE}/ting/DeletePrivateGroup", {"groupId": gid}),
        ("POST query", "POST", f"{OB.BASE}/ting/DeletePrivateGroup?groupId={gid}", ""),
        ("POST channelId body", "POST", f"{OB.BASE}/ting/DeletePrivateGroup", {"channelId": gid}),
        ("POST id body", "POST", f"{OB.BASE}/ting/DeletePrivateGroup", {"id": gid}),
        ("DELETE query", "DELETE", f"{OB.BASE}/ting/DeletePrivateGroup?groupId={gid}", ""),
    ]
    for name, m, u, d in shapes:
        try:
            r = OB.req(m, u, data=d, timeout=45)
            print(f"  del[{tag}/{name}]: {r.status_code} {(r.text or '')[:55]}", flush=True)
            if r.status_code == 200 and '"success":true' in (r.text or "").replace(" ", ""):
                time.sleep(3)
                return gid not in groups_snapshot()
        except Exception as ex:
            print(f"  del[{tag}/{name}] err {str(ex)[:50]}", flush=True)
    time.sleep(3)
    return gid not in groups_snapshot()


def main():
    OB.login()
    print(f"[p17] 起始: 舊組 n={n_of(GID)} | 測試組 n={n_of(TEST)} | 處女組 n={n_of(PURE)}", flush=True)

    print("[p17] ═══ 1. C2 → 處女組（毒源分類）═══", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
               data=[("groupId", PURE), ("channelIds", C2)], timeout=60)
    print(f"  add C2→處女組: {r.status_code} {(r.text or '')[:50]}", flush=True)
    if delayed(PURE) < 1:
        print("[p17] C2 連處女組都進不去＝頻道層中毒 → 走 2b 清殼線", flush=True)
        vessel_ok = False
    else:
        print("[p17] ✓ C2 可入處女組＝毒在舊組成員表 → 走 2a 全遷移線", flush=True)
        vessel_ok = True

    print("[p17] ═══ 2. DeletePrivateGroup 矩陣（用測試組練手）═══", flush=True)
    shape_ok = del_group(TEST, "練手")
    print(f"  測試組已刪: {shape_ok}", flush=True)

    if vessel_ok:
        print("[p17] ═══ 3a. 真刪舊組（幽靈表焚毀）═══", flush=True)
        old_gone = del_group(GID, "舊組") if shape_ok else False
        if not old_gone:
            print("  刪不掉 → 舊組改名讓位", flush=True)
            art0 = OB.feed_channel_art()
            f0 = OB.upload_thumb(art0) if art0 else ""
            OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=7",
                   data={"channelId": GID, "name": NAME + "（舊待刪）", "channelType": "3",
                         "description": DESC, "thumb": f0}, timeout=60)
            time.sleep(2.5)
        print("[p17] ═══ 4a. 處女組升格（正式名＋封面＋簡介）═══", flush=True)
        art = OB.feed_channel_art()
        fid = OB.upload_thumb(art) if art else ""
        r = OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=7",
                   data={"channelId": PURE, "name": NAME, "channelType": "3",
                         "description": DESC, "thumb": fid}, timeout=60)
        print(f"  upgrade: {r.status_code} {(r.text or '')[:60]}", flush=True)
        time.sleep(2.5)
        nm = (groups_snapshot().get(PURE) or {}).get("Name")
        print(f"  升格後名稱: {nm!r}", flush=True)
        if nm == NAME:
            print("[p17] ═══ 5a. C1 補進 ═══", flush=True)
            r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
                       data=[("groupId", PURE), ("channelIds", C1)], timeout=60)
            print(f"  add C1: {r.status_code} {(r.text or '')[:50]}", flush=True)
            nfin = delayed(PURE)
            print(f"[p17] {'✓✓✓ 新正式組 n=2 — 遷移完成！' if nfin >= 2 else 'C1 未入——狀態保留'}", flush=True)
        else:
            print("[p17] 升格失敗（名稱 upsert 撞舊組？）——狀態保留", flush=True)
    else:
        print("[p17] ═══ 2b. 清殼線：舊組/處女組能刪就刪 ═══", flush=True)
        if shape_ok:
            del_group(GID, "舊組")
            del_group(PURE, "處女組")
        print("[p17] C2 頻道層中毒——建議：App 手動 or 重建 C2 頻道（64 集重傳）", flush=True)

    print("[p17] ═══ 終態全景 ═══", flush=True)
    for k, v in groups_snapshot().items():
        print(f"  GRP {k[:8]} name={v.get('Name')!r} type={v.get('ChannelType')} n={v.get('TotalMediaCount')}", flush=True)
    print("[p17] done", flush=True)


if __name__ == "__main__":
    main()
