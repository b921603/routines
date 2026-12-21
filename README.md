# routines — Podcast Fleet Control Plane & Automation Hub

中樞控制面與多帳號播客歸檔／排程自動化倉（全體跑於 GitHub Actions 免費 Runner，不含任何機密或二進位檔）。

---

## 核心目的與不可動搖不變式

1. **「雋永的亮點」智能策展與全量歸檔**（`policies/policies.json` v6）：
   - 多區英語榜單（US/GB/AU/CA）× 六大長青分榜 × 非榜單種子池（`state/search_hints.json`），透過 Q1 四條硬紅線與四態目標平台覆蓋率探測（`< 70%` 或落後 `> 60 天` 才可入選；`unknown` 絕對禁止入選）把關。
   - 深度上下文畫像（`lib/context_enrich.py`：RSS 抽樣、Apple Lookup/Reviews、Wikipedia 背景、艦隊題材多樣性與回填天數估算）驅動 4 節點裁決網絡（`N1 → N2 → 強制 N3 紅隊 → N4 審美與結構化命名`），事後可透過 `retire.yml` 一鍵否決並寫入負面記憶。
   - 誠實高忠實度：絕不偽造遺失音檔或字幕；零產出必 `exit 1`；面向聽眾的內容導讀、官方封面、最新集在上、斷點續傳防重。
2. **動態雙帳抉擇與系列錨定（Series Anchor）**：
   - `podcast/account_alloc.py` 僅計算真實受管艦隊負載（忽略個人未受管頻道與測試頻道），以 `account_series_caps`（`main: 6 + fleet6591: 6 = 12`）與 45 分桶軟上限動態平衡雙帳，並對深訪談啟用 VIP 平手優勢。
   - 同一 Podcast 全系列鎖定同一帳號（`series_anchor`＋`grandfather_immutable`），絕不跨帳漂移；非 VIP 帳自動送 `needAISubtitle=false` 防 HTTP 500。
3. **統一免費層最強模型選型**（`lib/gemini_selector.py`）：
   - 唯一標準：「免費層可用，可用的當中最強的那個」。
   - 動態查 `GET /v1beta/models?pageSize=200` → 過濾非文字模態與 `steward/prior.json` 標記 deprecated 之型號 → 確定性能力排序 → 單發 1-shot JSON 探測（400/403/404/429 快跳、滿 `top_k=3` 即停）。
4. **跨倉統一核心層與同步閘（B1 / B2）**：
   - `podcast/eudic_slots.py`、`podcast/media_core.py`、`lib/ntfy.py` 三份正典檔於三倉（`routines` / `tf-engine` / `htf-engine`）維持位元組 100% 一致，由 `patrol.py`（B1）與 `shared-sync-gate.yml`（B2）雙重守衛。
5. **全艦對等維護與 P4.1 守衛式自癒**：
   - `jobs/show_sort.py`（多帳泛化排序）、`jobs/fleet_dedup.py`（多帳去重＋殭屍槽防護）、`podcast/patrol.py`（48h Day-0 寬限＋P4.1 分階段自癒）、`jobs/shift_guard.py`（OB / conductor / 每週 sweep 三重丟班守衛）。

---

## 主要模組與工作流

| 領域 | 核心檔案 | 主要 Workflows |
|---|---|---|
| 主力歸檔引擎（模板真身） | `podcast/ob_update.py`、`podcast/preflight.py`、`podcast/media_core.py`、`podcast/slot_controller.py` | `ob-backfill.yml`、`ob-daily.yml`、`ob-sort.yml`、`ob-doctor.yml`、`face-maint.yml`、`ob-batchfix.yml` |
| 智能海選、上下文與週報 | `jobs/discover.cjs`、`lib/candidates.cjs`、`lib/context_enrich.py`、`jobs/weekly_report.py` | `discover.yml`、`pages.yml` |
| 治理裁決、巡檢與事後否決 | `podcast/patrol.py`、`podcast/gate.py`、`jobs/auto_onboard.py`、`jobs/retire_podcast.py` | `patrol.yml`、`retire.yml` |
| 新船生成、升級與全艦維護 | `jobs/onboard_podcast.py`、`jobs/fleet_upgrade.py`、`jobs/fleet_conductor.py`、`jobs/show_sort.py`、`jobs/fleet_dedup.py` | `onboard.yml`、`fleet-upgrade.yml`、`fleet-conductor.yml`、`fleet-dedup.yml`、`scaffolder-selftest.yml` |
| 帳號動態配帳與跨倉同步 | `podcast/account_alloc.py`、`podcast/eudic_slots.py`、`podcast/slot_drift.py`、`podcast/shared_sync_gate.py` | `shared-sync-gate.yml`、`alloc-init.yml`、`account-fleet.yml` |
| 統一模型選型與日常維護 | `lib/gemini_selector.py`、`steward/model_select.py`、`jobs/shift_guard.py`、`jobs/triage.py`、`jobs/index.cjs`、`jobs/ting_ops.cjs` | `steward-select.yml`、`grounding-probe.yml`、`tier-oracle-selftest.yml`、`triage.yml`、`cron.yml`、`ting-ops.yml` |

---

## 本機驗證指令

```bash
python3 -m pyflakes lib/ntfy.py lib/gemini_selector.py lib/context_enrich.py podcast/media_core.py podcast/ob_update.py podcast/account_alloc.py podcast/patrol.py podcast/gate.py podcast/eudic_slots.py jobs/show_sort.py jobs/fleet_dedup.py jobs/retire_podcast.py jobs/weekly_report.py jobs/onboard_podcast.py jobs/scaffolder_selftest.py
python3 podcast/preflight.py
python3 -m unittest discover -s tests -v
node --test tests/*.test.cjs
python3 jobs/tier_oracle_selftest.py
python3 jobs/scaffolder_selftest.py
```

完整機制對照、改 A 動 B 清單與操作不變式詳見 [`MECHANISMS.md`](MECHANISMS.md) 與 [`ACCOUNT-ALLOC.md`](ACCOUNT-ALLOC.md)。
