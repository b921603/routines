# 頻道→帳號分配機制（ACCOUNT-ALLOC）

> 2026-12-05 用戶裁示：**「妳來設計分配給兩隻帳號更新的機制，之後由機制決定怎麼分配 channel
> 給兩隻帳號。已在維護的 channel 留在原帳號更新。」**
> 政策面：`policies/policies.json → allocation`（v5）｜真相源：`state/channel_accounts.json`
> 實作：`podcast/account_alloc.py`｜一次性枚舉：`alloc-init.yml`（workflow_dispatch）

## 1. 兩條硬約束（用戶裁示，不變式）

1. **機制決定新頻道歸屬**——建頻前經 `assign_new()`，不由人手指定。
2. **存量頻道鎖原帳號**（grandfather）——`origin=grandfather` 不可自動改派；改派僅 `assign --origin manual` 明示工具可做（且需用戶點頭）。

## 2. 模型

```
帳號 = 憑證單元 × 槽位池（平台 per-account 併發 ≤5，T-063 實證）× 頻道歸屬單位
```

- **頻道綁帳號**：`MoveMedia2NewChannel` 僅同帳內有效——跨帳號不能互傳；頻道歸屬即上傳歸屬。
- **兩隻帳號**：`main`（b921603 生產線）＋ `fleet6591`（tingfleet6591，12-05 全流程上傳實證）。
  `echo0417` 手機閘全鎖（網安法綁號；待全新號碼）→ **不入簿**。
- **觀看端無差**（12-05 用戶主號實看裁決）：免費號上傳的集在付費端有 AI字幕/高亮導讀/下載鈕、
  無水印、與付費上傳無異——**字幕與高亮由觀看端 VIP 決定，與上傳帳號無關**。

## 3. 決策流程

| 場景 | 行為 |
|---|---|
| **存量頻道**（init 枚舉＋自我修復） | `origin=grandfather` → 鎖現帳（init 後全在 main；艦帳測試頻道在 fleet6591） |
| **新頻道建立** | `assign_new(source)`：軍艦候選（非 main、enabled、頻道數 < `fleet_cap_channels`）→ 負載最低者；滿/無 → `fail_open_to_main`＋需擴編告警；**main 永不收新**（`main_admits_new=false`） |
| **上傳時解析**（P2 運行時） | `resolve(cid)` → 命中 → 該帳；未映射＋帶當前帳 → 就地 grandfather（**引擎跑一輪自補清單**）→ `creds_env(acct)` → `login_as(acct)` → `slots.claim(acct)` → 上傳 |
| **失敗降級** | state 讀不到 → fail-open 走當前帳（同 eudic_slots 降級原則：**絕不擋生產線**） |

## 4. 狀態檔格式（`state/channel_accounts.json`）

```json
{
  "v": 1,
  "accounts": {"main": {"slots": 5, "env": ["SVC_USER","SVC_PASS"]},
               "fleet6591": {"slots": 5, "env": ["SVC_USER__FLEET6591","SVC_PASS__FLEET6591"]}},
  "channels": {"<cid>": {"acct": "...", "source": "ob|tff|htf|bulwark|test|backfill|manual",
                          "origin": "grandfather|assigned|manual", "at": "...", "name": "..."}},
  "policy_ref": "policies/policies.json#allocation"
}
```

讀寫＝GitHub Contents API 樂觀鎖（`eudic_slots` 同族；409 → 合併重試×3）。

## 5. 分期

| 期 | 內容 | 狀態 |
|---|---|---|
| **P1** | 政策入 `policies#allocation`（v5）＋ `account_alloc.py`（status/backfill/assign/resolve/assign_new）＋ 種子簿（OB5→main、測試2→fleet6591）＋ `alloc-init.yml` 枚舉 tff/htf/bulwark/分組等全部存量 → grandfather | **本檔落地** |
| **P2** | 運行時接線：`eudic_slots` v2（slot 帶 `acct`、per-account N=policy slots_per_account、無 acct 舊條目=main 池＝生產零變動）＋ ob 引擎 `routed_acct/ensure_acct`（換頻對齊 session、建頻 `assign_new`＋`record`、claim/release 帶 acct、main 憑證首次切換前快照、fail-open 不擋生產）＋ workflow `FLEET6591_SVC_USER/PASS` secrets（已寫入）＋ onboard standalone 帶 `account_alloc.py` | **✅ 12-05 已落地** |
| **P3** | ①擴編觸發＝`assign_new` fail-open→**ntfy 告警**（艦隊滿→開新艦 SOP）✅ ②**分帳審計 CLI**＝`python3 podcast/eudic_slots.py`（per-acct 堆視圖：各帳 active/N＋條目明細，只讀）✅ ③ tff/htf 三倉副本同步（eudic_slots v2＋account_alloc）✅ **12-06 完成**（PAT 加倉後 PUT×4 全200/201：387891cf/a1af9491/efa58776/5d5e79e8）④遷移工具（需重傳，另案） | **✅ 已落地（遷移工具另案）** |

## 6. 與既有機制的關係

- **fleet_conductor**（P1 派船跑 backfill）＝「哪條船哪個時段跑」——與本機制「頻道歸哪帳」**正交**，互不改寫。
- **eudic_slots**＝併發槽位統御；P2 升級為 per-account 池後，**每帳各 +5**（總容量翻倍即用戶所求「增加上傳槽位」）。
- **艦隊擴編 SOP**（Runbook）＝帳號從哪來；本機制＝頻道怎麼分。fleet 達 cap 時走 SOP 開 fleet6592…。
- **MECHANISMS.md** §4/§5 不變式不變；本檔為分配面的獨立真相。

## 7. CLI 速查

```bash
python3 podcast/account_alloc.py status
python3 podcast/account_alloc.py backfill          # CI（alloc-init.yml 或引擎 self-heal）
python3 podcast/account_alloc.py assign <cid> <acct> --source ob --origin manual
```
