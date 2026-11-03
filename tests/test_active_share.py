"""B6 Active Share 的測試（不需網路）。執行：python -m pytest tests/test_active_share.py -v"""
import copy
import csv
import json
from pathlib import Path

import pytest

import active_share as asx
import config
from derive_orders import check_numbers

FIX = Path(__file__).parent / "fixtures" / "contracts"


def test_identical_portfolio_is_zero():
    w = {f"{1000 + i}": 0.05 for i in range(15)}
    assert asx.active_share_one(w, w) == pytest.approx(0.0)


def test_disjoint_portfolio():
    a = {f"{1000 + i}": 0.05 for i in range(15)}          # 前 15 大合計 75%
    b = {f"{2000 + i}": 0.06 for i in range(15)}          # 合計 90%
    assert asx.active_share_one(a, b, renormalize=False) == pytest.approx(0.5 * (0.75 + 0.90))
    assert asx.active_share_one(a, b, renormalize=True) == pytest.approx(1.0)


def test_only_top15_counted():
    ours = {f"{1000 + i}": 0.05 for i in range(20)}       # 第 16–20 名不算
    etf = {f"{1000 + i}": 0.05 for i in range(15, 20)}
    v = asx.active_share_one(ours, etf, renormalize=False)
    assert v == pytest.approx(0.5 * (15 * 0.05 + 5 * 0.05))


def test_min_and_check_message():
    ours = {"2330": 0.10, "2454": 0.10, **{f"{3000 + i}": 0.05 for i in range(13)}}
    holdings = {"00981A": {"2330": 0.10, "2454": 0.10, **{f"{3000 + i}": 0.05 for i in range(13)}},
                "00980A": {f"{4000 + i}": 0.06 for i in range(15)}}
    v, etf = asx.active_share(ours, holdings)
    assert (v, etf) == (pytest.approx(0.0), "00981A")
    msg = asx.check(ours, holdings)
    assert msg and "00981A" in msg[0] and "2330" in msg[0]
    assert asx.check(ours, {"00980A": holdings["00980A"]}) == []
    assert asx.active_share(ours, {}) == (None, None)


MONEYDJ_HTML = """<html><body><div>資料日期：2026/09/30</div>
<table><tr><th>股票名稱</th><th>持股(千股)</th><th>比例</th><th>增減</th></tr>
<tr><td>台積電</td><td>11,469.00</td><td>9.97</td><td>+0.59%</td></tr>
<tr><td>聯發科</td><td>5,085.00</td><td>8.77</td><td>+1.70%</td></tr>
<tr><td>貿聯-KY</td><td>100.00</td><td>1.20</td><td>0%</td></tr>
</table></body></html>"""


def test_parse_moneydj_and_name_mapping():
    dd, items = asx.parse_moneydj(MONEYDJ_HTML)
    assert dd == "2026-09-30"
    assert items[0] == ("台積電", pytest.approx(0.0997)) and len(items) == 3
    names = asx.name_to_code()
    assert names[asx._norm("台積電")] == "2330" and names[asx._norm("聯發科")] == "2454"


def test_load_holdings_manual_overrides(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ETF_HOLDINGS_DIR", str(tmp_path))
    with open(tmp_path / "2026-10-18.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(asx.HOLDING_COLUMNS)
        w.writerow(["00981A", 1, "2330", "台積電", 0.0997, "2026-09-30"])
        w.writerow(["00980A", 1, "", "某外國股", 0.05, "2026-09-30"])
    with open(tmp_path / "manual.csv", "w", encoding="utf-8", newline="") as f:
        f.write("etf,code,name,weight\n00981A,2454,聯發科,0.08\n")
    h = asx.load_holdings()
    assert h["00981A"] == {"2454": 0.08}                  # manual 覆蓋整檔 ETF
    assert h["00980A"] == {"NAME:某外國股": 0.05}


def test_check_numbers_item8(tmp_path, monkeypatch):
    """與共用範例委託後組合完全相同的 ETF → check_numbers 回報 Active Share 錯誤；沒有持股資料 → 不檢查。"""
    full = json.loads((FIX / "dplan_sample_full.json").read_text(encoding="utf-8-sig"))
    state = json.loads((FIX / "portfolio_state_sample.json").read_text(encoding="utf-8-sig"))
    with open(FIX / "official_sample.csv", encoding="utf-8-sig", newline="") as f:
        prev_close = {r["code"]: float(r["close"]) for r in csv.DictReader(f)}
    assert check_numbers(full, state, prev_close) == []
    from derive_orders import project
    w = project(state, full["orders"], prev_close)["weights"]
    monkeypatch.setattr(config, "ETF_HOLDINGS_DIR", str(tmp_path))
    with open(tmp_path / "2026-10-18.csv", "w", encoding="utf-8", newline="") as f:
        cw = csv.writer(f)
        cw.writerow(asx.HOLDING_COLUMNS)
        for i, (c, x) in enumerate(sorted(w.items(), key=lambda kv: -kv[1])[:15], 1):
            cw.writerow(["00999A", i, c, "", round(x, 6), "2026-09-30"])
    errs = check_numbers(full, state, prev_close)
    assert any("Active Share" in e and "00999A" in e for e in errs)


def test_empty_file_does_not_hide_older_data(tmp_path, monkeypatch):
    """Q-1030-02：10/25 網路斷線寫出只有表頭的檔案 → 要跳過，改用 10/21 的資料。"""
    monkeypatch.setattr(config, "ETF_HOLDINGS_DIR", str(tmp_path))
    with open(tmp_path / "2026-10-21.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(asx.HOLDING_COLUMNS)
        w.writerow(["00981A", 1, "2330", "台積電", 0.0997, "2026-10-20"])
    (tmp_path / "2026-10-25.csv").write_text(",".join(asx.HOLDING_COLUMNS) + "\n", encoding="utf-8")
    assert asx._latest_file().name == "2026-10-21.csv"
    assert asx.load_holdings() == {"00981A": {"2330": 0.0997}}


def test_update_all_failed_keeps_old_file(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ETF_HOLDINGS_DIR", str(tmp_path))
    monkeypatch.setattr(asx, "load_etf_list", lambda: [{"code": "00981A", "name": "x"}])
    monkeypatch.setattr(asx, "name_to_code", lambda: {})

    def boom(code):
        raise RuntimeError("Failed to resolve 'www.moneydj.com'")
    monkeypatch.setattr(asx, "fetch_etf", boom)
    from datetime import date
    res = asx.update(date(2026, 10, 25))
    assert res["ok"] is False and res["n_etf"] == 0
    assert not list(tmp_path.glob("2026-10-25*"))                   # 不寫空檔
    assert any("不寫新檔" in n for n in res["notes"])
