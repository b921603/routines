#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe19.py — 風控診斷：12KB 非 JSON 回應本體辨識＋跨端點抽查。
最低請求量（3 發）：login → GetPrivateGroups（本體前 500 字）→ GetPrivateChannels（前 200 字）。"""
import os, sys, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

OB.login()
print("[p19] login ok", flush=True)
r = OB.req("POST", f"{OB.BASE}/ting/GetPrivateGroups?withDefault=false", data="", timeout=40)
body = r.text or ""
print(f"[p19] GetPrivateGroups: {r.status_code} len={len(body)} ct={r.headers.get('Content-Type')}", flush=True)
print(f"  head: {body[:500]!r}", flush=True)
r2 = OB.req("POST", f"{OB.BASE}/ting/GetPrivateChannels?withDefault=false", data="", timeout=40)
b2 = r2.text or ""
print(f"[p19] GetPrivateChannels: {r2.status_code} len={len(b2)}", flush=True)
print(f"  head: {b2[:200]!r}", flush=True)
print("[p19] done", flush=True)
