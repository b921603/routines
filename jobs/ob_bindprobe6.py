#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe6.py — 照抄官方：挖 TFF 分組（type3、綁 9 頻）的成員結構。
① 全分組完整 JSON（找 TFF gid＋檢查我方 Thumb 是否被 upsert 弄掉）
② GetPrivateChannels?groupId=<TFF> 全文（dragBox 獵捕）＋?groupId=<我方> 對照
③ GetPrivateMedias?channelId=<TFF>（分組當頻道讀的旁證）
④ 廉價寫入嘗試：UpdatePrivateChannel?itemtype=1 帶 groupId 綁 C2"""
import os, sys, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

GID = "0b0a37b9-7dcb-468d-a9f2-09469232f355"
C2 = "63de2485-3726-4b37-be23-9bb835d4e20f"


def groups_snapshot():
    g = (OB.req("POST", f"{OB.BASE}/ting/GetPrivateGroups?withDefault=false",
                data="", timeout=40).json()
         .get("channelList", {}).get("UploadedChannels") or [])
    return {x.get("Id"): x for x in g}


def main():
    OB.login()
    print("[p6] ═══ 1. 全分組完整 JSON ═══", flush=True)
    g0 = groups_snapshot()
    tff_gid = None
    for k, v in g0.items():
        n = v.get("TotalMediaCount")
        print(f"  GRP {k} name={v.get('Name')!r} type={v.get('ChannelType')} n={n} itemtype={v.get('ItemType')} thumb={len(v.get('Thumb') or '')}ch", flush=True)
        if k != GID and (n or 0) >= 5:
            tff_gid = k
        if k == GID:
            print(f"    我方組完整: {json.dumps(v, ensure_ascii=False)[:1200]}", flush=True)
    print(f"[p6] TFF 候選 gid: {tff_gid}", flush=True)
    if tff_gid:
        print("[p6] ═══ 2. TFF 成員結構獵捕 ═══", flush=True)
        for tag, url in [
            ("GetPrivateChannels?groupId", f"{OB.BASE}/ting/GetPrivateChannels?groupId={tff_gid}"),
            ("GetPrivateMedias?channelId", f"{OB.BASE}/ting/GetPrivateMedias?channelId={tff_gid}"),
            ("GetPrivateGroupMedias", f"{OB.BASE}/ting/GetPrivateGroupMedias?groupId={tff_gid}"),
        ]:
            try:
                r = OB.req("POST", url, data="", timeout=45)
                body = (r.text or "")
                print(f"  [{tag}] {r.status_code} len={len(body)}", flush=True)
                if r.status_code == 200 and len(body) > 2:
                    print(f"    {body[:1800]}", flush=True)
            except Exception as ex:
                print(f"  [{tag}] err {str(ex)[:60]}", flush=True)
        r = OB.req("POST", f"{OB.BASE}/ting/GetPrivateChannels?groupId={GID}", data="", timeout=45)
        print(f"  [我方對照 GetPrivateChannels?groupId] {r.status_code} len={len(r.text or '')}", flush=True)
        if r.status_code == 200 and len(r.text or "") > 2:
            print(f"    {(r.text or '')[:1200]}", flush=True)
    print("[p6] ═══ 3. 廉價寫入：C2 帶 groupId 更新 ═══", flush=True)
    c2 = None
    r0 = OB.req("POST", f"{OB.BASE}/ting/GetPrivateChannels?withDefault=false", data="", timeout=45)
    try:
        for x in (r0.json().get("channelList", {}).get("UploadedChannels") or []):
            if x.get("Id") == C2:
                c2 = x
                break
    except Exception:
        pass
    if c2:
        r = OB.req("POST", f"{OB.BASE}/ting/UpdatePrivateChannel?itemtype=1",
                   data={"channelId": C2, "name": c2.get("Name") or "",
                         "description": c2.get("Description") or "",
                         "groupId": GID}, timeout=60)
        print(f"  update C2+groupId: {r.status_code} {(r.text or '')[:80]}", flush=True)
        time.sleep(2.5)
        g1 = groups_snapshot()
        print(f"  我方組 n→{(g1.get(GID) or {}).get('TotalMediaCount')}", flush=True)
    else:
        print("  C2 無法從名冊取回——跳過", flush=True)
    print("[p6] done", flush=True)


if __name__ == "__main__":
    main()
