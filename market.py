"""B11：市場層資料（介面 ② 市場層；P-A4，依策略 v3 縮小）。

輸出 data/market/YYYY-MM-DD.json 與 .sources.json：
    必要（策略 v3：產業 RS5／RS20、現金倍數、F4 regime）
      taiex_close         TAIEX 收盤
      taiex_chg_1d        TAIEX 當日漲跌幅
      taiex_ret_5d        TAIEX 5 日報酬（現金公式：m = 1 + max(0, −taiex_ret_5d)）
      taiex_ret_20d       TAIEX 20 日報酬
      taiex_ma20          TAIEX 20 日均線；taiex_ma20_gap = close / MA20 − 1
      taiex_vol_20d       20 日年化波動率
      taiex_vol_pct_252   taiex_vol_20d 在近 252 個交易日中的百分位（0–1）
    選用（regime 標籤用；取 d 當天或之前最近一個美股收盤）
      nasdaq_ret_1d、sox_ret_1d 與其日期 us_date
比例一律小數。資料來源 yfinance（^TWII、^IXIC、^SOX），authority = vendor。
A-N32：yfinance 還沒有 d 的 TAIEX（19:10 常見）或下載逾時時，d 的收盤改用 TWSE MI_INDEX（type=IND）
「發行量加權股價指數」，歷史用 taiex_history.csv；此時 sources 另加一筆 authority = twse。
TAIEX 日線也存一份 data/market/taiex_history.csv，供 features 的 beta 與 A 的產業相對強弱使用。

用法：python market.py [--date YYYY-MM-DD]
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import date, datetime
from pathlib import Path

import pandas as pd

import config
from trade_calendar import TZ, now_taipei

ROOT = Path(__file__).resolve().parent
TICKERS = {"taiex": "^TWII", "nasdaq": "^IXIC", "sox": "^SOX"}


class StaleDataError(RuntimeError):
    """TAIEX 最新資料不是要計算的那一天。"""


def _p(rel) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else ROOT / p


def _r(x, nd=6):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), nd)


def compute(d: date, taiex: pd.Series, nasdaq: pd.Series | None = None, sox: pd.Series | None = None) -> dict:
    """taiex：TAIEX 收盤序列（index 為日期）。只用 d（含）以前的資料；最後一天不是 d → raise。"""
    t = taiex[taiex.index.date <= d].dropna().astype(float)
    if t.empty or t.index[-1].date() != d:
        last = t.index[-1].date() if not t.empty else None
        raise StaleDataError(f"TAIEX 最新資料是 {last}，不是要計算的 {d}；可能尚未更新，請稍後重跑")
    n = len(t)
    ret = t.pct_change()
    vol = ret.rolling(20).std() * math.sqrt(252)
    ma20 = t.rolling(20).mean()
    out = {
        "date": d.isoformat(),
        "taiex_close": _r(t.iloc[-1], 2),
        "taiex_chg_1d": _r(t.iloc[-1] / t.iloc[-2] - 1) if n >= 2 else None,
        "taiex_ret_5d": _r(t.iloc[-1] / t.iloc[-6] - 1) if n >= 6 else None,
        "taiex_ret_20d": _r(t.iloc[-1] / t.iloc[-21] - 1) if n >= 21 else None,
        "taiex_ma20": _r(ma20.iloc[-1], 2) if n >= 20 else None,
        "taiex_ma20_gap": _r(t.iloc[-1] / ma20.iloc[-1] - 1) if n >= 20 else None,
        "taiex_vol_20d": _r(vol.iloc[-1]) if n >= 21 else None,
        "taiex_vol_pct_252": None,
    }
    hist = vol.dropna().iloc[-252:]
    if len(hist) >= 120:                       # 至少約半年才算百分位
        out["taiex_vol_pct_252"] = _r((hist <= hist.iloc[-1]).mean())
    us_dates = []
    for key, s in (("nasdaq", nasdaq), ("sox", sox)):
        out[f"{key}_ret_1d"] = None
        if s is None:
            continue
        s = s[s.index.date <= d].dropna().astype(float)
        if len(s) >= 2:
            out[f"{key}_ret_1d"] = _r(s.iloc[-1] / s.iloc[-2] - 1)
            us_dates.append(s.index[-1].date())
    out["us_date"] = max(us_dates).isoformat() if us_dates else None
    return out


def download(end: date) -> dict[str, pd.Series]:
    import yfinance as yf

    start = (pd.Timestamp(end) - pd.DateOffset(months=config.MARKET_HISTORY_MONTHS)).date().isoformat()
    stop = (pd.Timestamp(end) + pd.Timedelta(days=1)).date().isoformat()
    last = None
    for _ in range(config.FETCH_RETRIES):
        try:
            raw = yf.download(list(TICKERS.values()), start=start, end=stop, auto_adjust=False,
                              progress=False, group_by="ticker")
            break
        except Exception as e:
            last = e
    else:
        raise RuntimeError(f"yfinance 下載失敗（已重試 {config.FETCH_RETRIES} 次）：{last}")
    out = {}
    for key, t in TICKERS.items():
        if t in raw.columns.get_level_values(0):
            s = raw[t]["Close"].dropna()
            s.index = pd.to_datetime(s.index).tz_localize(None)
            out[key] = s
    return out


def parse_taiex_mi_index(js: dict) -> float | None:
    """TWSE MI_INDEX（type=IND）回應 → 發行量加權股價指數收盤；找不到回傳 None。"""
    tables = (js or {}).get("tables") or []
    if not tables and js.get("fields") and js.get("data"):
        tables = [{"fields": js["fields"], "data": js["data"]}]
    for t in tables:
        f = [str(x) for x in (t.get("fields") or [])]
        ci = next((i for i, x in enumerate(f) if "收盤指數" in x), None)
        for row in t.get("data") or []:
            if row and str(row[0]).strip() == "發行量加權股價指數":
                i = ci if ci is not None else 1
                try:
                    return float(str(row[i]).replace(",", ""))
                except (ValueError, IndexError):
                    return None
    return None


def fetch_taiex_close(d: date) -> float | None:
    import data_official as do
    return parse_taiex_mi_index(do._get_any(config.TWSE_INDEX_URL.format(yyyymmdd=d.strftime("%Y%m%d"))))


def load_history() -> pd.Series | None:
    p = _p(config.MARKET_DIR) / "taiex_history.csv"
    if not p.exists():
        return None
    df = pd.read_csv(p, encoding="utf-8")
    if df.empty or "close" not in df:
        return None
    return pd.Series(df["close"].astype(float).values, index=pd.to_datetime(df["date"]))


def ensure_taiex(d: date, series: dict, notes: list[str], fetch_close=None) -> bool:
    """TAIEX 序列沒有 d 時，用歷史檔＋MI_INDEX 收盤補上。回傳是否用了 MI_INDEX。"""
    t = series.get("taiex")
    if t is None or t.empty:
        hist = load_history()
        if hist is None:
            return False
        t = hist
        notes.append("yfinance 沒有 TAIEX，歷史改用 taiex_history.csv")
    t = t[t.index.date <= d]
    if not t.empty and t.index[-1].date() == d:
        series["taiex"] = t
        return False
    try:
        close = (fetch_close or fetch_taiex_close)(d)
    except Exception as e:
        notes.append(f"MI_INDEX TAIEX 抓取失敗：{e}")
        close = None
    if close is None:
        series["taiex"] = t
        return False
    series["taiex"] = pd.concat([t, pd.Series([close], index=[pd.Timestamp(d)])])
    notes.append(f"TAIEX {d} 收盤 {close} 取自 TWSE MI_INDEX（yfinance 尚未更新）")
    return True


def build(d: date, series: dict[str, pd.Series] | None = None, fetch_close=None) -> dict:
    """計算 d 日市場層並存檔（P-A2 ⑥ 同格式）。TAIEX 抓不到或日期不對時 raise。"""
    pre_notes: list[str] = []
    if series is None:
        import data_official as do
        try:
            series = do.run_with_timeout(download, config.YF_TIMEOUT_SEC, d, what="yfinance 指數下載")
        except Exception as e:
            pre_notes.append(f"yfinance 指數下載失敗：{e}")
            series = {}
    series = dict(series)
    used_mi = ensure_taiex(d, series, pre_notes, fetch_close)
    if "taiex" not in series:
        raise RuntimeError("抓不到 TAIEX（^TWII、taiex_history.csv、MI_INDEX 都沒有）")
    data = compute(d, series["taiex"], series.get("nasdaq"), series.get("sox"))
    notes = pre_notes + [f"{k} 抓不到，{k}_ret_1d 留空" for k in ("nasdaq", "sox") if data[f"{k}_ret_1d"] is None]
    if data["taiex_vol_pct_252"] is None:
        notes.append("TAIEX 歷史不足約半年，taiex_vol_pct_252 留空")

    out = _p(config.MARKET_DIR)
    out.mkdir(parents=True, exist_ok=True)
    json_path, src_path = out / f"{d.isoformat()}.json", out / f"{d.isoformat()}.sources.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    fetched = now_taipei().astimezone(TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")
    srcs = [{"authority": "vendor", "name": "Yahoo Finance 指數日線（^TWII、^IXIC、^SOX）",
             "url": "https://finance.yahoo.com/", "content_as_of": f"{d.isoformat()}T{config.OFFICIAL_CONTENT_TIME}:00+08:00",
             "fetched_at": fetched}]
    if used_mi:
        srcs.append({"authority": "twse", "name": "TWSE 每日收盤行情（MI_INDEX）發行量加權股價指數",
                     "url": config.TWSE_INDEX_URL.format(yyyymmdd=d.strftime("%Y%m%d")),
                     "content_as_of": f"{d.isoformat()}T{config.OFFICIAL_CONTENT_TIME}:00+08:00", "fetched_at": fetched})
    with open(src_path, "w", encoding="utf-8") as f:
        json.dump(srcs, f, ensure_ascii=False, indent=2)
    hist_path = out / "taiex_history.csv"
    t = series["taiex"][series["taiex"].index.date <= d]
    t.rename("close").to_frame().rename_axis("date").to_csv(hist_path, encoding="utf-8")
    missing = ["taiex_vol_pct_252"] if data["taiex_vol_pct_252"] is None else []
    return {"ok": not missing, "missing": missing, "files": [str(json_path), str(src_path), str(hist_path)],
            "notes": notes, "data": data}


def main(argv: list[str] | None = None) -> int:
    from collect_daily import default_date

    ap = argparse.ArgumentParser(description="市場層資料（B11）")
    ap.add_argument("--date", help="計算日 YYYY-MM-DD；預設為最近一個已收盤交易日")
    args = ap.parse_args(argv)
    d = date.fromisoformat(args.date) if args.date else default_date()
    print(f"計算 {d} 的市場層資料 …")
    try:
        res = build(d)
    except Exception as e:
        print(f"失敗：{e}")
        return 1
    x = res["data"]
    print(f"完成：TAIEX {x['taiex_close']}（當日 {x['taiex_chg_1d']}、5 日 {x['taiex_ret_5d']}、20 日 {x['taiex_ret_20d']}）"
          f"；波動率百分位 {x['taiex_vol_pct_252']}；NASDAQ {x['nasdaq_ret_1d']}、SOX {x['sox_ret_1d']}（{x['us_date']}）")
    for n in res["notes"]:
        print("  -", n)
    return 0 if res["ok"] else 2


if __name__ == "__main__":
    import data_official
    sys.exit(data_official.force_exit(main()))   # 下載逾時時背景執行緒可能還卡著 → 強制結束
