"""B2：fleet-cross 同步閘（只讀，零網路，不替他倉寫入）。

規則：
- policies/policies.json 的 shared_modules 列出跨倉共用檔（本倉路徑）。
- 本次變更範圍（base..head）若改動任一共用檔，範圍內 commit 訊息必須對每個他倉附一行：
    SYNC: tff=synced
    SYNC: htf=deferred:<非空理由>
  缺任一他倉紀錄 → RED；deferred → AMBER 告警（不阻斷）。
- mode=block → RED 時 exit 1；mode=warn → 一律 exit 0（中止條件的降級開關）。
用法：python3 podcast/shared_sync_gate.py <base> <head>
"""
import json, os, re, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
POLICIES = os.path.join(ROOT, "policies", "policies.json")
SYNC_RE = re.compile(r"^SYNC:\s*(tff|htf)\s*=\s*(synced|deferred:(.+))\s*$", re.M)


def check(changed_files, commit_messages, cfg):
    """純函式。cfg 為 policies 的 shared_modules 區塊。回傳 (verdict, lines, exit_code)。"""
    mods = cfg.get("shared_modules", {})
    mode = cfg.get("mode", "block")
    main_to_mod = {m["main"]: name for name, m in mods.items()}
    touched = sorted({main_to_mod[f] for f in changed_files if f in main_to_mod})
    if not touched:
        return "GREEN", ["無共用檔改動"], 0

    recorded = {}
    for msg in commit_messages:
        for label, state, reason in SYNC_RE.findall(msg):
            recorded[label] = ("synced", None) if state == "synced" else ("deferred", reason.strip())

    red, amber = [], []
    for name in touched:
        raw_peers = mods[name]["peers"]
        peer_labels = list(raw_peers.keys()) if isinstance(raw_peers, dict) else list(raw_peers)
        for label in peer_labels:
            rec = recorded.get(label)
            if rec is None:
                red.append(f"{name}：改動了共用檔，缺少 SYNC: {label}=… 紀錄")
            elif rec[0] == "deferred":
                amber.append(f"{name}：{label} 延後同步（理由：{rec[1]}）")
    if red:
        verdict = "RED"
    elif amber:
        verdict = "AMBER"
    else:
        verdict = "GREEN"
    lines = [f"verdict={verdict}（mode={mode}）", f"改動共用檔：{', '.join(touched)}"]
    lines += [f"✗ {x}" for x in red] + [f"⚠ {x}" for x in amber]
    code = 1 if (verdict == "RED" and mode == "block") else 0
    return verdict, lines, code


def _git(args):
    return subprocess.run(["git", "-C", ROOT] + args, capture_output=True, text=True, check=True).stdout


def main(argv):
    if len(argv) != 3:
        print("usage: shared_sync_gate.py <base> <head>", file=sys.stderr)
        return 2
    base, head = argv[1], argv[2]
    cfg = json.load(open(POLICIES, encoding="utf-8")).get("shared_modules", {})
    cfg = {"shared_modules": cfg.get("modules", {}), "mode": cfg.get("gate_mode", "block")}
    changed = _git(["diff", "--name-only", f"{base}...{head}"]).splitlines()
    msgs = _git(["log", "--format=%B%x00", f"{base}..{head}"]).split("\x00")
    verdict, lines, code = check(changed, msgs, cfg)
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
