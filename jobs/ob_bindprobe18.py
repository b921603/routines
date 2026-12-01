#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe18.py — C1 回歸新正式組。
① 靜置讀 n ② GetPrivateGroups?withDefault=true 全景（含預設分組——C1 可能被回落）
③ batch[C1,C2] 對新組（probe10 招式；年輕表）→ 長延遲讀 ④ 防護＋快照。"""
import os, sys, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

PURE = "e69d5b16-2fcd-475b-9305-cffc5ca22c12"
C1 = "372fa0de-b091-4d19-89f8-571e3b33b546"
C2 = "63de2485-3726-4b37-be23-9bb835d4e20f"


def snap(with_default=False):
    for _ in range(5):
        r = OB.req("POST", f"{OB.BASE}/ting/GetPrivateGroups?withDefault={'true' if with_default else 'false'}",
                   data="", timeout=40)
        try:
            g = (r.json().get("channelList", {}).get("UploadedChannels") or [])
            return {x.get("Id"): x for x in g}
        except Exception:
            print(f"  [snap] 非 JSON 回應，10s 後重試 ({r.status_code}, len={len(r.text or '')})", flush=True)
            time.sleep(10)
    return {}


def main():
    print(f"[p18] ═══ 1. 靜置讀 n={ (snap().get(PURE) or {}).get('TotalMediaCount') } ═══", flush=True)

    print("[p18] ═══ 2. withDefault=true 全景（獵預設分組）═══", flush=True)
    d0 = snap(False)
    d1 = snap(True)
    for k, v in d1.items():
        if k not in d0:
            print(f"  預設組: {k[:8]} name={v.get('Name')!r} type={v.get('ChannelType')} n={v.get('TotalMediaCount')}", flush=True)
    print(f"  (預設組數: {len(d1) - len(d0)})", flush=True)

    print("[p18] ═══ 3. batch[C1,C2] 對新組 ═══", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
               data=[("groupId", PURE), ("channelIds", f"{C1},{C2}")], timeout=60)
    print(f"  batch: {r.status_code} {(r.text or '')[:50]}", flush=True)
    marks = (3, 10, 25, 50, 90)
    out, prev, nmax = [], 0, 0
    for t in marks:
        time.sleep(t - prev)
        prev = t
        v = (snap().get(PURE) or {}).get("TotalMediaCount") or 0
        out.append((t, v))
        nmax = max(nmax, v)
    print(f"  延遲讀: {out}", flush=True)
    if nmax >= 2:
        print("[p18] ✓✓✓ 新組 n=2 — C1 回歸！", flush=True)
    else:
        print("[p18] ═══ 4. 防護＋單補嘗試 ═══", flush=True)
        if nmax == 0:
            OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
                   data=[("groupId", PURE), ("channelIds", C2)], timeout=60)
            time.sleep(3)
        OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
               data=[("groupId", PURE), ("channelIds", C1)], timeout=60)
        time.sleep(3)
        v = (snap().get(PURE) or {}).get("TotalMediaCount")
        print(f"  單補後 n={v}", flush=True)

    print("[p18] ═══ 終態全景 ═══", flush=True)
    for k, v in snap().items():
        print(f"  GRP {k[:8]} name={v.get('Name')!r} type={v.get('ChannelType')} n={v.get('TotalMediaCount')}", flush=True)
    print("[p18] done", flush=True)


if __name__ == "__main__":
    main()
