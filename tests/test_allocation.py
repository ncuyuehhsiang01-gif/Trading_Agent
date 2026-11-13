"""A9' 配置的測試（選股設計 v2.3 B5–B7；問卷 v3 U2–U8、U13–U16、T11、T12）。

執行：python -m pytest tests/test_allocation.py -v
用人工造的分數（不經過 scoring.score_day），每個情境只改需要的欄位。
可投資預算 I = 1 − 目標現金；第一天 I = 94%。排名權重 4.50／4.05／3.45／3.00% × I；全池最佳 +5% × I（合併上限 10%）。
"""
import copy

import pytest

import allocation as al
import derive_orders as dor
import scoring

P = copy.deepcopy(scoring.load_params())
# 本檔測試沿用策略組 11/9 以前的參數（11/9 起正式值：本隊下限 20、補足層 AI ≥ 45、risk_off 現金 17.5%；各自另有測試）
P.strategy["holdings"]["total_min"] = 22
P.strategy["tiers"]["D"]["ai_min"] = None
P.strategy["cash"]["risk_off_target"] = None
NAV = 1_000_000_000.0
I1 = 0.94


def stock(code, sub, ai, *, tier="A", atr=0.02, vol20=None):
    return {"code": code, "sub_industry": sub, "ai_momentum": ai, "tier": tier, "trend_ok": tier == "A",
            "eligibility_fails": [] if tier else ["x"], "trend_entry_fails": [], "tech": {"score": 60.0},
            "raw": {"chg_1d": 0.01, "atr_pct": atr, "vol_20d": vol20}}


def universe(n_ind=8, per=6, price=100.0, tier=lambda i, j: "A", ai=lambda i, j: 80.0 - j):
    """n_ind 個子產業，每個 per 檔；子產業 i 的分數 90 − 5i、排名 i + 1；代號 = 子產業號 + 兩位序號。"""
    stocks, inds, pc = {}, [], {}
    for i in range(n_ind):
        sub = f"S{i}"
        inds.append({"sub_industry": sub, "score": 90.0 - 5 * i, "rank": i + 1})
        for j in range(per):
            c = f"{i}{j:02d}"
            stocks[c] = stock(c, sub, ai(i, j), tier=tier(i, j))
            pc[c] = price
    return {"date": "2026-10-23", "stocks": stocks, "industries": inds, "taiex_ret_5d": 0.0}, pc


def day1_state():
    return {"as_of": "2026-10-23", "nav": NAV, "cash": NAV, "holdings": {}}


def alloc(scores, pc, state=None, **kw):
    return al.allocate(scores, state or day1_state(), pc, P, etf_holdings={}, **kw)


def sub_weight(a, scores, sub):
    return sum(w for c, w in a.weights.items() if scores["stocks"][c]["sub_industry"] == sub)


# ---------- 第一天建倉 ----------

def test_day1_six_industries_rank_weights_and_best():
    s, pc = universe()
    a = alloc(s, pc)
    assert [v["sub_industry"] for v in a.industries] == ["S0", "S1", "S2", "S3", "S4", "S5"]
    assert len(a.shares) == 24 and a.cash_target == 0.06
    assert all(len(v["slots"]) == 4 for v in a.industries)
    # 全池最佳 = AI 最高的 000、100（同分依代號），與主力重疊 → main+best
    assert a.best == ["000", "100"] and a.roles["000"] == "main+best" and a.roles["001"] == "main"
    assert a.slot_rank["000"] == 1 and a.slot_rank["003"] == 4
    k = sum(a.weights.values()) / I1                     # 預算扣手續費與波動緩衝後的等比例縮小
    assert 0.985 < k <= 1.0
    assert a.weights["001"] == pytest.approx(0.0405 * I1 * k, abs=2e-4)
    assert a.weights["003"] == pytest.approx(0.0300 * I1 * k, abs=2e-4)
    assert a.weights["000"] == pytest.approx((0.045 + 0.05) * I1 * k, abs=2e-4)
    assert 0.06 <= a.projected_cash < 0.075
    assert a.steps == []


def test_target_weight_converts_back_to_same_shares():
    s, pc = universe()
    a = alloc(s, pc)
    for c, w in a.target_weight.items():
        assert dor.target_shares(w, NAV, pc[c]) == a.shares[c]


def test_best_outside_main_gets_5pct():
    s, pc = universe()
    s["stocks"]["700"]["ai_momentum"] = 95.0               # S7 不是主力，但 AI 全池最高
    s["stocks"]["700"]["tier"] = "B"
    a = alloc(s, pc)
    assert a.best[0] == "700" and a.roles["700"] == "best" and len(a.shares) == 25
    assert a.weights["700"] == pytest.approx(0.05 * I1, rel=0.02)


def test_combined_cap():
    """主力第 1 名 4.5% × I + 最佳 5% × I = 8.93%；設定上限 8% 時壓到 8%。"""
    import copy
    P2 = copy.deepcopy(P)
    P2.strategy["weights"]["combined_cap"] = 0.08
    s, pc = universe()
    a = al.allocate(s, day1_state(), pc, P2, etf_holdings={})
    assert a.weights["000"] <= 0.08 + 1e-4


# ---------- 三層遞補 ----------

def test_b_tier_fills_same_industry_before_c():
    s, pc = universe(tier=lambda i, j: ("A" if j < 2 else "B") if i == 0 else "A")
    a = alloc(s, pc)
    codes = [x["code"] for x in a.industries[0]["slots"]]
    assert codes == ["000", "001", "002", "003"] and a.tiers["002"] == "B"


def test_c_tier_fills_vacancy_from_whole_pool():
    """S5 只有 1 檔 A 層 → 3 個名額由全池 C 層遞補（沿用名額的排名權重），角色 fill。"""
    def tier(i, j):
        if i == 5:
            return "A" if j == 0 else None
        if i == 7 and j < 3:
            return "C"
        return "A" if i < 6 else None
    s, pc = universe(tier=tier)
    a = alloc(s, pc)
    assert len(a.shares) == 24
    fills = [c for c, r in a.roles.items() if r == "fill"]
    assert sorted(fills) == ["700", "701", "702"]
    assert any("S5 第 2 名的名額由 700" in x for x in a.steps)
    assert a.slot_rank["702"] == 4


def test_min_20_filled_by_c_tier():
    """6 個主力子產業各只有 3 檔 → 18 檔（最佳重疊）→ C 層補到 20 檔以上。"""
    def tier(i, j):
        if i < 6:
            return "A" if j < 3 else None
        return "C"
    s, pc = universe(tier=tier)
    a = alloc(s, pc)
    assert len(a.shares) >= 20


def test_insufficient_candidates_raises():
    s, pc = universe(n_ind=6, per=3)
    with pytest.raises(al.InsufficientCandidates):
        alloc(s, pc)


def test_leftover_goes_to_top5_and_industry_cap_25pct():
    """S1–S5 只有 3 檔、全池只有 1 檔 C 層 → 4 個空名額的預算分給 AI 前 5 名（S0 的 4 檔與 100），
    S0 因此超過 25% → 多的分給其他子產業。"""
    def tier(i, j):
        if i == 0:
            return "A" if j < 4 else None
        if i < 6:
            return "A" if j < 3 else None
        return "C" if (i, j) == (6, 0) else None
    s, pc = universe(tier=tier, ai=lambda i, j: (99.0 - j) if i == 0 else 80.0 - j)
    a = alloc(s, pc)
    assert len(a.shares) == 20
    assert sub_weight(a, s, "S0") <= 0.25 + 2e-4
    assert any("剩餘預算" in n for n in a.notes)
    assert sum(a.weights.values()) > 0.90                    # 空名額的預算沒有變成現金


def test_max_total_drops_lowest_c_first():
    s, pc = universe(tier=lambda i, j: "C" if i == 7 else "A")
    a = alloc(s, pc, max_total=20)
    assert len(a.shares) == 20
    assert any("超過 20 檔" in n for n in a.notes)


# ---------- 現金與上限 ----------

@pytest.mark.parametrize("r5,want", [(0.0, 0.03), (0.01, 0.03), (-0.02, 0.036), (-0.05, 0.045), (-0.3, 0.10)])
def test_cash_target_regular_day(r5, want):
    """clip(3% × (1 + 10 × max(0, −r5)), 3%, 10%)（T11）；第一天 6%。"""
    assert al.cash_target(False, r5, P) == pytest.approx(want)
    assert al.cash_target(True, r5, P) == 0.06


def test_stock_cap_2330_10pct_no_atr_cap():
    assert al.stock_cap("2330", stock("2330", "S0", 90, atr=0.10), P) == 0.10
    assert al.stock_cap("2454", stock("2454", "S0", 90, atr=0.10), P) == 0.10


def test_vol_buffer_uses_daily_std():
    """vol_20d 年化 0.02 × √252 → 日 0.02；1 億 × (1 + 0.02) × 0.425% = 433,500。"""
    s = {"date": "2026-10-23", "stocks": {"A": stock("A", "S0", 90, vol20=0.02 * 252 ** 0.5)}}
    assert al.vol_buffer({"A": 1e8}, s, P) == pytest.approx(1e8 * 1.02 * 0.00425)


def test_one_lot_too_big_is_dropped():
    s, pc = universe()
    pc["003"] = 50_000.0                                     # 一張 5,000 萬 = 5% > 3% × I
    a = alloc(s, pc)
    assert "003" in a.dropped and "003" not in a.shares


def test_active_share_cuts_2330_first():
    s, pc = universe()
    s["stocks"]["2330"] = stock("2330", "S0", 95.0, atr=0.01)
    s["stocks"].pop("005")
    pc["2330"] = 100.0
    picked = alloc(s, pc)
    top15 = sorted(picked.weights, key=lambda c: -picked.weights[c])[:15]
    etf = {"00999A": {c: picked.weights[c] for c in top15}}              # 假 ETF：與我們的前 15 大一模一樣
    a = al.allocate(s, day1_state(), pc, P, etf_holdings=etf)
    assert any("2330 權重降 25%" in n for n in a.notes)
    assert a.weights["2330"] < picked.weights["2330"]


# ---------- 續抱與每週調整 ----------

def held_state(h, price=100.0):
    return {"as_of": "2026-10-28", "nav": NAV, "cash": NAV - sum(h.values()) * price, "holdings": h}


def test_daily_keeps_weights_and_counts_slots():
    s, pc = universe()
    h = {"000": 200_000, "001": 300_000}                       # 2%、3%
    a = alloc(s, pc, held_state(h), keep=set(h), kept_roles={"000": "main", "001": "main"}, best=["100", "200"])
    assert a.shares["000"] == 200_000 and a.shares["001"] == 300_000 and a.adjust == {}
    s0 = [x["code"] for x in a.industries[0]["slots"]]
    assert s0 == ["000", "001", "002", "003"]
    assert len(a.shares) == 24 and a.cash_target == 0.03


def test_weekly_adjusts_only_beyond_half_point():
    """每週調整日 I = 97%：000 第 1 名 4.5% × 97% = 4.37%、目前 2% → 加碼；001 第 2 名 3.93%、目前 3.6% → 差 0.33% 不動。"""
    s, pc = universe()
    h = {"000": 200_000, "001": 360_000}
    a = alloc(s, pc, held_state(h), keep=set(h), kept_roles={"000": "main", "001": "main"}, weekly=True,
              best=["100", "200"])
    assert a.adjust.get("000", 0) > 200_000
    assert "001" not in a.adjust


def test_trim_to_is_not_overridden():
    s, pc = universe()
    h = {"000": 1_100_000}
    a = alloc(s, pc, held_state(h), keep=set(h), trim_to={"000": 0.095})
    assert a.shares["000"] == 1_100_000 and "000" not in a.adjust   # 減碼由 A10 下 TRIM；配置不另外加減碼


def test_last_resort_d_level_reaches_20():
    """A／B／C 層只有 18 檔 → 最後補足層（通過基本資格、漲幅 ≤ 7%、依 AI）補到 20 檔；漲幅 8% 的不補。"""
    s, pc = universe(n_ind=6, per=3)
    for k, (c, chg) in enumerate((("900", 0.08), ("901", 0.01), ("902", 0.0), ("903", 0.02))):
        s["stocks"][c] = stock(c, "S9", 70.0 - k, tier=None)
        s["stocks"][c]["eligibility_fails"] = []
        s["stocks"][c]["raw"]["chg_1d"] = chg
        pc[c] = 100.0
    import copy
    P20 = copy.deepcopy(P)
    P20.strategy["holdings"]["total_min"] = 20
    a = al.allocate(s, day1_state(), pc, P20, etf_holdings={})
    assert len(a.shares) == 20 and {c for c, t in a.tiers.items() if t == "D"} == {"901", "902"}
    assert any("最後補足層" in x for x in a.steps)
    a = alloc(s, pc)                                         # v3.2.3：本隊下限 22 檔 → D 層再補 903（只有 3 檔合格 → 21 檔）
    assert P.strategy["holdings"]["total_min"] == 22
    assert len(a.shares) == 21 and {c for c, t in a.tiers.items() if t == "D"} == {"901", "902", "903"}



def test_min_own_stock_per_main_industry():
    """策略組 10/27：主力子產業 A、B 層沒有股票時，保留 1 檔本子產業 C 層；完全沒有才由其他子產業遞補。"""
    def tier(i, j):
        if i == 5:
            return "C" if j == 5 else None                   # S5：只有 1 檔 C 層（分數最低）
        if i == 7:
            return "C"
        return "A" if i < 6 else None
    s, pc = universe(tier=tier)
    a = alloc(s, pc)
    s5 = [c for c in a.shares if s["stocks"][c]["sub_industry"] == "S5"]
    assert s5 == ["505"] and a.slot_sub["505"] == "S5" and a.slot_rank["505"] == 1
    assert any("保留本子產業 C 層 505" in x for x in a.steps)


def test_fill_mode_rank_gives_full_weight_by_score():
    """fill_mode = rank：預算不足時依 AIMomentumScore 由高到低給足權重，預算用完就停（仍 ≥ 20 檔）。"""
    import copy
    P2 = copy.deepcopy(P)
    P2.strategy["weights"]["fill_mode"] = "rank"
    s, pc = universe()
    h = {f"{i}0{j}": 100_000 for i in range(6) for j in range(3)}      # 18 檔續抱、每檔 1%（現金 82%）
    h.update({"700": 4_000_000, "701": 4_000_000})                        # 再 2 檔 4%，共 20 檔
    state = {"as_of": "2026-10-28", "nav": NAV, "cash": NAV * 0.10, "holdings": h}
    keep = set(h)
    a = al.allocate(s, state, pc, P2, etf_holdings={}, keep=keep, kept_roles={c: "main" for c in keep},
                    best=["700", "701"])
    new = {c: w for c, w in a.weights.items() if c not in h}
    assert new and min(new.values()) >= 0.02                               # 給足權重，不切碎
    assert any("fill_mode = rank" in n or "給足權重" in n for n in a.notes)
    assert len(a.shares) >= 20


def test_cooldown_blocks_c_and_d_but_not_a_b():
    """策略組 10/31：冷卻期中的股票不得由 C、D 層買回；A、B 層重新符合資格仍可買。"""
    s, pc = universe(n_ind=6, per=3)                          # 18 檔 A 層
    s["stocks"]["000"]["tier"] = "B"                           # B 層：冷卻期仍可買
    for k, c in enumerate(("700", "701", "702")):
        s["stocks"][c] = stock(c, "S7", 99.0 - k, tier="C")
        pc[c] = 100.0
    s["stocks"]["900"] = stock("900", "S9", 70.0, tier=None)
    s["stocks"]["900"]["eligibility_fails"] = []
    pc["900"] = 100.0
    a = alloc(s, pc, cooldown={"000", "700", "900"})
    assert "000" in a.shares                                  # B 層不受限
    assert "700" not in a.shares and "900" not in a.shares    # C、D 層被擋
    assert {"701", "702"} <= set(a.shares)


def test_min_new_position_drops_fragments():
    """v3.2.3（Q-1029-02）：所有處理後新買進 < 2% 不買、留為現金；會少於本隊下限時仍買。"""
    s, pc = universe(n_ind=6, per=6)
    held = {c: 20_000 for c in s["stocks"] if c.startswith("0") or c.startswith("1") or c.startswith("2")
            or c.startswith("3")}                               # 24 檔續抱，每檔 2%
    held = dict(list(held.items())[:24])
    state = {"as_of": "2026-10-23", "nav": NAV, "cash": NAV * 0.10, "holdings": held}
    s["stocks"]["999"] = stock("999", "S0", 99.0, tier="A")      # S0 已滿（6 檔 × 2% + ……）
    pc["999"] = 100.0
    a = alloc(s, pc, state=state, keep=set(held), industries=["S0", "S1", "S2", "S3", "S4", "S5"])
    for c in a.shares:
        if c not in held:
            assert a.weights[c] >= 0.02 - 1e-9 or any("仍買進" in n for n in a.notes)


def test_industry_cap_removal_tops_up_to_team_min():
    """v3.2.5（11/03）：補足層補到 22 檔後，子產業上限又刪掉同子產業的新買進 → 改由還有空間的子產業補回 22 檔。"""
    def tier(i, j):
        if i == 0:
            return "A"
        if i in (1, 2, 3, 4):
            return "A" if j < 4 else None
        return None if i == 5 else "C"
    s, pc = universe(tier=tier, ai=lambda i, j: (95.0 - j) if i == 0 else (70.0 - j if i < 6 else 55.0 - j), per=10)
    h = {f"0{j:02d}": 610000 for j in range(4)}                    # S0 續抱 4 檔共 24.4%，接近子產業上限
    h.update({f"{i}{j:02d}": 350000 for i in range(1, 5) for j in range(4)})
    state = {"as_of": "2026-10-23", "nav": NAV, "cash": NAV - sum(v * 100 for v in h.values()), "holdings": h}
    a = al.allocate(s, state, pc, P, etf_holdings={}, industries=["S0", "S1", "S2", "S3", "S4"])
    assert any("子產業上限：005 不買" in n for n in a.notes)
    assert len(a.shares) == P.strategy["holdings"]["total_min"]
    assert "600" in a.shares and any("改補 600" in x for x in a.steps)


def test_no_add_caps_kept_weight_on_weekly():
    """v3.2.5：每週調整時，出場計數已開始累計的續抱股不加碼（可以減碼），也不分剩餘預算。"""
    s, pc = universe()
    h = {f"{i}{j:02d}": 100000 for i in range(6) for j in range(4)}      # 每檔 1%，每週調整會想加碼
    state = {"as_of": "2026-10-23", "nav": NAV, "cash": NAV - sum(v * 100 for v in h.values()), "holdings": h}
    a0 = al.allocate(s, state, pc, P, etf_holdings={}, weekly=True)
    a1 = al.allocate(s, state, pc, P, etf_holdings={}, weekly=True, no_add={"000", "100"})
    assert a0.shares["000"] > 100000 and a0.shares["100"] > 100000
    assert a1.shares["000"] == 100000 and a1.shares["100"] == 100000


def _d_universe():
    """每個子產業只有前 2 檔是 A 層，其餘無層級但通過基本資格 → 需要最後補足層（D）。"""
    s, pc = universe(tier=lambda i, j: "A" if j < 2 else None, ai=lambda i, j: 80.0 - 5 * j - i)
    for c, x in s["stocks"].items():
        if x["tier"] is None:
            x["eligibility_fails"] = []
    return s, pc


def test_d_tier_floor_weight_only():
    """v3.2.7（策略組 11/9）：最後補足層只給最低名額權重，不分剩餘預算。"""
    s, pc = _d_universe()
    a = alloc(s, pc)
    d = [c for c, t in a.tiers.items() if t == "D"]
    assert d and len(a.shares) >= P.strategy["holdings"]["total_min"]
    floor = P.strategy["weights"]["rank_weights"][-1]
    assert all(a.weights[c] <= floor + 0.002 for c in d)


def test_d_tier_ai_min_and_mcap_order(monkeypatch):
    import copy
    s, pc = _d_universe()
    P2 = copy.deepcopy(P)
    P2.strategy["tiers"]["D"]["ai_min"] = 60
    a = al.allocate(s, day1_state(), pc, P2, etf_holdings={})
    assert all(s["stocks"][c]["ai_momentum"] >= 60 for c, t in a.tiers.items() if t == "D")
    P3 = copy.deepcopy(P)
    P3.strategy["tiers"]["D"]["order"] = "mcap"
    low_first = sorted((c for c, x in s["stocks"].items() if x["tier"] is None), key=lambda c: s["stocks"][c]["ai_momentum"])
    monkeypatch.setattr(al, "mcap_rank", lambda: {c: i for i, c in enumerate(low_first)})   # 分數最低的反而市值最大
    b = al.allocate(s, day1_state(), pc, P3, etf_holdings={})
    d = [c for c, t in b.tiers.items() if t == "D"]
    assert d and set(d) == set(low_first[:len(d)])               # 依市值順序，不看 AI 分數


def test_projected_cash_cap():
    """v3.2.8（A 11/9）：補足層只給最低權重後試算現金過高 → 超過 cash.projected_max 的部分加給新買進。"""
    import copy
    s, pc = _d_universe()
    h = {c: 300000 for c, x in s["stocks"].items() if x["tier"] == "A"}       # 續抱 16 檔各 3%，其餘要由補足層補
    state = {"as_of": "2026-10-23", "nav": NAV, "cash": NAV - sum(v * 100 for v in h.values()), "holdings": h}
    P0 = copy.deepcopy(P)
    P0.strategy["cash"]["projected_max"] = None
    a0 = al.allocate(s, state, pc, P0, etf_holdings={})
    assert 1 - sum(a0.weights.values()) > 0.30                               # 不保護：現金約 34.5%
    a = al.allocate(s, state, pc, P, etf_holdings={})                         # 預設 0.20
    assert 1 - sum(a.weights.values()) == pytest.approx(0.20, abs=0.005)
    assert max(a.weights.values()) <= P.strategy["weights"]["stock_cap"]
    assert any("現金上限保護" in n for n in a.notes)
