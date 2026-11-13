"""A10' 出場與每週調整的測試（選股設計 v2.3 B8、B9；問卷 C1–C9、U9–U12、U16、U17；W2–W4）。

執行：python -m pytest tests/test_exits.py -v
"""
from datetime import date

import copy

import pytest

import exits as ex
import scoring

P = scoring.load_params()
D = date(2026, 10, 28)
NAV = 1e9


def st(code, sub, ai, *, ok=True, ret20=0.05, chips=20.0, tier="A"):
    return {"code": code, "name": code, "sub_industry": sub, "ai_momentum": ai, "trend_ok": ok,
            "tier": tier if ok else None, "chips": {"score": chips}, "raw": {"ret_20d": ret20, "atr_pct": 0.02}}


def scores_of(stocks, ranks):
    return {"date": D.isoformat(), "stocks": {s["code"]: s for s in stocks},
            "industries": [{"sub_industry": s, "rank": r} for s, r in ranks.items()]}


# ---------- 持股紀錄 ----------

def test_new_entry_uses_vwap_and_stops():
    """買進價 = 進場日官方均價 100；ATR = 2% × 收盤 102 = 2.04；初始停損 = max(100 × 92%, 100 − 2.5 × 2.04) = 94.9（W2）；
    移動停損 = 最高收盤 102 − 2.0 × 2.04 = 97.92；停損價取高者 97.92。舊角色 trend → main。"""
    state = {"holdings": {"A": 10000}}
    s = ex.update_positions({}, state, D, {"A": {"close": 102.0, "vwap": 100.0}}, {"A": 0.02}, {"A": "trend"},
                            {"A": "S1"}, P)
    o = s["positions"]["A"]
    assert o["entry_price"] == 100.0 and o["entry_date"] == D.isoformat() and o["role"] == "main"
    assert o["hold_start"] == D.isoformat()
    assert o["init_stop"] == pytest.approx(94.9) and o["trail_stop"] == pytest.approx(97.92)
    assert o["stop"] == pytest.approx(97.92)


def test_fixed_8pct_stop_when_atr_is_large():
    """ATR 5% × 100 = 5；100 − 2.5 × 5 = 87.5 < 100 × 92% = 92 → 初始停損 92（W2）。"""
    s = ex.update_positions({}, {"holdings": {"A": 1000}}, D, {"A": {"close": 100.0, "vwap": 100.0}}, {"A": 0.05},
                            None, {"A": "S1"}, P)
    assert s["positions"]["A"]["init_stop"] == pytest.approx(92.0)


def test_below_ma20_days_counter():
    prev = {"positions": {"A": {"entry_price": 100.0, "shares": 1000, "below_ma20_days": 1}}}
    s = ex.update_positions(prev, {"holdings": {"A": 1000}}, D, {"A": {"close": 100.0}}, {}, None, {}, P,
                            below_ma20={"A": True})
    assert s["positions"]["A"]["below_ma20_days"] == 2
    s = ex.update_positions(s, {"holdings": {"A": 1000}}, D, {"A": {"close": 100.0}}, {}, None, {}, P,
                            below_ma20={"A": False})
    assert s["positions"]["A"]["below_ma20_days"] == 0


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


def test_stop_chips_and_ma20_exits():
    pos = {"A": {"stop": 101.0, "init_stop": 95.0, "trail_stop": 101.0}, "B": {"stop": 90.0, "chips_low_days": 1},
           "C": {"stop": 90.0, "below_ma20_days": 2, "tier": "B"}, "E": {"stop": 90.0, "below_ma20_days": 1, "tier": "A"}}
    scores = scores_of([st("A", "S1", 60), st("B", "S1", 60, chips=-20.1), st("C", "S2", 60), st("E", "S2", 70)],
                       {"S1": 1, "S2": 2})
    h = {"A": 1000, "B": 1000, "C": 1000, "E": 1000}
    plan = ex.daily_exits(pos, scores, _state(h), {c: 100.0 for c in h}, P, mops={})
    assert plan.sells["A"].startswith("停損")
    assert plan.sells["B"].startswith("籌碼轉弱")                     # 昨天也 < −20，今天 −20.1 → 連續 2 日（策略組 10/31）
    assert plan.kinds == {"A": "stop", "B": "chips", "C": "ma20"}
    assert "MA20" in plan.sells["C"]                                   # 連續 2 日（W3）
    assert plan.keep == {"E"} and not plan.warnings


def test_hold_expiry_disabled_by_default():
    """W4 不採用：max_hold_days = null → 不檢查持有天數。"""
    assert P.strategy["exits"]["max_hold_days"] is None
    pos = {"B": {"stop": 1.0, "hold_start": D.isoformat()}}
    scores = scores_of([st("B", "S1", 10)] + [st(f"X{i}", "S1", 50 + i) for i in range(4)], {"S1": 1})
    plan = ex.daily_exits(pos, scores, _state({"B": 1000}), {"B": 100.0}, P, mops={}, d=date(2026, 12, 31),
                          main_subs=["S1"], best=[])
    assert "B" not in plan.sells


def test_hold_20_days_expires_unless_still_top():
    """啟用時（max_hold_days = 20）：10/28 起算 20 個交易日 → 11/25；仍為主力前 4 名或全池最佳 → 重新計時，否則出場。"""
    import copy
    P = copy.deepcopy(globals()["P"])
    P.strategy["exits"]["max_hold_days"] = 20
    d = date(2026, 11, 25)
    assert ex.trade_days_between(D, d) == 20
    pos = {c: {"stop": 1.0, "hold_start": D.isoformat()} for c in ("A", "B", "C")}
    stocks = [st("A", "S1", 90), st("B", "S1", 10), st("C", "S2", 5)] + [st(f"X{i}", "S1", 50 + i) for i in range(4)]
    scores = scores_of(stocks, {"S1": 1, "S2": 2})
    h = {c: 1000 for c in ("A", "B", "C")}
    plan = ex.daily_exits(pos, scores, _state(h), {c: 100.0 for c in h}, P, mops={}, d=d, main_subs=["S1"],
                          best=["C"])
    assert "A" not in plan.sells and pos["A"]["hold_start"] == d.isoformat()      # S1 第 1 名
    assert plan.sells["B"].startswith("持有滿 20")                                   # S1 第 6 名
    assert "C" not in plan.sells                                                      # 全池最佳
    plan = ex.daily_exits(pos, scores, _state(h), {c: 100.0 for c in h}, P, mops={}, d=date(2026, 11, 24),
                          main_subs=["S1"], best=[])
    assert "C" not in plan.sells                                                      # 19 日：未到期


def test_mops_and_overweight_trim():
    scores = scores_of([st("A", "S1", 60), st("2330", "S2", 60)], {"S1": 1, "S2": 2})
    plan = ex.daily_exits({}, scores, _state({"A": 1_100_000, "2330": 1_500_000}), {"A": 100.0, "2330": 100.0},
                          P, mops={"A": "2026-10-28 停工"})
    assert plan.sells["A"].startswith("MOPS")
    assert plan.trims["2330"][0] == pytest.approx(0.095)                # 15% > 2330 上限 10%（v2.3）
    plan = ex.daily_exits({}, scores, _state({"A": 1_100_000}), {"A": 100.0}, P, mops={})
    assert "A" not in plan.trims and any("連續 3 日才減回" in n for n in plan.notes)   # 策略組 ③(c)：第 1 日不減
    stt = {**_state({"A": 1_100_000}), "overweight_days": {"A": 3}}
    plan = ex.daily_exits({}, scores, stt, {"A": 100.0}, P, mops={})
    assert plan.trims["A"][0] == pytest.approx(0.095)                   # 連續 3 日 > 10% → 減回 10% − 0.5%


def test_is_week_end():
    assert ex.is_week_end(date(2026, 10, 30)) is True                    # 週五
    assert ex.is_week_end(date(2026, 10, 28)) is False


# ---------- 每週調整 ----------

def test_weekly_demote_and_c5_and_non_map():
    imap = {c: {"sub_industry": s} for c, s in (("A", "S1"), ("B", "S1"), ("C", "S9"), ("D", "S9"), ("Z", "S1"))}
    ranks = {"S1": 1, "S9": 8}                      # S9 第 8 名：第 7–10 名 → × 0.5（U9）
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
    plan3 = ex.ExitPlan(keep=set(h))
    ex.weekly_adjust(plan3, pos, scores_of(stocks, {"S1": 1, "S9": 11}), _state(h), {}, P, ["S1"], imap)
    assert plan3.demoted["S9"] == 0.0 and "C" in plan3.sells and "前 10 名" in " ".join(plan3.notes)   # 跌出前 10 名 → 0


def test_weekly_stop_ratio():
    imap = {c: {"sub_industry": "S1"} for c in "ABCD"}
    scores = scores_of([st(c, "S1", 90 - i) for i, c in enumerate("ABCD")], {"S1": 1})
    h = {c: 1000 for c in "ABCD"}
    pos = {c: {"last_close": 100.0, "role": "trend"} for c in h}
    plan = ex.ExitPlan(keep=set(h))
    ex.weekly_adjust(plan, pos, scores, _state(h), {"week_stops": {"S1": ["A", "B", "C"]}}, P, ["S1"], imap)
    assert plan.demoted["S1"] == 0.0                                          # 3 ÷ 4 = 75% > 70%


def test_weekly_best_reselection_u16():
    imap = {c: {"sub_industry": "S1"} for c in ("A", "B", "C", "D", "E", "F")}
    stocks = [st(c, "S1", ai) for c, ai in (("A", 90), ("B", 85), ("C", 80), ("D", 75), ("E", 70), ("F", 20))]
    scores = scores_of(stocks, {"S1": 1})
    h = {"E": 1000, "F": 1000}
    pos = {"E": {"role": "best"}, "F": {"role": "best"}}
    plan = ex.ExitPlan(keep=set(h))
    wk = ex.weekly_adjust(plan, pos, scores, _state(h), {}, P, ["S2"], imap, best=["A", "B"])
    assert plan.sells["E"].startswith("每週調整") and "全池最佳" in plan.sells["E"]
    assert wk["best"] == ["A", "B"]


def test_legacy_roles_map_to_main():
    prev = {"positions": {"A": {"entry_price": 100.0, "shares": 1000, "role": "rebound"}}}
    s = ex.update_positions(prev, {"holdings": {"A": 1000}}, D, {"A": {"close": 100.0}}, {}, None, {}, P)
    assert s["positions"]["A"]["role"] == "main" and s["positions"]["A"]["hold_start"] == D.isoformat()


def test_strategy_file_roundtrip(tmp_path, monkeypatch):
    import config
    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path))
    ex.save_strategy({"as_of": "2026-10-27", "positions": {"A": {"entry_price": 1.0}}, "weekly": {}})
    ex.save_strategy({"as_of": "2026-10-28", "positions": {}, "weekly": {}})
    assert ex.load_strategy(date(2026, 10, 28))["as_of"] == "2026-10-27"
    assert ex.load_strategy(date(2026, 10, 27)) == {"as_of": None, "positions": {}, "weekly": {}}


def test_ma20_exit_only_for_a_b_tiers():
    """策略組 10/27 選 (b)：連續 2 日跌破 MA20 只對買進時為 A、B 層的持股出場；C、D 層與層級不明者續抱。"""
    pos = {"A": {"stop": 1.0, "below_ma20_days": 2, "tier": "A"}, "C": {"stop": 1.0, "below_ma20_days": 3, "tier": "C"},
           "U": {"stop": 1.0, "below_ma20_days": 2}}
    scores = scores_of([st(c, "S1", 60) for c in pos], {"S1": 1})
    h = {c: 1000 for c in pos}
    plan = ex.daily_exits(pos, scores, _state(h), {c: 100.0 for c in h}, P, mops={})
    assert "MA20" in plan.sells["A"] and "C" not in plan.sells and "U" not in plan.sells


def test_chips_exit_needs_two_days():
    """策略組 10/31：籌碼分數 < −20 第 1 日不出場；第 2 日仍 < −20 → 出場（第 3 個交易日賣）；回到 ≥ −20 重算。"""
    scores = scores_of([st("B", "S1", 60, chips=-22.5)], {"S1": 1})
    pos = {"B": {"stop": 1.0}}
    plan = ex.daily_exits(pos, scores, _state({"B": 1000}), {"B": 100.0}, P, mops={})
    assert "B" not in plan.sells and pos["B"]["chips_low_days"] == 1
    plan = ex.daily_exits(pos, scores, _state({"B": 1000}), {"B": 100.0}, P, mops={})
    assert plan.kinds["B"] == "chips"
    pos = {"B": {"stop": 1.0, "chips_low_days": 1}}
    scores = scores_of([st("B", "S1", 60, chips=22.5)], {"S1": 1})
    plan = ex.daily_exits(pos, scores, _state({"B": 1000}), {"B": 100.0}, P, mops={})
    assert "B" not in plan.sells and pos["B"]["chips_low_days"] == 0


def test_ai_exit_for_c_d_tiers_when_enabled():
    """策略組 10/31 列出的「C 層 AIMomentumScore 連續 2 日 < 50 出場」：參數啟用時才檢查，A、B 層不適用。"""
    import copy
    P2 = copy.deepcopy(P)
    P2.strategy["exits"]["ai_exit"] = {"tiers": ["C", "D"], "min": 50, "days": 2}
    scores = scores_of([st("C1", "S1", 48), st("A1", "S1", 40)], {"S1": 1})
    pos = {"C1": {"stop": 1.0, "tier": "C", "ai_low_days": 1}, "A1": {"stop": 1.0, "tier": "A", "ai_low_days": 5}}
    plan = ex.daily_exits(pos, scores, _state({"C1": 1000, "A1": 1000}), {"C1": 100.0, "A1": 100.0}, P2, mops={})
    assert plan.kinds == {"C1": "ai"}


def test_cooldown_window_and_log():
    """出場後 3 個交易日內在冷卻期；v3.2.7 起每週換股（c5）、MA20、降碼出場也列入（策略組 11/9）；其他原因（例：best）不列入。"""
    log = {"X": {"date": "2026-10-30", "type": "chips"}, "Y": {"date": "2026-10-30", "type": "c5"},
           "W": {"date": "2026-10-30", "type": "best"}, "Z": {"date": "2026-10-27", "type": "stop"}}
    cd = ex.cooldown_codes(log, date(2026, 11, 2), P)
    assert set(cd) == {"X", "Y"}                              # Z：10/27 → 11/2 已 4 個交易日
    assert set(ex.cooldown_codes(log, date(2026, 11, 4), P)) == {"X", "Y"}
    assert ex.cooldown_codes(log, date(2026, 11, 5), P) == {}
    plan = ex.ExitPlan(sells={"Q": "停損"}, kinds={"Q": "stop"})
    out = ex.update_exits_log(log, plan, date(2026, 11, 2))
    assert out["Q"] == {"date": "2026-11-02", "type": "stop"} and "Z" in out


def test_stop_pause_by_industry_and_hard_floor():
    """策略組 10/31：同一子產業 > 50% 持股虧損 → 該子產業停損暫停；暫停時觸及停損只在特殊情況賣；虧損 > 15% 一律賣。"""
    scores = scores_of([st("A", "S1", 60), st("B", "S1", 60), st("C", "S1", 60), st("D", "S2", 60)], {"S1": 1, "S2": 2})
    pos = {"A": {"stop": 95.0, "trail_stop": 95.0, "entry_price": 100.0},     # 觸及停損、虧損 → 暫停、續抱
           "B": {"stop": 80.0, "entry_price": 100.0},                         # 虧損但未觸及停損
           "C": {"stop": 70.0, "entry_price": 100.0},                         # 虧損 20% → 硬底線
           "D": {"stop": 95.0, "trail_stop": 95.0, "entry_price": 100.0}}     # S2 只有 1 檔且虧損 → 也暫停
    pc = {"A": 94.0, "B": 90.0, "C": 80.0, "D": 94.0}
    plan = ex.daily_exits(pos, scores, _state({k: 1000 for k in pos}), pc, P, mops={})
    assert "A" not in plan.sells and "B" not in plan.sells and "D" not in plan.sells
    assert plan.kinds["C"] == "stop" and "硬底線" in plan.sells["C"]
    assert any("停損暫停" in n for n in plan.notes)
    P2 = copy.deepcopy(P)
    P2.strategy["exits"]["stop_pause"] = None                               # 停用 → A、D 照常停損
    plan = ex.daily_exits(pos, scores, _state({k: 1000 for k in pos}), pc, P2, mops={})
    assert plan.kinds.get("A") == "stop" and plan.kinds.get("D") == "stop" and "C" not in plan.sells


def test_stop_pause_special_profit_on_trailing_stop():
    """暫停時，觸及移動停損且賣出後仍獲利 → 賣出（特殊情況 A）。"""
    scores = scores_of([st("A", "S1", 60), st("B", "S1", 60), st("C", "S1", 60)], {"S1": 1})
    pos = {"A": {"stop": 120.0, "trail_stop": 120.0, "entry_price": 100.0},   # 獲利中觸及移動停損
           "B": {"stop": 80.0, "entry_price": 100.0}, "C": {"stop": 80.0, "entry_price": 100.0}}
    pc = {"A": 119.0, "B": 95.0, "C": 95.0}
    plan = ex.daily_exits(pos, scores, _state({k: 1000 for k in pos}), pc, P, mops={})
    assert plan.kinds.get("A") == "stop" and "特殊情況" in plan.sells["A"]


def test_pending_exits_counts_started():
    """v3.2.5：出場計數已開始累計（第 1 日）的續抱股 → 權重固定、不加碼（11/03 的 2377 加碼隔天就 MA20 出場）。"""
    pos = {"B1": {"tier": "B", "below_ma20_days": 1}, "C1": {"tier": "C", "below_ma20_days": 1},
           "C2": {"tier": "C", "ai_low_days": 1}, "X": {"tier": "A", "chips_low_days": 1}, "OK": {"tier": "B"}}
    out = ex.pending_exits(pos, set(pos), P)
    assert set(out) == {"B1", "C2", "X"}                       # C 層不適用 MA20 出場
    assert "MA20" in out["B1"] and "AIMomentumScore" in out["C2"] and "籌碼" in out["X"]


def test_ma20_pause_when_market_mostly_down():
    """v3.2.7／策略組 11/9：103 檔中下跌比例 > ma20_pause_down_ratio 時暫停 MA20 出場，跌破天數歸零重算。"""
    import copy
    P2 = copy.deepcopy(P)
    P2.strategy["exits"]["ma20_pause_down_ratio"] = 0.75
    rows = [st(f"S{i}", "S1", 60) for i in range(4)] + [st("B1", "S1", 60)]
    for r in rows:
        r["raw"]["chg_1d"] = -0.02                             # 全部下跌 → 100% > 75%
    scores = scores_of(rows, {"S1": 1})
    pos = {"B1": {"stop": 1.0, "tier": "B", "below_ma20_days": 2}}
    plan = ex.daily_exits(pos, scores, _state({"B1": 1000}), {"B1": 100.0}, P2, mops={})
    assert "B1" not in plan.sells and any("暫停 MA20 出場" in n for n in plan.notes)
    assert pos["B1"]["below_ma20_days"] == 0                  # 暫停期間跌破天數歸零重算（策略組 11/9 二-3）
    P_off = copy.deepcopy(P)
    P_off.strategy["exits"]["ma20_pause_down_ratio"] = None
    pos = {"B1": {"stop": 1.0, "tier": "B", "below_ma20_days": 2}}
    plan = ex.daily_exits(pos, scores, _state({"B1": 1000}), {"B1": 100.0}, P_off, mops={})   # 參數關閉 → 照常出場
    assert plan.kinds.get("B1") == "ma20"


def test_weekly_demote_small_position_sold():
    """v3.2.7（策略組 11/9 五-1 (b)）：子產業降碼後 < 2% 直接出清；出清後少於本隊下限時仍只減碼。"""
    import copy
    P2 = copy.deepcopy(P)
    P2.strategy["holdings"]["total_min"] = 2
    imap = {c: {"sub_industry": s} for c, s in (("A", "S1"), ("C", "S9"), ("D", "S9"))}
    scores = scores_of([st("A", "S1", 90), st("C", "S9", 50), st("D", "S9", 50)], {"S1": 1, "S9": 8})
    h = {"A": 1000, "C": 1000, "D": 300000}                      # C 約 0.01%、D 約 3%（× 0.5 → 1.5%）
    pos = {c: {"last_close": 100.0} for c in h}
    plan = ex.ExitPlan(keep=set(h))
    ex.weekly_adjust(plan, pos, scores, _state(h), {}, P2, ["S1"], imap)
    assert plan.kinds.get("C") == "demote" and "直接出清" in plan.sells["C"]
    assert "D" in plan.trims and "D" not in plan.sells               # 再賣會少於下限 2 檔 → 只減碼
