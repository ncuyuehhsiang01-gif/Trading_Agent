"""A2 D-Plan 組裝的測試。

執行：python -m pytest tests/test_dplan_builder.py -v
"""
import json
import re
from datetime import date, datetime
from pathlib import Path

import pytest

import config
import dplan_builder
from dplan_builder import (build_dplan, dplan_filename, get_code_version, make_agent_metadata,
                           renumber_ids, save_dplan)

FIX = Path(__file__).parent / "fixtures"
TS = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$")


def _json(rel):
    return json.loads((FIX / rel).read_text(encoding="utf-8"))


@pytest.fixture
def full():
    return _json("contracts/dplan_sample_full.json")


def _temp_id_plan():
    """LLM 風格的輸出：各層用暫時代號，順序也打亂。"""
    return {
        "sources": [{"source_id": "src_twse", "authority": "twse", "url": "https://x", "content_as_of": "2026-10-26T13:30:00+08:00"},
                    {"source_id": "src_yf", "authority": "vendor", "url": "https://y", "content_as_of": "2026-10-26T14:30:00+08:00"}],
        "observations": [{"obs_id": "o_mkt", "source_ref": ["src_twse"], "statement": "150 檔上漲 90 檔", "values": {"up": 90}},
                         {"obs_id": "o_2330", "source_ref": ["src_yf", "src_twse"], "statement": "2330 近 20 日 +5%", "values": {"r": 0.05}}],
        "market_view": {"basis_refs": ["o_mkt"], "logic": "x" * 20, "regime": "neutral", "stance": "neutral",
                        "posture": {"net_exposure_intent": "hold", "target_cash_pct_range": [0.03, 0.1]},
                        "counter_evidence": None},
        "inferences": [{"inf_id": "i_b", "premise_refs": ["o_2330"], "logic": "y" * 20, "counter_evidence": None},
                       {"inf_id": "i_a", "premise_refs": ["o_mkt", "o_2330"], "logic": "z" * 20, "counter_evidence": None}],
        "decisions": [{"decision_id": "d_sell", "ticker": "2330", "action": "TRIM", "target_weight": 0.2,
                       "inference_refs": ["i_a"], "funding_for": ["d_buy"]},
                      {"decision_id": "d_buy", "ticker": "2891", "action": "BUY", "target_weight": 0.04,
                       "inference_refs": ["i_b", "i_a"]}],
        "no_trade_decisions": [{"ticker": "2317", "reason_refs": ["i_b"]}],
        "orders": [{"ticker": "2330", "side": "SELL", "shares": 1000, "decision_ref": "d_sell"},
                   {"ticker": "2891", "side": "BUY", "shares": 1000, "decision_ref": "d_buy"}],
    }


# ---------- renumber_ids ----------

def test_renumber_is_identity_on_official_numbering(full):
    assert renumber_ids(full) == full


def test_renumber_temp_ids_and_refs():
    plan = _temp_id_plan()
    out = renumber_ids(plan)
    assert [s["source_id"] for s in out["sources"]] == ["S1", "S2"]
    assert [o["obs_id"] for o in out["observations"]] == ["O1", "O2"]
    assert out["observations"][1]["source_ref"] == ["S2", "S1"]
    assert out["market_view"]["basis_refs"] == ["O1"]
    assert [i["inf_id"] for i in out["inferences"]] == ["I1", "I2"]
    assert out["inferences"][1]["premise_refs"] == ["O1", "O2"]
    assert out["decisions"][0]["inference_refs"] == ["I2"]
    assert out["decisions"][0]["funding_for"] == ["D2"]
    assert out["decisions"][1]["inference_refs"] == ["I1", "I2"]
    assert out["no_trade_decisions"][0]["reason_refs"] == ["I1"]
    assert [o["decision_ref"] for o in out["orders"]] == ["D1", "D2"]
    assert plan["decisions"][0]["decision_id"] == "d_sell", "不可修改輸入"


def test_renumber_keeps_unknown_ref():
    plan = _temp_id_plan()
    plan["decisions"][1]["inference_refs"] = ["I9"]          # 不存在、也不和新 ID 撞名
    assert renumber_ids(plan)["decisions"][1]["inference_refs"] == ["I9"]


def test_renumber_marks_unknown_ref_that_collides():
    plan = _temp_id_plan()
    plan["decisions"][1]["inference_refs"] = ["I2"]          # 舊代號是 i_a／i_b，I2 不存在，但會和新的 I2 撞名
    assert renumber_ids(plan)["decisions"][1]["inference_refs"] == ["I2#missing"]


# ---------- build_dplan / 檔名 / 存檔 ----------

def test_build_dplan_shape():
    plan = _temp_id_plan()
    sources = [{k: v for k, v in s.items() if k != "source_id"} for s in plan["sources"]]   # 介面 ② 沒有 source_id
    plan["observations"] = [dict(o, source_ref=["S1"]) for o in plan["observations"]]
    plan["decisions"].append({"decision_id": "d_out", "ticker": "2412", "action": "SELL_ALL",
                              "target_weight": 0.03, "inference_refs": ["i_a"]})
    out = build_dplan(date(2026, 10, 27), sources, plan["observations"], plan["market_view"],
                      plan["inferences"], plan["decisions"], plan["no_trade_decisions"], plan["orders"],
                      {"code_version": "git:abc1234"}, team_id="TEAM_042")
    assert list(out)[:4] == ["schema_version", "doc_type", "team_id", "trade_date"]
    assert out["schema_version"] == config.SCHEMA_VERSION == "4.3" and out["doc_type"] == "D-Plan"
    assert out["trade_date"] == "2026-10-27" and out["team_id"] == "TEAM_042"
    assert [s["source_id"] for s in out["sources"]] == ["S1", "S2"]
    assert out["decisions"][2]["target_weight"] == 0, "SELL_ALL 權重一律為 0"


def test_dplan_filename():
    assert dplan_filename(date(2026, 10, 27), "TEAM_042") == "D-Plan_TEAM_042_2026-10-27.json"
    assert dplan_filename("2026-10-27", "TEAM_042") == "D-Plan_TEAM_042_2026-10-27.json"


def test_save_dplan_roundtrip(full, tmp_path):
    path = save_dplan(full, out_dir=str(tmp_path))
    assert Path(path).name == "D-Plan_TEAM_042_2026-10-27.json"
    text = Path(path).read_text(encoding="utf-8")
    assert "台積電" in text, "中文要直接寫出，不轉成 \\u 編碼"
    assert json.loads(text) == full
    save_dplan(full, out_dir=str(tmp_path))                  # 同日重跑覆蓋同一檔
    assert len(list(tmp_path.iterdir())) == 1


# ---------- agent_metadata ----------

def test_make_agent_metadata():
    meta = make_agent_metadata("gemini-3.5-flash", datetime(2026, 10, 26, 19, 30, 5),
                               datetime(2026, 10, 26, 19, 41, 0), input_tokens=1200)
    assert meta["model_provider"] == "google" and meta["model_version"] == "gemini-3.5-flash"
    assert meta["run_started_at"] == "2026-10-26T19:30:05+08:00"
    assert TS.match(meta["run_completed_at"])
    assert meta["input_tokens"] == 1200 and "output_tokens" not in meta
    assert re.match(r"^(git:[0-9a-f]{7}(-dirty)?|unknown)$", meta["code_version"])


def test_code_version_without_git(tmp_path, monkeypatch):
    monkeypatch.setattr(dplan_builder, "_ROOT", tmp_path)
    monkeypatch.setattr(dplan_builder, "_git", lambda *a: None)
    assert get_code_version() == "unknown"
    (tmp_path / ".git" / "refs" / "heads").mkdir(parents=True)
    (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (tmp_path / ".git" / "refs" / "heads" / "main").write_text("a1b2c3d4e5f6\n", encoding="utf-8")
    assert get_code_version() == "git:a1b2c3d"
