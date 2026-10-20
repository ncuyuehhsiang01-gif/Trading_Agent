"""B5 特徵表的測試（不需網路，用合成日線）。

執行：python -m pytest tests/test_features.py -v
"""
import csv
import json
import math
from datetime import date

import numpy as np
import pandas as pd
import pytest

import config
import features as ft

D = date(2026, 10, 14)


def _bars(n=120, start=100.0, step=0.5, end=D, vol=1_000_000, seed=None):
    """合成日線：收盤價等差上升（或隨機），最後一根是 end。"""
    idx = pd.bdate_range(end=pd.Timestamp(end), periods=n)
    if seed is None:
        close = start + step * np.arange(n)
    else:
        rng = np.random.default_rng(seed)
        close = start * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    high, low = close * 1.01, close * 0.99
    return pd.DataFrame({"Open": close, "High": high, "Low": low, "Close": close,
                         "Volume": np.full(n, vol, dtype=float)}, index=idx)


# ---------- 指標數值 ----------

def test_simple_indicators_on_linear_series():
    df = _bars()
    f = ft.indicators(df)
    c = df["Close"]
    assert f["ret_5d"] == pytest.approx(c.iloc[-1] / c.iloc[-6] - 1, abs=1e-4)
    assert f["ma5"] == pytest.approx(c.iloc[-5:].mean(), abs=0.01)
    assert f["ma60"] == pytest.approx(c.iloc[-60:].mean(), abs=0.01)
    assert f["ma20_gap"] == pytest.approx(c.iloc[-1] / c.iloc[-20:].mean() - 1, abs=1e-4)
    assert f["volume_ratio"] == pytest.approx(1.0)
    assert f["high_60d"] == pytest.approx(df["High"].iloc[-60:].max(), abs=0.01)
    assert f["avg_trade_value_20d"] == pytest.approx((c * df["Volume"]).iloc[-20:].mean(), abs=1)
    assert f["chg_1d"] == pytest.approx(c.iloc[-1] / c.iloc[-2] - 1, abs=1e-4)


def test_trend_indicators_direction():
    """一路上漲：RSI 接近 100、+DI > −DI、MA60 斜率為正、MACD DIF > 0。"""
    f = ft.indicators(_bars())
    assert f["rsi14"] > 95
    assert f["plus_di"] > f["minus_di"]
    assert f["ma60_slope_20d"] > 0
    assert f["macd_dif"] > 0
    assert 0 <= f["adx14"] <= 100


def test_atr_and_rsi_on_random_series():
    df = _bars(seed=1)
    f = ft.indicators(df)
    assert 0 < f["rsi14"] < 100
    tr = (df["High"] - df["Low"]).iloc[-14:].mean()
    assert f["atr14"] == pytest.approx(tr, rel=0.5)                 # 量級正確
    assert f["atr_pct"] == pytest.approx(f["atr14"] / df["Close"].iloc[-1], rel=1e-3)


def test_macd_matches_definition():
    df = _bars(seed=2)
    c = df["Close"]
    dif = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    dea = dif.ewm(span=9, adjust=False).mean()
    f = ft.indicators(df)
    assert f["macd_dif"] == pytest.approx(dif.iloc[-1], abs=1e-3)
    assert f["macd_hist"] == pytest.approx((dif - dea).iloc[-1], abs=1e-3)
    assert f["macd_hist_5d_ago"] == pytest.approx((dif - dea).iloc[-6], abs=1e-3)


@pytest.mark.parametrize("low_today,high_today,expected", [(1.2, 1.3, 1), (0.7, 0.8, -1), (0.95, 1.05, 0)])
def test_gap_flag(low_today, high_today, expected):
    df = _bars(n=30, step=0)
    df.iloc[-2, df.columns.get_loc("High")] = 1.1 * 100
    df.iloc[-2, df.columns.get_loc("Low")] = 0.9 * 100
    df.iloc[-1, df.columns.get_loc("Low")] = low_today * 100
    df.iloc[-1, df.columns.get_loc("High")] = high_today * 100
    assert ft.indicators(df)["gap_flag"] == expected


def test_short_history_leaves_blanks():
    f = ft.indicators(_bars(n=30))
    assert f["ret_20d"] is not None and f["ma20"] is not None
    assert f["ma60"] is None and f["ma60_slope_20d"] is None and f["high_60d"] is None and f["adx14"] is None


def test_no_nan_or_inf():
    df = _bars(n=100, step=0)                                        # 價格完全不動（除以 0 的邊界）
    df["Volume"] = 0.0
    f = ft.indicators(df)
    for k, x in f.items():
        assert x is None or (isinstance(x, (int, float)) and math.isfinite(x)), k


# ---------- build_rows ----------

UNI = [{"code": "2330", "market": "上市"}, {"code": "2317", "market": "上市"},
       {"code": "6488", "market": "上櫃"}, {"code": "9999", "market": "上市"}]


def test_build_rows_uses_data_up_to_d_and_reports_missing():
    bars = {"2330": _bars(end=date(2026, 10, 15)), "2317": _bars(seed=3), "6488": _bars(n=40)}
    rows, missing, notes = ft.build_rows(D, UNI, bars)
    by = {r["code"]: r for r in rows}
    assert by["2330"]["chg_1d"] == pytest.approx(0.5 / (100 + 0.5 * 118), abs=1e-4)   # 10/15 那根被排除
    assert by["6488"]["ma60"] is None and by["6488"]["ret_20d"] is not None
    assert missing == ["9999"] and all(r["date"] == "2026-10-14" for r in rows)
    assert any("9999" in n for n in notes) and any("6488" in n and "留空" in n for n in notes)


def test_build_rows_stale_raises():
    bars = {c["code"]: _bars(end=date(2026, 10, 13)) for c in UNI}
    with pytest.raises(ft.StaleDataError, match="2026-10-13"):
        ft.build_rows(D, UNI, bars)


def test_single_stale_stock_noted():
    bars = {"2330": _bars(), "2317": _bars(), "6488": _bars(end=date(2026, 10, 9)), "9999": _bars()}
    _, _, notes = ft.build_rows(D, UNI, bars)
    assert any("6488" in n and "2026-10-09" in n for n in notes)


# ---------- build：寫檔與介面格式 ----------

def test_build_writes_contract_files(tmp_path, monkeypatch):
    uni = tmp_path / "universe.csv"
    uni.write_text("code,name,market,list_order\n" + "".join(
        f"{u['code']},,{u['market']},{i}\n" for i, u in enumerate(UNI, 1)), encoding="utf-8")
    monkeypatch.setattr(config, "UNIVERSE_PATH", str(uni))
    monkeypatch.setattr(config, "FEATURES_DIR", str(tmp_path / "features"))
    monkeypatch.setattr(config, "FEATURES_LOG_PATH", str(tmp_path / "logs" / "f.csv"))
    monkeypatch.setattr(config, "OFFICIAL_DIR", str(tmp_path / "official"))
    res = ft.build(D, bars={"2330": _bars(), "2317": _bars(seed=4), "6488": _bars(seed=5)})
    assert set(res) >= {"ok", "missing", "files", "notes"}           # P-A2
    assert res["ok"] is False and res["missing"] == ["9999"]

    header = (tmp_path / "features" / "2026-10-14.csv").read_text(encoding="utf-8").splitlines()[0]
    sample = (ft.ROOT / "tests" / "fixtures" / "contracts" / "features_sample.csv").read_text(encoding="utf-8-sig").splitlines()[0]
    assert header.startswith(sample)                                  # contracts ② 原欄位在前、順序不變
    assert header.split(",")[len(sample.split(",")):] == ft.NEW_COLUMNS + ft.V3_COLUMNS + ft.P15_COLUMNS
    src = json.loads((tmp_path / "features" / "2026-10-14.sources.json").read_text(encoding="utf-8"))
    sample_src = json.loads((ft.ROOT / "tests" / "fixtures" / "contracts" / "features_sample.sources.json").read_text(encoding="utf-8-sig"))
    assert set(src[0]) == set(sample_src[0]) and src[0]["authority"] == "vendor"
    with open(tmp_path / "features" / "2026-10-14.csv", encoding="utf-8") as f:
        rows = {r["code"]: r for r in csv.DictReader(f)}
    assert rows["9999"]["ret_5d"] == "" and rows["2330"]["rsi14"] != ""



# ---------- P-A14：策略 v3 新增 4 欄 ----------

def test_mdd_and_below_ma60():
    df = _bars(n=100)
    c = df["Close"].copy()
    c.iloc[-10:] = c.iloc[-11] * np.linspace(0.95, 0.70, 10)       # 最後 10 天一路下跌 30%
    df["Close"] = c
    df["High"], df["Low"], df["Open"] = c * 1.01, c * 0.99, c
    f = ft.indicators(df)
    assert f["mdd_20d"] == pytest.approx(0.70 - 1, abs=1e-3)
    ma60 = c.rolling(60).mean()
    k = 0
    for x, m in zip(c.iloc[::-1], ma60.iloc[::-1]):
        if x < m:
            k += 1
        else:
            break
    assert f["below_ma60_days"] == k and k > 0
    assert ft.indicators(_bars(n=100))["below_ma60_days"] == 0      # 一路上漲 → 0


def test_beta_and_trade_days_with_market():
    mkt = _bars(n=120, seed=7)
    stock = mkt.copy()
    r = mkt["Close"].pct_change().fillna(0)
    stock["Close"] = 50 * (1 + 2 * r).cumprod()                      # 日報酬恰為大盤 2 倍 → beta = 2
    stock["High"], stock["Low"], stock["Open"] = stock["Close"] * 1.01, stock["Close"] * 0.99, stock["Close"]
    stock.iloc[-3, stock.columns.get_loc("Volume")] = 0              # 近 20 日有 1 天沒成交
    f = ft.indicators(stock, mkt["Close"])
    assert f["beta_60d"] == pytest.approx(2.0, abs=1e-6)
    assert f["trade_days_20d"] == 19
    assert ft.indicators(stock)["beta_60d"] is None                  # 沒有大盤 → 留空


def test_adjust_fills_missing_last_adj_close():
    """A-N18：最新一根的 Adj Close 是空值時，沿用前一天的還原比例，不能把最新一天丟掉。"""
    idx = pd.bdate_range(end="2026-10-16", periods=3)
    raw = pd.DataFrame({"Open": [100, 102, 104], "High": [101, 103, 105], "Low": [99, 101, 103],
                        "Close": [100.0, 102.0, 104.0], "Adj Close": [90.0, 91.8, np.nan],
                        "Volume": [1, 1, 1]}, index=idx)
    out = ft.adjust(raw)
    assert len(out) == 3 and out.index[-1] == pd.Timestamp("2026-10-16")
    assert out["Close"].iloc[-1] == pytest.approx(104 * 0.9)


def test_build_rows_passes_market():
    bars = {"2330": _bars(seed=8), "2317": _bars(seed=9), "6488": _bars(seed=10), ft.MARKET_CODE: _bars(seed=11)}
    rows, _, notes = ft.build_rows(D, UNI, bars)
    by = {r["code"]: r for r in rows}
    assert by["2330"]["beta_60d"] is not None and by["2330"]["trade_days_20d"] == 20
    assert not any("TAIEX" in n for n in notes)


# ---------- P-A15（B5''） ----------

def test_close_pos_definition():
    assert ft.close_pos(110, 100, 105) == pytest.approx(0.5)
    assert ft.close_pos(110, 100, 110) == 1.0
    assert ft.close_pos(100, 100, 100) == 0.5          # 最高 = 最低
    assert ft.close_pos(None, 100, 100) is None


def test_ma10_and_up_streak():
    df = _bars(n=40)
    c = df["Close"].copy()
    c.iloc[-4] = c.iloc[-5] - 1                         # 第 -4 天下跌，之後 3 天連漲
    c.iloc[-3], c.iloc[-2], c.iloc[-1] = c.iloc[-4] + 1, c.iloc[-4] + 2, c.iloc[-4] + 4
    df["Close"] = c
    f = ft.indicators(df)
    assert f["ma10"] == pytest.approx(c.iloc[-10:].mean(), abs=0.01)
    assert f["up_streak_days"] == 3
    assert f["up_streak_ret"] == pytest.approx(c.iloc[-1] / c.iloc[-4] - 1, abs=1e-6)
    df.iloc[-1, df.columns.get_loc("Close")] = c.iloc[-2]          # 今天平盤 → 0
    f = ft.indicators(df)
    assert f["up_streak_days"] == 0 and f["up_streak_ret"] == 0.0


def test_close_pos_uses_official_ohlc():
    universe = [{"code": "2330", "market": "上市"}]
    bars = {"2330": _bars()}
    rows, _, _ = ft.build_rows(D, universe, bars)
    assert rows[0]["close_pos"] == pytest.approx(0.5)          # 合成 K 棒：收盤在高低正中間
    rows, _, _ = ft.build_rows(D, universe, bars, {"2330": (120.0, 100.0, 115.0)})
    assert rows[0]["close_pos"] == pytest.approx(0.75)


def test_columns_p_a15_appended():
    assert ft.COLUMNS[-4:] == ["close_pos", "ma10", "up_streak_days", "up_streak_ret"]
    assert len(ft.COLUMNS) == 33
