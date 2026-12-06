# MECHANISMS — 機制對照表（「改 A 要動 B」檢查清單）

> 用途：機制修改後，沿表核對所有載體（script / workflow / 回歸閘）一併更新。
> 維護約定：新機制入庫時**同 commit**補列本表；閘門＝該機制的回歸測試必須先綠才准上。

## 1. OB（本倉 routines）

| 機制 | 真身（改這裡） | 載體 workflow | 回歸閘 |
|---|---|---|---|
| 頻道編號制路由 `channel_for_num`（12-04 根治：ep N→(N-1)//100 區間，取代計數式） | `podcast/ob_update.py` | ob-daily、ob-backfill（引擎 step） | preflight **T13** |
| 錯位自癒 `repair_misplaced`（偵測→重貼/轉移→驗證→mark 後寫解除；上限3＋ntfy） | `podcast/ob_update.py` | 同上（選集前跑） | preflight **T15** |
| 批次刪除/轉移（UI 合約：`DeletePriveteMedia`/`MoveMedia2NewChannel`，`mediaIds[]`） | `jobs/ob_batchfix.py` | **ob-batchfix.yml**（workflow_dispatch 一次性/例行） | smoke＋preflight（12-05 補） |
| 頻道內集序（拖曳排序：標題 ISO 日期降冪，用戶 11-27） | `jobs/ob_sort.py`（`OrderPriveteMedia`） | ob-backfill 收尾 step＋**ob-sort.yml** | smoke＋preflight（12-05 補） |
| 分組內頻道序（hi 降冪＝新集在上，用戶 12-02） | `podcast/ob_update.py` → `order_ob_group()` | 每輪引擎 run-start＋建新頻當下 | preflight T8 |
| 帳本/pit/heal（kill-safe 每集落帳；done=catalog∩ledger） | `podcast/ob_update.py` | ob-daily、ob-backfill＋trail commit | preflight 相關 |
| 封面 SOP（頻道/各集/生成封面三線） | `podcast/ob_face_maint.py`、`covers.py` | face-maint.yml、引擎內建 | preflight **T10–T12** |
| 上傳鏈（兩步式/退避/風暴窗/預算/槽位） | `podcast/ob_update.py`、`eudic_slots.py` | 引擎內建 | preflight **T3–T7** |
| 部署前回歸（六輪迭代炸點固化 T0–T15） | `podcast/preflight.py` | **ob-daily／ob-backfill／ob-batchfix／ob-sort** 均為 deploy-gating step | 自身即閘 |
| 失敗診斷六步 SOP＋ntfy | `jobs/triage.py` | ob* 失敗步、triage.yml | — |
| LLM 政策（allowlist／tier_oracle／era_hint） | `policies/policies.json`（碼 fail-loud 不搬回常數） | patrol、gate 調用 | tier-oracle-selftest.yml、K1–K6 |
| 跨倉巡邏（pit 對帳＋workflow roster＋ntfy） | `podcast/patrol.py` | patrol.yml | — |

## 2. 生成船（fleet，P1/P2 機制）

| 機制 | 真身 | 載體 | 閘 |
|---|---|---|---|
| 模板＝`ob_update.py`＋`ob-daily.yml`＋`ob-backfill.yml`（token 變換生成他船） | `jobs/onboard_podcast.py`（transform_engine/transform_yml/verify） | onboard.yml（海選→work order→生成→first_run 全自動） | scaffolder_selftest |
| 全艦重生（修一次全艦生效） | `jobs/fleet_upgrade.py`（sidecar `podcast/{slug}_onboard.json` 為配置真相源） | **fleet-upgrade.yml**：手動 apply（confirm=upgrade＋dry_run=false 雙閘）；**12-05 起模板 push→自動 dry-run＋ntfy 警報** | 金絲雀＝scaffolder_selftest（綠燈才動） |
| 派發制（conductor 管轄資格＝sidecar 存在；停更船不可復活） | `jobs/fleet_conductor.py` | fleet-conductor.yml | E2E 47285786633 |

## 3. 他倉（**不吃 ob 模板**——機制修改不會自動過去）

| 倉 | 引擎 | 特有機制 | 回歸 |
|---|---|---|---|
| `tf-engine` | `tfs_engine.py`（**單頻道制**→編號錯位類 bug 不適用） | sync／**rotate＝封面 LRU 重貼（防平台 fid GC，每時）**／keepalive／dedup／月度 fidelity audit | audit.yml（月） |
| `htf-engine` | `htf_engine.py`（單頻道） | 同上＋`OrderPriveteMedia` 集序＋probe1–4 | audit.yml（月） |
| 跨倉共用 | `eudic_slots.py`（**三倉各一份＝漂移風險**）、`pit_report.py`（tf/htf 各一） | — | ⚠ 無同步閘（見 §5-3） |
| 監控面 | 本倉 `patrol.py` 读两仓 raw pit＋workflow roster | patrol.yml | — |

## 4. GA（GitHub Actions 層共識）

- **零產出＝exit 1**（success conclusion 不得掩蓋零產出，11-25 教訓）——ob 全敗路徑已守；新引擎照抄。
- **keepalive 心跳**：獨立倉 >60 天無活動 GA 停排程 → onboard 生成的 keepalive commit 必留。
- **ONBOARD_TOKEN**：`.github/workflows/*` 檔 GITHUB_TOKEN 禁推 → 推 workflow 必用 ONBOARD_TOKEN。
- **dispatch ref=main 必先 push**（先 push 再 dispatch，否則跑舊碼——三次教訓）。

## 5. 已知缺口（12-05 審計，優化路線）

1. ~~fleet-upgrade 無自動觸發~~ ✅ 已修（push 模板路徑→自動 dry-run＋ntfy；apply 仍雙閘手動）。
2. ~~ob-batchfix／ob-sort 無 smoke 閘~~ ✅ 已修（pyflakes＋entrypoints＋preflight）。
3. **`eudic_slots.py` 三倉副本漂移**：待建跨倉 diff 閘（patrol 擴展：raw 比對三倉 blob，漂移→ntfy）。
4. **fleet-upgrade 現無目標**（sidecar=0；tff/htf 明確排除）→ 他倉機制同步需另立 `fleet-cross`（PAT 已可見兩倉）或把真正共用的邏輯沉澱進 `engine_kit.py` 後各倉引入。
5. ~~帳實不符3集~~ ✅ 已閉環（12-05 用戶證實未手動動過→移出帳本→backfill 補傳成功：Mouw/Anchee 05:29、[Unedited] 05:45，新 fileId、cid=001-100）。**過程教訓＝新缺口8**。
6. **遠端 config 累計6度被清** → 本地推送一律走 `jobs/git_push.sh`（PAT 只走 `GH_PAT` env，收尾移除 remote）。
7. tff/htf 無 offline preflight（僅月審）→ 可選：移植 preflight 骨架（低優先，單頻道風險面小）。
8. **帳本編輯 vs in-flight run**（12-05 實證）：編輯 `done_ob.json` 前必須**無 in-flight ob run**——run 的終端 flush（trail merge＋triage）以**本地帳本覆寫**、復活已刪集（當日實證 2 次）。正確順序＝cancel→等遺澤 flush 落完→除帳→立即 dispatch（`ref=main` 的 SHA 於**派發時**解析，晚推不污染新 run）。

## 6. 頻道→帳號分配（2026-12-05）

詳見 **`ACCOUNT-ALLOC.md`**（政策 `policies#allocation` v5／真相源 `state/channel_accounts.json`／實作 `podcast/account_alloc.py`）。
兩條硬約束：①新頻道由機制 `assign_new()` 決定歸屬（default=fleet6591、main 永不收新）
②存量 grandfather 鎖原帳（跨帳號不能互傳＝歸屬即上傳歸屬）。**P2 已落地（12-05）**：
eudic_slots v2 per-account 池（每帳+5；舊條目=main 零變動）＋ ob 引擎 routed_acct/ensure_acct
（建頻 assign_new＋record、claim 帶 acct、main 憑證快照、fail-open）＋ FLEET6591 secrets 已寫入。
