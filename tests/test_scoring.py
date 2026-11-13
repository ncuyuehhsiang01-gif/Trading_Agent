"""A8' 評分引擎的測試：級距邊界、各因子、篩選、三層分層、產業動能與綜合分數（選股設計 v2.3 B2–B4、B11）。

執行：python -m pytest tests/test_scoring.py -v
手算案例的數字寫在各測試的註解裡；策略組的手算案例（問卷 F）到了以後再加。
"""
from datetime import date

import copy
import csv
import json
from pathlib import Path

import pytest

import config

import scoring as sc

D = date(2026, 10, 20)
P = sc.load_params()


def feat(code, **kw):
    """一檔「中性」股票的特徵（多頭排列、無過熱、資料完整），用 kw 覆蓋。"""
    base = {"code": code, "date": D.isoformat(), "ret_5d": 0.02, "ret_20d": 0.05, "vol_20d": 0.30,
            "ma20_gap": 0.03, "volume_ratio": 1.2, "ma5": 105, "ma10": 104, "ma20": 100, "ma60": 95,
            "ma60_slope_20d": 0.03, "macd_dif": 1.2, "macd_dea": 1.0, "macd_hist": 0.2, "macd_hist_5d_ago": 0.1,
            "rsi14": 62, "plus_di": 28, "minus_di": 18, "adx14": 25, "atr14": 2.5, "atr_pct": 0.024,
            "chg_1d": 0.012, "gap_flag": 0, "avg_trade_value_20d": 3e9, "high_60d": 120, "mdd_20d": -0.06,
            "beta_60d": 1.1, "below_ma60_days": 0, "trade_days_20d": 20, "close_pos": 0.7,
            "up_streak_days": 1, "up_streak_ret": 0.012, "vol_ratio_1d": 1.3}
    base.update(kw)
    return {k: ("" if v is None else str(v)) for k, v in base.items()}


def row(**kw):
    return sc._stock_row("X", feat("X", **kw))


# ---------- 參數 ----------

def test_params_weights_sum_to_one():
    assert set(P.technical["factor_weights"]) == {"industry_rs", "stock_rs", "ma_alignment", "ma60_slope", "macd",
                                                 "rsi", "dmi", "volume_price"}
    assert P.strategy["industry"]["n_main"] == 6 and P.strategy["weights"]["stock_cap_overrides"]["2330"] == 0.10
    assert sum(P.technical["factor_weights"].values()) == pytest.approx(1.0)
    assert P.technical["factor_weights"]["stock_rs"] == 0.20 and P.technical["factor_weights"]["volume_price"] == 0.15


def test_params_reject_bad_weights(tmp_path):
    import shutil
    for f in sc.PARAMS_DIR.iterdir():
        shutil.copy(f, tmp_path / f.name)
    t = (tmp_path / "strategy.yaml").read_text(encoding="utf-8").replace("tech: 0.30", "tech: 0.40")
    (tmp_path / "strategy.yaml").write_text(t, encoding="utf-8")
    with pytest.raises(ValueError, match="合計不是 1"):
        sc.load_params(tmp_path)


# ---------- 級距邊界（G3） ----------

@pytest.mark.parametrize("x,want", [(0.10, 100), (0.0999, 50), (0.05, 50), (0.0499, 0), (-0.05, 0),
                                    (-0.0501, -50), (-0.0999, -50), (-0.10, -100), (None, None)])
def test_rs_band(x, want):
    assert sc.band(x, P.technical["bands"]["rs"]) == want


@pytest.mark.parametrize("x,want", [(29.9, -100), (30, -70), (40, -40), (50, 40), (60, 100), (69.9, 100),
                                    (70, 60), (75, 20), (84.9, 20), (85, -20)])
def test_rsi_band_left_closed(x, want):
    assert sc.band(x, P.technical["bands"]["rsi"]) == want


@pytest.mark.parametrize("x,want", [(25, 1.2), (24.9, 1.0), (15, 1.0), (14.9, 0.6)])     # N5 10/23
def test_adx_coef(x, want):
    assert sc.band(x, P.technical["bands"]["adx_coef"]) == want


def test_ma_alignment_four_cases():
    cfg = P.technical["ma_alignment"]
    assert sc._ma_alignment(row(ma5=105, ma20=100, ma60=95), cfg) == 100
    assert sc._ma_alignment(row(ma5=105, ma20=100, ma60=100), cfg) == 40      # MA5 > MA20 ≤ MA60
    assert sc._ma_alignment(row(ma5=100, ma20=100, ma60=95), cfg) == -40      # MA5 ≤ MA20 > MA60
    assert sc._ma_alignment(row(ma5=90, ma20=95, ma60=100), cfg) == -100


def test_macd_three_dimensions():
    assert sc._macd(row(macd_dif=1, macd_dea=0.5, macd_hist=0.5, macd_hist_5d_ago=0.1), 33) == 99
    assert sc._macd(row(macd_dif=0.5, macd_dea=1, macd_hist=-0.5, macd_hist_5d_ago=-0.1), 33) == -99
    assert sc._macd(row(macd_dif=1, macd_dea=1, macd_hist=0, macd_hist_5d_ago=0), 33) == 0


# ---------- 技術分 ----------

def test_technical_hand_calc():
    """手算：產業 RS = 0.08 − 0.02 = +6% → 50；個股 RS = 0.05 − 0.08 = −3% → 0；多頭 100；斜率 3% → 50；
    MACD 99；RSI 62 → 100；DMI 100；量價第 5 條（量比 1.3、上漲、收盤位置 0.7、距 MA20 3%）+100。
    N5 10/23 權重：加權 = 0.10×50 + 0.20×0 + 0.20×100 + 0.10×50 + 0.10×99 + 0.05×100 + 0.10×100 + 0.15×100 = 69.9；
    ADX 25 → ×1.2（≥ 25）→ 83.88。ADX 20 → ×1.0 → 69.9。"""
    t = sc.score_technical(row(), 0.08, 0.02, P)
    assert t["factors"]["industry_rs"] == 50 and t["factors"]["stock_rs"] == 0
    assert t["volume_price_rule"] == "溫和放量上漲收強"
    assert t["weighted"] == pytest.approx(69.9) and t["adx_coef"] == 1.2
    assert t["overheat"] == 0 and t["score"] == pytest.approx(83.88)
    t2 = sc.score_technical(row(adx14=20), 0.08, 0.02, P)
    assert t2["adx_coef"] == 1.0 and t2["score"] == pytest.approx(69.9)


@pytest.mark.parametrize("kw,want", [
    (dict(vol_ratio_1d=1.6, chg_1d=-0.01, close_pos=0.3), -50),                  # 1：放量下跌（也符合第 2 條，取第 1 條）
    (dict(vol_ratio_1d=1.6, chg_1d=0.0, close_pos=0.3), -30),                    # 2：放量收弱
    (dict(vol_ratio_1d=1.6, chg_1d=0.02, close_pos=0.6, ma20_gap=0.10), 80),     # 3
    (dict(vol_ratio_1d=1.6, chg_1d=0.02, close_pos=0.5, ma20_gap=0.11), 20),     # 4
    (dict(vol_ratio_1d=1.6, chg_1d=0.02, close_pos=0.5, ma20_gap=0.05), -20),    # 原文沒列到 → 9
    (dict(vol_ratio_1d=1.5, chg_1d=0.02, close_pos=0.6, ma20_gap=0.05), 100),    # 5（1.5 屬 1.2–1.5）
    (dict(vol_ratio_1d=1.2, chg_1d=0.02, close_pos=0.59), 20),                   # 6
    (dict(vol_ratio_1d=1.2, chg_1d=-0.02), 0),                                   # 7（1.2 也屬 0.8–1.2）
    (dict(vol_ratio_1d=0.8, chg_1d=-0.02), 0),                                   # 7
    (dict(vol_ratio_1d=0.79, chg_1d=-0.02), -80),                                # 8
    (dict(vol_ratio_1d=0.79, chg_1d=0.02), -20),                                 # 9
    (dict(vol_ratio_1d=1.3, chg_1d=-0.02), -20),                                 # 9：溫和放量下跌
])
def test_volume_price_rules_from_n5(kw, want):
    assert sc._volume_price(row(**kw), P.technical["volume_price"])[0] == want


def test_vol_ratio_1d_fill_from_official_and_chips():
    rows = {"A": sc._stock_row("A", feat("A", vol_ratio_1d=None)), "B": sc._stock_row("B", feat("B", vol_ratio_1d=None))}
    notes = []
    sc.fill_vol_ratio_1d(rows, {"A": 3000.0}, {"A": {"volume_20d": "40000"}}, notes)
    assert rows["A"]["vol_ratio_1d"] == pytest.approx(1.5)          # 3000 ÷ (40000 ÷ 20)
    assert rows["B"]["vol_ratio_1d"] == pytest.approx(1.2)          # 退回 volume_ratio
    assert len(notes) == 2


def test_technical_na_penalty():
    t = sc.score_technical(row(rsi14=None, plus_di=None), 0.08, 0.02, P)
    assert set(t["na"]) == {"rsi", "dmi"}
    assert t["score"] == pytest.approx(t["weighted"] * t["adx_coef"] - 5.0)


def test_overheat_takes_heavier_level_and_caps_at_60():
    # RSI 90 → 40（不另加 75 的 20）；5 日 20% → 20；20 日 40% → 30；乖離 30% → 40；連漲 5 天 15% → 20 → 合計 150 → 上限 60
    pen, hits = sc.overheat(row(rsi14=90, ret_5d=0.2, ret_20d=0.4, ma20_gap=0.3, up_streak_days=5,
                                up_streak_ret=0.15), P)
    assert pen == 60 and any("RSI 過熱 −40" in h for h in hits) and not any("−20" in h and "RSI" in h for h in hits)
    pen, hits = sc.overheat(row(rsi14=78), P)
    assert pen == 20


def test_stall_detection():
    # 還原收盤 = 100 × 1.03 = 103；high_60d 105 → 距高點 1.9% < 3%；量比 1.8；漲幅 0.5%
    r = row(high_60d=105, vol_ratio_1d=1.8, chg_1d=0.005)
    assert sc.is_stall(r, P.strategy["entry"]["stall"]) is True
    assert sc.is_stall(row(high_60d=120, vol_ratio_1d=1.8, chg_1d=0.005), P.strategy["entry"]["stall"]) is False


# ---------- 籌碼（N4、G7、G8） ----------

def chips_row(**kw):
    base = {"foreign_net_5d": 600, "foreign_net_20d": 2500, "trust_net_5d": 400, "trust_net_20d": 1500,
            "dealer_net_5d": 150, "dealer_net_20d": 300, "volume_5d": 10000, "volume_20d": 50000,
            "foreign_hold_pct": 0.72, "foreign_hold_pct_20d_ago": 0.70, "days_5d": 5, "days_20d": 20}
    base.update(kw)
    return {k: ("" if v is None else str(v)) for k, v in base.items()}


def test_chips_hand_calc_listed():
    """外資 5 日 6% → 100；投信 5 日 4% → 100；自營 1.5% → 50；外資 20 日 5% → 100；投信 20 日 3% → 100；
    一致性：三類都 ≥ 1% → 100；持股 +2.0 百分點 → 100。加權 = 0.9×100 + 0.10×50 = 95。"""
    c = sc.score_chips(chips_row(), "上市", P)
    assert c["factors"]["dealer_5d"] == 50 and c["factors"]["consensus_5d"] == 100
    assert c["factors"]["hold_change_20d"] == 100 and c["score"] == pytest.approx(95.0)


def test_chips_otc_no_foreign_hold_is_skipped_not_penalised():
    c = sc.score_chips(chips_row(foreign_hold_pct=None, foreign_hold_pct_20d_ago=None), "上櫃", P)
    assert "hold_change_20d" in c["skipped"] and c["na"] == []
    assert c["score"] == pytest.approx((0.80 * 100 + 0.10 * 50) / 0.90, abs=0.01)


def test_chips_listed_missing_value_is_penalised():
    c = sc.score_chips(chips_row(trust_net_5d=None), "上市", P)
    assert set(c["na"]) == {"trust_5d", "consensus_5d"}
    assert c["score"] == pytest.approx((0.20 * 100 + 0.10 * 50 + 0.15 * 100 + 0.15 * 100 + 0.10 * 100) - 5.0)


@pytest.mark.parametrize("f,t,dl,want", [(0.02, 0.02, 0.02, 100), (0.02, 0.02, 0, 50), (0.02, -0.02, 0, 0),
                                         (0.02, 0, 0, 0), (-0.02, -0.02, 0, -50), (-0.02, -0.02, -0.02, -100),
                                         (0, 0, 0, 0)])
def test_chips_consensus(f, t, dl, want):
    c = sc.score_chips(chips_row(foreign_net_5d=f * 10000, trust_net_5d=t * 10000, dealer_net_5d=dl * 10000),
                       "上市", P)
    assert c["factors"]["consensus_5d"] == want


# ---------- 超跌反彈（v2.2 起移除） ----------

def test_rebound_disabled():
    r = row(ret_20d=-0.12, rsi14=30, chg_1d=0.01, vol_ratio_1d=1.3, macd_hist=-0.3, macd_hist_5d_ago=-0.5)
    assert "rebound" not in P.strategy
    assert sc.rebound_score(r, "neutral", True, False, P)[0] == 0
    assert sc.rebound_entry(r, 50, 0, "neutral", P) != []


# ---------- 篩選（B3） ----------

def test_trend_entry_gates():
    assert sc.trend_entry(row(), 60, P) == []
    assert any("技術分" in f for f in sc.trend_entry(row(), 39.9, P))
    assert any("當日漲幅" in f for f in sc.trend_entry(row(chg_1d=0.0701), 60, P))
    assert sc.trend_entry(row(chg_1d=0.07), 60, P) == []
    assert any("收盤位置" in f for f in sc.trend_entry(row(close_pos=0.39), 60, P))
    assert any("不追買：RSI" in f for f in sc.trend_entry(row(rsi14=81), 60, P))
    assert any("不追買：收盤" in f for f in sc.trend_entry(row(ma20_gap=0.16), 60, P))
    # ATR% 9% → 權重上限 0.6% ÷ (2.5 × 9%) = 2.67% < 3%
    assert any("ATR" in f for f in sc.trend_entry(row(atr_pct=0.09), 60, P))
    # 大盤濾網（W5，只用在 A 層）：大盤收盤 ≤ MA20 → 不買
    assert any("大盤" in f for f in sc.trend_entry(row(), 60, P, market_ok=False))
    assert sc.trend_entry(row(), 60, P, market_ok=True) == []


def test_chips_buy_conditions():
    good = sc.score_chips(chips_row(), "上市", P)
    assert sc.chips_buy_fails(chips_row(), good, "上市", P) == []
    weak = sc.score_chips(chips_row(foreign_net_5d=-100), "上市", P)
    assert any("外資" in f for f in sc.chips_buy_fails(chips_row(foreign_net_5d=-100), weak, "上市", P))
    no_t = sc.score_chips(chips_row(trust_net_5d=0), "上市", P)
    assert any("投信" in f for f in sc.chips_buy_fails(chips_row(trust_net_5d=0), no_t, "上市", P))
    assert sc.chips_buy_fails({}, {"score": None, "factors": {}, "skipped": []}, "上市", P) != []


def test_assign_tier():
    """A：門檻與籌碼都過；B：技術 ≥ 30、AI > 50、站上 MA20、RSI ≤ 80、無量能停滯；C：AI > 50、漲幅 ≤ 7%。"""
    r = row()
    base = {"eligibility_fails": [], "trend_entry_fails": [], "chips_buy_fails": [], "ai_momentum": 60.0,
            "tech": {"score": 40.0}}
    assert sc.assign_tier(base, r, P) == "A"
    b = {**base, "trend_entry_fails": ["技術分"]}
    assert sc.assign_tier(b, r, P) == "B"
    assert sc.assign_tier({**b, "tech": {"score": 29.9}}, r, P) == "C"
    assert sc.assign_tier({**b, "ai_momentum": 50.0}, r, P) is None
    assert sc.assign_tier(b, row(ma20_gap=-0.01), P) == "C"
    assert sc.assign_tier(b, row(chg_1d=0.08), P) is None
    assert sc.assign_tier({**base, "eligibility_fails": ["x"]}, r, P) is None


def test_eligibility():
    assert sc.eligibility(row(), D, True, 50.0, None, None, P) == []
    assert any("日期" in f for f in sc.eligibility(row(date="2026-10-19"), D, True, 50.0, None, None, P))
    assert any("成交天數" in f for f in sc.eligibility(row(trade_days_20d=19), D, True, 50.0, None, None, P))
    assert any("停牌" in f for f in sc.eligibility(row(), D, False, 50.0, None, None, P))
    assert any("後 20%" in f for f in sc.eligibility(row(), D, True, 19.9, None, None, P))
    assert any("news_score" in f for f in sc.eligibility(row(), D, True, 50.0, -60, None, P))
    assert any("MOPS" in f for f in sc.eligibility(row(), D, True, 50.0, None, "x", P))


def test_news_files_after_d_are_read(tmp_path, monkeypatch):
    """10/20 的評分在 10/21 凌晨跑時，新聞檔名是 10/21（抓取日），也要讀到。"""
    import config
    monkeypatch.setattr(config, "NEWS_DIR", str(tmp_path))
    (tmp_path / "2026-10-21.jsonl").write_text('{"source": "mops", "title": "x"}\n', encoding="utf-8")
    (tmp_path / "2026-10-26.jsonl").write_text('{"source": "mops", "title": "too late"}\n', encoding="utf-8")
    items = sc.load_news_items(D)
    assert [it["title"] for it in items] == ["x"]


def test_mops_keywords_within_window():
    items = [{"source": "mops", "published_at": "2026-10-19T17:00:00+08:00", "title": "A 公司：公告停工", "codes": ["A"]},
             {"source": "mops", "published_at": "2026-10-01T17:00:00+08:00", "title": "B 公司：違約", "codes": ["B"]},
             {"source": "cna", "published_at": "2026-10-19T17:00:00+08:00", "title": "C 違約", "codes": ["C"]},
             {"source": "mops", "published_at": "2026-10-20T17:00:00+08:00", "title": "D 公司：董事會決議", "codes": ["D"]}]
    hit = sc.mops_negative(items, D, 5, P.strategy["eligibility"]["mops_negative_keywords"], {"A", "B", "C", "D"})
    assert set(hit) == {"A"}


# ---------- 市場狀態（B11） ----------

def test_regime_labels():
    on = sc.score_regime({"taiex_ma20_gap": 0.04, "taiex_vol_pct_252": 0.1, "nasdaq_ret_1d": 0.012,
                          "sox_ret_1d": 0.02}, P)
    assert on["label"] == "risk_on" and on["score"] == pytest.approx((15 * 100 + 10 * 90 + 10 * 100) / 35, abs=0.1)
    off = sc.score_regime({"taiex_ma20_gap": -0.05, "taiex_vol_pct_252": 0.9, "nasdaq_ret_1d": -0.03,
                           "sox_ret_1d": -0.04}, P)
    assert off["label"] == "risk_off"
    assert sc.score_regime({}, P)["label"] == "neutral"


@pytest.mark.parametrize("atv,want", [(4e9, 100), (3.5e9, 60), (1.1e9, 30), (0.5e9, 0)])
def test_risk_liquidity_from_order_size(atv, want):
    """下單金額 = 10 億 × 3.5% = 3,500 萬；占 20 日均成交金額 < 1% → 100、1–3% → 60、3–5% → 30、> 5% → 0。"""
    r = row(avg_trade_value_20d=atv, atr_pct=0.01)
    # ATR% 1% → 100；跳空 N/A → 流動性與 ATR 依 20：30 加權
    assert sc.risk_f4_stock(r, P, 1e9) == pytest.approx((0.2 * want + 0.3 * 100) / 0.5)


def test_percentile():
    p = sc.percentile({"a": 1, "b": 2, "c": 3, "d": None})
    assert p == {"a": 0.0, "b": 50.0, "c": 100.0, "d": None}
    assert sc.percentile({"a": 5})["a"] == 50.0


# ---------- 整天：產業動能、AIMomentumScore、入選 ----------

def _universe():
    """3 個子產業：S1 強（6 檔）、S2 中（5 檔）、S3 弱（4 檔）。"""
    imap, feats = {}, {}
    plan = {"S1": (6, 0.10), "S2": (5, 0.05), "S3": (4, -0.04)}
    for s, (n, r20) in plan.items():
        for i in range(n):
            c = f"{s}{i}"
            imap[c] = {"code": c, "name": c, "market": "上市", "parent_industry": "P", "sub_industry": s}
            feats[c] = feat(c, ret_20d=r20 + i * 0.002, ret_5d=r20 / 3, avg_trade_value_20d=1e9 * (i + 1))
    return imap, feats


def test_score_day_end_to_end():
    imap, feats = _universe()
    mkt = {"taiex_ret_20d": 0.02, "taiex_ret_5d": 0.005, "taiex_ma20_gap": 0.0, "taiex_vol_pct_252": 0.5,
           "nasdaq_ret_1d": 0.0, "sox_ret_1d": 0.0}
    res = sc.score_day(D, features=feats, chips={}, market=mkt, official_volume={}, news_items=[],
                       industry_map=imap)
    ranks = [it["sub_industry"] for it in res["industries"]]
    assert ranks == ["S1", "S2", "S3"] and [it["rank"] for it in res["industries"]] == [1, 2, 3]
    s1 = res["industries"][0]
    assert s1["parts"]["rs20"] == 100.0 and s1["parts"]["chips"] is None and s1["parts"]["news"] is None
    st = res["stocks"]["S10"]
    assert st["ai_parts"]["news"] is None and st["ai_parts"]["chips"] is None
    # 新聞、籌碼沒有 → 技術、產業、風險依比例放大（0.30、0.15、0.15 → 0.5、0.25、0.25）
    p = st["ai_parts"]
    assert st["ai_momentum"] == pytest.approx(0.5 * p["tech"] + 0.25 * p["industry"] + 0.25 * p["risk"], abs=0.01)
    assert any("新聞模式" in n for n in res["notes"]) and any("籌碼" in n for n in res["notes"])
    # 流動性後 20%：每個子產業成交金額最小的那檔（1e9）中，103 檔（這裡 15 檔）百分位最低的 3 檔不合格
    bad = [c for c, s in res["stocks"].items() if any("後 20%" in f for f in s["eligibility_fails"])]
    assert set(bad) == {"S10", "S20", "S30"}
    assert all(s["tier"] in ("A", "B", "C", None) for s in res["stocks"].values())
    assert all(s["tier"] is None for c, s in res["stocks"].items() if c in bad)


def test_select_industries_top6_without_threshold():
    """V2：主力子產業 = 產業動能前 6 名，不看可買檔數（名額不足由 B、C 層遞補）。"""
    res = {"industries": [{"sub_industry": x, "score": 90 - 10 * i, "rank": i + 1, "n_trend_eligible": i % 3}
                          for i, x in enumerate("ABCDEFGH")]}
    sel = sc.select_industries(res, P)
    assert sel["selected"] == list("ABCDEF") and sel["relaxed_to_three"] == []


def test_save_scores_roundtrip(tmp_path):
    imap, feats = _universe()
    res = sc.score_day(D, features=feats, chips={}, market={}, official_volume={}, news_items=[], industry_map=imap)
    path = sc.save_scores(res, out_dir=str(tmp_path))
    import json
    back = json.loads(open(path, encoding="utf-8").read())
    assert back["date"] == D.isoformat() and len(back["stocks"]) == 15


# ---------------------------------------------------------------- 新聞分數（B13，P-A18）

def _write_news_scores(tmp_path, rows, status="ok", meta=True):
    d = tmp_path / "news_scores"
    d.mkdir(exist_ok=True)
    if rows is not None:
        with open(d / f"{D.isoformat()}.csv", "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["code", "news_score", "n_items", "n_events", "top_item_ids", "status"])
            for r in rows:
                w.writerow(r)
    if meta:
        (d / f"{D.isoformat()}.meta.json").write_text(json.dumps({"status": status}), encoding="utf-8")
    return d


def test_load_news_scores_statuses(tmp_path):
    d = _write_news_scores(tmp_path, [("2330", 58.5, 3, 1, "ev:a:2330", "ok"), ("2454", 0, 0, 0, "", "no_news"),
                                      ("3661", 0, 1, 1, "", "llm_failed")], status="partial")
    out, st, notes = sc.load_news_scores(D, d)
    assert st == "partial" and out == {"2330": 58.5, "2454": 0.0, "3661": None}
    assert "1 檔評分失敗" in notes[0]


def test_load_news_scores_missing_or_failed(tmp_path):
    assert sc.load_news_scores(D, tmp_path / "none")[:2] == ({}, "missing")
    d = _write_news_scores(tmp_path, [("2330", 50, 1, 1, "", "ok")], status="failed")
    out, st, notes = sc.load_news_scores(D, d)
    assert out == {} and st == "failed" and "failed" in notes[0]


def test_load_news_scores_sample_fixture():
    import shutil, tempfile
    with tempfile.TemporaryDirectory() as t:
        shutil.copy(Path(__file__).parent / "fixtures" / "contracts" / "news_scores_sample.csv",
                    Path(t) / f"{D.isoformat()}.csv")
        out, st, _ = sc.load_news_scores(D, t)
    assert st == "ok" and out["2330"] == pytest.approx(58.56) and out["3661"] == 0.0


def _params_news(mode):
    P = copy.deepcopy(sc.load_params())
    P.strategy["news"]["mode"] = mode
    return P


def test_news_on_uses_scores_and_eligibility():
    imap, feats = _universe()
    ns = {c: 0.0 for c in imap}
    ns.update({"S10": 80.0, "S11": -70.0})
    res = sc.score_day(D, features=feats, chips={}, market={}, official_volume={}, news_items=[], industry_map=imap,
                       news_scores=ns, params=_params_news("on"))
    st = res["stocks"]
    assert res["news_mode"] == "on" and st["S10"]["ai_parts"]["news"] == 90.0
    assert any("news_score" in f for f in st["S11"]["eligibility_fails"])           # ≤ −60 不買
    s1 = next(it for it in res["industries"] if it["sub_industry"] == "S1")
    assert s1["parts"]["news"] is not None


def test_news_shadow_does_not_change_selection():
    imap, feats = _universe()
    ns = {c: -90.0 for c in imap}
    base = sc.score_day(D, features=feats, chips={}, market={}, official_volume={}, news_items=[], industry_map=imap,
                        params=_params_news("off"))
    sh = sc.score_day(D, features=feats, chips={}, market={}, official_volume={}, news_items=[], industry_map=imap,
                      news_scores=ns, params=_params_news("shadow"))
    assert sh["stocks"]["S10"]["news_score"] == -90.0                                 # 有記錄
    for c in imap:
        assert sh["stocks"][c]["ai_momentum"] == base["stocks"][c]["ai_momentum"]
        assert sh["stocks"][c]["eligibility_fails"] == base["stocks"][c]["eligibility_fails"]


def test_news_on_but_missing_file_drops_weight(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "NEWS_SCORES_DIR", str(tmp_path / "nothing"))
    imap, feats = _universe()
    res = sc.score_day(D, features=feats, chips={}, market={}, official_volume={}, news_items=[], industry_map=imap,
                       params=_params_news("on"))
    assert res["news_mode"] == "on_missing" and res["news_status"] == "missing"
    p = res["stocks"]["S10"]["ai_parts"]
    assert res["stocks"]["S10"]["ai_momentum"] == pytest.approx(0.5 * p["tech"] + 0.25 * p["industry"] + 0.25 * p["risk"],
                                                               abs=0.01)
    assert any("沒有可用的新聞分數" in n for n in res["notes"])


def test_chips_floor_blocks_any_tier():
    """v3.2.2：籌碼分數 < tiers.chips_min（−10；出場門檻 −20，中間留緩衝）→ 任何層級都不買；籌碼 N/A 不擋。"""
    r = row()
    base = {"eligibility_fails": [], "trend_entry_fails": ["技術分"], "chips_buy_fails": [], "ai_momentum": 60.0,
            "tech": {"score": 40.0}}
    assert P.strategy["tiers"]["chips_min"] == -10 > P.strategy["exits"]["chips_exit_max"]
    assert sc.assign_tier({**base, "chips": {"score": -22.5}}, r, P) is None
    assert sc.assign_tier({**base, "chips": {"score": -20.0}}, r, P) is None
    assert sc.assign_tier({**base, "chips": {"score": -10.0}}, r, P) == "B"
    assert sc.assign_tier({**base, "chips": {"score": None}}, r, P) == "B"


def test_mops_text_ignores_template_and_empty_fields():
    """v3.2.3（Q-1029-01）：範本選項說明、欄位名稱、內容為「無」的欄位與「無保留意見」都不算；實際填寫的「解任」仍算。"""
    kw = P.strategy["eligibility"]["mops_negative_keywords"]
    tpl = {"source": "mops", "published_at": "2026-10-27T17:00:00+08:00", "codes": ["3037"],
           "title": "欣興：公告本公司董事會通過設置營運長",
           "summary": "1.人員變動別（請輸入發言人、代理發言人、重要營運主管）:營運長 2.異動情形（請輸入「辭職」、"
                      "「職務調整」、「新任」或「解任」）:新任 3.其他應敘明事項:無"}
    indep = {"source": "mops", "published_at": "2026-10-27T17:00:00+08:00", "codes": ["2327"], "title": "國巨：捐贈",
             "summary": "1.事實發生日:115/10/27 2.表示反對或保留意見之獨立董事姓名及簡歷:無 3.會計師意見:無保留意見"}
    real = {"source": "mops", "published_at": "2026-10-27T17:00:00+08:00", "codes": ["2303"], "title": "公告董事異動",
            "summary": "1.異動情形（請輸入「辭職」或「解任」）:解任 2.其他應敘明事項:無"}
    hit = sc.mops_negative([tpl, indep, real], date(2026, 10, 28), 5, kw, {"3037", "2327", "2303"})
    assert set(hit) == {"2303"} and "解任" in hit["2303"]


def test_regime_force_risk_off_by_ma20_gap():
    """v3.2.7：加權指數距月線 < force_risk_off_ma20_gap 時直接判定 risk_off（11/6 距月線 −13.9%、美股反彈 → 原本 neutral）。"""
    import copy
    m = {"taiex_ma20_gap": -0.139, "taiex_vol_pct_252": 0.2, "nasdaq_ret_1d": 0.02, "sox_ret_1d": 0.042}
    P_off = copy.deepcopy(P)
    P_off.strategy["regime"]["force_risk_off_ma20_gap"] = None
    assert sc.score_regime(m, P_off)["label"] != "risk_off"
    assert sc.score_regime(m, P)["label"] == "risk_off"        # 策略組 11/9 六 (a)：預設 −8%
    P2 = copy.deepcopy(P)
    P2.strategy["regime"]["force_risk_off_ma20_gap"] = -0.08
    r = sc.score_regime(m, P2)
    assert r["label"] == "risk_off" and "直接判定 risk_off" in r["notes"][0]
