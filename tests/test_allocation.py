"""A9 配置的測試（選股設計 v2.1 B5–B7；問卷 T2、T4、T11、T14 暫定）。

執行：python -m pytest tests/test_allocation.py -v
用人工造的分數（不經過 scoring.score_day），每個情境只改需要的欄位。
"""
import pytest

import allocation as al
import config
import derive_orders as dor
import scoring

P = scoring.load_params()
NAV = 1_000_000_000.0


def stock(code, sub, ai, *, ok=True, elig=(), fails=(), tech=60.0, oh=0.0, chg=0.01, atr=0.02,
          rb_ok=False, rb_rank=None):
    return {"code": code, "sub_industry": sub, "ai_momentum": ai, "trend_ok": ok, "rebound_ok": rb_ok,
            "rebound_rank": rb_rank, "eligibility_fails": list(elig), "trend_entry_fails": list(fails),
            "tech": {"score": tech, "overheat": oh}, "raw": {"chg_1d": chg, "atr_pct": atr}}


def universe(n_ind=8, per=5, price=100.0, ok=lambda i, j: True):
    """n_ind 個子產業，每個 per 檔；子產業 i 的分數 90 − 5i、排名 i + 1。"""
    stocks, inds, pc = {}, [], {}
    for i in range(n_ind):
        sub = f"S{i}"
        inds.append({"sub_industry": sub, "score": 90.0 - 5 * i, "rank": i + 1})
        for j in range(per):
            c = f"{i}{j:02d}"
            good = ok(i, j)
            stocks[c] = stock(c, sub, 80.0 - j, ok=good, fails=() if good else ("技術分 30.0 < 40",),
                              tech=60.0 if good else 30.0)
            pc[c] = price
    return {"stocks": stocks, "industries": inds, "taiex_ret_5d": 0.0}, pc


def day1_state():
    return {"as_of": "2026-10-23", "nav": NAV, "cash": NAV, "holdings": {}}


def alloc(scores, pc, state=None, **kw):
    return al.allocate(scores, state or day1_state(), pc, P, etf_holdings={}, **kw)


# ---------- 第一天建倉 ----------

def test_day1_six_industries_four_each_cash_6pct():
    s, pc = universe()
    a = alloc(s, pc)
    assert [v["sub_industry"] for v in a.industries] == ["S0", "S1", "S2", "S3", "S4", "S5"]
    assert len(a.shares) == 24 and all(len(v["trend"]) == 4 for v in a.industries)
    assert a.cash_target == 0.06
    assert 0.06 <= a.projected_cash < 0.065, "整張補張後現金接近 6%，不低於 6%"
    assert a.steps == []


def test_target_weight_converts_back_to_same_shares():
    s, pc = universe()
    a = alloc(s, pc)
    for c, w in a.target_weight.items():
        assert dor.target_shares(w, NAV, pc[c]) == a.shares[c]


def test_industry_budget_proportional_and_capped():
    inds = [{"sub_industry": "A", "score": 100}] + [{"sub_industry": x, "score": 10} for x in "BCDE"]
    b = al.industry_budgets(inds, 0.94, P)
    # A 依比例 0.94 × 100 ÷ 140 = 0.67 → 上限 0.25；其餘 0.69 由 B–E 平分 = 0.1725
    assert b["A"] == pytest.approx(0.25) and b["B"] == pytest.approx(0.1725) and sum(b.values()) == pytest.approx(0.94)
    # 子產業太少、全部頂到上限 → 剩下的留為現金
    assert sum(al.industry_budgets(inds[:3], 0.94, P).values()) == pytest.approx(0.75)


def test_equal_allocation_option():
    import copy
    P2 = copy.deepcopy(P)
    P2.strategy["industry"]["allocation"] = "equal"
    b = al.industry_budgets([{"sub_industry": "A", "score": 100}, {"sub_industry": "B", "score": 10}], 0.40, P2)
    assert b["A"] == pytest.approx(0.20) and b["B"] == pytest.approx(0.20)


def test_stock_cap_2330_and_atr():
    assert al.stock_cap("2330", stock("2330", "S", 80, atr=0.01), P) == pytest.approx(0.20)       # ATR 上限 24% > 20%
    assert al.stock_cap("1111", stock("1111", "S", 80, atr=0.01), P) == pytest.approx(0.10)
    assert al.stock_cap("1111", stock("1111", "S", 80, atr=0.04), P) == pytest.approx(0.06)       # 0.6% ÷ (2.5 × 4%)


def test_overflow_goes_to_same_industry_first():
    s, pc = universe()
    base = alloc(s, pc)
    s["stocks"]["000"]["raw"]["atr_pct"] = 0.08          # ATR 上限 = 0.6% ÷ (2.5 × 8%) = 3%，比原本分到的少
    a = alloc(s, pc)
    assert base.weights["000"] > 0.03 and a.weights["000"] <= 0.03 + 1e-9
    assert all(a.weights[c] > base.weights[c] for c in ("001", "002", "003")), "溢出先給同子產業"
    assert all(a.weights[c] == pytest.approx(base.weights[c], abs=0.0002) for c in ("101", "102")), "其他子產業不變"


# ---------- 放寬順序（T4、T14） ----------

def test_industry_with_three_is_skipped_for_next():
    s, pc = universe(ok=lambda i, j: not (i == 1 and j >= 3))          # S1 只有 3 檔合格
    a = alloc(s, pc)
    assert [v["sub_industry"] for v in a.industries] == ["S0", "S2", "S3", "S4", "S5", "S6"]


def test_three_allowed_when_not_enough_industries():
    # 只有 5 個子產業有 4 檔；S5 有 3 檔 → 允許 3 檔，再用較寬的候選池補第 4 檔
    s, pc = universe(n_ind=6, ok=lambda i, j: not (i == 5 and j >= 3))
    a = alloc(s, pc)
    assert len(a.industries) == 6
    assert any("（3 檔）" in x for x in a.steps)


def test_t14_fill_when_trend_gate_fails_everywhere():
    """10/20 的情況：幾乎沒有股票通過收盤位置門檻 → T14（只看基本資格、漲幅 ≤ 7%、無過熱）。"""
    s, pc = universe(ok=lambda i, j: False)
    for st in s["stocks"].values():
        st["trend_entry_fails"] = ["收盤位置 0.2 < 0.4"]
        st["tech"]["score"] = 60.0
    a = alloc(s, pc)
    assert len(a.shares) == 24 and all(v["level"].startswith("T14") for v in a.industries)
    assert set(a.roles.values()) == {"fill"}


def test_tech_relaxation_before_t14():
    s, pc = universe(ok=lambda i, j: False)
    for st in s["stocks"].values():
        st["trend_entry_fails"] = ["技術分 25.0 < 40"]
        st["tech"]["score"] = 25.0
    a = alloc(s, pc)
    assert all(v["level"] == "技術分放寬至 20" for v in a.industries)


def test_t14_excludes_overheat_and_big_up_days():
    s, pc = universe(per=6, ok=lambda i, j: False)
    for c, st in s["stocks"].items():
        st["trend_entry_fails"] = ["收盤位置 0.2 < 0.4"]
        if c.endswith("00"):
            st["tech"]["overheat"] = 20.0
        if c.endswith("01"):
            st["raw"]["chg_1d"] = 0.08
    a = alloc(s, pc)
    assert not any(c.endswith(("00", "01")) for c in a.shares)


def test_add_seventh_industry_when_below_20():
    """6 個子產業都只有 3 檔 → 18 檔 < 20 → 依排名再加子產業。"""
    s, pc = universe(n_ind=8, per=3)
    a = alloc(s, pc)
    assert len(a.industries) == 7 and len(a.shares) == 21
    assert any("檔數不足 20" in x for x in a.steps)


def test_insufficient_raises():
    s, pc = universe(n_ind=3, per=5, ok=lambda i, j: True)
    with pytest.raises(al.InsufficientCandidates, match="少於官方下限"):
        alloc(s, pc)


# ---------- 超跌反彈股（B4.4） ----------

def test_rebound_one_per_industry_20pct():
    s, pc = universe(per=6)
    for i in range(8):
        c = f"{i}05"
        s["stocks"][c].update(trend_ok=False, rebound_ok=True, rebound_rank=70.0 - i)
        s["stocks"][c]["trend_entry_fails"] = ["技術分 −20 < 40"]
    a = alloc(s, pc)
    rb = [c for c, r in a.roles.items() if r == "rebound"]
    assert len(rb) == 6 and len(a.shares) == 30
    v = a.industries[0]
    assert a.weights[v["rebound"]] == pytest.approx(v["budget"] * 0.20, abs=0.002)


# ---------- 現金（B7、T11） ----------

@pytest.mark.parametrize("r5,buy,want", [(0.0, 0.0, 0.03), (-0.02, 0.0, 0.036), (-0.10, 0.0, 0.06),
                                         (-0.30, 0.0, 0.10), (-0.02, 0.5, 0.051), (-0.10, 2.0, 0.10)])
def test_cash_target_regular_day(r5, buy, want):
    assert al.cash_target(False, r5, buy, P) == pytest.approx(want)


def test_keep_holdings_and_fill():
    s, pc = universe()
    keep = {f"{i}0{j}": 30_000 for i in range(6) for j in range(4)}           # 24 檔、各 3.0%
    value = sum(n * pc[c] for c, n in keep.items())
    state = {"as_of": "2026-10-27", "nav": NAV, "cash": NAV - value, "holdings": keep}
    a = alloc(s, pc, state, keep=set(list(keep)[:20]))                       # 4 檔賣出、20 檔續抱
    assert all(a.roles[c] == "kept" and a.shares[c] == keep[c] for c in list(keep)[:20])
    new = [c for c, r in a.roles.items() if r != "kept"]
    assert new and not set(new) & set(keep)
    assert a.projected_cash >= P.strategy["cash"]["floor"]


# ---------- 整張與 Active Share ----------

def test_one_lot_too_big_is_dropped_and_redistributed():
    s, pc = universe()
    pc["003"] = 50_000.0                                   # 一張 5,000 萬 = 5%，超過分到的權重
    a = alloc(s, pc)
    assert "003" in a.dropped and "003" not in a.shares and len(a.shares) == 23


def test_active_share_cuts_2330_first():
    s, pc = universe()
    s["stocks"]["2330"] = stock("2330", "S0", 95.0, atr=0.01)
    s["stocks"].pop("004")
    pc["2330"] = 100.0
    picked = alloc(s, pc)
    top15 = sorted(picked.weights, key=lambda c: -picked.weights[c])[:15]
    etf = {"00999A": {c: picked.weights[c] for c in top15}}                    # 假 ETF：與我們的前 15 大一模一樣
    a = al.allocate(s, day1_state(), pc, P, etf_holdings=etf)
    assert any("2330 權重降 25%" in n for n in a.notes)
    assert a.weights["2330"] < picked.weights["2330"]
