#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe25.py — 抓網頁後台 JS 中四個關鍵呼叫的完整 payload：
AddChannelsToPrivateGroup / RemoveChannelsToPrivateGroup / OrderUserGroupChannels /
DeletePrivateGroup 的 ±750 字上下文（data 構造、鍵名、格式）。＋我方組現況。"""
import os, sys, re, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
      "Referer": "https://my.eudic.net/Ting/group"}


def get(url):
    return OB.req("GET", url, data="", headers=UA, auth_check=False, timeout=45)


def ctx_dump(body, needle, before=250, after=750, tag=""):
    for m in re.finditer(re.escape(needle), body):
        s = max(0, m.start() - before); e = min(len(body), m.end() + after)
        frag = re.sub(r"\s+", " ", body[s:e])
        print(f"  ──[{tag}]── {frag}", flush=True)
        print(f"  ──[/]──", flush=True)


def main():
    OB.login()
    print("[p25] ═══ 0. 我方組現況 ═══", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/GetPrivateGroups?withDefault=false", data="", timeout=40)
    try:
        for v in (r.json().get("channelList", {}).get("UploadedChannels") or []):
            if "On Being" in (v.get("Name") or ""):
                print(f"  組 gid={v.get('Id')} n={v.get('TotalMediaCount')} type={v.get('ChannelType')}", flush=True)
    except Exception as ex:
        print(f"  snap fail {str(ex)[:60]}", flush=True)

    print("[p25] ═══ 1. 分組頁 JS 抓取 ═══", flush=True)
    r0 = get("https://my.eudic.net/Ting/group")
    body0 = r0.text or ""
    srcs = set()
    for m in re.finditer(r'<script[^>]+src="([^"]+)"', body0):
        src = m.group(1)
        if src.startswith("//"):
            src = "https:" + src
        elif src.startswith("/"):
            src = OB.BASE + src
        elif not src.startswith("http"):
            src = OB.BASE + "/" + src
        srcs.add(src)
    target = None
    for src in sorted(srcs):
        if any(x in src.lower() for x in (".css", "jquery", "bootstrap", "vue", "react", "analytics", "baidu", "google", "cnzz")):
            continue
        try:
            rr = get(src)
            b = rr.text or ""
            if "AddChannelsToPrivateGroup" in b:
                target = (src, b)
                break
        except Exception:
            pass
    if not target:
        print("  未找到含 AddChannels 的 JS——fallback 抓 inline", flush=True)
        target = ("inline", body0)
    src, b = target
    print(f"  目標 JS: {src} len={len(b)}", flush=True)

    print("[p25] ═══ 2. AddChannels 完整上下文 ═══", flush=True)
    ctx_dump(b, "AddChannelsToPrivateGroup", 300, 750, "ADD")
    print("[p25] ═══ 3. RemoveChannels 完整上下文 ═══", flush=True)
    ctx_dump(b, "RemoveChannelsToPrivateGroup", 300, 750, "REMOVE")
    print("[p25] ═══ 4. OrderUserGroupChannels 上下文 ═══", flush=True)
    ctx_dump(b, "OrderUserGroupChannels", 200, 600, "ORDER")
    print("[p25] ═══ 5. DeletePrivateGroup 上下文 ═══", flush=True)
    ctx_dump(b, "DeletePrivateGroup", 200, 600, "DEL")
    print("[p25] done", flush=True)


if __name__ == "__main__":
    main()
