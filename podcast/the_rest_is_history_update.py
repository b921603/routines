#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""podcast/the_rest_is_history_update.py — The Rest Is History 引擎（2026-11-25 開坑，用戶令）。

管線：ensure_channel（冪等建頻道）→ RSS catalog（986 集全量可補完）→
guid 帳本（kill-safe）→ 下載 → 32k mono → >60min 分段 → 上傳 → 發文
（AI 字幕：>60min 集平台拒→自動 false）→ pit-status/1 → 輕審計 → ntfy。
模式：daily（預設，4 天窗最新優先）／backfill（PODCAST_BACKFILL=1，oldest-first drain）。
可補完性：simplecast feed 全量（986/986 enclosure）——無 feed-window 邊界。
簡介紀律：無「RSS 同步」類尾綴；官方逐字稿 feed 未提供（transcript_tag=false）不宣稱。
憑證：PODCAST_COOKIE（免登入）／SVC_USER+SVC_PASS／GH_TOKEN（槽位）／NTFY_URL。
"""
import os, re, io, json, math, shutil, time, html, subprocess, sys, unicodedata
from datetime import timezone
from email.utils import parsedate_to_datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib, threading
import requests

BASE = "https://my.eudic.net"
GENERATED_FROM = "engine-template@b614a55bfc35"
FEED = "https://feeds.megaphone.fm/GLT4787413333"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
SEG = 3600                      # 平台單篇音訊上限（秒）
SERIES_NAME = "The Rest Is History"   # 規範系列全名（series_anchor 鍵；scaffolder 自動替換為新節目全名）
CH_NAME = "The Rest Is History"            # 平台 IsBannedWords 拒全名（iter-3 實錘）→ 短名（節目通用名）
CH_NAME_CANDS = ["The Rest Is History", "The Rest Is History Podcast", "The Rest Is History Show", "The Rest Is History Audio"]
CH_DESC = "由著名歷史學家 Dominic Sandbrook 與 Tom Holland 主理，這檔節目將帶領聽眾穿梭於古羅馬興衰、冷戰風雲與世界文明的關鍵轉折點。節目摒棄枯燥的編年史堆砌，以極具魅力的英倫敘事與學術洞見，還原歷史現場的複雜人性與地緣邏輯。無論是戰爭史愛好者還是人文探索者，都能在兩位學者的深度對談中，獲得跨越時空的認知增量。"
MAX_PER_RUN = int(os.environ.get("THE_REST_IS_HISTORY_MAX_PER_RUN", "2"))
DAYS_WINDOW = 4
BACKFILL = os.environ.get("THE_REST_IS_HISTORY_BACKFILL", "") == "1"
BACKFILL_MAX = int(os.environ.get("THE_REST_IS_HISTORY_BACKFILL_MAX", "24"))
_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_LIB = os.path.join(_REPO, "lib")
if _LIB not in sys.path:
    sys.path.insert(0, _LIB)
try:
    import ntfy as _NTFY
except Exception:
    _NTFY = None
try:
    import media_core as _MC
except Exception:
    _MC = None
TRAIL = os.path.join(_REPO, "trail")
LEDGER = os.path.join(TRAIL, "done_the_rest_is_history.json")
PIT = os.path.join(TRAIL, "the_rest_is_history-pit.json")
CHFILE = os.path.join(TRAIL, "the_rest_is_history_channel.json")
PARTS = os.path.join(TRAIL, "the_rest_is_history_parts.jsonl")
THE_REST_IS_HISTORY_CHS = os.path.join(TRAIL, "the_rest_is_history_channels.json")   # 頻道登記簿（dedup 跨 repo 讀取）
BINDS = os.path.join(TRAIL, "the_rest_is_history_binds.json")      # 已綁分組的 cid 集合
DIRTY_FILE = os.path.join(TRAIL, "the_rest_is_history_dirty.json")  # 本輪有異動的頻道（供增量排序器使用）
RUN_STATUS_FILE = (
    os.environ.get("RUN_STATUS_FILE")
    or os.path.join(os.environ.get("TMPDIR", "/tmp"), "the_rest_is_history_run_status.json")
)
CH_CAP = int(os.environ.get("THE_REST_IS_HISTORY_CHANNEL_CAPACITY", "100"))
DELTA_ONLY = os.environ.get("THE_REST_IS_HISTORY_DELTA_ONLY", "") == "1"
DISABLE_GIT_PROGRESS = os.environ.get("THE_REST_IS_HISTORY_DISABLE_GIT_PROGRESS", "") == "1"
SHOW_FAMILY_OVERRIDE = ""
CID_ENV_KEY = "THE_REST_IS_HISTORY_CID"
SHOW_LANG = "en"
MANAGED_CHANNELS_PATH = os.path.join(_REPO, "state", "managed_channels.json")
_DEFAULT_MANAGED_CHANNELS_PATH = os.path.abspath(MANAGED_CHANNELS_PATH)
_RUNTIME_MANAGED_IDS = set()

ChannelWriteGuardError = getattr(_MC, "ChannelWriteGuardError", PermissionError)
assert_writable_channel = getattr(_MC, "assert_writable_channel", None)


def configure_lang(lang="en"):
    """Switch the_rest_is_history_update platform endpoints to PLATFORM_PROFILES[lang] ('en' | 'es')."""
    global SHOW_LANG, BASE
    prof = _MC.get_platform_profile(lang) if (_MC is not None and hasattr(_MC, "get_platform_profile")) else {
        "lang": "en", "base": "https://my.eudic.net",
    }
    SHOW_LANG = prof["lang"]
    BASE = prof["base"]
    try:
        SES.headers["Referer"] = f"{BASE}/ting/index"
        SES.headers["Origin"] = BASE
        _SES_GEN[0] += 1
    except Exception:
        pass
    return prof


def _load_ob_managed_ids():
    """Build managed channel/group allowlist from state/managed_channels.json + env + show trail + runtime creates."""
    extra = set(_RUNTIME_MANAGED_IDS)
    for p in (THE_REST_IS_HISTORY_CHS, CHFILE, THE_REST_IS_HISTORY_GANCHOR, BINDS):
        data = rj(p)
        if isinstance(data, dict):
            for k in ("cid", "gid"):
                v = str(data.get(k) or "").strip().lower()
                if v:
                    extra.add(v)
            for m in (data.get("members") or []):
                v = str(m or "").strip().lower()
                if v:
                    extra.add(v)
        elif isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    v = str(item.get("cid") or item.get("gid") or "").strip().lower()
                    if v:
                        extra.add(v)
                elif isinstance(item, str) and item.strip():
                    extra.add(item.strip().lower())
    if _MC is not None and hasattr(_MC, "load_managed_channel_ids"):
        return _MC.load_managed_channel_ids(MANAGED_CHANNELS_PATH, extra=extra)
    return extra


_MANAGED_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _register_managed_id(cid, kind="channel", name=""):
    """Register newly created channel/group ID into runtime set (and managed_channels.json if real UUID)."""
    cid_n = str(cid or "").strip().lower()
    if not cid_n:
        return
    if _MC is not None and hasattr(_MC, "parse_channel_id_set"):
        if cid_n in _MC.parse_channel_id_set(os.environ.get("PROTECTED_CHANNEL_IDS", "")):
            return
    _RUNTIME_MANAGED_IDS.add(cid_n)
    # Only persist genuine 36-char UUIDs to disk (never mock test/preflight IDs like 'preflight-cid' / 'gid-new')
    if not _MANAGED_UUID_RE.match(cid_n):
        return
    if "unittest" in sys.modules and os.path.abspath(MANAGED_CHANNELS_PATH) == _DEFAULT_MANAGED_CHANNELS_PATH:
        return
    try:
        if os.path.isfile(MANAGED_CHANNELS_PATH):
            data = rj(MANAGED_CHANNELS_PATH, {"v": 1, "channels": {}, "groups": {}}) or {"v": 1, "channels": {}, "groups": {}}
            bucket = "groups" if kind == "group" else "channels"
            sec = data.setdefault(bucket, {})
            if cid_n not in sec:
                sec[cid_n] = {
                    "lang": SHOW_LANG,
                    "acct": (_SESS_ACCT[0] if "_SESS_ACCT" in globals() and _SESS_ACCT[0] else "main"),
                    "source": _eff_family(),
                    "name": html.unescape(name or SERIES_NAME),
                }
                wj(MANAGED_CHANNELS_PATH, data)
    except Exception:
        pass


_WRITE_ENDPOINT_TOKENS = (
    "uploadprivatemedia",
    "UpdatePrivateChannel",
    "DeletePrivateChannel",
    "OrderPriveteMedia",
    "OrderUserGroupChannels",
    "MoveMedia2Top",
    "AddChannelsToPrivateGroup",
    "BatchAiSubtitle",
)
_ID_IS_CHANNEL_ENDPOINTS = ("UpdatePrivateChannel", "DeletePrivateChannel")


def _extract_write_target_cids(url, data):
    """Extract target channel/group IDs from a write POST payload for mandatory write-guard verification.

    Note: on /ting/uploadprivatemedia, payload['id'] is an episode media_id (not a channelId),
    so 'id' is treated as a channel/group ID only on UpdatePrivateChannel / DeletePrivateChannel.
    """
    u = str(url or "")
    allow_id_key = any(tok in u for tok in _ID_IS_CHANNEL_ENDPOINTS)
    scalar_keys = ("channelId", "groupId", "id") if allow_id_key else ("channelId", "groupId")
    targets = []
    if isinstance(data, dict):
        for k in scalar_keys:
            v = data.get(k)
            if isinstance(v, str) and v.strip():
                targets.append(v.strip())
        cids_v = data.get("channelIds") or data.get("channelIds[]")
        if isinstance(cids_v, (list, tuple)):
            targets.extend(str(x).strip() for x in cids_v if str(x or "").strip())
    elif isinstance(data, (list, tuple)):
        valid_kv_keys = set(scalar_keys) | {"channelIds", "channelIds[]"}
        for kv in data:
            if isinstance(kv, (list, tuple)) and len(kv) == 2:
                k, v = str(kv[0]), str(kv[1] or "").strip()
                if k in valid_kv_keys and v:
                    targets.append(v)
    elif isinstance(data, str) and data.strip().startswith("{"):
        try:
            obj = json.loads(data)
            if isinstance(obj, dict):
                return _extract_write_target_cids(url, obj)
        except Exception:
            pass
    return targets


def _guard_write_request(method, url, data):
    """Enforce assert_writable_channel on all mutating channel/group HTTP endpoints."""
    if str(method).upper() != "POST" or _MC is None or not hasattr(_MC, "assert_writable_channel"):
        return
    u = str(url or "")
    matched = next((tok for tok in _WRITE_ENDPOINT_TOKENS if tok in u), None)
    if not matched:
        return
    targets = _extract_write_target_cids(u, data)
    if not targets:
        return
    managed_ids = _load_ob_managed_ids()
    for cid in targets:
        _MC.assert_writable_channel(cid, managed_ids=managed_ids, protected_ids=None, action=matched)


def _eff_family():
    return SHOW_FAMILY_OVERRIDE or "the_rest_is_history"


def _eff_label():
    return CH_NAME if SHOW_FAMILY_OVERRIDE else "The Rest Is History"


def _acct_is_vip(acct):
    if AL and hasattr(AL, "is_vip"):
        try:
            return bool(AL.is_vip(acct, lang=SHOW_LANG))
        except TypeError:
            return bool(AL.is_vip(acct))
    return acct == "main"
# 12-02 並行化（用戶核准）：3 worker 併行 + Stage #2 三段式動態背壓（5 槽位滿載）；
# 時間預算自限（240min）免 350min timeout 殺 run；集內以頻道 room 分塊，
# 塊內同 cid 無輪轉競態。
PAR_WORKERS = int(os.environ.get("THE_REST_IS_HISTORY_PAR_WORKERS", "3"))
TIME_BUDGET_MIN = int(os.environ.get("THE_REST_IS_HISTORY_TIME_BUDGET_MIN", "240"))
_LOCK = threading.Lock()          # ledger/have/marked/state/_THUMB/_EPART 共享狀態
_REQ_LOCK = threading.Lock()      # _last_req 節流計時鎖（不在鎖內 sleep）
_THUMB_LOCK = threading.Lock()    # 避免多 worker 重複上傳同一封面
_RELOGIN_LOCK = threading.Lock()  # 多 worker 併發 AuthError 序列化重登（避免重登未畢誤傷後續集）
_GIT_LOCK = threading.Lock()      # _git_progress 序列化（git index 競態）
_UP_LOCK = threading.Lock()       # 無 slot_controller 時的上傳備援鎖
_FF_LOCK = threading.Lock()       # ff_boot 三 thread 同 pid 暫存檔互踩（12-02 實證）
_WORKER_TLS = threading.local()   # 每 worker 獨立 requests.Session（避開 urllib3 跨執行緒競態）
_SES_GEN = [0]                    # login/ensure_acct 遞增，通知 worker 刷新 Cookie
_PART_DURS = {}                   # part_path -> duration_s（精準估計 fallback TTL）
_GIT_STATE = {"pending": 0, "last_ts": time.time()}
_T0 = time.time()                 # run 起點（時間預算計時）


def _time_left_ok():
    return (time.time() - _T0) < TIME_BUDGET_MIN * 60


def parts_marked():
    """已建立分片 resume 錨點 {(guid, part)}——kill-safe（tfs parts_ledger_mark 繼承）。"""
    out = set()
    try:
        with open(PARTS, encoding="utf-8") as f:
            for line in f:
                try:
                    j = json.loads(line)
                    out.add((j["guid"], j["part"]))
                except Exception:
                    pass
    except FileNotFoundError:
        pass
    return out


def parts_mark(guid, part, title, cid, mid):
    """單分片建立即記（mid 入帳＝dedup 正主錨點；隨增量 commit 落 git 跨 run 存活）。"""
    with open(PARTS, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.strftime("%F %T"), "guid": guid, "part": part,
                            "title": title[:80], "cid": cid, "mid": mid},
                           ensure_ascii=False) + "\n")


# ── 錯位自癒（12-04 用戶急件）：parts_mark 記的 cid 與官方編號區間不符 → 自動搬移 ──
_REPAIR = os.path.join(TRAIL, "the_rest_is_history_repair.json")   # {guid:part: 嘗試次數}（防 ntfy/呼叫風暴）
_REPAIR_MAX = 3


def _rewrite_mark_cid(guid, part, new_cid):
    """搬移成功後改寫 parts_mark 的 cid（同 guid+part 行）——偵測錨點跟著搬家，冪等。"""
    try:
        with open(PARTS, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return False
    out, ch = [], False
    for ln in lines:
        try:
            d = json.loads(ln)
            if (d.get("guid") == guid and int(d.get("part") or 1) == part
                    and d.get("cid") != new_cid):
                d["cid"] = new_cid
                ln = json.dumps(d, ensure_ascii=False)
                ch = True
        except Exception:
            pass
        out.append(ln)
    if ch:
        with open(PARTS, "w", encoding="utf-8") as f:
            f.write("\n".join(out) + "\n")
    return ch


def _has_title(cid, want_base, part, n):
    """清單直查（搬移驗證用唯一真相——建立型 API 教訓）。"""
    tb, ts = norm(want_base), norm("" if n == 1 else f"（{part}/{n}）")
    for pg in (0, 1):
        rr = req("GET", f"{BASE}/ting/GetPrivateMedias?sortby=0&page={pg}&channelId={cid}",
                 timeout=45)
        for b in re.split(r'<div class="dragBox">', rr.text or "")[1:]:
            tm = re.search(r'rl-title"[^>]*title="([^"]*)"', b)
            if not tm:
                continue
            lb = norm(html.unescape(tm.group(1)))
            if lb.startswith(tb) and (not ts or lb.endswith(ts)):
                return True
    return False


def _read_parts_marks():
    """Read PARTS jsonl → {(guid, part): cid} (last-write-wins)."""
    marks = {}
    try:
        with open(PARTS, encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line)
                    if d.get("guid"):
                        marks[(d["guid"], int(d.get("part") or 1))] = d.get("cid") or ""
                except Exception:
                    pass
    except FileNotFoundError:
        return {}
    return marks


def find_misplaced_local(catalog, marks=None):
    """0-network local misplaced check: inspect PARTS/THE_REST_IS_HISTORY_CHS/_REPAIR against catalog nums."""
    num_by = {e["guid"]: e for e in catalog if e.get("guid")}
    if not num_by:
        return {}
    if marks is None:
        marks = _read_parts_marks()
    if not marks:
        return {}
    tries = rj(_REPAIR, {}) or {}
    reg = rj(THE_REST_IS_HISTORY_CHS, []) or []
    by_cid = {r["cid"]: r for r in reg if r.get("cid")}
    bad = {}
    for (guid, part), mcid in marks.items():
        e = num_by.get(guid)
        r = by_cid.get(mcid)
        if not e or not mcid or not r:
            continue                           # 頻道不在登記簿→無從判定
        if (r.get("lo") or 1) <= e["num"] <= (r.get("hi") or CH_CAP):
            continue                           # ✓ 區間相符
        if int(tries.get(guid) or 0) >= _REPAIR_MAX:
            continue                           # 已達嘗試上限→靜默（ntfy 已報過）
        bad[guid] = e
    return bad


def repair_misplaced(catalog, ledger, cid):
    """12-04 用戶急件自癒 v2（實跑裁決：id-update 的 channelId 被平台無視，3/3 不搬）：
    偵測 parts_mark cid 區間不含官方編號 → **直接重貼**到正確區間頻（複用
    _process_episode：下載→轉碼→上傳→post 全鏈；have/marked 刻意放行本集）→
    清單驗證新頻有集 → 新 mark 落檔（jsonl 後寫覆蓋→偵測自然解除）。
    舊副本平台無刪除 API → ntfy 請用戶手動刪（先重貼後刪，兩序都收斂）。
    嘗試次數入 the_rest_is_history_repair.json（每 guid 上限3，防風暴）。回傳 (reposted, stuck)。"""
    marks = _read_parts_marks()
    bad = find_misplaced_local(catalog, marks=marks)
    if not bad:
        return 0, []
    tries = rj(_REPAIR, {}) or {}
    marked = parts_marked()                    # 重錨：清本 guid 的 resume 錨（允許重貼）
    reposted, stuck = 0, []
    for guid, e in sorted(bad.items(), key=lambda kv: kv[1]["num"]):
        exp_cid = channel_for_num(e["num"], cid)   # 目標區間（缺即建）
        routed_acct(exp_cid)                       # P2：修復目標頻先對齊帳號
        exp_reg = next((x for x in (rj(THE_REST_IS_HISTORY_CHS, []) or []) if x.get("cid") == exp_cid), {})
        exp_nm = exp_reg.get("name") or exp_cid
        tries[guid] = int(tries.get(guid) or 0) + 1
        wj(_REPAIR, tries)
        full = (ledger.get(guid) or {}).get("title") or f'{e["date"]:%F} {e["title"]}'
        try:
            marked_f = {(g, p) for (g, p) in marked if g != guid}
            cover = channel_cover_bytes(exp_cid)
            state = {"synced": 0, "failed": [], "consec_fail": 0, "deferred": 0}
            ok = _process_episode(e, exp_cid, cover, set(), marked_f, ledger, state)
            time.sleep(2)
            if ok and _has_title(exp_cid, full, 1,
                                 max([p for (g, p) in marks if g == guid] or [1])):
                reposted += 1
                marked |= marked_f
                log(f"🔧 錯位重貼 ✓ {full[:56]} → {exp_nm}")
            else:
                stuck.append(f"{full[:56]}（重貼失敗下輪續）")
                log(f"🔧 錯位重貼失敗 {full[:50]}（下輪續）")
        except Exception as ex:
            stuck.append(f"{full[:56]}（err {str(ex)[:40]}）")
            log(f"🔧 錯位重貼 err {str(ex)[:80]}")
    if reposted or stuck:
        msg = f"錯位自癒 v2：重貼 {reposted} 集到正確區間頻道。"
        if reposted:
            msg += "\n✅ 舊頻道的舊副本平台無刪除 API——請手動刪除（先重貼後刪，已安全）。"
        if stuck:
            msg += "\n⚠ 失敗（下輪自動重試，上限3）：\n" + "\n".join(
                "• " + s for s in stuck[:6])
        ntfy("THE_REST_IS_HISTORY 頻道錯位自癒", msg, 1 if stuck else 3)
    return reposted, stuck


def _git_progress():
    """增量 commit：每集進度即落 git（tfs git-as-queue 的 the_rest_is_history 版本——kill 後任何 runner 都看得到）。
    12-02 修：add 擴到整個 trail/（原只 add 兩檔→the_rest_is_history_group/binds/channels 未入 commit→
    pull --rebase 撞 unstaged 拒絕→本地進度永不 push 的洞）；pull 加 --autostash；
    衝突→abort＋ls-files -u 驗渣（殘渣交 trail step 收尾）。無新 commit 也照常 pull+push（flush 遺留）。"""
    if DISABLE_GIT_PROGRESS:
        return
    try:
        # 12-02 熱修：backfill step 無 git identity（trail step 才設）→ commit 靜默失敗、
        # 歷史 0 個 the_rest_is_history progress commit、git-as-queue 從未生效。此處自設 repo-local 身分。
        subprocess.run(["git", "config", "user.name", "the_rest_is_history-bot"],
                       check=False, capture_output=True, timeout=15)
        subprocess.run(["git", "config", "user.email", "b921603@users.noreply.github.com"],
                       check=False, capture_output=True, timeout=15)
        subprocess.run(["git", "add", "trail/"], check=False,
                       capture_output=True, timeout=30)
        if subprocess.run(["git", "diff", "--cached", "--quiet"],
                          capture_output=True).returncode != 0:
            subprocess.run(["git", "commit", "-q", "-m",
                            f"the_rest_is_history progress: {time.strftime('%H:%M:%S')} [skip ci]"], check=False,
                           capture_output=True, timeout=60)
        r = subprocess.run(["git", "pull", "--rebase", "--autostash", "-q"],
                           capture_output=True, timeout=90)
        if r.returncode == 0:
            subprocess.run(["git", "push", "-q", "origin", "main"],
                           capture_output=True, timeout=90)
        else:
            subprocess.run(["git", "rebase", "--abort"], capture_output=True, timeout=30)
            u = subprocess.run(["git", "ls-files", "-u"], capture_output=True, text=True)
            if u.stdout.strip():
                log(f"  progress: abort 後殘 U={u.stdout.split()[0]}（留 trail step 收尾）")
            log("  progress commit: rebase conflict — 本地保留（trail step 末再 push）")
    except Exception as ex:
        log(f"  progress commit err: {str(ex)[:60]}")


def _maybe_git_progress(force=False, every_eps=5, every_s=300.0):
    """批次落 git：每 5 集或每 5 分鐘 commit+push 一次（force=True 收尾 flush），消除高頻 rebase 衝突。"""
    with _GIT_LOCK:
        if not force:
            _GIT_STATE["pending"] += 1
        now = time.time()
        should_flush = (
            (force and _GIT_STATE["pending"] > 0)
            or _GIT_STATE["pending"] >= every_eps
            or (_GIT_STATE["pending"] > 0 and (now - _GIT_STATE["last_ts"]) >= every_s)
        )
        if not should_flush:
            return False
        _git_progress()
        _GIT_STATE["pending"] = 0
        _GIT_STATE["last_ts"] = time.time()
        return True


AUD = os.path.join(_REPO, "state", "the_rest_is_history_audio")

SES = requests.Session()


def rj(p, d=None):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return d


def wj(p, d):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)
    os.replace(tmp, p)


def log(m):
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def retry(fn, tries=6, pause=8):
    for k in range(tries):
        try:
            return fn()
        except Exception as ex:
            log(f"  retry{k}: {str(ex)[:90]}")
            time.sleep(pause)
    raise RuntimeError("retry exhausted")


def retry_backoff(fn, pauses=(20, 45, 90, 180, 300)):
    """上傳退避重試：Eudic『保存異常，請重試』為伺服器端暫時性 500——長間隔退避（11-25 the_rest_is_history 首航教訓）。"""
    for k, p in enumerate(pauses):
        try:
            return fn()
        except Exception as ex:
            log(f"  backoff{k}: {str(ex)[:90]} → 等待 {p}s")
            time.sleep(p)
    raise RuntimeError("backoff exhausted")


def ntfy(title, body, prio=3):
    if _NTFY is not None:
        _NTFY.send(title, body, prio=prio, tags=["podcast"], log=log)
        return
    # Standalone fallback — uses requests.post directly, NEVER authenticated SES
    n = os.environ.get("NTFY_URL", "").strip()
    if not n:
        return
    try:
        from urllib.parse import urlsplit
        if "://" in n:
            parts = urlsplit(n)
            if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
                return
            path_clean = (parts.path or "").strip("/")
            if not path_clean:
                return
            if "/" in path_clean:
                prefix, topic = path_clean.rsplit("/", 1)
                root = f"{parts.scheme.lower()}://{parts.netloc}/{prefix}/"
            else:
                topic = path_clean
                root = f"{parts.scheme.lower()}://{parts.netloc}/"
        else:
            root, topic = "https://ntfy.sh/", n.strip("/")
            if not topic or "/" in topic:
                return
        try:
            p = 3 if isinstance(prio, bool) else max(1, min(5, int(prio)))
        except (TypeError, ValueError):
            p = 3
        r = requests.post(root, timeout=30,
                          json={"topic": topic, "title": "" if title is None else str(title),
                                "message": "" if body is None else str(body),
                                "priority": p, "tags": ["podcast"]})
        if r.status_code != 200:
            log(f"ntfy HTTP {r.status_code}: {(r.text or '')[:80]}")
    except Exception as ex:
        log(f"ntfy err: {str(ex)[:60]}")


AuthError = _MC.AuthError if _MC else type("AuthError", (Exception,), {})
SlotBusyError = _MC.SlotBusyError if _MC else type("SlotBusyError", (Exception,), {})


GAP = 2.4                         # 寫操作全局最小間隔（preflight.py T6 斷言保留 2.4）
GAP_READ = 0.8                    # 唯讀 GET 輕量節流間隔
_last_req = [0.0]
_RELOGIN = [0]                    # mid-run relogin 次數（上限 1/run）

try:
    import slot_controller as SC
except Exception:
    SC = None

_UP_GATE = (
    SC.AdaptiveUploadGate(env_override=os.environ.get("THE_REST_IS_HISTORY_UP_CONCURRENCY"), log=log)
    if SC else None
)
_SLOT_CTRLS = {}                  # acct -> SC.SlotController


def _get_session():
    """主執行緒或測試替身直接用 SES；多 worker 執行緒各自持有 Cookie 同步的獨立 Session。"""
    if threading.current_thread() is threading.main_thread():
        return SES
    if not isinstance(SES, requests.Session):
        return SES
    if getattr(SES.request, "__self__", None) is not SES:
        return SES
    gen = _SES_GEN[0]
    wses = getattr(_WORKER_TLS, "ses", None)
    if wses is None or getattr(_WORKER_TLS, "gen", -1) != gen:
        if wses is not None:
            try:
                wses.close()
            except Exception:
                pass
        wses = requests.Session()
        wses.headers.update(dict(SES.headers))
        try:
            wses.cookies.update(SES.cookies)
        except Exception:
            pass
        _WORKER_TLS.ses = wses
        _WORKER_TLS.gen = gen
    return wses


def _reset_session_pool(ses):
    """SSLError / ConnectionError 時關閉舊連線池，避免重用半開壞連線。"""
    if not isinstance(ses, requests.Session):
        return
    try:
        ses.close()
    except Exception:
        pass
    if ses is not SES and getattr(_WORKER_TLS, "ses", None) is ses:
        _WORKER_TLS.ses = None


def req(method, url, *, data=None, timeout=60, tries=6, headers=None, files=None,
        auth_check=True):
    """Rate-gated（寫 GAP=2.4 / 讀 GAP_READ=0.8）＋auth 偵測＋斷連清池（單一純量 timeout）。"""
    _guard_write_request(method, url, data)
    if _MC is not None:
        return _MC.req_with_session(
            _get_session,
            method,
            url,
            data=data,
            files=files,
            headers=headers,
            timeout=timeout,
            tries=tries,
            auth_check=auth_check,
            gap_write=GAP,
            gap_read=GAP_READ,
            last_req=_last_req,
            req_lock=_REQ_LOCK,
            sleep_fn=time.sleep,
            log_fn=log,
            reset_pool_fn=_reset_session_pool,
            retry_exc_hook=(SC.is_storm_error if SC else None),
            auth_exc_cls=AuthError,
        )
    kw = {}
    if headers:
        kw["headers"] = headers
    if files:
        kw["files"] = files
    eff_timeout = float(timeout[1]) if isinstance(timeout, tuple) else timeout
    gap = GAP_READ if str(method).upper() == "GET" else GAP
    for k in range(tries):
        with _REQ_LOCK:
            now = time.time()
            wait = _last_req[0] + gap - now
            if wait > 0:
                _last_req[0] = now + wait + 0.15
            else:
                _last_req[0] = now
        if wait > 0:
            time.sleep(wait + 0.15)
        ses = _get_session()
        try:
            r = ses.request(method, url, data=data, timeout=eff_timeout, **kw)
            if auth_check and r.status_code in (302, 401):
                raise AuthError(f"HTTP {r.status_code} — cookie expired?")
            if (auth_check and r.status_code == 200
                    and "EudicWebSession" in (r.text or "")[:4000]
                    and "uploadprivatemedia" not in url):
                raise AuthError("redirected to login — cookie expired?")
            if r.status_code in (429, 502, 503, 504):
                raise IOError(f"HTTP {r.status_code}")
            return r
        except AuthError:
            raise
        except Exception as ex:
            if (SC and SC.is_storm_error(ex)) or isinstance(
                ex, (requests.exceptions.SSLError, requests.exceptions.ConnectionError)
            ):
                _reset_session_pool(ses)
            log(f"  http retry{k}: {str(ex)[:80]}")
            if k == tries - 1:
                raise
            time.sleep(6 + 6 * k)
    raise RuntimeError(f"http exhausted: {url[:80]}")


def login(force_password=False):
    raw = "" if force_password else os.environ.get("PODCAST_COOKIE", "")
    svc_u = os.environ.get("SVC_USER", "")
    svc_p = os.environ.get("SVC_PASS", "")
    if (not raw and not svc_u) and _MC is not None and hasattr(_MC, "resolve_account_creds"):
        mu, mp, mck = _MC.resolve_account_creds("main")
        svc_u = svc_u or mu
        svc_p = svc_p or mp
        if not force_password:
            raw = raw or mck
    if raw:
        SES.headers["Cookie"] = raw
        _SES_GEN[0] += 1
        try:
            req("GET", f"{BASE}/ting/GetPrivateChannels",
                headers={"X-Requested-With": "XMLHttpRequest"}, timeout=45)
            log("cookie OK（免登入）")
            return
        except Exception:
            log("cookie 失效 → 密碼登入")
    if _MC is not None and hasattr(_MC, "login_password"):
        raw = _MC.login_password(
            svc_u or os.environ["SVC_USER"],
            svc_p or os.environ["SVC_PASS"],
            base=BASE,
            lang=SHOW_LANG,
            timeout=45,
        )
    else:
        s = requests.Session()
        s.headers.update({**UA, "Referer": "https://dict.eudic.net/account/login"})
        s.get("https://dict.eudic.net/account/login",
              params={"returnUrl": "http://my.eudic.net/Account/Login"}, timeout=45)
        s.post("https://dict.eudic.net/Account/Login",
               params={"returnUrl": "http://my.eudic.net/Account/Login"},
               data={"UserName": svc_u or os.environ["SVC_USER"], "Password": svc_p or os.environ["SVC_PASS"],
                     "returnUrl": "http://my.eudic.net/Account/Login", "RememberMe": "true"},
               timeout=45, allow_redirects=True)
        ck = {c.name: c.value for c in s.cookies
              if (c.domain or "").endswith("eudic.net") and c.name not in
              ("__cf_bm", "cf_clearance", "__cf_chl")}
        raw = "; ".join(f"{k}={v}" for k, v in sorted(ck.items()))
        if "EudicWebSession" not in raw:
            raise RuntimeError("login did not yield session cookie")
    SES.headers["Cookie"] = raw
    _SES_GEN[0] += 1
    r = req("GET", f"{BASE}/ting/GetPrivateChannels",
            headers={"X-Requested-With": "XMLHttpRequest"}, timeout=45)
    if "UploadedChannels" not in (r.text or ""):
        raise RuntimeError("cookie verify failed")
    log("login OK")


# ---- P2 頻道→帳號路由（2026-12-05 機制，見 account_alloc.py / ACCOUNT-ALLOC.md）----
_SESS_ACCT = ["main"]              # 當前 session 所屬帳號（main thread 換頻時寫入）
_ACCT_NTFY = [False]               # fail-open 告警每 run 一次

try:
    import account_alloc as AL
except Exception:
    AL = None


_MAIN_CREDS = [None, None, None]   # 首次真切換前的 main 憑證快照（user/pass/cookie）


def ensure_acct(acct):
    """把 session 切到機制裁決的帳號；失敗 fail-open 留當前帳（絕不擋生產線）。
    main 憑證以「首次切換前快照」還原——切過艦後 env 已被覆寫，不能再讀 env。"""
    if not AL or not acct or acct == _SESS_ACCT[0]:
        return _SESS_ACCT[0]
    if _MAIN_CREDS[0] is None:
        mu = os.environ.get("SVC_USER", "")
        mp = os.environ.get("SVC_PASS", "")
        mck = os.environ.get("PODCAST_COOKIE", "")
        if not (mu or mck) and _MC is not None and hasattr(_MC, "resolve_account_creds"):
            mu, mp, mck = _MC.resolve_account_creds("main")
        _MAIN_CREDS[0] = mu
        _MAIN_CREDS[1] = mp
        _MAIN_CREDS[2] = mck
    if acct == "main":
        if not (_MAIN_CREDS[0] or _MAIN_CREDS[2]):
            log("  ⚠ main 憑證快照空——fail-open 留當前帳")
            return _SESS_ACCT[0]
        env_u, env_p, env_ck = _MAIN_CREDS[0], _MAIN_CREDS[1], _MAIN_CREDS[2]
    else:
        key_u, key_p = AL.creds_env(acct)
        env_u = os.environ.get(key_u) or ""
        env_p = os.environ.get(key_p, "")
        env_ck = ""
        if not env_u and _MC is not None and hasattr(_MC, "resolve_account_creds"):
            env_u, env_p, env_ck = _MC.resolve_account_creds(acct)
        if not env_u:
            log(f"  ⚠ acct={acct} 憑證 env {key_u} 缺——fail-open 留 {_SESS_ACCT[0]}")
            if not _ACCT_NTFY[0]:
                _ACCT_NTFY[0] = True
                ntfy("THE_REST_IS_HISTORY 頻道路由 fail-open",
                     f"缺 {key_u}——頻道仍以 {_SESS_ACCT[0]} 嘗試（會失敗重試）", 4)
            return _SESS_ACCT[0]
    old_u, old_p = os.environ.get("SVC_USER", ""), os.environ.get("SVC_PASS", "")
    old_ck = os.environ.pop("PODCAST_COOKIE", "")
    try:
        os.environ["SVC_USER"], os.environ["SVC_PASS"] = env_u, env_p
        if env_ck:
            os.environ["PODCAST_COOKIE"] = env_ck
        else:
            os.environ.pop("PODCAST_COOKIE", None)
        login()
        with _LOCK:
            _SESS_ACCT[0] = acct
            _THUMB["fid"] = ""
            _THUMB["ts"] = 0.0
            _EPART.clear()
        log(f"  ⇄ session → {acct}（已清 thumb/epart 快取）")
        return acct
    except Exception as ex:
        os.environ["SVC_USER"], os.environ["SVC_PASS"] = old_u, old_p
        if old_ck:
            os.environ["PODCAST_COOKIE"] = old_ck
        try:
            login()
        except Exception:
            pass
        log(f"  ⚠ login_as({acct}) 失敗 fail-open: {str(ex)[:70]}")
        return _SESS_ACCT[0]


def routed_acct(cid, source=None):
    """解析 cid 歸屬帳並對齊 session（含未映射就地 grandfather；錨定系列絕不誤歸 main）。→ acct"""
    if not AL or not cid:
        return _SESS_ACCT[0]
    eff_src = source or _eff_family()
    try:
        anchor = AL.series_anchor_of(SERIES_NAME) if hasattr(AL, "series_anchor_of") else None
    except Exception:
        anchor = None
    fallback_acct = anchor or _SESS_ACCT[0]
    try:
        a = AL.resolve(cid, current=fallback_acct, source=eff_src)
        return ensure_acct(a or fallback_acct)
    except Exception as ex:
        log(f"  resolve err: {str(ex)[:70]}")
        return ensure_acct(fallback_acct) if anchor and _SESS_ACCT[0] != anchor else _SESS_ACCT[0]


def ff_boot():
    sys_ff = shutil.which("ffmpeg")
    if sys_ff:
        return sys_ff                      # 優先使用系統預裝 ffmpeg（ubuntu runner 省 20-150s/run）
    if os.name == "nt":
        return "ffmpeg"                    # windows runner 自帶
    tgt = os.path.join(os.environ.get("TMPDIR", "/tmp"), "the_rest_is_history_ffmpeg", "ffmpeg")
    if os.path.isfile(tgt):
        return tgt
    with _FF_LOCK:                         # 12-02：三 worker 同 pid 寫同一 t0 → tarball 互踩損毀
        if os.path.isfile(tgt):            # lock 內 double-check（他 worker 已完成）
            return tgt
        return _ff_fetch(tgt)


def _ff_fetch(tgt):
    import tarfile, urllib.request
    try:
        urls = [("https://johnvansickle.com/ffmpeg/releases/"
                 "ffmpeg-release-amd64-static.tar.xz", "/ffmpeg"),
                ("https://github.com/BtbN/FFmpeg-Builds/releases/download/"
                 "latest/ffmpeg-master-latest-linux64-gpl.tar.xz", "/bin/ffmpeg")]
        d = os.path.dirname(tgt)
        os.makedirs(d, exist_ok=True)
        last = None
        for url, suf in urls:
            try:
                log(f"ffmpeg missing — fetching {url.split('/')[2]} …")
                t0 = os.path.join(d, f"ff-{os.getpid()}.tar.xz")
                urllib.request.urlretrieve(url, t0)
                with tarfile.open(t0) as tf:
                    for m in tf.getmembers():
                        if m.name.endswith(suf):
                            with open(tgt + ".part", "wb") as f:
                                f.write(tf.extractfile(m).read())
                            break
                    else:
                        raise RuntimeError("binary not in tarball")
                os.chmod(tgt + ".part", 0o755)
                os.replace(tgt + ".part", tgt)
                try:
                    os.remove(t0)
                except Exception:
                    pass
                return tgt
            except Exception as ex:
                last = ex
                log(f"  source failed: {str(ex)[:70]}")
        raise last
    except Exception as e:
        log(f"ffmpeg bootstrap failed: {e}")
        return None


def rss_items():
    r = retry(lambda: requests.get(FEED, headers=UA, timeout=90))
    txt = r.text or ""
    items = []
    for blk in re.findall(r"<item\b[^>]*>(.*?)</item>", txt, re.S | re.I):
        t = re.search(r"<title\b[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", blk, re.S | re.I)
        d = re.search(r"<pubDate\b[^>]*>(?:<!\[CDATA\[)?([^<]+?)(?:\]\]>)?</pubDate>", blk, re.I)
        enc = re.search(r"""<enclosure\b[^>]*\burl=["']([^"']+)["']""", blk, re.I)
        img = re.search(r"""<itunes:image\b[^>]*\bhref=["']([^"']+)["']""", blk, re.I) or \
            re.search(r"<image\b[^>]*>.*?<url\b[^>]*>([^<]+)</url>", blk, re.S | re.I)
        g = re.search(r"<guid\b[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</guid>", blk, re.S | re.I)
        de = re.search(r"<description\b[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</description>", blk, re.S | re.I)
        if not (t and d):
            continue
        try:
            dt = parsedate_to_datetime(html.unescape(d.group(1)).strip())
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        except Exception:
            continue
        items.append({"title": html.unescape(t.group(1)).strip(),
                      "date": dt,
                      "url": html.unescape(enc.group(1)) if enc else "",
                      "guid": html.unescape(g.group(1)).strip() if g
                              else (html.unescape(enc.group(1)) if enc else ""),
                      "desc": html.unescape(de.group(1)).strip() if de else "",
                      "img": html.unescape(img.group(1)).strip() if img else ""})
    return items


def norm(s):
    if _MC is not None and hasattr(_MC, "norm_text"):
        return _MC.norm_text(s)
    nfc = unicodedata.normalize("NFC", html.unescape(s or "")).lower()
    return re.sub(r"[\W_]+", "", nfc, flags=re.UNICODE)


def _banned_check(name):
    """IsBannedWords 語義（iter-5 實錘）：裸 bool——True=違禁／False=通過；
    兼容 dict 型 {success:false}=違禁（tfs_engine 老碼路徑）。"""
    rr = req("POST", f"{BASE}/ting/IsBannedWords",
             data={"name": name, "channelId": ""}, timeout=30)
    try:
        res = rr.json()
        if _MC is not None:
            return _MC.parse_banned_response(res)
        if isinstance(res, bool):
            return res
        if isinstance(res, dict):
            return res.get("success") is False
    except Exception:
        pass
    return False                             # 解析失敗≠違禁——照常嘗試


def channel_id(force=False):
    """CID 解析：secret THE_REST_IS_HISTORY_CID → trail/the_rest_is_history_channel.json → ensure（冪等自建）。
    頻道名多候選（iter-3：全名被 IsBannedWords 拒→依序試至過審）。"""
    cid = os.environ.get(CID_ENV_KEY, "")
    if cid and not force:
        return cid
    saved = rj(CHFILE, {}) or {}
    if saved.get("cid") and not force:
        return saved["cid"]
    # Stage #3: Align session to anchored account BEFORE searching GetPrivateChannels so an
    # unrelated channel of the same name on main can never hijack a newly onboarded fleet ship.
    _pre_anch = None
    if AL and hasattr(AL, "series_anchor_of"):
        try:
            _pre_anch = AL.series_anchor_of(SERIES_NAME)
        except Exception:
            _pre_anch = None
        if _pre_anch and _pre_anch != _SESS_ACCT[0]:
            ensure_acct(_pre_anch)
            if _SESS_ACCT[0] != _pre_anch:
                raise RuntimeError(f"anchored account {_pre_anch} unavailable (session={_SESS_ACCT[0]})")
    names = [saved.get("name")] if saved.get("name") else []
    names += [n for n in CH_NAME_CANDS if n not in names]
    r = req("GET", f"{BASE}/ting/GetPrivateChannels", timeout=45)
    have = {html.unescape(c.get("Name") or ""): c["Id"]
            for c in (r.json().get("channelList", {}).get("UploadedChannels") or [])}
    for nm in names:                          # 已存在的候選名優先（冪等）
        if nm in have:
            log(f"channel found: {nm} → {have[nm]}")
            _register_managed_id(have[nm], kind="channel", name=nm)
            if AL and _pre_anch and _pre_anch != "main" and have[nm]:
                try:
                    AL.record(have[nm], _SESS_ACCT[0], source=_eff_family(), origin="assigned",
                              name=nm, series=SERIES_NAME)
                except Exception:
                    pass
            wj(CHFILE, {"cid": have[nm], "name": nm, "at": time.strftime("%F %T")})
            return have[nm]
    for nm in names:                          # 逐候選過審→create
        if _banned_check(nm):
            log(f"  banned skip: {nm}")
            continue
        # P2：新頻先經機制分配（使用規範 SERIES_NAME，避免短名／4位數區段名失配 series_anchor）
        _acct = AL.assign_new(_eff_family(), series=SERIES_NAME) if AL else "main"
        if _acct is None:                       # 錨定系列無法定位帳號 → 不建頻（不 fail-open）
            log(f"  錨定系列建頻中止：{nm}")
            continue
        prev_acct = _SESS_ACCT[0]
        ensure_acct(_acct)
        if AL and _SESS_ACCT[0] != _acct:       # 會話未對齊錨定帳號 → 絕不在錯帳建頻
            log(f"  ⚠ 會話 {_SESS_ACCT[0]} ≠ 錨定 {_acct}——中止建頻（防錯帳）")
            ntfy(f"{_eff_label()} 建頻中止（錨定帳不符）", f"{nm}：會話 {_SESS_ACCT[0]} ≠ 錨定 {_acct}。未建立任何頻道。", 4)
            continue
        if _SESS_ACCT[0] != prev_acct:
            # 切換至目標帳號後重查既有頻道，避免 CHFILE 缺失時在艦帳重複建頻
            have = {html.unescape(c.get("Name") or ""): c["Id"]
                    for c in (req("GET", f"{BASE}/ting/GetPrivateChannels", timeout=45)
                              .json().get("channelList", {}).get("UploadedChannels") or [])}
            for existing in names:
                if existing in have:
                    log(f"channel found ({_acct}): {existing} → {have[existing]}")
                    _register_managed_id(have[existing], kind="channel", name=existing)
                    if AL and have[existing]:
                        AL.record(have[existing], _acct, source=_eff_family(), origin="assigned",
                                  name=existing, series=SERIES_NAME)
                    wj(CHFILE, {"cid": have[existing], "name": existing, "at": time.strftime("%F %T")})
                    return have[existing]
        r = req("POST", f"{BASE}/ting/CreatePrivateChannel",
                data={"name": nm, "thumb": "", "channelType": "",
                      "description": CH_DESC}, timeout=45)
        if r.status_code == 200 and '"success":true' in (r.text or "").replace(" ", ""):
            log(f"channel created: {nm}")
            have = {html.unescape(c.get("Name") or ""): c["Id"]
                    for c in (req("GET", f"{BASE}/ting/GetPrivateChannels", timeout=45)
                              .json().get("channelList", {}).get("UploadedChannels") or [])}
            if nm in have:
                _register_managed_id(have[nm], kind="channel", name=nm)
                if AL and have[nm]:
                    AL.record(have[nm], _acct, source=_eff_family(), origin="assigned",
                              name=nm, series=SERIES_NAME)
                wj(CHFILE, {"cid": have[nm], "name": nm, "at": time.strftime("%F %T")})
                return have[nm]
        log(f"  create fail: {r.status_code} {(r.text or '')[:60]}")
        time.sleep(3)
    raise RuntimeError(f"all channel-name candidates rejected/banned: {names}")


def have_titles(cid):
    out = set()
    for pg in range(50):      # 3 頁上限會讓 dup 防線對舊集失效（tfs 繼承審計缺口 E）
        r = req("GET", f"{BASE}/ting/GetPrivateMedias?sortby=0&page={pg}&channelId={cid}",
                timeout=45)
        got = 0
        for x in re.split(r'<div class="dragBox">', r.text or "")[1:]:
            tm = re.search(r'rl-title"[^>]*title="([^"]*)"', x)
            if tm:
                out.add(norm(html.unescape(tm.group(1))))
                got += 1
        if not got:
            break
    return out


def get_private_channel(cid):
    """O(1) 單頻查詢（462 B JSON，E5 實測 0.62s）——取代拉取全帳 60 頻道。失敗回 None 供降級。"""
    if not cid:
        return None
    try:
        r = req("GET", f"{BASE}/ting/GetPrivateChannel?channelId={cid}",
                headers={"X-Requested-With": "XMLHttpRequest"}, timeout=45)
        j = r.json()
        if isinstance(j, dict) and j.get("success") and isinstance(j.get("channelInfo"), dict):
            return j["channelInfo"]
    except AuthError:
        raise
    except Exception:
        pass
    return None


def channel_cover_bytes(cid):
    ch = get_private_channel(cid)
    if ch is None:
        r = req("GET", f"{BASE}/ting/GetPrivateChannels", timeout=45)
        ch = next((c for c in (r.json().get("channelList", {}).get("UploadedChannels") or [])
                   if c.get("Id") == cid), None)
    if ch:
        u = ch.get("Thumb") or ch.get("ThumbUrl") or ""
        if u and "default.png" not in u:
            img = requests.get(u, headers=UA, timeout=60).content
            try:
                from PIL import Image
                im = Image.open(io.BytesIO(img)).convert("RGB")
                if max(im.size) > 1280:
                    im.thumbnail((1280, 1280), Image.LANCZOS)
                    buf = io.BytesIO()
                    im.save(buf, "JPEG")
                    return buf.getvalue()
                return img
            except Exception:
                return img
    return None


def upload_thumb(img):
    """UploadTingFile?type=thumb → fileId（兩步式流程；小檔不卡在慢速 media 上傳鎖後面；>1.99M 自動壓縮至接近 2M）。"""
    if img and _MC is not None and hasattr(_MC, "fit_thumb_bytes"):
        orig_len = len(img)
        img = _MC.fit_thumb_bytes(img)
        if len(img) < orig_len:
            log(f"  thumb compress: {orig_len // 1024}KB -> {len(img) // 1024}KB")
    too_large_toks = getattr(_MC, "THUMB_TOO_LARGE_TOKENS", ("不能超过", "不能超過", "切割后上传", "切割後上傳"))
    for i in range(6):
        busy = False
        try:
            r = req("POST", f"{BASE}/ting/UploadTingFile?type=thumb",
                    files={"file": ("cover.jpg", img, "image/jpeg")}, timeout=180)
            j = r.json()
            if j.get("success") and (j.get("fileId") or j.get("result")):
                return j.get("fileId") or j.get("result").split("/")[-1]
            txt = r.text or ""
            if any(tok in txt for tok in too_large_toks):
                log(f"  thumb rejected (size): {txt[:90]}")
                return None
            busy = "处理程序" in txt or "还在处理" in txt
            log(f"  thumb try{i}: {txt[:90]}")
        except AuthError:
            raise
        except Exception as ex:
            log(f"  thumb try{i} err: {str(ex)[:70]}")
        time.sleep(45 if busy else min(3 + 3 * i, 18))
    return None


_THUMB = {"fid": "", "ts": 0.0}
_THUMB_TTL_S = 60.0


def thumb_fid(img):
    """頻道封面快取（~60s TTL 防目標平台 ~80s fid GC；執行緒安全，ts 記於 upload_thumb() 成功後）。"""
    if not img:
        return ""
    with _THUMB_LOCK:
        with _LOCK:
            now = time.time()
            if _THUMB.get("fid") and (now - (_THUMB.get("ts") or 0.0)) <= _THUMB_TTL_S:
                return _THUMB["fid"]
        fid = upload_thumb(img) or ""
        with _LOCK:
            if fid:
                _THUMB["fid"] = fid
                _THUMB["ts"] = time.time()
            else:
                _THUMB["fid"] = ""
                _THUMB["ts"] = 0.0
            return _THUMB["fid"]


def upload_media(path):
    """UploadTingFile?type=media → fileId。
    Stage #2 E4 自適應併發閘門（K_up ∈ {1,2,3}、2s 錯峰建連、純量 timeout=1800、
    遇 SSLError/ConnectionResetError/ConnectTimeout 立即熔斷清池並降回 K_up=1 冷卻 300s）。"""
    with open(path, "rb") as _f:
        payload = _f.read()
    timeout = int(os.environ.get("THE_REST_IS_HISTORY_MEDIA_TIMEOUT", "1800"))
    t0 = time.time()
    for i in range(3):
        if time.time() - t0 > 1500:
            log(f"  upload 預算盡（{int(time.time() - t0)}s）— 放棄本檔")
            return None
        busy = False
        try:
            gate_ctx = _UP_GATE.slot() if _UP_GATE is not None else _UP_LOCK
            with gate_ctx:
                t_up = time.time()
                # tries=1：任何 SSLError/ConnectionResetError/ConnectTimeout 立刻脫離 gate 並觸發
                # _UP_GATE.record_storm_error()（絕不在 gate 內吞錯空等或污染 EMA 誤升 K_up）
                r = req("POST", f"{BASE}/ting/UploadTingFile?type=media",
                        files={"file": (os.path.basename(path), payload, "audio/mpeg")},
                        timeout=timeout, tries=1)
                dt_up = max(0.001, time.time() - t_up)
            j = r.json()
            if j.get("success") and (j.get("fileId") or j.get("result")):
                if _UP_GATE is not None:
                    _UP_GATE.record_success(len(payload), dt_up)
                return j.get("fileId") or j.get("result").split("/")[-1]
            busy = "处理程序" in (r.text or "") or "还在处理" in (r.text or "")
            log(f"  upload try{i}: {(r.text or '')[:90]}")
        except AuthError:
            raise
        except Exception as ex:
            if _UP_GATE is not None and SC and SC.is_storm_error(ex):
                _UP_GATE.record_storm_error(ex)
                _reset_session_pool(_get_session())
            log(f"  upload try{i} err: {str(ex)[:70]}")
        if i < 2:
            time.sleep(45 if busy else min(6 + 6 * i, 18))
    return None


def plan_segments(dur_s):
    """平衡分段（Stage #2）：dur > 3580s → n_parts=ceil(dur/3540), seg_len=ceil(dur/n_parts)。
    例：120m02s (7202s) → 3 x 2401s (40m01s)，徹底消除 <5s 尾段被目標平台拒收。"""
    dur = math.ceil(max(0.0, float(dur_s or 0.0)))
    if dur <= 3580:
        return 1, dur
    n_parts = math.ceil(dur / 3540)
    seg_len = math.ceil(dur / n_parts)
    return n_parts, seg_len


def prep_audio(url, key):
    os.makedirs(AUD, exist_ok=True)
    raw = os.path.join(AUD, key + ".mp3")
    dst = os.path.join(AUD, key + "_32.mp3")
    if not (os.path.exists(dst) and os.path.getsize(dst) > 500_000):
        if not (os.path.exists(raw) and os.path.getsize(raw) > 1_000_000):
            log(f"  ↓ download {key}")
            subprocess.run(["curl", "-sL", "--retry", "3", url, "-H",
                            "User-Agent: Mozilla/5.0", "-o", raw, "--max-time", "1200"],
                           check=True)
        ff = ff_boot()
        if not ff:
            raise RuntimeError("ffmpeg bootstrap failed (source unreachable)")
        subprocess.run([ff, "-y", "-i", raw, "-ac", "1", "-b:a", "32k",
                        "-ar", "44100", dst], check=True, capture_output=True)
        log(f"  ⚙ 32k {os.path.getsize(raw)/1e6:.0f}→{os.path.getsize(dst)/1e6:.0f}MB")
        try:
            os.remove(raw)
        except Exception:
            pass
    else:
        ff = ff_boot()
        if not ff:
            raise RuntimeError("ffmpeg bootstrap failed (source unreachable)")
    d = subprocess.run([ff, "-i", dst], capture_output=True, encoding="utf-8", errors="replace").stderr
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", d)
    dur_f = (int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))) if m else 0.0
    n_parts, seg_len = plan_segments(dur_f)
    if n_parts <= 1:
        with _LOCK:
            _PART_DURS[dst] = dur_f if dur_f > 0 else None
        return [(dst, 1, 1)]
    base = dst.replace(".mp3", "")
    # 清除舊殘留分段，避免重試時多出舊 _pXX.mp3
    j_old = 0
    while os.path.exists(f"{base}_p{j_old:02d}.mp3"):
        try:
            os.remove(f"{base}_p{j_old:02d}.mp3")
        except Exception:
            pass
        j_old += 1
    # +5s 容錯（遠低於 3600s 上限），避免 VBR/幀邊界誤差在末尾切出 <5s 尾段
    seg_time = min(3580, seg_len + 5)
    subprocess.run([ff, "-y", "-i", dst, "-f", "segment", "-segment_time", str(seg_time),
                    "-c", "copy", base + "_p%02d.mp3"], check=True, capture_output=True)
    parts, i = [], 0
    while os.path.exists(f"{base}_p{i:02d}.mp3"):
        parts.append((f"{base}_p{i:02d}.mp3", i + 1, 0))
        i += 1
    n = len(parts)
    per_dur = (dur_f / n) if (dur_f > 0 and n > 0) else None
    with _LOCK:
        for p, _, _ in parts:
            _PART_DURS[p] = per_dur
    log(f"  ✂ {int(dur_f)//60}min → {n} balanced parts (~{seg_len//60}m{seg_len%60:02d}s)")
    return [(p, j + 1, n) for j, (p, _, _) in enumerate(parts)]


def strip_html(s):
    return re.sub(r"<[^>]+>", " ", s or "").strip()


SLOT_BUSY = ("处理程序", "资源处理", "资源进程", "还在处理")
try:
    import eudic_slots
except Exception:
    eudic_slots = None

_ACTIVE_LEASES = {}                # acct -> {"lease_id": str, "slots": int, "last_renew": float}
_LEASE_RETRY_AFTER = {}            # acct -> monotonic/epoch ts for short retry after transient acquire/renew err
LEASE_TTL_S = 1200                 # 20 分鐘租約
LEASE_RENEW_S = 600.0              # 每 10 分鐘續約一次
LEASE_RETRY_BACKOFF_S = 60.0       # 續約/重取失敗 60s 後重試（避免丟失租約整個班次）


def _effective_slots_mode():
    raw = (os.environ.get("SLOTS_MODE") or "").strip().lower()
    if raw in ("lease", "slot"):
        return raw
    return "lease" if BACKFILL else "slot"


def _ensure_shift_lease(acct):
    """回填開班取得單次 20m 粗粒度租約（main 硬鎖 4/5 保留快車道；fleet6591 可租 5/5）。"""
    acct = acct or "main"
    if _effective_slots_mode() != "lease":
        return None
    if not (eudic_slots and hasattr(eudic_slots, "acquire_lease")):
        return None
    gh_tok = os.environ.get("GH_TOKEN") or ""
    if not gh_tok:
        return None
    with _LOCK:
        cur = _ACTIVE_LEASES.get(acct)
        if cur:
            return cur
    try:
        lease = eudic_slots.acquire_lease(_eff_family(), gh_tok, acct=acct, ttl=LEASE_TTL_S, log=log)
    except Exception as ex:
        log(f"  slot lease acquire err@{acct}: {str(ex)[:70]}")
        lease = None
    if lease:
        rec = {
            "lease_id": lease["lease_id"],
            "slots": int(lease.get("slots") or eudic_slots.lease_cap_for(acct)),
            "last_renew": time.time(),
        }
        with _LOCK:
            _ACTIVE_LEASES[acct] = rec
        return rec
    return None


def _maybe_renew_shift_lease(acct):
    """熱迴圈中每 10 分鐘續約 1 次（零 per-segment commit）；短暫故障 60s 後自動重試／重取。"""
    acct = acct or "main"
    if _effective_slots_mode() != "lease":
        return
    if not (eudic_slots and hasattr(eudic_slots, "renew_lease")):
        return
    gh_tok = os.environ.get("GH_TOKEN") or ""
    if not gh_tok:
        return
    now = time.time()
    with _LOCK:
        rec = _ACTIVE_LEASES.get(acct)
        if not rec:
            if now < _LEASE_RETRY_AFTER.get(acct, 0.0):
                return
            _LEASE_RETRY_AFTER[acct] = now + LEASE_RETRY_BACKOFF_S
            need_reacquire = True
            lease_id = None
        else:
            if (now - rec.get("last_renew", 0.0)) < LEASE_RENEW_S:
                return
            need_reacquire = False
            lease_id = rec["lease_id"]
            # 先推進至 60s 後重試窗口（防並發執行緒風暴，且失敗時 60s 內自動重試而非苦等 10m 過期）
            rec["last_renew"] = now - LEASE_RENEW_S + LEASE_RETRY_BACKOFF_S
    if need_reacquire:
        _ensure_shift_lease(acct)
        return
    try:
        ok = eudic_slots.renew_lease(_eff_family(), lease_id, gh_tok, acct=acct, ttl=LEASE_TTL_S, log=log)
        if ok:
            with _LOCK:
                cur = _ACTIVE_LEASES.get(acct)
                if cur and cur.get("lease_id") == lease_id:
                    cur["last_renew"] = time.time()
                _LEASE_RETRY_AFTER.pop(acct, None)
        else:
            # 租約已過期或被回收→清除並重試取租約（失敗亦於 60s 後再試）
            with _LOCK:
                _ACTIVE_LEASES.pop(acct, None)
                _LEASE_RETRY_AFTER[acct] = time.time() + LEASE_RETRY_BACKOFF_S
            _ensure_shift_lease(acct)
    except Exception as ex:
        log(f"  slot lease renew err@{acct}: {str(ex)[:70]}")


def _release_all_shift_leases():
    """班次收尾釋放所有已持有租約（正常收工／風暴／逾時／異常皆執行）。"""
    if not (eudic_slots and hasattr(eudic_slots, "release_lease")):
        return
    gh_tok = os.environ.get("GH_TOKEN") or ""
    with _LOCK:
        items = list(_ACTIVE_LEASES.items())
        _ACTIVE_LEASES.clear()
    if not gh_tok:
        return
    for acct, rec in items:
        try:
            eudic_slots.release_lease(_eff_family(), rec["lease_id"], gh_tok, acct=acct, log=log)
        except Exception as ex:
            log(f"  slot lease release err@{acct}: {str(ex)[:70]}")


def post(cid, title, thumb_fid, media_fid, desc, ai_sub=True, acct_is_vip=None):
    if acct_is_vip is None:
        acct_is_vip = _acct_is_vip(_SESS_ACCT[0])
    if _MC is not None:
        data = _MC.build_upload_media_payload(
            cid, title, thumb_fid, media_fid, desc,
            ai_sub=ai_sub, acct_is_vip=acct_is_vip,
        )
    else:
        data = {"id": "", "title": title, "channelId": cid, "thumb": thumb_fid or "",
                "media": media_fid or "", "voice": "", "textAudioMode": "standard",
                "podcastVoices": "", "podcastSpeakers": "", "lrc": "",
                "needProcessLrc": "false", "needKeepformat": "false",
                "reformatParagraph": "true", "splitLongSentence": "true",
                "needMachineTranslation": "true" if (ai_sub and acct_is_vip) else "false",
                "needAISubtitle": "true" if ai_sub else "false",
                "description": (desc or "")[:3000],
                "mediatype": "0", "intros": "", "istiming": "false", "timing": "",
                "html": "", "insertImage": "false", "mdChapterId": ""}
    def _exists():
        """清單直查（前 2 頁 40 條涵蓋最新）——僅於模糊 5xx 重試恢復時使用（建立型 API 唯一真相）。"""
        try:
            tt = norm(title)
            for pg in (0, 1):
                rr = req("GET", f"{BASE}/ting/GetPrivateMedias?sortby=0&page={pg}&channelId={cid}",
                         timeout=45)
                for x in re.split(r'<div class="dragBox">', rr.text or "")[1:]:
                    tm = re.search(r'rl-title"[^>]*title="([^"]*)"', x)
                    if tm and norm(html.unescape(tm.group(1))) == tt:
                        return True
        except AuthError:
            raise
        except Exception:
            pass
        return False

    # Stage #2：移除多餘前置 _exists()（have/parts_marked 已去重）；
    # 遇 SLOT_BUSY 立即拋出 SlotBusyError（0 _exists() 空轉、交 SlotController 處理）。
    # 模糊 5xx / 網路中斷仍以 _exists() 作為唯一真相，防異步重複建檔。
    for k in range(2):
        try:
            r = req("POST", f"{BASE}/ting/uploadprivatemedia", data=data, timeout=120)
            txt = r.text or ""
            flat = txt.replace(" ", "")
            if r.status_code == 200 and ('"code":200' in flat or '"success":true' in flat):
                return True
            if any(tok in txt for tok in SLOT_BUSY):
                raise SlotBusyError(f"slot busy: {txt[:120]}")
            log(f"  post try{k}: {r.status_code} {txt[:80]}")
        except (AuthError, SlotBusyError):
            raise
        except Exception as ex:
            log(f"  post try{k} err: {str(ex)[:80]}")
        for _ in range(6):                     # ~90s 驗證窗：模糊 5xx 異步建檔落地查驗
            time.sleep(15)
            if _exists():
                log("  post: 回應雖敗、清單已現——500-異步成立，認成功")
                return True
    return False


THE_REST_IS_HISTORY_GROUP = os.environ.get("THE_REST_IS_HISTORY_GROUP_NAME", "The Rest Is History")


def _find_managed_group(gl, expected_name=None, anchor_gid="", protected_ids=None, candidate_names=None):
    """Safe anchor + exact-name group lookup (zero elimination heuristics, zero hardcoded exclusions).

    Matches only anchor_gid or exact/normalized declared show names (THE_REST_IS_HISTORY_GROUP / CH_NAME / CH_NAME_CANDS).
    Never uses single-unknown-group elimination; filters out PROTECTED_CHANNEL_IDS unconditionally.
    """
    prot = (
        _MC.parse_channel_id_set(
            os.environ.get("PROTECTED_CHANNEL_IDS", "") if protected_ids is None else protected_ids
        )
        if (_MC is not None and hasattr(_MC, "parse_channel_id_set"))
        else set()
    )
    safe_gl = [
        c for c in (gl or [])
        if isinstance(c, dict) and str(c.get("Id") or "").strip().lower() not in prot
    ]
    anc = str(anchor_gid or "").strip().lower()
    if anc:
        hit = next((c for c in safe_gl if str(c.get("Id") or "").strip().lower() == anc), None)
        if hit:
            return hit
    names = []
    for cand in ([expected_name if expected_name is not None else THE_REST_IS_HISTORY_GROUP] + list(candidate_names or [])):
        s = html.unescape(cand or "").strip()
        if s and s not in names:
            names.append(s)
    for want in names:
        hit = next((c for c in safe_gl if html.unescape(c.get("Name") or "") == want), None)
        if hit:
            return hit
    for want in names:
        want_n = norm(want)
        if want_n:
            hit = next((c for c in safe_gl if norm(html.unescape(c.get("Name") or "")) == want_n), None)
            if hit:
                return hit
    return None


THE_REST_IS_HISTORY_GANCHOR = os.path.join(TRAIL, "the_rest_is_history_group.json")   # 分組錨定（真 gid；11-28 雙組事件教訓）


def ensure_group_cover(gid, grp=None, pre_fid=""):
    """分組封面補設（冪等）：缺封面或 default.png 時上傳 RSS 頻道插畫並更新分組。
    避免新節目建組後隔日 patrol 報 AMBER（分組封面缺失）。"""
    try:
        if _MC is not None and hasattr(_MC, "assert_writable_channel"):
            _MC.assert_writable_channel(gid, managed_ids=None, protected_ids=None, action="ensure_group_cover")
        if grp is None:
            gl = (req("POST", f"{BASE}/ting/GetPrivateGroups?withDefault=false",
                      data="", timeout=40).json()
                  .get("channelList", {}).get("UploadedChannels") or [])
            grp = next((c for c in gl if c.get("Id") == gid), None)
        if not grp:
            return False
        cur = grp.get("Thumb") or grp.get("ThumbUrl") or ""
        if cur and "default.png" not in cur:
            log("  group cover: 已有（跳過）")
            return True
        nm0 = html.unescape(grp.get("Name") or THE_REST_IS_HISTORY_GROUP)
        _ct = grp.get("ChannelType")
        ct0 = str(_ct) if _ct is not None and str(_ct) != "" else "2"
        de0 = html.unescape(grp.get("Description") or CH_DESC)

        def _try_update(fid_val):
            for key in ("channelId", "id"):
                r2 = req("POST", f"{BASE}/ting/UpdatePrivateChannel?itemtype=7",
                         data={key: gid, "name": nm0, "thumb": fid_val,
                               "channelType": ct0, "description": de0},
                         timeout=60)
                g2 = (req("POST", f"{BASE}/ting/GetPrivateGroups?withDefault=false",
                          data="", timeout=40).json()
                      .get("channelList", {}).get("UploadedChannels") or [])
                after = next((c for c in g2 if c.get("Id") == gid), {})
                th = after.get("Thumb") or after.get("ThumbUrl") or ""
                good = (r2.status_code == 200
                        and '"success":false' not in (r2.text or "").replace(" ", "")
                        and bool(th) and "default.png" not in th)
                log(f"  group cover[{key}]: {r2.status_code} {(r2.text or '')[:44]}"
                    f" | thumb after={th[:40] or 'EMPTY'}")
                if good:
                    return True
            return False

        if pre_fid and _try_update(pre_fid):
            return True
        # 若無 pre_fid，或 CreatePrivateChannel 已消耗/過期 pre_fid → 補傳一張新 fid 重試
        art = feed_channel_art()
        if not art:
            log("  group cover: RSS 無頻道插畫——維持預設")
            return False
        fid = upload_thumb(art)
        if not fid:
            log("  group cover: 上傳失敗（下輪再試）")
            return False
        return _try_update(fid)
    except ChannelWriteGuardError:
        raise
    except Exception as ex:
        log(f"  group cover err（非致命）: {str(ex)[:80]}")
        return False


def ensure_the_rest_is_history_group(cid):
    """tfs ensure_group 繼承（繼承審計缺口 F，11-26 用戶點名）：the_rest_is_history 頻道綁進分組。
    Eudic 分組＝ChannelType-2 頻道實體（CreatePrivateChannel?itemtype=7 →
    AddChannelsToPrivateGroup{groupId,channelIds}）。只在缺綁時 POST（重綁會重排）。
    11-28：分組以錨定 gid 為準（帳號出現雙 THE_REST_IS_HISTORY 組時啟發式會挑錯）；綁定驗證＝
    TotalMediaCount 增量（分組物件無成員清單，只有計數）。"""
    try:
        if _MC is not None and hasattr(_MC, "assert_writable_channel"):
            _MC.assert_writable_channel(cid, managed_ids=None, protected_ids=None, action="ensure_the_rest_is_history_group")
        gl = (req("POST", f"{BASE}/ting/GetPrivateGroups?withDefault=false",
                  data="", timeout=40).json()
              .get("channelList", {}).get("UploadedChannels", []))
        anchor = (rj(THE_REST_IS_HISTORY_GANCHOR, {}) or {}).get("gid") or ""
        grp = _find_managed_group(
            gl,
            expected_name=THE_REST_IS_HISTORY_GROUP,
            anchor_gid=anchor,
            candidate_names=[CH_NAME] + list(CH_NAME_CANDS),
        )
        created_fid = ""
        if not grp:
            try:
                art = feed_channel_art()
                if art:
                    created_fid = upload_thumb(art) or ""
            except Exception as ex:
                log(f"  group art err（非致命）: {str(ex)[:60]}")
            # Stage #3：建分組前先走 IsBannedWords 候選清洗退避（防止副標含敏感詞建組炸裂）
            g_cands = []
            for cand_nm in ([THE_REST_IS_HISTORY_GROUP] + list(CH_NAME_CANDS)):
                cand_nm = (cand_nm or "").strip()
                if cand_nm and cand_nm not in g_cands:
                    g_cands.append(cand_nm)
            base_clean = re.sub(r"[:：|—–-].*$", "", THE_REST_IS_HISTORY_GROUP).strip()
            if base_clean and base_clean not in g_cands:
                g_cands.append(base_clean)
            g_name = THE_REST_IS_HISTORY_GROUP
            for cand_nm in g_cands:
                if not _banned_check(cand_nm):
                    g_name = cand_nm
                    break
                log(f"  group banned skip: {cand_nm}")
            r = req("POST", f"{BASE}/ting/CreatePrivateChannel?itemtype=7",
                    data={"name": g_name, "thumb": created_fid, "channelType": "3",
                          "description": CH_DESC}, timeout=40)
            log(f"  group create: {r.status_code} {(r.text or '')[:60]}")
            create_bad = (r.status_code != 200
                          or '"success":false' in (r.text or "").replace(" ", ""))
            if create_bad and created_fid:
                log("  group create with thumb rejected — fallback thumb='' + ensure_group_cover")
                r = req("POST", f"{BASE}/ting/CreatePrivateChannel?itemtype=7",
                        data={"name": g_name, "thumb": "", "channelType": "3",
                              "description": CH_DESC}, timeout=40)
                log(f"  group create(fallback): {r.status_code} {(r.text or '')[:60]}")
                created_fid = ""
                create_bad = (r.status_code != 200
                              or '"success":false' in (r.text or "").replace(" ", ""))
            created_gid = ""
            if not create_bad:
                try:
                    rj_c = r.json() if hasattr(r, "json") else None
                    if not isinstance(rj_c, dict):
                        rj_c = json.loads(r.text or "{}")
                    if isinstance(rj_c, dict) and rj_c.get("success") is not False:
                        created_gid = str(rj_c.get("channelId") or rj_c.get("ChannelId") or "").strip()
                except Exception:
                    try:
                        rj_c = json.loads(r.text or "{}")
                        if isinstance(rj_c, dict) and rj_c.get("success") is not False:
                            created_gid = str(rj_c.get("channelId") or rj_c.get("ChannelId") or "").strip()
                    except Exception:
                        pass
            try:
                gl = (req("POST", f"{BASE}/ting/GetPrivateGroups?withDefault=false",
                          data="", timeout=40).json()
                      .get("channelList", {}).get("UploadedChannels", []))
            except Exception as gl_ex:
                if not created_gid:
                    raise
                log(f"  group post-create list err (trusting channelId={created_gid[:8]}): {str(gl_ex)[:60]}")
                gl = []
            grp = _find_managed_group(
                gl,
                expected_name=g_name,
                anchor_gid=created_gid,
                candidate_names=[THE_REST_IS_HISTORY_GROUP, CH_NAME] + list(CH_NAME_CANDS),
            )
            if not grp and created_gid:
                grp = {
                    "Id": created_gid,
                    "Name": g_name,
                    "ChannelType": "3",
                    "Description": CH_DESC,
                    "Thumb": "",
                    "TotalMediaCount": 0,
                }
            if not grp:
                log("  group create failed — skip (retry next run)")
                return
        gid = grp["Id"]
        if _MC is not None and hasattr(_MC, "assert_writable_channel"):
            _MC.assert_writable_channel(gid, managed_ids=None, protected_ids=None, action="ensure_the_rest_is_history_group:gid")
        _register_managed_id(gid, kind="group", name=html.unescape(grp.get("Name") or THE_REST_IS_HISTORY_GROUP))
        ensure_group_cover(gid, grp=grp, pre_fid=created_fid)
        # 12-02 修：原整檔覆寫抹掉 members（每 run 必抹→order 靜默早退、用戶排序從未生效）。
        # 改 read-merge-write；members<2 時自癒回 binds 名冊（BINDS=the_rest_is_history_binds.json）。
        _g = rj(THE_REST_IS_HISTORY_GANCHOR, {}) or {}
        if len(_g.get("members") or []) < 2:
            _b = sorted(set(rj(BINDS, []) or []))
            if len(_b) >= 2:
                _g["members"] = _b
                log(f"  group members 自癒自 binds（{len(_b)} 席）")
        _g.update({"gid": gid, "name": html.unescape(grp.get("Name") or ""), "at": time.strftime("%F %T")})
        wj(THE_REST_IS_HISTORY_GANCHOR, _g)
        n0 = grp.get("TotalMediaCount") or 0
        binds = set(rj(BINDS, []) or [])
        if cid in binds:
            log("  group bind: 已綁（binds 記錄）— skip")
            return
        r = req("POST", f"{BASE}/ting/AddChannelsToPrivateGroup",
                data=[("groupId", gid), ("channelIds", cid)], timeout=60)
        log(f"  group bind→{grp.get('Name')!r}[{gid[:8]}] (n={n0}): {r.status_code} {(r.text or '')[:60]}")
        # 驗證＝計數增量（分組物件只有 TotalMediaCount，無成員清單）
        time.sleep(2)
        g2 = (req("POST", f"{BASE}/ting/GetPrivateGroups?withDefault=false",
                  data="", timeout=40).json()
              .get("channelList", {}).get("UploadedChannels") or [])
        n1 = next((g.get("TotalMediaCount") or 0 for g in g2 if g.get("Id") == gid), None)
        verified = r.status_code == 200 and '"success":false' not in (r.text or "") \
                   and (n1 is not None and n1 > n0)
        if verified:
            binds.add(cid)
            wj(BINDS, sorted(binds))
            _mem = sorted(set((rj(THE_REST_IS_HISTORY_GANCHOR, {}) or {}).get("members") or []) | {cid})
            _g = rj(THE_REST_IS_HISTORY_GANCHOR, {}) or {}
            _g.update({"gid": gid, "members": _mem, "at": time.strftime("%F %T")})
            wj(THE_REST_IS_HISTORY_GANCHOR, _g)
            log(f"  group bind: 驗證通過（n {n0}→{n1}）已記帳＋名冊 {len(_mem)} 席")
        else:
            # 12-01 教訓：單頻 add 對「已開表」分組會被靜默封鎖（probe13-22 十輪實證）。
            # 網頁後台 /Ting/group 原版形狀＝channelIds 重複鍵批次（probe25 JS 逆向），
            # probe26 實證可突破封鎖（n 1→2）。修復＝錨定名冊＋新頻整批重綁（web-shape）。
            members = sorted(set((rj(THE_REST_IS_HISTORY_GANCHOR, {}) or {}).get("members") or []) | {cid})
            rb = req("POST", f"{BASE}/ting/AddChannelsToPrivateGroup",
                     data=[("groupId", gid)] + [("channelIds", m) for m in members], timeout=60)
            time.sleep(3)
            g3 = (req("POST", f"{BASE}/ting/GetPrivateGroups?withDefault=false",
                      data="", timeout=40).json()
                  .get("channelList", {}).get("UploadedChannels") or [])
            n2 = next((g.get("TotalMediaCount") or 0 for g in g3 if g.get("Id") == gid), None)
            ok2 = rb.status_code == 200 and '"success":false' not in (rb.text or "") \
                  and ((n2 or 0) >= len(members))
            if ok2:
                binds |= set(members)
                wj(BINDS, sorted(binds))
                _g = rj(THE_REST_IS_HISTORY_GANCHOR, {}) or {}
                _g.update({"gid": gid, "members": members, "at": time.strftime("%F %T")})
                wj(THE_REST_IS_HISTORY_GANCHOR, _g)
                log(f"  group bind: 批次重綁成功（web-shape）members={len(members)} n={n2}")
            else:
                log(f"  group bind: 批次重綁未過（n {n0}→{n2}）——不記帳，下輪重試")
    except ChannelWriteGuardError:
        raise
    except Exception as ex:
        log(f"  group err（非致命）: {str(ex)[:80]}")


def order_the_rest_is_history_group():
    """分組內頻道排序（用戶 12-02）：含較新集的 channel 放上面。
    排序鍵＝the_rest_is_history_channels.json 登記簿 hi（集數區間上限）降冪——backfill oldest-first，
    故 hi 大者含較新集。端點 OrderUserGroupChannels——probe25 JS 原文：
    $.ajax data:{groupId, channelIds: mediaIds}，mediaIds 為陣列→jQuery
    traditional=false 實送 channelIds[]=…（12-03 實跑重複鍵無括號 success:false）。
    多形態 probe：括號形→重複鍵→JSON，首個 success:true 即停；冪等重設每 run 一次。"""
    try:
        anchor = rj(THE_REST_IS_HISTORY_GANCHOR, {}) or {}
        gid = anchor.get("gid") or ""
        members = [m for m in (anchor.get("members") or []) if m]
        if len(members) < 2:
            # 12-02 自癒：members 曾被 ensure 整檔覆寫抹掉（origin 無 members 欄實證）
            members = sorted(set(rj(BINDS, []) or []))
            if len(members) >= 2:
                _a = dict(anchor)
                _a["members"] = members
                wj(THE_REST_IS_HISTORY_GANCHOR, _a)
                log(f"  group order: members 自癒自 binds（{len(members)} 席）")
        if not gid or len(members) < 2:
            log(f"  group order: skip（gid={gid[:8] or '無'} members={len(members)}）")
            return
        reg = {r.get("cid"): r for r in (rj(THE_REST_IS_HISTORY_CHS, []) or []) if r.get("cid")}
        desired = sorted(members, key=lambda c: (reg.get(c) or {}).get("hi") or 0,
                         reverse=True)
        # 差異比對：先讀 GetPrivateChannelInfos 確認現有排序；一致則跳過，消除無害 no-op 假警告
        try:
            got = []
            for pg in range(3):
                gr = req("GET", f"{BASE}/ting/GetPrivateChannelInfos"
                                f"?page={pg}&groupId={gid}", timeout=40)
                xs = re.split(r'<div class="dragBox"', gr.text or "")[1:]
                if not xs:
                    break
                for x in xs:
                    mm = re.search(r'media_id"[^>]*data="([^"]+)"', x)
                    if mm:
                        got.append(mm.group(1))
                if len(xs) < 20:
                    break
            if got and got == desired:
                log(f"  group order ok ({len(got)} members, newest first — skip POST)")
                return
        except Exception:
            pass
        url = f"{BASE}/ting/OrderUserGroupChannels"
        short = [c[:8] for c in desired]

        def _ok(rr):
            return rr.status_code == 200 and '"success":true' in (rr.text or "").replace(" ", "")

        # ① 括號形（jQuery 陣列實送＝瀏覽器原版）
        r = req("POST", url,
                data=[("groupId", gid)] + [("channelIds[]", c) for c in desired],
                timeout=60)
        log(f"  group order[brackets]: {short} → {'✓' if _ok(r) else r.status_code} "
            f"{(r.text or '')[:60]}")
        if _ok(r):
            return
        # ② 重複鍵無括號（原版；12-03 實跑 success:false）
        r = req("POST", url,
                data=[("groupId", gid)] + [("channelIds", c) for c in desired],
                timeout=60)
        log(f"  group order[dupkeys]: {short} → {'✓' if _ok(r) else r.status_code} "
            f"{(r.text or '')[:60]}")
        if _ok(r):
            return
        # ③ JSON body 保底
        r = req("POST", url, data=json.dumps({"groupId": gid, "channelIds": desired}),
                headers={"Content-Type": "application/json"}, timeout=60)
        log(f"  group order[json]: {short} → {'✓' if _ok(r) else r.status_code} "
            f"{(r.text or '')[:60]}")
    except ChannelWriteGuardError:
        raise
    except Exception as ex:
        log(f"  group order err（非致命）: {str(ex)[:80]}")


def feed_channel_art():
    """RSS 頻道級插畫（<channel> 的 itunes:image）→ bytes|None。"""
    try:
        r = retry(lambda: requests.get(FEED, headers=UA, timeout=90))
        head = (r.text or "")[:60000]
        m = re.search(r"<itunes:image[^>]*href=\"([^\"]+)\"", head) or \
            re.search(r"<image>.*?<url>([^<]+)</url>", head, re.S)
        if not m:
            return None
        img = requests.get(html.unescape(m.group(1)).strip(), headers=UA, timeout=60)
        return img.content if img.status_code == 200 and len(img.content) > 5000 else None
    except Exception as ex:
        log(f"feed art err: {str(ex)[:60]}")
        return None


_PRIV_CH_CACHE = {"acct": None, "req_id": None, "by_id": None}


def _get_private_channels_cached(cid, *, force=False):
    """Per-run cached GetPrivateChannels lookup (invalidates on acct/req change or force=True)."""
    cur_acct = _SESS_ACCT[0]
    cur_req_id = id(req)
    need_fetch = (
        force
        or _PRIV_CH_CACHE["by_id"] is None
        or _PRIV_CH_CACHE["acct"] != cur_acct
        or _PRIV_CH_CACHE["req_id"] != cur_req_id
    )
    if need_fetch:
        r = req("GET", f"{BASE}/ting/GetPrivateChannels", timeout=45)
        if getattr(r, "status_code", 200) != 200:
            return None
        chs = ((r.json() or {}).get("channelList") or {}).get("UploadedChannels") or []
        _PRIV_CH_CACHE["acct"] = cur_acct
        _PRIV_CH_CACHE["req_id"] = cur_req_id
        _PRIV_CH_CACHE["by_id"] = {c.get("Id"): c for c in chs if isinstance(c, dict) and c.get("Id")}
    return (_PRIV_CH_CACHE["by_id"] or {}).get(cid)


def ensure_channel_cover(cid, name):
    """頻道級封面（11-26 用戶問責；12-19 修正 GetPrivateChannel 缺 Thumb 假陰性）：
    僅當 GetPrivateChannel 回傳非空 Thumb/ThumbUrl 才 O(1) 短路；否則查 run 級快取 GetPrivateChannels。
    缺封面→RSS 頻道插畫→UploadTingFile→UpdatePrivateChannel，並以 GetPrivateChannels 驗證寫入。"""
    try:
        if _MC is not None and hasattr(_MC, "assert_writable_channel"):
            _MC.assert_writable_channel(cid, managed_ids=None, protected_ids=None, action="ensure_channel_cover")
        ch = get_private_channel(cid)
        cur = (ch.get("Thumb") or ch.get("ThumbUrl") or "") if isinstance(ch, dict) else ""
        if cur and "default.png" not in cur:
            log("channel cover: 已有（跳過）")
            return True
        ch_list = _get_private_channels_cached(cid, force=False)
        if ch_list:
            ch = ch_list
            cur = ch.get("Thumb") or ch.get("ThumbUrl") or ""
            if cur and "default.png" not in cur:
                log("channel cover: 已有（跳過）")
                return True
        if not ch:
            return
        art = feed_channel_art()
        if not art:
            log("channel cover: RSS 無頻道插畫——維持預設")
            return
        fid = upload_thumb(art)
        if not fid:
            log("channel cover: 上傳失敗（下輪再試）")
            return
        nm0 = html.unescape(ch.get("Name") or name)
        ct0 = ch.get("ChannelType") or ""
        de0 = html.unescape(ch.get("Description") or "")
        variants = [
            ("channelId", {}),
            ("id", {}),
            ("itemtype7+channelId", {"qs": "itemtype=7"}),
        ]
        ok = False
        for tag, _extra in variants:
            url = f"{BASE}/ting/UpdatePrivateChannel" + ("?itemtype=7" if tag == "itemtype7+channelId" else "")
            key = "channelId" if tag != "id" else "id"
            r2 = req("POST", url,
                     data={key: cid, "name": nm0, "thumb": fid,
                           "channelType": ct0, "description": de0},
                     timeout=60)
            after = _get_private_channels_cached(cid, force=True) or {}
            th = (after.get("Thumb") or after.get("ThumbUrl") or "")
            good = r2.status_code == 200 and '"success":false' not in (r2.text or "") \
                   and th and "default.png" not in th
            log(f"channel cover[{tag}]: {r2.status_code} {(r2.text or '')[:44]} | thumb after={th[:40] or 'EMPTY'}")
            if good:
                ok = True
                break
        return ok
    except ChannelWriteGuardError:
        raise
    except Exception as ex:
        log(f"channel cover err（非致命）: {str(ex)[:80]}")


def _ch_base_name():
    """頻道命名基底＝現在的頻道名剝掉既有「001-100」或「901-1000」區段後綴（用戶改名後跟隨）。"""
    saved = rj(CHFILE, {}) or {}
    nm = saved.get("name") or "The Rest Is History"
    return re.sub(r"\s*\d{3,4}-\d{3,4}\s*$", "", nm).strip() or nm


def _create_channel_range(idx, reg):
    """按區段序建頻（12-04 編號制重構抽出）：新頻自動封面＋分組＋登記簿＋CHFILE。
    失敗回 (None, reg)——呼叫方保留現狀續跑（非致命）。
    P2（12-05）：建頻前經機制 assign_new（以規範 SERIES_NAME 查 series_anchor，同節目同帳號）。"""
    lo, hi = idx * CH_CAP + 1, (idx + 1) * CH_CAP
    nm = f"{_ch_base_name()} {lo:03d}-{hi:03d}"
    if _banned_check(nm):
        nm = f"{_ch_base_name()}-{lo:03d}-{hi:03d}"              # 過審變體
    acct = AL.assign_new(_eff_family(), series=SERIES_NAME) if AL else "main"
    if acct is None:                                             # 錨定系列無法定位 → 不建頻
        log(f"  錨定系列建頻中止：{nm}")
        return None, reg
    ensure_acct(acct)                                            # 建在機制裁決（錨定）的帳上
    if AL and _SESS_ACCT[0] != acct:                             # 防錯帳：會話未對齊即中止
        log(f"  ⚠ 會話 {_SESS_ACCT[0]} ≠ 錨定 {acct}——中止建頻")
        ntfy(f"{_eff_label()} 建頻中止（錨定帳不符）", f"{nm}：會話 {_SESS_ACCT[0]} ≠ 錨定 {acct}。未建立任何頻道。", 4)
        return None, reg
    r = req("POST", f"{BASE}/ting/CreatePrivateChannel",
            data={"name": nm, "thumb": "", "channelType": "",
                  "description": CH_DESC}, timeout=45)
    if not (r.status_code == 200
            and '"success":true' in (r.text or "").replace(" ", "")):
        log(f"channel create fail {r.status_code} {(r.text or '')[:60]}")
        return None, reg
    have = {html.unescape(c.get("Name") or ""): c["Id"]
            for c in (req("GET", f"{BASE}/ting/GetPrivateChannels", timeout=45)
                      .json().get("channelList", {})
                      .get("UploadedChannels") or [])}
    if nm not in have:
        log(f"channel created but not listed: {nm}")
        return None, reg
    ncid = have[nm]
    _register_managed_id(ncid, kind="channel", name=nm)
    log(f"channel: 區段 #{idx + 1} 建立 {nm} → {ncid}")
    if AL:
        AL.record(ncid, acct, source=_eff_family(), origin="assigned",
                  name=nm, series=SERIES_NAME)     # P2：建頻即入分配簿（含 series 供去重計額）
    ensure_channel_cover(ncid, nm)
    ensure_the_rest_is_history_group(ncid)
    reg.append({"cid": ncid, "name": nm, "lo": lo, "hi": hi,
                "at": time.strftime("%F %T")})
    wj(THE_REST_IS_HISTORY_CHS, reg)
    wj(CHFILE, {"cid": ncid, "name": nm, "at": time.strftime("%F %T")})
    try:
        order_the_rest_is_history_group()                       # 新頻即入序（含較新集在上）
    except Exception:
        pass
    ntfy(f"{_eff_label()} 開新頻", f"{nm}（第 {lo}-{hi} 集）已建立＋封面＋分組。", 2)
    return ncid, reg


def channel_for_num(num, cid):
    """12-04 用戶急件根治：集→頻道按**官方編號**路由（ep N → (N-1)//CH_CAP 區間）。
    計數式（原 maybe_rotate＝len(ledger)//CH_CAP）在日更跳最新集時 count≠num：
    #987 集誤入「301-400」（2026-12-04 run12 日誌實錘）。缺區段即建（可非連續——
    backfill 補到該號時自然接續；分組 hi 降冪排序天然把新集頻頂到最上）。"""
    try:
        idx = (num - 1) // CH_CAP
        reg = rj(THE_REST_IS_HISTORY_CHS, []) or []
        hit = next((r for r in reg if r.get("cid") and r.get("lo") == idx * CH_CAP + 1),
                   None)
        if hit:
            if hit["cid"] != cid:
                wj(CHFILE, {"cid": hit["cid"], "name": hit.get("name", "")})
            return hit["cid"]
        if not reg and cid:                    # 首頻未登記 → 補登記（啟動路徑保留）
            reg = [{"cid": cid, "name": (rj(CHFILE, {}) or {}).get("name") or "The Rest Is History",
                    "lo": 1, "hi": CH_CAP, "at": time.strftime("%F %T")}]
            wj(THE_REST_IS_HISTORY_CHS, reg)
            if idx == 0:
                return cid
        ncid, reg = _create_channel_range(idx, reg)
        # 12-08 修：建頻失敗時絕不回退到傳入的 cid（那是別的區段頻道，會把 501+ 集錯放進去）。
        # 回 None＝呼叫方跳過該區段，下輪續建。
        return ncid
    except Exception as ex:
        log(f"channel_for_num err（非致命，該區段本輪跳過）: {str(ex)[:80]}")
        return None


_EPART = {}                                # per-ep 插畫快取（URL→{fid, ts}，60s TTL；多分片共用）
_EPART_TTL_S = 60.0


def ep_thumb_fid(e, fallback_img):
    """各集封面（執行緒安全＋60s TTL 防目標平台 ~80s fid GC）：per-item 插畫→上傳；無→頻道封面。"""
    u = e.get("img") or ""
    if u:
        with _THUMB_LOCK:
            with _LOCK:
                ent = _EPART.get(u)
                if isinstance(ent, dict):
                    if ent.get("fid") and (time.time() - (ent.get("ts") or 0.0)) <= _EPART_TTL_S:
                        return ent["fid"]
                elif isinstance(ent, str) and ent:
                    return ent
            try:
                img = requests.get(u, headers=UA, timeout=60).content
            except Exception:
                img = b""
            if len(img) > 5000:
                f = upload_thumb(img)
                with _LOCK:
                    _EPART[u] = {"fid": f or "", "ts": time.time() if f else 0.0}
                if f:
                    return f
    return thumb_fid(fallback_img)


def _get_slot_ctrl(acct):
    """取得指定帳號的活體雙感測器 5 槽位 AIMD 控制器（跨區段共享同帳槽位視圖）。"""
    if SC is None:
        return None
    acct = acct or "main"
    lease_mode = (_effective_slots_mode() == "lease")
    cap = 5
    if lease_mode and eudic_slots and hasattr(eudic_slots, "lease_cap_for"):
        cap = int(eudic_slots.lease_cap_for(acct))
    with _LOCK:
        rec = _ACTIVE_LEASES.get(acct)
        if lease_mode and rec and rec.get("slots"):
            cap = min(cap, int(rec["slots"]))
        ctrl = _SLOT_CTRLS.get(acct)
        if ctrl is None:
            ctrl = SC.SlotController(
                owner="the_rest_is_history",
                acct=acct,
                max_slots=cap,
                poll_interval_s=12.0,
                fetch_medias_fn=lambda c: req(
                    "GET", f"{BASE}/ting/GetPrivateMedias?sortby=0&page=0&channelId={c}",
                    timeout=45,
                ).text or "",
                fetch_index_fn=lambda: req("GET", f"{BASE}/ting/index", timeout=45).text or "",
                slots_mod=eudic_slots,
                gh_token_fn=lambda: os.environ.get("GH_TOKEN") or "",
                log=log,
            )
            _SLOT_CTRLS[acct] = ctrl
        return ctrl


def _move_newest_to_top(cid, titles):
    """O(1) MoveMedia2Top（E5 實測持久化於 sortby=0）：日更單集直接置頂，免全頻重排。"""
    if not cid or not titles:
        return False
    if _MC is not None and hasattr(_MC, "assert_writable_channel"):
        _MC.assert_writable_channel(cid, managed_ids=None, protected_ids=None, action="MoveMedia2Top")
    try:
        r = req("GET", f"{BASE}/ting/GetPrivateMedias?sortby=0&page=0&channelId={cid}", timeout=45)
        mid_by_norm = {}
        for x in re.split(r'<div class="dragBox">', r.text or "")[1:]:
            tm = re.search(r'rl-title"[^>]*title="([^"]*)"', x)
            mm = re.search(r'media_id"[^>]*data="([^"]+)"', x)
            if tm and mm:
                mid_by_norm.setdefault(norm(html.unescape(tm.group(1))), mm.group(1))
        moved = 0
        # 倒序置頂（如先置頂 2/2 再置頂 1/2 → 最終 1/2 在最頂、2/2 緊接）
        for t in reversed(titles):
            mid = mid_by_norm.get(norm(t))
            if not mid:
                continue
            mr = req("POST", f"{BASE}/ting/MoveMedia2Top", data={"channelId": cid, "mediaId": mid}, timeout=45)
            if mr.status_code == 200 and '"success":true' in (mr.text or "").replace(" ", ""):
                moved += 1
        if moved:
            log(f"  MoveMedia2Top O(1) ✓ ({moved}/{len(titles)} 篇置頂)")
            return True
    except (AuthError, ChannelWriteGuardError):
        raise
    except Exception as ex:
        log(f"  MoveMedia2Top fallback err（非致命）: {str(ex)[:60]}")
    return False


def _cleanup_ep_audio(key, parts):
    """單集成功後清除暫存音檔（THE_REST_IS_HISTORY_BACKFILL_MAX=180 防撐爆 runner 磁碟）。"""
    paths = {os.path.join(AUD, key + ".mp3"), os.path.join(AUD, key + "_32.mp3")}
    for pf, _, _ in (parts or ()):
        if pf:
            paths.add(pf)
    for p in paths:
        try:
            if os.path.exists(p):
                os.remove(p)
        except Exception:
            pass
        with _LOCK:
            _PART_DURS.pop(p, None)


def audit(cid):
    nb = nc = 0
    try:
        r = req("GET", f"{BASE}/ting/GetPrivateMedias?sortby=0&page=0&channelId={cid}",
                timeout=45)
        boxes = re.split(r'<div class="dragBox">', r.text or "")[1:]
        nb = len(boxes)
        nc = sum(1 for x in boxes if "no-cover" in x or "default.png" in x)
    except Exception as ex:
        log(f"audit err: {str(ex)[:60]}")
    return nb, nc


def emit_pit(ledger, catalog, dead):
    """pit-status/1：family=the_rest_is_history。simplecast 全量 feed——無視窗邊界。"""
    avail = len(catalog)
    done_n = sum(1 for e in catalog if e["guid"] in ledger)
    pubs = [e["date"] for e in catalog]
    done_pubs = [e["date"] for e in catalog if e["guid"] in ledger]
    lag = round((max(pubs) - max(done_pubs)).total_seconds() / 86400, 1) \
        if pubs and done_pubs else None
    pit = {"protocol": "pit-status/1", "family": "the_rest_is_history",
           "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "mode": "backlog", "source": "engine",
           "official_total": avail + dead, "official_available": avail,
           "completed_eps": done_n, "true_missing": avail - done_n,
           "completion": round(done_n / avail, 3) if avail else None,
           "status": "complete" if avail - done_n == 0 else "in_progress",
           "dead_links": dead,
           "feed_window": {"from": min(pubs).strftime("%F") if pubs else "?",
                           "to": max(pubs).strftime("%F") if pubs else "?",
                           "note": "全量公開 RSS feed——可補完性無邊界"},
           "follow_lag_days": lag,
           "notes": "completion = ledger guids / catalog; parts inflate article counts"}
    if SHOW_FAMILY_OVERRIDE:
        pit["family"] = SHOW_FAMILY_OVERRIDE
    wj(PIT, pit)
    log(f"pit: {done_n}/{avail} completion={pit['completion']} dead={dead}")
    return pit


def _process_episode(e, cid, cover, have, marked, ledger, state):
    """單集處理（Stage #2 三段式動態背壓：Stage 1 預取平衡分段 → Stage 2 先佔槽再上傳 Fresh-FID
    → Stage 3 活體徽章感測器釋放＋AIMD）。共享狀態一律 _LOCK 保護。回傳 True/False。"""
    if not _time_left_ok():
        log(f"⏭ 預算盡 skip: {e['date']:%F} {e['title'][:40]}")
        with _LOCK:
            state["deferred"] = state.get("deferred", 0) + 1
        return False
    with _LOCK:
        if state["consec_fail"] >= 3:
            log(f"⛈ 風暴窗 skip: {e['date']:%F} {e['title'][:40]}")
            state["deferred"] = state.get("deferred", 0) + 1
            return False
    # key 帶 guid hash：同日多集不撞暫存檔（並行必需；亦修串行潛伏 bug）
    key = e["date"].strftime("%Y%m%d") + "-" + hashlib.md5(
        (e["guid"] or e["title"]).encode("utf-8", "ignore")).hexdigest()[:8]
    full = f'{e["date"].strftime("%F")} {e["title"]}'
    log(f"▶ {full[:64]}")
    parts = None
    try:
        parts = prep_audio(e["url"], key)
        ok_all = True
        slot_busy_deferred = False
        ep_mids = []
        ep_posted_titles = []
        ctrl = state.get("_ctrl")
        acct = _SESS_ACCT[0]
        acct_is_vip = _acct_is_vip(acct)
        for pf, i, n in parts:
            ptitle = full if n == 1 else f"{full}（{i}/{n}）"
            with _LOCK:
                if norm(ptitle) in have or (e["guid"], i) in marked:
                    continue
            with _LOCK:
                part_dur_s = _PART_DURS.get(pf)
            want_ai_sub = (n == 1 and acct_is_vip)
            if SC is not None:
                ttl_s = SC.estimate_ttl_s(part_dur_s, ai_sub=want_ai_sub)
            else:
                _dm = (part_dur_s or 2400.0) / 60.0
                ttl_s = (max(90, math.ceil(90.0 + 10.5 * _dm)) if want_ai_sub
                         else max(60, math.ceil(45.0 + 8.0 * _dm)))

            # Stage 2A：先確認槽位許可（Fresh-FID Guard）再上傳 media，確保 fid 新鮮不遭 GC
            permit = (
                ctrl.acquire_upload_gate(cid, ptitle, part_dur_s, acct=acct, ai_sub=want_ai_sub)
                if ctrl else None
            )
            media_fid = None
            try:
                media_fid = upload_media(pf)
            except Exception:
                if ctrl and permit is not None:
                    ctrl.cancel_permit(permit)
                raise
            if not media_fid:
                if ctrl and permit is not None:
                    ctrl.cancel_permit(permit)
                raise RuntimeError("media upload failed (UploadTingFile exhausted)")

            # Stage 2B：實際槽位閘門 → 分散式 claim（slot 模式）或 10m 續約（lease 模式）→ 新鮮 thumb → POST
            okp = False
            busy_exhausted = False
            gh_tok = os.environ.get("GH_TOKEN") or ""
            use_slot_claim = (_effective_slots_mode() != "lease")
            if not use_slot_claim:
                _maybe_renew_shift_lease(acct)
            for slot_try in range(4):
                sid = None
                try:
                    if ctrl and permit is not None:
                        ctrl.await_post_slot(permit, cid)
                    if use_slot_claim and eudic_slots and gh_tok:
                        try:
                            sid = eudic_slots.claim(_eff_family(), media_fid, gh_tok,
                                                    wait_min=8, ttl=ttl_s, log=log,
                                                    acct=acct, poll_s=15)
                        except Exception:
                            sid = None
                    if ctrl and permit is not None:
                        ctrl.attach_sid(permit, sid)
                    fid = ep_thumb_fid(e, cover)
                    # VIP 帳號且單段 (n==1) 開 AI 字幕並對齊網頁預設 needMachineTranslation="true"；
                    # 非 VIP 帳號不呼熱迴圈 BatchAiSubtitle（E2 實證 <=30m 免費延遲自動英文 ASR，
                    # 且剛完轉呼叫 BatchAiSubtitle(mediaIds[]) 會將徽章翻回 正在处理 達 ~137s 干擾感測器）。
                    okp = post(cid, ptitle, fid, media_fid, strip_html(e["desc"]),
                               ai_sub=want_ai_sub, acct_is_vip=acct_is_vip)
                except AuthError:
                    if ctrl and permit is not None:
                        ctrl.cancel_permit(permit)
                        permit = None
                    elif sid and eudic_slots and gh_tok:
                        try:
                            eudic_slots.release(_eff_family(), sid, gh_tok, log=log, acct=acct)
                        except Exception:
                            pass
                    raise
                except SlotBusyError as sbe:
                    log(f"  ⏳ {str(sbe)[:90]} (slot_try={slot_try + 1}/4)")
                    if ctrl and permit is not None:
                        ctrl.on_slot_busy(permit, cid)
                        permit = None
                    else:
                        if sid and eudic_slots and gh_tok:
                            try:
                                eudic_slots.release(_eff_family(), sid, gh_tok, log=log, acct=acct)
                            except Exception:
                                pass
                        time.sleep(20)
                    if slot_try < 3 and _time_left_ok():
                        if ctrl:
                            permit = ctrl.acquire_post_retry_permit(
                                cid, ptitle, part_dur_s, acct=acct, ai_sub=want_ai_sub
                            )
                        continue
                    busy_exhausted = True
                    okp = False
                    break
                except Exception as _pe:
                    log(f"  post err: {str(_pe)[:80]}")
                    okp = False

                if okp:
                    if ctrl and permit is not None:
                        ctrl.mark_posted(permit, ttl_s=ttl_s)
                    elif sid and eudic_slots and gh_tok and hasattr(eudic_slots, "update_exp"):
                        try:
                            eudic_slots.update_exp(_eff_family(), sid, ttl_s, gh_tok, acct=acct, log=log)
                        except Exception:
                            pass
                    break
                else:
                    if ctrl and permit is not None:
                        ctrl.cancel_permit(permit)
                        permit = None
                    elif sid and eudic_slots and gh_tok:
                        try:
                            eudic_slots.release(_eff_family(), sid, gh_tok, log=log, acct=acct)
                        except Exception:
                            pass
                    break

            if not okp:
                ok_all = False
                slot_busy_deferred = busy_exhausted
                break
            with _LOCK:
                have.add(norm(ptitle))
                if e["guid"]:
                    parts_mark(e["guid"], i, full, cid, media_fid)
                    marked.add((e["guid"], i))
                state.setdefault("dirty_cids", set()).add(cid)
            ep_mids.append(media_fid)
            ep_posted_titles.append(ptitle)
        if ok_all:
            with _LOCK:
                state["synced"] += 1
                state["consec_fail"] = 0
                state.setdefault("posted_by_cid", {}).setdefault(cid, []).extend(ep_posted_titles)
                if e["guid"]:
                    ledger[e["guid"]] = {"title": full, "pub": e["date"].strftime("%F"),
                                         "at": time.strftime("%F %T"),
                                         "how": "backfill" if BACKFILL else "daily",
                                         "mids": ep_mids}   # dedup 正主錨點
                    wj(LEDGER, ledger)        # kill-safe：每集成功即落帳
            _cleanup_ep_audio(key, parts)
            if BACKFILL:
                _maybe_git_progress(force=False)   # 批次落 git：每 5 集或 5 分鐘一次
            return True
        if slot_busy_deferred:
            # SLOT_BUSY 不遞增 consec_fail（非網路風暴）
            with _LOCK:
                state["deferred"] = state.get("deferred", 0) + 1
            return False
        with _LOCK:
            state["failed"].append(full[:50])
            state["consec_fail"] += 1
        return False
    except Exception as ex:
        log(f"  ✗ {str(ex)[:110]}")
        if isinstance(ex, AuthError):
            with _RELOGIN_LOCK:
                with _LOCK:
                    do_relogin = not _RELOGIN[0]
                    if do_relogin:
                        _RELOGIN[0] = 1
                if do_relogin:      # 首次 AuthError→序列化密碼重登，其餘 worker 等重登完再接新集
                    try:
                        try:
                            login(force_password=True)
                        except TypeError:
                            login()
                        with _LOCK:
                            _THUMB["fid"] = ""
                            _THUMB["ts"] = 0.0
                            _EPART.clear()
                        log("  ↻ mid-run relogin OK——後續集正常；本集下輪續傳")
                    except Exception as le:
                        log(f"  relogin err: {str(le)[:60]}")
        with _LOCK:
            state["failed"].append(full[:50])
            if "UploadTingFile exhausted" in str(ex) or "保存" in str(ex):
                state["consec_fail"] += 1
        return False


def main():
    t_start = time.time()
    items = None
    catalog = None
    dead = 0
    ledger = None
    if not BACKFILL:
        saved_cid = os.environ.get(CID_ENV_KEY, "") or (rj(CHFILE, {}) or {}).get("cid") or ""
        if saved_cid:
            items = rss_items()
            catalog = [e for e in items if e["url"]]
            dead = len(items) - len(catalog)
            for _n, _e in enumerate(sorted(catalog, key=lambda x: x["date"]), 1):
                _e["num"] = _n
            ledger = rj(LEDGER, {}) or {}
            daily_pool = [e for e in catalog if e["guid"] and e["guid"] not in ledger
                          and (time.time() - e["date"].timestamp()) < DAYS_WINDOW * 86400]
            bad_local = find_misplaced_local(catalog)
            if not daily_pool and not bad_local:
                log("daily fast-skip: RSS 無新集且本地 0 錯位——跳過登入與全頻掃描")
                pit = emit_pit(ledger, catalog, dead)
                ntfy(f"{_eff_label()} sync: up to date",
                     f"RSS 無新集（fast-skip；全集進度 {pit['completed_eps']}/{pit['official_available']}，"
                     f"剩 {pit['true_missing']}）。", 1)
                return
    _init_acct = None
    if AL and hasattr(AL, "series_anchor_of"):
        try:
            _init_acct = AL.series_anchor_of(SERIES_NAME)
        except Exception:
            _init_acct = None
    if _init_acct and _init_acct != "main":
        _SESS_ACCT[0] = ""
        ensure_acct(_init_acct)
        if _SESS_ACCT[0] != _init_acct:
            raise RuntimeError(f"anchored account {_init_acct} login failed (session={_SESS_ACCT[0]})")
    else:
        login()
        _SESS_ACCT[0] = "main"
    cid = channel_id()
    routed_acct(cid)                         # P2：機制裁決歸屬（存量=main→no-op；錨定船絕不回退 main）
    if items is None:
        items = rss_items()
        catalog = [e for e in items if e["url"]]
        dead = len(items) - len(catalog)
        for _n, _e in enumerate(sorted(catalog, key=lambda x: x["date"]), 1):
            _e["num"] = _n                    # 官方編號＝時間序 rank（12-04 編號制路由）
    if ledger is None:
        ledger = rj(LEDGER, {}) or {}

    reg_all = [x for x in (rj(THE_REST_IS_HISTORY_CHS, []) or []) if x.get("cid")]
    full_scan = ((not BACKFILL) and (not DELTA_ONLY)) or (os.environ.get("THE_REST_IS_HISTORY_FULL_SCAN") == "1")
    if not full_scan:
        # Stage #2 / Phase 2B 目標化啟動：僅核對與掃描本輪目標／最新區段頻道（啟動 310s → <15s）
        if BACKFILL:
            pre_pool = [e for e in catalog if e["guid"] and e["guid"] not in ledger]
            pre_pool.sort(key=lambda e: e["date"])
            pre_todo = pre_pool[:BACKFILL_MAX]
        else:
            pre_pool = [e for e in catalog if e["guid"] and e["guid"] not in ledger
                        and (time.time() - e["date"].timestamp()) < DAYS_WINDOW * 86400]
            pre_pool.sort(key=lambda e: e["date"], reverse=True)
            pre_todo = pre_pool[:MAX_PER_RUN]
        target_buckets = {(e["num"] - 1) // CH_CAP for e in pre_todo}
        target_regs = [
            x for x in reg_all
            if ((int(x.get("lo") or 1) - 1) // CH_CAP) in target_buckets
        ]
        if not target_regs:
            if reg_all and not BACKFILL:
                newest_reg = max(reg_all, key=lambda x: int(x.get("hi") or x.get("lo") or 0))
                target_regs = [newest_reg]
            else:
                target_regs = [{"cid": cid, "name": (rj(CHFILE, {}) or {}).get("name", "")}]
        seen_c = set()
        scan_regs = []
        for _r in target_regs:
            if _r["cid"] not in seen_c:
                seen_c.add(_r["cid"])
                scan_regs.append(_r)
        log(f"targeted startup: {len(scan_regs)}/{max(1, len(reg_all))} active bucket channel(s)")
    else:
        seen_c = {cid}
        scan_regs = [{"cid": cid, "name": (rj(CHFILE, {}) or {}).get("name", "")}]
        for _r in reg_all:
            if _r["cid"] not in seen_c:
                seen_c.add(_r["cid"])
                scan_regs.append(_r)

    for _r in scan_regs:
        routed_acct(_r["cid"])
        ensure_the_rest_is_history_group(_r["cid"])
        ensure_channel_cover(_r["cid"], _r.get("name") or "")
    routed_acct(cid)
    order_the_rest_is_history_group()          # 分組排序：含較新集的 channel 在上（先比對差異，無異動免 POST）

    have = set()                             # 目標區段（或全頻）標題去重集合
    for _r in scan_regs:
        try:
            routed_acct(_r["cid"])
            have |= have_titles(_r["cid"])
        except AuthError:
            raise
        except Exception:
            pass
    log(f"startup ready in {time.time() - t_start:.1f}s (have={len(have)})")

    healed = 0
    for e in catalog:
        key = norm(f'{e["date"].strftime("%F")} {e["title"]}')
        if e["guid"] and e["guid"] not in ledger \
                and any(h.startswith(key) for h in have):
            ledger[e["guid"]] = {"title": f'{e["date"].strftime("%F")} {e["title"]}',
                                 "pub": e["date"].strftime("%F"),
                                 "at": time.strftime("%F %T"), "how": "heal"}
            healed += 1
    if healed:
        wj(LEDGER, ledger)
        log(f"heal: +{healed} ledger entries (頻道既有)")
    repair_misplaced(catalog, ledger, cid)     # 12-04 錯位自癒（編號制伴生；先搬再選集）
    emit_pit(ledger, catalog, dead)
    if BACKFILL:
        pool = [e for e in catalog if e["guid"] and e["guid"] not in ledger]
        pool.sort(key=lambda e: e["date"])            # oldest-first drain
        cap = BACKFILL_MAX
        log(f"BACKFILL mode: pool {len(pool)} ｜ cap {cap}/run")
    else:
        pool = [e for e in catalog if e["guid"] and e["guid"] not in ledger
                and (time.time() - e["date"].timestamp()) < DAYS_WINDOW * 86400]
        pool.sort(key=lambda e: e["date"], reverse=True)
        cap = MAX_PER_RUN
    todo = pool[:cap]
    log(f"new episodes: {len(todo)}")
    if not todo:
        prev_dirty = (rj(DIRTY_FILE, None) or {}).get("cids")
        if prev_dirty is None:
            wj(DIRTY_FILE, {"cids": [], "at": time.strftime("%F %T")})
        pit = emit_pit(ledger, catalog, dead)
        try:
            wj(RUN_STATUS_FILE, {"synced": 0, "failed": 0, "consec_fail": 0, "deferred": 0,
                                 "true_missing": pit["true_missing"], "status": pit["status"]})
        except Exception:
            pass
        nb, nc = audit(cid)
        remain = len([e for e in catalog if e["guid"] not in ledger])
        ntfy("The Rest Is History sync: up to date",
             f"{'全集進度：剩 ' + str(remain) + ' 集（backfill 下輪續）' if BACKFILL else 'RSS 無新集'}。"
             f"\n頻道首頁 {nb} 篇、缺封面 {nc}。", 1)
        return
    marked = parts_marked()          # 分片 resume 錨點
    state = {"synced": 0, "failed": [], "consec_fail": 0, "deferred": 0,
             "dirty_cids": set(), "posted_by_cid": {}}
    todo_all = list(todo)            # 摘要用（todo 會被分組消費）
    log(f"parallel: {PAR_WORKERS} workers ｜ 時間預算 {TIME_BUDGET_MIN}min")
    stop = False
    # 12-04 編號制：按官方編號分頻道處理（取代計數式輪轉——日更跳最新集 count≠num 錯位根治）
    groups = {}
    for e in todo:
        groups.setdefault((e["num"] - 1) // CH_CAP, []).append(e)
    num_by_guid = {x["guid"]: x["num"] for x in catalog if x.get("guid")}
    try:
        for idx in sorted(groups):
            if stop:
                break
            g = groups[idx]
            target = channel_for_num(g[0]["num"], cid)   # 確保目標區間頻存在（缺即建）
            if not target:                            # 12-08 修：建頻失敗 → 跳過本區段（不錯放進他頻）
                log(f"⏭ 區段 {idx*CH_CAP+1:03d}-{(idx+1)*CH_CAP:03d} 頻道未就緒，本輪跳過（下輪續建）")
                continue
            cid = target
            acct = routed_acct(cid)                   # P2：換頻先對齊帳號 session
            _ensure_shift_lease(acct)                 # upload_slots v2：回填開班取 1 次 20m 租約
            state["_ctrl"] = _get_slot_ctrl(acct)
            cover = channel_cover_bytes(cid)          # 換頻重抓（O(1) GetPrivateChannel）
            lo, hi = idx * CH_CAP + 1, (idx + 1) * CH_CAP
            inr = sum(1 for gu in ledger
                      if gu in num_by_guid and (num_by_guid[gu] - 1) // CH_CAP == idx)
            room = max(CH_CAP - inr, 0)               # 區間容量（編號制下 ≤100 恆真）
            if len(g) > room:
                log(f"⏱ {lo:03d}-{hi:03d} 僅剩 room {room}——{len(g) - room} 集溢出下輪續傳")
                g = g[:room]
            if not g:
                continue
            log(f"chunk: {len(g)} eps → cid {cid[:8]}（{lo:03d}-{hi:03d}）")
            with ThreadPoolExecutor(max_workers=PAR_WORKERS) as ex:
                futs = []
                for e in g:
                    if not _time_left_ok():
                        log("⏱ 時間預算用盡——未派發集下輪續傳（免 timeout 殺 run）")
                        stop = True
                        break
                    with _LOCK:
                        if state["consec_fail"] >= 3:   # 風暴窗 breaker（11-27）
                            log(f"⛈ 風暴窗：連續 {state['consec_fail']} 集上傳失敗——提早收工")
                            stop = True
                            break
                    futs.append(ex.submit(_process_episode, e, cid, cover,
                                          have, marked, ledger, state))
                for f in as_completed(futs):
                    try:
                        f.result()
                    except Exception as ex:
                        log(f"worker 未預期錯誤: {str(ex)[:80]}")
        # 收尾釋放已完成感測器槽位＋印出遙測
        for _ac, _ct in list(_SLOT_CTRLS.items()):
            try:
                if _ac != _SESS_ACCT[0]:
                    ensure_acct(_ac)
                _ct.poll_sensors(cid, force=True, check_index=False)
            except Exception:
                pass
            log(f"slot telemetry ({_ac}): {_ct.stats()}")
    finally:
        _release_all_shift_leases()
    if _UP_GATE is not None:
        log(f"upload gate telemetry: {_UP_GATE.snapshot()}")

    synced, failed = state["synced"], state["failed"]
    new_dirty = sorted(state.get("dirty_cids") or ())
    prev_dirty = set((rj(DIRTY_FILE, {}) or {}).get("cids") or ())
    dirty_set = prev_dirty | set(new_dirty)

    # the_rest_is_history-daily 單集最新集 O(1) MoveMedia2Top（取代全頻排序；成功即免再入 the_rest_is_history_dirty）
    if not BACKFILL and synced == 1 and len(new_dirty) == 1:
        top_cid = new_dirty[0]
        newest_date = max((x["date"] for x in catalog), default=None)
        synced_eps = [e for e in todo_all if e["guid"] in ledger]
        if len(synced_eps) == 1 and (newest_date is None or synced_eps[0]["date"] >= newest_date):
            routed_acct(top_cid)
            if _move_newest_to_top(top_cid, state["posted_by_cid"].get(top_cid) or []):
                dirty_set.discard(top_cid)

    wj(DIRTY_FILE, {"cids": sorted(dirty_set), "at": time.strftime("%F %T")})

    if state["consec_fail"] >= 3:
        ntfy(f"{_eff_label()} drain：風暴窗提早收工",
             f"連續 {state['consec_fail']} 集上傳失敗（平台擁塞）。本輪 {synced} 成功；"
             f"下輪排程自動續傳。", 3)
    pit = emit_pit(ledger, catalog, dead)
    try:
        wj(RUN_STATUS_FILE, {
            "synced": synced,
            "failed": len(failed),
            "consec_fail": state["consec_fail"],
            "deferred": state.get("deferred", 0),
            "true_missing": pit["true_missing"],
            "status": pit["status"],
            "at": time.strftime("%F %T"),
        })
    except Exception:
        pass
    if BACKFILL:
        _maybe_git_progress(force=True)   # 收尾 flush 剩餘進度
    nb, nc = audit(cid)
    preview = todo_all[:20]
    ep_lines = "\n".join(
        f"• {e['date'].strftime('%m-%d')} {e['title'][:60]}"
        f" → [{(e['num'] - 1) // CH_CAP * CH_CAP + 1:03d}"
        f"-{((e['num'] - 1) // CH_CAP + 1) * CH_CAP:03d}]"
        for e in preview
    )
    if len(todo_all) > len(preview):
        ep_lines += f"\n• …及其他 {len(todo_all) - len(preview)} 集"
    body = (f"同步 {synced}/{len(todo_all)} 集（{'全集 backfill' if BACKFILL else '日更'}）：\n"
            + ep_lines
            + f"\n頻道首頁 {nb} 篇｜缺封面 {nc}"
            + f"\n全集進度 {pit['completed_eps']}/{pit['official_available']}"
            + f"（剩 {pit['true_missing']}）")
    if failed:
        body += "\n失敗（下輪續傳）：" + "、".join(failed[:10])
    if state.get("deferred"):
        body += f"\n延後 {state['deferred']} 集（預算/風暴窗——下輪續傳）"
    if synced == 0 and todo_all:
        ntfy(f"{_eff_label()} sync: TOTAL FAIL 0/{len(todo_all)}",
             body + "\n全數失敗——疑似平台端故障（保存異常類）。GA 標記 failure；下輪排程自動續傳。", 4)
        log("done (exit 1: zero-sync total failure)")
        sys.exit(1)                       # 全敗＝GA failure——success conclusion 不得掩蓋零產出（11-25 教訓）
    ntfy(f"{_eff_label()} sync: {'PARTIAL' if failed else 'OK'} {synced}/{len(todo_all)}", body, 4 if failed else 3)
    log("done")


if __name__ == "__main__":
    main()
