"""評分引擎決策來源（scoring_engine）經過 run_all 單一出口的整合測試。

用共用範例情境（官方價量 26 檔、第一天全現金），分數用人工造的（每檔都通過門檻），
確認：第一天建倉 24 檔、通過 check_dplan、結束代碼 0、持股紀錄與本週主力子產業存檔。
"""
import csv
import json
from datetime import datetime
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
        stocks[c] = {"code": c, "name": c, "sub_industry": sub, "ai_momentum": 80.0 - k, "trend_ok": True,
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
    assert len(s["planned"]["2026-10-27"]) == 24 and set(s["planned"]["2026-10-27"].values()) == {"trend"}


def test_scoring_unavailable_without_features_falls_back(env, monkeypatch):
    monkeypatch.setattr(config, "DECISION_SOURCES", ("llm", "scoring", "fallback"))
    put_official(env, "2026-10-23")
    put_datapack(env, "datapack_day1.json", "2026-10-27")
    res = run_all.run_daily(EVENING_DAY1, offline=True, registry=registry())
    assert res.exit_code == run_all.EXIT_FALLBACK and "scoring:無法使用" in res.run.tried
