"""B11 市場層的測試（不需網路）。執行：python -m pytest tests/test_market.py -v"""
import json
from datetime import date

import numpy as np
import pandas as pd
import pytest

import config
import market as mk

D = date(2026, 10, 16)


def _series(n=300, end=D, seed=1, start=20000.0):
    idx = pd.bdate_range(end=pd.Timestamp(end), periods=n)
    rng = np.random.default_rng(seed)
    return pd.Series(start * np.exp(np.cumsum(rng.normal(0, 0.01, n))), index=idx)


def test_compute_values():
    t = _series()
    x = mk.compute(D, t)
    assert x["taiex_close"] == pytest.approx(t.iloc[-1], abs=0.01)
    assert x["taiex_ret_5d"] == pytest.approx(t.iloc[-1] / t.iloc[-6] - 1, abs=1e-6)
    assert x["taiex_ma20_gap"] == pytest.approx(t.iloc[-1] / t.iloc[-20:].mean() - 1, abs=1e-6)
    assert 0 <= x["taiex_vol_pct_252"] <= 1
    assert x["nasdaq_ret_1d"] is None and x["us_date"] is None


def test_us_uses_latest_on_or_before_d():
    us = _series(n=50, end=date(2026, 10, 15), seed=2)
    x = mk.compute(D, _series(), nasdaq=us, sox=us)
    assert x["us_date"] == "2026-10-15"
    assert x["nasdaq_ret_1d"] == pytest.approx(us.iloc[-1] / us.iloc[-2] - 1, abs=1e-6)


def test_stale_raises_and_ignores_future():
    with pytest.raises(mk.StaleDataError, match="2026-10-15"):
        mk.compute(D, _series(end=date(2026, 10, 15)))
    x = mk.compute(D, _series(end=date(2026, 10, 20)))           # 只用 d 以前
    assert x["date"] == "2026-10-16"


def test_short_history_leaves_pct_blank():
    assert mk.compute(D, _series(n=60))["taiex_vol_pct_252"] is None


def test_build_writes_files(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MARKET_DIR", str(tmp_path / "market"))
    res = mk.build(D, {"taiex": _series(), "sox": _series(seed=3)})
    data = json.loads((tmp_path / "market" / "2026-10-16.json").read_text(encoding="utf-8"))
    assert data["date"] == "2026-10-16" and data["sox_ret_1d"] is not None
    assert all(v is None or isinstance(v, (int, float, str)) for v in data.values())
    src = json.loads((tmp_path / "market" / "2026-10-16.sources.json").read_text(encoding="utf-8"))
    assert src[0]["authority"] == "vendor"
    assert (tmp_path / "market" / "taiex_history.csv").exists()
    assert any("nasdaq" in n for n in res["notes"])


# ---------- A-N32：TAIEX 收盤改用 MI_INDEX 補 ----------

def test_parse_taiex_mi_index():
    js = {"tables": [{"title": "價格指數(臺灣證券交易所)", "fields": ["指數", "收盤指數", "漲跌(+/-)", "漲跌點數"],
                      "data": [["寶島股價指數", "50,000.00", "+", "1"], ["發行量加權股價指數", "46,822.08", "-", "289"]]}]}
    assert mk.parse_taiex_mi_index(js) == 46822.08
    assert mk.parse_taiex_mi_index({"tables": []}) is None


def test_build_fills_taiex_from_mi_index(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MARKET_DIR", str(tmp_path / "market"))
    s = _series()
    prev = s[s.index.date < D]                       # yfinance 還沒有 D
    res = mk.build(D, {"taiex": prev}, fetch_close=lambda d: 12345.0)
    assert res["data"]["taiex_close"] == 12345.0
    assert any("MI_INDEX" in n for n in res["notes"])
    src = json.loads((tmp_path / "market" / f"{D.isoformat()}.sources.json").read_text(encoding="utf-8"))
    assert [x["authority"] for x in src] == ["vendor", "twse"]
    # yfinance 完全沒有資料 → 用 taiex_history.csv（上一次寫的）＋ MI_INDEX
    res2 = mk.build(D, {}, fetch_close=lambda d: 12345.0)
    assert res2["data"]["taiex_close"] == 12345.0
