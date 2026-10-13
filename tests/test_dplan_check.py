"""A2 D-Plan 結構檢查的測試（數字類檢查見 tests/test_derive_orders.py）。

執行：python -m pytest tests/test_dplan_check.py -v
"""
import copy
import json
from pathlib import Path

import pytest

from dplan_check import check_schema, check_structure

FIX = Path(__file__).parent / "fixtures"
NAME = "D-Plan_TEAM_042_2026-10-27.json"


def _json(rel):
    return json.loads((FIX / rel).read_text(encoding="utf-8"))


@pytest.fixture
def full():
    return _json("contracts/dplan_sample_full.json")


@pytest.fixture
def state():
    return _json("contracts/portfolio_state_sample.json")


def _has(errs, *words):
    return any(all(w in e for w in words) for e in errs)


# ---------- schema ----------

def test_schema_passes_official_and_full(full):
    assert check_schema(full) == []
    assert check_schema(_json("official/D-Plan_TEAM_042_2026-10-28.json")) == []
    assert check_schema(_json("official/D-Plan_TEAM_043_2026-10-28.json")) == []
    # v4.2 舊範例（10-27 版）在 v4.3 schema 下也要通過；B 的測試改用 10-28 版後刪除
    assert check_schema(_json("official/D-Plan_TEAM_042_2026-10-27.json")) == []


def test_schema_reports_path(full):
    bad = copy.deepcopy(full)
    bad["decisions"][0]["ticker"] = "23300"
    del bad["market_view"]["counter_evidence"]
    errs = check_schema(bad)
    assert _has(errs, "decisions/0/ticker") and _has(errs, "market_view", "counter_evidence")


# ---------- 結構 ----------

def test_full_sample_passes(full, state):
    assert check_structure(full, state, NAME) == []


def test_id_gap(full, state):
    full["observations"][4]["obs_id"] = "O6"
    assert _has(check_structure(full, state), "observations", "第 5 筆應為 O5", "O6")


def test_leading_zero(full, state):
    full["sources"][0]["source_id"] = "S01"
    assert _has(check_structure(full, state), "sources", "S1", "S01")


def test_duplicate_id(full, state):
    full["inferences"][2]["inf_id"] = "I2"
    assert _has(check_structure(full, state), "inferences", "重複", "I2")


def test_orphan_decision(full, state):
    full["decisions"][1]["inference_refs"] = ["I9"]
    assert _has(check_structure(full, state), "D2（2891）", "inference_refs", "I9", "孤兒決策")


def test_missing_refs_each_layer(full, state):
    full["observations"][0]["source_ref"] = ["S8"]
    full["market_view"]["basis_refs"] = ["O9"]
    full["inferences"][0]["premise_refs"] = ["O7"]
    full["no_trade_decisions"][0]["reason_refs"] = ["I4"]
    full["orders"][0]["decision_ref"] = "D5"
    errs = check_structure(full, state)
    for words in (("O1", "source_ref", "S8"), ("market_view", "O9"), ("I1", "premise_refs", "O7"),
                  ("2317", "reason_refs", "I4"), ("2330", "decision_ref", "D5")):
        assert _has(errs, *words), words


def test_renumber_marker_is_explained(full, state):
    full["decisions"][0]["inference_refs"] = ["I2#missing"]
    assert _has(check_structure(full, state), "I2（重新編號前的這個 ID 對應不到任何項目）")


def test_coverage_missing(state):
    official = _json("official/D-Plan_TEAM_042_2026-10-28.json")     # 官方範例只節錄 2 檔續抱
    errs = check_structure(official, state, "D-Plan_TEAM_042_2026-10-28.json")
    assert len(errs) == 1 and _has(errs, "21 檔", "2308", "no_trade_decisions")


def test_coverage_duplicates_and_not_held(full, state):
    full["no_trade_decisions"].append({"ticker": "2330", "reason_refs": ["I3"]})   # 已在 decisions
    full["no_trade_decisions"].append({"ticker": "2317", "reason_refs": ["I3"]})   # 重複
    full["no_trade_decisions"].append({"ticker": "2454", "reason_refs": ["I3"]})   # 沒有持股
    errs = check_structure(full, state)
    assert _has(errs, "2330", "同時出現")
    assert _has(errs, "no_trade_decisions", "多次", "2317")
    assert _has(errs, "2454", "沒有持股")


def test_day1_state_has_no_coverage_requirement():
    day1 = _json("contracts/portfolio_state_day1.json")
    plan = {"decisions": [], "no_trade_decisions": []}
    assert check_structure(plan, day1) == []


@pytest.mark.parametrize("name,words", [
    ("D-Plan_TEAM_043_2026-10-27.json", ("TEAM_043", "TEAM_042")),
    ("D-Plan_TEAM_042_2026-10-28.json", ("2026-10-28", "2026-10-27")),
    ("dplan.json", ("不符合",)),
])
def test_filename(full, state, name, words):
    assert _has(check_structure(full, state, name), *words)


def test_metadata_time_order(full, state):
    full["agent_metadata"]["run_completed_at"] = "2026-10-27T05:00:00+08:00"
    assert _has(check_structure(full, state), "run_completed_at", "早於")
