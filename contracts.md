# 介面約定（contracts.md）

版本：v1.7（2026-10-21）｜狀態：v1.6 B 已確認（10/21）；v1.7 為 B 的 PR #17 內容（B 起草，10/21 合併），A 確認
修訂：v1.0（10/8）A 起草、B 於 10/9 確認；v1.1（10/13）修正 ① 日期範例（B-N1）、寫明 A／B 檢查分工（B-N3）、M1 預期結果改為實測結果；
v1.2（10/14）③ 改以 DataPack 為準並列出選填欄位（P-A12、P-A5、B4）、新增 ⑤ 提交紀錄（P-A1）、⑥ B 的流程函式（P-A2）、⑦ run_all 命令列（P-A3）、② 已接受的擴充（P-A4、P-A6、P-A7、P-A8、P-A13）、帳務範例檔、刪除 10-27 舊範例的說明（B-N7）；
v1.3（10/16）A4 實作：⑤ 已上線、⑥ `features.build` 已實作並寫明 run_all 的呼叫方式、⑦ 新增 `--offline` 與 phase 預設、決策來源介面；② 刪除已確認的「待 B 確認」（B 的 A3 審查建議）；
v1.4（10/18）B 的 PR #9 合併後補寫：② 上市價量改用 MI_INDEX（可指定日期、自動回補 5 日）、特徵表完整 27 欄（含 P-A14 的 4 欄）、籌碼（P-A8，B9）與市場層（P-A4 縮小版，B11）的格式、撤回基本面（P-A7，策略 v3）、新聞 `data/news/`（P-A10，提議中）；⑥ 新增 `market.build`、`chips.build`
v1.5（10/20）B7：② 新聞改為已接受並補實作說明（來源、MOPS 網址格式、去重、排程）；⑥ 新增 `news_collect.build`；② 特徵加 P-A15 的 4 欄（B5''）、補 A-N27 定義；籌碼加上櫃依日期回補（P-A16）
v1.6（10/21）⑦ 新增結束代碼 3（時段保護：T-1 就是今天且早於 `config.RUN_NOT_BEFORE_CLOSE`，不執行）
v1.7（10/21）B12–B16（PR #17）：② 特徵 35 欄（P-A17）、特徵與市場層缺當天時改用官方資料補（A-N32）、籌碼成交量官方優先、新聞分數 `data/news_scores/`（P-A18）、除權息 `data/corp_actions/`（B-N24）；④ `strategy_check.check`（P-A19）；⑥ `news_scoring.build`、`corp_actions.build`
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

當日無成交的股票：仍列出，`close` 填最近一次收盤價，`trade_volume = trade_value = 0`，`vwap` 留空。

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

- 比例以小數表示；抓不到或歷史不足的值留空（不寫 NaN），並在 `logs/features_history.csv` 列出原因。
- 來源資訊格式同上；yfinance 的 authority 為 `vendor`。價格用還原權值價，只用於指標；委託與帳務一律用官方價量。
- 之後新增特徵欄位時，往右加欄、不改既有欄位，通知對方即可（不算介面變更）。

完整欄位（v1.5 時 31 欄；定義以 `features.py` 開頭說明為準）：

| 群組 | 欄位 |
| --- | --- |
| 原有（C1） | `code, date, ret_5d, ret_20d, vol_20d, ma20_gap, volume_ratio` |
| P-A6（B5） | `ma5, ma20, ma60, ma60_slope_20d, macd_dif, macd_dea, macd_hist, macd_hist_5d_ago, rsi14, plus_di, minus_di, adx14, atr14, atr_pct, chg_1d, gap_flag, avg_trade_value_20d, high_60d` |
| P-A14（B5'，策略 v3） | `mdd_20d`（20 日最大回撤，≤ 0）、`beta_60d`（60 日日報酬對 TAIEX）、`below_ma60_days`（連續收盤 < MA60 天數）、`trade_days_20d`（近 20 個大盤交易日有成交的天數） |
| P-A15（B5''） | `close_pos`（收盤位置 =（收盤 − 最低）÷（最高 − 最低），用官方 T-1 OHLC；最高 = 最低時 0.5；官方沒有該股時用 yfinance K 棒）、`ma10`、`up_streak_days`（連續收盤 > 前收的天數，今天沒漲 = 0）、`up_streak_ret`（該段累積報酬 = close ÷ 上漲前一天 close − 1；天數 0 時為 0） |

- MACD(12, 26, 9)，HIST = DIF − DEA（未乘 2）；RSI、ATR、DMI／ADX 用 Wilder 平滑。
- 定義補充（A-N27）：
  - `volume_ratio` = 近 5 日均量 ÷ 近 20 日均量，分子、分母都**包含計算日當天**。
  - `high_60d` = 近 60 個交易日（含當天）的最高「**最高價**」（還原權值），不是最高收盤價。
  - Wilder 平滑 = `ewm(alpha=1/14, adjust=False)`，以第一筆資料為起點遞迴（不是前 14 筆簡單平均起算）；歷史少於 30 根（RSI、DI、ATR）或 45 根（ADX）時留空，避開起點影響。與看盤軟體（SMA 起算）在歷史很長時差異可忽略。
- 還原比例 = Adj Close ÷ Close；最新一根 Adj Close 缺漏時沿用前一天的比例（A-N18 修正）。

### 籌碼 `data/chips/YYYY-MM-DD.csv` 與 `.sources.json`（P-A8，B9）

```csv
code,date,foreign_net_5d,foreign_net_20d,trust_net_5d,trust_net_20d,dealer_net_5d,dealer_net_20d,volume_5d,volume_20d,foreign_hold_pct,foreign_hold_pct_20d_ago,days_5d,days_20d
```

| 欄位 | 說明 |
| --- | --- |
| `foreign_net_5d`、`foreign_net_20d` | 外資（不含外資自營商）買賣超股數，近 5／20 個交易日加總（股，正 = 買超） |
| `trust_net_*`、`dealer_net_*` | 投信、自營商（**自行買賣＋避險合計**；上市取 T86「自營商買賣超股數」、上櫃取「自營商合計」），同上 |
| `volume_5d`、`volume_20d` | 同期成交股數加總（yfinance 未還原成交量） |
| `foreign_hold_pct`、`foreign_hold_pct_20d_ago` | 外資及陸資持股比率（小數）；**只有上市**，上櫃留空 |
| `days_5d`、`days_20d` | 實際有籌碼資料的天數；上櫃只能從開始收集那天累積，讀取端要依天數判斷資料是否足夠 |

- 每日原始資料 `data/chips/daily/YYYY-MM-DD.csv`（`code, market, foreign_net, trust_net, dealer_net, foreign_hold_pct`）。
- 來源：上市 TWSE T86（可指定日期，自動回補 20 日）＋ MI_QFIIS；上櫃 TPEx OpenAPI（最新一天；欄位 10/18 已實測）＋ TPEx 網站版依日期查詢（P-A16，自動回補 20 日缺的上櫃日；網址 `config.TPEX_3INSTI_HIST_URLS`，失效時第一天失敗就停、維持只收當天）。sources 各一筆（`twse`、`tpex`）。

### 市場層 `data/market/YYYY-MM-DD.json`、`.sources.json` 與 `taiex_history.csv`（P-A4 縮小版，B11）

```json
{"taiex_close": 23412.5, "taiex_chg_1d": -0.0062, "taiex_ret_5d": 0.012, "taiex_ret_20d": 0.034,
 "taiex_ma20": 23050.1, "taiex_ma20_gap": 0.0157, "taiex_vol_20d": 0.18, "taiex_vol_pct_252": 0.64,
 "nasdaq_ret_1d": 0.004, "sox_ret_1d": -0.011, "us_date": "2026-10-23"}
```

（上例數字只示意格式，不是實際行情。）

- 必要欄位：`taiex_*`（TAIEX 收盤、當日漲跌幅、5／20 日報酬、MA20 與乖離、20 日年化波動率、該波動率在近 252 個交易日的百分位 0–1）。
- 選用欄位：`nasdaq_ret_1d`、`sox_ret_1d` 與其美股日期 `us_date`（d 當天或之前最近一個美股收盤）；只用於 regime 標籤。台指期夜盤不收（v3 縮小）。
- `data/market/taiex_history.csv`：TAIEX 日線（`date, close`），供 `beta_60d` 與 A 的產業相對強弱使用；每次執行整檔覆寫。
- 來源 yfinance（`^TWII`、`^IXIC`、`^SOX`），authority `vendor`。TAIEX 最新日不是 d → `market.StaleDataError`。

### 新聞 `data/news/YYYY-MM-DD.jsonl`（P-A10，已接受；B7 `news_collect.py` 實作）

只描述「收到的新聞」，不含任何評分欄位（評分在 A 的 `data/news_scores/`，策略組改評分方式不影響收集格式）。

- 檔名日期 = 抓取當天的日曆日（台北時間）；一行一則 JSON，同一天多次抓取往後附加；讀取端依 `published_at` 篩選時間範圍。
- 每則欄位：

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| `news_id` | str | 穩定 ID：`<source>:<url 的 sha1 前 12 碼>`；重抓同一則 ID 不變 |
| `source` | str | 來源代號：`mops`、`cna`、`udn`、`yahoo_tw`…（清單寫在 `config.py` [B]） |
| `authority` | str | D-Plan 的 authority：MOPS 為 `mops`，媒體為 `media` |
| `title` | str | 標題 |
| `url` | str | 原文網址 |
| `archive_url` | str \| null | web.archive.org 存檔網址；沒有存檔為 null（只有被 D-Plan 引用的才需要存檔） |
| `published_at` | str | 發布時間（`2026-10-23T14:05:00+08:00`）；來源沒有時間時填當天 00:00 並在 `notes` 註明 |
| `fetched_at` | str | 抓取時間 |
| `codes` | list[str] | B 依標題與內文比對出的相關代號（只限官方 150 檔；比對規則：代號或公司簡稱出現）；可為空 |
| `summary` | str | 內文摘要或前 500 字（不存全文，避免著作權與檔案過大） |
| `dup_of` | str \| null | 完全重複（同標題同內文）時指向第一則的 `news_id`；同事件不同報導的分群由 A 做 |
| `category` | str \| null | MOPS 的訊息類別（例：重大訊息、澄清報導）；媒體為 null |
| `notes` | list[str] | 解析時的提醒 |

- B7 實作補充（v1.5）：
  - 來源：`mops`（TWSE、TPEx「每日重大訊息」OpenAPI，只保留標的池 150 檔）、`cna`（中央社）、`udn`（經濟日報）、`yahoo_tw`（Yahoo 股市），網址在 `config.NEWS_MOPS_URLS`、`config.NEWS_FEEDS`。
  - MOPS 的 OpenAPI 沒有單則網址：`url` = API 網址加 `#代號-YYYYMMDD-HHMMSS-主旨雜湊6碼`（每則唯一、重抓不變）；`title` = `代號 簡稱：主旨`；`notes` 記符合條款與事實發生日；主旨含「澄清」時 `category` 為 `澄清報導`，其餘為 `重大訊息`。
  - 最近 `config.NEWS_DEDUP_DAYS`（3）天檔案已有的 `news_id` 不再寫入，所以同一則新聞只會出現在第一次抓到那天的檔案。
  - 排程：`scripts/collect_daily.bat`（19:10、07:30）每次收集一次；執行紀錄在 `logs/news_history.csv`。
- 來源資訊不另存 `.sources.json`：每則新聞本身就是 D-Plan 的一筆 source（`authority`、`url`、`archive_url`、`published_at`、`content_as_of = published_at`、`fetched_at`）。
- 撤回：基本面 `data/fundamentals/`（P-A7）隨策略 v3 取消（B10 取消）。

**上市價量改用 MI_INDEX**（B-N14，v1.4）：上市改抓 TWSE `MI_INDEX?date=YYYYMMDD`（可指定日期、收盤後即有），失敗再退回 STOCK_DAY_ALL；sources 的 `url` 寫實際使用的網址（含日期），authority 仍為 `twse`、名稱不變。`python collect_daily.py`（不帶日期）會先回補最近 `config.COLLECT_BACKFILL_DAYS`（5）個交易日中檔案不存在或缺股票的日期（**只能補上市**），再收最新一天；`collect(d)` 只收指定日。上櫃 OpenAPI 只有最新一天，漏收無法回補。

A 換算股數需要 T-1 收盤價時，仍依序使用官方價量 → DataPack `holdings[].close_price`（只有持股）→ yfinance 未還原收盤價，並在執行紀錄標明來源（MI_INDEX 上線後 yfinance 應很少用到）。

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
| reconciled | bool | 是否已與官方結算核對（以 DataPack 產出時為 true；只有自算帳務時為 false） |

第一天：`as_of = 2026-10-23`、`nav = cash = 1000000000.0`、`holdings = {}`、`reconciled = true`。

**以 DataPack 為準**（P-A12，B4 實作）：`nav` = `account.nav_tradable`（v4.3 規定的權重分母）、`cash` = `account.cash`、
`holdings` = `holdings[].shares > 0`（不含應收配股）。DataPack 存成 `state/datapack_<DataPack 的 trade_date>.json`
（例：10/27 晚上下載、trade_date 10/28 → `datapack_2026-10-28.json`）。`account` 為 null（`missing` 含 `prev_settlement`）時不產出 ③，
`ledger` 會 raise `DataPackNotReady`。

選填欄位（往後加，讀取端不可假設一定存在）：

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| source | str | `datapack` 或 `self`（自算帳務） |
| trade_date | str | DataPack 的 trade_date（下一份 D-Plan 的 T） |
| prev_outcome | str | 前一交易日委託結果：`none`／`unknown`／`voided`／`executed` |
| excluded_codes | list[str] | 前一交易日被排除、未成交的代號 |
| void_reasons | list[str] | 前一交易日整批作廢的原因 |
| receivable_shares | dict[str, int] | 應收配股（不含在 holdings） |
| violations、notices | int | DataPack 的合規紀錄天數 |
| missing | list[str] | DataPack 缺少的資料源 |
| close | dict[str, float] | DataPack 的持股收盤價 |
| self_check | — | 自算帳務的核對結果 |
| overweight_days | dict[str, int] | 連續超過個股上限的交易日數（P-A5），未超限歸零 |

---

## ④ 決策 → 委託與數字檢查（A 呼叫 B 的函式）

```python
# derive_orders.py
derive_orders(decisions, state, prev_close) -> list[dict]
project(state, orders, prev_close) -> dict
check_numbers(dplan, state, prev_close) -> list[str]

# active_share.py（B6，P-A11）
active_share(weights) -> tuple[float, str]       # (對 30 檔主動型 ETF 的最小 Active Share, 該 ETF 代號)
active_share_all(weights) -> dict[str, float]    # 每檔 ETF 的 Active Share
check(weights) -> list[str]                      # 低於官方門檻 15% 時回傳錯誤訊息
```

- `weights`：`{代號: 占淨值權重}`，例如 `project(state, orders, prev_close)["weights"]`；兩邊各取前 15 大（`config.ACTIVE_SHARE_TOP_N`），公式 ½ × Σ\|W 本隊 − W ETF\|。
- 權重口徑 `config.ACTIVE_SHARE_RENORMALIZE = False`（占淨值，較嚴；待官方確認）。ETF 持股來自 `data/etf_holdings/`（MoneyDJ 月資料，`active_share.py --update`）；沒有持股資料時 `check_numbers` 第 8 項略過（`config.ACTIVE_SHARE_CHECK`）。
- 內部門檻（A 的配置預檢用 20%）由 A 端判斷，B 的 `check` 只用官方 15%（B-N18）。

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
8. Active Share：前 15 大持股對各主動型 ETF 前 15 大，不得低於 15%（`config.ACTIVE_SHARE_MIN`、`ACTIVE_SHARE_TOP_N`；B6 已接上；沒有 ETF 持股資料時略過）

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

## ⑤ 提交紀錄（A 產生，B 的帳務讀取；P-A1）

`logs/submissions.csv`（A4 已實作，`run_all.record_submission`）：

```csv
trade_date,file,sha256,kind,generated_at,submitted_at,status
2026-10-27,output/D-Plan_TEAM_000_2026-10-27.json,sha256:…,fallback,2026-10-26T19:31:05+08:00,,generated
```

- `kind`：產生這份 D-Plan 的決策來源（`llm`、`scoring`、`fallback`）。
- `status`：`generated` → `submitted` → `accepted`／`warned`／`rejected`；產生時由 A 寫入，提交與結果由提交步驟或輪值人更新。
- 每次產出（含清晨重算後同檔名重新產出）都附加一列；同一個 `file` 有多列時以最後一列為準。清晨重算股數不變時不新增列。
- 帳務以 DataPack 的 `prev_day_orders` 判斷前日是否成交；⑤ 只作為本隊的提交紀錄。自算帳務的委託：`ledger.load_submitted_orders(d)` 讀 ⑤ 中 d 日最後一列非 `rejected` 的檔案，沒有紀錄才退回 `output/*_<日期>.json`（B-N20）。

---

## ⑥ B 的流程函式（A 的 run_all 呼叫；P-A2）

```python
collect_daily.collect(d: date) -> dict    # B2：收集 d 日官方價量
ledger.settle(d: date) -> dict            # B4：d = 結算日（下一份 D-Plan 的 T-1），寫出 state/portfolio_d.json
features.build(d: date) -> dict           # B5：d 日特徵表（已實作；失敗 raise StaleDataError 等）
market.build(d: date) -> dict             # B11：d 日市場層（失敗 raise market.StaleDataError 等）
chips.build(d: date) -> dict              # B9：d 日籌碼（自動回補上市 20 日；上櫃欄位對不上時 raise）
news_collect.build(d: date | None = None) -> dict   # B7：收集一次新聞並附加到 data/news/<d>.jsonl（d = 抓取日，預設今天）
```

- 回傳都含 `{"ok": bool, "missing": [...], "files": [路徑], "notes": [訊息]}`；`collect` 另有 `n_total`，`settle` 另有 `state`（介面 ③）。
- `ok = false` 表示有缺漏但已存檔，run_all 照常繼續並記錄；無法繼續的錯誤一律 raise，由 run_all 捕捉後改走保底。
- `ledger.settle`：以 DataPack 為準並自算核對；DataPack 不存在時改用自算（`source = self`、`reconciled = false`）；
  `DataPackNotReady` 時 run_all 稍後重試，仍不行改用前一份 ③ 並只交保底版。
- `news_collect.build`：`ok = false` 表示有來源失敗（`missing` 例：`["mops:上櫃", "cna"]`），其他來源照常寫入；另回傳 `n_new`、`n_total`。
- `market.build`、`chips.build`、`news_collect.build` 目前由 B 的排程（`scripts/collect_daily.bat`，19:10、07:30）執行，run_all 只讀檔；A8 時 run_all 步驟 ③ 也會呼叫（失敗只記錄，A-N20）。
- run_all 的實際呼叫（A4）：
  - `collect(T-1)`、`features.build(T-1)` 失敗只記錄，流程繼續（價格改用其他來源；需要特徵的決策來源改走下一個）。
  - `settle(T-1)` 遇到 `DataPackNotReady` 時重試 `config.SETTLE_RETRIES` 次（間隔 `SETTLE_RETRY_WAIT_SEC` 秒）；
    仍不行就以 `settle(T-1, datapack=<不存在的路徑>)` 改用自算帳務（`source = self`）。
    再不行才用 T 以前最新一份 ③，且只交保底版；該份 ③ 沒有持股時不產出（避免重複建倉）。
  - 完全沒有任何 ③、且 T 不晚於 `config.FIRST_TRADE_DATE` 時（試運行第一天），run_all 以全現金寫出
    `state/portfolio_<T-1>.json`（`source = initial`、`reconciled = false`），讓隔天的自算帳務能接續。

---

## ⑦ run_all 命令列與結束代碼（A 提供，B8 排程使用；P-A3）

```
python run_all.py [--phase evening|morning] [--now YYYY-MM-DDTHH:MM] [--no-submit] [--offline]
```

| 結束代碼 | 意思 |
| --- | --- |
| 0 | 主要決策來源（LLM 或評分引擎）的 D-Plan 通過檢查並存檔 |
| 2 | 改交保底版 D-Plan |
| 1 | 沒有產出 D-Plan |
| 3 | 時段不對、這次不執行：T-1 就是今天且早於 `config.RUN_NOT_BEFORE_CLOSE`（14:30）（例：清晨排程錯過 08:55 才補跑）；只寫 run_history，不產出 |

- `--phase` 不指定時，`config.MORNING_BEFORE`（12:00）以前為 morning，否則為 evening。T 一律由 `trade_calendar.next_trade_date(now)` 決定。
- `--now` 用於以過去日期模擬（M2）；`--no-submit` 只產出不提交（提交步驟尚未實作，目前都只產出）；
  `--offline` 不連網，略過官方價量收集、特徵表與 yfinance，只用已存在的檔案。
- morning：重新收集 T-1 官方價量並結算，用新價格換算昨晚 D-Plan 的股數；相同 → 保留原檔（不新增 ⑤）；
  不同 → 同檔名重新產出並新增 ⑤ 一列（需要重繳）；昨晚的檔案不存在或不再通過檢查 → 重新跑決策來源。
- 每次執行在 `logs/run_history.csv` 附加一列（步驟結果、狀態來源、價格來源、決策來源嘗試紀錄、結束代碼、notes）。
- B8 排程：晚上 19:30 後與清晨各執行一次；結束代碼 2 發警告通知、1 發緊急通知、3 發一般通知（A-N34，10/21 新增）。

---

## 附錄：A 提供的模組（供參考，B 不需呼叫）

| 模組 | 函式 | 工作 |
| --- | --- | --- |
| `dplan_builder.py` | `renumber_ids`、`get_code_version`、`make_agent_metadata`、`dplan_filename`、`build_dplan`、`save_dplan` | A2 |
| `dplan_check.py` | `check_schema`、`check_structure`、`check_dplan`（內部呼叫 `check_numbers`） | A2 |
| `fallback_agent.py` | `build_fallback`（保底 2：第一天等權重、之後全數續抱並做合規修正） | A3 |

決策來源（保底、評分引擎、LLM）都回傳同一個格式，再經過同一個出口 `derive_orders` → `build_dplan` → `check_dplan`
（`run_all.assemble`）。決策來源的函式為 `decide(run, feedback) -> dict`，嘗試順序為 `config.DECISION_SOURCES`，
詳見 `run_all.py` 開頭說明；回傳值可另外帶 `model_provider`、`model_version`、token 數，寫進 `agent_metadata`
（保底版為 `other`／`rule-based-fallback`）：

```python
{"agent": "fallback", "mode": "day1" | "hold",
 "sources": [...], "observations": [...], "market_view": {...},
 "inferences": [...], "decisions": [...], "no_trade_decisions": [...],
 "notes": [...]}        # 不含 orders；ID 用暫時代號，由 build_dplan 重新編號
```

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
| `official_T_sample.csv` | ② | B | T（10/27）的官方價量（含均價），帳務成交用 |
| `datapack_sample.json` | ③ | B | 10/27 成交後的 DataPack（trade_date 10/28） |
| `portfolio_state_expected.json` | ③ | B | 上一列 DataPack 的預期 ③：淨值 102,149,065、現金 4,790,065（4.69%）、25 檔（M2 判定依據） |
| `datapack_day1.json`、`datapack_not_ready.json` | ③ | B | 第一天、結算尚未產生（規格書 3.2 的兩種 null 情形） |

官方檔案放在 `tests/fixtures/official/`：`D-Plan.schema.json`（v4.3）、`D-Plan_TEAM_042_2026-10-28.json`（正例）、`D-Plan_TEAM_043_2026-10-28.json`（反例）。
v4.2 舊範例（10-27 版）已於 B4 PR 刪除（A-N10）。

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
- [ ] 手續費、證交稅是否取整（無條件捨去到元？）、有無最低手續費（B-N9）；確認後收緊 `config.RECONCILE_CASH_TOL`
- [ ] DataPack 能否用程式下載
