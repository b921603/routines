"""B1：eudic_slots.py 三倉副本漂移比對（零網路純函式）。

規則：以 git blob 規則（sha1(b"blob <len>\\0" + bytes)）計算每份副本的 blob id，
並附 md5 供人讀。任意兩份內容不同 → 漂移，回報首個差異行號。
不寫入任何副本；同步決策屬於 B2 的閘，不在此處理。
"""
import hashlib


def git_blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def first_diff_line(a: bytes, b: bytes):
    """回傳兩段內容首個不同行的 1-based 行號；完全相同回 None。"""
    la, lb = a.decode("utf-8", "replace").splitlines(), b.decode("utf-8", "replace").splitlines()
    for i, (x, y) in enumerate(zip(la, lb), 1):
        if x != y:
            return i
    if len(la) != len(lb):
        return min(len(la), len(lb)) + 1
    return None


def compare_copies(copies: dict) -> dict:
    """copies: {label: bytes | None}；None 表示該倉無法取得（不計為漂移）。

    回傳 {"status": "ok"|"drift"|"insufficient",
          "copies": {label: {"md5","blob","bytes"} | None},
          "drift_pairs": [{"a","b","first_diff_line"}],
          "unavailable": [label...], "message": str}
    """
    present = {k: v for k, v in copies.items() if v is not None}
    unavailable = sorted(k for k, v in copies.items() if v is None)
    info = {}
    for k, v in copies.items():
        info[k] = None if v is None else {
            "md5": hashlib.md5(v).hexdigest(),
            "blob": git_blob_id(v),
            "bytes": len(v),
        }
    labels = sorted(present)
    pairs = []
    for i, a in enumerate(labels):
        for b in labels[i + 1:]:
            if present[a] != present[b]:
                pairs.append({"a": a, "b": b,
                              "first_diff_line": first_diff_line(present[a], present[b])})
    if len(present) < 2:
        status = "insufficient"
        msg = f"可比對副本不足（{len(present)}/{len(copies)}），無法判定"
    elif pairs:
        status = "drift"
        msg = "；".join(
            f"{p['a']} vs {p['b']}: md5 {info[p['a']]['md5'][:8]} ≠ {info[p['b']]['md5'][:8]}，首差異第 {p['first_diff_line']} 行"
            for p in pairs)
    else:
        status = "ok"
        msg = "三倉副本一致"
    if unavailable and status != "insufficient":
        msg += f"（無法取得：{', '.join(unavailable)}，未納入比對）"
    return {"status": status, "copies": info, "drift_pairs": pairs,
            "unavailable": unavailable, "message": msg}
