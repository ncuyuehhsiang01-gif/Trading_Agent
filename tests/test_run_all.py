"""A4 run_all 的測試，含 M2 端到端整合檢查（專案實作計畫 5.4）。

用暫存資料夾模擬 data/、state/、output/、logs/，以 --offline 方式執行（不連網），
B 的 ledger.settle 用真的函式與共用範例檔，決策來源可注入假的 LLM。

執行：python -m pytest tests/test_run_all.py -v
"""
import copy
import csv
import json
import shutil
from datetime import datetime
from pathlib import Path

import pytest

import config
import fallback_agent
import run_all
from dplan_check import check_dplan
from ledger import DataPackNotReady

FIX = Path(__file__).parent / "fixtures" / "contracts"
TZ = run_all.tc.TZ
EVENING_DAY1 = datetime(2026, 10, 26, 19, 40, tzinfo=TZ)     # T = 10/27，T-1 = 10/23
EVENING_DAY2 = datetime(2026, 10, 27, 19, 40, tzinfo=TZ)     # T = 10/28，T-1 = 10/27
MORNING_DAY1 = datetime(2026, 10, 27, 7, 30, tzinfo=TZ)


def _unavailable(run, feedback=None):
    raise run_all.SourceUnavailable("測試：LLM 不使用")


def registry(llm=_unavailable, rewritable=True):
    reg = run_all.default_registry()
    reg["llm"] = (llm, rewritable)
    return reg


@pytest.fixture
def env(tmp_path, monkeypatch):
    for key, sub in (("OFFICIAL_DIR", "data/official"), ("FEATURES_DIR", "data/features"),
                     ("STATE_DIR", "state"), ("OUTPUT_DIR", "output")):
        (tmp_path / sub).mkdir(parents=True)
        monkeypatch.setattr(config, key, str(tmp_path / sub))
    monkeypatch.setattr(config, "DATAPACK_PATTERN", str(tmp_path / "state" / "datapack_{trade_date}.json"))
    monkeypatch.setattr(config, "RUN_HISTORY_PATH", str(tmp_path / "logs" / "run_history.csv"))
    monkeypatch.setattr(config, "SUBMISSIONS_PATH", str(tmp_path / "logs" / "submissions.csv"))
    monkeypatch.setattr(config, "DECISION_SOURCES", ("llm", "fallback"))
    monkeypatch.setattr(config, "ETF_HOLDINGS_DIR", str(tmp_path / "data/etf_holdings"))   # 不讀本機 ETF 持股
    for key, sub in (("CHIPS_DIR", "data/chips"), ("MARKET_DIR", "data/market"), ("NEWS_SCORES_DIR", "data/news_scores")):
        monkeypatch.setattr(config, key, str(tmp_path / sub))                            # 不讀本機籌碼、市場層、新聞分數
    return tmp_path


def put_official(env, day, csv_name="official_sample.csv", drop=()):
    rows = list(csv.DictReader(open(FIX / csv_name, encoding="utf-8-sig", newline="")))
    rows = [r for r in rows if r["code"] not in drop]
    with open(env / "data/official" / f"{day}.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    shutil.copy(FIX / "official_sample.sources.json", env / "data/official" / f"{day}.sources.json")


def put_datapack(env, name, trade_date):
    shutil.copy(FIX / name, env / "state" / f"datapack_{trade_date}.json")


def day1(env, **kw):
    put_official(env, "2026-10-23")
    put_datapack(env, "datapack_day1.json", "2026-10-27")
    return run_all.run_daily(EVENING_DAY1, offline=True, registry=kw.pop("registry", registry()), **kw)


def day2_files(env):
    put_official(env, "2026-10-27", "official_T_sample.csv")
    put_datapack(env, "datapack_sample.json", "2026-10-28")


def rows(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def recheck(res):
    run = res.run
    return check_dplan(res.dplan, run.state, run.prev_close,
                       run_all.dplan_filename(run.trade_date, config.TEAM_ID))


def valid_llm(model="fake-llm-1"):
    """假的 LLM：回傳保底規則的內容（一定合規），但自報為 LLM。"""
    calls = []

    def decide(run, feedback=None):
        calls.append(feedback)
        plan = run_all.fallback_source(run)
        plan["model_provider"], plan["model_version"] = "google", model
        return plan
    return decide, calls


# ---------------------------------------------------------------- M2

def test_m2_day1_fallback(env):
    res = day1(env)
    assert res.exit_code == run_all.EXIT_FALLBACK and res.kind == "fallback"
    assert res.errors == [] and recheck(res) == []
    assert Path(res.file).name == f"D-Plan_{config.TEAM_ID}_2026-10-27.json"
    d = res.dplan
    assert d["trade_date"] == "2026-10-27" and len(d["orders"]) == config.FALLBACK_N_DAY1
    assert all(o["side"] == "BUY" for o in d["orders"])
    meta = d["agent_metadata"]
    assert meta["model_provider"] == "other" and meta["model_version"] == "rule-based-fallback"
    assert meta["run_started_at"].startswith("2026-10-26T19:40")
    # ③ 由 ledger 依 DataPack 寫出；⑤ 與 run_history 各一列
    st = json.loads((env / "state/portfolio_2026-10-23.json").read_text(encoding="utf-8"))
    assert st["source"] == "datapack" and st["holdings"] == {}
    sub = rows(env / "logs/submissions.csv")
    assert len(sub) == 1 and sub[0]["kind"] == "fallback" and sub[0]["status"] == "generated"
    assert sub[0]["sha256"] == run_all._sha256(res.file)
    hist = rows(env / "logs/run_history.csv")
    assert hist[0]["exit_code"] == "2" and "llm:無法使用" in hist[0]["sources_tried"]


def test_m2_day2_hold(env):
    day1(env)
    day2_files(env)
    res = run_all.run_daily(EVENING_DAY2, offline=True, registry=registry())
    assert res.exit_code == run_all.EXIT_FALLBACK and recheck(res) == []
    st = json.loads((env / "state/portfolio_2026-10-27.json").read_text(encoding="utf-8"))
    expected = json.loads((FIX / "portfolio_state_expected.json").read_text(encoding="utf-8"))
    assert st["nav"] == pytest.approx(expected["nav"]) and st["holdings"] == expected["holdings"]
    d = res.dplan
    covered = {x["ticker"] for x in d["decisions"]} | {x["ticker"] for x in d["no_trade_decisions"]}
    assert set(expected["holdings"]) <= covered
    assert len(rows(env / "logs/submissions.csv")) == 2


# ---------------------------------------------------------------- 決策來源清單

def test_primary_source_wins(env):
    llm, calls = valid_llm()
    res = day1(env, registry=registry(llm))
    assert res.exit_code == run_all.EXIT_PRIMARY and res.kind == "llm" and recheck(res) == []
    meta = res.dplan["agent_metadata"]
    assert meta["model_provider"] == "google" and meta["model_version"] == "fake-llm-1"
    assert calls == [None]
    assert rows(env / "logs/submissions.csv")[0]["kind"] == "llm"


def test_rewrite_then_fallback(env):
    calls = []

    def bad_llm(run, feedback=None):
        calls.append(feedback)
        plan = run_all.fallback_source(run)
        plan["decisions"][0]["inference_refs"] = ["I_不存在"]      # 孤兒決策
        plan["model_version"] = "fake-llm-1"
        return plan
    res = day1(env, registry=registry(bad_llm))
    assert len(calls) == 1 + config.LLM_MAX_REWRITES
    assert calls[0] is None
    assert all(fb["errors"] and fb["dplan"]["decisions"] for fb in calls[1:])
    assert any("不存在" in e or "I_不存在" in e for e in calls[1]["errors"])
    assert res.exit_code == run_all.EXIT_FALLBACK and recheck(res) == []
    assert "llm:不通過" in res.run.tried


def test_rewrite_succeeds(env):
    calls = []

    def llm(run, feedback=None):
        calls.append(feedback)
        plan = run_all.fallback_source(run)
        plan["model_version"] = "fake-llm-1"
        if feedback is None:
            plan["decisions"][0]["inference_refs"] = ["I_不存在"]
        return plan
    res = day1(env, registry=registry(llm))
    assert res.exit_code == run_all.EXIT_PRIMARY and len(calls) == 2
    assert "llm:通過（重寫 1 次）" in res.run.tried


def test_source_crash_falls_back(env):
    def boom(run, feedback=None):
        raise RuntimeError("API 逾時")
    res = day1(env, registry=registry(boom))
    assert res.exit_code == run_all.EXIT_FALLBACK and "llm:失敗" in res.run.tried


def test_default_llm_unavailable_without_module(env, monkeypatch):
    monkeypatch.setattr(run_all.importlib.util, "find_spec", lambda name: None)
    res = day1(env, registry=None)
    assert res.exit_code == run_all.EXIT_FALLBACK and "llm:無法使用" in res.run.tried


def test_no_plan_exit_1(env):
    def fail(run, feedback=None):
        raise run_all.SourceUnavailable("x")
    reg = registry(fail)
    reg["fallback"] = (fail, False)
    res = day1(env, registry=reg)
    assert res.exit_code == run_all.EXIT_NONE and res.file is None
    assert rows(env / "logs/run_history.csv")[0]["exit_code"] == "1"
    assert not (env / "logs/submissions.csv").exists()


# ---------------------------------------------------------------- 帳務失敗的處理

def test_datapack_not_ready_uses_self_ledger(env):
    day1(env)
    put_official(env, "2026-10-27", "official_T_sample.csv")
    put_datapack(env, "datapack_not_ready.json", "2026-10-28")
    waits = []
    res = run_all.run_daily(EVENING_DAY2, offline=True, registry=registry(), sleep=waits.append)
    assert waits == [config.SETTLE_RETRY_WAIT_SEC] * config.SETTLE_RETRIES
    assert res.run.steps["settle"] == "SELF" and res.run.state["source"] == "self"
    assert res.exit_code == run_all.EXIT_FALLBACK and recheck(res) == []
    assert len(res.run.state["holdings"]) == config.FALLBACK_N_DAY1


def test_settle_fails_uses_previous_state_fallback_only(env):
    put_official(env, "2026-10-27", "official_T_sample.csv")
    prev = json.loads((FIX / "portfolio_state_expected.json").read_text(encoding="utf-8"))
    prev["as_of"] = "2026-10-23"
    (env / "state/portfolio_2026-10-23.json").write_text(json.dumps(prev), encoding="utf-8")

    def settle(d, **kw):
        raise DataPackNotReady("測試")
    llm, calls = valid_llm()
    res = run_all.run_daily(EVENING_DAY2, offline=True, registry=registry(llm), settle_fn=settle, sleep=lambda s: None)
    assert res.run.state_stale and res.run.steps["settle"] == "FAIL"
    assert calls == [] and "llm:略過" in res.run.tried
    assert res.exit_code == run_all.EXIT_FALLBACK and recheck(res) == []


def test_settle_fails_but_today_state_exists(env):
    """T-1 的 ③ 已存在（稍早成功結算過）時，結算失敗也不算過期，可以用主要決策來源。"""
    day1(env)
    day2_files(env)
    run_all.run_daily(EVENING_DAY2, offline=True, registry=registry())      # 寫出 portfolio_2026-10-27

    def settle(d, **kw):
        raise RuntimeError("測試")
    llm, calls = valid_llm()
    res = run_all.run_daily(EVENING_DAY2, offline=True, registry=registry(llm), settle_fn=settle)
    assert not res.run.state_stale and res.run.state["as_of"] == "2026-10-27"
    assert res.run.steps["settle"] == "REUSE", "沿用已存的 T-1 帳務，不顯示 FAIL"
    assert res.exit_code == run_all.EXIT_PRIMARY and recheck(res) == []


def test_stale_empty_state_refuses(env):
    put_official(env, "2026-10-27", "official_T_sample.csv")
    (env / "state/portfolio_2026-10-23.json").write_text(
        json.dumps(json.loads((FIX / "portfolio_state_day1.json").read_text(encoding="utf-8"))), encoding="utf-8")

    def settle(d, **kw):
        raise FileNotFoundError("測試")
    res = run_all.run_daily(EVENING_DAY2, offline=True, registry=registry(), settle_fn=settle)
    assert res.exit_code == run_all.EXIT_NONE and res.file is None


def test_initial_state_before_first_day(env):
    """試運行：沒有 DataPack 也沒有任何帳務 → 全現金起始，並寫出 ③ 讓隔天能接續自算帳務。"""
    put_official(env, "2026-10-19")
    res = run_all.run_daily(datetime(2026, 10, 19, 19, 40, tzinfo=TZ), offline=True, registry=registry())
    assert res.run.steps["settle"] == "INIT" and res.exit_code == run_all.EXIT_FALLBACK
    st = json.loads((env / "state/portfolio_2026-10-19.json").read_text(encoding="utf-8"))
    assert st["source"] == "initial" and st["nav"] == config.INITIAL_CAPITAL and st["holdings"] == {}


def _state_for(day):
    st = json.loads((FIX / "portfolio_state_expected.json").read_text(encoding="utf-8"))
    st["as_of"] = day
    return st


def test_catch_up_settle_fills_gap(env):
    """A4 待修 ③：自算帳務斷鏈（少跑一天）時，依序補結算中間缺的交易日；第一次失敗改用自算。"""
    (env / "state/portfolio_2026-10-23.json").write_text(json.dumps(_state_for("2026-10-23")), encoding="utf-8")
    put_official(env, "2026-10-28", "official_T_sample.csv")
    calls = []

    def settle(d, **kw):
        calls.append((d.isoformat(), "datapack" in kw))
        if d.isoformat() == "2026-10-27" and "datapack" not in kw:
            raise DataPackNotReady("測試")
        st = _state_for(d.isoformat())
        (env / f"state/portfolio_{d.isoformat()}.json").write_text(json.dumps(st), encoding="utf-8")
        return {"ok": True, "state": st, "notes": []}
    res = run_all.run_daily(datetime(2026, 10, 28, 19, 40, tzinfo=TZ), offline=True, registry=registry(),
                            settle_fn=settle)
    assert calls == [("2026-10-27", False), ("2026-10-27", True), ("2026-10-28", False)]
    assert any("已自動補結算 2026-10-27" in n for n in res.run.notes)
    assert res.run.state["as_of"] == "2026-10-28" and res.exit_code == run_all.EXIT_FALLBACK


def test_catch_up_settle_gap_too_long(env):
    (env / "state/portfolio_2026-10-23.json").write_text(json.dumps(_state_for("2026-10-23")), encoding="utf-8")
    calls = []

    def settle(d, **kw):
        calls.append(d)
        raise FileNotFoundError("測試")
    res = run_all.run_daily(datetime(2026, 11, 5, 19, 40, tzinfo=TZ), offline=True, registry=registry(),
                            settle_fn=settle)
    assert any("超過自動補結算上限" in n for n in res.run.notes)
    assert [d.isoformat() for d in calls] == ["2026-11-05"], "超過上限就不補"


def test_first_day_ignores_trial_state(env):
    """開賽第一天沒有 DataPack：不接續試運行的持股，以全現金起始（試運行帳務另存 .trial.json）。"""
    put_official(env, "2026-10-23")
    trial = _state_for("2026-10-23")
    trial["source"] = "self"
    (env / "state/portfolio_2026-10-23.json").write_text(json.dumps(trial), encoding="utf-8")

    def settle(d, **kw):
        return {"ok": False, "state": trial, "notes": []}
    res = run_all.run_daily(EVENING_DAY1, offline=True, registry=registry(), settle_fn=settle)
    assert res.run.steps["settle"] == "INIT" and res.run.state["holdings"] == {}
    assert res.dplan and len(res.dplan["orders"]) == config.FALLBACK_N_DAY1 and recheck(res) == []
    assert json.loads((env / "state/portfolio_2026-10-23.trial.json").read_text(encoding="utf-8"))["holdings"]
    assert json.loads((env / "state/portfolio_2026-10-23.json").read_text(encoding="utf-8"))["source"] == "initial"


def test_first_day_keeps_datapack_state(env):
    res = day1(env)
    assert res.run.state.get("source") == "datapack" and res.run.steps["settle"] != "INIT"


def test_no_state_after_first_day_exit_1(env):
    put_official(env, "2026-10-28")
    res = run_all.run_daily(datetime(2026, 10, 28, 19, 40, tzinfo=TZ), offline=True, registry=registry())
    assert res.exit_code == run_all.EXIT_NONE and res.run.steps["settle"] == "FAIL"


# ---------------------------------------------------------------- T-1 收盤價來源

def test_price_chain_datapack_and_yfinance(env):
    """官方價量缺持股 2330、1216 → 用 DataPack 持股收盤價；其他沒有官方價的股票 → yfinance。"""
    day1(env)
    day2_files(env)
    put_official(env, "2026-10-27", "official_T_sample.csv", drop=("2330", "1216"))
    asked = []

    def yf(codes, d, markets):
        asked.extend(codes)
        return {codes[0]: 123.0}
    res = run_all.run_daily(EVENING_DAY2, registry=registry(), offline=False, yf_fetch=yf,
                            collect_fn=lambda d: {"ok": True, "missing": []},
                            features_fn=lambda d: {"ok": True, "missing": []})
    run = res.run
    auth = {i: s["authority"] for i, s in enumerate(run.price_sources)}
    assert auth[run.price_ref["2330"]] == "other" and run.prev_close["2330"] == 1490.0
    assert auth[run.price_ref["1216"]] == "other" and run.prev_close["1216"] == 75.5
    assert "2330" not in asked and "1216" not in asked
    assert auth[run.price_ref[asked[0]]] == "vendor" and run.prev_close[asked[0]] == 123.0
    assert run.price_origin == {"official": 24, "datapack": 2, "yfinance": 1}
    assert res.exit_code == run_all.EXIT_FALLBACK and recheck(res) == []
    assert {s["authority"] for s in res.dplan["sources"]} == {"twse", "tpex", "other", "vendor"}
    assert rows(env / "logs/run_history.csv")[-1]["prices"] == "official=24 datapack=2 yfinance=1"


def test_price_chain_yfinance_only(env):
    """官方價量完全沒有時，用 yfinance 價格也能交出第一天的保底版。"""
    put_datapack(env, "datapack_day1.json", "2026-10-27")
    close = {r["code"]: float(r["close"]) for r in csv.DictReader(open(FIX / "official_sample.csv", encoding="utf-8-sig"))}
    res = run_all.run_daily(EVENING_DAY1, registry=registry(), yf_fetch=lambda codes, d, m: close,
                            collect_fn=lambda d: {"ok": False, "missing": ["x"]},
                            features_fn=lambda d: {"ok": True, "missing": []})
    assert res.run.price_origin == {"official": 0, "datapack": 0, "yfinance": len(close)}
    assert res.exit_code == run_all.EXIT_FALLBACK and recheck(res) == []
    assert {s["authority"] for s in res.dplan["sources"]} == {"vendor"}


# ---------------------------------------------------------------- 清晨重算

def test_morning_keep_when_same(env):
    first = day1(env)
    res = run_all.run_daily(MORNING_DAY1, offline=True, registry=registry())
    assert res.run.phase == "morning" and res.run.trade_date.isoformat() == "2026-10-27"
    assert res.exit_code == run_all.EXIT_FALLBACK and "fallback:保留" in res.run.tried
    assert len(rows(env / "logs/submissions.csv")) == 1
    assert run_all._sha256(first.file) == rows(env / "logs/submissions.csv")[0]["sha256"]


def test_morning_rebuild_when_price_changes(env):
    first = day1(env)
    old_orders = copy.deepcopy(first.dplan["orders"])
    path = env / "data/official/2026-10-23.csv"
    data = list(csv.DictReader(open(path, encoding="utf-8-sig", newline="")))
    for r in data:
        if r["code"] == "2330":
            r["close"] = str(float(r["close"]) * 1.2)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(data[0]))
        w.writeheader()
        w.writerows(data)
    res = run_all.run_daily(MORNING_DAY1, offline=True, registry=registry())
    assert res.exit_code == run_all.EXIT_FALLBACK and recheck(res) == []
    assert res.dplan["orders"] != old_orders
    sub = rows(env / "logs/submissions.csv")
    assert len(sub) == 2 and sub[0]["sha256"] != sub[1]["sha256"] and sub[0]["file"] == sub[1]["file"]


def test_morning_llm_updates_orders_only(env):
    llm, _ = valid_llm()
    first = day1(env, registry=registry(llm))
    path = env / "data/official/2026-10-23.csv"
    data = list(csv.DictReader(open(path, encoding="utf-8-sig", newline="")))
    for r in data:
        if r["code"] == "2330":
            r["close"] = str(float(r["close"]) * 1.2)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(data[0]))
        w.writeheader()
        w.writerows(data)
    never, calls = valid_llm("should-not-run")
    res = run_all.run_daily(MORNING_DAY1, offline=True, registry=registry(never))
    assert calls == [] and "llm:重算股數" in res.run.tried
    assert res.exit_code == run_all.EXIT_PRIMARY and recheck(res) == []
    assert res.dplan["decisions"] == first.dplan["decisions"]
    assert res.dplan["orders"] != first.dplan["orders"]


def test_morning_rerun_when_evening_used_yfinance(env):
    """A4 待修 ②：昨晚保底版引用了 yfinance 價格，清晨官方價格到齊後，即使股數相同也重新產出，讓來源改為官方。"""
    put_datapack(env, "datapack_day1.json", "2026-10-27")
    close = {r["code"]: float(r["close"]) for r in csv.DictReader(open(FIX / "official_sample.csv", encoding="utf-8-sig"))}
    first = run_all.run_daily(EVENING_DAY1, registry=registry(), yf_fetch=lambda codes, d, m: close,
                              collect_fn=lambda d: {"ok": False, "missing": ["x"]},
                              features_fn=lambda d: {"ok": True, "missing": []})
    assert {s["authority"] for s in first.dplan["sources"]} == {"vendor"}
    put_official(env, "2026-10-23")
    res = run_all.run_daily(MORNING_DAY1, offline=True, registry=registry())
    assert any("非官方價格" in n for n in res.run.notes)
    assert res.exit_code == run_all.EXIT_FALLBACK and recheck(res) == []
    assert res.dplan["orders"] == first.dplan["orders"]
    assert "vendor" not in {s["authority"] for s in res.dplan["sources"]}
    assert len(rows(env / "logs/submissions.csv")) == 2


def test_morning_without_evening_file(env):
    put_official(env, "2026-10-23")
    put_datapack(env, "datapack_day1.json", "2026-10-27")
    res = run_all.run_daily(MORNING_DAY1, offline=True, registry=registry())
    assert res.exit_code == run_all.EXIT_FALLBACK and res.file


# ---------------------------------------------------------------- 命令列與紀錄

def test_late_morning_run_is_skipped(env):
    """清晨排程錯過 08:55 才補跑（例：10/21 09:23）：T-1 是還沒收盤的今天 → 不執行、結束代碼 3。"""
    res = run_all.run_daily(datetime(2026, 10, 28, 9, 23, tzinfo=TZ), phase="morning", offline=True,
                            registry=registry())
    assert res.exit_code == run_all.EXIT_SKIPPED and res.file is None
    assert res.run.trade_date.isoformat() == "2026-10-29" and res.run.prev_date.isoformat() == "2026-10-28"
    row = rows(env / "logs/run_history.csv")[-1]
    assert row["exit_code"] == "3" and "不執行" in row["notes"]
    assert not (env / "logs/submissions.csv").exists()


def test_parse_args():
    a = run_all.parse_args(["--now", "2026-10-26T19:40", "--phase", "evening", "--no-submit", "--offline"])
    assert a.now == datetime(2026, 10, 26, 19, 40, tzinfo=TZ) and a.phase == "evening"
    assert a.no_submit and a.offline
    with pytest.raises(SystemExit):
        run_all.parse_args(["--now", "10/26 19:40"])


def test_resolve_phase():
    assert run_all.resolve_phase(datetime(2026, 10, 27, 7, 30), None) == "morning"
    assert run_all.resolve_phase(datetime(2026, 10, 26, 19, 40), None) == "evening"
    assert run_all.resolve_phase(datetime(2026, 10, 27, 7, 30), "evening") == "evening"


def test_old_run_history_is_rotated(env):
    p = env / "logs" / "run_history.csv"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("time,step1,step2,step3,final,seconds\n2026-10-03 17:37:03,OK,OK,OK,通過,40.8\n", encoding="utf-8-sig")
    day1(env)
    assert rows(p)[0]["phase"] == "evening"
    assert len(list(p.parent.glob("run_history_old_*.csv"))) == 1


def test_fallback_price_source_param(env):
    """保底 Agent 的 price_source：指定的股票改引用該來源，標示為「收盤價」而非「官方收盤價」。"""
    state = json.loads((FIX / "portfolio_state_day1.json").read_text(encoding="utf-8"))
    close = {r["code"]: float(r["close"]) for r in csv.DictReader(open(FIX / "official_sample.csv", encoding="utf-8-sig"))}
    srcs = json.loads((FIX / "official_sample.sources.json").read_text(encoding="utf-8"))
    srcs.append({"authority": "vendor", "name": "y", "url": "https://finance.yahoo.com/",
                 "content_as_of": "2026-10-23T13:30:00+08:00"})
    plan = fallback_agent.build_fallback(run_all.date(2026, 10, 27), state, close, srcs, price_source={"2330": 2})
    o = next(x for x in plan["observations"] if x["obs_id"] == "O_2330")
    assert o["source_ref"] == ["src_vendor_3"] and "T-1 收盤價" in o["statement"]
    o2 = next(x for x in plan["observations"] if x["obs_id"] == "O_2454")
    assert o2["source_ref"] == ["src_twse_1"] and "官方收盤價" in o2["statement"]
