"""A5 事實層的測試：產生的 sources／observations 符合官方 schema，並能組成通過完整檢查的 D-Plan。

執行：python -m pytest tests/test_observations.py -v
"""
import copy
import csv
import json
import math
from datetime import date
from pathlib import Path

import pytest

import config
import observations as obs
from derive_orders import derive_orders, project
from dplan_builder import build_dplan, dplan_filename
from dplan_check import check_dplan, check_schema

FIX = Path(__file__).parent / "fixtures" / "contracts"
TEAM = "TEAM_042"
META = {"model_provider": "other", "model_version": "rule-based-fallback",
        "run_started_at": "2026-10-27T19:30:00+08:00", "run_completed_at": "2026-10-27T19:31:00+08:00",
        "code_version": "git:abc1234"}
EXTRA = ["ma5", "ma20", "ma60", "rsi14", "atr14", "atr_pct", "gap_flag", "avg_trade_value_20d"]


def _json(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def _close(name):
    with open(FIX / name, encoding="utf-8-sig", newline="") as f:
        return {r["code"]: float(r["close"]) for r in csv.DictReader(f)}


def write_features(tmp_path, day, blanks=None):
    """以 features_sample.csv 為底，加上 P-A6 欄位；blanks = {代號: [要留空或填 nan 的欄位]}。"""
    blanks = blanks or {}
    rows = list(csv.DictReader(open(FIX / "features_sample.csv", encoding="utf-8-sig", newline="")))
    out = tmp_path / f"{day}.csv"
    with open(out, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]) + EXTRA)
        w.writeheader()
        for i, r in enumerate(rows):
            r["date"] = day
            r.update({"ma5": 100 + i, "ma20": 99 + i, "ma60": 98 + i, "rsi14": 40 + i, "atr14": 2.5,
                      "atr_pct": 0.021, "gap_flag": 0, "avg_trade_value_20d": 1.5e9 + i})
            for k in blanks.get(r["code"], []):
                r[k] = "nan" if k == "rsi14" else ""
            w.writerow(r)
    (tmp_path / f"{day}.sources.json").write_text(
        (FIX / "features_sample.sources.json").read_text(encoding="utf-8"), encoding="utf-8")
    return out


def write_official(tmp_path, day, name):
    out = tmp_path / f"official_{day}.csv"
    out.write_text((FIX / name).read_text(encoding="utf-8-sig"), encoding="utf-8")
    return out


@pytest.fixture
def day1(tmp_path):
    state = _json("portfolio_state_day1.json")
    pc = _close("official_sample.csv")
    feats = write_features(tmp_path, "2026-10-23")
    off = write_official(tmp_path, "2026-10-23", "official_sample.csv")
    return state, pc, _json("official_sample.sources.json"), feats, off


@pytest.fixture
def hold(tmp_path):
    state = _json("portfolio_state_expected.json")
    state["source"] = "datapack"
    pc = _close("official_T_sample.csv")
    feats = write_features(tmp_path, "2026-10-27", blanks={"2330": ["ma60", "rsi14"]})
    off = write_official(tmp_path, "2026-10-27", "official_T_sample.csv")
    return state, pc, _json("official_sample.sources.json"), feats, off


def _all_values_finite(facts):
    return all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
               for o in facts.observations for v in o["values"].values())


# ---------------------------------------------------------------- 內容

def test_day1_candidates(day1):
    state, pc, srcs, feats_path, off = day1
    feats = obs.load_features(feats_path)[0]
    cands = obs.default_candidates(obs.load_universe(), pc, feats, limit=25)
    assert len(cands) == 25
    f = obs.build_facts(date(2026, 10, 27), state, pc, srcs, candidates=cands,
                        features_path=feats_path, official_path=off)
    assert obs.check_facts(f) == [] and _all_values_finite(f)
    assert len(f.observations) == 2 + 25 and set(f.stock_obs) == set(cands)
    assert {s["authority"] for s in f.sources} == {"twse", "tpex", "vendor"}
    o = f.observations[2]
    assert o["obs_id"] == f"O_{cands[0]}" and o["topic"] == "stock"
    assert {"close", "lot_pct_of_nav", "trade_value", "vwap", "ret_5d", "rsi14"} <= set(o["values"])
    assert "shares" not in o["values"]
    assert "src_features" in o["source_ref"] and "官方收盤價" in o["statement"]


def test_hold_covers_every_holding(hold):
    state, pc, srcs, feats, off = hold
    f = obs.build_facts(date(2026, 10, 28), state, pc, srcs, features_path=feats, official_path=off)
    assert obs.check_facts(f) == []
    assert set(state["holdings"]) <= set(f.stock_obs)
    v = f.stock_values["2330"]
    assert v["shares"] == state["holdings"]["2330"] and v["weight"] == pytest.approx(15000 * 1490 / state["nav"], abs=1e-6)
    assert "ma60" not in v and "rsi14" not in v, "N/A（空白、nan）不寫入 values"
    assert "src_datapack" in f.observations[1]["source_ref"]           # 組合現況引用 DataPack
    assert "src_datapack" in next(o for o in f.observations if o["obs_id"] == "O_2330")["source_ref"]
    assert f.refs_for("2330") == ["O_2330", "O_portfolio"]


def test_budget_holdings_first_and_reserve(hold):
    state, pc, srcs, feats, off = hold
    universe = obs.load_universe()
    cands = [u["code"] for u in universe if u["code"] not in state["holdings"]] + ["9999"]
    pc = dict(pc, **{c: 100.0 for c in cands if c not in pc and c != "9999"})    # 範例只有 26 檔價格，補上假價格
    f = obs.build_facts(date(2026, 10, 28), state, pc, srcs, candidates=cands, features_path=feats,
                        official_path=off, max_observations=30, reserve=2)
    n_hold = len(state["holdings"])
    assert len(f.observations) == 30 - 2                                 # 留 2 筆名額
    assert set(state["holdings"]) <= set(f.stock_obs)
    assert len([c for c in f.stock_obs if c not in state["holdings"]]) == 30 - 2 - 2 - n_hold
    assert f.omitted and any("名額不足" in n for n in f.notes)
    assert "9999" not in f.omitted and any("9999 沒有 T-1 收盤價" in n for n in f.notes)   # 沒有價格的先略過


def test_stale_features_not_used(day1, tmp_path):
    state, pc, srcs, _, off = day1
    stale = write_features(tmp_path, "2026-10-22")
    f = obs.build_facts(date(2026, 10, 27), state, pc, srcs, candidates=["2330"], features_path=stale, official_path=off)
    assert any("不是 T-1" in n for n in f.notes)
    assert "ret_5d" not in f.stock_values["2330"] and all(s["authority"] != "vendor" for s in f.sources)


def test_non_official_price_source(day1):
    state, pc, srcs, feats, off = day1
    srcs = srcs + [{"authority": "vendor", "name": "Yahoo", "url": "https://finance.yahoo.com/",
                    "content_as_of": "2026-10-23T13:30:00+08:00"}]
    f = obs.build_facts(date(2026, 10, 27), state, pc, srcs, price_ref={"2330": 2}, candidates=["2330", "2454"],
                        features_path=feats, official_path=off)
    o = next(x for x in f.observations if x["obs_id"] == "O_2330")
    assert o["source_ref"][0] == "src_price_3" and "收盤價" in o["statement"] and "官方收盤價" not in o["statement"]
    assert "trade_value" not in o["values"], "價格不是官方來源時，不放官方價量的數字"
    assert "官方收盤價" in next(x for x in f.observations if x["obs_id"] == "O_2454")["statement"]


def test_unused_sources_removed(day1):
    state, pc, srcs, _, off = day1
    srcs = srcs + [{"authority": "vendor", "name": "未用到", "url": "https://finance.yahoo.com/",
                    "content_as_of": "2026-10-23T13:30:00+08:00"}]
    f = obs.build_facts(date(2026, 10, 27), state, pc, srcs, candidates=["2330"], official_path=off)
    # 涵蓋事實引用全部價格來源，所以第三筆仍在；沒有特徵表 → 沒有 vendor 特徵來源
    assert [s["source_id"] for s in f.sources] == ["src_price_1", "src_price_2", "src_price_3"]
    assert "src_features" not in {r for o in f.observations for r in o["source_ref"]}


def test_holding_without_price(hold):
    state, pc, srcs, feats, off = hold
    pc = {k: v for k, v in pc.items() if k != "2330"}
    f = obs.build_facts(date(2026, 10, 28), state, pc, srcs, features_path=feats, official_path=off)
    assert "2330" not in f.stock_obs and any("2330" in n for n in f.notes)
    assert "沒有收盤價" in f.observations[1]["statement"]
    assert obs.check_facts(f) == []


def test_check_facts_catches_problems(day1):
    state, pc, srcs, feats, off = day1
    f = obs.build_facts(date(2026, 10, 27), state, pc, srcs, candidates=["2330"], features_path=feats, official_path=off)
    bad = copy.deepcopy(f)
    bad.observations[0]["statement"] = "短"
    bad.observations[1]["values"]["x"] = float("nan")
    bad.observations[2]["source_ref"] = ["src_none"]
    errs = obs.check_facts(bad)
    assert len(errs) == 3


def test_add_rejects_empty_and_over_limit(day1):
    state, pc, srcs, feats, off = day1
    f = obs.build_facts(date(2026, 10, 27), state, pc, srcs, max_observations=3, reserve=0, official_path=off)
    with pytest.raises(ValueError):
        f.add("O_x", "market", "沒有數值的事實", {"a": None}, ["src_price_1"])
    f.add("O_mkt", "market", "TAIEX 收 23,412.5 點", {"taiex": 23412.5}, ["src_price_1"])
    with pytest.raises(ValueError):
        f.add("O_y", "market", "已經超過上限的事實", {"a": 1}, ["src_price_1"])


def test_empty_price_sources_raises(day1):
    state, pc, _, _, _ = day1
    with pytest.raises(ValueError):
        obs.build_facts(date(2026, 10, 27), state, pc, [])


# ---------------------------------------------------------------- 組成 D-Plan

def test_facts_build_valid_dplan(hold):
    """全數續抱：market_view 與推論都引用事實層的 O 編號，經單一出口 0 錯誤。"""
    state, pc, srcs, feats, off = hold
    f = obs.build_facts(date(2026, 10, 28), state, pc, srcs, features_path=feats, official_path=off)
    infs, no_trade = [], []
    for c in sorted(state["holdings"]):
        infs.append({"inf_id": f"I_{c}", "premise_refs": f.refs_for(c), "logic": f"測試情境：{c} 依事實層的價格與持股事實，今日不調整部位，維持原持股續抱",
                     "conclusion": f"{c} 續抱", "counter_evidence": None})
        no_trade.append({"ticker": c, "reason_refs": [f"I_{c}"], "reason": "續抱"})
    p = project(state, [], pc)
    mv = {"basis_refs": f.market_obs, "logic": "測試情境：依組合現況與市場涵蓋事實，今日不做任何調整，維持中性", "regime": "neutral", "stance": "neutral",
          "posture": {"net_exposure_intent": "hold", "target_cash_pct_range": [0.02, 0.15]},
          "counter_evidence": None}
    pay = f.payload()
    dplan = build_dplan(date(2026, 10, 28), pay["sources"], pay["observations"], mv, infs, [], no_trade,
                        derive_orders([], state, pc), META, team_id=TEAM)
    assert check_schema(dplan) == []
    assert check_dplan(dplan, state, pc, dplan_filename("2026-10-28", TEAM)) == []
    assert p["cash_pct"] == pytest.approx(state["cash"] / state["nav"])
    assert dplan["observations"][0]["obs_id"] == "O1" and dplan["sources"][0]["source_id"] == "S1"


def test_for_run(hold, monkeypatch, tmp_path):
    import run_all
    state, pc, srcs, feats, off = hold
    (tmp_path / "official").mkdir()
    (tmp_path / "official" / "2026-10-27.csv").write_text(off.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(config, "OFFICIAL_DIR", str(tmp_path / "official"))
    run = run_all.DailyRun(phase="evening", trade_date=date(2026, 10, 28), prev_date=date(2026, 10, 27))
    run.universe, run.state, run.prev_close, run.price_sources = obs.load_universe(), state, pc, srcs
    run.features_path = str(feats)
    f = obs.for_run(run)
    assert obs.check_facts(f) == []
    assert set(state["holdings"]) <= set(f.stock_obs)
    assert "trade_value" in f.stock_values["2330"]
    assert len(f.observations) <= config.MAX_OBSERVATIONS - config.OBS_RESERVED
