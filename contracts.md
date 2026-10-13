# 介面約定（contracts.md）

版本：v1.1（2026-10-13）｜狀態：A、B 已確認（C1 於 2026-10-13 合併）
修訂：v1.0（10/8）A 起草、B 於 10/9 確認；v1.1（10/13）修正 ① 日期範例（B-N1）、寫明 A／B 檢查分工（B-N3）、M1 預期結果改為實測結果
來源：`claude/協作約定.md` 第 5 節。兩者不一致時以本檔為準，並同步更新協作約定。
變更規則：須 A、B 兩人同意，且與程式、範例檔放在同一個 Pull Request（協作約定第 9.4 節）。

---

## 0. 通用約定

| 項目 | 約定 |
| --- | --- |
| 股票代號 | 字串、4 位數字（`"2330"`），不可轉成整數；讀 CSV 一律 `dtype={"code": str}` |
| 股數 | 整數、單位為「股」（不是張）；持股與委託都是 1000 的倍數 |
| 價格、金額 | float，新台幣元 |
| 比例 | 小數（0.05 = 5%），包含權重、現金比、報酬率 |
| 日期 | `YYYY-MM-DD`；時間一律台北時間 `2026-10-27T07:52:36+08:00` |
| 檔案編碼 | UTF-8；CSV 讀取用 `encoding="utf-8-sig"`（相容 Excel 存的 BOM） |
| 規則數值 | 引用 `config.py` 的 [共用] 常數，不寫死 |
| T 與 T-1 | T = D-Plan 的交易日；T-1 = T 的前一個交易日（收盤價、淨值、持股都取 T-1 結算後） |

---

## ① 交易日（B 提供，A 使用）

```python
# trade_calendar.py
next_trade_date(now: datetime) -> date   # 依台北時間，回傳下一份 D-Plan 的交易日 T
prev_trade_date(d: date) -> date         # T 的前一個交易日（取收盤價與淨值用）
```

- `now` 沒有時區時視為台北時間。
- 例：2026-10-26（週一）光復節補假休市，所以週日 2026-10-25 20:00 → `next_trade_date` 回傳 2026-10-27；`prev_trade_date(2026-10-27)` 回傳 2026-10-23。
- 休市日來自 `trade_holidays.csv`（TWSE 休市日 OpenAPI，`python trade_calendar.py --update` 更新）。

---

## ② 價量與特徵檔（B 產出，A 讀取）

### 官方價量 `data/official/YYYY-MM-DD.csv`（檔名日期 = 資料所屬交易日）

```csv
code,market,close,trade_volume,trade_value,vwap
2330,上市,1480.0,1000000,1474080000,1474.08
```

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| code | str | 4 位代號，必須在 `universe.csv` 內 |
| market | str | `上市` 或 `上櫃` |
| close | float | 收盤價（委託換算用 T-1 的 close） |
| trade_volume | int | 成交股數 |
| trade_value | int | 成交金額（元） |
| vwap | float | 成交均價 = trade_value ÷ trade_volume（帳務以 T 日 vwap 成交） |

當日無成交的股票：仍列出，`close` 填最近一次收盤價，`trade_volume = trade_value = 0`，`vwap` 留空。（待 B 確認）

### 來源資訊 `data/official/YYYY-MM-DD.sources.json`

```json
[{"authority": "twse",
  "name": "TWSE 上市個股日收盤價量",
  "url": "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
  "content_as_of": "2026-10-26T18:30:00+08:00",
  "fetched_at": "2026-10-26T19:05:12+08:00"}]
```

- 欄位與官方 schema 的 source 相同，但**不含 `source_id`**（由 A 的組裝程式編號）。
- 上市、上櫃各一筆（`twse`、`tpex`）。

### 特徵表 `data/features/YYYY-MM-DD.csv` 與 `.sources.json`

```csv
code,date,ret_5d,ret_20d,vol_20d,ma20_gap,volume_ratio
2330,2026-10-26,0.0159,0.0354,0.1902,0.0304,0.9668
```

- 比例以小數表示；抓不到的值留空，並在 log 列出原因。
- 來源資訊格式同上；yfinance 的 authority 為 `vendor`。
- 之後新增特徵欄位時，往右加欄、不改既有欄位，通知對方即可（不算介面變更）。

---

## ③ 帳務狀態（B 產出，A 讀取）

`state/portfolio_YYYY-MM-DD.json`（檔名日期 = 結算所屬交易日，也就是下一份 D-Plan 的 T-1）

```json
{"as_of": "2026-10-26",
 "nav": 102000000.0,
 "cash": 6475000.0,
 "holdings": {"2330": 17000, "2317": 26000},
 "reconciled": true}
```

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| as_of | str | 結算日 |
| nav | float | 結算後淨值 = 現金 + Σ 股數 × 當日收盤價（股數換算用這個值） |
| cash | float | 結算後現金 |
| holdings | dict[str, int] | 代號 → 股數；股數為 0 的不列出 |
| reconciled | bool | 是否已與後台庫存明細核對 |

第一天：`as_of = 2026-10-23`、`nav = cash = 1000000000.0`、`holdings = {}`、`reconciled = true`。

---

## ④ 決策 → 委託與數字檢查（A 呼叫 B 的函式）

```python
# derive_orders.py
derive_orders(decisions, state, prev_close) -> list[dict]
project(state, orders, prev_close) -> dict
check_numbers(dplan, state, prev_close) -> list[str]
```

- `state`：介面 ③；`prev_close`：`{代號: T-1 收盤價}`，取自介面 ②。

### derive_orders

- 輸入可以直接是 D-Plan 的 `decisions`（含 `inference_refs` 等欄位），只讀 `decision_id`、`ticker`、`action`、`target_weight`，其他欄位忽略。
- 公式（官方）：`目標股數 = floor(target_weight × nav ÷ prev_close ÷ 1000) × 1000`；`委託股數 = 目標股數 − 現有股數`（正 = BUY、負 = SELL）。
- 回傳 `[{"ticker", "side", "shares", "decision_ref"}]`，`shares` 為正整數，順序與 `decisions` 相同。
- 換算結果為 0 股的決策**不產生委託**（由 `check_numbers` 回報）。
- 不檢查合規，只負責換算；合規由 `check_numbers` 判斷。

### project（委託後試算）

```json
{"cash_pct": 0.0475, "n_holdings": 25, "weights": {"2330": 0.217647, "...": 0.0}, "net_flow": 1630000.0}
```

- 用 **T-1 收盤價**、**不含手續費與證交稅** 試算，與官方 C12 的口徑相同（官方反例的預估現金 3.75% 可用此口徑重現）。
- `net_flow` = 買進金額 − 賣出金額（正 = 淨買超）。
- `cash_pct` = (cash − net_flow) ÷ nav；`weights` = 委託後股數 × prev_close ÷ nav。

### check_numbers

回傳錯誤訊息清單，空清單代表通過。檢查項目：

1. `orders` 與 `derive_orders(dplan["decisions"], ...)` 完全一致（股數、方向、decision_ref）
2. 不超賣：SELL 股數 ≤ 現有股數
3. 有決策但換算為 0 股
4. 委託後持股 20–30 檔；個股權重 ≤ `weight_cap(code)`；現金比在 0 與 25% 之間（不含 25%）
5. posture：`increase` → net_flow > 0；`reduce` → net_flow < 0；`hold` → |net_flow| ≤ 2% nav
6. 委託後現金比落在 `target_cash_pct_range` 內，且下限 ≤ 上限
7. funding_for：拿掉所有標記 funding_for 的賣出後，現金比必須低於宣告下限
8. Active Share：前 15 大持股對各主動型 ETF 前 15 大，不得低於 15%（`config.ACTIVE_SHARE_MIN`、`ACTIVE_SHARE_TOP_N`；B6 完成後加入）

B3 另外檢查（B-N3）：action 與持股相符（BUY 只能新建倉、ADD 要加碼、TRIM 保留部位、SELL_ALL 權重為 0）、
BUY／ADD 必須在 150 檔內、funding_for 只能標在 TRIM／SELL_ALL 且指向同日 BUY／ADD。
個股超限分兩種：當日有買進 → 立即報錯；漲價超限 → 讀 state 的 `overweight_days`（P-A5），滿 5 個交易日才報錯。

訊息寫成 LLM 看得懂的句子，帶出 decision_id 或代號與數字，例如：
`D1（2330）委託 SELL 3,000 股，但依官方公式應為 SELL 2,000 股`、
`posture 宣告 reduce（淨賣超），但委託淨買超 2,650,000 元`。

### 檢查分工（A 的 dplan_check 與 B 的 check_numbers 不重複）

| 檢查 | 負責 |
| --- | --- |
| 官方 schema（欄位、型別、格式、數量上限） | A `check_schema` |
| ID 連號、無前導零、同層不重複 | A `check_structure` |
| 引用存在：source_ref、basis_refs、premise_refs、inference_refs、reason_refs、decision_ref（孤兒決策） | A `check_structure` |
| 持股覆蓋（昨日每檔持股擇一出現、不重複）、續抱只能用在現有持股 | A `check_structure` |
| 檔名與 team_id、trade_date 一致；run_completed_at 不早於 run_started_at | A `check_structure` |
| 上面 ④ 的 8 項與 B-N3 的項目（含 funding_for 指向） | B `check_numbers` |

`dplan_check.check_dplan()` 依序呼叫三者，重複的訊息只留一則。

---

## ⑤ A 提供的模組（供參考，B 不需呼叫）

| 模組 | 函式 | 工作 |
| --- | --- | --- |
| `dplan_builder.py` | `renumber_ids`、`get_code_version`、`make_agent_metadata`、`dplan_filename`、`build_dplan`、`save_dplan` | A2 |
| `dplan_check.py` | `check_schema`、`check_structure`、`check_dplan`（內部呼叫 `check_numbers`） | A2 |
| `fallback_agent.py` | `build_fallback` | A3 |

---

## 共用範例情境（`tests/fixtures/contracts/`）

以官方正例（TEAM_042）反推的完整情境，兩邊的測試都用這組數字（v4.2 範例 T = 10-27、v4.3 範例 T = 10-28，數字完全相同）：

| 項目 | 值 |
| --- | --- |
| T-1 | 2026-10-26（沿用官方範例；真實交易日曆中 10/26 休市，範例只用來對數字，不用來測交易日） |
| 前日淨值 | 102,000,000 |
| 現金 | 6,475,000（6.35%） |
| 持股 | 24 檔，其中 2330 持有 17,000 股（收盤 1,480） |
| 2891 收盤 | 42.5（未持有）；2454 收盤 1,250（未持有，反例用） |

2330、2891、2454 的價格取自官方範例；其他股票的價格與特徵取自 2026-10-08 的實際執行結果（價格取到 0.5 元），**不是任何一天的真實行情**。

| 檔案 | 介面 | 負責確認 | 內容 |
| --- | --- | --- | --- |
| `official_sample.csv`、`official_sample.sources.json` | ② | B | T-1 的官方價量（26 檔）與來源 |
| `features_sample.csv`、`features_sample.sources.json` | ② | B | T-1 的特徵表與來源 |
| `portfolio_state_sample.json` | ③ | B | T-1 結算後狀態 |
| `portfolio_state_day1.json` | ③ | B | 第一天的狀態 |
| `decisions_sample.json` | ④ | A | 官方正例的 D1（2330 TRIM 0.23）、D2（2891 BUY 0.045） |
| `orders_expected.json` | ④ | A、B | 2330 SELL 2,000、2891 BUY 108,000 |
| `dplan_sample_full.json` | 全部 | A | 官方正例補齊其餘 21 檔 no_trade_decisions，應通過全部檢查 |

官方檔案放在 `tests/fixtures/official/`：`D-Plan.schema.json`（v4.3）、`D-Plan_TEAM_042_2026-10-28.json`（正例）、`D-Plan_TEAM_043_2026-10-28.json`（反例）。
舊的 v4.2 範例 `D-Plan_TEAM_04x_2026-10-27.json` 暫時保留（內容只有日期不同，也通過 v4.3 schema），B 的 `test_derive_orders.py` 改用 10-28 版後刪除。

### 預期結果（M1 整合檢查依此判定；`tests/test_m1.py`，2026-10-13 實測通過）

| 輸入（搭配 `portfolio_state_sample.json`） | 預期 |
| --- | --- |
| `dplan_sample_full.json` | `check_dplan` 回傳空清單；`project` → 現金 4.75%、25 檔、net_flow +1,630,000 |
| 官方正例（節錄版） | 只有「持股覆蓋」錯誤：21 檔昨日持股未出現在 decisions 或 no_trade_decisions |
| 官方反例 | 5 則：D3 引用不存在的 I9（A）；21 檔持股覆蓋（A，節錄造成）；D1（2330）委託 3,000 股 ≠ 公式 2,000 股（B）；宣告 reduce 但淨買超 2,650,000（B）；預估現金 3.75% 不在 [8%, 15%]（B） |

---

## 已確認事項（B 於 2026-10-09 確認）

- [x] ② 當日無成交股票的寫法（close 沿用、量值填 0、vwap 留空）
- [x] ② TPEx 來源的 url：`tpex_mainboard_daily_close_quotes`（B2 已實測）
- [x] ③ 檔名日期與 `as_of` 都用結算日（T-1）
- [x] ④ 0 股決策不產生委託、由 check_numbers 回報
- [x] ④ project 不含費用（與官方 C12 口徑一致）
- [x] 範例檔數字（②③）

## 已由官方確認

- [x] 10/26 休市，第一份 D-Plan（10/27）的收件窗為 10/26 19:30 ～ 10/27 08:55（競賽辦法 10/05 版第六節（三）；B-N1）
- [x] D-Plan 規格改為 v4.3（官方 10/12）：decisions、orders 上限 60；`target_weight` 分母為 DataPack `account.nav_tradable`

## 待官方確認

- [ ] 股數公式的計算方式：照字面用浮點數，整除時可能少 1 張（B-N2）；目前照字面公式
