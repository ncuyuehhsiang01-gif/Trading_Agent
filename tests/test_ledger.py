"""B4 帳務的測試（P-A12：以 DataPack 為準；自算帳務交叉核對；overweight_days）。

共用情境：T-1 結算狀態 portfolio_state_sample.json，T = 2026-10-27 依 dplan_sample_full.json 委託
（2330 SELL 2,000、2891 BUY 108,000），以 official_T_sample.csv 的均價成交。
預期：datapack_sample.json → portfolio_state_expected.json（M2 判定依據，A-N4）。
註：共用情境的 T-1 標為 10/26（虛構，實際休市），交易日曆上 10/27 的前一交易日是 10/23，
所以測試把前一天的帳務存成 portfolio_2026-10-23.json。
執行：python -m pytest tests/test_ledger.py -v
"""
import copy
import csv
import json
import shutil
from datetime import date
from pathlib import Path

import pytest

import config
import ledger

FIX = Path(__file__).parent / "fixtures" / "contracts"
T = date(2026, 10, 27)


def _json(name):
    return json.loads((FIX / name).read_text(encoding="utf-8-sig"))


@pytest.fixture
def work(tmp_path, monkeypatch):
    """建立暫存的 state/、data/official/、output/，讓 settle 讀寫不碰到正式資料。"""
    for sub in ("state", "official", "output"):
        (tmp_path / sub).mkdir()
    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(config, "OFFICIAL_DIR", str(tmp_path / "official"))
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "output"))
    monkeypatch.setattr(config, "DATAPACK_PATTERN", str(tmp_path / "state" / "datapack_{trade_date}.json"))
    # 提交紀錄也指到暫存資料夾：否則會讀到開發資料夾 logs/submissions.csv 指向的真實 D-Plan（A 10/31 回報 4 個測試失敗）
    monkeypatch.setattr(config, "SUBMISSIONS_PATH", str(tmp_path / "logs" / "submissions.csv"))
    return tmp_path


def _setup_day(work, with_datapack=True):
    (work / "state" / "portfolio_2026-10-23.json").write_text(
        json.dumps(_json("portfolio_state_sample.json")), encoding="utf-8")
    shutil.copy(FIX / "official_T_sample.csv", work / "official" / "2026-10-27.csv")
    shutil.copy(FIX / "dplan_sample_full.json", work / "output" / "D-Plan_TEAM_042_2026-10-27.json")
    if with_datapack:
        shutil.copy(FIX / "datapack_sample.json", work / "state" / "datapack_2026-10-28.json")


# ======================================================================
# DataPack → ③
# ======================================================================

def test_datapack_to_state_matches_expected():
    s = ledger.state_from_datapack(_json("datapack_sample.json"))
    exp = _json("portfolio_state_expected.json")
    for k in ("as_of", "nav", "cash", "holdings", "reconciled"):
        assert s[k] == exp[k], k
    assert s["prev_outcome"] == "executed" and s["violations"] == 0


def test_state_keeps_contract_shape():
    """③ 至少要有 contracts.md 規定的 5 個欄位，型別相同（介面不變，只往後加選填欄位）。"""
    s = ledger.state_from_datapack(_json("datapack_sample.json"))
    sample = _json("portfolio_state_sample.json")
    for k, v in sample.items():
        assert type(s[k]) is type(v), k
    assert all(isinstance(c, str) and isinstance(n, int) for c, n in s["holdings"].items())


def test_day1_datapack():
    s = ledger.state_from_datapack(_json("datapack_day1.json"))
    day1 = _json("portfolio_state_day1.json")
    assert (s["as_of"], s["nav"], s["cash"], s["holdings"]) == (day1["as_of"], day1["nav"], day1["cash"], day1["holdings"])


def test_not_ready_raises():
    with pytest.raises(ledger.DataPackNotReady, match="prev_settlement"):
        ledger.state_from_datapack(_json("datapack_not_ready.json"))


def test_receivable_shares_excluded_from_holdings():
    dp = _json("datapack_sample.json")
    dp["holdings"].append({"code": "6669", "shares": 0, "receivable_shares": 9913,
                           "close_price": 2610.0, "tradable_weight": None})
    s = ledger.state_from_datapack(dp)
    assert "6669" not in s["holdings"] and s["receivable_shares"] == {"6669": 9913}


# ======================================================================
# 自算帳務
# ======================================================================

def _official_T():
    with open(FIX / "official_T_sample.csv", encoding="utf-8-sig", newline="") as f:
        return {r["code"]: {"close": float(r["close"]), "vwap": float(r["vwap"]) if r["vwap"] else None}
                for r in csv.DictReader(f)}


def test_simulate_fees_and_tax():
    prev = _json("portfolio_state_sample.json")
    s = ledger.simulate(prev, _json("orders_expected.json"), _official_T(), T)
    sell, buy = 2000 * 1484.0, 108000 * 42.9
    exp_cash = prev["cash"] + sell * (1 - config.FEE_RATE - config.SELL_TAX_RATE) - buy * (1 + config.FEE_RATE)
    assert s["cash"] == pytest.approx(exp_cash)
    assert s["holdings"]["2330"] == 15000 and s["holdings"]["2891"] == 108000
    assert len(s["holdings"]) == 25


def test_simulate_matches_datapack_within_tolerance():
    prev = _json("portfolio_state_sample.json")
    s = ledger.simulate(prev, _json("orders_expected.json"), _official_T(), T)
    assert ledger.reconcile(ledger.state_from_datapack(_json("datapack_sample.json")), s) == []


def test_reconcile_reports_differences():
    dp_state = ledger.state_from_datapack(_json("datapack_sample.json"))
    bad = copy.deepcopy(dp_state)
    bad["holdings"]["2330"] = 16000
    bad["cash"] -= 50_000
    diffs = ledger.reconcile(dp_state, bad)
    assert any("2330" in d and "16,000" in d for d in diffs)
    assert any("現金" in d for d in diffs)


@pytest.mark.parametrize("outcome", ["none", "voided"])
def test_voided_or_none_means_no_fills(outcome):
    prev = _json("portfolio_state_sample.json")
    s = ledger.simulate(prev, _json("orders_expected.json"), _official_T(), T, outcome=outcome)
    assert s["holdings"] == prev["holdings"] and s["cash"] == prev["cash"]


def test_no_vwap_or_excluded_not_filled():
    prev = _json("portfolio_state_sample.json")
    off = _official_T()
    off["2891"]["vwap"] = None
    s = ledger.simulate(prev, _json("orders_expected.json"), off, T, excluded=["2330"])
    assert s["holdings"]["2330"] == 17000 and "2891" not in s["holdings"]
    assert len(s["skipped"]) == 2


# ======================================================================
# overweight_days
# ======================================================================

def test_overweight_days_counts_and_resets():
    st = {"nav": 100_000_000.0, "holdings": {"2317": 50000, "2330": 10000}, "close": {"2317": 250.0, "2330": 1500.0}}
    # 2317：50,000 × 250 = 12.5% > 10%；2330：15% ≤ 25%
    assert ledger.compute_overweight_days(st, None) == {"2317": 1}
    assert ledger.compute_overweight_days(st, {"overweight_days": {"2317": 4}}) == {"2317": 5}
    st["holdings"]["2317"] = 30000                                  # 降到 7.5% → 重新計算
    assert ledger.compute_overweight_days(st, {"overweight_days": {"2317": 5}}) == {}


# ======================================================================
# settle（P-A2）：M2 判定
# ======================================================================

def test_settle_with_datapack(work):
    _setup_day(work)
    res = ledger.settle(T)
    assert res["ok"] is True and res["missing"] == []
    out = json.loads((work / "state" / "portfolio_2026-10-27.json").read_text(encoding="utf-8"))
    exp = _json("portfolio_state_expected.json")
    for k in exp:
        assert out[k] == exp[k], k
    assert out["self_check"] == {"ok": True, "diffs": []}
    assert out["overweight_days"] == {}


def test_settle_without_datapack_uses_self(work):
    _setup_day(work, with_datapack=False)
    res = ledger.settle(T)
    assert res["ok"] is False and "datapack" in res["missing"]
    assert res["state"]["source"] == "self" and res["state"]["reconciled"] is False
    assert res["state"]["holdings"] == _json("portfolio_state_expected.json")["holdings"]


def test_settle_not_ready_raises(work):
    _setup_day(work, with_datapack=False)
    shutil.copy(FIX / "datapack_not_ready.json", work / "state" / "datapack_2026-10-28.json")
    with pytest.raises(ledger.DataPackNotReady):
        ledger.settle(T)


def test_settle_nothing_available_raises(work):
    with pytest.raises(FileNotFoundError):
        ledger.settle(T)


def test_three_day_chain(work):
    """原 B4 完成標準：連續 3 天記帳（10/27 → 10/28 → 10/29，後兩天沒有委託，只有價格變動）。"""
    _setup_day(work)
    ledger.settle(T)
    rows = list(csv.DictReader(open(FIX / "official_T_sample.csv", encoding="utf-8-sig")))
    for day, bump in ((date(2026, 10, 28), 1.01), (date(2026, 10, 29), 0.98)):
        with open(work / "official" / f"{day}.csv", "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            for r in rows:
                r = dict(r, close=str(round(float(r["close"]) * bump, 2)))
                w.writerow(r)
        res = ledger.settle(day)
        assert res["state"]["source"] == "self"
        assert res["state"]["holdings"] == _json("portfolio_state_expected.json")["holdings"]
    s29 = json.loads((work / "state" / "portfolio_2026-10-29.json").read_text(encoding="utf-8"))
    s27 = _json("portfolio_state_expected.json")
    assert s29["cash"] == pytest.approx(s27["cash"])                 # 沒有委託，現金不變
    assert s29["nav"] != pytest.approx(s27["nav"])                   # 淨值隨收盤價變動


def test_real_trial_datapack_not_ready():
    """10/21 從後台下載的真實 DataPack（試運行，trade_date 10/22）：沒有結算資料 → DataPackNotReady。"""
    dp = json.loads((Path(__file__).parent / "fixtures" / "contracts" / "datapack_trial_2026-10-22.json").read_text(encoding="utf-8"))
    assert dp["team_id"] == "TEAM_11624" and dp["account"] is None
    with pytest.raises(ledger.DataPackNotReady, match="prev_settlement"):
        ledger.state_from_datapack(dp)


# ======================================================================
# A-N39：官方檔名、多個檔取最新、DataPack 落後一天
# ======================================================================

def _put_official_name(work, name, generated_at=None, trade_date=None):
    dp = _json("datapack_sample.json")
    if generated_at:
        dp["generated_at"] = generated_at
    if trade_date:
        dp["trade_date"] = trade_date
    (work / "state" / name).write_text(json.dumps(dp, ensure_ascii=False), encoding="utf-8")
    return dp


def test_settle_reads_official_filename(work):
    """官方下載的原始檔名 DataPack_396_<trade_date>.json 不用改名也讀得到。"""
    _setup_day(work, with_datapack=False)
    _put_official_name(work, "DataPack_396_2026-10-28.json")
    res = ledger.settle(T)
    assert res["ok"] is True and res["state"]["source"] == "datapack"
    assert any("DataPack_396_2026-10-28.json" in n for n in res["notes"])


def test_official_filename_picks_latest_and_checks_content(work):
    """多個檔取 generated_at 最新；內容的 trade_date 不符、不是 DataPack 的檔案略過；程式檔名優先。"""
    _put_official_name(work, "DataPack_396_2026-10-28.json", "2026-10-27T18:58:18+08:00")
    _put_official_name(work, "DataPack_396_2026-10-28 (1).json", "2026-10-27T21:37:00+08:00")
    _put_official_name(work, "DataPack_396_2026-10-28 (2).json", "2026-10-27T23:00:00+08:00", trade_date="2026-10-29")
    (work / "state" / "DataPack_9_2026-10-28.json").write_text('{"doc_type": "D-Plan"}', encoding="utf-8")
    _put_official_name(work, "datapack_2026-10-28.old.json", "2026-10-28T23:59:00+08:00")   # B-N35：不是官方檔名 → 不算
    notes = []
    p = ledger.find_datapack(date(2026, 10, 28), notes)
    assert p.name == "DataPack_396_2026-10-28 (1).json"
    assert any("共 2 個" in n for n in notes) and sum("略過" in n for n in notes) == 2
    shutil.copy(FIX / "datapack_sample.json", work / "state" / "datapack_2026-10-28.json")
    assert ledger.find_datapack(date(2026, 10, 28)).name == "datapack_2026-10-28.json"


def test_settle_datapack_behind_uses_self(work):
    """DataPack 落後一天（結算日早於要結算的日期）：不直接失敗，改用自算帳務並警告；重新下載正確的後重跑覆蓋。"""
    _setup_day(work, with_datapack=False)
    dp = _json("datapack_sample.json")
    dp["as_of_date"] = "2026-10-23"                     # 官方還沒結算 10/27
    (work / "state" / "datapack_2026-10-28.json").write_text(json.dumps(dp), encoding="utf-8")
    res = ledger.settle(T)
    assert res["ok"] is False and res["state"]["source"] == "self" and "datapack" in res["missing"]
    assert any(n.startswith("DataPack 落後") for n in res["notes"])
    shutil.copy(FIX / "datapack_sample.json", work / "state" / "datapack_2026-10-28.json")
    res2 = ledger.settle(T)
    assert res2["ok"] is True and res2["state"]["source"] == "datapack"


def test_settle_datapack_behind_without_self_is_not_ready(work):
    """落後且無法自算（缺前一天帳務）→ DataPackNotReady，交給 run_all 重試／退回。"""
    dp = _json("datapack_sample.json")
    dp["as_of_date"] = "2026-10-23"
    (work / "state" / "datapack_2026-10-28.json").write_text(json.dumps(dp), encoding="utf-8")
    with pytest.raises(ledger.DataPackNotReady):
        ledger.settle(T)
