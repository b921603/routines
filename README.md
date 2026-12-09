# routines — Podcast Fleet Control Plane & Eudic Automation Hub

中樞控制面與主力搬運／日常打卡自動化倉（全體跑於 GitHub Actions 免費 Runner，不含任何機密）。

---

## 核心目的與不可動搖不變式

1. **「雋永的亮點」策展與全量搬運**（`policies/policies.json` v5）：
   - 只收 5 年後仍值得聽的長青英文 Podcast（`perennial` 硬門檻）；全數採 `backlog` 全量補庫，時事新聞類讓位（如 `The Bulwark Daily` 已 `paused`）。
   - 誠實高忠實度：絕不偽造遺失音檔或字幕；零產出必 `exit 1`；面向聽眾的內容導讀、官方封面、最新集在上、斷點續傳防重。
2. **一節目一帳號（Series Anchor）**：
   - `podcast/account_alloc.py` ＋ `state/channel_accounts.json` ＋ `policies.json#allocation.series_anchor` 保證同一 Podcast 的全部區段頻道固定落於同一個歐路帳號（存量 `grandfather` 鎖 `main`；新節目配對艦隊帳號並以不同系列計額、排除 `source=test` 測試頻道）。
   - 帳號具備 `vip: true/false` 標記，非 VIP 帳於 `uploadprivatemedia` 自動送 `needAISubtitle=false` 防 HTTP 500，並以最佳努力補排 `BatchAiSubtitle`。
3. **統一免費層最強模型選型**（`lib/gemini_selector.py`）：
   - 唯一標準：「免費層可用，可用的當中最強的那個」。
   - 動態查 `GET /v1beta/models?pageSize=200` → 過濾非文字模態與 `steward/prior.json` 標記 deprecated 之型號 → 依能力確定性排序（`gemini > gemma`、版本與等級、Gemma 參數量、無 `[:10]` 截斷）→ 單發 1-shot JSON 探測（400/403/404/429 快跳不長睡、滿 `top_k=3` 即停）。
   - 統一驅動 `steward/model_select.py`、`podcast/gate.py`、`jobs/grounding_probe.py`。
4. **跨倉槽位協調與同步閘（B1 / B2）**：
   - `podcast/eudic_slots.py` 為三倉（`routines` / `tf-engine` / `htf-engine`）共享真相源，採 v2 分帳槽位池（每帳獨立 5 併發）。
   - B1：`podcast/patrol.py` 每日經 `raw.githubusercontent.com` 實測三倉 blob 一致性。
   - B2：`.github/workflows/shared-sync-gate.yml` 於 `push main`、`pull_request`、`workflow_dispatch` 自動把關跨倉同步紀錄。
5. **日常歐路打卡與獎勵**：
   - `cron.yml`（`jobs/index.cjs`）與 `ting-ops.yml`（`jobs/ting_ops.cjs`）獨立穩定運作，並由 `jobs/shift_guard.py` 補發漏班任務。

---

## 主要模組與工作流

| 領域 | 核心檔案 | 主要 Workflows |
|---|---|---|
| On Being 主力引擎（模板真身） | `podcast/ob_update.py`、`podcast/preflight.py`、`podcast/ob_face_maint.py` | `ob-backfill.yml`（含 TCP BBR）、`ob-daily.yml`、`ob-sort.yml`、`ob-doctor.yml`、`face-maint.yml`、`ob-batchfix.yml` |
| 全艦治理、海選與巡檢 | `jobs/discover.cjs`、`podcast/patrol.py`、`podcast/gate.py`、`jobs/auto_onboard.py` | `discover.yml`、`patrol.yml` |
| 新船生成與全艦升級 | `jobs/onboard_podcast.py`、`jobs/fleet_upgrade.py`、`jobs/fleet_conductor.py`、`jobs/scaffolder_selftest.py` | `onboard.yml`、`fleet-upgrade.yml`、`fleet-conductor.yml`、`scaffolder-selftest.yml` |
| 帳號分流與跨倉槽位 | `podcast/account_alloc.py`、`podcast/eudic_slots.py`、`podcast/slot_drift.py`、`podcast/shared_sync_gate.py` | `shared-sync-gate.yml`、`alloc-init.yml`、`account-fleet.yml` |
| 統一模型選型與探針 | `lib/gemini_selector.py`、`steward/model_select.py`、`steward/freshness.py`、`steward/fallback.py`、`jobs/grounding_probe.py` | `steward-select.yml`、`grounding-probe.yml`、`tier-oracle-selftest.yml` |
| 診斷與日常維護 | `jobs/triage.py`、`jobs/subtitle_watchdog.py`、`jobs/index.cjs`、`jobs/ting_ops.cjs`、`jobs/shift_guard.py` | `triage.yml`、`subtitle-watchdog.yml`（手動）、`cron.yml`、`ting-ops.yml` |

> `podcast/engine_kit.py` 與 `podcast/covers.py` 保留為封面與共用工具件（由 `preflight.py` T9–T10 驗證）；新節目上艦現行一律走 `jobs/onboard_podcast.py`。

---

## 本機驗證指令

```bash
python3 -m pyflakes lib/gemini_selector.py steward/model_select.py podcast/ob_update.py podcast/account_alloc.py podcast/patrol.py podcast/gate.py podcast/ob_face_maint.py podcast/eudic_slots.py jobs/triage.py jobs/onboard_podcast.py jobs/scaffolder_selftest.py jobs/tier_oracle_selftest.py jobs/subtitle_watchdog.py jobs/grounding_probe.py
python3 podcast/preflight.py
python3 -m unittest discover -s tests -v
python3 jobs/tier_oracle_selftest.py
python3 jobs/scaffolder_selftest.py
node --check jobs/discover.cjs jobs/index.cjs jobs/ting_ops.cjs
```

完整機制對照、改 A 動 B 清單與操作不變式詳見 [`MECHANISMS.md`](MECHANISMS.md) 與 [`ACCOUNT-ALLOC.md`](ACCOUNT-ALLOC.md)。
