#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe23.py — 客戶端機制移植前置：挖掘網頁後台（my.eudic.net）
分組管理的確切呼叫。登入態 session 對同主機網頁直接有效。
① 我方組現況 ② 候選管理頁掃描（登入態＋導航連結萃取）③ JS bundle 獵捕"""
import os, sys, re, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
      "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
      "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}


def get(url):
    return OB.req("GET", url, data="", headers=UA, auth_check=False, timeout=45)


def greps(body, pattern, ctx=130, limit=8):
    out, seen = [], set()
    for m in re.finditer(pattern, body, re.I):
        s = max(0, m.start() - ctx); e = min(len(body), m.end() + ctx)
        frag = re.sub(r"\s+", " ", body[s:e])
        if frag in seen:
            continue
        seen.add(frag); out.append(frag)
        if len(out) >= limit:
            break
    return out


def main():
    OB.login()
    print("[p23] ═══ 0. 我方組現況 ═══", flush=True)
    r = OB.req("POST", f"{OB.BASE}/ting/GetPrivateGroups?withDefault=false", data="", timeout=40)
    try:
        for v in (r.json().get("channelList", {}).get("UploadedChannels") or []):
            if "On Being" in (v.get("Name") or ""):
                print(f"  組 n={v.get('TotalMediaCount')} type={v.get('ChannelType')}", flush=True)
    except Exception:
        print("  snap parse fail", flush=True)

    print("[p23] ═══ 1. 網頁後台頁面掃描 ═══", flush=True)
    pages = {}
    for u in ["https://my.eudic.net/",
              "https://my.eudic.net/ting/my",
              "https://my.eudic.net/ting/index",
              "https://my.eudic.net/OpenDict/My",
              "https://my.eudic.net/ting/mychannels"]:
        try:
            r = get(u)
            body = r.text or ""
            pages[u] = body
            title = re.search(r"<title>(.*?)</title>", body, re.S)
            logged = ("心态好的树懒" in body) or ("sign_out" in body) or ("退出登录" in body) or ("退出登錄" in body)
            print(f"  {u} → {r.status_code} len={len(body)} title={(title.group(1)[:36] if title else '?')} logged={logged}", flush=True)
            for frag in greps(body, r"(privategroup|groupid|分組|dragbox|addchannel|我的频道|我的頻道)"):
                print(f"    ~ {frag[:230]}", flush=True)
        except Exception as ex:
            print(f"  {u} err {str(ex)[:80]}", flush=True)

    print("[p23] ═══ 2. 導航連結萃取 ═══", flush=True)
    links = set()
    for body in pages.values():
        for m in re.finditer(r'href="(/[^"]*)"', body):
            links.add(m.group(1))
    interesting = [l for l in links if any(k in l.lower() for k in ("ting", "channel", "group", "dict", "open", "manage", "my"))]
    for l in sorted(interesting)[:25]:
        print(f"  link: {l}", flush=True)

    print("[p23] ═══ 3. JS bundle 獵捕 ═══", flush=True)
    srcs = set()
    for body in pages.values():
        for m in re.finditer(r'<script[^>]+src="([^"]+)"', body):
            src = m.group(1)
            if src.startswith("//"):
                src = "https:" + src
            elif src.startswith("/"):
                src = OB.BASE + src
            elif not src.startswith("http"):
                src = OB.BASE + "/" + src
            srcs.add(src)
    print(f"  scripts 共 {len(srcs)}", flush=True)
    hit = 0
    for src in sorted(srcs):
        if any(x in src.lower() for x in (".css", "jquery", "bootstrap", "vue", "react", "analytics", "baidu", "google", "cnzz")):
            continue
        try:
            r = get(src)
            body = r.text or ""
            hits = greps(body, r"(AddChannelsToPrivateGroup|RemoveChannel|SavePrivateGroup|UpdatePrivateGroup|GetPrivateGroup|dragBox|groupId)", ctx=180, limit=7)
            if hits:
                hit += 1
                print(f"  JS HIT {src} len={len(body)}", flush=True)
                for h in hits:
                    print(f"    » {h[:340]}", flush=True)
        except Exception:
            pass
    if not hit:
        print("  無 JS 命中", flush=True)
    print("[p23] done", flush=True)


if __name__ == "__main__":
    main()
