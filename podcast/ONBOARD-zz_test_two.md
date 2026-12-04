# ZZ Test Two（`zz_test_two`）上線手冊

> scaffolder 於 2026-10-27 生成；形制比照 ob（routines 內建五件套之二：daily+backfill）。

## Secrets（repo Actions secrets）

| key | 必要性 | 說明 |
|---|---|---|
| `PODCAST_COOKIE` / `SVC_USER` / `SVC_PASS` | 共享（已有） | Eudic 頻道 API 憑證 |
| `NTFY_URL` | 共享（已有） | 失敗/同步通知 |
| `ZZ_TEST_TWO_CID` | **可選** | 頻道 CID。不設＝引擎首跑自動建頻道並寫 `trail/zz_test_two_channel.json`；手動開頻道才需要 |

## 首跑

1. Actions → `zz_test_two-backfill` → Run workflow（或 onboard 勾選 first_run 自動觸發）
2. 驗收三件：run `success` + ntfy `sync` 訊 + `trail/` commit（`zz_test_two progress:`）
3. 排程已隨 yml 上線：daily `45 14 * * *`、backfill 每 3h（1,4,7,...,22 點 30 分）

## 停更（Bulwark 先例）

刪/停兩 yml 的 `schedule`（或整檔移除）→ 引擎與 trail 保留可復原；
`policies.podcast.owners` 條目保留供稽核。

## 已知限制

- 無 sort step（`jobs/ob_sort.py` 為 ob 專屬拖曳序自動化）
- 無 preflight 步（ob 六迭代傷疤夾具）；import smoke（pyflakes+入口斷言）仍在
- 檔案級 claim（`zz_test_two` owner）：跨節目 slot 不聯防（eudic_slots 各自 owner）
- group 查找：錨定 `trail/zz_test_two_group.json` 為準；層2 elimination 已標死（防多新節目誤綁）

## 移除

`rm podcast/zz_test_two_update.py .github/workflows/zz_test_two-{daily,backfill}.yml podcast/ONBOARD-zz_test_two.md`
＋ policies owners 刪列。
