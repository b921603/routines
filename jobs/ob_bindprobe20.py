#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe20.py — 收網：全景快照 → batch[C1,C2] → 長延遲讀 → 防護
→ 預設組獵捕 → 終態。"""
import os, sys, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

PURE = "e69d5b16-2fcd-475b-9305-cffc5ca22c12"
C1 = "372fa0de-b091-4d19-89f8-571e3b33b546"
C2 = "63de2485-3726-4b37-be23-9bb835d4e20f"


def snap(with_default=False):
    for _ in range(4):
        r = OB.req("POST", f"{OB.BASE}/ting/GetPrivateGroups?withDefault={'true' if with_default else 'false'}",
                   data="", timeout=40)
        try:
            g = (r.json().get("channelList", {}).get("UploadedChannels") or [])
            return {x.get("Id"): x for x in g}
        except Exception:
            print(f"  [snap] 節流中，20s 後重試 ({r.status_code}, len={len(r.text or '')})", flush=True)
            time.sleep(20)
    return {}


def main():
    OB.login()
    s0 = snap()
    v = (s0.get(PURE) or {})
    print(f"[p20] 起始: 正式組 name={v.get('Name')!r} type={v.get('ChannelType')} n={v.get('TotalMediaCount')}", flush=True)

    print("[p20] ═══ 1. batch[C1,C2] ═══", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
               data=[("groupId", PURE), ("channelIds", f"{C1},{C2}")], timeout=60)
    try:
        print(f"  batch: {r.status_code} {(r.text or '')[:60]}", flush=True)
    except Exception:
        print(f"  batch: {r.status_code}", flush=True)
    marks = (3, 10, 25, 50, 90)
    out, prev, nmax = [], 0, 0
    for t in marks:
        time.sleep(t - prev)
        prev = t
        try:
            v2 = (snap().get(PURE) or {}).get("TotalMediaCount") or 0
        except Exception:
            v2 = 0
        out.append((t, v2))
        nmax = max(nmax, v2)
    print(f"  延遲讀: {out}", flush=True)

    if nmax < 2:
        print("[p20] ═══ 2. 防護＋單補 ═══", flush=True)
        if nmax == 0:
            OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
                   data=[("groupId", PURE), ("channelIds", C2)], timeout=60)
            time.sleep(3)
        OB.req("POST", f"{OB.BASE}/ting/AddChannelsToPrivateGroup",
               data=[("groupId", PURE), ("channelIds", C1)], timeout=60)
        time.sleep(3)
        for t in (5, 15, 40):
            time.sleep(t if t == 5 else (15 if t == 15 else 25))
            nmax = max(nmax, (snap().get(PURE) or {}).get("TotalMediaCount") or 0)
        print(f"  單補後 max n={nmax}", flush=True)

    print(f"[p20] {'✓✓✓ n=2 達成' if nmax >= 2 else 'n=' + str(nmax) + '（未達 2）'}", flush=True)
    print("[p20] ═══ 3. 預設組獵捕 ═══", flush=True)
    s1 = snap(True)
    extra = {k: v for k, v in s1.items() if k not in s0}
    print(f"  預設組數: {len(extra)}", flush=True)
    for k, v in extra.items():
        print(f"  預設 {k[:8]} name={v.get('Name')!r} n={v.get('TotalMediaCount')}", flush=True)
    print("[p20] ═══ 終態全景 ═══", flush=True)
    for k, v in snap().items():
        print(f"  GRP {k[:8]} name={v.get('Name')!r} type={v.get('ChannelType')} n={v.get('TotalMediaCount')}", flush=True)
    print("[p20] done", flush=True)


if __name__ == "__main__":
    main()
