# Gate 決策過程 2026-12-13 19:10:40

**裁定：✅ OPEN** ｜ 連綠 streak 13/7 ｜ 活躍節目 3/12 ｜ 積欠坑位 0/0 ｜ 月預算 0/2 ｜ 未消費工單 無

## 1. 坑位債務判定（補完前提）
- **tff**: ✅ steady — engine completion 1.0 （缺 0｜lag 0.0d）｜streak 13/7
- **htf**: ✅ steady — engine completion 1.0 （缺 0｜lag 0.0d）｜streak 13/7
- **bulwark**: ✅ steady — paused——不計入補完條件
- **ob**: ✅ steady — engine completion 1.0 （缺 0｜lag 0.0d）｜streak 13/7

## 2. 合格候選 Top8（absent / incomplete_or_stale、過 Q1 紅線）

| 節目 | 總分 | 雋永 | 多樣性 | 覆蓋狀態 | 預估回填 | 時長中位 |
|---|---|---|---|---|---|---|
| The Rest Is History | 102 | 15 | 10.0 | incomplete_or_stale | 2.5d | 67.8min |
| The Ancients | 100.6 | 15 | 6.9 | incomplete_or_stale | 1.1d | 57.1min |
| Mamamia Out Loud | 100 | 10 | 3.0 | incomplete_or_stale | 2.7d | 43.9min |
| Dan Snow's History Hit | 99.7 | 13 | 10.0 | incomplete_or_stale | 2.6d | 44.3min |
| Short History Of... | 99.7 | 15 | 10.0 | incomplete_or_stale | 0.5d | 55.3min |
| Sleepy History | 99.6 | 15 | 7.8 | absent | 0.3d | 51min |
| Cautionary Tales with Tim Harford | 98.8 | 13 | 6.9 | absent | 0.4d | 38.8min |
| Ideas | 98.6 | 13 | 5.2 | absent | 0.4d | 54.1min |

## 3. 決策
- 基座：`gemini-4-hydrogen` ｜ recommend：**1537788786** ｜ valid：True ｜ confidence：high ｜ autonomy：**full**
- 動態配帳：**fleet6591** （min_managed_load: shows=0/6, backfills=0, wk_eps=0.0, buckets=0/45, vip=False）
- 上艦命名：short_name=`The Rest Is History` ｜ slug=`rest_is_history`
- ⚠ **DEMO 運行**：獨立計入 `demo_llm_calls`，零消耗生產配額，無開坑副作用
- 理由：[網絡] The Rest Is History：由兩位知名歷史學家主持，兼具學術深度與敘事張力，從水門案、越戰到羅馬帝國與文化史進行長篇拆解，知識密度極高（15/15）並帶有優質英式口音。｜五判詞：純歷史專題具備極強長青價值，重大文明興衰與歷史事件的深度拆解跨越時間考驗，五年後依然具備極高重溫與學習價值；749 集體量僅需約 2.5 天即可完成回填，長期維護性價比極高。
- 風險：屬大廠Goalhanger旗下，需留意會員專享集數截斷或前導廣告插播風險；目標平台覆蓋率僅28%，749集預估需2.5天回填工時，且偶有英式黑色幽默引發部分聽眾不適的評價。｜紅隊：1. 於抓取前探針檢測 Megaphone MP3 直連與 HTTP 重導向穩定性，確認無防盜鏈阻斷；2. 設定時長與標題過濾規則（如剔除 <10 分鐘預告片或 RIHC Club 試聽宣傳集），避免低價值碎片污染佇列；3. 完備度基準強制鎖定公開 RSS 可下載集數（749 集），切勿以含付費集數的 Apple 總量作為分母，免得永遠無法結單；4. 啟動回填前先與目標平台既有 209 集執行 GUID／標題指紋比對
- 簡介：《The Rest Is History》由英國歷史學家 Tom Holland 與 Dominic Sandbrook 聯袂主持，是英語世界極具口碑的歷史敘事節目。兩人以紮實考據揉合敏銳幽默的英式對話，從羅馬帝國興衰、法國大革命到水門案秘辛，生動重現文明關鍵轉折。無論想打磨道地英式聽力，或以歷史縱深理解當代世界，皆具極高知識密度與重溫價值。
- 證據引用：N1=保留高製作水準且具長青人文與敘事深度的歷史、行為決策與思想專題，同時兼顧對談與紀實等多元形式及快速回填效益，排除偏重時事閒聊的Mamamia Out Loud、助眠取向的Sleepy History以及同質性較高的歷史訪談節目。｜N2 score=94｜perennial=15｜div=10.0
- **N1 初篩**：保留高製作水準且具長青人文與敘事深度的歷史、行為決策與思想專題，同時兼顧對談與紀實等多元形式及快速回填效益，排除偏重時事閒聊的Mamamia Out Loud、助眠取向的Sleepy History以及同質性較高的歷史訪談節目。
- **N2 深評**：綜合考量艦隊題材互補性與平台缺口，建議優先開坑The Rest Is History補足純歷史與敘事紀錄片空白，並搭配目標平台尚無覆蓋、自帶逐字稿且僅需0.4天回填的Cautionary Tales；Short History Of...可作為純歷史備選避免同質連開，CBC Ideas則因每週5.1集高更頻率與題材重疊度較高而列於末位。
- **N3 強制紅隊**：[{"pick": 1537788786, "name": "The Rest Is History", "veto": false, "fatal_risks": "無不可緩解之致命風險；惟需注意三項潛在隱患：(1) rss_vs_apple_ratio 為 0.725，主因為 Goalhanger 付費會員俱樂部（RIHC）專屬集數計入 Apple 總量，非主線截斷（RSS 含 749 集且最新為第 730 集），但公開 RSS 可能夾雜會員預告短音檔；(2) Megaphone 託管具動態插播廣告（DAI）與多跳轉址，且無內建 transcript_tag（transcript_tag=false），長集數（中位數 67.8 分）伴隨大量歷史專有名詞與英式口音對轉錄品質構成壓力；(3) 目標平台已存在 209 集（覆蓋率 28%），若未去重易造成重複抓", "hardening": 
- **N4 審美**：以高製作水準的英式雙人歷史敘事填補既有訪談型艦隊的純歷史拼圖，兼具學術密度、故事張力與滿分題材互補性。

## 4. 歷史事後否決記憶
- （尚無否決紀錄）
