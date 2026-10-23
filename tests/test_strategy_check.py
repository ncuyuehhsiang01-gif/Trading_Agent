"""B14 本隊門檻檢查（strategy_check.py，P-A19）。"""
import copy
import csv
import json
from pathlib import Path

import pytest

import strategy_check as sc

F = Path(__file__).parent / "fixtures" / "contracts"
TH = {"stock_cap": 0.10, "stock_cap_overrides": {"2330": 0.20}, "industry_cap": 0.25,
      "active_share_min": 0.20, "cash_floor": 0.03, "cash_max": 0.20}


@pytest.fixture
def sample():
    dp = json.loads((F / "dplan_sample_full.json").read_text(encoding="utf-8"))
    st = json.loads((F / "portfolio_state_sample.json").read_text(encoding="utf-8"))
    with open(F / "official_sample.csv", encoding="utf-8-sig", newline="") as f:
        pc = {r["code"]: float(r["close"]) for r in csv.DictReader(f) if r["close"]}
    return dp, st, pc


def _simple(holdings, cash, orders, prices, decisions=None):
    nav = cash + sum(n * prices[c] for c, n in holdings.items())
    dp = {"orders": [{"ticker": c, "side": s, "shares": n, "decision_ref": f"D{i}"}
                     for i, (c, s, n) in enumerate(orders, 1)],
          "decisions": decisions or []}
    return dp, {"nav": nav, "cash": cash, "holdings": holdings}


IMAP = {"A1": "PCB", "A2": "PCB", "A3": "PCB", "B1": "記憶體", "2330": "晶圓代工／IDM"}
PX = {"A1": 100.0, "A2": 100.0, "A3": 100.0, "B1": 100.0, "2330": 1000.0, "X9": 100.0, "Y9": 100.0}


def test_params_loaded_from_strategy_yaml():
    th = sc.load_thresholds()
    # 10/23 的 params/strategy.yaml（選股設計 v2.3：2330 上限改為 10%）；數值改了這個測試要跟著改。
    # 其他測試沿用 TH（2330 = 20%）的合約範例，不受影響。
    assert th == {**TH, "stock_cap_overrides": {"2330": 0.10}}


def test_contract_sample_passes(sample):
    dp, st, pc = sample
    # 2330 投影 21.8% > 20%，但當日是減碼（TRIM）→ 不報；2891 買進 4.5%、現金 4.75%
    assert sc.check(dp, st, pc, thresholds=TH, holdings={}) == []


def test_contract_sample_add_2330_over_cap(sample):
    dp, st, pc = sample
    dp = copy.deepcopy(dp)
    dp["orders"] = [{"ticker": "2330", "side": "BUY", "shares": 1000, "decision_ref": "D1"}]
    errs = sc.check(dp, st, pc, thresholds=TH, holdings={})
    assert any("2330 投影權重" in e and "20.0%" in e for e in errs)          # 個股上限
    assert any("晶圓代工" in e for e in errs)                                 # 2330 所在子產業也超過 25%
    assert all(e.startswith(sc.PREFIX) for e in errs)


def _state(holdings, cash_pct=0.10, nav=1_000_000.0):
    """持股以外的部位放在 X9（不在 industry_map、當日不買），讓淨值 = nav、現金 = cash_pct。"""
    used = sum(n * PX[c] for c, n in holdings.items())
    filler = int(round((nav * (1 - cash_pct) - used) / PX["X9"]))
    return {"nav": nav, "cash": nav * cash_pct, "holdings": {**holdings, "X9": filler}}


def test_stock_cap_only_for_bought_codes():
    # A1 漲價到 12% 但當日沒買 → 不報；A2 當日加碼到 11% → 報
    st = _state({"A1": 1200, "A2": 600}, cash_pct=0.10)
    dp, _ = _simple({}, 0, [("A2", "BUY", 500)], PX)          # 現金 10% → 5%
    errs = sc.check(dp, st, PX, thresholds=TH, industry_map={}, holdings={})
    assert len(errs) == 1 and "A2" in errs[0] and "11.0%" in errs[0]


def test_industry_cap():
    st = _state({"A1": 900, "A2": 900, "A3": 600}, cash_pct=0.10)
    dp, _ = _simple({}, 0, [("A3", "BUY", 300)], PX)       # PCB：9% + 9% + 9% = 27%
    errs = sc.check(dp, st, PX, thresholds=TH, industry_map=IMAP, holdings={})
    assert len(errs) == 1 and "PCB" in errs[0] and "27.0%" in errs[0]
    st2 = _state({"A1": 900, "A2": 900, "A3": 900}, cash_pct=0.10)
    # 買的是別的子產業 → PCB 超限不報
    dp, _ = _simple({}, 0, [("B1", "BUY", 300)], PX)
    assert sc.check(dp, st2, PX, thresholds=TH, industry_map=IMAP, holdings={}) == []
    # 不在 industry_map 的代號不計
    dp, _ = _simple({}, 0, [("Y9", "BUY", 300)], PX)
    assert sc.check(dp, st2, PX, thresholds=TH, industry_map=IMAP, holdings={}) == []


def test_cash_range_only_with_orders():
    st = _state({"A1": 900}, cash_pct=0.05)
    dp, _ = _simple({}, 0, [("B1", "BUY", 300)], PX)       # 現金 5% → 2%
    errs = sc.check(dp, st, PX, thresholds=TH, industry_map=IMAP, holdings={})
    assert len(errs) == 1 and "低於本隊底線 3.0%" in errs[0]
    st = _state({"A1": 900}, cash_pct=0.10)
    dp, _ = _simple({}, 0, [("X9", "SELL", 2000)], PX)     # 現金 10% → 30%
    errs = sc.check(dp, st, PX, thresholds=TH, industry_map=IMAP, holdings={})
    assert len(errs) == 1 and "高於本隊內部上限 20.0%" in errs[0]


def test_zero_orders_skips_cash():
    st = _state({"A1": 700}, cash_pct=0.30)                 # 現金 30%，但 0 筆委託
    assert sc.check({"orders": [], "decisions": []}, st, PX, thresholds=TH, industry_map=IMAP, holdings={}) == []


def test_active_share():
    st = {"nav": 1_000_000.0, "cash": 100_000, "holdings": {"A1": 9000}}   # A1 90%
    dp = {"orders": [], "decisions": []}
    etf_same = {"ETF1": {"A1": 0.90}}
    errs = sc.check(dp, st, PX, thresholds=TH, industry_map=IMAP, holdings=etf_same)
    assert len(errs) == 1 and "Active Share" in errs[0] and "ETF1" in errs[0]
    etf_diff = {"ETF1": {"B1": 0.9}}
    assert sc.check(dp, st, PX, thresholds=TH, industry_map=IMAP, holdings=etf_diff) == []


def test_missing_price_message():
    nav = 1_000_000.0
    st = {"nav": nav, "cash": 1_000_000, "holdings": {}}
    dp, _ = _simple({}, 0, [("ZZZZ", "BUY", 1000)], PX)
    errs = sc.check(dp, st, PX, thresholds=TH, industry_map=IMAP, holdings={})
    assert len(errs) == 1 and "ZZZZ" in errs[0]
