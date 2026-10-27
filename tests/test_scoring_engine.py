"""評分引擎決策來源（scoring_engine）經過 run_all 單一出口的整合測試。

用共用範例情境（官方價量 26 檔、第一天全現金），分數用人工造的（每檔都通過門檻），
確認：第一天建倉 24 檔、通過 check_dplan、結束代碼 0、持股紀錄與本週主力子產業存檔。
"""
import csv
import json
from datetime import date, datetime
from pathlib import Path

import pytest

import config
import run_all
import scoring
import scoring_engine
from test_run_all import EVENING_DAY1, FIX, TZ, env, put_datapack, put_official, recheck, registry, rows  # noqa: F401

P = scoring.load_params()


def fake_scores():
    codes = [r["code"] for r in csv.DictReader(open(FIX / "official_sample.csv", encoding="utf-8-sig"))]
    stocks, inds = {}, []
    for i in range(6):
        sub = f"S{i}"
        inds.append({"sub_industry": sub, "score": 90.0 - 5 * i, "rank": i + 1,
                     "parts": {"rs20": 80.0, "rs5": 70.0, "chips": 55.0, "tech_health": 60.0}})
    for k, c in enumerate(codes):
        sub = f"S{k % 6}"
        stocks[c] = {"code": c, "name": c, "sub_industry": sub, "ai_momentum": 80.0 - k, "trend_ok": True, "tier": "A",
                     "rebound_ok": False, "rebound_rank": None, "eligibility_fails": [], "trend_entry_fails": [],
                     "tech": {"score": 60.0, "overheat": 0.0, "adx_coef": 1.0}, "chips": {"score": 20.0},
                     "risk": {"score": 70.0}, "ai_parts": {"industry": 80.0},
                     "rebound": {"score": 0, "why": []},
                     "raw": {"atr_pct": 0.02, "chg_1d": 0.01, "ret_20d": 0.05}}
    return {"date": "2026-10-23", "stocks": stocks, "industries": inds, "taiex_ret_5d": 0.0,
            "regime": {"label": "neutral", "score": 10.0, "parts": {"taiex_ma20": 0.0}}, "mops_negative": {}}


def scoring_registry(save=False):
    reg = registry()
    reg["scoring"] = (lambda run, fb=None: scoring_engine.build(run, scores=fake_scores(), P=P, etf_holdings={},
                                                               save=save), False)
    return reg


def test_day1_scoring_passes_and_is_primary(env, monkeypatch):
    monkeypatch.setattr(config, "DECISION_SOURCES", ("llm", "scoring", "fallback"))
    put_official(env, "2026-10-23")
    put_datapack(env, "datapack_day1.json", "2026-10-27")
    res = run_all.run_daily(EVENING_DAY1, offline=True, registry=scoring_registry())
    assert res.exit_code == run_all.EXIT_PRIMARY and res.kind == "scoring", res.run.notes
    assert recheck(res) == []
    d = res.dplan
    assert len(d["orders"]) == 24 and {o["side"] for o in d["orders"]} == {"BUY"}
    assert d["agent_metadata"]["model_version"] == config.SCORING_MODEL_VERSION
    assert d["market_view"]["posture"]["net_exposure_intent"] == "increase"
    assert "scoring:通過" in res.run.tried
    assert rows(env / "logs/submissions.csv")[-1]["kind"] == "scoring"


def test_strategy_file_saved_with_roles_and_selection(env, monkeypatch):
    monkeypatch.setattr(config, "DECISION_SOURCES", ("llm", "scoring", "fallback"))
    put_official(env, "2026-10-23")
    put_datapack(env, "datapack_day1.json", "2026-10-27")
    res = run_all.run_daily(EVENING_DAY1, offline=True, registry=scoring_registry(save=True))
    assert res.exit_code == run_all.EXIT_PRIMARY
    s = json.loads((env / "state/strategy_2026-10-23.json").read_text(encoding="utf-8"))
    assert s["weekly"]["selected"] == [f"S{i}" for i in range(6)]
    assert len(s["planned"]["2026-10-27"]) == 24 and set(s["planned"]["2026-10-27"].values()) == {"main", "main+best"}
    assert len(s["weekly"]["best"]) == 2                     # 全池最佳 2 檔記在每週紀錄，非調整日沿用（U16）


def test_scoring_unavailable_without_features_falls_back(env, monkeypatch):
    monkeypatch.setattr(config, "DECISION_SOURCES", ("llm", "scoring", "fallback"))
    put_official(env, "2026-10-23")
    put_datapack(env, "datapack_day1.json", "2026-10-27")
    res = run_all.run_daily(EVENING_DAY1, offline=True, registry=registry())
    assert res.exit_code == run_all.EXIT_FALLBACK and "scoring:無法使用" in res.run.tried


def test_market_and_industry_facts_are_cited(env, monkeypatch):
    """A5'：有市場層與特徵時，D-Plan 有市場事實與子產業事實，產業推論與 market_view 引用它們。"""
    import observations as obs
    monkeypatch.setattr(config, "DECISION_SOURCES", ("llm", "scoring", "fallback"))
    put_official(env, "2026-10-23")
    put_datapack(env, "datapack_day1.json", "2026-10-27")
    feat_dir = env / "data/features"
    feat_dir.mkdir(parents=True, exist_ok=True)
    rows_ = list(csv.DictReader(open(FIX / "features_sample.csv", encoding="utf-8-sig", newline="")))
    with open(feat_dir / "2026-10-23.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows_[0]))
        w.writeheader()
        for r in rows_:
            w.writerow(dict(r, date="2026-10-23"))
    (feat_dir / "2026-10-23.sources.json").write_text((FIX / "features_sample.sources.json").read_text(encoding="utf-8"),
                                                     encoding="utf-8")
    mdir = env / "data/market"
    mdir.mkdir(parents=True)
    (mdir / "2026-10-23.json").write_text(json.dumps({"taiex_close": 23000.0, "taiex_ret_5d": 0.01,
                                                      "taiex_ret_20d": 0.03, "taiex_ma20_gap": 0.02}), encoding="utf-8")
    (mdir / "2026-10-23.sources.json").write_text(json.dumps([{"authority": "vendor", "name": "Yahoo Finance 指數日線",
                                                               "url": "https://finance.yahoo.com/",
                                                               "content_as_of": "2026-10-23T13:30:00+08:00"}]),
                                                  encoding="utf-8")
    sc = fake_scores()
    sc["regime"]["taiex_ret_20d"] = 0.03
    sc["taiex_ret_20d"], sc["taiex_ret_5d"] = 0.03, 0.01
    for i, it in enumerate(sc["industries"]):
        it.update({"n_members": 5, "n_scored": 4, "ret_20d": 0.05 - 0.01 * i, "ret_5d": 0.01, "rs20": 0.02 - 0.01 * i,
                   "rs5": 0.0})
    reg = registry()
    reg["scoring"] = (lambda run, fb=None: scoring_engine.build(run, scores=sc, P=P, etf_holdings={}, save=False), False)
    res = run_all.run_daily(EVENING_DAY1, offline=True, registry=reg)
    assert res.exit_code == run_all.EXIT_PRIMARY and res.kind == "scoring", res.run.notes
    assert recheck(res) == []
    d = res.dplan
    topics = {o["obs_id"]: o["topic"] for o in d["observations"]}
    assert list(topics.values()).count("industry") == 6 and list(topics.values()).count("market") == 1
    market_id = next(k for k, v in topics.items() if v == "market")
    assert d["market_view"]["basis_refs"][0] == market_id
    ind_ids = {k for k, v in topics.items() if v == "industry"}
    ind_infs = [i for i in d["inferences"] if "列為主力子產業" in i["conclusion"]]
    assert len(ind_infs) == 6 and all(i["premise_refs"][0] in ind_ids for i in ind_infs)
    buy_infs = [i for i in d["inferences"] if i["conclusion"].startswith("新建")]
    assert buy_infs and all(set(i["premise_refs"]) & ind_ids for i in buy_infs)
    o = next(o for o in d["observations"] if o["topic"] == "industry")
    assert "相對 TAIEX" in o["statement"] and "benchmark_ret_20d" in o["values"]


def test_counter_evidence_texts():
    """v3.2.1：反向訊號由程式填入（技術分、籌碼為負、低於 MA20、C 層；市場 risk_off 卻淨買進）。"""
    s = {"tech": {"score": -45.3}, "chips": {"score": -12.5}, "raw": {"ma20_gap": -0.021}}
    ce = scoring_engine.stock_ce(s, "C", P)
    assert "技術面分數 -45.3 為負" in ce and "籌碼分數 -12.5 為負" in ce and "低於 MA20" in ce and "C 層" in ce
    assert scoring_engine.stock_ce({"tech": {"score": 60}, "chips": {"score": 50}, "raw": {"ma20_gap": 0.02}}, "A", P) is None
    assert "risk_off" in scoring_engine._market_ce("risk_off", -54.3, "increase", 0.06)
    assert scoring_engine._market_ce("neutral", 0, "increase", 0.06) is None
    v = {"own_codes": [], "fill_codes": ["2409"]}
    assert "0 檔" in scoring_engine._ind_alloc_text(v) and "2409" in scoring_engine._ind_alloc_text(v)



def test_fill_tiers_from_planned_and_scores(tmp_path, monkeypatch):
    """v3.2.2：持股的買進層級先用昨晚記下的 planned_tiers；舊持股從進場日前一交易日的分數檔補上。"""
    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path))
    import trade_calendar as tc
    d0 = tc._step(date(2026, 10, 27), -1).isoformat()
    (tmp_path / f"scores_{d0}.json").write_text(json.dumps({"stocks": {"B1": {"tier": "C"}}}), encoding="utf-8")
    pos = {"A1": {"entry_date": "2026-10-27"}, "B1": {"entry_date": "2026-10-27"}, "C1": {"tier": "A"}}
    notes = scoring_engine.fill_tiers(pos, {"A1": "B"})
    assert pos["A1"]["tier"] == "B" and pos["B1"]["tier"] == "C" and pos["C1"]["tier"] == "A"
    assert any("B1" in n for n in notes)
