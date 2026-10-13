"""M1 驗證器整合檢查：A 的 dplan_check 接上 B 的 derive_orders.check_numbers。

判定標準見 contracts.md「預期結果」：
- 補齊版正例：完全通過
- 官方正例（v4.3，10-28 版，節錄版）：只有持股覆蓋錯誤
- 官方反例：孤兒決策（A）、股數不符、宣告 reduce 卻淨買超、現金不在宣告區間（B）全部抓到

執行：python -m pytest tests/test_m1.py -v
"""
import csv
import json
from pathlib import Path

import pytest

from derive_orders import project
from dplan_check import check_dplan

FIX = Path(__file__).parent / "fixtures"


def _json(rel):
    return json.loads((FIX / rel).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def state():
    return _json("contracts/portfolio_state_sample.json")


@pytest.fixture(scope="module")
def prev_close():
    with open(FIX / "contracts" / "official_sample.csv", encoding="utf-8-sig", newline="") as f:
        return {r["code"]: float(r["close"]) for r in csv.DictReader(f)}


def _has(errs, *words):
    return any(all(w in e for w in words) for e in errs)


def test_m1_full_sample_passes(state, prev_close):
    dplan = _json("contracts/dplan_sample_full.json")
    assert check_dplan(dplan, state, prev_close, "D-Plan_TEAM_042_2026-10-27.json") == []
    p = project(state, dplan["orders"], prev_close)
    assert p["n_holdings"] == 25
    assert p["cash_pct"] == pytest.approx(0.0475)
    assert p["net_flow"] == pytest.approx(1_630_000)


def test_m1_official_positive_only_coverage(state, prev_close):
    errs = check_dplan(_json("official/D-Plan_TEAM_042_2026-10-28.json"), state, prev_close,
                       "D-Plan_TEAM_042_2026-10-28.json")
    assert len(errs) == 1, errs
    assert _has(errs, "21 檔", "no_trade_decisions")


def test_m1_official_counter_example(state, prev_close):
    errs = check_dplan(_json("official/D-Plan_TEAM_043_2026-10-28.json"), state, prev_close,
                       "D-Plan_TEAM_043_2026-10-28.json")
    assert _has(errs, "D3（2454）", "I9", "孤兒決策")               # A：結構
    assert _has(errs, "D1（2330）", "3,000", "2,000")                # B：股數與官方公式不符
    assert _has(errs, "reduce", "2,650,000")                         # B：宣告與委託矛盾
    assert _has(errs, "3.75%", "8.00%", "15.00%")                    # B：現金不在宣告區間
    assert _has(errs, "21 檔")                                        # 節錄造成的持股覆蓋錯誤
    assert len(errs) == len(set(errs)), "同一則訊息不應重複"
