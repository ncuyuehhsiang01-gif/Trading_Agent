"""C1 介面約定測試：確認共用範例檔彼此一致、符合 contracts.md，且各模組空殼可被 import。

執行：在專案根目錄啟用 .venv 後執行 `pytest`
"""
import csv
import importlib
import json
import math
import re
from pathlib import Path

import jsonschema
import pytest

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / "tests" / "fixtures" / "contracts"
OFFICIAL = ROOT / "tests" / "fixtures" / "official"
TS = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?\+08:00$")


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


@pytest.fixture(scope="module")
def universe():
    return {r["code"]: r for r in load_csv(ROOT / "universe.csv")}


@pytest.fixture(scope="module")
def official_rows():
    return load_csv(CONTRACTS / "official_sample.csv")


@pytest.fixture(scope="module")
def prev_close(official_rows):
    return {r["code"]: float(r["close"]) for r in official_rows}


@pytest.fixture(scope="module")
def state():
    return load_json(CONTRACTS / "portfolio_state_sample.json")


@pytest.fixture(scope="module")
def validator():
    schema = load_json(OFFICIAL / "D-Plan.schema.json")
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


def official_formula(decisions, state, prev_close):
    """官方公式的參考實作，只用來確認範例檔數字正確（正式實作是 B 的 derive_orders）。"""
    orders = []
    for d in decisions:
        target = math.floor(d["target_weight"] * state["nav"] / prev_close[d["ticker"]] / 1000) * 1000
        diff = target - state["holdings"].get(d["ticker"], 0)
        if diff:
            orders.append({"ticker": d["ticker"], "side": "BUY" if diff > 0 else "SELL",
                           "shares": abs(diff), "decision_ref": d["decision_id"]})
    return orders


def project_no_fee(state, orders, prev_close):
    """用前日收盤價、不含費用試算委託後狀態（與官方 C12 相同口徑）。"""
    holdings = dict(state["holdings"])
    net_flow = 0.0
    for o in orders:
        sign = 1 if o["side"] == "BUY" else -1
        holdings[o["ticker"]] = holdings.get(o["ticker"], 0) + sign * o["shares"]
        net_flow += sign * o["shares"] * prev_close[o["ticker"]]
    holdings = {c: s for c, s in holdings.items() if s > 0}
    cash_pct = (state["cash"] - net_flow) / state["nav"]
    return holdings, net_flow, cash_pct


# ---------- ② 官方價量與特徵 ----------

def test_official_sample_format(official_rows, universe):
    assert list(official_rows[0].keys()) == ["code", "market", "close", "trade_volume", "trade_value", "vwap"]
    for r in official_rows:
        assert re.fullmatch(r"\d{4}", r["code"])
        assert r["code"] in universe and r["market"] == universe[r["code"]]["market"]
        vol, value = int(r["trade_volume"]), int(r["trade_value"])
        assert float(r["close"]) > 0 and vol > 0
        assert abs(float(r["vwap"]) - value / vol) < 0.01


def test_features_sample_format(official_rows):
    rows = load_csv(CONTRACTS / "features_sample.csv")
    assert list(rows[0].keys()) == ["code", "date", "ret_5d", "ret_20d", "vol_20d", "ma20_gap", "volume_ratio"]
    assert {r["code"] for r in rows} == {r["code"] for r in official_rows}
    for r in rows:
        assert r["date"] == "2026-10-26"
        for k in ("ret_5d", "ret_20d", "vol_20d", "ma20_gap", "volume_ratio"):
            assert abs(float(r[k])) < 10, "比例應以小數表示（0.05 = 5%）"


@pytest.mark.parametrize("name", ["official_sample.sources.json", "features_sample.sources.json"])
def test_sources_format(name):
    for s in load_json(CONTRACTS / name):
        assert "source_id" not in s, "source_id 由 A 的組裝程式編號"
        assert s["authority"] in {"twse", "tpex", "taifex", "mops", "fininst", "media", "vendor", "other"}
        assert s["url"].startswith("https://")
        assert TS.match(s["content_as_of"]) and TS.match(s["fetched_at"])


# ---------- ③ 帳務狀態 ----------

def test_portfolio_state_sample(state, prev_close):
    assert set(state) == {"as_of", "nav", "cash", "holdings", "reconciled"}
    assert isinstance(state["nav"], float) and isinstance(state["cash"], float)
    for code, shares in state["holdings"].items():
        assert re.fullmatch(r"\d{4}", code)
        assert isinstance(shares, int) and shares > 0 and shares % 1000 == 0
    value = sum(s * prev_close[c] for c, s in state["holdings"].items())
    assert abs(state["cash"] + value - state["nav"]) < 1, "nav 應等於現金 + Σ 股數 × 前日收盤價"


def test_portfolio_state_day1():
    s = load_json(CONTRACTS / "portfolio_state_day1.json")
    assert s["nav"] == s["cash"] == 1_000_000_000.0 and s["holdings"] == {}


# ---------- ④ 決策 → 委託 ----------

def test_orders_expected_match_official(state, prev_close):
    decisions = load_json(CONTRACTS / "decisions_sample.json")
    expected = load_json(CONTRACTS / "orders_expected.json")
    assert official_formula(decisions, state, prev_close) == expected
    official = load_json(OFFICIAL / "D-Plan_TEAM_042_2026-10-28.json")["orders"]
    assert expected == [{k: o[k] for k in ("ticker", "side", "shares", "decision_ref")} for o in official]


def test_full_sample_numbers(state, prev_close):
    """補齊版正例：數字類檢查應全部通過。"""
    dplan = load_json(CONTRACTS / "dplan_sample_full.json")
    holdings, net_flow, cash_pct = project_no_fee(state, dplan["orders"], prev_close)
    low, high = dplan["market_view"]["posture"]["target_cash_pct_range"]
    assert 20 <= len(holdings) <= 30
    assert abs(net_flow) <= 0.02 * state["nav"]                       # hold
    assert low <= cash_pct <= high                                     # 4.75%
    for c, s in holdings.items():
        assert s * prev_close[c] / state["nav"] <= (0.25 if c == "2330" else 0.10)
    buys_only = [o for o in dplan["orders"] if o["side"] == "BUY"]    # 拿掉 D1 的調度賣出
    assert project_no_fee(state, buys_only, prev_close)[2] < low       # 缺口存在 → funding_for 成立
    listed = [d["ticker"] for d in dplan["decisions"]] + [n["ticker"] for n in dplan["no_trade_decisions"]]
    assert set(state["holdings"]) <= set(listed) and len(listed) == len(set(listed))


def test_counter_example_numbers(state, prev_close):
    """官方反例：預估現金 3.75%、淨買超 265 萬（與官方註記一致）。"""
    dplan = load_json(OFFICIAL / "D-Plan_TEAM_043_2026-10-28.json")
    _, net_flow, cash_pct = project_no_fee(state, dplan["orders"], prev_close)
    assert net_flow == pytest.approx(2_650_000)
    assert cash_pct == pytest.approx(0.0375)


# ---------- 官方 schema ----------

@pytest.mark.parametrize("path", [
    OFFICIAL / "D-Plan_TEAM_042_2026-10-28.json",
    OFFICIAL / "D-Plan_TEAM_043_2026-10-28.json",
    CONTRACTS / "dplan_sample_full.json",
])
def test_schema_valid(validator, path):
    errors = [e.message for e in validator.iter_errors(load_json(path))]
    assert errors == []


# ---------- 函式空殼 ----------

A_STUBS = {
    "dplan_builder": ["renumber_ids", "get_code_version", "make_agent_metadata",
                      "dplan_filename", "build_dplan", "save_dplan"],
    "dplan_check": ["check_schema", "check_structure", "check_dplan"],
    "fallback_agent": ["build_fallback"],
}
B_STUBS = {
    "trade_calendar": ["next_trade_date", "prev_trade_date"],
    "derive_orders": ["derive_orders", "project", "check_numbers"],
}


@pytest.mark.parametrize("module,names", A_STUBS.items())
def test_a_stubs_importable(module, names):
    mod = importlib.import_module(module)
    for n in names:
        assert callable(getattr(mod, n))


@pytest.mark.parametrize("module,names", B_STUBS.items())
def test_b_stubs_importable(module, names):
    mod = pytest.importorskip(module, reason="B 的空殼尚未合併")
    for n in names:
        assert callable(getattr(mod, n))
