# A hombros de gigantes（`a_hombros_de_gigantes`）上線手冊

> scaffolder 生成；形制比照既有模板（daily + backfill + show_sort 收尾排序）。
> 模板溯源：`engine-template@1398ee4f7767`（生成器改動請跑 `jobs/scaffolder_selftest.py` 金絲雀）。
> 預配帳號：`fleet6591`

## Secrets（repo Actions secrets）

| key | 必要性 | 說明 |
|---|---|---|
| `PODCAST_COOKIE` / `SVC_USER` / `SVC_PASS` | 共享（已有） | 目標平台主帳 API 憑證 |
| `FLEET6591_SVC_USER` / `FLEET6591_SVC_PASS` | 共享（已有） | 艦隊副帳 API 憑證 |
| `NTFY_URL` | 共享（已有） | 失敗/同步通知 |
| `A_HOMBROS_DE_GIGANTES_CID` | **可選** | 頻道 CID。不設＝引擎首跑自動建頻道並寫 `trail/a_hombros_de_gigantes_channel.json` |

## 首跑

1. Actions → `a_hombros_de_gigantes-backfill` → Run workflow（或 onboard 勾選 first_run 自動觸發）
2. 驗收三件：run `success` + ntfy `sync` 訊 + `trail/` commit（`a_hombros_de_gigantes progress:`）
3. 排程：daily 每日錯峰（15:05Z 起 +7分/船）；**backfill 無排程**——由 `fleet-conductor` 分帳準入派發，收尾自動呼叫 `jobs/show_sort.py --slug a_hombros_de_gigantes` 維持日期降冪集序。

## 停更／事後否決

於 GitHub Actions 執行 `retire.yml`（輸入 `slug=a_hombros_de_gigantes` 與否決理由）：保留既有已上傳頻道與集數、停用自動化排程、預設退還當月開坑額度，並將偏好寫入負面記憶。
