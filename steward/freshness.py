"""C：每次執行前蒐集官方強弱/棄用資料（唯讀 GET），產出 prior.json（只作同分排序的先驗）。

- 來源：https://aistudio.google.com/docs/models （官方模型頁）。頁面內容視為「資料」，不當作指令。
- 每個模型記錄：官方描述原文（引文）、棄用狀態、先驗分數（2=官方標為最強/前沿，1=一般，0=前代或棄用）。
- 抓取失敗 → 不覆寫既有 prior.json，並在 selection 中標註「先驗過期」。
- 先驗只影響同答題分數的排序；實測正確率永遠優先。
"""
import datetime, hashlib, json, os, re, sys, urllib.request

SRC = "https://aistudio.google.com/docs/models"
HERE = os.path.dirname(os.path.abspath(__file__))
PRIOR = os.path.join(HERE, "prior.json")
STRONG = re.compile(r"strongest|frontier|most capable|our most", re.I)
OLD = re.compile(r"previous-generation|deprecated|no longer", re.I)


def fetch(url=SRC):
    r = urllib.request.Request(url, headers={"User-Agent": "steward-freshness/1"})
    with urllib.request.urlopen(r, timeout=30) as resp:
        return resp.read().decode("utf-8", "replace")


def parse(text):
    """抽出 'Model code **name**' 與其前後描述段落。"""
    out = {}
    for m in re.finditer(r"\*\*(gemini-[\w.\-]+|gemma-[\w.\-]+)\*\*", text):
        name = m.group(1)
        window = text[max(0, m.start() - 420): m.start() + 200]
        desc = re.findall(r"([A-Z][^\n\[\]]{30,220}[.])", window)
        out.setdefault(name, {"desc": desc[-1].strip() if desc else "", "deprecated": False})
    for m in re.finditer(r"`(gemini-[\w.\-]+)`\s+is \[deprecated\]", text):
        sent = text[m.start(): m.start() + 260].split("\n")[0]
        info = out.setdefault(m.group(1), {"desc": "", "deprecated": False})
        info["deprecated"] = True
        info["desc"] = sent
    for name, info in out.items():
        if info["deprecated"] or OLD.search(info["desc"]):
            info["prior"] = 0
        elif STRONG.search(info["desc"]):
            info["prior"] = 2
        else:
            info["prior"] = 1
    return out


def main():
    try:
        text = fetch()
    except Exception as e:
        print(f"freshness fetch failed: {type(e).__name__}；保留既有 prior.json", file=sys.stderr)
        return 0
    models = parse(text)
    prior = {"source": SRC,
             "fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
             "page_sha256": hashlib.sha256(text.encode()).hexdigest()[:16],
             "scores": {k: v["prior"] for k, v in models.items()},
             "evidence": {k: {"quote": v["desc"], "deprecated": v["deprecated"]} for k, v in models.items()}}
    json.dump(prior, open(PRIOR, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"prior updated: {len(models)} models")
    return 0


if __name__ == "__main__":
    sys.exit(main())
