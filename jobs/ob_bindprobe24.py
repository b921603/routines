#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jobs/ob_bindprobe24.py — /Ting/group 網頁分組管理頁解剖：
① 頁面 HTML 的 inline JS 端點收割（url:/$.post/$.get/action=）
② group 相關片段上下文 dump ③ 頁面專屬 JS 檔全文獵捕 ④ 全部端點清單"""
import os, sys, re, json, time
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "podcast"))
import ob_update as OB

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
      "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
      "Referer": "https://my.eudic.net/Ting/group"}


def get(url):
    return OB.req("GET", url, data="", headers=UA, auth_check=False, timeout=45)


def greps(body, pattern, ctx=240, limit=12):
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


def harvest_urls(b, urls):
    for m in re.finditer(r"""(?:url|action)\s*[:=]\s*['"]([^'"]{3,110})['"]""", b):
        urls.add(m.group(1))
    for m in re.finditer(r"""\$\.post\(\s*['"]([^'"]{3,110})['"]""", b):
        urls.add(m.group(1))
    for m in re.finditer(r"""\$\.get\(\s*['"]([^'"]{3,110})['"]""", b):
        urls.add(m.group(1))


def main():
    OB.login()
    print("[p24] ═══ 1. /Ting/group 頁面 ═══", flush=True)
    r = get("https://my.eudic.net/Ting/group")
    body = r.text or ""
    title = re.search(r"<title>(.*?)</title>", body, re.S)
    print(f"  {r.status_code} len={len(body)} title={(title.group(1)[:40] if title else '?')}", flush=True)
    urls = set()
    harvest_urls(body, urls)
    print(f"  inline 端點: {sorted(urls)[:20]}", flush=True)
    print("[p24] ═══ 2. group/頻道片段上下文 ═══", flush=True)
    for frag in greps(body, r"(AddChannel|RemoveChannel|PrivateGroup|groupId|channelIds|dragBox|/Ting/[A-Za-z]+)", ctx=240, limit=14):
        print(f"  » {frag[:480]}", flush=True)
    print("[p24] ═══ 3. 頁面 JS 全文獵捕 ═══", flush=True)
    srcs = set()
    for m in re.finditer(r'<script[^>]+src="([^"]+)"', body):
        src = m.group(1)
        if src.startswith("//"):
            src = "https:" + src
        elif src.startswith("/"):
            src = OB.BASE + src
        elif not src.startswith("http"):
            src = OB.BASE + "/" + src
        srcs.add(src)
    print(f"  scripts {len(srcs)}", flush=True)
    for src in sorted(srcs):
        if any(x in src.lower() for x in (".css", "jquery", "bootstrap", "vue", "react", "analytics", "baidu", "google", "cnzz", "common.min")):
            continue
        try:
            rr = get(src)
            b2 = rr.text or ""
            u2 = set()
            harvest_urls(b2, u2)
            hits = greps(b2, r"(AddChannel|RemoveChannel|PrivateGroup|groupId|channelIds|dragBox|Group)", ctx=200, limit=10)
            if u2 or hits:
                print(f"  JS {src} len={len(b2)}", flush=True)
                if u2:
                    print(f"    端點: {sorted(u2)[:25]}", flush=True)
                for h in hits:
                    print(f"    » {h[:400]}", flush=True)
        except Exception:
            pass
    print("[p24] ═══ 4. 全端點總表 ═══", flush=True)
    for u in sorted(urls):
        print(f"  {u}", flush=True)
    print("[p24] done", flush=True)


if __name__ == "__main__":
    main()
