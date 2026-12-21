# MECHANISMS — 機制對照表（「改 A 要動 B」檢查清單）

> 用途：機制修改後，沿表核對所有載體（script / workflow / 回歸閘）一併更新。
> 維護約定：新機制入庫時**同 commit**補列本表；閘門＝該機制的回歸測試必須先綠才准上。

## 1. 中樞控制面與自治策展（本倉 `routines`）

| 機制 | 真身（改這裡） | 載體 workflow | 回歸閘 |
|---|---|---|---|
| 跨倉共用核心層（`media_core.py` Thread-safe `MediaClient` / 超集 `parse_edit_page` / 抗偽造 `is_processing_box` / 禁語清洗 / 封面壓縮 ＋ `ntfy.py` 獨立推送＋`click` 雙通道＋3 次短退避重試 `0s/2s/5s` `timeout=15s` ＋ `eudic_slots.py` v3） | `podcast/media_core.py`、`lib/ntfy.py`、`podcast/eudic_slots.py` | 三倉共用，由 `patrol.yml`（B1）與 `shared-sync-gate.yml`（B2）守衛 | `tests/test_shared_sync_gate.py`、`tests/test_slot_drift.py`、`tests/test_stage3_autonomy.py`、`tests/test_post_ignition_recovery.py` |
| 智能海選 v3 × 9 大真實分類榜 × S 級原型反掃 × 四態覆蓋率 × 9×39 畫像 × 四軌 HTML 週報（4 英語區＋9 驗證長青分榜 `[1304,1533,1321,1318,1512,1487,1324,1301,1314]`＋`search_hints`＋`policies/taste_profile.json` S 級公開 RSS 原型反掃＋Q1 四紅線與 Q3 三處灰色地帶精準放行＋`<70% / >60d` 四態分類與專享詳細探測配額＋修復 `subscription_tree` 收藏夾加權與 14 主題 9×39 分類＋四軌分層 14 天快取畫像＋四軌分欄與 9 領域熱圖 `noindex` 週報） | `policies/taste_profile.json`、`jobs/discover.cjs`、`lib/candidates.cjs`、`lib/eudic.cjs`、`lib/context_enrich.py`、`jobs/weekly_report.py` | `discover.yml`（含 90 天 Artifact 與 `/docs/reports/latest.html`）、`pages.yml`（`build_type: workflow` 僅限 `docs/**` 與 `workflow_dispatch`，由 `discover.yml`/`patrol.yml` 於 `docs/` 變更後派發） | `tests/test_stage3_discovery.test.cjs`、`tests/test_stage3_autonomy.py`、`tests/test_curation_funnel_v3.py`、`tests/test_phase_b_fixes.py` |
| 智能裁決 Gate v3 × 四軌入圍池 × 兩段混合制 LLM × 分級 Thinking × 零黏性多層備援 × 原子上艦鎖（`backlog_wip_limit=0`＋未落地工單硬鎖 HOLD＋派發逾 2h 單次告警＋12 節目上限＋月預算 2＋退款不計額度＋近 30 天未退款核准排除＋`present=None` 禁入＋`thinking_policy` 節點分級＋Gen-4 省 `temperature`＋空 `non_thought` 拒洩草稿＋HTTP 429 立即快跳／503 單次重試／零黏性降級／全滅安全 HOLD＋prio-4 `ntfy`＋`assign_new_dynamic` 忽略個人頻道） | `podcast/gate.py`、`podcast/account_alloc.py`、`policies/policies.json`（v7）、`policies/taste_profile.json` | `patrol.yml`（先 `keep` 推狀態 → `auto-onboard` 僅標 `dispatched` → `keep-dispatch`） | `tests/test_gate_llm.py`、`tests/test_account_alloc_v2.py`、`tests/test_stage3_autonomy.py`、`tests/test_curation_funnel_v3.py`、`tests/test_post_ignition_recovery.py` |
| 事後一鍵否決閉環（保留已上傳頻道與集數＋`paused` 防復活＋停用排程＋標記 `vetoed`＋寫入 `vetoes[]` 負面記憶＋返還當月開坑額度＋同步清除 `channel_accounts.json`/`policies.json` 之 `series_anchor`） | `jobs/retire_podcast.py` | `retire.yml` | `tests/test_stage3_autonomy.py`、`tests/test_post_ignition_recovery.py` |
| 頻道編號制路由 `channel_for_num`＋規範 `SERIES_NAME`（ep N→(N-1)//100 區間，4 位數 `901-1000` 安全剝離）＋建分組禁語清洗＋`ensure_channel_cover`（run 級快取 `GetPrivateChannels` 修單頻端點缺 `Thumb` 假陰性） | `podcast/ob_update.py` | `ob-daily.yml`、`ob-backfill.yml`（含 TCP BBR） | `preflight.py` **T11–T13**、`tests/test_ob_routing_fix.py`、`tests/test_stage3_autonomy.py`、`tests/test_post_ignition_recovery.py` |
| 錯位自癒 `repair_misplaced`（偵測→重貼→驗證→mark 後寫解除；上限 3＋ntfy） | `podcast/ob_update.py` | 同上（選集前跑） | `preflight.py` **T15** |
| 全艦泛化集序排序（多帳獨立 Session、ISO 日期降冪＋同集分段嚴格升冪＋無日期置底、增量 `*_dirty.json`、異常保留未排 CID） | `jobs/show_sort.py`、`jobs/ob_sort.py` | `ob-backfill.yml`、`ob-sort.yml`、所有生成船 `*-backfill.yml` | `tests/test_phase_b_fixes.py`、`tests/test_stage3_autonomy.py` |
| 全艦多帳重複分片巡檢（覆蓋 `main`＋`fleet6591` 非 paused 節目、標題＋分段分組、裸 UUID 優先、最舊完成＋具封面正本、強制複用 `is_processing_box` 殭屍槽防護、30m 冷卻） | `jobs/fleet_dedup.py` | `fleet-dedup.yml`（每 12h＋手動 `dry_run`） | `tests/test_stage3_autonomy.py` |
| 跨倉巡邏＋P4.1 分階段守衛自癒＋私人頻道 JSON 唯讀旁車（脫鉤 `bulwark_update`、多帳掃描、`jobs/ting_audit.cjs` `/tmp/ting_audit.json` 偵測 `HasAudited`/`has_audio` 缺音檔孤兒/100% 缺 LRC 清單＋Web 活體集數交叉比對過濾已刪除快取殘留、B1 三模組比對、48h Day-0 寬限、live 元資料自癒＋VIP 限定 `ai_subtitle_requeue` 正式上線 `max_heals_per_run=10`＋`episode_cover_repost` 續留 shadow） | `podcast/patrol.py`、`jobs/ting_audit.cjs`、`podcast/slot_drift.py` | `patrol.yml`（落盤 `state/patrol-heal-log.json`） | `tests/test_slot_drift.py`、`tests/test_stage3_autonomy.py`、`tests/test_stage4_patrol_audit.py`、`tests/test_stage4_clients.test.cjs`、`tests/test_post_ignition_recovery.py` |
| 上傳鏈與 Stage `#2` 三段式動態背壓（系統 `ffmpeg` 平衡分段、雙感測器 5 槽 AIMD、自適應 `K_up∈{1,2,3}`＋風暴熔斷、單一純量 `timeout=1800`、`SLOT_BUSY` 秒退） | `podcast/slot_controller.py`、`podcast/ob_update.py`、`podcast/eudic_slots.py` | 引擎內建 | `preflight.py` **T3–T7**、`tests/test_stage2_throughput.py` |
| 統一免費層最強模型選型＋官方 5 頁文件先驗（`freshness.py` 抓 5 頁 `.md`＋熔斷守衛→零硬編碼排序＋過濾棄用／自動路由別名→`free_tier: false` 0-token 預跳過 `paid_only_skipped` 且 `true`/`None`/zero-day 照常探測→`minimal`/`low` thinking 1-shot 探測含 400 無 thinking 重試→按 `modelVersion` 去重滿 `top_k=5` 早停） | `steward/freshness.py`、`lib/gemini_selector.py`、`steward/model_select.py`、`podcast/gate.py`、`jobs/grounding_probe.py` | `steward-select.yml`（週一／四）、`patrol.yml`、`grounding-probe.yml`（Decision 3(2)=A 僅手動 `workflow_dispatch`） | `tier-oracle-selftest.yml`、`tests/test_gemini_selector.py`、`tests/test_steward_fallback.py`、`tests/test_post_ignition_recovery.py` |
| 每日例行同步 03:00 TPE 換日線＋每日分享積分（`a/b` 獨立語系池、行動版 UA、嚴格 200/403 冪等拒收 WAF 200 HTML/空體/過期日期、跨輪成功狀態承繼與失敗非零退出碼）＋四產品狀態通知（`a/b/c/d`＋`share a/b`）＋雙 Portal 支援＋公開 Trail PII/網域脫敏＋Ubuntu 動態抽取 runtime（`lib/setup-runtime.cjs` 優先 `.deb`＋條件式 `latest-linux.yml` SHA-512 校驗＋AppImage 兜底＋`actions/cache@v5`；公開倉零 `.node` 二進位） | `lib/eudic.cjs`、`lib/bridge.cjs`、`lib/setup-runtime.cjs`、`jobs/index.cjs`、`jobs/ting_ops.cjs` | `cron.yml`、`ting-ops.yml`、`discover.yml`、`patrol.yml` | `tests/test_checkin_logic.cjs`、`tests/test_stage4_clients.test.cjs`、`tests/test_http_fetch.cjs`、`tests/test_phase_b_fixes.py`、`tests/test_stage4_patrol_audit.py` |
| 艦隊擴編本機互動 Gmail `+alias` 與公開倉 PII 脫敏（零 App Password 入 Secrets、公開 `state/fleet.json` 遮罩信箱＋預設 `pending_phone_bind`） | `jobs/fleet_provision.cjs`、`jobs/fleet_report.cjs` | `account-fleet.yml`（7 天加密 Artifact） | `tests/test_phase_b_fixes.py`、`tests/test_stage3_discovery.test.cjs` |
| 三重丟班守衛（OB `>4.5h`＋生成船 `fleet-conductor` `>6h` 含 Day-0 缺 pit 保護＋每週 `sweep` `>8d` 兜底；尊重 `paused` 防復活） | `jobs/shift_guard.py` | `cron.yml`、`patrol.yml` | `tests/test_phase_a_fixes.py`、`tests/test_phase_b_fixes.py`、`tests/test_stage3_autonomy.py` |
| 部署前回歸與失敗診斷六步 SOP | `podcast/preflight.py`、`jobs/triage.py` | `ob-*` 門檻、`triage.yml` | `preflight.py` **T0–T15** |

## 2. 生成船（fleet，Stage `#3` 零雷上艦）

| 機制 | 真身 | 載體 | 閘 |
|---|---|---|---|
| 模板＝`ob_update.py`＋`media_core.py`＋`slot_controller.py`＋`ob-daily.yml`＋`ob-backfill.yml`（字界安全 `slugify`、乾淨 `short_name`/`ch_desc`、Day-0 `assigned_acct` 鎖定 `series_anchor`、`checkout@v6` `token: ONBOARD_TOKEN` 原生推送、同 commit 原子標記 `pit-work-order.json` `consumed`＋`gate-state.json` `onboarded`＋失敗 `ntfy` 警報） | `jobs/auto_onboard.py`、`jobs/onboard_podcast.py` | `onboard.yml` | `scaffolder_selftest.py`（雙模式＋零殘留）、`tests/test_post_ignition_recovery.py` |
| 全艦重生＋防復活閘（跳過 `paused: true` 船隻，保留 `assigned_acct`/`slot`/`desc`，`checkout@v6` 條件式 token，推送 dry-run 走 `lib/ntfy.py`） | `jobs/fleet_upgrade.py` | `fleet-upgrade.yml` | 金絲雀＝`scaffolder_selftest.py`、`tests/test_stage3_autonomy.py`、`tests/test_post_ignition_recovery.py` |
| 分帳並行派發制（per-account admission＋跳過 `paused`＋Day-0 缺 pit 補派 `missing=9999`） | `jobs/fleet_conductor.py` | `fleet-conductor.yml` | `tests/test_stage2_throughput.py`、`tests/test_stage3_autonomy.py` |

## 3. 獨立同步引擎倉（共用 `eudic_slots.py` / `media_core.py` / `ntfy.py`）

| 倉 | 引擎與頻道拓樸 | 特有機制 | 回歸與同步 |
|---|---|---|---|
| `tf-engine` | `tfs_engine.py`（9 頻道 `#001-100` … `#801-900`，`main` 存量帳，16k 單聲道；底層 HTTP/`req_json`/禁語/`parse_edit_page`/`is_processing_box`/`ntfy` 全委派至共用 `media_core.py` 與 `ntfy.py`） | `sync`（每 4h、TCP BBR、`/tmp/tfs_audio` 暫存清檔）／`dedup-patrol`（每 12h＋30m 冷卻＋殭屍槽防護）／`pit_report.py`／`keepalive`／月度活體 `audit` | `tests/test_tfs_phase_b.py`、`audit.yml`、`pit-status/1`、B1/B2 |
| `htf-engine` | `htf_engine.py`（2 頻道：主頻道＋Specials，`main` 存量帳；底層 HTTP/`req_json`/`parse_edit_page`/`ntfy` 全委派至共用 `media_core.py` 與 `ntfy.py`） | `sync`（每 4h 錯峰、TCP BBR、`/tmp/htf_audio` 暫存清檔）／`subsync`／`pit_report.py`／`keepalive`／月度活體 `audit` | `tests/test_htf_phase_b.py`、`audit.yml`、`pit-status/1`、B1/B2 |

## 4. GA 與倉務安全共識

- **零產出＝exit 1**；**keepalive 心跳**（含 rebase 重試）；**ONBOARD_TOKEN** 僅用於推送 `.github/workflows/*`；**dispatch `ref=main` 必先 push**；**帳本編輯避開 in-flight run**。
- **低調與防爬蟲不變式**：公開倉維持無行銷 description/topics；`/docs` 配置 `robots.txt`（`Disallow: /`）、`.nojekyll`、空白 `noindex` `docs/index.html` 與每份週報 HTML 內嵌 `noindex, nofollow` 標記，且僅透過私密 ntfy 傳遞連結。
