# Trading_Agent

AI CUP 2026 玉山人工智慧公開挑戰賽「Agent 基金經理人」參賽系統（隊伍代號 `TEAM_11624`）。

每個交易日由 AI Agent 讀取官方價量、特徵、籌碼、市場層、新聞與目前持股，產出一份 **D-Plan**（官方 schema v4.3 的決策報告與交易書）：資料來源 → 事實 → 市場判斷 → 推論 → 決策 → 委託。選股、權重、股數、現金與規則檢查都由程式依 `params/` 的規則計算；LLM 只負責新聞分析與 D-Plan 的文字敘述（可刪除個股，不能新增）。

投資主題：**台灣 AI 供應鏈子產業動能輪動**。可投資範圍為策略組產業分類的 103 檔（14 個子產業）；每週選出 6 個主力子產業，每個子產業 4 檔（依 AIMomentumScore 排名給 4.50／4.05／3.45／3.00% 的固定權重，名額由 A → B → C 三層遞補）＋全池最佳 2 檔（各 +5%），目標 26 檔、20–30 檔（選股設計 v2.3）。

> **目前狀態（2026-10-31）：初賽進行中（10/27–11/27）。** 開賽版 `v3.2`（新持股結構、LLM 一次呼叫版 `llm.mode: single`、新聞 `shadow`）於 10/26 晚交出第一份 D-Plan；10/27 起為 `v3.2.1`、10/28 起為 `v3.2.2`（MA20 出場只適用 A、B 層、主力子產業至少 1 檔自己的股票、新買進依分數給足權重）、11/2 起為 `v3.2.3`（見 `CHANGELOG.md`）。**開賽後的每次修正記在 `CHANGELOG.md`。**每天 22:00、08:05 自動執行，22:30 人工上傳。ETF 投資策略說明文件已於 10/24 繳交（PDF）。

---

## 目錄

1. [開發進度與版本](#1-開發進度與版本)
2. [比賽重點](#2-比賽重點)
3. [系統架構](#3-系統架構)
4. [檔案地圖](#4-檔案地圖)
5. [環境安裝（Windows）](#5-環境安裝windows)
6. [使用方式](#6-使用方式)
7. [設定](#7-設定)
8. [測試](#8-測試)
9. [常見問題](#9-常見問題)
10. [開發流程（Git）與版本標籤](#10-開發流程git與版本標籤)
11. [上線前必須替換的暫時設定](#11-上線前必須替換的暫時設定)
12. [待官方確認](#12-待官方確認)

分工與協作規則見 Claude Project 的 `協作約定.md`；模組之間的資料格式見本 repo 的 [`contracts.md`](contracts.md)；策略規則的來源見 `選股策略整合規劃.md` 與選股策略待確認問卷。

---

## 1. 開發進度與版本

### 工作進度

| 工作 | 負責 | 模組 | 狀態 |
| --- | --- | --- | --- |
| C1 介面約定 | A + B | `contracts.md`、`tests/fixtures/` | ✅ 10/13（目前 contracts v1.7） |
| B1 交易日曆 | B | `trade_calendar.py`、`trade_holidays.csv` | ✅ 10/13 |
| B2 官方價量收集（上市自動回補 5 日） | B | `data_official.py`、`collect_daily.py` | ✅ 10/13（10/18 上市改 MI_INDEX） |
| B3 股數換算與數字檢查 | B | `derive_orders.py` | ✅ 10/13 |
| A2 D-Plan 組裝與結構檢查 | A | `dplan_builder.py`、`dplan_check.py` | ✅ 10/13 |
| **M1 驗證器** | A + B | `tests/test_m1.py` | ✅ 10/13 |
| B4 帳務（DataPack 為準、自算核對） | B | `ledger.py` | ✅ 10/14 |
| A3 保底 Agent | A | `fallback_agent.py` | ✅ 10/16 |
| B5 特徵表（35 欄） | B | `features.py` | ✅ 10/16（31 欄 10/20、35 欄 10/21） |
| A4 每日一鍵流程 | A | `run_all.py` | ✅ 10/18；10/21 帳務斷鏈自動補結算、時段保護 |
| B9 籌碼、B11 市場層 | B | `chips.py`、`market.py` | ✅ 10/18（上櫃籌碼依日期回補 10/20） |
| A5 事實層（observations、sources） | A | `observations.py` | ✅ 10/19 |
| B6 Active Share | B | `active_share.py` | ✅ 10/19 |
| B8 排程、通知、備份 | B | `scripts/`、`notify.py`、`backup.py` | ✅ 10/19 |
| **M2 端到端** | A + B | `tests/test_run_all.py` | ✅ 10/19（真實資料試運行第 1 天） |
| B7 新聞與 MOPS 收集 | B | `news_collect.py` | ✅ 10/20 |
| A3' 保底版改從 103 檔挑、第一天現金 6%、Active Share 預檢 | A | `fallback_agent.py`、`industry_map.csv` | ✅ 10/21 |
| A8 評分（技術、籌碼、風險、基本資格、產業動能、AIMomentumScore） | A | `scoring.py`、`params/` | ✅ 10/21 |
| A9 配置（子產業、個股、現金、上限與溢出、整張、Active Share、不足時補足） | A | `allocation.py` | ✅ 10/21 |
| A10 出場與每週調整（停損、移動停損、預警、MOPS、超限減碼、子產業降碼、換股、超過 30 檔刪減、除權息） | A | `exits.py` | ✅ 10/21 |
| A8' 三層分層（A：買進門檻＋大盤濾網＋籌碼 4 條件；B：放寬；C：全池）、N5 技術權重、移除超跌反彈 | A | `scoring.py`、`params/` | ✅ 10/23（`a/structure-v22`） |
| A9' 新持股結構（排名權重、全池最佳 2 檔、三層遞補、剩餘預算給前 5 名、現金公式與波動緩衝、每週權重調整 0.5 個百分點） | A | `allocation.py`、`scoring_engine.py` | ✅ 10/23（`a/structure-v22`） |
| A10' 新出場（固定 8% 停損下限、籌碼 < −20、連續 2 日跌破 MA20、持有 20 日到期、7–10 名降碼、全池最佳每週重選） | A | `exits.py` | ✅ 10/23（`a/structure-v22`） |
| 評分引擎決策來源（A8＋A10＋A9 → D-Plan） | A | `scoring_engine.py` | ✅ 10/21（**M3a** 10/22） |
| B14 本隊門檻檢查 | B | `strategy_check.py` | ✅ 10/21（PR #17） |
| B12 除權息事件 | B | `corp_actions.py` | ✅ 10/21（PR #17） |
| B16 歷史日期重播 | B | `scripts/replay.py` | ✅ 10/21（PR #17；M3a 10/22） |
| B13 新聞量化（103 檔） | B | `news_scoring.py`、`prompts/news.md` | ✅ 10/21（PR #17；待 LLM 額度實跑） |
| A5' 事實層加市場、子產業與新聞事實 | A | `observations.py`、`scoring_engine.py` | ✅ 10/21（PR #18） |
| B15 ETF 投資策略說明文件 | B | `etf_doc.py`、`prompts/etf_doc.md` | ✅ 10/21（PR #17；待 LLM 額度產出，10/24 繳交） |
| A6 LLM 敘述與否決（一次呼叫版） | A | `agent_llm.py`、`llm.py`、`prompts/dplan_narrative.md` | ✅ 10/21；10/25 付費金鑰實測後改 `single`（PR #25）；工具版（影子模式）未做 |
| A13' 策略組 U1、W4 回覆、10/23 颱風休市 | A | `params/`、`trade_holidays.csv` | ✅ 10/23（PR #23） |
| B 的 DataPack 官方檔名、落後時退回自算、`--add-holiday` 臨時休市補登 | B | `ledger.py`、`trade_calendar.py` | ✅ 10/24（PR #24） |
| v3.2.1 買進籌碼下限 −20、`counter_evidence` 由程式填入、遞補名額說明 | A | `scoring.py`、`allocation.py`、`scoring_engine.py` | ✅ 10/27 |
| B13 新聞分數檔名改為 T-1（休市日不讀到舊分數） | B | `news_scoring.py` | ✅ 10/31（`b/news-key`，與 v3.2.3 一起） |
| v3.2.2 策略組 10/27 回覆、`fill_mode: rank` | A | `exits.py`、`allocation.py`、`scoring_engine.py`、`params/` | ✅ 10/27 |
| v3.2.3 MOPS 誤判、籌碼連續 2 日、冷卻期、C／D 層 AI 出場、停損暫停、③(c)、最小部位、換股續抱、下限 22 檔、`features.py` 快取 | A | `scoring.py`、`exits.py`、`allocation.py`、`scoring_engine.py`、`features.py`、`params/` | ✅ 10/31 |

### 版本

「版本」指 git 標籤（`vX.Y`），對應某一個 `main` 的 commit；比賽中每天實際執行的 commit 另外記在 `logs/run_history.csv` 與 D-Plan 的 `agent_metadata.code_version`。

| 版本 | 日期 | 標籤所在 commit | 內容 |
| --- | --- | --- | --- |
| v0.2 | 2026-10-03 | `7ddb5d7`（標籤 `mvp-v0.2`） | MVP：yfinance 特徵 → Gemini 給權重 → 驗證、修正、備援 → CSV |
| **v1.0** | 2026-10-14 | `126bdee`（PR #5） | 正式規則：介面約定、交易日曆、官方價量、股數換算、D-Plan 驗證器（M1）、DataPack 帳務（PR #1–#5） |
| **v2.0** | 2026-10-19 | `e27ec52`（PR #10） | 每日一鍵流程：保底 Agent、特徵、run_all、籌碼、市場層、事實層、Active Share、排程（M2；PR #6–#11） |
| v2.1 | 2026-10-21 | `8fa224e`（PR #12） | 新聞與 MOPS 收集、特徵 31 欄、上櫃籌碼依日期回補 |
| **v3.0** | 2026-10-22 | `8969a6d`（PR #19） | 評分引擎版（策略 v3、選股設計 v2.1 的結構）：A3'、A8、A9、A10、A5'、A6、B12–B16（M3a） |
| v3.1 | — | （未打） | 原訂 M3b；新持股結構與 LLM 直接併入 `v3.2` |
| **v3.2** | 2026-10-25 | `66dd496`（PR #23–#25） | **開賽版**：新持股結構（選股設計 v2.3）、U1／W4、10/23 颱風休市、DataPack 官方檔名、`llm.mode: single`、新聞 `shadow` |
| v3.2.1 | 2026-10-27 | `5b5d007` | 買進籌碼下限 −20（與出場門檻一致）、`counter_evidence` 由程式填入、遞補名額說明 |
| v3.2.2 | 2026-10-27 晚 | `781e1f2` | 策略組 10/27 回覆（MA20 出場只適用 A、B 層、主力子產業至少 1 檔自己的股票）；買進籌碼下限 −10、`fill_mode: rank`（A 暫定）；細節見 `CHANGELOG.md` |
| v3.2.3 | 2026-10-31 | 合併 `a/v3.2.3` 的 commit | MOPS 只看實際填寫內容、籌碼連續 2 日出場、冷卻期 3 日、C／D 層 AI 連續 2 日 < 50 出場、停損暫停（多數持股虧損時）、超限連續 3 日才減回、新買進最小部位 2%、每週換股續抱較高分持股、本隊下限 22 檔、`features.py` 快取補缺、`b/news-key`；細節見 `CHANGELOG.md` |

- 版號規則：大版本 = 系統的主要階段（v1 正式規則、v2 每日流程、v3 評分引擎與策略 v3）；開賽後修 bug 或改參數用 v3.2.1、v3.2.2…，策略改版（例如新聞由影子模式轉為正式計分）用 v3.3。
- 文件有自己的修訂號（例如計畫 v3.1、協作約定 v1.3.1、contracts v1.7、選股設計 v2.1），一律寫出文件名稱，不和程式版本混用。計畫 v3.x 與程式 v3.x 都對應策略 v3。

---

## 2. 比賽重點

| 項目 | 內容 |
| --- | --- |
| ETF 說明文件 | 2026-10-21 ～ 10-26 繳交（須由 Agent 產製） |
| 線上初賽 | 2026-10-27 ～ 11-27，24 個交易日；第一份 D-Plan 收件 10/26 19:30 ～ 10/27 08:55（10/26 光復節補假休市） |
| 收件時間 | 交易日前一個日曆日 19:30 ～ 當日 08:55；每日最多 25 次，同檔名重繳 |
| 本金 | 虛擬新台幣 10 億元 |
| 標的池 | 官方 150 檔（上市 100、上櫃 50）；本隊只投資其中 AI 供應鏈 103 檔 |
| 持股（官方） | 每日 20–30 檔；2330 ≤ 25%、其他 ≤ 10%；現金 0–25%（不含 25%）；只能整股 |
| 持股（本隊門檻） | 目標 26 檔、20–30 檔；個股（含 2330）≤ 10%；子產業 ≤ 25%；目標現金 3%–10%（第一天 6%），試算現金 3%–20%；Active Share 內部 ≥ 20% |
| 成交與費用 | 以 T 日成交均價成交；手續費 0.1425%（買賣），證交稅 0.3%（賣出） |
| Active Share | 前 15 大持股對各主動型 ETF 前 15 大，不得低於 15%；連續 2 個交易日低於可取消資格 |
| 違規 | 警告累積 3 次取消資格；超賣、孤兒決策等整份拒收；24 天中至少 22 天成功繳交 |
| 關鍵規則 | 投資決策須由 AI Agent 自主產生，人不得決定或介入交易內容 |

完整規則以官方文件為準。

---

## 3. 系統架構

### 每日流程（兩段式）

產出交易日 T 的 D-Plan（T-1 = 前一個交易日）：

| 時間（台北） | 執行 | 內容 |
| --- | --- | --- |
| T-1 19:00 之後 | 輪值人 | 下載 DataPack，直接放進 `state/`（官方檔名 `DataPack_<編號>_<trade_date>.json` 即可；只輸入資料，不決定交易） |
| T-1 22:00 | `scripts/daily_evening.bat` → `scripts/daily.py evening` | 依序：收集（官方價量、籌碼、市場層、除權息、新聞與 MOPS、新聞評分；上限約 20 分鐘）→ 晚上版 `run_all`（下面的步驟 ①–⑧）→ 備份 → 通知；前一步失敗也照跑 run_all |
| T-1 22:30 | 輪值人 | 核對通知（錯誤 0、`code_version`）後上傳 `output/D-Plan_TEAM_11624_<T>.json` |
| T 日 08:05 | `scripts/daily_morning.bat` → `scripts/daily.py morning` | 再收集一次 → 清晨版：晚上沒交成功就補跑；有交過則用官方收盤價重算股數，不同就同檔名重產（**不重新評分、不改決策**）；通知說股數改變才要重傳，08:55 截止 |
| 週日 20:00 | `scripts/update_etf_holdings.bat` | 更新主動型 ETF 前 15 大持股（Active Share 用） |

`run_all` 的步驟：

```
① trade_calendar   T、T-1；T-1 是否為該週最後一個交易日（每週調整日）
② collect_daily    T-1 官方價量（排程已收就直接讀）                      （B）
③ ledger           DataPack → state/portfolio_{T-1}.json；斷鏈時自動補結算 （B）
④ features         T-1 特徵表；讀籌碼、市場層、新聞                       （B）
⑤ 決策來源         依 config.DECISION_SOURCES 依序嘗試：
     llm       LLM 敘述與否決（A6）：以 scoring 為底稿，只改寫文字、可否決 ≤ 3 檔新買進
     scoring   評分引擎（保底 1）：
               scoring 評分 → exits 停損與每週調整 → allocation 配置 → observations 事實
     fallback  保底 2：第一天從 103 檔等權重、現金 6%；之後全數續抱並做合規修正
⑥ derive_orders    官方公式換算委託股數                                   （B 的函式）
⑦ dplan_builder    重新編號、填 agent_metadata
   strategy_check  本隊門檻（scoring、llm 才套用）                         （B14）
   dplan_check     schema ＋ 結構 ＋ 數字檢查（含 Active Share）             （A + B）
      └─ 不通過：llm 附錯誤訊息退回重寫（最多 2 次），仍不通過換下一個決策來源
⑧ save_dplan       output/D-Plan_TEAM_11624_{T}.json、logs/submissions.csv、logs/run_history.csv
```

### 設計原則

- **單一出口**：不論決策來自 LLM、評分引擎或保底版，都經過同一條 `derive_orders` → `build_dplan` → 檢查，合規只在一個地方保證。
- **規則即資料**：權重、門檻、級距、現金公式都在 `params/`，程式不寫死；改參數走 PR，合併後的 commit 就是新的 `code_version`。
- **LLM 只做判斷與敘述**：新聞分析（B13）與 D-Plan 文字（A6）；選股、權重、股數、posture、現金區間、`funding_for` 都由程式計算。
- **事實由程式產生**：observations 的數字直接來自資料，LLM 只引用 O 編號；N/A 不寫入。
- **檢查不通過一定有退路**：退回重寫 → 評分引擎（程式敘述）→ 保底版，確保天天交出合規的 D-Plan。
- **LLM 供應商隔離在 `llm.py`**，prompt 一律放 `prompts/`（複賽審查要繳交）。

### D-Plan 檢查分工

| 檢查 | 模組 |
| --- | --- |
| 官方 schema | `dplan_check.check_schema` |
| ID 連號、引用存在（孤兒決策）、持股覆蓋、檔名 | `dplan_check.check_structure` |
| 股數與官方公式一致、action 與持股相符、不超賣、檔數、權重上限、現金、posture、`funding_for`、Active Share | `derive_orders.check_numbers` |
| 本隊門檻：個股、子產業、現金 3%–20%、Active Share 20% | `strategy_check.check`（B14） |
| 全部一起跑 | `dplan_check.check_dplan`（`run_all.decide` 先呼叫 `strategy_check`） |

---

## 4. 檔案地圖

★ = 尚未建立（開發中）。負責人欄的 A／B 見協作約定。

**設定與規則**

| 檔案 | 負責 | 內容 |
| --- | --- | --- |
| `config.py` | A（[B] 區由 B） | 規則常數：[共用]／[A]／[B] 三區 |
| `params/strategy.yaml` | A（策略組可改） | 權重、門檻、檔數、現金、出場、新聞模式、regime、功能開關 |
| `params/technical_rules.yaml` | A | 技術面 8 因子級距、ADX 係數、量價品質、過熱扣分 |
| `params/risk_rules.yaml` | A | 風險表（個股 3 項、市場 3 項） |
| `params/chips_rules.csv` | A | 籌碼 7 因子級距與權重 |
| `universe.csv` | A | 官方標的池 150 檔 |
| `industry_map.csv` | A | AI 供應鏈 103 檔與 14 個子產業 |
| `etf_list.csv` | B | 官方主動型 ETF 列表（Active Share 比較對象） |
| `trade_holidays.csv` | B | 休市日 |
| `contracts.md` | A + B | 介面約定 |
| `prompts/` | A、B | Agent 使用的 prompt（`news.md` B13、`etf_doc.md` B15、敘述 A6） |

**L1 資料收集（B）**

| 檔案 | 內容 |
| --- | --- |
| `trade_calendar.py` | 交易日、T 與 T-1、收件時間窗 |
| `data_official.py`、`collect_daily.py` | TWSE／TPEx 官方價量抓取、整理、每日收集 |
| `chips.py` | 三大法人買賣超、外資持股 |
| `market.py` | TAIEX、NASDAQ、SOX、TAIEX 歷史 |
| `news_collect.py` | 新聞與 MOPS 重大訊息 |
| `corp_actions.py` | 除權息事件（B12） |
| `active_share.py` | 主動型 ETF 持股更新；Active Share 預檢與檢查 |

**L2 特徵與新聞量化（B）**

| 檔案 | 內容 |
| --- | --- |
| `features.py` | yfinance 日線 → 技術指標 35 欄（缺當天 K 棒時用官方價量補） |
| `news_scoring.py` | 新聞 LLM 量化、快取、彙總到 103 檔（B13） |

**L2.5 評分、出場與配置（A）**

| 檔案 | 內容 |
| --- | --- |
| `scoring.py` | 技術、籌碼、風險、超跌反彈、基本資格、產業動能、AIMomentumScore → `state/scores_<d>.json` |
| `exits.py` | 持股紀錄 `state/strategy_<d>.json`、停損、移動停損、預警、MOPS、降碼、換股 |
| `allocation.py` | 入選子產業與個股、目標現金、權重、上限與溢出、整張、Active Share、不足時補足 |
| `strategy_check.py` | 本隊門檻檢查（B14，B 負責） |

**L3 事實與決策來源（A）**

| 檔案 | 內容 |
| --- | --- |
| `observations.py` | 事實層：sources 與 observations |
| `scoring_engine.py` | 決策來源 `scoring`：評分 → 出場 → 配置 → D-Plan 各層 |
| `fallback_agent.py` | 決策來源 `fallback`：第一天從 103 檔等權重、之後續抱並做合規修正 |
| `agent_llm.py` | 決策來源 `llm`：以評分引擎為底稿，LLM 改寫敘述、否決當日新買進（A6） |
| `llm.py` | LLM 呼叫（Gemini）；換供應商只改這裡 |

**L4 換算與檢查、L5 輸出（A、B）**

| 檔案 | 負責 | 內容 |
| --- | --- | --- |
| `derive_orders.py` | B | 股數換算、委託後試算、數字檢查 |
| `ledger.py` | B | 帳務：DataPack → 帳務狀態、自算核對、超限天數 |
| `dplan_builder.py` | A | D-Plan 組裝、重新編號、`agent_metadata`、存檔 |
| `dplan_check.py` | A | schema 與結構檢查、完整檢查 |
| `run_all.py` | A | 每日一鍵執行：決策來源清單、提交紀錄、清晨重算、補結算、時段保護 |

**L6 排程與維運（B）**

| 檔案 | 內容 |
| --- | --- |
| `scripts/collect_daily.bat` | 資料收集（19:10、07:30）：官方價量 → 籌碼 → 市場層 → 除權息 → 新聞 → 新聞評分 |
| `scripts/run_evening.bat`、`scripts/run_morning.bat` | 晚上版（19:40）、清晨版（07:45）run_all → 通知 → 備份 |
| `scripts/update_etf_holdings.bat` | 每週更新主動型 ETF 持股（週日 20:00） |
| `scripts/replay.py` | 歷史日期重播（B16） |
| `notify.py`、`backup.py` | 通知（Discord／Slack webhook）、每日備份 |
| `etf_doc.py` | ETF 投資策略說明文件產生器（B15） |

**舊檔與測試**

| 檔案 | 內容 |
| --- | --- |
| `step1_fetch.py`、`step2_agent.py`、`step3_validate.py` | ⚠ MVP 舊流程，A6 完成後刪除 |
| `test_gemini.py` | Gemini 連線測試 |
| `tests/fixtures/official/` | 官方 schema、正例、反例（原檔，不要修改） |
| `tests/fixtures/contracts/` | 共用範例情境（兩邊的測試都用這組數字） |
| `tests/test_*.py` | 見第 8 節 |

**執行時產生（不進 git，每日備份）**

| 資料夾 | 內容 |
| --- | --- |
| `data/` | 官方價量 `official/`、特徵 `features/`、籌碼 `chips/`、市場層 `market/`、新聞 `news/`、ETF 持股 `etf_holdings/` |
| `state/` | DataPack、帳務 `portfolio_<d>.json`、分數 `scores_<d>.json`、持股紀錄 `strategy_<d>.json` |
| `output/` | D-Plan |
| `logs/` | 執行紀錄、提交紀錄、LLM prompt 與回覆、通知 |

`data/`、`state/`、`logs/`、`output/` 是抽檢與 12/2 程式審查的證據，只存在正式執行的電腦，必須每天備份。官方價量與上櫃價量只能當天收，漏收無法補回。

---

## 5. 環境安裝（Windows）

### 需求

- Python 3.13（兩人使用同一個小版本；`.python-version` 標記為 3.13）
- Git 或 GitHub Desktop
- Gemini API key（[Google AI Studio](https://aistudio.google.com/apikey)）

### 步驟

**1. 取得程式**：GitHub Desktop → File → Clone repository → `Trading_Agent`，路徑不要有中文、空格，也不要放在 OneDrive。

**2. 建立虛擬環境並安裝套件**（PowerShell，在專案資料夾內）

```powershell
py -3.13 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

第一次執行 `Activate.ps1` 出現權限錯誤時，先執行：

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

`requirements.txt` 有更新時（例如合併新的 PR 後）要重新執行 `pip install -r requirements.txt`。

**3. 建立 `.env`**

在 VS Code 中把 `.env.example` 複製一份並改名為 `.env`，填入需要的值（不要用 PowerShell 的 `echo` 建立，會變成 UTF-16 編碼）：

| 名稱 | 必填 | 用途 |
| --- | --- | --- |
| `GEMINI_API_KEY` | 是 | LLM |
| `LLM_MODEL` | 否 | 指定模型；留空用 `llm.py` 的預設值 |
| `NOTIFY_WEBHOOK_URL` | 正式電腦 | 通知送到 Discord／Slack；留空只寫 `logs/notify.log` |
| `BACKUP_DIR` | 正式電腦 | 每日備份位置（建議雲端硬碟同步資料夾）；留空不備份 |

等號兩邊不要空格，不要加引號。**這個檔案絕對不能上傳到 GitHub。**

**4. VS Code 設定**：`Ctrl+Shift+P` → Python: Select Interpreter → 選 `.venv` 內的 Python。

**5. 確認安裝成功**：執行 `pytest`，全部通過即可。

### 每次開新終端機

```powershell
cd <專案路徑>\Trading_Agent
.venv\Scripts\Activate.ps1
```

### 正式電腦

- **開發資料夾與正式資料夾分開**：正式資料夾另外 clone 一份、只停在 `main`，排程只指向正式資料夾；每天 18:30 前 Pull 最新的 `main`，Pull 後若 `requirements.txt` 有變就重新安裝。
- **排程**（工作排程器資料夾 `\TradingAgent\`，全部勾選「喚醒電腦」與「錯過時盡快執行」）：

| 名稱 | 時間 | 執行 |
| --- | --- | --- |
| `collect_1910` | 週一至週五 19:10 | `scripts\collect_daily.bat` |
| `run_evening` | 週一至週五 19:40 | `scripts\run_evening.bat` |
| `collect_0730` | 週一至週五 07:30 | `scripts\collect_daily.bat` |
| `run_morning` | 週一至週五 07:45 | `scripts\run_morning.bat` |
| `etf_weekly` | 週日 20:00 | `scripts\update_etf_holdings.bat` |

- **電源**：插電時睡眠 = 永不（喚醒後約 2 分鐘沒人用就會再睡）；蓋上螢幕時「不執行任何動作」。
- 收集紀錄 `logs/collect_daily.log` 結尾有「end」行表示跑完；`run_all` 紀錄在 `logs/run_all.log`、`logs/run_history.csv`。
- 專案結束後的還原：刪除 `\TradingAgent\` 的 5 個排程；電源設定改回原值（或 `powercfg /restoredefaultschemes`）；12/2 程式審查後才刪正式資料夾與備份。

---

## 6. 使用方式

**所有指令都要在專案資料夾內、啟用 `.venv` 後執行。**

| 指令 | 用途 |
| --- | --- |
| `pytest` | 執行全部測試 |
| `python trade_calendar.py [--now 2026-10-26T20:00]` | 顯示現在（或指定時間）要準備的交易日 T、T-1 與收件時間窗 |
| `python trade_calendar.py --update` | 從 TWSE 更新休市日清單 |
| `python collect_daily.py [--date YYYY-MM-DD]` | 收集最近一個（或指定）交易日的官方價量；上櫃只提供最新一天 |
| `python ledger.py --date 2026-10-27 [--datapack 路徑]` | 結算指定日期的帳務，寫出 `state/portfolio_2026-10-27.json` |
| `python scoring.py [--date YYYY-MM-DD] [--no-save]` | 算 T-1 收盤後的分數，印出摘要並存 `state/scores_<d>.json` |
| `python run_all.py` | **每日一鍵執行**：產出下一個交易日 T 的 D-Plan（預設晚上版；`--phase morning` 為清晨版） |
| `python run_all.py --now 2026-10-26T19:40 --offline --no-submit` | 以指定時間模擬、不連網（只用已存在的資料檔）、不寫提交紀錄 |
| `python active_share.py --update` | 更新主動型 ETF 前 15 大持股 |

`collect_daily.py` 的結束代碼：0 = 150 檔齊全；2 = 有缺資料（已存檔）；1 = 失敗（沒有存檔）。

`run_all.py` 的流程見第 3 節；細節：

- T-1 收盤價逐檔依序取：官方價量 → DataPack 持股收盤價 → yfinance 未還原收盤價。
- 自算帳務斷鏈（少跑一天）時，自動依序補結算最多 `config.SETTLE_CATCHUP_MAX_DAYS`（5）個交易日。
- 開賽第一天沒有 DataPack 時，不接續試運行的持股，以全現金起始。
- DataPack 的結算日早於 T-1（官方還沒結算）時不使用，改用自算帳務並在通知警告，重新下載後重跑即可。
- **颱風等臨時休市**：證交所公告後當天執行 `python trade_calendar.py --add-holiday YYYY-MM-DD --name 颱風停止上班`（寫進 `state/holidays_extra.csv`，兩台電腦都要做），否則當晚 T-1 會判錯、產不出 D-Plan；之後由 B 以 PR 補進 `trade_holidays.csv`。
- 提交步驟尚未自動化（待官方確認提交方式），由輪值人在收件時間內上傳。

| 結束代碼 | 意思（`contracts.md` ⑦） |
| --- | --- |
| 0 | 主要決策來源（LLM 或評分引擎）的 D-Plan 通過檢查並存檔 |
| 2 | 改交保底版 D-Plan |
| 1 | 沒有產出 D-Plan（看 `logs/run_history.csv` 的 notes） |
| 3 | 時段不對、這次不執行：T-1 就是今天且早於 14:30（例：清晨排程錯過 08:55 才補跑）；當天的 D-Plan 由晚上版產出 |

清晨重算：用新的官方收盤價重新換算昨晚 D-Plan 的股數，相同就保留原檔；不同就同檔名重新產出，**需要重新上傳**。

### 主要輸出

| 檔案 | 內容 |
| --- | --- |
| `data/official/YYYY-MM-DD.csv`、`.sources.json` | 官方價量與來源資訊（`contracts.md` ②）；原始回應在 `raw/` |
| `data/features/`、`data/chips/`、`data/market/`、`data/news/` | 特徵、籌碼、市場層、新聞（`contracts.md` ②） |
| `state/DataPack_<編號>_YYYY-MM-DD.json` 或 `state/datapack_YYYY-MM-DD.json` | 官方 DataPack（輪值人 19:00 後下載；檔名日期 = DataPack 的 trade_date；官方檔名直接放即可，有多個時取 `generated_at` 最新） |
| `state/portfolio_YYYY-MM-DD.json` | 結算後的帳務狀態（`contracts.md` ③；檔名日期 = 結算日） |
| `state/scores_YYYY-MM-DD.json` | 103 檔分數、子產業排名與入選（檔名日期 = T-1） |
| `state/strategy_YYYY-MM-DD.json` | 持股紀錄：進場日、買進價、持股類別、最高收盤、停損價、本週主力子產業、降碼週數 |
| `output/D-Plan_TEAM_11624_YYYY-MM-DD.json` | D-Plan（同日重跑覆蓋同檔名） |
| `logs/submissions.csv` | 提交紀錄（`contracts.md` ⑤）：每次產出一列，含 sha256 與決策來源 |
| `logs/run_history.csv` | 每次 `run_all` 的步驟結果、價格來源、決策來源嘗試紀錄、結束代碼與 `code_version` |

用程式讀取含股票代號的 CSV 時，一律加上 `dtype={"code": str}` 與 `encoding="utf-8-sig"`。

---

## 7. 設定

### 規則常數（`config.py`）

分成三個區塊：

- **[共用]** 官方規則（檔數、個股上限、現金、本金、手續費、證交稅、`TEAM_ID`）與介面檔案路徑，由 A 維護
- **[A]** Agent 決策與 D-Plan 輸出用的常數（決策來源順序 `DECISION_SOURCES`、保底版現金、補結算天數、時段保護等）
- **[B]** 資料、特徵、股數換算與帳務用的常數

各自只在自己的區塊新增常數；改動既有數值要先通知對方。個股上限請用 `weight_cap(code)` 取得，不要寫死。

### 策略規則（`params/`）

| 檔案 | 改這裡會改變 |
| --- | --- |
| `strategy.yaml` | 產業動能與 AIMomentumScore 權重、基本資格與買進門檻、每子產業檔數、個股與子產業上限、現金公式、停損倍數、新聞模式（`off`／影子／計分）、regime、功能開關 |
| `technical_rules.yaml` | 技術分的級距、ADX 係數、量價品質規則、過熱扣分 |
| `risk_rules.yaml` | 風險分（個股與市場） |
| `chips_rules.csv` | 籌碼分的級距與權重 |

- 規則來源：策略組文件 N1–N5，細節以選股策略待確認問卷的回答為準；尚未回覆的項目用工程暫定值，檔案內註明「暫定 T?」。
- 修改一律走 PR；合併後的 commit 就是新的 `code_version`。開賽後的參數修改屬改版（v3.2.x），避開 18:30–09:00。

### 標的池（`universe.csv`）

官方 150 檔，欄位 `code,name,market,list_order`，與官方清單相同，不要自行增刪。

### AI 供應鏈 103 檔（`industry_map.csv`）

策略組的產業分類轉檔，欄位 `code,name,market,parent_industry,sub_industry`（上市 58、上櫃 45，14 個子產業），全部在官方 150 檔內。評分引擎以子產業為單位計算；保底版第一天與補買也只從這 103 檔挑（不足時才用其他標的池股票）。檔案是 UTF-8，用 Excel 直接開會顯示亂碼，請用「資料 → 從文字/CSV」匯入，且**不要用 Excel 存檔**。

### LLM 敘述與否決（`params/strategy.yaml` 的 `llm`，A6）

| 設定 | 意思 |
| --- | --- |
| `mode` | **`single`（一次呼叫，開賽版）**／`off`（不用 LLM，直接交評分引擎版；緊急停用用這個）／`tools`（工具版，尚未實作，暫同 single） |
| `shadow` | 影子模式 `off`／`tools`（工具版完成後才有作用） |
| `veto_max` | 每天最多否決幾檔當日新買進（預設 3；只刪不加，名額依配置規則遞補） |
| `rewrite` | LLM 改寫的範圍：`market_view`（市場判斷）、`industry`（子產業推論）、`trade`（當天買賣減碼的個股）；續抱維持程式敘述 |

- 選股、權重、股數、posture、現金區間都由程式決定；LLM 只改寫文字，數字只能照抄事實或程式推論（自創的數字會被擋下、維持程式版本）。
- 提示詞在 `prompts/dplan_narrative.md`；回覆依「模型＋提示詞全文」快取在 `data/llm_cache/`，每次的 prompt 與回覆存 `logs/llm/`。
- LLM 呼叫失敗、逾時（`config.LLM_TIMEOUT_SEC`）或回覆無法解析 → 自動改交評分引擎版，不影響交件。
- `counter_evidence`（與研判相反的訊號）由程式從分數與事實填入（技術分或籌碼為負、收盤低於 MA20、C／D 層、市場 risk_off 卻淨買進）；LLM 改寫時可以保留或改寫，數字一樣要對得上事實。

### 切換模型與 LLM 供應商

- 換模型：在 `.env` 加入 `LLM_MODEL=模型名稱`，不需修改程式。
- 換供應商：只改寫 `llm.py`。
- 官方抽檢會用 `agent_metadata.model_version` 重跑，正式比賽要使用固定版本名稱。

---

## 8. 測試

```powershell
pytest                          # 全部（10/31 `v3.2.3`：開發資料夾結果見 PR）
pytest tests/test_m1.py -v      # 只跑 M1 驗證器整合檢查
```

| 測試檔 | 內容 |
| --- | --- |
| `test_contracts.py` | 共用範例檔彼此一致；各模組函式可被 import |
| `test_trade_calendar.py` | 交易日、休市日、收件時間窗 |
| `test_official_data.py` | 官方價量解析與存檔格式 |
| `test_derive_orders.py` | 官方公式換算、委託後試算、數字檢查 |
| `test_dplan_builder.py` | 重新編號、agent_metadata、檔名、存檔 |
| `test_dplan_check.py` | schema、ID 連號、引用存在、持股覆蓋、檔名 |
| `test_ledger.py` | DataPack → 帳務狀態、自算帳務與核對、超限天數、連續 3 天記帳 |
| `test_fallback_agent.py` | 保底版：第一天從 103 檔等權重、現金 6%、Active Share 預檢替換、續抱、超限減碼、檔數不足補買、現金過高加碼，全部通過完整檢查 |
| `test_observations.py` | 事實層：每檔持股都有事實、N/A 不寫入、名額與保留、來源對應、組成 D-Plan 0 錯誤 |
| `test_scoring.py` | 評分：級距邊界、各因子手算（N5 權重）、過熱上限、籌碼 N/A 規則、籌碼買進條件、大盤濾網、三層分層、基本資格、regime、產業排名與前 6 名 |
| `test_allocation.py` | 配置：第一天排名權重與全池最佳、合併上限、B／C 層遞補、20 檔下限與 30 檔上限、剩餘預算給前 5 名與子產業 25%、現金公式與波動緩衝、整張、Active Share、續抱與每週權重調整 |
| `test_exits.py` | 出場：買進價與停損（含 8% 下限）、移動停損只升不降、加碼平均成本、除權息調整、停損、籌碼轉弱、連續 2 日跌破 MA20、持有 20 日到期與重新計時、MOPS、超限減碼、每週降碼（7–10 名、前 10 名外、連續 2 週）、停損比例、全池最佳重選、舊角色相容、非 103 檔出清 |
| `test_scoring_engine.py` | 評分引擎版經過 run_all 單一出口：第一天 24 檔通過檢查、結束代碼 0、持股紀錄存檔、沒有特徵時改走保底 |
| `test_agent_llm.py` | LLM 版（假回覆，不呼叫 API）：改寫通過單一出口、自創數字與不存在的編號被擋、否決遞補與上限、LLM 失敗或 `mode: off` 改走評分引擎、快取、退回重寫的提示 |
| `test_run_all.py` | **M2**：第一天與第二天端到端；決策來源清單與退回重寫；DataPack 未就緒、帳務失敗與沿用、帳務斷鏈自動補結算；收盤價來源順序；清晨重算；開賽第一天全現金；時段保護（結束代碼 3） |
| `test_features.py`、`test_chips.py`、`test_market.py`、`test_news_collect.py` | B 的特徵、籌碼、市場層、新聞收集 |
| `test_active_share.py`、`test_notify_backup.py` | Active Share、通知與備份 |
| `test_strategy_check.py`、`test_news_scoring.py`、`test_corp_actions.py`、`test_etf_doc.py`、`test_replay.py` | B14 本隊門檻、B13 新聞量化、B12 除權息、B15 ETF 說明文件、B16 重播 |
| `test_m1.py` | **M1**：補齊版正例 0 則錯誤；官方正例只剩持股覆蓋；官方反例抓到孤兒決策、股數不符、宣告矛盾、現金不在區間 |
| `test_release_ready.py` | 上線前檢查（平常略過，見第 11 節） |

測試資料一律用 `tests/fixtures/`：`official/` 是官方原檔，`contracts/` 是由官方正例反推的共用情境（前日淨值 1.02 億、24 檔持股）。

---

## 9. 常見問題

| 狀況 | 原因與處理 |
| --- | --- |
| `ModuleNotFoundError`（例如 `yaml`） | 沒有啟用 `.venv`、VS Code 選錯直譯器，或合併後沒有重新 `pip install -r requirements.txt` |
| 讀不到 key | `.env` 不在專案根目錄、檔名變成 `.env.txt`、或編碼錯誤 |
| 資料夾改名後 `.venv` 失效 | 刪除 `.venv` 後重建，再 `pip install -r requirements.txt` |
| 交易日曆報錯「沒有 XXXX 年的休市資料」 | 執行 `python trade_calendar.py --update` |
| `collect_daily.py` 回報資料日期不符 | TWSE／TPEx 尚未更新當天資料，稍後再跑 |
| yfinance `Failed download` | 代號或上市/上櫃標錯；或 Yahoo 暫時限流，稍後再試 |
| Gemini `429 RESOURCE_EXHAUSTED`／`503` | 超過額度或伺服器忙碌，程式會自動重試；仍失敗就改走評分引擎版 |
| `run_all` 結束代碼 3 | 時段保護：清晨排程太晚才執行（今天還沒收盤），不是錯誤；看昨晚的 D-Plan 有沒有上傳 |
| 排程沒有在設定時間執行 | 電腦睡眠或關機；確認插電時睡眠 = 永不、工作排程器勾選「喚醒電腦」「錯過時盡快執行」 |
| CSV 用 Excel 開是亂碼 | 檔案是 UTF-8；用「資料 → 從文字/CSV」匯入，不要用 Excel 存檔 |
| `code_version` 出現 `-dirty` | 正式資料夾有未 commit 的修改；不要在正式資料夾改程式或參數 |
| 照網路範例修改 pandas 程式後結果異常 | 本專案使用 pandas 3.0（Copy-on-Write），與 2.x 的教學不同 |

---

## 10. 開發流程（Git）與版本標籤

原則：**`main` 永遠可以執行**。每項工作在自己的分支開發，經對方審查後才合併。

1. 切到 `main` → Fetch origin → Pull origin。
2. Branch → New branch，從 `main` 建立，命名「角色小寫/工作」，例如 `a/scoring`、`b/ledger`。
3. 每完成一個可執行的小步驟就 commit，訊息開頭寫工作編號，例如「A9 配置：…」。
4. Publish branch → Create Pull Request，依範本填完成標準與測試結果。
5. 對方審查、`pytest` 通過後，用 **Create a merge commit** 合併（不要用 Squash、Rebase）。
6. 合併後兩人都切回 `main` 並 Pull；開發中的分支用 Branch → Update from main 跟上。

- 有依賴的分支（從另一個未合併分支建立）依序合併，PR 的 base 設為前一個分支。
- PR 頁面的 Files changed 偶爾不會即時更新；以 `https://github.com/<帳號>/Trading_Agent/compare/main...<分支>` 顯示的差異為準。
- 試運行與比賽期間，每天 18:30 到隔天 09:00 不合併到 `main`。

新增套件後要更新 `requirements.txt`（與用到它的程式放在同一個 PR）：

```powershell
python -m pip freeze | Out-File -Encoding utf8 requirements.txt
```

不要用 `pip freeze > requirements.txt`：Windows PowerShell 的 `>` 會存成 UTF-16，GitHub 上會顯示成亂碼。

### 打版本標籤（GitHub Desktop）

1. Current branch 切到 `main`，Pull 到最新。
2. History → 在要標記的 commit 上按右鍵 → Create Tag… → 輸入版本（例如 `v3.0`）→ Create Tag。
3. 按 Push origin，標籤才會上傳到 GitHub。

版本與日期見第 1 節。開賽版 `v3.2` 打標籤前要先完成第 11 節的上線前檢查。

---

## 11. 上線前必須替換的暫時設定

開發期間為了讓程式先跑起來而放的暫時值。`v3.2` 已上線；下表標「待」的項目在比賽期間依序處理（走 PR，避開 18:30–09:00），處理後執行：

```powershell
$env:RELEASE_CHECK = "1"; pytest tests/test_release_ready.py -v; Remove-Item Env:RELEASE_CHECK
```

| 項目 | 位置 | 目前的暫時值 | 何時處理 | 負責 |
| --- | --- | --- | --- | --- |
| 舊版相容常數 | `config.MIN_N, MAX_N, CAP` | 給 step2／step3 用 | A6 完成、舊流程移除後刪除 | A |
| MVP 舊流程 | `step1_fetch.py`、`step2_agent.py`、`step3_validate.py` | 舊的 CSV 流程 | A6 完成後刪除 | A、B |
| 策略暫定值 | `params/*`（註明「暫定 W?」、A 暫定的 `tiers.D`、`tiers.chips_min`） | 工程暫定值 | 待策略組確認後只改參數 | A |
| 新聞模式 | `params/strategy.yaml` 的 `news.mode` | `shadow`（只記錄、不計分） | 待 `b/news-key` 合併並觀察約一週後評估改 `on`（策略改版 `v3.3`） | A |
| 保底版現金宣告 | `config.DEFAULT_CASH_RANGE` | `(0.02, 0.15)`，只剩保底版用；評分引擎版用試算值 ±1% | 視需要 | A |
| 事實層候選股 | `observations.default_candidates` | 標的池前 40 檔（只剩保底版用） | A5' | A |
| ETF 主題與因子 | B15、A6 prompt | AI 供應鏈子產業動能輪動（說明文件方向待問卷 S2） | 策略組回覆 S2 後 | B、A |
| LLM 金鑰與模型版本 | `.env` 的 `GEMINI_API_KEY`、`LLM_MODEL`、`llm.py` | `gemini-3.6-flash`（付費金鑰，10/25 起） | 已處理；換模型要通知 B（新聞快取會重算） | A |
| Active Share 權重口徑 | `config.ACTIVE_SHARE_RENORMALIZE` | `False`（占淨值權重，較嚴） | 官方回覆後 | B |
| 帳務核對容差 | `config.RECONCILE_CASH_TOL` | 1,000 元 | 官方回覆費用是否取整後收緊 | B |
| 股數公式算法 | `derive_orders.target_shares` | 照官方字面公式（浮點數） | 官方回覆後 | B |
| DataPack 來源網址 | `config.DATAPACK_SOURCE_URL` | `https://www.aicup.tw/`（暫填） | 確認參賽者後台網址後替換 | A |
| 提交步驟 | `run_all.py` | 只產出，輪值人手動上傳 | 官方確認提交方式後 | A |
| 範例情境日期 | `tests/fixtures/contracts/` | T-1 = 10/26（實際休市） | 不用改，只用來對數字 | — |

新增暫時值時，請在程式中標註 `TODO` 並加進這張表；`test_release_ready.py` 有對應檢查的也一併加上。

---

## 12. 待官方確認

- [ ] DataPack 能否用程式下載；參賽者後台網址
- [ ] D-Plan 提交方式能否自動化；由人按上傳是否算「人為介入」
- [ ] 抽檢重跑時 LLM 結果與當日不同如何判定
- [ ] Active Share 的權重口徑（占淨值或前 15 大重新正規化）；主動型 ETF 持股以哪一天為準
- [ ] 現金恰好 25% 是否違規
- [ ] 只有應收配股（`shares = 0`）的個股是否要寫 no_trade_decisions
- [ ] 股數公式的浮點數算法；手續費取整與最低手續費
- [ ] 同日多次提交是否以最後一次為準
- [ ] Google Cloud USD 20 額度能否用在目前的金鑰
