"""全專案共用設定。

分成三個區塊（協作約定第 6 節）：
  [共用] 官方規則與介面路徑：數值以官方文件為準，A 維護；要改先通知 B。
  [A]    Agent 決策與 D-Plan 輸出用的常數：A 新增與修改。
  [B]    資料、特徵、股數換算與帳務用的常數：B 新增與修改。
各自只在自己的區塊新增常數；改動既有數值要先通知對方。
"""

# ======================================================================
# [共用] 官方競賽規則（來源：claude/官方_ 文件（競賽辦法 10/05 版、D-Plan v4.3）、claude/專案實作計畫.md）
# ======================================================================

TEAM_ID = "TEAM_11624"        # 主辦方配發的隊伍代號（10/19 取得；照抄，格式 ^[A-Za-z0-9_-]{1,32}$）
TIMEZONE = "Asia/Taipei"      # 所有日期與時間一律以台北時間計算

# ----- 本金與費用 -----
INITIAL_CAPITAL = 1_000_000_000   # 虛擬本金 10 億元
FEE_RATE = 0.001425               # 手續費 0.1425%，買賣皆收
SELL_TAX_RATE = 0.003             # 證交稅 0.3%，只在賣出時收
LOT_SIZE = 1000                   # 只能整股交易，委託股數須為 1000 的倍數

# ----- 投資組合限制 -----
MIN_HOLDINGS = 20                 # 每日持股檔數下限
MAX_HOLDINGS = 30                 # 每日持股檔數上限
WEIGHT_CAP_DEFAULT = 0.10         # 一般個股權重上限
WEIGHT_CAP_OVERRIDES = {"2330": 0.25}   # 個別例外：台積電上限 25%
CASH_MIN = 0.0                    # 現金不可為負
CASH_MAX = 0.25                   # 現金須「低於」25%（等於 25% 也算違規）
OVERWEIGHT_GRACE_DAYS = 5         # 因漲價超過上限有 5 個交易日寬限；因加碼超限當日即警告
ACTIVE_SHARE_MIN = 0.15           # 前 15 大與各主動型 ETF 前 15 大比較，Active Share 不得低於 15%（連續 2 日低於可取消資格）
ACTIVE_SHARE_TOP_N = 15           # 比較前幾大持股

# ----- D-Plan 宣告 -----
POSTURE_HOLD_TOLERANCE = 0.02     # posture=hold 時，|買進 − 賣出| ≤ 2% 淨值

# ----- 提交時間（台北時間）-----
SUBMIT_OPEN = "19:30"             # 前一個「日曆日」19:30 開始收件
SUBMIT_CLOSE = "08:55"            # 交易日 T 當天 08:55 截止
MAX_SUBMISSIONS_PER_DAY = 25

# ----- 介面檔案路徑（協作約定第 5 節）-----
UNIVERSE_PATH = "universe.csv"               # 官方標的池 150 檔：code,name,market,list_order
OFFICIAL_DIR = "data/official"               # ② 官方價量 YYYY-MM-DD.csv 與 .sources.json
FEATURES_DIR = "data/features"               # ② 特徵表 YYYY-MM-DD.csv 與 .sources.json
STATE_DIR = "state"                          # ③ 帳務狀態 portfolio_YYYY-MM-DD.json
OUTPUT_DIR = "output"                        # D-Plan 輸出


def weight_cap(code: str) -> float:
    """回傳該股票的權重上限（2330 為 0.25，其他為 0.10）。"""
    return WEIGHT_CAP_OVERRIDES.get(str(code), WEIGHT_CAP_DEFAULT)


# ======================================================================
# [A] Agent 決策與 D-Plan 輸出（A 維護）
# ======================================================================

SCHEMA_VERSION = "4.3"
DPLAN_SCHEMA_PATH = "tests/fixtures/official/D-Plan.schema.json"   # 官方 schema v4.3（原檔，不要修改）
MODEL_PROVIDER = "google"         # agent_metadata.model_provider；換供應商時一起改（model_version 由 llm.py 回傳）

# D-Plan 各層數量上限（官方 schema v4.3）
MAX_SOURCES = 50
MAX_OBSERVATIONS = 100
MAX_INFERENCES = 60
MAX_DECISIONS = 60
MAX_NO_TRADE_DECISIONS = 30
MAX_ORDERS = 60

LLM_MAX_REWRITES = 2              # 驗證不通過時，附錯誤訊息退回 LLM 重寫的次數上限

# 本隊自訂的安全緩衝（非官方規則，可調）：宣告與下單時離 0% / 25% 留點距離，
# 因為實際以當日均價成交，現金比會和用前日收盤價試算的結果略有偏移。
DEFAULT_CASH_RANGE = (0.02, 0.15)
CASH_DECLARE_MAX = 0.24           # 宣告的現金區間上限不超過 24%（官方須低於 25%）

# ----- A3 保底 Agent（保底 2）-----
FALLBACK_N_DAY1 = 25              # 第一天等權重買進的檔數（20–30 之間，留緩衝）
FALLBACK_CASH_TARGET_DAY1 = 0.06  # A3'：第一天目標現金（選股設計 B7；預算 = min(現金 × 0.94, 現金 − 淨值 × 6%)）
FALLBACK_CASH_TARGET = 0.05       # 現金修正（委託後現金過高）時回到的目標現金比
FALLBACK_AS_MAX_SWAPS = 10        # A3'：第一天 Active Share 預檢不足時，最多替換幾檔
INDUSTRY_MAP_PATH = "industry_map.csv"   # AI 供應鏈 103 檔與 14 個子產業（code,name,market,parent_industry,sub_industry）
ACTIVE_SHARE_INTERNAL_MIN = 0.20  # 本隊 Active Share 預檢門檻（官方 15%，留緩衝；選股設計 B6）
FALLBACK_CASH_REPAIR_ABOVE = 0.20 # 委託後預估現金高於此值時，平均加碼回到目標現金
FALLBACK_TRIM_BUFFER = 0.005      # 減碼或加碼時與個股上限保留的距離
FALLBACK_TRIM_AT_OVERWEIGHT_DAYS = 4   # 漲價超限連續達此天數就減碼（官方寬限 5 個交易日）

# ----- A4 每日流程（run_all.py）-----
DECISION_SOURCES = ("llm", "scoring", "fallback")   # 決策來源嘗試順序（A10 起加入評分引擎；llm 在 A6 前會略過）
SCORING_MODEL_VERSION = "rule-based-scoring-v3"     # 評分引擎版自報的 model_version（不使用 LLM，provider 同保底版 other）
FALLBACK_MODEL_PROVIDER = "other"           # 保底版未使用 LLM，照實自報（10/16 決定；官方抽查會用自報模型重跑）
FALLBACK_MODEL_VERSION = "rule-based-fallback"
FIRST_TRADE_DATE = "2026-10-27"             # 初賽第一個交易日；T 不晚於此日且完全沒有帳務時，以全現金起始
SETTLE_RETRIES = 2                          # ledger.settle 遇到 DataPackNotReady 時的重試次數
SETTLE_RETRY_WAIT_SEC = 120                 # 每次重試前等待的秒數
SETTLE_CATCHUP_MAX_DAYS = 5                 # 帳務斷鏈時自動補結算的交易日數上限（超過就請人工依序執行 ledger.py --date）
MORNING_BEFORE = "12:00"                    # 沒有指定 --phase 時，此時間以前視為清晨（morning）
RUN_NOT_BEFORE_CLOSE = "14:30"              # T-1 就是今天且現在早於此時間（今天還沒收盤、資料未出）→ 不執行（結束代碼 3）
RUN_HISTORY_PATH = "logs/run_history.csv"   # 每次執行的紀錄
SUBMISSIONS_PATH = "logs/submissions.csv"   # 介面 ⑤ 提交紀錄
DATAPACK_SOURCE_URL = "https://www.aicup.tw/"   # TODO：DataPack 當價格來源時的 url；確認參賽者後台網址後替換
YFINANCE_SOURCE_URL = "https://finance.yahoo.com/"   # yfinance 當價格來源時的 url（authority = vendor）

# ----- A5 事實層（observations.py）-----
OBS_RESERVED = 10                 # observations 留給市場層等其他事實的名額（個股事實最多 MAX_OBSERVATIONS − 2 − 此值）
OBS_DEFAULT_CANDIDATES = 40       # 評分引擎上線前，預設放入事實層的非持股候選股數（依標的池順序）
OBS_FEATURE_KEYS = None           # 寫進個股 values 的特徵欄位；None = 特徵表的全部欄位
OBS_STATEMENT_KEYS = ("ret_5d", "ret_20d", "vol_20d", "rsi14", "atr_pct", "avg_trade_value_20d")   # 寫進 statement 的指標
OBS_NEWS_MAX = 20                 # A5'：D-Plan 最多引用幾則新聞事實（計畫附錄 A2 的 I14；其餘只進分數）
OBS_NEWS_PER_STOCK = 2            # A5'：每檔股票的推論最多引用幾則新聞事實
NEWS_SCORES_DIR = "data/news_scores"   # B13 新聞分數 {d}.csv、{d}_items.jsonl、{d}.meta.json（P-A18，A 只讀）

# ----- 舊版相容（step2_agent.py、step3_validate.py 仍在使用；A2/A6 改寫後刪除）-----
MIN_N, MAX_N, CAP = MIN_HOLDINGS, MAX_HOLDINGS, WEIGHT_CAP_DEFAULT


# ======================================================================
# [B] 資料、特徵、股數換算與帳務（B 維護）
# ======================================================================

HISTORY_PERIOD = "3mo"            # 舊版 step1_fetch.py 使用（B5 後改用 FEATURE_HISTORY_*；step1 刪除時一併刪除）

# ----- B1 交易日曆 -----
HOLIDAYS_PATH = "trade_holidays.csv"   # 休市日清單（進 git）；來源為 TWSE 休市日 OpenAPI，執行 python trade_calendar.py --update 更新
TWSE_HOLIDAY_URL = "https://openapi.twse.com.tw/v1/holidaySchedule/holidaySchedule"

# ----- B2 官方價量 -----
TWSE_DAILY_URL = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"            # 上市個股日收盤價量（只提供最新一天）
TPEX_DAILY_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"  # 上櫃股票每日收盤行情（只提供最新一天）
FETCH_RETRIES = 3                 # 抓取失敗時的重試次數
FETCH_TIMEOUT = 30                # 每次請求的逾時秒數
FETCH_BACKOFF_SEC = 5             # 重試間隔（第 n 次等 n × 5 秒）
OFFICIAL_READY_TIME = "17:00"     # 交易日幾點後視為當天資料已公布（collect_daily 預設日期用；實際以資料日期檢查為準）
OFFICIAL_CONTENT_TIME = "13:30"   # sources 的 content_as_of：資料描述的是當日 13:30 收盤
COLLECT_LOG_PATH = "logs/collect_history.csv"   # 每次收集的執行紀錄
TWSE_MI_INDEX_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={yyyymmdd}&type=ALLBUT0999&response=json"   # 上市每日收盤行情（可指定日期）
COLLECT_BACKFILL_DAYS = 5         # 每次執行時，自動回補最近幾個交易日的缺漏（上市可回補；上櫃只能補最新一天）
TWSE_RWD_SLEEP = 3                # 連續查詢 TWSE 網站的間隔秒數（避免被封鎖）

# ----- B4 帳務 -----
DATAPACK_PATTERN = "state/datapack_{trade_date}.json"   # DataPack 存檔位置；日期 = DataPack 的 trade_date（要繳交的那一天）
RECONCILE_CASH_TOL = 1000.0       # TODO：自算與 DataPack 的現金／淨值容差（元）；官方費用取整方式確認後收緊

# ----- B5 特徵表 -----
FEATURE_HISTORY_MONTHS = 9        # 個股歷史長度（月）；MA60 斜率需要約 80 個交易日（P-A6）
FEATURE_HISTORY_PERIOD = "9mo"    # 同上，給 yfinance period 參數用
FEATURES_LOG_PATH = "logs/features_history.csv"   # 每次計算的執行紀錄

# ----- B11 市場層 -----
MARKET_DIR = "data/market"        # ② 市場層 YYYY-MM-DD.json 與 .sources.json、taiex_history.csv
MARKET_HISTORY_MONTHS = 24        # TAIEX 歷史長度（252 日波動率百分位需要約 1.5 年）

# ----- B9 籌碼 -----
CHIPS_DIR = "data/chips"          # ② 籌碼 YYYY-MM-DD.csv 與 .sources.json；每日原始資料在 daily/
TWSE_T86_URL = "https://www.twse.com.tw/rwd/zh/fund/T86?date={yyyymmdd}&selectType=ALLBUT0999&response=json"          # 上市三大法人（可指定日期）
TWSE_QFIIS_URL = "https://www.twse.com.tw/rwd/zh/fund/MI_QFIIS?date={yyyymmdd}&selectType=ALLBUT0999&response=json"  # 上市外資持股（可指定日期）
TPEX_3INSTI_URL = "https://www.tpex.org.tw/openapi/v1/tpex_3insti_daily_trading"   # 上櫃三大法人（只有最新一天；欄位已於 10/18 以 --probe 實測確認）
TPEX_HIST_BACKFILL = True         # P-A16：上櫃三大法人依日期回補（網站版查詢）；網址失效時改 False 即恢復只收當天
TPEX_3INSTI_HIST_URLS = (         # 依序試；{slash} = 2026/10/20、{roc} = 115/10/20；以 python chips.py --probe-hist 日期 實測
    "https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?type=Daily&sect=EW&date={slash}&response=json",
    "https://www.tpex.org.tw/web/stock/3insti/daily_trade/3itrade_hedge_result.php?l=zh-tw&o=json&se=EW&t=D&d={roc}",
)

# ----- B6 Active Share -----
ACTIVE_SHARE_CHECK = True         # check_numbers 第 8 項；沒有 ETF 持股資料時自動略過
ACTIVE_SHARE_RENORMALIZE = False  # TODO：官方權重口徑未確認；False = 占淨值權重（較嚴）、True = 前 15 大正規化
ACTIVE_ETF_LIST_PATH = "etf_list.csv"        # 官方主動型 ETF 列表（2026/9/11，30 檔）
ETF_HOLDINGS_DIR = "data/etf_holdings"       # 主動型 ETF 前 15 大持股；manual.csv 可手動覆蓋
MONEYDJ_HOLDINGS_URL = "https://www.moneydj.com/ETF/X/Basic/Basic0007a.xdjhtm?etfid={etf}.TW"

# ----- B8 排程、通知、備份 -----
NOTIFY_LOG_PATH = "logs/notify.log"          # 所有通知都記在這裡；.env 設 NOTIFY_WEBHOOK_URL 時另外送出（Discord／Slack）
BACKUP_SUBDIRS = ("data", "logs", "output", "state")   # 每日備份的資料夾；.env 設 BACKUP_DIR（例：Google 雲端硬碟資料夾）

# ----- B7 新聞（P-A10）-----
NEWS_DIR = "data/news"            # ② 新聞 YYYY-MM-DD.jsonl（檔名 = 抓取當天的日曆日）
NEWS_LOG_PATH = "logs/news_history.csv"      # 每次收集、每個來源的筆數與成敗
NEWS_SUMMARY_CHARS = 500          # summary 最多保留的字數（不存全文）
NEWS_DEDUP_DAYS = 3               # 最近幾天（含當天）的檔案已有的 news_id 不再寫入
NEWS_MOPS_UNIVERSE_ONLY = True    # 重大訊息只保留標的池 150 檔
NEWS_MOPS_URLS = {                # 公開資訊觀測站「每日重大訊息」OpenAPI；每個市場依序試，第一個成功的為準
    "上市": ("https://openapi.twse.com.tw/v1/opendata/t187ap04_L",),
    "上櫃": ("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O",),   # 上櫃公司每日重大訊息（10/20 依 TPEx swagger 確認）
}
NEWS_FEEDS = [                    # (來源代號, RSS／Atom 網址)；同一來源可列多個網址；網址失效時用 python news_collect.py --probe 檢查
    ("cna", "https://feeds.feedburner.com/rsscna/finance"),                      # 中央社 財經
    ("udn", "https://money.udn.com/rssfeed/news/1001/5590/5607?ch=money"),       # 經濟日報 證券
    ("yahoo_tw", "https://tw.stock.yahoo.com/rss?category=tw-market"),           # Yahoo 股市 台股動態
]
