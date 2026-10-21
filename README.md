# Trading_Agent

AI CUP 2026 玉山人工智慧公開挑戰賽「Agent 基金經理人」參賽系統。

每個交易日由 AI Agent 讀取官方價量、特徵與目前持股，產出一份 **D-Plan**（官方 schema v4.3 的決策報告與交易書）：資料來源 → 事實 → 市場判斷 → 個股推論 → 決策 → 委託。股數換算、規則檢查與帳務都由程式計算，LLM 只負責判斷。

> **目前狀態（2026-10-16）：開賽前開發中。** 驗證器（M1）、帳務（DataPack 版）、保底 Agent、特徵表、每日一鍵流程（M2）已完成：`python run_all.py` 會產出保底版 D-Plan。LLM 決策（A6）與評分引擎（A8、A9）開發中。

---

## 目錄

1. [開發進度](#1-開發進度)
2. [比賽重點](#2-比賽重點)
3. [系統架構](#3-系統架構)
4. [資料夾與檔案](#4-資料夾與檔案)
5. [環境安裝（Windows）](#5-環境安裝windows)
6. [使用方式](#6-使用方式)
7. [設定](#7-設定)
8. [測試](#8-測試)
9. [常見問題](#9-常見問題)
10. [開發流程（Git）](#10-開發流程git)
11. [上線前必須替換的暫時設定](#11-上線前必須替換的暫時設定)
12. [待官方確認](#12-待官方確認)

分工與協作規則見 Claude Project 的 `協作約定.md`；模組之間的資料格式見本 repo 的 [`contracts.md`](contracts.md)。

---

## 1. 開發進度

| 工作 | 負責 | 模組 | 狀態 |
| --- | --- | --- | --- |
| C1 介面約定 | A + B | `contracts.md`、`tests/fixtures/` | ✅ 10/13 |
| B1 交易日曆 | B | `trade_calendar.py`、`trade_holidays.csv` | ✅ 10/13 |
| B2 官方價量收集 | B | `data_official.py`、`collect_daily.py` | ✅ 10/13（每日 19:10 排程收集） |
| B3 股數換算與數字檢查 | B | `derive_orders.py` | ✅ 10/13 |
| A2 D-Plan 組裝與結構檢查 | A | `dplan_builder.py`、`dplan_check.py` | ✅ 10/13 |
| **M1 驗證器** | A + B | `tests/test_m1.py` | ✅ 10/13 |
| B4 帳務（DataPack 版） | B | `ledger.py` | ✅ 10/14 |
| A3 規則型保底 Agent | A | `fallback_agent.py` | ✅ 10/16 |
| A3' 保底版改從 AI 供應鏈 103 檔挑、第一天現金 6%、Active Share 預檢 | A | `fallback_agent.py`、`industry_map.csv` | ✅ 10/21 |
| B5 特徵表 150 檔（31 欄） | B | `features.py`（原 `step1_fetch.py`） | ✅ 10/16（31 欄 10/20） |
| A4 每日一鍵流程 | A | `run_all.py` | ✅ 10/18（**M2** 10/19 完成）；10/21 帳務斷鏈自動補結算 |
| A5 事實層（observations、sources） | A | `observations.py` | ✅ 10/19 |
| B6 Active Share | B | `active_share.py` | ✅ 10/19 |
| B7 新聞與 MOPS 收集 | B | `news_collect.py` | ✅ 10/20 |
| B8 排程、通知、備份 | B | `scripts/`、`notify.py`、`backup.py` | ✅ 10/19 |
| B9 籌碼、B11 市場層 | B | `chips.py`、`market.py` | ✅ 10/18 |
| A8 評分引擎（技術、籌碼、風險、超跌反彈、篩選、產業動能、AIMomentumScore） | A | `scoring.py`、`params/` | ✅ 10/21（跳空風險與 N5 量比待 P-A17 新欄位） |
| A9 配置（子產業、個股、現金、上限與溢出、整張、Active Share、T14 補足） | A | `allocation.py` | ✅ 10/21（待接 run_all 與 B14 `strategy_check`） |
| A10 出場與週調整（停損、移動停損、預警、MOPS、超限減碼、子產業降碼、C5 換股、T7、T12、除權息） | A | `exits.py` | ✅ 10/21 |
| 評分引擎決策來源（A8＋A10＋A9 → D-Plan，接進 run_all） | A | `scoring_engine.py` | ✅ 10/21（**M3a** 10/22 晚實跑） |
| A11 新聞量化 | A | `news_score.py` | 🔲 |
| A6 LLM 敘述與否決 | A | `agent_llm.py`（原 `step2_agent.py`）、`llm.py` | 🔲（**M3b** 10/24） |
| A7 ETF 說明文件 | A | `etf_doc.py` | 🔲 |

| 版本 | 日期 | 內容 |
| --- | --- | --- |
| `mvp-v0.2`（標籤） | 2026-10-03 | MVP：yfinance 特徵 → Gemini 給權重 → 驗證、修正、備援 → CSV |
| `main` | 2026-10-13 | 正式規則、150 檔、介面約定、交易日曆、官方價量、股數換算、D-Plan 驗證器 |

---

## 2. 比賽重點

| 項目 | 內容 |
| --- | --- |
| 報名截止 | 2026-10-19 |
| ETF 說明文件 | 2026-10-21 ～ 10-26 繳交（須由 Agent 產製） |
| 線上初賽 | 2026-10-26 ～ 11-27（24 個交易日）；**10/26 光復節補假休市，第一個交易日是 10/27**（收件 10/26 19:30 ～ 10/27 08:55） |
| 收件時間 | 交易日前一個日曆日 19:30 ～ 當日 08:55 |
| 本金 | 虛擬新台幣 10 億元 |
| 標的池 | 官方 150 檔（上市 100、上櫃 50） |
| 持股 | 每日 20–30 檔；2330 ≤ 25%、其他 ≤ 10%；現金 0–25%（不含 25%）；只能整股 |
| 成交與費用 | 以 T 日成交均價成交；手續費 0.1425%（買賣），證交稅 0.3%（賣出） |
| Active Share | 前 15 大持股對各主動型 ETF 前 15 大，不得低於 15%；連續 2 個交易日低於可取消資格 |
| 違規 | 警告累積 3 次取消資格；超賣、孤兒決策等整份拒收；24 天中至少 22 天成功繳交 |
| 關鍵規則 | 投資決策須由 AI Agent 自主產生，人不得決定或介入交易內容 |

完整規則以官方文件為準。

---

## 3. 系統架構

### 每日流程（目標）

晚上 19:00 主辦方更新 T-1 淨值後開始，產出交易日 T 的 D-Plan：

```
① trade_calendar   算出 T 與 T-1
② collect_daily    官方價量 → data/official/{T-1}.csv               （B）
③ ledger           讀 DataPack、自算核對 → state/portfolio_{T-1}.json （B）
④ features         特徵表 → data/features/{T-1}.csv                  （B）
⑤ observations     篩候選股、由程式產生事實                         （A）
⑥ agent_llm        LLM：市場判斷、推論、異動與續抱決策               （A）
⑦ derive_orders    官方公式換算委託股數                             （B 的函式）
⑧ dplan_builder    重新編號、填 agent_metadata                       （A）
⑨ dplan_check      schema + 結構 + 數字檢查                          （A + B）
      └─ 不通過：附錯誤訊息退回 ⑥，最多 2 次；仍不通過改用 fallback_agent
⑩ save_dplan       output/D-Plan_<team>_{T}.json → 提交
```

### 設計原則

- **只有 ⑥ 使用 LLM**，其餘都是一般程式，結果可預測、可測試。
- **事實由程式產生**：observations 的數字直接來自資料，LLM 只引用 O 編號，避免抄錯或捏造。
- **股數一律用官方公式**：LLM 只給 `target_weight`，股數由 `derive_orders` 計算。
- **檢查不通過一定有退路**：退回重寫 → 保底 Agent（第一天等權重買進，之後全數續抱），確保天天交出合規的 D-Plan。
- **規則參數集中在 `config.py`**：prompt、檢查、帳務用同一組數值。
- **LLM 供應商隔離在 `llm.py`**：換供應商只改這個檔案。

### D-Plan 檢查分工

| 檢查 | 模組 |
| --- | --- |
| 官方 schema | `dplan_check.check_schema` |
| ID 連號、引用存在（孤兒決策）、持股覆蓋、檔名 | `dplan_check.check_structure` |
| 股數與官方公式一致、action 與持股相符、不超賣、檔數、權重上限、現金、posture、funding_for | `derive_orders.check_numbers` |
| 全部一起跑 | `dplan_check.check_dplan` |

---

## 4. 資料夾與檔案

```
Trading_Agent/
├── README.md
├── contracts.md            # 介面約定（模組之間的資料格式與範例情境）
├── config.py               # 規則參數：[共用]／[A]／[B] 三區
├── universe.csv            # 官方標的池 150 檔
├── industry_map.csv        # AI 供應鏈 103 檔與 14 個子產業（A 維護，由策略組產業分類轉檔）
├── etf_list.csv            # 官方主動型 ETF 列表（Active Share 比較對象）
├── trade_holidays.csv      # 休市日（TWSE OpenAPI）
├── requirements.txt
├── pytest.ini
├── .env.example            # .env 的範本
│
├── trade_calendar.py       # B1 交易日曆
├── data_official.py        # B2 TWSE／TPEx 抓取與整理
├── collect_daily.py        # B2 每日收集（可單獨執行）
├── derive_orders.py        # B3 股數換算、委託後試算、數字檢查
├── dplan_builder.py        # A2 D-Plan 組裝、重新編號、agent_metadata、存檔
├── dplan_check.py          # A2 schema 與結構檢查、完整檢查
├── ledger.py               # B4 帳務：DataPack → 帳務狀態、自算核對、超限天數
├── features.py             # B5 特徵表（yfinance 日線 → 技術指標，31 欄）
├── chips.py                # B9 籌碼（三大法人買賣超、外資持股）
├── market.py               # B11 市場層（TAIEX、美股、TAIEX 歷史）
├── news_collect.py         # B7 新聞與 MOPS 重大訊息收集
├── active_share.py         # B6 Active Share（主動型 ETF 前 15 大持股、預檢與檢查）
├── notify.py               # B8 通知（Discord／Slack webhook）
├── backup.py               # B8 每日備份 data/ logs/ output/ state/
├── fallback_agent.py       # A3 保底 Agent（第一天從 103 檔等權重、之後全數續抱並做合規修正）
├── run_all.py              # A4 每日一鍵執行（決策來源清單、提交紀錄、清晨重算）
├── observations.py         # A5 事實層：價格、持股、官方價量、技術指標 → sources 與 observations
├── scoring.py              # A8 評分引擎：技術、籌碼、風險、超跌反彈、篩選、產業動能、AIMomentumScore
├── allocation.py           # A9 配置：入選子產業與個股、目標現金、權重、上限與溢出、整張、Active Share
├── exits.py                # A10 出場與每週調整：持股紀錄 state/strategy_<d>.json、停損、預警、降碼、換股
├── scoring_engine.py       # 評分引擎決策來源（run_all 的 scoring）：評分 → 出場 → 配置 → D-Plan 各層
├── params/                 # 策略規則（規則即資料；改這裡就改變選股，開賽後修改屬改版）
│   ├── strategy.yaml       #   權重、門檻、檔數、現金、出場、新聞模式、regime
│   ├── technical_rules.yaml#   N5 技術面 8 因子級距、ADX、量價品質、過熱扣分
│   ├── risk_rules.yaml     #   F4 風險表（個股 3 項、市場 3 項）
│   └── chips_rules.csv     #   N4 籌碼 7 因子
├── llm.py                  # LLM 呼叫（Gemini）
│
├── step1_fetch.py          # ⚠ MVP 舊流程：yfinance 特徵（B5 改為 features.py）
├── step2_agent.py          # ⚠ MVP 舊流程：LLM 給權重（A6 改為 agent_llm.py）
├── step3_validate.py       # ⚠ MVP 舊流程：權重驗證（由 dplan_check、derive_orders 取代）
├── test_gemini.py          # Gemini 連線測試
│
├── scripts/
│   ├── collect_daily.bat   # 資料收集（19:10、07:30）：官方價量、籌碼、市場層、新聞
│   ├── run_evening.bat     # 晚上版 run_all（19:40）
│   ├── run_morning.bat     # 清晨版 run_all（07:45）
│   └── update_etf_holdings.bat   # 每週更新主動型 ETF 持股
├── tests/
│   ├── fixtures/official/  # 官方 schema、正例、反例（原檔，不要修改）
│   ├── fixtures/contracts/ # 共用範例情境（兩邊的測試都用這組數字）
│   └── test_*.py
│
├── data/                   # 官方價量、特徵（不進 git，每日備份）
├── state/                  # 帳務狀態（不進 git，每日備份）
├── logs/                   # 執行紀錄、LLM prompt 與回覆（不進 git，每日備份）
└── output/                 # D-Plan（不進 git，每日備份）
```

`data/`、`state/`、`logs/`、`output/` 是抽檢與 12/2 程式審查的證據，只存在正式執行的電腦，必須每天備份。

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

**3. 建立 `.env`**

在 VS Code 中把 `.env.example` 複製一份並改名為 `.env`，填入金鑰（不要用 PowerShell 的 `echo` 建立，會變成 UTF-16 編碼）：

```
GEMINI_API_KEY=你的key
```

等號兩邊不要空格，不要加引號。**這個檔案絕對不能上傳到 GitHub。**

**4. VS Code 設定**：`Ctrl+Shift+P` → Python: Select Interpreter → 選 `.venv` 內的 Python。

**5. 確認安裝成功**：執行 `pytest`，全部通過即可。

### 每次開新終端機

```powershell
cd <專案路徑>\Trading_Agent
.venv\Scripts\Activate.ps1
```

---

## 6. 使用方式

**所有指令都要在專案資料夾內、啟用 `.venv` 後執行。**

| 指令 | 用途 |
| --- | --- |
| `pytest` | 執行全部測試 |
| `python trade_calendar.py` | 顯示現在要準備的交易日 T、T-1 與收件時間窗 |
| `python trade_calendar.py --now 2026-10-25T20:00` | 模擬某個時間點 |
| `python trade_calendar.py --update` | 從 TWSE 更新休市日清單 |
| `python collect_daily.py` | 收集最近一個已收盤交易日的官方價量 |
| `python collect_daily.py --date 2026-10-08` | 收集指定日期（TWSE／TPEx 只提供最新一天，過去日期抓不到） |
| `python ledger.py --date 2026-10-27 [--datapack 路徑]` | 結算指定日期的帳務，寫出 `state/portfolio_2026-10-27.json` |
| `python run_all.py` | **每日一鍵執行**：產出下一個交易日 T 的 D-Plan（晚上主跑；`--phase morning` 清晨用官方價重算） |
| `python run_all.py --now 2026-10-26T19:40 --offline` | 以指定時間模擬、不連網（只用已存在的資料檔） |

`collect_daily.py` 的結束代碼：0 = 150 檔齊全；2 = 有缺資料（已存檔）；1 = 失敗（沒有存檔）。

`run_all.py` 的流程與結束代碼（`contracts.md` ⑦）：

1. 算出 T、T-1 → 收集 T-1 官方價量 → 結算 T-1 帳務（DataPack 未就緒會重試，仍不行改用自算帳務）→ T-1 特徵表
2. T-1 收盤價逐檔依序取：官方價量 → DataPack 持股收盤價 → yfinance 未還原收盤價
3. 決策來源依 `config.DECISION_SOURCES` 依序嘗試（目前 `llm` → `fallback`；`llm` 在 A6 完成前會略過），
   每個來源都走 `derive_orders` → `build_dplan` → `check_dplan`；LLM 不通過時附錯誤訊息退回重寫，最多 2 次
4. 存檔 `output/D-Plan_<team>_<T>.json`，寫 `logs/submissions.csv` 與 `logs/run_history.csv`

| 結束代碼 | 意思 |
| --- | --- |
| 0 | 主要決策來源（LLM 或評分引擎）的 D-Plan 通過檢查並存檔 |
| 2 | 改交保底版 D-Plan |
| 1 | 沒有產出 D-Plan（看 `logs/run_history.csv` 的 notes） |
| 3 | 時段不對、這次不執行（例：清晨排程錯過 08:55 才補跑，T-1 還沒收盤）；當天的 D-Plan 由晚上版產出 |

清晨重算：用新的官方收盤價重新換算昨晚 D-Plan 的股數，相同就保留原檔；不同就同檔名重新產出，**需要重新上傳**。
提交步驟尚未自動化（待官方確認提交方式），由輪值人在收件時間內上傳。

### 主要輸出

| 檔案 | 內容 |
| --- | --- |
| `data/official/YYYY-MM-DD.csv`、`.sources.json` | 官方價量與來源資訊（`contracts.md` ②） |
| `data/official/raw/` | TWSE／TPEx 原始回應 |
| `logs/collect_history.csv` | 每次收集的紀錄 |
| `state/datapack_YYYY-MM-DD.json` | 官方 DataPack（輪值人 19:00 後下載；檔名日期 = DataPack 的 trade_date） |
| `state/portfolio_YYYY-MM-DD.json` | 結算後的帳務狀態（`contracts.md` ③；檔名日期 = 結算日） |
| `output/D-Plan_<team>_YYYY-MM-DD.json` | D-Plan（同日重跑覆蓋同檔名） |
| `logs/submissions.csv` | 提交紀錄（`contracts.md` ⑤）：每次產出一列，含 sha256 與決策來源 |
| `logs/run_history.csv` | 每次 `run_all` 的步驟結果、價格來源、決策來源嘗試紀錄與結束代碼 |

用程式讀取含股票代號的 CSV 時，一律加上 `dtype={"code": str}` 與 `encoding="utf-8-sig"`。

---

## 7. 設定

### 規則參數（`config.py`）

分成三個區塊：

- **[共用]** 官方規則（檔數、個股上限、現金、本金、手續費、證交稅、`TEAM_ID`）與介面檔案路徑，由 A 維護
- **[A]** Agent 決策與 D-Plan 輸出用的常數
- **[B]** 資料、特徵、股數換算與帳務用的常數

各自只在自己的區塊新增常數；改動既有數值要先通知對方。個股上限請用 `weight_cap(code)` 取得，不要寫死。

### 標的池（`universe.csv`）

官方 150 檔，欄位 `code,name,market,list_order`，與官方清單相同，不要自行增刪。

### AI 供應鏈 103 檔（`industry_map.csv`）

策略組的產業分類轉檔，欄位 `code,name,market,parent_industry,sub_industry`（上市 58、上櫃 45，14 個子產業），全部在官方 150 檔內。保底版第一天與補買只從這 103 檔挑（不足時才用其他標的池股票）；評分引擎以子產業為單位計算。檔案是 UTF-8，用 Excel 直接開會顯示亂碼，請用「資料 → 從文字/CSV」匯入，且**不要用 Excel 存檔**。

### 切換模型與 LLM 供應商

- 換模型：在 `.env` 加入 `LLM_MODEL=模型名稱`，不需修改程式。
- 換供應商：只改寫 `llm.py`。
- 官方抽檢會用 `agent_metadata.model_version` 重跑，正式比賽要使用固定版本名稱。

---

## 8. 測試

```powershell
pytest                          # 全部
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
| `test_fallback_agent.py` | 保底 Agent：第一天從 103 檔等權重、現金 6%、Active Share 預檢替換、續抱、超限減碼、檔數不足補買、現金過高加碼，全部通過完整檢查 |
| `test_observations.py` | 事實層：每檔持股都有事實、N/A 不寫入、名額與保留、來源對應、組成 D-Plan 0 錯誤 |
| `test_exits.py` | 出場：買進價與停損、移動停損只升不降、加碼平均成本、除權息調整、停損與預警換股（15 分）、MOPS、超限減碼、每週降碼與連續 2 週、停損比例、C5、T7、非 103 檔出清 |
| `test_scoring_engine.py` | 評分引擎版經過 run_all 單一出口：第一天 24 檔通過檢查、結束代碼 0、持股紀錄存檔、沒有特徵時改走保底 |
| `test_allocation.py` | 配置：第一天 24 檔與現金 6%、子產業預算上限、個股上限與溢出、放寬順序（T4、T14）、超跌反彈 20%、續抱與補位、整張、Active Share |
| `test_scoring.py` | 評分引擎：級距邊界、各因子手算、過熱上限、籌碼 N/A 規則（G8）、超跌反彈、篩選、regime、產業排名與入選 |
| `test_run_all.py` | **M2**：第一天與第二天端到端；決策來源清單與退回重寫；DataPack 未就緒、帳務失敗與沿用、帳務斷鏈自動補結算；收盤價來源順序；清晨重算（含非官方價格改用官方重產） |
| `test_features.py`、`test_chips.py`、`test_market.py`、`test_news_collect.py` | B 的特徵、籌碼、市場層、新聞收集 |
| `test_active_share.py`、`test_notify_backup.py` | Active Share、通知與備份 |
| `test_m1.py` | **M1**：補齊版正例 0 則錯誤；官方正例只剩持股覆蓋；官方反例抓到孤兒決策、股數不符、宣告矛盾、現金不在區間 |
| `test_release_ready.py` | 上線前檢查（平常略過，見第 11 節） |

測試資料一律用 `tests/fixtures/`：`official/` 是官方原檔，`contracts/` 是由官方正例反推的共用情境（前日淨值 1.02 億、24 檔持股）。

---

## 9. 常見問題

| 狀況 | 原因與處理 |
| --- | --- |
| `ModuleNotFoundError` | 沒有啟用 `.venv`，或 VS Code 選錯直譯器；套件有更新時重新 `pip install -r requirements.txt` |
| 讀不到 key | `.env` 不在專案根目錄、檔名變成 `.env.txt`、或編碼錯誤 |
| 資料夾改名後 `.venv` 失效 | 刪除 `.venv` 後重建，再 `pip install -r requirements.txt` |
| 交易日曆報錯「沒有 XXXX 年的休市資料」 | 執行 `python trade_calendar.py --update` |
| `collect_daily.py` 回報資料日期不符 | TWSE／TPEx 尚未更新當天資料，稍後再跑 |
| yfinance `Failed download` | 代號或上市/上櫃標錯；或 Yahoo 暫時限流，稍後再試 |
| Gemini `429 RESOURCE_EXHAUSTED`／`503` | 超過免費額度或伺服器忙碌，程式會自動重試 |
| 照網路範例修改 pandas 程式後結果異常 | 本專案使用 pandas 3.0（Copy-on-Write），與 2.x 的教學不同 |

---

## 10. 開發流程（Git）

原則：**`main` 永遠可以執行**。每項工作在自己的分支開發，經對方審查後才合併。

1. 切到 `main` → Fetch origin → Pull origin。
2. Branch → New branch，從 `main` 建立，命名「角色小寫/工作」，例如 `a/fallback-agent`、`b/ledger`。
3. 每完成一個可執行的小步驟就 commit，訊息開頭寫工作編號，例如「B4：均價成交與費用」。
4. Publish branch → Create Pull Request，依範本填完成標準與測試結果。
5. 對方審查、`pytest` 通過後，用 **Create a merge commit** 合併（不要用 Squash）。
6. 合併後兩人都切回 `main` 並 Pull；開發中的分支用 Branch → Update from main 跟上。

PR 頁面的 Files changed 偶爾不會即時更新；以 `https://github.com/<帳號>/Trading_Agent/compare/main...<分支>` 顯示的差異為準。

新增套件後要更新 `requirements.txt`（與用到它的程式放在同一個 PR）：

```powershell
python -m pip freeze | Out-File -Encoding utf8 requirements.txt
```

不要用 `pip freeze > requirements.txt`：Windows PowerShell 的 `>` 會存成 UTF-16，GitHub 上會顯示成亂碼。

---

## 11. 上線前必須替換的暫時設定

開發期間為了讓程式先跑起來而放的暫時值。**打 `v1.0` 標籤前（10/24）全部要處理完**，並執行：

```powershell
$env:RELEASE_CHECK = "1"; pytest tests/test_release_ready.py -v; Remove-Item Env:RELEASE_CHECK
```

| 項目 | 位置 | 目前的暫時值 | 何時處理 | 負責 |
| --- | --- | --- | --- | --- |
| ~~隊伍代號~~ | `config.TEAM_ID` | ✅ 已填 `TEAM_11624`（10/19） | — | A |
| 舊版相容常數 | `config.MIN_N, MAX_N, CAP` | 給 step2／step3 用 | A6 完成、舊流程移除後刪除 | A |
| MVP 舊流程 | `step1_fetch.py`、`step2_agent.py`、`step3_validate.py` | 舊的 CSV 流程 | B5、A6 改名改寫後刪除 | A、B |
| ~~Active Share 檢查~~ | `derive_orders.check_numbers` | ✅ B6 完成（10/19）；權重口徑 `config.ACTIVE_SHARE_RENORMALIZE` 待官方確認 | 官方回覆後 | B |
| 帳務核對容差 | `config.RECONCILE_CASH_TOL` | 1,000 元 | 官方回覆費用是否取整後收緊（B-N9） | B |
| 現金緩衝 | `config.DEFAULT_CASH_RANGE` | `(0.02, 0.15)`，保底版宣告用 | A9 改用選股設計 B7 的現金公式 | A |
| ETF 主題與因子 | A7、A6 prompt | v3：AI 供應鏈子產業動能輪動（說明文件方向待問卷 S2） | 策略組回覆 S2 後 | A |
| LLM 模型版本 | `.env` 的 `LLM_MODEL`、`llm.py` | `gemini-3.6-flash`（免費方案） | 開賽前確認固定版本名稱與是否付費 | A |
| 股數公式算法 | `derive_orders.target_shares` | 照官方字面公式（浮點數） | 官方回覆後（B-N2） | B |
| DataPack 來源網址 | `config.DATAPACK_SOURCE_URL` | `https://www.aicup.tw/`（暫填） | DataPack 當價格來源時寫進 sources；確認參賽者後台網址後替換 | A |
| 提交步驟 | `run_all.py` | 只產出，輪值人手動上傳 | 官方確認提交方式後（README 第 12 節） | A |
| 範例情境日期 | `tests/fixtures/contracts/` | T-1 = 10/26（實際休市） | 不用改，只用來對數字 | — |

新增暫時值時，請在程式中標註 `TODO` 並加進這張表；`test_release_ready.py` 有對應檢查的也一併加上。

---

## 12. 待官方確認

- [ ] D-Plan 是網頁上傳還是 API 提交？由人按上傳是否算「人為介入」？
- [ ] 後台庫存明細能否用程式讀取或匯出？
- [ ] 股數公式的計算方式（浮點數取整可能少 1 張）
- [ ] posture 與委託不一致：拒收還是僅警示？
- [ ] Active Share 的權重口徑；主動型 ETF 持股以哪一天為準？
- [ ] DataPack 能否用程式下載？
- [ ] 除權（配股）如何處理？
