#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe12.py — 成員表真相＋修復循環。
① 成員列表端點獵捕（TFF 組 n=9 當基準；10 種形狀）
② 用命中端點看我們組的實際成員表
③ 修復循環：A=再批量 → B=清空+批量 → C=單補缺；每步端點+n 雙驗證"""
import os, sys, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

GID = "0b0a37b9-7dcb-468d-a9f2-09469232f355"
TEST_GID = "e65f2190-ac43-4918-9b2d-36cd03af8ec4"
TFF = "9007fbda-3762-4c2a-b7df-20fa8de68976"
C1 = "372fa0de-b091-4d19-89f8-571e3b33b546"
C2 = "63de2485-3726-4b37-be23-9bb835d4e20f"


def groups_snapshot():
    g = (OB.req("POST", f"{OB.BASE}/ting/GetPrivateGroups?withDefault=false",
                data="", timeout=40).json()
         .get("channelList", {}).get("UploadedChannels") or [])
    return {x.get("Id"): x for x in g}


def probe_url(url, tag):
    try:
        r = OB.req("POST", url, data="", timeout=45)
        body = r.text or ""
        n1 = body.count('"ItemType":1')
        n7 = body.count('"ItemType":7')
        print(f"  [{tag}] {r.status_code} len={len(body)} ch={n1} grp={n7}", flush=True)
        if r.status_code == 200 and len(body) > 2:
            print(f"    {body[:260]}", flush=True)
        return r
    except Exception as ex:
        print(f"  [{tag}] err {str(ex)[:60]}", flush=True)
        return None


def listing(gid, hits):
    """用命中形狀取成員 Id 清單；回傳 set 或 None"""
    for tag, url in hits:
        r = OB.req("POST", url.replace("TFFGID", gid).replace("OURGID", gid), data="", timeout=45)
        if r.status_code == 200 and len(r.text or "") > 2:
            try:
                lst = r.json().get("channelList", {}).get("UploadedChannels") or []
                ids = [x.get("Id") for x in lst]
                if ids and len(ids) < 30:
                    return set(ids), tag
            except Exception:
                pass
    return None, None


def main():
    OB.login()
    print("[p12] ═══ 1. 成員端點獵捕（基準 TFF n=9）═══", flush=True)
    shapes = [
        ("ch?channelId", f"{OB.BASE}/ting/GetPrivateChannels?channelId={TFF}"),
        ("ch?id", f"{OB.BASE}/ting/GetPrivateChannels?id={TFF}"),
        ("ch?gid", f"{OB.BASE}/ting/GetPrivateChannels?gid={TFF}"),
        ("ch?pid", f"{OB.BASE}/ting/GetPrivateChannels?pid={TFF}"),
        ("ch?groupId+itemtype7", f"{OB.BASE}/ting/GetPrivateChannels?groupId={TFF}&itemtype=7"),
        ("medias?channelId+it7", f"{OB.BASE}/ting/GetPrivateMedias?channelId={TFF}&itemtype=7"),
        ("GetPrivateGroupChannels", f"{OB.BASE}/ting/GetPrivateGroupChannels?groupId={TFF}"),
        ("GetChannelsByGroup", f"{OB.BASE}/ting/GetChannelsByGroup?groupId={TFF}"),
        ("Group?groupId", f"{OB.BASE}/ting/GetPrivateGroup?groupId={TFF}"),
        ("medias?groupId", f"{OB.BASE}/ting/GetPrivateMedias?groupId={TFF}"),
    ]
    hits = []
    for tag, url in shapes:
        r = probe_url(url, tag)
        if r is not None and r.status_code == 200:
            body = r.text or ""
            # 命中判準：含多個頻道物件但遠小於全名冊(55KB)
            if 2 < len(body) < 40000 and body.count('"Id"') >= 3:
                hits.append((tag, url.replace(str(TFF), "TFFGID")))
    print(f"  命中候選: {[h[0] for h in hits]}", flush=True)

    print("[p12] ═══ 2. 我們組成員表真相 ═══", flush=True)
    mem, via = (None, None)
    if hits:
        mem, via = listing(GID, hits)
        print(f"  via={via} 成員={sorted(mem) if mem else None}", flush=True)
        tmem, _ = listing(TFF, hits)
        print(f"  TFF 對照成員數={len(tmem) if tmem else '?'}", flush=True)
    else:
        print("  無命中端點——只能靠 n＋用戶目視", flush=True)

    print("[p12] ═══ 3. 修復循環 ═══", flush=True)
    def check():
        m, _ = listing(GID, hits) if hits else (None, None)
        n = (groups_snapshot().get(GID) or {}).get("TotalMediaCount")
        return m, n
    need = True
    for step in ("A 再批量", "B 清空+批量", "C 單補缺"):
        if not need:
            break
        print(f"  ── 步驟 {step} ──", flush=True)
        if step.startswith("A"):
            r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
                       data=[("groupId", GID), ("channelIds", f"{C1},{C2}")], timeout=60)
            print(f"  batch: {r.status_code} {(r.text or '')[:50]}", flush=True)
        elif step.startswith("B"):
            r0 = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
                        data=[("groupId", GID), ("channelIds", "")], timeout=60)
            time.sleep(2)
            print(f"  clear: {r0.status_code} | n→{(groups_snapshot().get(GID) or {}).get('TotalMediaCount')}", flush=True)
            r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
                       data=[("groupId", GID), ("channelIds", f"{C1},{C2}")], timeout=60)
            print(f"  batch: {r.status_code} {(r.text or '')[:50]}", flush=True)
        else:
            m, n = check()
            missing = []
            if m is not None:
                missing = [c for c in (C1, C2) if c not in m]
            else:
                missing = [C1] if (n or 0) < 2 else []
            for cid in missing:
                r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
                           data=[("groupId", GID), ("channelIds", cid)], timeout=60)
                print(f"  single {cid[:8]}: {r.status_code} {(r.text or '')[:50]}", flush=True)
        time.sleep(3)
        m, n = check()
        print(f"  → 成員={sorted(m) if m else '?'} n={n}", flush=True)
        need = not (m and C1 in m and C2 in m and n == 2) if m else (n or 0) != 2
        if not need:
            print("[p12] ✓✓✓ 成員表雙頻到位！", flush=True)

    print("[p12] ═══ 4. 終態 ═══", flush=True)
    for k, v in groups_snapshot().items():
        if k in (GID, TEST_GID):
            print(f"  GRP {k[:8]} name={v.get('Name')!r} n={v.get('TotalMediaCount')}", flush=True)
    print("[p12] done", flush=True)


if __name__ == "__main__":
    main()
