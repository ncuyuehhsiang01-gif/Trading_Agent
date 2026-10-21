"""B2：官方價量抓取與解析（介面 ② 的資料來源）。

只負責「抓」與「整理」，不寫檔；寫檔與每日流程在 collect_daily.py。

來源：
    上市 TWSE  優先：每日收盤行情 MI_INDEX（可指定日期，收盤後即有資料，也能回補過去的交易日）
               https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date=YYYYMMDD&type=ALLBUT0999&response=json
               備援：https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL（只有最新一天，且更新較晚）
               欄位 Date, Code, ClosingPrice, TradeVolume, TradeValue, ...
    上櫃 TPEx  https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes（只有最新一天，必須每天收集）
               欄位 Date, SecuritiesCompanyCode, Close, TradingShares, TransactionAmount, ...
日期為民國格式（1151008 = 2026-10-08）；無成交時價格欄位是 "--" 或 " ---"。

輸出列格式（contracts.md ②）：code, market, close, trade_volume, trade_value, vwap
    vwap = trade_value ÷ trade_volume（帳務以 T 日 vwap 成交）
    當日無成交：close 沿用前一日收盤、trade_volume = trade_value = 0、vwap 留空
"""
from __future__ import annotations

import sys
import time
from datetime import date, datetime

import config
from trade_calendar import TZ, now_taipei

COLUMNS = ["code", "market", "close", "trade_volume", "trade_value", "vwap", "open", "high", "low"]   # open／high／low：P-A13（往右加欄）


class StaleDataError(RuntimeError):
    """API 回傳的資料日期不是我們要的那一天（例如當天資料還沒更新）。"""


# ----------------------------------------------------------------------
# 抓取（需要網路）
# ----------------------------------------------------------------------

def _get_json(url: str) -> list[dict]:
    """GET 並解析 JSON；失敗時重試 config.FETCH_RETRIES 次。"""
    import requests

    last = None
    for i in range(config.FETCH_RETRIES):
        try:
            r = requests.get(url, timeout=config.FETCH_TIMEOUT, headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            data = r.json()
            if not isinstance(data, list) or not data:
                raise ValueError(f"回傳內容不是非空的清單：{str(data)[:200]}")
            return data
        except Exception as e:          # 網路錯誤、HTTP 錯誤、JSON 錯誤都重試
            last = e
            time.sleep(config.FETCH_BACKOFF_SEC * (i + 1))
    raise RuntimeError(f"抓取失敗（已重試 {config.FETCH_RETRIES} 次）：{url}：{last}")


def _get_any(url: str) -> dict | list:
    """GET JSON（不限格式）；失敗重試。"""
    import requests

    last = None
    for i in range(config.FETCH_RETRIES):
        try:
            r = requests.get(url, timeout=config.FETCH_TIMEOUT, headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            return r.json()
        except Exception as e:
            last = e
            time.sleep(config.FETCH_BACKOFF_SEC * (i + 1))
    raise RuntimeError(f"抓取失敗（已重試 {config.FETCH_RETRIES} 次）：{url}：{last}")


class FetchTimeout(TimeoutError):
    """外部下載（yfinance 等）超過時間上限。"""


TIMED_OUT = False   # 有任何 run_with_timeout 逾時 → 背景執行緒可能還卡著，程式結束時要強制離開（force_exit）


def run_with_timeout(fn, seconds: float, *args, what: str = "下載", **kwargs):
    """在背景執行緒執行 fn，超過 seconds 秒就 raise FetchTimeout（10/20 晚上 yfinance 卡住整個收集排程）。

    逾時的執行緒無法被中止，只能讓它在背景繼續；設定 TIMED_OUT，main 結束時呼叫 force_exit 避免程式結束不了。
    """
    import threading

    box: dict = {}

    def target():
        try:
            box["v"] = fn(*args, **kwargs)
        except BaseException as e:          # noqa: BLE001 — 原樣轉回呼叫端
            box["e"] = e

    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(seconds)
    if t.is_alive():
        global TIMED_OUT
        TIMED_OUT = True
        raise FetchTimeout(f"{what}超過 {seconds:.0f} 秒沒有回應，放棄這次{what}")
    if "e" in box:
        raise box["e"]
    return box.get("v")


def force_exit(code: int) -> int:
    """有下載逾時時，印完訊息後直接結束程式（背景卡住的執行緒會讓正常結束卡住）；否則回傳 code。"""
    if TIMED_OUT:
        import os
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)
    return code


def twse_mi_index_url(d: date) -> str:
    return config.TWSE_MI_INDEX_URL.format(yyyymmdd=d.strftime("%Y%m%d"))


def parse_mi_index(js: dict, d: date) -> list[dict]:
    """TWSE MI_INDEX 回應 → STOCK_DAY_ALL 格式的紀錄（讓後面的解析共用）。

    找 fields 含「證券代號」與「收盤價」的表格；查無資料（假日、日期未到）時 raise StaleDataError。
    """
    tables = js.get("tables") or []
    if not tables and js.get("fields") and js.get("data"):        # 舊版格式
        tables = [{"fields": js["fields"], "data": js["data"]}]
    for t in tables:
        f = t.get("fields") or []
        if "證券代號" in f and "收盤價" in f and t.get("data"):
            ix = {name: i for i, name in enumerate(f)}
            roc = f"{d.year - 1911}{d:%m%d}"
            out = []
            for row in t["data"]:
                g = lambda k: row[ix[k]] if k in ix and ix[k] < len(row) else None
                out.append({"Date": roc, "Code": str(g("證券代號")).strip(),
                            "TradeVolume": g("成交股數"), "TradeValue": g("成交金額"),
                            "OpeningPrice": g("開盤價"), "HighestPrice": g("最高價"),
                            "LowestPrice": g("最低價"), "ClosingPrice": g("收盤價")})
            return out
    raise StaleDataError(f"TWSE MI_INDEX 沒有 {d} 的個股收盤行情（stat = {js.get('stat')!r}；可能是假日或尚未公布）")


def fetch_twse_by_date(d: date) -> tuple[list[dict], str]:
    url = twse_mi_index_url(d)
    return parse_mi_index(_get_any(url), d), url


def fetch_all(d: date | None = None) -> dict:
    """抓上市與上櫃，回傳原始資料、抓取時間與實際使用的網址（供存檔與 sources 使用）。

    d 有值時上市優先用 MI_INDEX 抓該日；失敗再改用 STOCK_DAY_ALL（最新一天）。
    """
    twse, twse_url, note = None, config.TWSE_DAILY_URL, ""
    if d is not None:
        try:
            twse, twse_url = fetch_twse_by_date(d)
        except Exception as e:
            note = f"TWSE MI_INDEX 失敗，改用 STOCK_DAY_ALL：{e}"
    if twse is None:
        twse = _get_json(config.TWSE_DAILY_URL)
    twse_at = now_taipei()
    tpex = _get_json(config.TPEX_DAILY_URL)
    tpex_at = now_taipei()
    return {"twse": twse, "twse_fetched_at": twse_at, "twse_url": twse_url,
            "tpex": tpex, "tpex_fetched_at": tpex_at, "note": note}


# ----------------------------------------------------------------------
# 解析（純函式，不需網路，可測試）
# ----------------------------------------------------------------------

def roc_to_date(s: str) -> date:
    """民國日期 1151008 → 2026-10-08。"""
    s = str(s).strip()
    return date(int(s[:-4]) + 1911, int(s[-4:-2]), int(s[-2:]))


def to_number(v) -> float | None:
    """'1,480.00' → 1480.0；'', '--', '---', 'X' 等非數字 → None。"""
    if v is None:
        return None
    s = str(v).replace(",", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


# 兩個交易所的欄位名稱對照到我們的格式
_FIELDS = {
    "twse": {"code": "Code", "date": "Date", "close": "ClosingPrice",
             "volume": "TradeVolume", "value": "TradeValue",
             "open": "OpeningPrice", "high": "HighestPrice", "low": "LowestPrice"},
    "tpex": {"code": "SecuritiesCompanyCode", "date": "Date", "close": "Close",
             "volume": "TradingShares", "value": "TransactionAmount",
             "open": "Open", "high": "High", "low": "Low"},
}


def parse_records(records: list[dict], source: str) -> dict[str, dict]:
    """把原始資料整理成 {代號: {date, close, trade_volume, trade_value}}。"""
    f = _FIELDS[source]
    out = {}
    for r in records:
        code = str(r.get(f["code"], "")).strip()
        if not code:
            continue
        vol = to_number(r.get(f["volume"])) or 0
        val = to_number(r.get(f["value"])) or 0
        out[code] = {
            "date": roc_to_date(r[f["date"]]) if r.get(f["date"]) else None,
            "close": to_number(r.get(f["close"])),
            "trade_volume": int(vol),
            "trade_value": int(val),
            "open": to_number(r.get(f["open"])),
            "high": to_number(r.get(f["high"])),
            "low": to_number(r.get(f["low"])),
        }
    return out


def market_dates(universe: list[dict], twse: dict, tpex: dict) -> dict[str, date | None]:
    """上市、上櫃各自的資料日期（標的池內多數股票的日期）；沒有資料為 None。"""
    from collections import Counter
    out = {}
    for market, src in (("上市", twse), ("上櫃", tpex)):
        cnt = Counter(src[u["code"]]["date"] for u in universe
                      if u["market"] == market and u["code"] in src and src[u["code"]]["date"])
        out[market] = cnt.most_common(1)[0][0] if cnt else None
    return out


def build_rows(d: date, universe: list[dict], twse: dict, tpex: dict,
               prev_close: dict[str, float] | None = None) -> tuple[list[dict], list[str], list[str]]:
    """組出 d 日 150 檔的價量列。

    universe：[{code, market}]；twse / tpex：parse_records 的結果；
    prev_close：前一交易日收盤（無成交時沿用）。
    回傳（列, 缺資料的代號, 提醒訊息）。資料日期不是 d 時丟出 StaleDataError。
    """
    prev_close = prev_close or {}
    rows, missing, notes = [], [], []

    # 1. 檢查資料日期：上市、上櫃各自以「多數股票的日期」判斷是否為 d 日資料。
    #    - 某個市場整批還不是 d 日（例如 TWSE 比 TPEx 晚更新）→ 該市場的股票列為 missing，其他照收；
    #      兩個市場都不是 d 日 → raise StaleDataError，什麼都不寫
    #    - 個別股票日期不是 d（例如當日暫停交易）→ 視為當日無成交
    dates = market_dates(universe, twse, tpex)
    stale_markets = {m for m, x in dates.items() if x is not None and x != d}
    if stale_markets and len(stale_markets) == len([x for x in dates.values() if x is not None]):
        raise StaleDataError(
            "API 資料日期為 " + "、".join(f"{m} {dates[m]}" for m in sorted(stale_markets))
            + f"，不是要收集的 {d}；可能當天資料尚未更新，請稍後重跑。")
    for m in sorted(stale_markets):
        notes.append(f"{m} API 目前是 {dates[m]} 的資料，尚未更新到 {d}；{m}股票先列為缺資料，稍後重跑會補上")
    stale = {u["code"] for u in universe
             if u["market"] not in stale_markets
             and (rec := (twse if u["market"] == "上市" else tpex).get(u["code"]))
             and rec["date"] and rec["date"] != d}

    # 2. 逐檔組出列
    for u in universe:
        code, market = u["code"], u["market"]
        if market in stale_markets:
            missing.append(code)
            continue
        rec = (twse if market == "上市" else tpex).get(code)
        if rec is None:
            missing.append(code)
            notes.append(f"{code}：{market}資料中找不到這檔股票")
            continue
        vol, val, close = rec["trade_volume"], rec["trade_value"], rec["close"]
        if code in stale:                      # API 留著舊日期的資料，不能當成 d 日成交
            notes.append(f"{code}：API 資料日期為 {rec['date']}，視為 {d} 當日無成交，收盤價沿用該筆資料")
            vol = 0
        if vol > 0 and close is not None:
            vwap = round(val / vol, 4)
        else:                                  # 當日無成交
            vol = val = 0
            vwap = None
            if close is None:
                close = prev_close.get(code)
            notes.append(f"{code}：當日無成交，收盤價沿用前一日（{close}）")
            if close is None:
                missing.append(code)
                notes.append(f"{code}：無成交且沒有前一日收盤價")
        ohlc = ({k: rec.get(k) for k in ("open", "high", "low")} if vwap is not None
                else {"open": None, "high": None, "low": None})
        rows.append({"code": code, "market": market, "close": close,
                     "trade_volume": vol, "trade_value": val, "vwap": vwap, **ohlc})
    return rows, missing, notes


def build_sources(d: date, twse_fetched_at: datetime, tpex_fetched_at: datetime,
                  twse_url: str | None = None) -> list[dict]:
    """介面 ② 的 .sources.json（不含 source_id，由 A 編號）。"""
    content_as_of = f"{d.isoformat()}T{config.OFFICIAL_CONTENT_TIME}:00+08:00"
    fmt = "%Y-%m-%dT%H:%M:%S+08:00"
    return [
        {"authority": "twse", "name": "TWSE 上市個股日收盤價量",
         "url": twse_url or config.TWSE_DAILY_URL, "content_as_of": content_as_of,
         "fetched_at": twse_fetched_at.astimezone(TZ).strftime(fmt)},
        {"authority": "tpex", "name": "TPEx 上櫃股票每日收盤行情",
         "url": config.TPEX_DAILY_URL, "content_as_of": content_as_of,
         "fetched_at": tpex_fetched_at.astimezone(TZ).strftime(fmt)},
    ]
