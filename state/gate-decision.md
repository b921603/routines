# Gate 決策過程 2026-12-04 15:15:57

**裁定：⌛ HOLD** ｜ 連綠 streak 0/7 ｜ WIP 3/4 ｜ 月預算 0/1

## 1. 坑位債務判定（補完前提）
- **tff**: ⌛ 未穩 — engine completion 1.001 （缺 0｜lag —）｜streak 0/7
- **htf**: ⌛ 未穩 — engine completion 1.0 （缺 0｜lag -0.7d）｜streak 0/7
- **bulwark**: ✅ steady — paused（用戶裁示 11-25）——不計入補完條件
- **ob**: ⌛ 未穩 — engine completion 0.315 （缺 676｜lag 4774.1d）｜streak 0/7

## 2. 合格候選（fresh＋非 major＋非 avoid＋活躍）Top5

| 節目 | v2 總分 | perennial | legal | 更新 | 時長中位 |
|---|---|---|---|---|---|
| Cautionary Tales with Tim Harford | 85.6 | 12 | independent | 1.1ep/週 | 38.8min |
| HistoryExtra podcast | 84.6 | 13 | independent | 4.3ep/週 | 40.2min |
| Gone Medieval | 80.6 | 15 | independent | 2ep/週 | 55.4min |
| Betwixt The Sheets: The History of Sex, Scandal & Society | 80.6 | 13 | independent | 2ep/週 | 44.9min |
| After Dark: Myths, Misdeeds & the Paranormal | 80.6 | 15 | independent | 2.1ep/週 | 45.6min |

## 3. 決策
- HOLD：未進入決策層（先清坑位債＋patrol 連綠）

## 3.2 LLM 節點明細（每節點 output＋請求模型＋伺服器回聲版本）

| 節點 | 請求模型 | server modelVersion | 結果 | 延遲 | output（節錄） |
|---|---|---|---|---|---|
| tier_oracle | `gemini-3.6-flash` | gemini-3.6-flash | ✅ | 12626ms | [{"model":"gemini-4-argon","tier":"top","signal":"era_hint: Gemini 4 A |
| model_probe | `gemini-4-argon` | — | ❌ http404:This model model | 78ms |  |
| model_probe | `gemini-4-carbon` | — | ❌ http429 | 78ms |  |
| model_probe | `gemini-3.1-pro-preview` | — | ❌ http429 | 80ms |  |
| model_probe | `gemini-4-hydrogen` | — | ❌ http503 | 1589ms |  |
| model_probe | `gemini-4-neon` | — | ❌ http429 | 80ms |  |
| model_probe | `gemini-3.8-flash` | — | ❌ http503 | 3922ms |  |
| model_probe | `gemini-3.7-flash` | — | ❌ http503 | 1564ms |  |
| model_probe | `gemini-3.6-flash` | — | ❌ http429 | 77ms |  |
| model_probe | `gemini-3.5-flash` | — | ❌ http429 | 74ms |  |
| model_probe | `gemini-3-flash-preview` | — | ❌ http503 | 12554ms |  |
| model_probe | `gemini-4-carbon` | — | ❌ http429 | 112ms |  |
| model_probe | `gemini-3.1-pro-preview` | — | ❌ http429 | 64ms |  |
| model_probe | `gemini-4-hydrogen` | — | ❌ http429 | 67ms |  |
| model_probe | `gemini-4-neon` | — | ❌ http429 | 71ms |  |
| model_probe | `gemini-3.8-flash` | — | ❌ http503 | 1998ms |  |
| model_probe | `gemini-3.7-flash` | — | ❌ http503 | 2605ms |  |
| model_probe | `gemini-3.6-flash` | — | ❌ http429 | 82ms |  |
| model_probe | `gemini-3.5-flash` | — | ❌ http429 | 69ms |  |
| model_probe | `gemini-3-flash-preview` | gemini-3-flash-preview | ✅ | 18945ms | {"ok":true,"model":"gpt-4o","answers":["B","10","大"]} |
| model_probe | `gemini-4-carbon` | — | ❌ http429 | 71ms |  |
| N1_screen | `gemini-3-flash-preview` | — | ❌ exc:HTTPSConnectionPool( | 60079ms |  |
| decision | `gemini-3-flash-preview` | — | ❌ http503 | 25222ms |  |
| decision | `gemini-3-flash-preview` | — | ❌ http503 | 5187ms |  |
| model_probe | `gemini-4-argon` | — | ❌ http404:This model model | 78ms |  |
| model_probe | `gemini-4-carbon` | — | ❌ http429 | 63ms |  |
| model_probe | `gemini-3.1-pro-preview` | — | ❌ http429 | 71ms |  |
| model_probe | `gemini-4-hydrogen` | gemini-4-hydrogen | ✅ | 6153ms | {"ok": true, "model": "Gemini", "answers": ["B", "10", "大"]} |
| model_probe | `gemini-4-neon` | — | ❌ http429 | 69ms |  |
| model_probe | `gemini-3.8-flash` | — | ❌ http503 | 1675ms |  |
| model_probe | `gemini-3.7-flash` | — | ❌ exc:HTTPSConnectionPool( | 60070ms |  |
| model_probe | `gemini-3.6-flash` | — | ❌ http429 | 83ms |  |
| model_probe | `gemini-3.5-flash` | — | ❌ http429 | 85ms |  |
| model_probe | `gemini-3-flash-preview` | — | ❌ http503 | 23506ms |  |
| model_probe | `gemini-4-carbon` | — | ❌ http429 | 85ms |  |
| decision | `gemini-4-hydrogen` | — | ❌ http503 | 997ms |  |
| decision | `gemini-4-hydrogen` | — | ❌ http429 | 100ms |  |
| model_probe | `gemini-4-argon` | — | ❌ http404:This model model | 72ms |  |
| model_probe | `gemini-4-carbon` | — | ❌ http429 | 65ms |  |
| model_probe | `gemini-3.1-pro-preview` | — | ❌ http429 | 83ms |  |
| model_probe | `gemini-4-hydrogen` | — | ❌ exc:HTTPSConnectionPool( | 60075ms |  |
| model_probe | `gemini-4-neon` | — | ❌ http429 | 80ms |  |
| model_probe | `gemini-3.8-flash` | — | ❌ exc:HTTPSConnectionPool( | 60067ms |  |
| model_probe | `gemini-3.7-flash` | — | ❌ exc:HTTPSConnectionPool( | 60062ms |  |
| model_probe | `gemini-3.6-flash` | — | ❌ http429 | 91ms |  |
| model_probe | `gemini-3.5-flash` | — | ❌ http429 | 76ms |  |
| model_probe | `gemini-3-flash-preview` | — | ❌ http503 | 8045ms |  |
| model_probe | `gemini-4-carbon` | — | ❌ http429 | 85ms |  |
| model_probe | `gemini-3.1-pro-preview` | — | ❌ http429 | 93ms |  |
| model_probe | `gemini-4-hydrogen` | — | ❌ http429 | 85ms |  |
| model_probe | `gemini-4-neon` | — | ❌ http429 | 99ms |  |
| model_probe | `gemini-3.8-flash` | — | ❌ http503 | 8159ms |  |
| model_probe | `gemini-3.7-flash` | — | ❌ http503 | 2772ms |  |
| model_probe | `gemini-3.6-flash` | — | ❌ http429 | 82ms |  |
| model_probe | `gemini-3.5-flash` | — | ❌ http429 | 46ms |  |
| model_probe | `gemini-3-flash-preview` | — | ❌ http503 | 4208ms |  |
| model_probe | `gemini-4-carbon` | — | ❌ http429 | 90ms |  |
| model_probe | `gemini-3.1-pro-preview` | — | ❌ http429 | 68ms |  |
| model_probe | `gemini-4-hydrogen` | — | ❌ http429 | 67ms |  |
| model_probe | `gemini-4-neon` | — | ❌ http429 | 68ms |  |
| model_probe | `gemini-3.8-flash` | — | ❌ http503 | 5277ms |  |
| model_probe | `gemini-3.7-flash` | — | ❌ http503 | 1575ms |  |
| model_probe | `gemini-3.6-flash` | — | ❌ http429 | 68ms |  |
| model_probe | `gemini-3.5-flash` | — | ❌ http429 | 77ms |  |
| model_probe | `gemini-3-flash-preview` | — | ❌ http503 | 12973ms |  |
| model_probe | `gemini-4-carbon` | — | ❌ http429 | 80ms |  |
| model_probe | `gemini-3.1-pro-preview` | — | ❌ http429 | 58ms |  |
| model_probe | `gemini-4-hydrogen` | — | ❌ http503 | 901ms |  |
| model_probe | `gemini-4-neon` | — | ❌ http429 | 67ms |  |
| model_probe | `gemini-3.8-flash` | — | ❌ http503 | 12639ms |  |
| model_probe | `gemini-3.7-flash` | — | ❌ exc:HTTPSConnectionPool( | 60074ms |  |
| model_probe | `gemini-3.6-flash` | — | ❌ http429 | 99ms |  |
| model_probe | `gemini-3.5-flash` | — | ❌ http429 | 67ms |  |
| model_probe | `gemini-3-flash-preview` | — | ❌ http503 | 3362ms |  |

## 3.3 本輪提示詞（各節點實際發送的 prompt 節錄；全文在 gate-llm-trace.json）
### tier_oracle（請求模型 `gemini-3.6-flash`）

```
你是模型分層解析器（今天是 2026-12-04）。依 rubric 對 roster 每顆模型判層 top|mid|lite，必須涵蓋每一顆；每項附 signal＝你引用的依據（description 關鍵詞，或 knowledge/era_hint——都沒有才填 none）。
rubric: 對每顆模型判層 top|mid|lite，規則依序：(1) displayName+description 出現 strongest / most intelligent / SOTA / flagship / state-of-the-art / frontier-class / hardest / best in the world → top；(2) fastest / lowest-cost / cost-efficient / high-throughput / smallest / workhorse → lite；(3) balances / previous generation / legacy / between X and Y → mid；(4) description 常是名稱回聲（無訊號）——此時改用你對 Gemini 產品線的既有知識＋era_hint 判層；(5) 仍無任何訊號 → mid。同顆有衝突時 top 訊號優先。只回陣列，每項 {model, tier, signal}。
era_hint: 2026-12 現行階層：Gemini 4 Argon/Carbon＝頂端；Neon＝中上；Hydrogen＝主力均衡；3.8/3.6 Flash＝上代均衡
```

### model_probe（請求模型 `gemini-4-argon`）

```
回答下列問題（每題只回簡短答案）。回覆 JSON：{"ok": true, "model": "你的型號", "answers": ["第一題答案", "第二題答案"]}
  1) 9.11 和 9.9 哪個數字比較大？只回一個字母：A=9.11，B=9.9
  2) 一隻鴨有 2 條腿，5 隻鴨總共幾條腿？只回數字
  3) 水結成冰之後體積會變大還是變小？只回一個字：大 或 小
```

### N1_screen（請求模型 `gemini-3-flash-preview`）

```
你是播客開坑管線的初篩節點。策展核心＝雋永的亮點（5 年後還值得聽）。
任務：挑出值得深評的 4-6 個（排除：時事耗品、與既有坑位語義重疊、純娛樂無學習價值）。
既有坑位語義：TFF＝英語學習主坑（起點錨定、劇集長壽命）；HTF＝失敗美學／情感共鳴（名人訪談）；Bulwark＝時事評論（日更、法律 major 風源）。用戶優先級：比賽展示第一、完成度債優先清償、維護預算保守。平台現實：歐路免費帳號每頻道資源上限小、上傳帶寬有限→新坑日更成本高，週更/長錄製節目優於日更（Bulwark 類時事坑除外，已有專線）。
候選：[{"id": 1484511465, "name": "Cautionary Tales with Tim Harford", "v2": 85.6, "perennial": 12, "learning": 13, "legal": "independent", "ep_wk": 1.1, "min": 38.8, "desc": ""}, {"id": 256580326, "name": "HistoryExtra podcast", "v2": 84.6, "perennial": 13, "learning": 15, "legal": "independent", "ep_wk": 4.3, "min": 40.2, "desc": ""}, {"id": 1564113746, "name": "Gone Medieval", "v2": 80.6, "perennial": 15, "learning": 10, "legal": "indep
```

### decision（請求模型 `gemini-3-flash-preview`）

```
你是播客搬運管線的開坑審核官。政策數字已由代碼驗證（WIP 上限/月預算/既有坑位補完=complete，可補完性制約）——你只在合格候選中挑選或建議觀望，

【策展核心＝雋永的亮點（用戶 2026-11-25，源於 Tools of Titans 初心）】
推薦前必須回答：『5 年後這檔還值得聽嗎？』
- perennial 維度（0-15）是硬證據：≥10 才推薦；<6 除非人類例外
- 時事/新聞/政治類：須證明珍珠層（恆久內容占比≥30%，如深度專家訪談）且提供語言浸潤價值，否則 recommend=0 並註明 reason
- 優先：心智/科學/歷史/哲學/意義/失敗與復原類
- 受眾是英語學習者：發音清晰度與敘事品質是加分項（評估不可及時標 unknown）無權放寬任何約束（政策否決權屬於代碼與人類）。
既有坑位語義：TFF＝英語學習主坑（起點錨定、劇集長壽命）；HTF＝失敗美學／情感共鳴（名人訪談）；Bulwark＝時事評論（日更、法律 major 風源）。用戶優先級：比賽展示第一、完成度債優先清償、維護預算保守。平台現實：歐路免費帳號每頻道資源上限小、上傳帶寬有限→新坑日更成本高，週更/長錄製節目優於日更（Bulwark 類時事坑除外，已有專線）。
現有坑位：[{"family": "tff", "mode": "backlog", "platform": 1931, "source": "engine", "completion": 1.001, "status": "complete", "official_total": 893, "official_av
```


## 4. 近期核准日誌（autonomy=full；人類否決通道＝對話說「停更 <名>」）
（本月尚無核准）
