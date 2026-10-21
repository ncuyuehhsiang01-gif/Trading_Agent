"""B12 除權息（corp_actions.py）：離線測試。"""
import csv
import json
from datetime import date

import pytest

import config
import corp_actions as ca

D = date(2026, 10, 20)
T49U = {"stat": "OK", "fields": ["資料日期", "股票代號", "股票名稱", "除權息前收盤價", "除權息參考價", "權值+息值", "權/息",
                                 "漲停價格", "跌停價格", "開盤競價基準", "減除股利參考價", "詳細資料"],
        "data": [["115年10月20日", "2330", "台積電", "1,480.00", "1,475.00", "5.00", "息", "", "", "", "", ""],
                 ["115年09月18日", "2317", "鴻海", "200.00", "190.00", "10.00", "權息", "", "", "", "", ""],
                 ["115年10月20日", "9999", "池外", "10", "9", "1", "息", "", "", "", "", ""]]}
T48U = {"stat": "OK", "fields": ["除權除息日期", "股票代號", "名稱", "除權息", "無償配股率", "現金增資配股率",
                                 "現金增資認購價", "現金股利", "詳細資料", "參考價試算"],
        "data": [["115年10月20日", "2330", "台積電", "息", "", "", "", "5.0", "", ""],
                 ["115年10月28日", "2454", "聯發科", "權息", "0.05", "", "", "20.0", "", ""],
                 ["116年01月05日", "2454", "聯發科", "息", "", "", "", "1", "", ""]]}


def test_parse_date():
    assert ca.parse_date("115年10月20日") == D
    assert ca.parse_date("115/1/5") == date(2026, 1, 5)
    assert ca.parse_date("1151020") == D and ca.parse_date("20261020") == D
    assert ca.parse_date("") is None


def test_parse_events_and_merge():
    codes = {"2330", "2317", "2454"}
    a, _ = ca.parse_events(ca.to_records(T49U), codes)
    b, _ = ca.parse_events(ca.to_records(T48U), codes)
    rows = ca.merge(a + b)
    by = {(r["code"], r["ex_date"]): r for r in rows}
    tsmc = by[("2330", "2026-10-20")]
    assert tsmc == {"code": "2330", "ex_date": "2026-10-20", "kind": "息", "cash_dividend": 5.0,
                    "stock_ratio": None, "prev_close": 1480.0, "ref_price": 1475.0}
    assert by[("2317", "2026-09-18")]["cash_dividend"] is None        # 權息的「權值＋息值」不是現金股利
    assert by[("2454", "2026-10-28")]["stock_ratio"] == 0.05 and by[("2454", "2026-10-28")]["ref_price"] is None
    assert ("9999", "2026-10-20") not in by


def test_parse_events_bad_columns():
    with pytest.raises(ValueError):
        ca.parse_events([{"x": 1}], {"2330"})


def test_build_writes_files(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CORP_ACTIONS_DIR", str(tmp_path / "ca"))

    def fake(url):
        if "TWT49U" in url:
            return T49U
        if "TWT48U" in url:
            return T48U
        raise RuntimeError("HTTP 404")

    res = ca.build(D, fetch_json=fake)
    assert res["missing"] == ["TPEx 除權除息計算結果"] and not res["ok"]
    with open(tmp_path / "ca" / f"{D}.csv", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert list(rows[0].keys()) == ca.COLUMNS
    assert [(r["code"], r["ex_date"]) for r in rows] == [("2317", "2026-09-18"), ("2330", "2026-10-20"),
                                                         ("2454", "2026-10-28")]   # 116/01/05 超出 15 天 → 不列
    src = json.loads((tmp_path / "ca" / f"{D}.sources.json").read_text(encoding="utf-8"))
    assert [s["authority"] for s in src] == ["twse", "twse"]
    with pytest.raises(RuntimeError):
        ca.build(D, fetch_json=lambda u: (_ for _ in ()).throw(RuntimeError("down")))
