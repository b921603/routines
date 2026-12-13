# 頻道→帳號動態分配機制（ACCOUNT-ALLOC · v6）

> 政策面：`policies/policies.json → allocation`（v6）｜真相源：`state/channel_accounts.json`｜決策日誌：`state/account-alloc.json`
> 實作：`podcast/account_alloc.py`｜一次性枚舉：`alloc-init.yml`（`workflow_dispatch`）

## 1. 核心硬約束（不變式）

1. **真實受管負載動態抉擇**：`managed_fleet_load()` 僅統計 `policies.pipeline.pits` 中未 `paused` 的受管節目與其對應分桶頻道，嚴格排除個人未受管頻道與 `source=test` 沙盒頻道。
2. **系列錨定與存量不可漂移（`series_anchor` + `grandfather_immutable`）**：同一 Podcast 的全部區段頻道永遠落於同一帳號；`fail_open_to_main = false` 杜絕滿載時靜默漂移。
3. **分帳容量上限**：以節目數上限 `account_series_caps`（`main: 6`、`fleet6591: 6`，總計 12 活躍節目）搭配單帳軟上限 `account_max_buckets = 45` 控管分桶數量。

## 2. 模型與動態平衡策略

```
帳號 = 憑證單元（SVC_USER/SVC_PASS env）× 獨立槽位池（每帳 ≤5 併發）× 頻道歸屬單位
```

- **自然平衡（`main_admits_new = true`）**：
  - 依 `(active_backfills, active_shows, round(est_weekly_eps, 1), managed_buckets)` 擇最小負載帳號。
  - 現況 `main = 3` 節目（TFF / HTF / OB，21 分桶）、`fleet6591 = 0` 節目（0 分桶）→ 新開前 3 坑自動精準配給 `fleet6591` 達成 `3:3` 均衡。
  - 均衡後遇平手時，**VIP 優先平手優勢（VIP tie-break）**會將深度長訪談節目路由至 VIP 帳號（`main`）。
- **門號閘安全隔離**：`state/fleet.json` 中標記 `phone_locked` 或 `pending_phone_bind` 的新帳自動排除於配帳池外，待門號綁定並改為 `active` 後方納管。

## 3. 決策流程

| 場景 | 行為 |
|---|---|
| **存量頻道** | `origin=grandfather` ＋ `series_anchor` 鎖原帳；`backfill()` 僅枚舉 `UploadedChannels`，絕不將個人訂閱混入受管狀態 |
| **新節目開坑** | `gate.py` 核准前呼叫 `assign_new_dynamic()` 預判 `assigned_acct`，Day-0 寫入 `pit-work-order.json`、sidecar 與 `series_anchor` |
| **上傳／排序／去重執行期** | `resolve(cid)` → `creds_env(acct)` → 獨立 `MediaClient` Session（`main` / `fleet6591` 隔離）→ `slots.claim(acct)` |
| **VIP 區分** | `is_vip(acct)` 讀取 `state/channel_accounts.json#accounts[acct].vip`：VIP 帳啟用 `needAISubtitle=true`＋`needMachineTranslation=true`；非 VIP 帳送 `false` 避開 HTTP 500 |

## 4. CLI 速查

```bash
python3 podcast/account_alloc.py status
python3 podcast/account_alloc.py backfill
python3 podcast/account_alloc.py assign <cid> <acct> --source ob --origin manual
```
