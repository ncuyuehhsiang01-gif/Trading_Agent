"""A6 LLM 決策來源（agent_llm）的測試：不呼叫真的 LLM，用假的回覆。

用評分引擎的共用情境（官方價量 26 檔、第一天全現金、人工造的分數），確認：
改寫通過單一出口、數字與引用的檢查、否決遞補與上限、LLM 失敗改走 scoring、mode off、快取、退回重寫的提示。
"""
import copy
import json

import pytest

import agent_llm
import config
import run_all
import scoring
from test_run_all import EVENING_DAY1, env, put_datapack, put_official, recheck, registry  # noqa: F401
from test_scoring_engine import P as P_REPO, fake_scores

P = copy.deepcopy(P_REPO)
P.strategy["llm"]["mode"] = "single"          # repo 的設定可能是 off（未開通付費金鑰前）；測試一律測 single


def setup_day1(env):
    put_official(env, "2026-10-23")
    put_datapack(env, "datapack_day1.json", "2026-10-27")


def llm_registry(params=None):
    import scoring_engine
    reg = registry()
    reg["scoring"] = (lambda run, fb=None: scoring_engine.strip_private(
        scoring_engine.build(run, scores=fake_scores(), P=P, etf_holdings={}, save=False)), False)
    reg["llm"] = (lambda run, fb=None: agent_llm.build(run, fb, P=params or P,
                                                       base_kwargs={"scores": fake_scores(), "etf_holdings": {}}), True)
    return reg


def fake_llm(monkeypatch, reply_fn):
    calls = []

    def _call(prompt):
        calls.append(prompt)
        r = reply_fn(prompt) if callable(reply_fn) else reply_fn
        return {"text": json.dumps(r, ensure_ascii=False), "model": "test-model", "input_tokens": 1200,
                "output_tokens": 300}
    monkeypatch.setattr(agent_llm, "call_llm", _call)
    return calls


def run(env, monkeypatch, params=None):
    monkeypatch.setattr(config, "DECISION_SOURCES", ("llm", "scoring", "fallback"))
    setup_day1(env)
    return run_all.run_daily(EVENING_DAY1, offline=True, registry=llm_registry(params))


def buys(res):
    return [d["ticker"] for d in res.dplan["decisions"] if d["action"] == "BUY"]


MV_TEXT = "市場處於中性狀態，本隊依產業輪動選出主力子產業，維持一般持股比重"
IND_TEXT = "此子產業的產業輪動分數加權為 90.0，在 14 個子產業排第 1 名，技術面與籌碼同步走強，因此列為主力子產業"


def test_rewrite_applied_and_passes(env, monkeypatch):
    calls = fake_llm(monkeypatch, {"market_view_logic": MV_TEXT,
                                   "inferences": [{"inf_id": "I_ind_1", "logic": IND_TEXT, "add_refs": ["O_coverage"],
                                                   "counter_evidence": "若子產業動能轉弱，下週會降碼"}],
                                   "vetoes": []})
    res = run(env, monkeypatch)
    assert res.exit_code == run_all.EXIT_PRIMARY and res.kind == "llm", res.run.notes
    assert recheck(res) == [] and len(calls) == 1
    d = res.dplan
    assert d["agent_metadata"]["model_provider"] == config.MODEL_PROVIDER
    assert d["agent_metadata"]["model_version"] == "test-model"
    assert d["agent_metadata"]["input_tokens"] == 1200
    assert d["market_view"]["logic"].startswith(MV_TEXT) and agent_llm.TRIAL_MARK in d["market_view"]["logic"]
    ind = next(i for i in d["inferences"] if i["logic"] == IND_TEXT)
    assert ind["counter_evidence"] == "若子產業動能轉弱，下週會降碼" and len(ind["premise_refs"]) >= 2
    assert len(buys(res)) == 24
    p = calls[0]
    assert "I_ind_1" in p and "I_buy_" in p and "I_keep" not in p and "{facts}" not in p


def test_invented_numbers_and_unknown_ids_rejected(env, monkeypatch):
    fake_llm(monkeypatch, {"market_view_logic": "大盤近期上漲 12.34%，市場氣氛偏多，本隊維持積極配置與產業輪動",
                           "inferences": [{"inf_id": "I_ind_1", "logic": "此子產業的產業輪動分數為 77.7 分，排名第一，因此列為主力子產業"},
                                          {"inf_id": "I_keep", "logic": "續抱"},
                                          {"inf_id": "I_ind_2", "logic": "子產業動能穩定，技術面與籌碼維持健康，續列主力子產業",
                                           "add_refs": ["O_none"]},
                                          {"inf_id": "I_ind_3", "logic": "太短"}],
                           "vetoes": []})
    res = run(env, monkeypatch)
    assert res.kind == "llm" and recheck(res) == []
    notes = " ".join(res.run.notes)
    assert "市場判斷不採用" in notes and "12.34%" in notes
    assert "I_ind_1 不採用" in notes and "I_keep 不採用" in notes
    d = res.dplan
    assert not any("77.7" in i["logic"] for i in d["inferences"])
    assert any(i["logic"].startswith("子產業動能穩定") for i in d["inferences"])   # 不存在的編號只是被略過
    assert "I_ind_3 不採用：長度須在 20–1000 字" in notes


def test_veto_removes_and_backfills(env, monkeypatch):
    first = {}

    def reply(prompt):
        if not first:
            code = prompt.split("## 當日新買進（可否決）")[1].split("- ")[1][:4]
            first["code"] = code
        return {"market_view_logic": MV_TEXT, "inferences": [],
                "vetoes": [{"ticker": first["code"], "reason": "籌碼轉弱且短線波動偏高，今天先不買進",
                            "refs": [f"O_{first['code']}"]}]}
    fake_llm(monkeypatch, reply)
    res = run(env, monkeypatch)
    assert res.kind == "llm" and recheck(res) == [], res.run.notes
    vetoed = first["code"]
    assert vetoed not in buys(res) and vetoed not in {o["ticker"] for o in res.dplan["orders"]}
    assert len(buys(res)) == 24                                            # 由下一順位遞補
    v = next(i for i in res.dplan["inferences"] if i["conclusion"] == f"{vetoed} 今日不買進")
    assert "籌碼轉弱" in v["logic"] and v["premise_refs"]
    assert any("否決 1 檔" in n for n in res.run.notes)


def test_veto_limits(env, monkeypatch):
    def reply(prompt):
        codes = [ln[2:6] for ln in prompt.split("## 當日新買進（可否決）")[1].splitlines() if ln.startswith("- ")]
        vs = [{"ticker": c, "reason": "短線波動偏高", "refs": [f"O_{c}"]} for c in codes[:4]]
        vs.append({"ticker": "9999", "reason": "不在清單", "refs": ["O_coverage"]})
        return {"vetoes": vs}
    fake_llm(monkeypatch, reply)
    res = run(env, monkeypatch)
    assert res.kind == "llm" and recheck(res) == []
    notes = " ".join(res.run.notes)
    assert "否決 3 檔" in notes and "超過每日上限 3 檔" in notes and "9999 不採用" in notes


def test_llm_failure_falls_back_to_scoring(env, monkeypatch):
    def boom(prompt):
        raise RuntimeError("429 RESOURCE_EXHAUSTED")
    monkeypatch.setattr(agent_llm, "call_llm", boom)
    res = run(env, monkeypatch)
    assert res.exit_code == run_all.EXIT_PRIMARY and res.kind == "scoring"
    assert "llm:無法使用" in res.run.tried and any("LLM 呼叫失敗" in n for n in res.run.notes)
    assert recheck(res) == []


def test_unparsable_reply_falls_back_and_not_cached(env, monkeypatch):
    monkeypatch.setattr(agent_llm, "call_llm", lambda p: {"text": "抱歉，我無法回答", "model": "test-model"})
    res = run(env, monkeypatch)
    assert res.kind == "scoring" and any("無法解析" in n for n in res.run.notes)
    from pathlib import Path
    assert not list(Path(config.LLM_CACHE_DIR).glob("*.json"))


def test_mode_off_goes_to_scoring(env, monkeypatch):
    calls = fake_llm(monkeypatch, {})
    P2 = copy.deepcopy(P)
    P2.strategy["llm"]["mode"] = False          # YAML 的 off
    res = run(env, monkeypatch, params=P2)
    assert res.kind == "scoring" and calls == [] and any("llm.mode = off" in n for n in res.run.notes)


def test_cache_returns_same_output(env, monkeypatch):
    calls = fake_llm(monkeypatch, {"market_view_logic": MV_TEXT, "inferences": [], "vetoes": []})
    a = run(env, monkeypatch)
    b = run_all.run_daily(EVENING_DAY1, offline=True, registry=llm_registry())
    assert len(calls) == 1 and a.dplan["market_view"]["logic"] == b.dplan["market_view"]["logic"]
    assert any("快取" in n for n in b.run.notes) and "input_tokens" not in b.dplan["agent_metadata"]


def test_feedback_errors_go_into_prompt(env, monkeypatch):
    calls = fake_llm(monkeypatch, {"vetoes": []})
    res = run(env, monkeypatch)                    # 先跑一次，拿 run_all 準備好的 run 物件
    assert res.kind == "llm"
    run_obj = res.run
    agent_llm.build(run_obj, {"attempt": 1, "errors": ["本隊門檻（strategy_check）：現金 2.5% 低於底線 3%"]},
                    P=P, base_kwargs={"scores": fake_scores(), "etf_holdings": {}})
    assert "上一版未通過檢查" in calls[-1] and "低於底線 3%" in calls[-1]


@pytest.mark.parametrize("text,source,bad", [
    ("分數 90.0、排名第 1、外資 -82,109 張", "加權為 90.0 … 外資 −82,109 張", []),
    ("報酬 +15.72%，相對 TAIEX 3.5%", "近 20 日報酬 +15.72%", ["3.5%"]),
    ("持股 30 檔、連續 2 週", "", []),
    ("目標權重 4.17%", "目標權重 4.17%", []),
    ("淨買 123,456,789 元", "淨買 123,456,780 元", ["123,456,789"]),
])
def test_numbers_ok(text, source, bad):
    assert agent_llm.numbers_ok(text, source) == bad


def test_prompt_only_sends_referenced_facts():
    plan = {"observations": [{"obs_id": f"O_{k}", "topic": "stock", "statement": f"事實 {k}"} for k in "abcde"],
            "market_view": {"basis_refs": ["O_a"], "logic": "市場判斷的程式版本，以 T-1 收盤價試算…", "regime": "neutral"},
            "inferences": [{"inf_id": "I_ind_1", "premise_refs": ["O_b"], "conclusion": "S 列為主力子產業", "logic": "x" * 20},
                           {"inf_id": "I_keep", "premise_refs": ["O_e"], "conclusion": "續抱", "logic": "y" * 20},
                           {"inf_id": "I_x", "premise_refs": ["O_c"], "conclusion": "新建 1111", "logic": "z" * 20}],
            "decisions": [{"ticker": "1111", "action": "BUY", "inference_refs": ["I_x"]}]}
    cfg = dict(agent_llm.DEFAULTS, rewrite=["market_view", "industry"])
    targets = agent_llm.rewrite_targets(plan, cfg)
    assert agent_llm.prompt_fact_ids(plan, targets) == {"O_a", "O_b", "O_c"}
    prompt = agent_llm.build_prompt(plan, cfg, targets, None, agent_llm.prompt_template())
    assert "O_a｜" in prompt and "O_c｜" in prompt and "O_d｜" not in prompt and "O_e｜" not in prompt


def test_unavailable_uses_main_module_class(monkeypatch):
    """直接執行 run_all.py 時（run_all 是 __main__），_unavailable 要回傳 __main__ 的 SourceUnavailable，
    run_all 才抓得到、不印 Traceback。"""
    import sys
    import types
    import scoring_engine

    class Fake(RuntimeError):
        pass
    main = types.ModuleType("__main__")
    main.SourceUnavailable = Fake
    monkeypatch.setitem(sys.modules, "__main__", main)
    assert isinstance(agent_llm._unavailable("x"), Fake)
    assert isinstance(scoring_engine._unavailable("x"), Fake)
    monkeypatch.setitem(sys.modules, "__main__", types.ModuleType("__main__"))
    assert isinstance(agent_llm._unavailable("x"), run_all.SourceUnavailable)
