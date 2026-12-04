# Gate 決策過程 2026-12-04 14:26:01

**裁定：⌛ HOLD** ｜ 連綠 streak 0/7 ｜ WIP 3/4 ｜ 月預算 0/1

## 1. 坑位債務判定（補完前提）
- **tff**: ⌛ 未穩 — engine completion 1.001 （缺 0｜lag —）｜streak 0/7
- **htf**: ⌛ 未穩 — engine completion 1.0 （缺 0｜lag -0.7d）｜streak 0/7
- **bulwark**: ✅ steady — paused（用戶裁示 11-25）——不計入補完條件
- **ob**: ⌛ 未穩 — engine completion 0.3 （缺 691｜lag 4872.3d）｜streak 0/7

## 2. 合格候選（fresh＋非 major＋非 avoid＋活躍）Top5

| 節目 | v2 總分 | perennial | legal | 更新 | 時長中位 |
|---|---|---|---|---|---|
| Cautionary Tales with Tim Harford | 85.6 | 12 | independent | 1.1ep/週 | 38.8min |
| HistoryExtra podcast | 84.6 | 13 | independent | 4.3ep/週 | 40.2min |
| Gone Medieval | 80.6 | 15 | independent | 2ep/週 | 55.4min |
| Betwixt The Sheets: The History of Sex, Scandal & Society | 80.6 | 13 | independent | 2ep/週 | 44.9min |
| After Dark: Myths, Misdeeds & the Paranormal | 80.6 | 15 | independent | 2.1ep/週 | 45.6min |

## 3. 決策
- 基座：`gemini-3.6-flash` ｜ recommend：**1564113746** ｜ valid：True ｜ confidence：high ｜ autonomy：**full**
- ⚠ **DEMO 運行**：非裁決（HOLD／已決狀態下的網絡示範；無核准副作用，LLM 額度照計）
- 理由：[網絡] Gone Medieval：獲得中世紀軍事、政治與文化詞彙，長錄製格式適合訓練長時間的英文聽力專注力與深度理解。｜五判詞：在維護預算極為保守與歐路平台頻寬限制下，高頻更新的歷史節目極易累積維護負債；Gone Medieval 憑藉最高等級的永恆沉澱價值（perennial 15）與長錄製格式，完美契合 Tools of Titans 的雋永初心。中世紀專題歷史完全不受時效性侵蝕，時間越久越顯典藏知識庫的厚重價值，是五年後依然值得佔據主坑位的低維護、高純度長青資產。
- 風險：學習價值得分較低(10)，且單集平均長達 55.4 分鐘又無逐字稿，轉錄與編輯成本較高。｜紅隊：1. 完成度債與穩定性優先：OB 仍有 691 集欠債且所有坑位 streak 為 0/7，建議限制新坑抓取頻率以符合完成度債優先清償原則。2. 帶寬與轉錄成本控制：該節目無原廠字幕標記（transcript_tag=false）且為週更 2 集、單集長度 55.4 分鐘的高產出長節目，在保守維護預算及歐路免費帳號資源上限下，建議採取精選單集策展模式，而非全量訂閱追更。
- 完成態（done_when）：full 模式自動出 work order；propose 模式待人類點頭
- 證據引用：N1=篩選兼具高雋永度與學習價值、且無時事耗品屬性的歷史與人文知識類節目。｜N2 score=80｜perennial=15
- **N1 初篩**：篩選兼具高雋永度與學習價值、且無時事耗品屬性的歷史與人文知識類節目。
- **N2 深評**：開坑優先考量「維護預算」與「資源上限」。Cautionary Tales 憑藉官方逐字稿與適中更新率拿下首選；HistoryExtra 雖然學習價值高，但因高頻率（4.3集/週）且缺乏逐字稿，維護成本過高而降位。
- **N3 紅隊**：[{"pick": 1484511465, "veto": true, "fatal_risks": "1. 語義高度重疊：Cautionary Tales（歷史失誤與災難教訓）與既有 HTF 坑（失敗美學）在主題與情感共鳴上高度重疊，造成頻道策展定位冗餘。2. 違背完成度債優先原則：OB 坑仍欠 691 集未補完（完成度僅 30%），在維護預算保守且帶寬受限情況下，開新坑將嚴重擠占清償資源。", "hardening": "1. 暫緩新坑審查，資源優先導向清償 OB 歷史積壓。2. 若日後規劃引進，需針對 Tim Harford 節目進行嚴格的主題切片過濾，避開與 HTF 重疊的失敗訪談/故
- **N4 審美**：超越人類偏好高頻新鮮感與短時效益的直覺，選擇時間沉澱下價值反增的歷史深水區。寧可要一集55分鐘無懼歲月洗刷的嚴謹專題，也不為維護成本而向流行妥協。

## 3.2 LLM 節點明細（每節點 output＋請求模型＋伺服器回聲版本）

| 節點 | 請求模型 | server modelVersion | 結果 | 延遲 | output（節錄） |
|---|---|---|---|---|---|
| N1_screen | `gemini-3.6-flash` | gemini-3.6-flash | ✅ | 9313ms | {"shortlist":[1484511465,256580326,1564113746,1612090432,1705694900]," |
| N2_deep | `gemini-3.6-flash` | gemini-3.6-flash | ✅ | 10660ms | {
  "ranked": [
    {
      "itunes_id": 1484511465,
      "score_100" |
| N3_redteam | `gemini-3.6-flash` | gemini-3.6-flash | ✅ | 12987ms | {"veto":true,"fatal_risks":"1. 語義高度重疊：Cautionary Tales（歷史失誤與災難教訓）與既有 H |
| N3_redteam | `gemini-3.6-flash` | gemini-3.6-flash | ✅ | 9131ms | {"veto":true,"fatal_risks":"嚴重違反用戶優先級與平台限制：1. 完成度債未清償（OB 坑仍欠 691 集未補完， |
| N3_redteam | `gemini-3.6-flash` | gemini-3.6-flash | ✅ | 11896ms | {
  "veto": false,
  "fatal_risks": "",
  "hardening": "1. 債務與帶寬管控：OB  |
| N3_redteam | `gemini-3.6-flash` | gemini-3.6-flash | ✅ | 12294ms | {"veto":false,"fatal_risks":"無不可緩解之致命風險（獨立版權，且與既有 TFF/HTF/Bulwark 語義未見 |
| N3_redteam | `gemini-3.6-flash` | gemini-3.6-flash | ✅ | 11631ms | {"veto":false,"fatal_risks":"無原生逐字稿（transcript_tag: false）配合高更新頻率（週 4. |
| N4_taste | `gemini-3.6-flash` | gemini-3.6-flash | ✅ | 10047ms | {"final_pick":1564113746,"five_year_case":"在維護預算極為保守與歐路平台頻寬限制下，高頻更新的歷史 |

## 3.3 本輪提示詞（各節點實際發送的 prompt 節錄；全文在 gate-llm-trace.json）
### N1_screen（請求模型 `gemini-3.6-flash`）

```
你是播客開坑管線的初篩節點。策展核心＝雋永的亮點（5 年後還值得聽）。
任務：挑出值得深評的 4-6 個（排除：時事耗品、與既有坑位語義重疊、純娛樂無學習價值）。
既有坑位語義：TFF＝英語學習主坑（起點錨定、劇集長壽命）；HTF＝失敗美學／情感共鳴（名人訪談）；Bulwark＝時事評論（日更、法律 major 風源）。用戶優先級：比賽展示第一、完成度債優先清償、維護預算保守。平台現實：歐路免費帳號每頻道資源上限小、上傳帶寬有限→新坑日更成本高，週更/長錄製節目優於日更（Bulwark 類時事坑除外，已有專線）。
候選：[{"id": 1484511465, "name": "Cautionary Tales with Tim Harford", "v2": 85.6, "perennial": 12, "learning": 13, "legal": "independent", "ep_wk": 1.1, "min": 38.8, "desc": ""}, {"id": 256580326, "name": "HistoryExtra podcast", "v2": 84.6, "perennial": 13, "learning": 15, "legal": "independent", "ep_wk": 4.3, "min": 40.2, "desc": ""}, {"id": 1564113746, "name": "Gone Medieval", "v2": 80.6, "perennial": 15, "learning": 10, "legal": "indep
```

### N2_deep（請求模型 `gemini-3.6-flash`）

```
你是開坑管線的深評節點。對每個候選論證：學習價值（英語學習者獲得什麼）、雋永論證（5 年後為何還值得聽——必須引用 perennial 分與節目型態）、風險。按價值排序。
既有坑位語義：TFF＝英語學習主坑（起點錨定、劇集長壽命）；HTF＝失敗美學／情感共鳴（名人訪談）；Bulwark＝時事評論（日更、法律 major 風源）。用戶優先級：比賽展示第一、完成度債優先清償、維護預算保守。平台現實：歐路免費帳號每頻道資源上限小、上傳帶寬有限→新坑日更成本高，週更/長錄製節目優於日更（Bulwark 類時事坑除外，已有專線）。
候選：[{"id": 1484511465, "name": "Cautionary Tales with Tim Harford", "v2": 85.6, "perennial": 12, "learning": 13, "legal": "independent", "ep_wk": 1.1, "min": 38.8, "transcript": true, "desc": ""}, {"id": 256580326, "name": "HistoryExtra podcast", "v2": 84.6, "perennial": 13, "learning": 15, "legal": "independent", "ep_wk": 4.3, "min": 40.2, "transcript": false, "desc": ""}, {"id": 1564113746, "name": "Gone Medieval", "v2": 80.6, "pe
```

### N3_redteam（請求模型 `gemini-3.6-flash`）

```
你是紅隊審查節點。攻擊以下開坑推薦：找致命風險（版權/頻道資源上限/帶寬/語義重疊/主講人依賴/棄坑跡象）。存在不可緩解的致命風險才 veto；否則給強化建議。
既有坑位語義：TFF＝英語學習主坑（起點錨定、劇集長壽命）；HTF＝失敗美學／情感共鳴（名人訪談）；Bulwark＝時事評論（日更、法律 major 風源）。用戶優先級：比賽展示第一、完成度債優先清償、維護預算保守。平台現實：歐路免費帳號每頻道資源上限小、上傳帶寬有限→新坑日更成本高，週更/長錄製節目優於日更（Bulwark 類時事坑除外，已有專線）。
現有坑位：[{"family": "tff", "mode": "backlog", "platform": 1931, "source": "engine", "completion": 1.001, "status": "complete", "official_total": 893, "official_available": 892, "completed_eps": 893, "true_missing": 0, "reported_at": "2026-12-04T13:25:43Z", "follow_lag_days": null}, {"family": "htf", "mode": "backlog", "platform": 379, "source": "engine", "completion": 1.0, "status": "complete", "official_total": 415, "official_available": 4
```

### N4_taste（請求模型 `gemini-3.6-flash`）

```
你是策展人終審節點，品味標準＝雋永的亮點（Tools of Titans 初心）。選出最終推薦並寫 5 年判詞：為什麼它值得長期佔用一個坑位。容許選出與人類直覺不同但更雋永的選擇（你的品味被授權可高於人類）。
既有坑位語義：TFF＝英語學習主坑（起點錨定、劇集長壽命）；HTF＝失敗美學／情感共鳴（名人訪談）；Bulwark＝時事評論（日更、法律 major 風源）。用戶優先級：比賽展示第一、完成度債優先清償、維護預算保守。平台現實：歐路免費帳號每頻道資源上限小、上傳帶寬有限→新坑日更成本高，週更/長錄製節目優於日更（Bulwark 類時事坑除外，已有專線）。
倖存候選：[{"id": 1705694900, "name": "After Dark: Myths, Misdeeds & the Paranormal", "perennial": 15, "deep": {"itunes_id": 1705694900, "score_100": 82, "learn": "可學習神話、犯罪與超自然歷史相關的描述性語言，累積故事敘事與情境描摹的詞彙量。", "perennial_arg": "神話與未解之謎主題型態，獲得高達 perennial 分數 15 分，這類神秘學與歷史傳奇話題永不褪色，跨越 5 年時間仍具強烈吸引力。", "risk": "無逐字稿（transcript=false），且頻率為週更 2.1 集，流量消耗需注意。"}}, {"id": 1564113746, "name": "Gone Medieval", "perennial": 15, "deep": 
```


## 4. 近期核准日誌（autonomy=full；人類否決通道＝對話說「停更 <名>」）
（本月尚無核准）
