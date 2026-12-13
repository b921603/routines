# MECHANISMS — 機制對照表（「改 A 要動 B」檢查清單）

> 用途：機制修改後，沿表核對所有載體（script / workflow / 回歸閘）一併更新。
> 維護約定：新機制入庫時**同 commit**補列本表；閘門＝該機制的回歸測試必須先綠才准上。

## 1. OB 與中樞控制面（本倉 `routines`）

| 機制 | 真身（改這裡） | 載體 workflow | 回歸閘 |
|---|---|---|---|
| 頻道編號制路由 `channel_for_num`＋規範 `SERIES_NAME`（ep N→(N-1)//100 區間，4 位數 `901-1000` 安全剝離） | `podcast/ob_update.py` | `ob-daily.yml`、`ob-backfill.yml`（皆含 TCP BBR） | `preflight.py` **T13**、`tests/test_ob_routing_fix.py`、`tests/test_account_alloc_v2.py` |
| 一節目一帳號與 VIP 保護（`series_anchor`、`vip` 標記、VIP 單段對齊網頁 `needMachineTranslation="true"` 並移除死鍵 `allowMachineTranslation`、非 VIP 不呼熱迴圈 `BatchAiSubtitle` 走免費自動英文 ASR、409 合併保錨、排除 `test` 按系列計額） | `podcast/account_alloc.py`、`state/channel_accounts.json`、`podcast/ob_update.py` | `ob-daily.yml`、`ob-backfill.yml`、`alloc-init.yml` | `tests/test_series_anchor.py`、`tests/test_account_alloc_v2.py`、`tests/test_stage2_throughput.py` |
| 錯位自癒 `repair_misplaced`（偵測→重貼→驗證→mark 後寫解除；上限 3＋ntfy） | `podcast/ob_update.py` | 同上（選集前跑） | `preflight.py` **T15** |
| 批次刪除/轉移（`DeletePriveteMedia` / `MoveMedia2NewChannel`） | `jobs/ob_batchfix.py` | `ob-batchfix.yml`（手動） | smoke＋preflight |
| 頻道內集序（標題 ISO 日期降冪＋同集多段嚴格升冪＋無日期置底；讀 `trail/ob_dirty.json` 增量排序、單用 `sortby=0`、多帳 `routed_acct`；`ob-daily` 單集最新集走 O(1) `MoveMedia2Top`） | `jobs/ob_sort.py`（`OrderPriveteMedia`）、`podcast/ob_face_maint.py`、`podcast/ob_update.py` | `ob-backfill.yml` 收尾 step（含 `FLEET6591` 憑證）＋`ob-sort.yml`（`OB_SORT_ALL=1`） | `tests/test_phase_b_fixes.py`、`tests/test_stage2_throughput.py`、smoke＋preflight |
| 分組內頻道序（hi 降冪；先查 `GetPrivateChannelInfos` 差異比對防無害 no-op 假警告） | `podcast/ob_update.py` → `order_ob_group()` | 每輪引擎 run-start＋建新頻當下 | `preflight.py` T8、`tests/test_account_alloc_v2.py` |
| 帳本/pit/heal/接力（kill-safe 每集落帳＋每 5 集／5 分鐘批次 git commit `[skip ci]`＋收尾 flush；`BACKFILL` 目標化啟動 O(1) `GetPrivateChannel`；`ob-daily` 快跳登入；`ob-backfill` 完工自停閘＋防重疊接力 `OB_CHAIN_ENABLED`、`OB_BACKFILL_MAX=180`） | `podcast/ob_update.py` | `ob-daily.yml`、`ob-backfill.yml`（`id: gate`＋`actions: write` 接力步）＋trail commit | `preflight.py`、`tests/test_phase_b_fixes.py`、`tests/test_stage2_throughput.py` |
| 封面 SOP（頻道/各集/生成封面；`_THUMB`/`_EPART` 60s 執行緒安全 TTL 且於上傳成功後記 `ts`；切帳清空；內容優先文案） | `podcast/ob_face_maint.py`、`podcast/covers.py`、`podcast/ob_update.py` | `face-maint.yml`、引擎內建 | `preflight.py` **T7 / T10–T12**、`tests/test_account_alloc_v2.py`、`tests/test_stage2_throughput.py` |
| 上傳鏈與 Stage `#2` 三段式動態背壓（系統 `shutil.which("ffmpeg")` 平衡分段 `dur>3580→ceil(dur/3540)`、Fresh-FID 先佔槽再上傳、`GetPrivateMedias` 徽章＋`/ting/index` `#checkLimitedTip` 雙感測器 5 槽 AIMD、自適應 `K_up∈{1,2,3}`＋風暴熔斷＋單一純量 `timeout=1800`＋worker 獨立 Session 清池、`SLOT_BUSY` 秒退 `SlotBusyError`、無前置 `_exists()`、`GAP_READ=0.8`、`eudic_slots.py` v3 `update_exp`＋409 重試＋`[skip ci]`） | `podcast/slot_controller.py`、`podcast/ob_update.py`、`podcast/eudic_slots.py` | 引擎內建（`OB_UP_CONCURRENCY` 可覆寫） | `preflight.py` **T3–T7**、`tests/test_stage2_throughput.py`、`tests/test_slot_drift.py` |
| 部署前回歸（六輪迭代炸點固化 T0–T15） | `podcast/preflight.py` | `ob-daily`／`ob-backfill`／`ob-batchfix`／`ob-sort` 均為 deploy-gating step | 自身即閘 |
| 失敗診斷六步 SOP＋ntfy（12h 視窗過濾、`GITHUB_ENV` 傳遞 `TRIAGE_RUN_ID`） | `jobs/triage.py` | `ob-*` 失敗步、`triage.yml` | `preflight.py` T14、`tests/test_account_alloc_v2.py` |
| 統一免費層最強模型選型（「免費層可用，可用的當中最強的那個」：動態清單→能力排序→1-shot JSON 探測→快跳 400/403/404/429→滿 3 顆早停） | `lib/gemini_selector.py`、`steward/model_select.py`、`podcast/gate.py`、`jobs/grounding_probe.py`、`policies/policies.json` | `steward-select.yml`、`patrol.yml`（gate 步含 `NTFY_URL`）、`grounding-probe.yml` | `tier-oracle-selftest.yml`、`tests/test_gemini_selector.py`、`tests/test_steward_fallback.py` |
| 跨倉巡邏（動態讀 `policies.json` 納管 OB 與所有 active 坑位、略過 paused Bulwark、`MAX_PAGES=50`、B1 raw 比對三倉 `eudic_slots.py`、v2 分帳槽位視圖） | `podcast/patrol.py`、`podcast/slot_drift.py` | `patrol.yml` | `tests/test_slot_drift.py`、`tests/test_account_alloc_v2.py` |
| 全艦獨立 `ntfy` 推送（獨立 `requests.post` 絕不重用 `SES` 杜絕 Cookie 外洩＋JSON 三契約＋Unicode/emoji 安全） | `lib/ntfy.py`（全倉 8 處統一委派） | 全艦工作流（含 `podcast-backfill.yml`） | `tests/test_phase_a_fixes.py`、`jobs/scaffolder_selftest.py` |
| 每日打卡 03:00 TPE 換日線＋扁平 JSON 判定＋全遷 Ubuntu 動態抽取 runtime（`lib/setup-runtime.cjs`＋`actions/cache@v5` `ting-runtime-linux-v26.11.1`；公開倉 HEAD 零 `.node` 二進位） | `lib/eudic.cjs`、`lib/bridge.cjs`、`lib/setup-runtime.cjs`、`jobs/index.cjs`、`jobs/ting_ops.cjs` | `cron.yml`、`ting-ops.yml`、`discover.yml` | `tests/test_checkin_logic.cjs`、`tests/test_http_fetch.cjs`、`tests/test_phase_a_fixes.py`、`tests/test_phase_b_fixes.py` |
| 艦隊開帳去敏化（移除公開倉 `state/fleet.enc`，改以短期加密 Artifact 交付，僅提交去敏 `state/fleet.json`） | `jobs/fleet_provision.cjs`、`jobs/fleet_report.cjs` | `account-fleet.yml`（`upload-artifact@v6` `retention-days: 7`） | `tests/test_phase_b_fixes.py` |
| 海選與候選庫 HTTP/HTTPS 重定向共層（原生 `http://`＋5 跳 301–308 相對路徑解析） | `lib/http_fetch.cjs`、`jobs/discover.cjs`、`lib/candidates.cjs` | `discover.yml` | `tests/test_http_fetch.cjs`、`tier-oracle-selftest.yml` |
| 丟班雙重守衛（OB `>4.5h`＋生成船 `fleet-conductor` `>6h`；`cron.yml` 4 班＋`patrol.yml` 第 5 班補齊白天 13h10m 空檔） | `jobs/shift_guard.py` | `cron.yml`、`patrol.yml` | `tests/test_phase_a_fixes.py`、`tests/test_phase_b_fixes.py` |
| B2 跨倉共用檔同步閘（`push main` + `pull_request` 帶 `paths:` 過濾＋`workflow_dispatch`） | `podcast/shared_sync_gate.py` | `shared-sync-gate.yml` | `tests/test_shared_sync_gate.py`、`tests/test_phase_b_fixes.py` |

## 2. 生成船（fleet，P1/P2 機制）

| 機制 | 真身 | 載體 | 閘 |
|---|---|---|---|
| 模板＝`ob_update.py`＋`slot_controller.py`＋`ob-daily.yml`＋`ob-backfill.yml`（含 TCP BBR、`SERIES_NAME`、`routines` 接力派發 `fleet-conductor.yml`、`standalone` 打包 `slot_controller.py`、`policies.json` 同步寫入 `podcast.owners` 與 `pipeline.pits`） | `jobs/onboard_podcast.py` | `onboard.yml` | `scaffolder_selftest.py`（雙模式＋`slot_controller.py`＋零殘留） |
| 全艦重生（修一次全艦生效） | `jobs/fleet_upgrade.py`（sidecar `podcast/{slug}_onboard.json`） | `fleet-upgrade.yml`（push 自動 dry-run＋雙閘手動 apply） | 金絲雀＝`scaffolder_selftest.py` |
| 分帳並行派發制（per-account admission：每帳獨立允許 1 條全速填坑線，如 `main`＋`fleet6591` 並跑；管轄資格＝sidecar 存在；停更船不可復活） | `jobs/fleet_conductor.py` | `fleet-conductor.yml` | `tests/test_stage2_throughput.py`、E2E 47285786633 |

## 3. 他倉（獨立引擎，共用 `eudic_slots.py`）

| 倉 | 引擎與頻道拓樸 | 特有機制 | 回歸與同步 |
|---|---|---|---|
| `tf-engine` | `tfs_engine.py`（**9 頻道** `#001-100` … `#801-900`，`main` 存量帳，16k 單聲道全鏈一致；`#901+` 乾淨簡介＋自動封面＋`req_json` 5xx/空 body 重試＋`is_processing_box` 徽章解析） | `sync`（每 4h、TCP BBR、`/tmp/tfs_audio` 暫存清檔、`todo=0` 快速跳過 9 頻全掃）／`dedup-patrol`（每 12h＋`tff-sync` 聯動、30m `last_scan_at` 冷卻、**嚴禁刪除 `正在处理` 殭屍槽防護**、動態讀 `routines` active 頻道並跳過非 `main` 帳）／`pit_report.py`／`keepalive`（`[skip ci]`＋3x rebase）／月度全分頁活體 `audit` | `tests/test_tfs_phase_b.py`、`audit.yml`（月）、`pit-status/1`、B1/B2 |
| `htf-engine` | `htf_engine.py`（**2 頻道**：主頻道＋`How To Fail - Specials`，`main` 存量帳；`req_json` 5xx/空 body 重試＋create loop 瞬態防護） | `sync`（每 4h 與 TFF 錯峰、TCP BBR、`/tmp/htf_audio` 暫存清檔、無上傳跳過重排）／`subsync`／`pit_report.py`／`keepalive`（rebase retry）／月度全分頁活體 `audit`（雙頻道） | `tests/test_htf_phase_b.py`、`audit.yml`（月）、`pit-status/1`、B1/B2 |
| 跨倉共用 | `eudic_slots.py` v3（三倉 3/3 位元組一致：非 409 PUT 退避降級、`release()`/`update_exp()` 409 重試、`[skip ci]`、可調 `poll_s`、`peek_slots`；由 B1 raw 比對＋B2 push/PR 同步閘守衛） | — | `patrol.yml`（B1）、`shared-sync-gate.yml`（B2）、`tests/test_slot_drift.py` |

## 4. GA（GitHub Actions 層共識）

- **零產出＝exit 1**（success conclusion 不得掩蓋零產出）——ob 全敗路徑已守；新引擎照抄。
- **keepalive 心跳**：獨立倉 >60 天無活動 GA 停排程 → keepalive commit 必留（且須 `git pull --rebase` 重試防競態）。
- **ONBOARD_TOKEN**：`.github/workflows/*` 檔 `GITHUB_TOKEN` 禁推 → 推 workflow 必用 `ONBOARD_TOKEN`。
- **dispatch `ref=main` 必先 push**（先 push 再 dispatch，否則跑舊碼）。
- **Node 24 Actions**：三倉全面升級至 `checkout@v6`、`setup-python@v6`、`setup-node@v6`、`cache@v5`、`upload-artifact@v6`。

## 5. 歷史缺口閉環紀錄

1. ~~fleet-upgrade 無自動觸發~~ ✅ 已修。
2. ~~ob-batchfix／ob-sort 無 smoke 閘~~ ✅ 已修。
3. ~~`eudic_slots.py` 三倉副本漂移缺實測閘~~ ✅ 已修（2026-12-09：B1 `patrol.py` 改抓 `raw.githubusercontent.com` 3/3 比對；B2 `shared-sync-gate.yml` 補 `push main` 與 `workflow_dispatch`；刪除 `tf-engine`/`htf-engine` 未使用的 `account_alloc.py` 死副本）。
4. ~~`tf-engine`／`htf-engine` 音訊暫存擠爆 `actions/cache` 與 `rotate` 搶佔 600s 轉碼槽位~~ ✅ 已修（2026-12-09：音訊改 `/tmp/*_audio` 並於單集清檔、停用每小時 rotate 排程、純編輯 POST 預設不佔槽位）。
5. ~~`scaffolder_selftest` 漏 `account_alloc.py`、`triage.py` 缺 `subprocess`/無內文、`ob-*` 無 TCP BBR~~ ✅ 已修（2026-12-09）。
6. ~~`gate.py` 與 `steward/model_select.py` 割裂、免費層 429 長睡與死模型殘留~~ ✅ 已修（2026-12-09：統一收斂至 `lib/gemini_selector.py`）。
7. **帳本編輯 vs in-flight run（永久硬規則）**：編輯 `trail/done_ob.json`、`trail/ob-pit.json`、`state/upload_slots.json` 或派發 `ob-*` 前，必須確認**無 in-flight `ob-*` run**；對 `routines/main` 推任何非 trail commit 前必先 `git pull --rebase`。

## 6. 頻道→帳號分配

詳見 **`ACCOUNT-ALLOC.md`**（政策 `policies#allocation` v5／真相源 `state/channel_accounts.json`／實作 `podcast/account_alloc.py`）。
兩條硬約束：①同一 Podcast 全系列固定落於同一帳號（`series_anchor`＋規範 `SERIES_NAME`）；②存量 `grandfather` 鎖 `main`，新節目依艦隊空餘系列額度分配並依帳號 `vip` 標記安全處理 `needAISubtitle`。
