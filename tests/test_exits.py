"""A10 出場與每週調整的測試（選股設計 v2.1 B8、B9；問卷 C1–C9、T6、T7）。

執行：python -m pytest tests/test_exits.py -v
"""
from datetime import date

import pytest

import exits as ex
import scoring

P = scoring.load_params()
D = date(2026, 10, 28)
NAV = 1e9


def st(code, sub, ai, *, ok=True, ret20=0.05):
    return {"code": code, "name": code, "sub_industry": sub, "ai_momentum": ai, "trend_ok": ok,
            "raw": {"ret_20d": ret20, "atr_pct": 0.02}}


def scores_of(stocks, ranks):
    return {"date": D.isoformat(), "stocks": {s["code"]: s for s in stocks},
            "industries": [{"sub_industry": s, "rank": r} for s, r in ranks.items()]}


# ---------- 持股紀錄 ----------

def test_new_entry_uses_vwap_and_stops():
    """買進價 = 進場日官方均價 100；ATR = 2% × 收盤 102 = 2.04；初始停損 = 100 − 2.5 × 2.04 = 94.9；
    移動停損 = 最高收盤 102 − 2.0 × 2.04 = 97.92；停損價取高者 97.92。"""
    state = {"holdings": {"A": 10000}}
    s = ex.update_positions({}, state, D, {"A": {"close": 102.0, "vwap": 100.0}}, {"A": 0.02}, {"A": "trend"},
                            {"A": "S1"}, P)
    o = s["positions"]["A"]
    assert o["entry_price"] == 100.0 and o["entry_date"] == D.isoformat() and o["role"] == "trend"
    assert o["init_stop"] == pytest.approx(94.9) and o["trail_stop"] == pytest.approx(97.92)
    assert o["stop"] == pytest.approx(97.92)


def test_trailing_stop_never_goes_down_and_add_averages_cost():
    prev = {"positions": {"A": {"entry_date": "2026-10-27", "entry_price": 100.0, "shares": 10000,
                                "high_close": 110.0, "trail_stop": 105.6, "role": "trend", "sub_industry": "S1"}}}
    s = ex.update_positions(prev, {"holdings": {"A": 20000}}, D, {"A": {"close": 104.0, "vwap": 106.0}},
                            {"A": 0.02}, None, {"A": "S1"}, P)
    o = s["positions"]["A"]
    assert o["high_close"] == 110.0
    assert o["trail_stop"] == pytest.approx(105.84)            # max(105.6, 110 − 2 × 2.08)
    assert o["entry_price"] == pytest.approx(103.0)             # (100 × 1 萬 + 106 × 1 萬) ÷ 2 萬


def test_corp_action_adjusts_high_and_entry():
    prev = {"positions": {"A": {"entry_price": 100.0, "shares": 1000, "high_close": 120.0, "trail_stop": 110.0}}}
    s = ex.update_positions(prev, {"holdings": {"A": 1000}}, D, {"A": {"close": 95.0, "vwap": 95.0}},
                            {"A": 0.0}, None, {}, P, corp={"A": {"ratio": 0.8}})
    o = s["positions"]["A"]
    assert o["high_close"] == pytest.approx(96.0) and o["entry_price"] == pytest.approx(80.0)
    assert o["corp_adjusted"] == D.isoformat()


def test_sold_positions_drop_out():
    prev = {"positions": {"A": {"entry_price": 1.0, "shares": 1000}, "B": {"entry_price": 1.0, "shares": 1000}}}
    s = ex.update_positions(prev, {"holdings": {"A": 1000}}, D, {"A": {"close": 1.0, "vwap": 1.0}}, {}, None, {}, P)
    assert set(s["positions"]) == {"A"}


# ---------- 每日出場 ----------

def _state(h, price=100.0):
    return {"nav": NAV, "cash": NAV - sum(h.values()) * price, "holdings": h}


def test_stop_sells_and_warning_swaps_only_with_15_points():
    pos = {"A": {"stop": 101.0, "init_stop": 95.0, "trail_stop": 101.0},
           "B": {"stop": 98.0}, "C": {"stop": 98.0}, "E": {"stop": 50.0}}
    scores = scores_of([st("A", "S1", 60), st("B", "S1", 60), st("C", "S2", 60), st("E", "S2", 70),
                        st("X", "S1", 80), st("Y", "S2", 70)], {"S1": 1, "S2": 2})
    plan = ex.daily_exits(pos, scores, _state({"A": 1000, "B": 1000, "C": 1000, "E": 1000}),
                          {"A": 100.0, "B": 100.0, "C": 100.0, "E": 100.0}, P, mops={})
    assert plan.sells["A"].startswith("停損")
    assert plan.sells["B"].startswith("預警換股") and "X" in plan.sells["B"]           # 80 − 60 = 20 ≥ 15
    assert "C" not in plan.sells and "C" in plan.warnings                              # 70 − 60 = 10 < 15
    assert plan.keep == {"C", "E"}


def test_mops_and_overweight_trim():
    scores = scores_of([st("A", "S1", 60), st("2330", "S2", 60)], {"S1": 1, "S2": 2})
    plan = ex.daily_exits({}, scores, _state({"A": 1_100_000, "2330": 1_500_000}), {"A": 100.0, "2330": 100.0},
                          P, mops={"A": "2026-10-28 停工"})
    assert plan.sells["A"].startswith("MOPS")
    assert "2330" not in plan.trims                                     # 15% < 2330 上限 20%
    plan = ex.daily_exits({}, scores, _state({"A": 1_100_000}), {"A": 100.0}, P, mops={})
    assert plan.trims["A"][0] == pytest.approx(0.095)                   # 11% > 10% → 減回 10% − 0.5%


def test_is_week_end():
    assert ex.is_week_end(date(2026, 10, 30)) is True                    # 週五
    assert ex.is_week_end(date(2026, 10, 28)) is False


# ---------- 每週調整 ----------

def test_weekly_demote_and_c5_and_non_map():
    imap = {c: {"sub_industry": s} for c, s in (("A", "S1"), ("B", "S1"), ("C", "S9"), ("D", "S9"), ("Z", "S1"))}
    ranks = {"S1": 1, "S9": 8}
    stocks = [st(c, "S1", ai) for c, ai in (("A", 90), ("B", 40), ("P", 80), ("Q", 70), ("R", 60))]
    stocks += [st("C", "S9", 50), st("D", "S9", 50)]
    scores = scores_of(stocks, ranks)
    h = {"A": 1000, "B": 1000, "C": 1000, "D": 1000, "9999": 1000}
    pos = {c: {"last_close": 100.0, "role": "trend"} for c in h}
    plan = ex.ExitPlan(keep=set(h))
    wk = ex.weekly_adjust(plan, pos, scores, _state(h), {}, P, ["S1"], imap)
    assert plan.sells["9999"].startswith("不在 AI 供應鏈")
    assert "B" in plan.sells and "第 5 名" in plan.sells["B"]            # S1 內 A90 P80 Q70 R60 B40 → 第 5 名
    assert plan.trims["C"][0] == pytest.approx(0.00005) and plan.demoted["S9"] == 0.5
    assert wk["out_weeks"] == {"S9": 1}
    plan2 = ex.ExitPlan(keep=set(h))
    ex.weekly_adjust(plan2, pos, scores, _state(h), wk, P, ["S1"], imap)
    assert plan2.demoted["S9"] == 0.0 and "C" in plan2.sells               # 連續 2 週 → 降為 0


def test_weekly_stop_ratio():
    imap = {c: {"sub_industry": "S1"} for c in "ABCD"}
    scores = scores_of([st(c, "S1", 90 - i) for i, c in enumerate("ABCD")], {"S1": 1})
    h = {c: 1000 for c in "ABCD"}
    pos = {c: {"last_close": 100.0, "role": "trend"} for c in h}
    plan = ex.ExitPlan(keep=set(h))
    ex.weekly_adjust(plan, pos, scores, _state(h), {"week_stops": {"S1": ["A", "B", "C"]}}, P, ["S1"], imap)
    assert plan.demoted["S1"] == 0.0                                          # 3 ÷ 4 = 75% > 70%


def test_rebound_conversion_t7():
    imap = {c: {"sub_industry": "S1"} for c in ("A", "B", "R1", "R2")}
    stocks = [st("A", "S1", 90), st("B", "S1", 85), st("R1", "S1", 80, ret20=0.02),
              st("R2", "S1", 20, ok=False, ret20=0.02)]
    scores = scores_of(stocks, {"S1": 1})
    h = {c: 1000 for c in ("A", "B", "R1", "R2")}
    pos = {"A": {"role": "trend"}, "B": {"role": "trend"}, "R1": {"role": "rebound"}, "R2": {"role": "rebound"}}
    plan = ex.ExitPlan(keep=set(h))
    ex.weekly_adjust(plan, pos, scores, _state(h), {}, P, ["S1"], imap)
    assert pos["R1"]["role"] == "trend" and "R1" not in plan.sells
    assert plan.sells["R2"].startswith("超跌反彈股")


def test_strategy_file_roundtrip(tmp_path, monkeypatch):
    import config
    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path))
    ex.save_strategy({"as_of": "2026-10-27", "positions": {"A": {"entry_price": 1.0}}, "weekly": {}})
    ex.save_strategy({"as_of": "2026-10-28", "positions": {}, "weekly": {}})
    assert ex.load_strategy(date(2026, 10, 28))["as_of"] == "2026-10-27"
    assert ex.load_strategy(date(2026, 10, 27)) == {"as_of": None, "positions": {}, "weekly": {}}
