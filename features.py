"""B5：特徵表 150 檔（介面 ② 特徵表；P-A2 的 build、P-A6 技術指標）。

取代 step1_fetch.py 的特徵部分：讀官方 150 檔清單，用 yfinance 抓還原權值日線（含 OHLCV），
依日期存成 data/features/YYYY-MM-DD.csv 與 .sources.json。

欄位（比例一律小數；抓不到或歷史不足的值留空，原因寫進 notes 與 logs/features_history.csv）：
  原有（contracts ②）
    ret_5d        近 5 日報酬 = close / close[-5] − 1
    ret_20d       近 20 日報酬
    vol_20d       近 20 日年化波動度 = 日報酬標準差 × √252
    ma20_gap      close / MA20 − 1
    volume_ratio  近 5 日均量 ÷ 近 20 日均量
  P-A6 新增（往右加欄）
    ma5、ma20、ma60       簡單移動平均（元）
    ma60_slope_20d        MA60 / 20 個交易日前的 MA60 − 1
    macd_dif、macd_dea、macd_hist   MACD(12, 26, 9)：DIF = EMA12 − EMA26、DEA = DIF 的 EMA9、HIST = DIF − DEA
    macd_hist_5d_ago      5 個交易日前的 macd_hist
    rsi14                 Wilder RSI(14)，0–100
    plus_di、minus_di、adx14   Wilder DMI／ADX(14)，0–100
    atr14                 Wilder ATR(14)（元）；atr_pct = atr14 / close
    chg_1d                今日漲跌幅 = close / close[-1] − 1
    gap_flag              跳空：今日最低 > 昨日最高 = 1（向上跳空）、今日最高 < 昨日最低 = −1、其他 0
    avg_trade_value_20d   近 20 日平均成交金額（元）≈ Σ(close × volume) / 20
    high_60d              近 60 日最高價（元）
  P-A14 新增（策略 v3 的篩選與風險分數）
    mdd_20d               近 20 日最大回撤 = min(close / 20 日內累計最高 close) − 1（≤ 0）
    beta_60d              近 60 日日報酬對 TAIEX（^TWII）的 beta = cov / var
    below_ma60_days       到計算日為止，連續收盤 < MA60 的天數（今天在 MA60 之上 = 0）
    trade_days_20d        近 20 個大盤交易日中，該股有成交（量 > 0）的天數（0–20）
  P-A15 新增（B5''，新技術面的量價品質、買進門檻、過熱扣分）
    close_pos             收盤位置 =（收盤 − 最低）÷（最高 − 最低），0–1；最高 = 最低時 0.5。
                          用官方 T-1 OHLC（data/official/<d>.csv）；官方沒有該股時改用 yfinance 當日 K 棒
    ma10                  10 日簡單移動平均（元）
    up_streak_days        到計算日為止連續上漲天數（收盤 > 前一日收盤）；今天沒漲 = 0
    up_streak_ret         該段連續上漲的累積報酬 = close / 上漲前一天的 close − 1；up_streak_days = 0 時為 0
  P-A17 新增（N5 量比、風險表跳空風險；跳空判斷標準待問卷 T13）
    vol_ratio_1d          量比 = 今日成交量 ÷ 近 20 日均量（含當日）；與 volume_ratio（5 日 ÷ 20 日）不同
    gap_days_ago          近 10 個交易日（含今天）內最近一次跳空距今幾天（今天跳空 = 0）；沒有跳空留空
    gap_dir               該次跳空方向：1 向上（最低 > 前一日最高）、−1 向下（最高 < 前一日最低）；沒有跳空留空
    gap_filled            之後是否回補：向上跳空後任一日最低 ≤ 跳空前一日最高 = 1，向下跳空後任一日最高 ≥ 跳空前一日最低 = 1，
                          否則 0（今天才跳空 = 0）；沒有跳空留空
  最後一根 K 棒（A-N32）：yfinance 還沒有計算日的 K 棒時，用官方價量 data/official/<d>.csv 的 OHLCV 補上
    （yfinance 還原價以最新一天為基準，最新一天的還原比例 = 1，所以官方未還原價可以直接接上）；
    大盤用 data/market/taiex_history.csv（market.py 已用 MI_INDEX 補上）。
  yfinance 整個失敗時（10/22 晚上 B 本機 DNS 錯誤、Yahoo 回「possibly delisted」）：改用上一次成功下載存的
    日線快取 data/features/bars_cache.pkl，缺的交易日逐日用官方價量補上（快取最多可補 config.FEATURE_CACHE_MAX_DAYS 天）。
  定義補充（A-N27）：
    volume_ratio 的分母（20 日均量）包含計算日當天，分子（5 日均量）也包含當天。
    high_60d 是近 60 個交易日（含當天）的最高「最高價」（還原權值），不是最高收盤價。
    Wilder 平滑 = ewm(alpha=1/14, adjust=False)，以第一筆資料為起點遞迴（不是前 14 筆簡單平均起算）；
    歷史不足 MIN_BARS（RSI 30 根、ADX 45 根）時留空，以避開起點的影響。
  EMA 用 pandas ewm(span=n, adjust=False)；Wilder 平滑用 ewm(alpha=1/n, adjust=False)。
  價格為 yfinance 還原權值價，只用於指標；委託與帳務一律用官方價量（介面 ②）。

用法：python features.py [--date YYYY-MM-DD]   （預設 = 最近一個已收盤交易日）
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

import config
from trade_calendar import TZ, now_taipei

ROOT = Path(__file__).resolve().parent
SUFFIX = {"上市": ".TW", "上櫃": ".TWO"}
BASE_COLUMNS = ["code", "date", "ret_5d", "ret_20d", "vol_20d", "ma20_gap", "volume_ratio"]
NEW_COLUMNS = ["ma5", "ma20", "ma60", "ma60_slope_20d",
               "macd_dif", "macd_dea", "macd_hist", "macd_hist_5d_ago",
               "rsi14", "plus_di", "minus_di", "adx14", "atr14", "atr_pct",
               "chg_1d", "gap_flag", "avg_trade_value_20d", "high_60d"]
V3_COLUMNS = ["mdd_20d", "beta_60d", "below_ma60_days", "trade_days_20d"]   # P-A14（策略 v3，往右加欄）
P15_COLUMNS = ["close_pos", "ma10", "up_streak_days", "up_streak_ret"]       # P-A15（B5''，往右加欄）
P17_COLUMNS = ["vol_ratio_1d", "gap_days_ago", "gap_dir", "gap_filled"]        # P-A17（往右加欄）
COLUMNS = BASE_COLUMNS + NEW_COLUMNS + V3_COLUMNS + P15_COLUMNS + P17_COLUMNS
INT_COLUMNS = ("gap_flag", "below_ma60_days", "trade_days_20d", "up_streak_days", "gap_days_ago", "gap_dir", "gap_filled")
GAP_LOOKBACK = 10   # P-A17：近幾個交易日內找跳空（問卷 T13）
MARKET_CODE = "TAIEX"     # bars 裡大盤的鍵（beta、成交連續性用）
MARKET_TICKER = "^TWII"
# 每個欄位至少需要幾根 K 棒（含今天）
MIN_BARS = {"ret_5d": 6, "ret_20d": 21, "vol_20d": 21, "ma20_gap": 20, "volume_ratio": 20,
            "ma5": 5, "ma20": 20, "ma60": 60, "ma60_slope_20d": 80,
            "macd_dif": 35, "macd_dea": 35, "macd_hist": 35, "macd_hist_5d_ago": 40,
            "rsi14": 30, "plus_di": 30, "minus_di": 30, "adx14": 45, "atr14": 30, "atr_pct": 30,
            "chg_1d": 2, "gap_flag": 2, "avg_trade_value_20d": 20, "high_60d": 60,
            "mdd_20d": 20, "beta_60d": 61, "below_ma60_days": 60, "trade_days_20d": 1,
            "close_pos": 1, "ma10": 10, "up_streak_days": 2, "up_streak_ret": 2,
            "vol_ratio_1d": 20, "gap_days_ago": 2, "gap_dir": 2, "gap_filled": 2}
ROUND = {"ma5": 2, "ma20": 2, "ma60": 2, "atr14": 4, "macd_dif": 4, "macd_dea": 4, "macd_hist": 4,
         "macd_hist_5d_ago": 4, "rsi14": 2, "plus_di": 2, "minus_di": 2, "adx14": 2,
         "avg_trade_value_20d": 0, "high_60d": 2, "gap_flag": 0, "below_ma60_days": 0, "trade_days_20d": 0,
         "close_pos": 4, "ma10": 2, "up_streak_days": 0, "vol_ratio_1d": 4}


class StaleDataError(RuntimeError):
    """yfinance 的最新資料不是要計算的那一天（例如當天資料還沒更新）。"""


def _p(rel) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else ROOT / p


# ----------------------------------------------------------------------
# 指標計算（純函式，可測試）
# ----------------------------------------------------------------------

def _ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def _wilder(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(alpha=1 / n, adjust=False).mean()


def indicators(df: pd.DataFrame, market: pd.Series | None = None) -> dict:
    """df：單檔日線，欄位 Open, High, Low, Close, Volume，依日期排序、最後一列為計算日。

    回傳 {欄位: 值或 None}。歷史長度不足 MIN_BARS 的欄位為 None。
    """
    c, h, l, o, v = (df[k].astype(float) for k in ("Close", "High", "Low", "Open", "Volume"))
    n = len(c)
    out: dict = {}

    ret = c.pct_change()
    out["ret_5d"] = c.iloc[-1] / c.iloc[-6] - 1 if n >= 6 else None
    out["ret_20d"] = c.iloc[-1] / c.iloc[-21] - 1 if n >= 21 else None
    out["vol_20d"] = ret.iloc[-20:].std() * math.sqrt(252) if n >= 21 else None
    ma5, ma20, ma60 = c.rolling(5).mean(), c.rolling(20).mean(), c.rolling(60).mean()
    out["ma20_gap"] = c.iloc[-1] / ma20.iloc[-1] - 1 if n >= 20 else None
    v20 = v.iloc[-20:].mean()
    out["volume_ratio"] = v.iloc[-5:].mean() / v20 if n >= 20 and v20 > 0 else None

    out["ma5"], out["ma20"], out["ma60"] = ma5.iloc[-1], ma20.iloc[-1], ma60.iloc[-1]
    out["ma60_slope_20d"] = ma60.iloc[-1] / ma60.iloc[-21] - 1 if n >= 80 else None

    dif = _ema(c, 12) - _ema(c, 26)
    dea = _ema(dif, 9)
    hist = dif - dea
    out["macd_dif"], out["macd_dea"], out["macd_hist"] = dif.iloc[-1], dea.iloc[-1], hist.iloc[-1]
    out["macd_hist_5d_ago"] = hist.iloc[-6] if n >= 6 else None

    delta = c.diff()
    gain, loss = _wilder(delta.clip(lower=0), 14), _wilder(-delta.clip(upper=0), 14)
    rs_last = gain.iloc[-1] / loss.iloc[-1] if loss.iloc[-1] > 0 else math.inf
    out["rsi14"] = 100.0 if rs_last == math.inf else 100 - 100 / (1 + rs_last)

    prev_c = c.shift(1)
    tr = pd.concat([h - l, (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    atr = _wilder(tr.iloc[1:], 14)
    up, down = h.diff(), -l.diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=c.index).iloc[1:]
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=c.index).iloc[1:]
    pdi = 100 * _wilder(plus_dm, 14) / atr
    mdi = 100 * _wilder(minus_dm, 14) / atr
    dx = (100 * (pdi - mdi).abs() / (pdi + mdi)).replace([np.inf, -np.inf], np.nan).fillna(0)
    adx = _wilder(dx, 14)
    out["atr14"] = atr.iloc[-1] if len(atr) else None
    out["atr_pct"] = out["atr14"] / c.iloc[-1] if out["atr14"] is not None else None
    out["plus_di"] = pdi.iloc[-1] if len(pdi) else None
    out["minus_di"] = mdi.iloc[-1] if len(mdi) else None
    out["adx14"] = adx.iloc[-1] if len(adx) else None

    out["chg_1d"] = c.iloc[-1] / c.iloc[-2] - 1 if n >= 2 else None
    if n >= 2:
        out["gap_flag"] = 1 if l.iloc[-1] > h.iloc[-2] else (-1 if h.iloc[-1] < l.iloc[-2] else 0)
    else:
        out["gap_flag"] = None
    out["avg_trade_value_20d"] = (c * v).iloc[-20:].mean() if n >= 20 else None
    out["high_60d"] = h.iloc[-60:].max() if n >= 60 else None

    w = c.iloc[-20:]
    out["mdd_20d"] = (w / w.cummax() - 1).min() if n >= 20 else None
    out["below_ma60_days"] = None
    if n >= 60:
        below = (c < ma60).iloc[::-1]
        k = 0
        for flag in below:
            if not flag:
                break
            k += 1
        out["below_ma60_days"] = k
    # P-A15
    out["close_pos"] = close_pos(h.iloc[-1], l.iloc[-1], c.iloc[-1])
    out["ma10"] = c.rolling(10).mean().iloc[-1] if n >= 10 else None
    k = 0
    while k + 1 < n and c.iloc[-1 - k] > c.iloc[-2 - k]:
        k += 1
    out["up_streak_days"] = k
    out["up_streak_ret"] = c.iloc[-1] / c.iloc[-1 - k] - 1 if k else 0.0

    # P-A17
    out["vol_ratio_1d"] = v.iloc[-1] / v20 if n >= 20 and v20 > 0 else None
    out.update(gap_record(h, l))

    out["beta_60d"] = None
    out["trade_days_20d"] = int((v.iloc[-20:] > 0).sum())
    if market is not None and len(market):
        m = market[market.index <= c.index[-1]].astype(float)
        mdays = m.index[-20:]
        out["trade_days_20d"] = int(sum(1 for x in mdays if x in v.index and v.loc[x] > 0))
        pair = pd.concat([c.pct_change(), m.pct_change()], axis=1, join="inner").dropna().iloc[-60:]
        if len(pair) >= 60 and pair.iloc[:, 1].var() > 0:
            out["beta_60d"] = pair.iloc[:, 0].cov(pair.iloc[:, 1]) / pair.iloc[:, 1].var()

    # 歷史不足的欄位一律留空（EMA／Wilder 在資料太短時數值不穩定）
    for k, need in MIN_BARS.items():
        if n < need:
            out[k] = None
    clean = {}
    for k in COLUMNS[2:]:
        x = out.get(k)
        if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
            clean[k] = None
        else:
            clean[k] = int(x) if k in INT_COLUMNS else round(float(x), ROUND.get(k, 6))
    return clean


def gap_record(h: pd.Series, l: pd.Series, lookback: int = GAP_LOOKBACK) -> dict:
    """P-A17：近 lookback 個交易日（含今天）內最近一次跳空的 距今天數、方向、之後是否回補。沒有跳空 → 三欄 None。"""
    n = len(h)
    none = {"gap_days_ago": None, "gap_dir": None, "gap_filled": None}
    for i in range(n - 1, max(0, n - lookback) - 1, -1):
        if i == 0:
            break
        if l.iloc[i] > h.iloc[i - 1]:
            direction, ref = 1, h.iloc[i - 1]
            filled = bool((l.iloc[i + 1:] <= ref).any())
        elif h.iloc[i] < l.iloc[i - 1]:
            direction, ref = -1, l.iloc[i - 1]
            filled = bool((h.iloc[i + 1:] >= ref).any())
        else:
            continue
        return {"gap_days_ago": n - 1 - i, "gap_dir": direction, "gap_filled": int(filled)}
    return none


def close_pos(high, low, close) -> float | None:
    """收盤位置 =（收盤 − 最低）÷（最高 − 最低）；最高 = 最低時 0.5（P-A15）。"""
    try:
        h, l, c = float(high), float(low), float(close)
    except (TypeError, ValueError):
        return None
    if any(math.isnan(x) for x in (h, l, c)):
        return None
    if h <= l:
        return 0.5
    return min(1.0, max(0.0, (c - l) / (h - l)))


def load_official_ohlc(d: date) -> dict[str, tuple[float, float, float]]:
    """官方價量 data/official/<d>.csv → {代號: (最高, 最低, 收盤)}；沒有檔案或欄位時回傳空 dict。"""
    p = _p(config.OFFICIAL_DIR) / f"{d.isoformat()}.csv"
    if not p.exists():
        return {}
    out = {}
    with open(p, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            try:
                h, l, c = float(r.get("high") or "nan"), float(r.get("low") or "nan"), float(r.get("close") or "nan")
            except ValueError:
                continue
            if not any(math.isnan(x) for x in (h, l, c)):
                out[r["code"].strip()] = (h, l, c)
    return out


def load_official_bars(d: date) -> dict[str, dict]:
    """官方價量 → {代號: {Open, High, Low, Close, Volume}}（A-N32 補最後一根用）；開盤價缺時用收盤價。"""
    p = _p(config.OFFICIAL_DIR) / f"{d.isoformat()}.csv"
    if not p.exists():
        return {}
    out = {}
    with open(p, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            try:
                c = float(r.get("close") or "nan")
                v = float(r.get("trade_volume") or "nan")
            except ValueError:
                continue
            if math.isnan(c) or math.isnan(v) or c <= 0:
                continue
            def num(k, default):
                try:
                    x = float(r.get(k) or "nan")
                    return default if math.isnan(x) else x
                except ValueError:
                    return default
            out[r["code"].strip()] = {"Open": num("open", c), "High": num("high", c), "Low": num("low", c),
                                      "Close": c, "Volume": v}
    return out


def load_taiex_close(d: date) -> float | None:
    """data/market/taiex_history.csv 中 d 日的 TAIEX 收盤（market.py 寫的，含 MI_INDEX 補值）。"""
    p = _p(config.MARKET_DIR) / "taiex_history.csv"
    if not p.exists():
        return None
    with open(p, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if (r.get("date") or "")[:10] == d.isoformat():
                try:
                    return float(r["close"])
                except (KeyError, ValueError):
                    return None
    return None


def fill_last_bar(d: date, bars: dict[str, pd.DataFrame], official: dict[str, dict],
                  taiex_close: float | None = None) -> list[str]:
    """yfinance 還沒有 d 的 K 棒時，用官方價量補上 d（A-N32）。只補「最後一根早於 d」的股票。回傳 notes。"""
    ts = pd.Timestamp(d)
    n = 0
    for code, row in official.items():
        df = bars.get(code)
        if df is None or df.empty:
            continue
        last = df.index[-1].date()
        if last >= d:
            continue
        bars[code] = pd.concat([df, pd.DataFrame([row], index=[ts])[df.columns.intersection(list(row))]])
        n += 1
    notes = [f"yfinance 尚未有 {d} 的 K 棒：{n} 檔以官方價量補上最後一根"] if n else []
    mkt = bars.get(MARKET_CODE)
    if taiex_close and mkt is not None and not mkt.empty and mkt.index[-1].date() < d:
        add = {k: taiex_close for k in ("Open", "High", "Low", "Close")}
        add["Volume"] = 0.0
        bars[MARKET_CODE] = pd.concat([mkt, pd.DataFrame([add], index=[ts])[mkt.columns.intersection(list(add))]])
        notes.append(f"大盤 {d} 收盤以 taiex_history.csv（MI_INDEX）補上")
    return notes


def build_rows(d: date, universe: list[dict], bars: dict[str, pd.DataFrame],
               official: dict[str, tuple[float, float, float]] | None = None) -> tuple[list[dict], list[str], list[str]]:
    """組出 d 日的特徵列。bars：{代號: 日線 DataFrame（index 為日期）}。
    official：{代號: (最高, 最低, 收盤)}，d 日官方價量；有的話 close_pos 用官方值（P-A15）。

    只用 d（含）以前的資料。多數股票最新一根不是 d → raise StaleDataError。
    回傳（列, 缺資料代號, 說明）。
    """
    rows, missing, notes = [], [], []
    last_dates = {}
    if MARKET_CODE not in bars:
        notes.append("沒有大盤（TAIEX）資料：beta_60d 留空、trade_days_20d 只看自己的成交量")
    for u in universe:
        df = bars.get(u["code"])
        if df is None or df.empty:
            continue
        df = df[df.index.date <= d].dropna(subset=["Close"])
        if not df.empty:
            last_dates[u["code"]] = df.index[-1].date()
    if last_dates:
        from collections import Counter
        top = Counter(last_dates.values()).most_common(1)[0][0]
        if top != d:
            raise StaleDataError(f"yfinance 多數股票的最新資料是 {top}，不是要計算的 {d}；可能尚未更新，請稍後重跑")

    for u in universe:
        code = u["code"]
        df = bars.get(code)
        if df is None or df.empty or code not in last_dates:
            missing.append(code)
            notes.append(f"{code}：yfinance 抓不到資料（{code}{SUFFIX.get(u['market'], '')}）")
            rows.append({"code": code, "date": d.isoformat(), **{k: None for k in COLUMNS[2:]}})
            continue
        df = df[df.index.date <= d].dropna(subset=["Close"])
        if last_dates[code] != d:
            notes.append(f"{code}：最新資料停在 {last_dates[code]}（可能暫停交易），以該日計算")
        mkt = bars.get(MARKET_CODE)
        feats = indicators(df, mkt["Close"] if mkt is not None and not mkt.empty else None)
        if official and code in official and last_dates[code] == d:
            cp = close_pos(*official[code])
            if cp is not None:
                feats["close_pos"] = round(cp, ROUND["close_pos"])
        short = [k for k, x in feats.items() if x is None]
        if short:
            notes.append(f"{code}：只有 {len(df)} 根 K 棒，{len(short)} 個欄位留空（{', '.join(short[:4])}{'…' if len(short) > 4 else ''}）")
        if feats["ret_20d"] is None:
            missing.append(code)
        rows.append({"code": code, "date": d.isoformat(), **feats})
    return rows, missing, notes


def build_sources(d: date, fetched_at: datetime) -> list[dict]:
    return [{
        "authority": "vendor",
        "name": "Yahoo Finance 日線（yfinance，還原權值）",
        "url": "https://finance.yahoo.com/",
        "content_as_of": f"{d.isoformat()}T{config.OFFICIAL_CONTENT_TIME}:00+08:00",
        "fetched_at": fetched_at.astimezone(TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
    }]


# ----------------------------------------------------------------------
# 抓取（需要網路）
# ----------------------------------------------------------------------

def load_universe() -> list[dict]:
    with open(_p(config.UNIVERSE_PATH), encoding="utf-8-sig", newline="") as f:
        return [{"code": r["code"].strip(), "market": r["market"].strip()} for r in csv.DictReader(f)]


def download(universe: list[dict], end: date | None = None) -> dict[str, pd.DataFrame]:
    """用 yfinance 抓 150 檔還原權值日線，回傳 {代號: DataFrame(Open, High, Low, Close, Volume)}。"""
    import yfinance as yf

    tickers = {u["code"] + SUFFIX[u["market"]]: u["code"] for u in universe if u["market"] in SUFFIX}
    tickers[MARKET_TICKER] = MARKET_CODE
    kw = {"period": config.FEATURE_HISTORY_PERIOD} if end is None else {
        "start": (pd.Timestamp(end) - pd.DateOffset(months=config.FEATURE_HISTORY_MONTHS)).date().isoformat(),
        "end": (pd.Timestamp(end) + pd.Timedelta(days=1)).date().isoformat()}
    last = None
    for _ in range(config.FETCH_RETRIES):
        try:
            # A-N18：auto_adjust=True 時最新一根的還原價可能還是空值 → 改抓未還原價，自己乘還原比例
            raw = yf.download(list(tickers), auto_adjust=False, progress=False, group_by="ticker",
                              threads=True, **kw)
            break
        except Exception as e:          # 網路錯誤重試
            last = e
    else:
        raise RuntimeError(f"yfinance 下載失敗（已重試 {config.FETCH_RETRIES} 次）：{last}")
    out = {}
    for t, code in tickers.items():
        if t in raw.columns.get_level_values(0):
            df = adjust(raw[t])
            if not df.empty:
                df.index = pd.to_datetime(df.index).tz_localize(None)
                out[code] = df
    return out


def adjust(df: pd.DataFrame) -> pd.DataFrame:
    """未還原日線 → 還原權值日線。還原比例 = Adj Close ÷ Close；某天 Adj Close 缺漏時沿用前一天的比例（A-N18）。"""
    df = df.dropna(subset=["Close"])
    if df.empty:
        return df[["Open", "High", "Low", "Close", "Volume"]] if len(df.columns) else df
    if "Adj Close" in df.columns:
        ratio = (df["Adj Close"] / df["Close"]).replace([np.inf, -np.inf], np.nan).ffill().fillna(1.0)
    else:
        ratio = pd.Series(1.0, index=df.index)
    out = pd.DataFrame({k: df[k] * ratio for k in ("Open", "High", "Low", "Close")}, index=df.index)
    out["Volume"] = df["Volume"].fillna(0)
    return out


def _log(d: date, result: dict, error: str = "") -> None:
    p = _p(config.FEATURES_LOG_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    new = not p.exists()
    with open(p, "a", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["run_at", "date", "ok", "n_missing", "missing", "error"])
        w.writerow([now_taipei().strftime("%Y-%m-%dT%H:%M:%S"), d.isoformat(), result.get("ok", False),
                    len(result.get("missing", [])), " ".join(result.get("missing", [])), error])


def cache_path() -> Path:
    return _p(config.FEATURES_DIR) / "bars_cache.pkl"


def save_bars_cache(bars: dict[str, pd.DataFrame]) -> None:
    import pickle
    p = cache_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    with open(tmp, "wb") as f:
        pickle.dump(bars, f)
    tmp.replace(p)


def load_bars_cache() -> dict[str, pd.DataFrame] | None:
    import pickle
    p = cache_path()
    if not p.exists():
        return None
    try:
        with open(p, "rb") as f:
            return pickle.load(f)
    except Exception:
        return None


def fill_missing_from_cache(d: date, universe: list[dict], bars: dict[str, pd.DataFrame],
                            cache: dict[str, pd.DataFrame]) -> list[str]:
    """yfinance 大致成功（≥ 80%）但個別股票沒有資料時，用舊快取補該股，再以官方價量補到 d 的前一個交易日
    （d 當天由 build 的 fill_last_bar 補）。10/28 的 3163 即因此整列空白（Q-1029-04）。回傳 notes。"""
    from trade_calendar import trade_dates_between
    miss = [u["code"] for u in universe if u["code"] not in bars]
    if not miss:
        return []
    ts = pd.Timestamp(d)
    got, none = [], []
    for c in miss:
        v = cache.get(c)
        if v is None or v.empty:
            none.append(c)
            continue
        v = v[v.index < ts]
        if v.empty:
            none.append(c)
            continue
        sub = {c: v}
        for x in trade_dates_between(v.index[-1].date(), d)[1:-1]:
            off = load_official_bars(x)
            if c in off:
                fill_last_bar(x, sub, {c: off[c]})
        bars[c] = sub[c]
        got.append(c)
    out = []
    if got:
        out.append(f"yfinance 少了 {len(miss)} 檔：{'、'.join(got)} 改用日線快取補（再以官方價量補到 d）")
    if none:
        out.append(f"yfinance 少了 {'、'.join(none)}，快取也沒有，該檔特徵空白")
    return out


def get_bars(d: date, universe: list[dict]) -> tuple[dict[str, pd.DataFrame], list[str]]:
    """yfinance 日線；失敗或大多數股票沒有資料時改用快取＋官方價量逐日補。回傳 (bars, notes)。"""
    import data_official as do
    from trade_calendar import trade_dates_between
    notes: list[str] = []
    bars, err = None, None
    try:
        bars = do.run_with_timeout(download, config.YF_TIMEOUT_SEC, universe, end=d, what="yfinance 日線下載")
    except Exception as e:
        err = str(e)
    n_ok = sum(1 for u in universe if bars and u["code"] in bars)
    if bars is not None and n_ok >= 0.8 * len(universe):
        old = load_bars_cache() or {}
        notes += fill_missing_from_cache(d, universe, bars, old)
        try:
            save_bars_cache({**old, **bars})           # 這次沒抓到的股票保留舊快取，不被部分結果覆蓋（Q-1029-04）
        except Exception as e:
            notes.append(f"日線快取存檔失敗：{e}")
        return bars, notes
    cache = load_bars_cache()
    if not cache:
        raise RuntimeError(f"yfinance 日線下載失敗（{err or f'只有 {n_ok} 檔有資料'}），也沒有日線快取")
    ts = pd.Timestamp(d)
    cache = {k: v[v.index <= ts] for k, v in cache.items()}
    last = max((v.index[-1].date() for v in cache.values() if len(v)), default=None)
    gap = trade_dates_between(last, d)[1:] if last else []
    if len(gap) > config.FEATURE_CACHE_MAX_DAYS:
        raise RuntimeError(f"yfinance 失敗，日線快取停在 {last}，距 {d} 有 {len(gap)} 個交易日，超過可補的 "
                           f"{config.FEATURE_CACHE_MAX_DAYS} 天")
    filled = []
    for x in gap:
        off = load_official_bars(x)
        if off:
            fill_last_bar(x, cache, off, load_taiex_close(x))
            filled.append(x.isoformat())
    notes.append(f"yfinance 失敗（{err or f'只有 {n_ok} 檔有資料'}）→ 改用日線快取（到 {last}），"
                 f"以官方價量補 {len(filled)} 天（{', '.join(filled) or '無'}）")
    return cache, notes


def build(d: date, bars: dict[str, pd.DataFrame] | None = None) -> dict:
    """計算 d 日特徵表並存檔（P-A2）。

    回傳 {"ok", "missing", "files", "notes"}；ok = 每檔都算得出 20 日指標。
    下載失敗或資料日期不對時 raise。bars：測試時直接傳入日線，跳過網路。
    """
    universe = load_universe()
    try:
        cache_notes: list[str] = []
        if bars is None:
            bars, cache_notes = get_bars(d, universe)
        fetched_at = now_taipei()
        pre_notes = cache_notes + fill_last_bar(d, bars, load_official_bars(d), load_taiex_close(d))
        official = load_official_ohlc(d)
        rows, missing, notes = build_rows(d, universe, bars, official)
        notes = pre_notes + notes
        if not official:
            notes.append(f"沒有 {d} 的官方價量（data/official），close_pos 改用 yfinance K 棒計算")
    except Exception as e:
        _log(d, {}, str(e))
        raise

    out = _p(config.FEATURES_DIR)
    out.mkdir(parents=True, exist_ok=True)
    csv_path, src_path = out / f"{d.isoformat()}.csv", out / f"{d.isoformat()}.sources.json"
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r[k]) for k in COLUMNS})
    with open(src_path, "w", encoding="utf-8") as f:
        json.dump(build_sources(d, fetched_at), f, ensure_ascii=False, indent=2)

    result = {"ok": not missing, "missing": missing, "files": [str(csv_path), str(src_path)],
              "notes": notes, "n_total": len(universe)}
    _log(d, result)
    return result


def main(argv: list[str] | None = None) -> int:
    from collect_daily import default_date

    ap = argparse.ArgumentParser(description="特徵表（B5）")
    ap.add_argument("--date", help="計算日 YYYY-MM-DD；預設為最近一個已收盤交易日")
    args = ap.parse_args(argv)
    d = date.fromisoformat(args.date) if args.date else default_date()
    print(f"計算 {d} 的特徵表 …")
    try:
        res = build(d)
    except Exception as e:
        print(f"失敗：{e}")
        return 1
    n = res["n_total"] - len(res["missing"])
    print(f"完成：{n}/{res['n_total']} 檔有 20 日指標；檔案 → {res['files'][0]}")
    for msg in res["notes"]:
        print("  -", msg)
    return 0 if res["ok"] else 2


if __name__ == "__main__":
    import data_official
    sys.exit(data_official.force_exit(main()))   # 下載逾時時背景執行緒可能還卡著 → 強制結束
