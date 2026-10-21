"""A3 保底 Agent 的測試：產出的各層經過換算、組裝、完整檢查後必須 0 則錯誤。

執行：python -m pytest tests/test_fallback_agent.py -v
"""
import copy
import csv
import json
from datetime import date
from pathlib import Path

import pytest

import active_share as asx
import config
from derive_orders import derive_orders, project
from dplan_builder import build_dplan, dplan_filename
from dplan_check import check_dplan
from fallback_agent import build_fallback, candidate_order, load_industry_map, load_universe

FIX = Path(__file__).parent / "fixtures" / "contracts"
TEAM = "TEAM_042"
META = {"model_provider": "other", "model_version": "rule-based-fallback",
        "run_started_at": "2026-10-26T19:30:00+08:00", "run_completed_at": "2026-10-26T19:31:00+08:00",
        "code_version": "git:abc1234"}


def _json(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def _close(name):
    with open(FIX / name, encoding="utf-8-sig", newline="") as f:
        return {r["code"]: float(r["close"]) for r in csv.DictReader(f)}


@pytest.fixture(autouse=True)
def no_etf_holdings(tmp_path, monkeypatch):
    """不讀本機 data/etf_holdings/（有沒有跑過 active_share.py --update 不影響測試結果）。"""
    monkeypatch.setattr(config, "ETF_HOLDINGS_DIR", str(tmp_path / "etf_holdings"))


def _order():
    """A3'：103 檔優先、再其他標的池股票，各自依官方清單順序。"""
    return candidate_order(load_universe(), load_industry_map())


@pytest.fixture(scope="module")
def sources():
    return _json("official_sample.sources.json")


@pytest.fixture
def day1():
    return _json("portfolio_state_day1.json"), _close("official_sample.csv"), date(2026, 10, 27)


@pytest.fixture
def hold():
    """B4 的預期帳務（10/27 結算，25 檔）＋ 10/27 官方收盤價 → 10/28 的 D-Plan。"""
    return _json("portfolio_state_expected.json"), _close("official_T_sample.csv"), date(2026, 10, 28)


def run(plan, state, prev_close, trade_date):
    """與 A4 相同的單一出口：換算 → 組裝 → 完整檢查。"""
    orders = derive_orders(plan["decisions"], state, prev_close)
    dplan = build_dplan(trade_date, plan["sources"], plan["observations"], plan["market_view"],
                        plan["inferences"], plan["decisions"], plan["no_trade_decisions"], orders, META,
                        team_id=TEAM)
    errs = check_dplan(dplan, state, prev_close, dplan_filename(trade_date, TEAM))
    return dplan, orders, errs


def _rebalance_cash(state, prev_close):
    """改了持股後，讓 nav 仍等於現金 + 股票市值。"""
    value = sum(s * prev_close[c] for c, s in state["holdings"].items())
    state["cash"] = state["nav"] - value
    return state


# ---------- 共同格式 ----------

def test_common_format(day1, sources):
    state, pc, t = day1
    plan = build_fallback(t, state, pc, sources)
    assert set(plan) == {"agent", "mode", "sources", "observations", "market_view", "inferences",
                         "decisions", "no_trade_decisions", "notes"}
    assert plan["agent"] == "fallback" and plan["mode"] == "day1"
    assert "orders" not in plan, "orders 一律由 derive_orders 換算"


def test_deterministic(hold, sources):
    state, pc, t = hold
    assert build_fallback(t, state, pc, sources) == build_fallback(t, state, pc, sources)


# ---------- 第一天 ----------

def test_day1_equal_weight_passes_all_checks(day1, sources):
    state, pc, t = day1
    plan = build_fallback(t, state, pc, sources)
    dplan, orders, errs = run(plan, state, pc, t)
    assert errs == []
    assert len(plan["decisions"]) == config.FALLBACK_N_DAY1
    assert {d["action"] for d in plan["decisions"]} == {"BUY"}
    tws = [d["target_weight"] for d in plan["decisions"]]
    max_lot = max(config.LOT_SIZE * pc[d["ticker"]] / state["nav"] for d in plan["decisions"])
    assert max(tws) - min(tws) <= max_lot + 1e-6, "等權重（整張取整後相差不超過一張）"
    p = project(state, orders, pc)
    assert p["n_holdings"] == config.FALLBACK_N_DAY1
    assert dplan["market_view"]["posture"]["net_exposure_intent"] == "increase"
    lo, hi = dplan["market_view"]["posture"]["target_cash_pct_range"]
    assert config.FALLBACK_CASH_TARGET_DAY1 <= p["cash_pct"] and lo <= p["cash_pct"] <= hi <= config.CASH_DECLARE_MAX
    order = [c for c in _order() if c in pc]
    assert [d["ticker"] for d in plan["decisions"]] == order[:config.FALLBACK_N_DAY1], "103 檔優先、依官方清單順序"
    assert any("另依標的池順序補入" in n for n in plan["notes"]), "範例檔只有 15 檔在 103 檔內，其餘由標的池補足"


def test_day1_only_industry_map_and_cash_6pct(sources):
    """A3'：103 檔足夠時只從 103 檔挑；第一天現金約 6%（選股設計 B7）。"""
    imap = load_industry_map()
    assert len(imap) == 103
    pc = {r["code"]: 100.0 for r in load_universe()}
    state = {"as_of": "2026-10-23", "nav": 1e9, "cash": 1e9, "holdings": {}, "reconciled": True}
    t = date(2026, 10, 27)
    plan = build_fallback(t, state, pc, sources)
    dplan, orders, errs = run(plan, state, pc, t)
    assert errs == []
    picked = [d["ticker"] for d in plan["decisions"]]
    assert len(picked) == config.FALLBACK_N_DAY1 and set(picked) <= set(imap)
    assert picked == _order()[:config.FALLBACK_N_DAY1]
    cash = project(state, orders, pc)["cash_pct"]
    assert config.FALLBACK_CASH_TARGET_DAY1 - 1e-9 <= cash < config.FALLBACK_CASH_TARGET_DAY1 + 0.01


def test_day1_top_up_keeps_cash_near_6pct(sources):
    """高價股整張取整後，剩餘預算補張，委託後現金接近 6%、不低於 6%。"""
    pc = {r["code"]: 100.0 for r in load_universe()}
    for i, c in enumerate(_order()[:config.FALLBACK_N_DAY1]):
        pc[c] = [3330.0, 1985.0, 777.0, 58.3, 4120.0][i % 5]
    state = {"as_of": "2026-10-23", "nav": 1e9, "cash": 1e9, "holdings": {}, "reconciled": True}
    t = date(2026, 10, 27)
    plan = build_fallback(t, state, pc, sources)
    dplan, orders, errs = run(plan, state, pc, t)
    assert errs == []
    cash = project(state, orders, pc)["cash_pct"]
    max_lot = max(config.LOT_SIZE * p / 1e9 for p in pc.values())
    assert config.FALLBACK_CASH_TARGET_DAY1 - 1e-9 <= cash <= config.FALLBACK_CASH_TARGET_DAY1 + max_lot
    assert any("再補" in n for n in plan["notes"])
    assert all("103 檔" in i["logic"] for i in plan["inferences"])
    assert any("沒有主動型 ETF 持股資料" in n for n in plan["notes"])


def test_day1_active_share_swaps(sources):
    """A3'：Active Share 低於內部門檻 20% 時，把與 ETF 重疊最大的股票換成不在該 ETF 前 15 大的下一順位。"""
    pc = {r["code"]: 100.0 for r in load_universe()}
    state = {"as_of": "2026-10-23", "nav": 1e9, "cash": 1e9, "holdings": {}, "reconciled": True}
    first = _order()[:config.FALLBACK_N_DAY1]
    etf = {"00999A": {c: 0.0376 for c in first}}                 # 假的 ETF：持股與我們第一天完全相同
    t = date(2026, 10, 27)
    plan = build_fallback(t, state, pc, sources, etf_holdings=etf)
    dplan, orders, errs = run(plan, state, pc, t)
    assert errs == []
    picked = [d["ticker"] for d in plan["decisions"]]
    swaps = [n for n in plan["notes"] if "換成" in n]
    assert 1 <= len(swaps) <= config.FALLBACK_AS_MAX_SWAPS and len(picked) == config.FALLBACK_N_DAY1
    assert set(picked) - set(first) and set(picked) <= set(load_industry_map())
    v, _ = asx.active_share(project(state, orders, pc)["weights"], etf)
    assert v >= config.ACTIVE_SHARE_INTERNAL_MIN
    assert any("Active Share 預檢時替換" in i["logic"] for i in plan["inferences"])
    assert build_fallback(t, state, pc, sources, etf_holdings=etf) == plan, "結果固定"


def test_day1_skips_stocks_whose_one_lot_is_too_big(sources):
    codes = _order()
    pc = {c: 100.0 for c in codes}
    for c in codes[:3]:
        pc[c] = 5000.0                                            # 一張 500 萬，超過 2,000 萬 × 3.8%
    state = {"as_of": "2026-10-23", "nav": 20_000_000.0, "cash": 20_000_000.0, "holdings": {}, "reconciled": True}
    plan = build_fallback(date(2026, 10, 27), state, pc, sources)
    picked = [d["ticker"] for d in plan["decisions"]]
    assert not set(codes[:3]) & set(picked)
    assert picked == codes[3:3 + config.FALLBACK_N_DAY1]
    assert any("略過" in n for n in plan["notes"])


def test_day1_not_enough_prices_raises(sources):
    codes = [r["code"] for r in load_universe()][:10]
    state = {"as_of": "2026-10-23", "nav": 1e9, "cash": 1e9, "holdings": {}, "reconciled": True}
    with pytest.raises(ValueError, match="少於 20 檔"):
        build_fallback(date(2026, 10, 27), state, {c: 100.0 for c in codes}, sources)


# ---------- 之後：全數續抱 ----------

def test_hold_all_passes_all_checks(hold, sources):
    state, pc, t = hold
    plan = build_fallback(t, state, pc, sources)
    dplan, orders, errs = run(plan, state, pc, t)
    assert errs == []
    assert plan["mode"] == "hold" and plan["decisions"] == [] and orders == []
    assert sorted(n["ticker"] for n in plan["no_trade_decisions"]) == sorted(state["holdings"])
    assert dplan["market_view"]["posture"]["net_exposure_intent"] == "hold"


def _overweight_2330(state, prev_close, days):
    state = copy.deepcopy(state)
    state["holdings"]["2330"] = 18000                            # 18,000 × 1,490 ÷ 1.02 億 ≈ 26.3%
    if days is not None:
        state["overweight_days"] = {"2330": days}
    return _rebalance_cash(state, prev_close)


def test_trim_after_grace(hold, sources):
    state, pc, t = hold
    state = _overweight_2330(state, pc, config.FALLBACK_TRIM_AT_OVERWEIGHT_DAYS)
    plan = build_fallback(t, state, pc, sources)
    dplan, orders, errs = run(plan, state, pc, t)
    assert errs == []
    assert [(d["ticker"], d["action"]) for d in plan["decisions"]] == [("2330", "TRIM")]
    assert plan["decisions"][0]["target_weight"] == pytest.approx(0.25 - config.FALLBACK_TRIM_BUFFER)
    assert project(state, orders, pc)["weights"]["2330"] <= 0.25
    assert dplan["market_view"]["posture"]["net_exposure_intent"] in ("reduce", "hold")


def test_no_trim_within_grace(hold, sources):
    state, pc, t = hold
    state = _overweight_2330(state, pc, 1)
    plan = build_fallback(t, state, pc, sources)
    _, _, errs = run(plan, state, pc, t)
    assert errs == [] and plan["decisions"] == []
    assert any("寬限內" in n for n in plan["notes"])


def test_trim_when_overweight_days_unknown(hold, sources):
    state, pc, t = hold
    state = _overweight_2330(state, pc, None)                    # 沒有 overweight_days 欄位 → 保守處理
    plan = build_fallback(t, state, pc, sources)
    _, _, errs = run(plan, state, pc, t)
    assert errs == [] and [d["action"] for d in plan["decisions"]] == ["TRIM"]


def test_fill_when_fewer_than_20(hold, sources):
    state, pc, t = hold
    state = copy.deepcopy(state)
    for c in sorted(state["holdings"])[:7]:                      # 剩 18 檔
        del state["holdings"][c]
    state = _rebalance_cash(state, pc)
    plan = build_fallback(t, state, pc, sources)
    dplan, orders, errs = run(plan, state, pc, t)
    assert errs == []
    p = project(state, orders, pc)
    assert config.MIN_HOLDINGS <= p["n_holdings"] <= config.MAX_HOLDINGS
    assert {d["action"] for d in plan["decisions"]} <= {"BUY", "ADD"}
    imap = load_industry_map()
    fills = [d["ticker"] for d in plan["decisions"] if d["action"] == "BUY"]
    avail = [c for c in _order() if c in pc and c not in state["holdings"]]
    assert fills == avail[:len(fills)], "補買時 103 檔優先"
    assert fills and fills[0] in imap


def test_cash_repair_when_cash_too_high(hold, sources):
    state, pc, t = hold
    state = copy.deepcopy(state)
    state["holdings"] = {c: max(1000, s * 6 // 10 // 1000 * 1000) for c, s in state["holdings"].items()}
    state = _rebalance_cash(state, pc)
    assert state["cash"] / state["nav"] > config.FALLBACK_CASH_REPAIR_ABOVE
    plan = build_fallback(t, state, pc, sources)
    dplan, orders, errs = run(plan, state, pc, t)
    assert errs == []
    assert {d["action"] for d in plan["decisions"]} == {"ADD"}
    assert project(state, orders, pc)["cash_pct"] < config.FALLBACK_CASH_REPAIR_ABOVE
    assert dplan["market_view"]["posture"]["net_exposure_intent"] == "increase"


# ---------- 資料不足 ----------

def test_missing_price_for_holding_raises(hold, sources):
    state, pc, t = hold
    pc = {c: v for c, v in pc.items() if c != "2330"}
    with pytest.raises(ValueError, match="2330"):
        build_fallback(t, state, pc, sources)


def test_no_sources_raises(hold):
    state, pc, t = hold
    with pytest.raises(ValueError, match="來源"):
        build_fallback(t, state, pc, [])
