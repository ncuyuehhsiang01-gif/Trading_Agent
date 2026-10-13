"""B3 股數換算與數字檢查的測試（M1 判定依 contracts.md「預期結果」）。

執行：python -m pytest tests/test_derive_orders.py -v
"""
import copy
import csv
import json
from pathlib import Path

import pytest

from derive_orders import check_numbers, derive_orders, project, target_shares

FIX = Path(__file__).parent / "fixtures"


def _json(rel):
    return json.loads((FIX / rel).read_text(encoding="utf-8-sig"))


@pytest.fixture
def state():
    return _json("contracts/portfolio_state_sample.json")


@pytest.fixture
def prev_close():
    with open(FIX / "contracts" / "official_sample.csv", encoding="utf-8-sig", newline="") as f:
        return {r["code"]: float(r["close"]) for r in csv.DictReader(f)}


@pytest.fixture
def full():
    return _json("contracts/dplan_sample_full.json")


def _has(errs, *words):
    return any(all(w in e for w in words) for e in errs)


# ======================================================================
# derive_orders：重現官方範例
# ======================================================================

def test_derive_orders_matches_expected(state, prev_close):
    got = derive_orders(_json("contracts/decisions_sample.json"), state, prev_close)
    assert got == _json("contracts/orders_expected.json")       # 2330 SELL 2000、2891 BUY 108000


def test_target_shares_official_examples():
    assert target_shares(0.23, 102_000_000, 1480) == 15_000
    assert target_shares(0.045, 102_000_000, 42.5) == 108_000
    assert target_shares(0.03, 102_000_000, 1250) == 2_000


def test_sell_all_and_zero_share_decisions(state, prev_close):
    decisions = [
        {"decision_id": "D1", "ticker": "2317", "action": "SELL_ALL", "target_weight": 0},
        {"decision_id": "D2", "ticker": "2412", "action": "ADD",
         "target_weight": 40000 * 144.5 / 102_000_000 + 1e-9},   # 換算後仍是 40,000 股 → 0 股委託
    ]
    assert derive_orders(decisions, state, prev_close) == [
        {"ticker": "2317", "side": "SELL", "shares": 26000, "decision_ref": "D1"}]


def test_missing_price_raises(state, prev_close):
    with pytest.raises(ValueError, match="9999"):
        derive_orders([{"decision_id": "D1", "ticker": "9999", "action": "BUY", "target_weight": 0.01}],
                      state, prev_close)


def test_float_floor_follows_literal_formula():
    """待官方確認：依官方公式逐字以浮點數計算時，數學上剛好 90 張的情況會算成 89 張。

    0.009 × 100,000,000 ÷ 10 ÷ 1000 = 90（數學）；浮點數得 89.999… → floor 89。
    目前照官方文件的字面公式（與 Python 一般寫法相同）；若官方 verify_dplan.py 用其他算法，改這裡。
    """
    assert target_shares(0.009, 100_000_000, 10) == 89_000


# ======================================================================
# project：委託後試算
# ======================================================================

def test_project_full_sample(state, prev_close):
    p = project(state, _json("contracts/orders_expected.json"), prev_close)
    assert p["net_flow"] == pytest.approx(1_630_000)
    assert p["cash_pct"] == pytest.approx(0.0475)
    assert p["n_holdings"] == 25
    assert p["weights"]["2330"] == pytest.approx(15000 * 1480 / 102_000_000)
    assert p["weights"]["2891"] == pytest.approx(108000 * 42.5 / 102_000_000)


# ======================================================================
# check_numbers：M1 預期結果
# ======================================================================

def test_full_sample_passes(full, state, prev_close):
    assert check_numbers(full, state, prev_close) == []


def test_official_positive_example_has_no_number_errors(state, prev_close):
    """官方正例（節錄版）只有持股覆蓋錯誤，那是 A 的結構檢查；數字類應全過。"""
    assert check_numbers(_json("official/D-Plan_TEAM_042_2026-10-28.json"), state, prev_close) == []


def test_official_negative_example(state, prev_close):
    errs = check_numbers(_json("official/D-Plan_TEAM_043_2026-10-28.json"), state, prev_close)
    assert _has(errs, "D1", "2330", "3,000", "2,000")             # 股數不符
    assert _has(errs, "reduce", "2,650,000")                      # 嘴上保守、手上淨買超
    assert _has(errs, "3.75%", "8.00%", "15.00%")                 # 現金不在宣告區間


# ======================================================================
# check_numbers：個別規則
# ======================================================================

def test_oversell(full, state, prev_close):
    bad = copy.deepcopy(full)
    bad["decisions"][0]["target_weight"] = 0.0      # 2330 TRIM → 目標 0 股
    bad["orders"][0]["shares"] = 20000              # 但委託賣 20,000 股 > 持有 17,000
    errs = check_numbers(bad, state, prev_close)
    assert _has(errs, "2330", "超過目前持有 17,000 股")


def test_zero_share_decision(full, state, prev_close):
    bad = copy.deepcopy(full)
    bad["decisions"].append({"decision_id": "D3", "ticker": "2412", "action": "ADD",
                             "target_weight": 40000 * 144.5 / 102_000_000 + 1e-9, "inference_refs": ["I3"]})
    assert _has(check_numbers(bad, state, prev_close), "D3", "no_trade_decisions")


def test_action_buy_on_existing_holding(full, state, prev_close):
    bad = copy.deepcopy(full)
    bad["decisions"][0]["action"] = "BUY"           # 2330 已持有卻寫 BUY
    assert _has(check_numbers(bad, state, prev_close), "D1", "BUY", "ADD")


def test_weight_cap_on_buy(full, state, prev_close):
    bad = copy.deepcopy(full)
    bad["decisions"][1]["target_weight"] = 0.12     # 2891 買到 12% > 10%
    bad["orders"][1]["shares"] = target_shares(0.12, 102_000_000, 42.5)
    errs = check_numbers(bad, state, prev_close)
    assert _has(errs, "2891", "超過上限 10.00%")


def test_overweight_by_price_has_grace(full, state, prev_close):
    s = copy.deepcopy(state)
    s["holdings"]["2412"] = 80000                   # 80,000 × 144.5 / 1.02 億 ≈ 11.3%，不是加碼造成
    s["cash"] -= 40000 * 144.5
    assert not _has(check_numbers(full, s, prev_close), "2412")         # 寬限期內不報錯
    s["overweight_days"] = {"2412": 5}
    assert _has(check_numbers(full, s, prev_close), "2412", "寬限")    # 第 6 天要報錯


def test_holding_count(full, state, prev_close):
    s = copy.deepcopy(state)
    for tk in ["2317", "2412", "2308", "3711", "2881"]:   # 刪掉 5 檔 → 委託後 20 檔仍合法
        s["holdings"].pop(tk)
    assert not _has(check_numbers(full, s, prev_close), "檔")
    s["holdings"].pop("2303")                              # 再刪 1 檔 → 19 檔
    assert _has(check_numbers(full, s, prev_close), "19 檔")


def test_cash_upper_limit(full, state, prev_close):
    s = copy.deepcopy(state)
    s["cash"] = 0.30 * s["nav"]
    errs = check_numbers(full, s, prev_close)
    assert _has(errs, "必須低於 25.00%")


def test_posture_hold_tolerance(full, state, prev_close):
    """hold：|淨買賣| ≤ 2% 淨值（2,040,000）；範例淨買超 1,630,000 → 通過。"""
    ok = copy.deepcopy(full)
    assert not _has(check_numbers(ok, state, prev_close), "posture")
    bad = copy.deepcopy(full)
    bad["market_view"]["posture"]["net_exposure_intent"] = "reduce"
    assert _has(check_numbers(bad, state, prev_close), "reduce", "1,630,000")


def test_cash_range_lower_gt_upper(full, state, prev_close):
    bad = copy.deepcopy(full)
    bad["market_view"]["posture"]["target_cash_pct_range"] = [0.10, 0.03]
    assert _has(check_numbers(bad, state, prev_close), "下限", "大於上限")


def test_funding_for_without_gap(full, state, prev_close):
    """拿掉 2330 的賣出後現金 1.85%；把下限降到 1% → 沒有缺口，不該標 funding_for。"""
    bad = copy.deepcopy(full)
    bad["market_view"]["posture"]["target_cash_pct_range"] = [0.01, 0.10]
    assert _has(check_numbers(bad, state, prev_close), "funding_for", "1.85%")


def test_funding_for_must_point_to_buy(full, state, prev_close):
    bad = copy.deepcopy(full)
    bad["decisions"][0]["funding_for"] = ["D1"]
    assert _has(check_numbers(bad, state, prev_close), "D1", "不是同日的 BUY／ADD")


def test_buy_outside_universe(full, state, prev_close):
    bad = copy.deepcopy(full)
    pc = dict(prev_close, **{"9999": 50.0})
    bad["decisions"].append({"decision_id": "D3", "ticker": "9999", "action": "BUY",
                             "target_weight": 0.01, "inference_refs": ["I2"]})
    bad["orders"].append({"ticker": "9999", "side": "BUY",
                          "shares": target_shares(0.01, 102_000_000, 50.0), "decision_ref": "D3"})
    assert _has(check_numbers(bad, state, pc), "9999", "標的池")
