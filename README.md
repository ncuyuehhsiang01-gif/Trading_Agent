# Trading_Agent

AI CUP 2026 玉山人工智慧公開挑戰賽「Agent 基金經理人」參賽系統。

由 AI Agent 自主決定台股投資組合權重：每天抓取標的池的股價與成交量，計算特徵，交給 LLM 產生權重，再經程式驗證與修正後，輸出交易檔與決策紀錄。

> **目前狀態：MVP 階段，以 5 檔股票測試中。** 尚未接上官方交易書格式與排程。

---

## 目錄

1. [版本狀況](#1-版本狀況)
2. [比賽重點](#2-比賽重點)
3. [系統架構](#3-系統架構)
4. [資料夾與檔案](#4-資料夾與檔案)
5. [環境安裝（Windows）](#5-環境安裝windows)
6. [使用方式](#6-使用方式)
7. [輸出檔案](#7-輸出檔案)
8. [設定與切換](#8-設定與切換)
9. [測試](#9-測試)
10. [常見問題](#10-常見問題)
11. [開發流程（Git）](#11-開發流程git)
12. [待辦與待確認事項](#12-待辦與待確認事項)

---

## 1. 版本狀況

| 版本 | 日期 | 內容 |
| --- | --- | --- |
| `mvp-v1` | 2026-10-03 | L1 → L5 主幹打通：抓 5 檔收盤價、20 日報酬 → Gemini 回傳權重 JSON → 驗證、修正、備援 → 輸出 CSV |
| `v0.2`（目前） | 2026-10-03 | 新增 4 個特徵（5 日報酬、波動度、均線偏離、量比）；prompt 限制理由只能引用表格數據；新增理由檢查、決策紀錄 `report_*.json`、一鍵執行 `run_all.py`、執行紀錄 `run_history.csv`；修正 LLM 失敗時誤用前一日結果的問題 |

### 各層完成度

| 層 | 名稱 | 狀態 | 說明 |
| --- | --- | --- | --- |
| L1 | 資料層 | 🟡 部分完成 | yfinance 收盤價與成交量；尚無籌碼、基本面、總經、新聞 |
| L2 | 特徵層 | 🟡 部分完成 | 6 個價量特徵 |
| L3 | 決策層（AI Agent） | 🟡 部分完成 | Gemini 單次呼叫；尚無多次取平均、市場判讀分層 |
| L4 | 風控層 | 🟢 MVP 完成 | 代號、負權重、上限、檔數、加總檢查；反覆裁切；兩段備援 |
| L5 | 輸出層 | 🟡 部分完成 | 自訂 CSV 與 JSON；官方交易書格式待公布 |
| L6 | 排程與維運 | 🔴 未開始 | `run_all.py` 已可作為排程進入點 |
| L7 | 回測與評估 | 🔴 未開始 | 需注意 LLM 前視偏誤 |

---

## 2. 比賽重點

| 項目 | 內容 |
| --- | --- |
| 報名截止 | 2026-10-19 |
| 線上初賽 | 2026-10-26 ～ 11-27（24 個交易日） |
| 實體複賽 | 預定 2026-12-19（募資簡報與答辯） |
| 本金 | 虛擬新台幣 10 億元 |
| 標的池 | 上市市值前 100 + 上櫃市值前 50（共 150 檔） |
| 收件時間 | 交易日前一日 19:30 ～ 當日 08:55 |
| 成交價 | 當日均價 |
| 關鍵規則 | 投資決策須由 AI Agent 自主產生，人不得直接決定或介入交易內容 |

完整規則以官方簡章為準。

---

## 3. 系統架構

### 資料流

```
universe.csv
    │
    ▼
step1_fetch.py ── yfinance ──▶ data/features.csv          （L1 資料 + L2 特徵）
    │
    ▼
step2_agent.py ── llm.py ────▶ data/llm_result.json       （L3 決策）
    │                     └──▶ logs/YYYYMMDD_HHMMSS_*.txt （每次 prompt 與原始回覆）
    ▼
step3_validate.py ───────────▶ output/portfolio_YYYYMMDD.csv  （L4 風控 + L5 輸出）
                          └──▶ output/report_YYYYMMDD.json

run_all.py：依序執行以上三步，並記錄到 logs/run_history.csv
```

### 設計原則

- **只有 L3 使用 LLM**，其餘都是一般程式，結果可預測、可測試。
- **LLM 供應商隔離在 `llm.py`**：其他檔案只呼叫 `ask_llm(prompt) -> str`。換供應商只需改這個檔案。
- **規則參數集中在 `config.py`**：prompt 中的規則與驗證程式的規則永遠一致。
- **單點失敗不中斷**：單檔抓不到資料只影響該檔；LLM 失敗時由 L4 走備援。

### L4 驗證與備援流程

```
LLM 結果 ──▶ 驗證通過？ ── 是 ──▶ 「通過」
                │
                否
                ▼
            能否修正？ ── 是 ──▶ 「已修正」（去除無效代號與負權重 → 反覆裁切至上限內）
                │
                否
                ▼
         有前一日組合？ ── 是 ──▶ 「沿用前一日組合」
                │
                否
                ▼
            「等權重備援」（標的清單前 MAX_N 檔）
```

### run_all.py 的失敗處理

| 情況 | 處理 | 是否產出組合 |
| --- | --- | --- |
| 步驟 1 失敗 | 停止，避免使用過期資料 | 否（exit code 1） |
| 步驟 2 失敗 | 繼續執行步驟 3，由 L4 走備援 | 是（exit code 0） |
| 步驟 3 失敗 | 記錄錯誤 | 否（exit code 1） |

### 特徵說明

| 欄位 | 計算方式 |
| --- | --- |
| `close` | 最新收盤價（還原權值） |
| `ret_5d` | 近 5 日報酬率 |
| `ret_20d` | 近 20 日報酬率 |
| `vol_20d` | 近 20 日日報酬標準差 × √252（年化波動度） |
| `ma20_gap` | 收盤價 ÷ 20 日均價 − 1 |
| `volume_ratio` | 近 5 日均量 ÷ 近 20 日均量 |

資料不足 21 個交易日的股票，除了 `close` 之外的特徵為空白。

---

## 4. 資料夾與檔案

```
Trading_Agent/
├── .env                 # API key（不上傳）
├── .env.example         # .env 的範本（金鑰名稱，不含值）
├── .gitignore
├── README.md
├── requirements.txt     # 套件版本
├── config.py            # 規則參數（檔數、單檔上限、資料期間）
├── universe.csv         # 標的池清單
├── llm.py               # LLM 呼叫（目前為 Gemini）
├── step1_fetch.py       # L1 + L2：抓資料、算特徵
├── step2_agent.py       # L3：組 prompt、呼叫 LLM、解析 JSON
├── step3_validate.py    # L4 + L5：驗證、修正、備援、輸出
├── run_all.py           # 一鍵執行三個步驟
├── 學習筆記.py           # 本專案用到的 Python 語法與觀念（可執行）
├── test_env.py          # 環境測試（Anthropic）
├── test_gemini.py       # 環境測試（Gemini）
├── data/                # features.csv、llm_result.json（不上傳）
├── logs/                # LLM 紀錄、run_history.csv（不上傳）
└── output/              # portfolio_*.csv、report_*.json（不上傳）
```

`data/`、`logs/`、`output/` 不在 Git 中。`run_all.py` 執行時會自動建立。

---

## 5. 環境安裝（Windows）

### 需求

- Python 3.13（兩人使用同一個小版本；`.python-version` 標記為 3.13）
- Git 或 GitHub Desktop
- Gemini API key（[Google AI Studio](https://aistudio.google.com/apikey)）

### 步驟

**1. 下載專案**

GitHub Desktop：File → Clone repository → 選 `Trading_Agent`。
建議放在沒有中文、沒有空格、不在 OneDrive 同步範圍內的路徑。

**2. 建立虛擬環境並安裝套件**（PowerShell，在專案資料夾內）

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

若出現「已停用指令碼執行」：

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

**3. 建立 `.env`**

在 VS Code 中把 `.env.example` 複製一份並改名為 `.env`，填入金鑰（不要用 PowerShell 的 `echo` 建立，會變成 UTF-16 編碼）：

```
GEMINI_API_KEY=你的key
```

等號兩邊不要空格，不要加引號。**這個檔案絕對不能上傳到 GitHub。**

**4. VS Code 設定**

- 開啟資料夾時要選 `Trading_Agent` 這一層
- `Ctrl+Shift+P` → Python: Select Interpreter → 選 `.venv` 內的 Python
- 出現 `python.terminal.useEnvFile` 提示時選 Don't Show Again（程式已用 `load_dotenv()` 自行讀取）

**5. 驗證環境**

```powershell
python test_gemini.py
```

四項都顯示 OK 即完成。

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
| `python run_all.py` | 執行完整流程（日常使用） |
| `python step1_fetch.py` | 只抓資料與計算特徵 |
| `python step2_agent.py` | 呼叫 LLM 1 次 |
| `python step2_agent.py 5` | 連續呼叫 5 次，測試穩定性 |
| `python step3_validate.py` | 驗證 `llm_result.json` 並輸出 |
| `python step3_validate.py --test` | 用內建錯誤權重測試驗證功能（不寫檔） |
| `python 學習筆記.py` | 學習筆記目錄 |

---

## 7. 輸出檔案

| 檔案 | 內容 |
| --- | --- |
| `output/portfolio_YYYYMMDD.csv` | 最終組合：`code, weight, reason`（UTF-8 BOM，可直接用 Excel 開啟） |
| `output/report_YYYYMMDD.json` | 決策紀錄：驗證狀態、錯誤、市場看法與理由、理由警告 |
| `data/features.csv` | 當日特徵表 |
| `data/llm_result.json` | 當日 LLM 解析後結果（每次執行步驟 2 前會先刪除） |
| `logs/YYYYMMDD_HHMMSS_*.txt` | 每次 LLM 呼叫的 prompt 與原始回覆 |
| `logs/run_history.csv` | `run_all.py` 每次執行的結果與耗時 |

用程式讀取含股票代號的 CSV 時，一律加上 `dtype={"code": str}` 與 `encoding="utf-8-sig"`。

---

## 8. 設定與切換

### 規則參數（`config.py`）

`config.py` 分成三個區塊（見協作約定第 6 節）：

- **[共用]** 官方規則（20–30 檔、2330 上限 0.25／其他 0.10、現金 0–25%、本金、手續費、證交稅、`TEAM_ID`）與介面檔案路徑，由 A 維護
- **[A]** Agent 決策與 D-Plan 輸出用的常數
- **[B]** 資料、特徵、股數換算與帳務用的常數

個股上限請用 `weight_cap(code)` 取得，不要直接寫死 0.10。
`MIN_N, MAX_N, CAP` 只為舊版 step2／step3 保留，改寫後刪除。

### 標的池（`universe.csv`）

```
code,name,market,list_order
2330,台積電,上市,1
5274,信驊,上櫃,1
```

內容為官方標的池 150 檔（上市 100、上櫃 50），與 `claude/官方_標的池150檔.csv` 相同，不要自行增刪。

`market` 只能填「上市」或「上櫃」。用 Excel 編輯時請另存為「CSV UTF-8」。

### 切換模型

在 `.env` 加入（不需修改程式）：

```
LLM_MODEL=gemini-3-flash-preview
```

### 切換 LLM 供應商

只需改寫 `llm.py`，保持 `ask_llm(prompt: str) -> str` 的介面不變。
Gemini 改用付費方案不需改程式，在同一個 Google Cloud 專案開啟計費即可。

---

## 9. 測試

| 測試 | 指令 | 預期結果 |
| --- | --- | --- |
| 驗證功能 | `python step3_validate.py --test` | 7 個案例的最終結果皆合規，顯示「全部測試通過」 |
| LLM 穩定性 | `python step2_agent.py 5` | 解析成功 5 / 5 次 |
| 抓不到資料的處理 | 在 `universe.csv` 暫時加入 `9999,上市` | 列在 ⚠ 警告中，其他檔正常 |

驗證功能的測試案例：

| 案例 | 預期狀態 |
| --- | --- |
| 正常 | 通過 |
| 加總 1.2、負權重、不存在代號、單檔 0.6 | 已修正 |
| 代號重複、只有 2 檔 | 等權重備援（合併或去除後低於最少檔數） |

---

## 10. 常見問題

| 狀況 | 原因與處理 |
| --- | --- |
| `ModuleNotFoundError` | 沒有啟用 `.venv`，或 VS Code 選錯直譯器 |
| 讀不到 key | `.env` 不在專案根目錄、檔名變成 `.env.txt`、或編碼錯誤 |
| 資料夾改名後 `.venv` 失效 | 刪除 `.venv` 後重建，再 `pip install -r requirements.txt` |
| yfinance `Failed download` | 代號或上市/上櫃標錯；或 Yahoo 暫時限流，稍後再試 |
| Gemini `404 model not found` | 改用其他模型（見「切換模型」） |
| Gemini `429 RESOURCE_EXHAUSTED` | 超過免費額度速率限制，程式會自動重試 |
| 理由出現 ⚠ 表格外資訊 | 僅為警告，不影響組合；若頻繁出現，需調整 prompt |
| 照網路範例修改 pandas 程式後結果異常 | 本專案使用 pandas 3.0（Copy-on-Write），見 `學習筆記.py` B4 章 |

---

## 11. 開發流程（Git）

使用 GitHub Desktop：

1. 修改程式後，在 Changes 分頁確認變動（**確認 `.env` 不在清單中**）
2. 填寫 Summary，按 **Commit to main**
3. 按 **Push origin**

重要版本可在 History 分頁對該 commit 按右鍵 → **Create Tag**。

新增套件後要更新 `requirements.txt`：

```powershell
python -m pip freeze | Out-File -Encoding utf8 requirements.txt
```

不要用 `pip freeze > requirements.txt`：Windows PowerShell 的 `>` 會存成 UTF-16，GitHub 上會顯示成亂碼。

---

## 12. 待辦與待確認事項

### 待確認（比賽規則）

- [ ] 提交方式：上傳檔案或 API？
- [ ] 由人手動上傳 Agent 產出的檔案，是否算「人為介入」？
- [ ] 開賽後能否修改策略程式或 prompt？
- [ ] 持股限制：最少檔數、單檔上限、能否持有現金、是否須為整張？
- [ ] 是否計算交易成本？
- [ ] 交易書與決策報告的官方格式？

### 待辦（開發）

- [x] 取得 150 檔官方清單，整理成 `universe.csv`（2026-10-08）
- [ ] L5 對齊官方交易書格式
- [ ] L6 排程：選定執行環境（本機工作排程器／雲端主機／GitHub Actions）
- [ ] L6 失敗通知
- [ ] 開賽前一週模擬實盤，每日自動執行
- [ ] L3 改進：多次呼叫取平均以降低隨機性、加入更多資料來源
- [ ] L7 回測（低優先，需處理 LLM 前視偏誤）