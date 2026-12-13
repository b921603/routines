# Gate 決策過程 2026-12-13 16:36:45

**裁定：⌛ HOLD** ｜ 連綠 streak 0/7 ｜ 活躍節目 3/12 ｜ 積欠坑位 0/0 ｜ 月預算 0/2 ｜ 未消費工單 無

## 1. 坑位債務判定（補完前提）
- **tff**: ⌛ 未穩 — engine completion 1.0 （缺 0｜lag 0.0d）｜streak 0/7
- **htf**: ⌛ 未穩 — engine completion 1.0 （缺 0｜lag 0.0d）｜streak 0/7
- **bulwark**: ✅ steady — paused——不計入補完條件
- **ob**: ⌛ 未穩 — engine completion 1.0 （缺 0｜lag 0.0d）｜streak 0/7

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
- 基座：`gemini-4-hydrogen` ｜ recommend：**1537788786** ｜ valid：True ｜ confidence：high ｜ autonomy：**propose**
- 動態配帳：**fleet6591** （min_managed_load: shows=0/6, backfills=0, wk_eps=0.0, buckets=0/45, vip=False）
- 上艦命名：short_name=`The Rest Is History` ｜ slug=`the_rest_is_history`
- ⚠ **DEMO 運行**：獨立計入 `demo_llm_calls`，零消耗生產配額，無開坑副作用
- 理由：[網絡] The Rest Is History：兩位英國歷史學家 Dominic Sandbrook 與 Tom Holland 主講，平均 67.8 分鐘深度多集專題剖析重大歷史事件與制度成因（如水門案、越戰、羅馬帝國），兼具史學嚴謹度與敘事張力，learning 達滿分 15。｜五判詞：專注文明轉折、戰爭史與制度演變等長青題材，完全不受即時新聞週期影響，749 集深度史學專題僅需約 2.5 天即可完成回填，五年後仍具極高的重聽率與知識參考價值。
- 風險：Goalhanger 屬大型播客網路（legal: major），需紅隊驗證 RSS 是否混入會員付費專屬（The Rest Is History Club）預告或截斷音檔及動態插播廣告；個別評論反映部分敏感歷史議題偶有輕佻玩笑；目標平台僅 28% 覆蓋率，需約 2.5 天回填工時。｜紅隊：1. 啟動回填前抽樣實測 Megaphone enclosure MP3 直鏈無跳轉付費牆，並設定時長過濾（排除小於 5 分鐘的 Goalhanger Club 試聽預告片），避免浪費分段配額。2. 抓取器以 RSS item GUID 作為唯一去重主鍵，不依賴 DAI 浮動的檔案大小做校驗，並對 Mega
- 簡介：由英國知名歷史學家 Tom Holland 與 Dominic Sandbrook 共同主持，以深厚的史學素養與英式幽默，帶領聽眾重返古羅馬、越戰與水門案等關鍵歷史現場。節目專注於多集深度專題，拆解文明興衰、制度演變與人性抉擇。道地的英倫口音與高水準敘事張力，既能精進英語聽力，更是打造跨時代知識座標的必聽經典。
- 證據引用：N1=優先挑選具備5年以上長青價值與高製作水準的歷史敘事、人文思想與跨學科專題，排除時事閒聊耗品(Mamamia Out Loud)、助眠取向(Sleepy History)與高度同質化的重複歷史坑(The Ancients)，兼顧大廠潛在截斷風險的獨立備選與艦隊題材互補。｜N2 score=93｜perennial=15｜div=10.0
- **N1 初篩**：優先挑選具備5年以上長青價值與高製作水準的歷史敘事、人文思想與跨學科專題，排除時事閒聊耗品(Mamamia Out Loud)、助眠取向(Sleepy History)與高度同質化的重複歷史坑(The Ancients)，兼顧大廠潛在截斷風險的獨立備選與艦隊題材互補。
- **N2 深評**：本次依艦隊互補性、目標平台缺口（absent 優先權重）、學習深度與紅隊風險綜合排序：首推 1537788786 填補歷史長篇深度敘事空白；次推 1484511465 以全平台空白且僅 0.4 天工時引入跨界系統失誤敘事（與 TFF/HTF 形成方法論互補而不重疊）；1579040306 可作為次選紀錄片型歷史備案，應避免與榜首同批連開；151485663 雖為平台空白且學習價值極高，但因與 On
- **N3 強制紅隊**：[{"pick": 1537788786, "name": "The Rest Is History", "veto": false, "fatal_risks": "無不可緩解的致命風險。潛在風險點包括：(1) rss_vs_apple_ratio 為 0.725，代表約 27.5% 內容未出現在公開 RSS（主因 Goalhanger Club 付費會員加值集數或 Apple 雙軌統計，非主線截斷，抽樣確認公開 feed 仍完整涵蓋至 2023 年第 363 期與最新 730 期）；(2) Megaphone 託管使用動態廣告插入（DAI），音訊位元組不具冪等性且高併發可能觸發限流；(3) transcript_tag 為 false 須全量轉錄，且單集中位數 67.8 分鐘；(4) 既有艦隊 TFF、HTF、OB 雖已補完但處於 steady=fals", "hardening": 
- **N4 審美**：以雙人英倫史學對談填補艦隊純歷史敘事空白，在訪談與哲學主幹之外建立高製作水準的人文縱深與口音多樣性。

## 4. 歷史事後否決記憶
- （尚無否決紀錄）
