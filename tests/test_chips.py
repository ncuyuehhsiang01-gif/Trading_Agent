"""B9 籌碼的測試（不需網路）。執行：python -m pytest tests/test_chips.py -v"""
import csv
from datetime import date

import pytest

import chips
import config
import data_official as do

T86_FIELDS = ["證券代號", "證券名稱", "外陸資買進股數(不含外資自營商)", "外陸資賣出股數(不含外資自營商)",
              "外陸資買賣超股數(不含外資自營商)", "外資自營商買進股數", "外資自營商賣出股數", "外資自營商買賣超股數",
              "投信買進股數", "投信賣出股數", "投信買賣超股數", "自營商買賣超股數", "自營商買進股數(自行買賣)",
              "自營商賣出股數(自行買賣)", "自營商買賣超股數(自行買賣)", "自營商買進股數(避險)",
              "自營商賣出股數(避險)", "自營商買賣超股數(避險)", "三大法人買賣超股數"]


def _t86(net_f="22,670,749"):
    row = ["2317", "鴻海", "1", "1", net_f, "0", "0", "0", "1", "1", "-238,700", "934,672",
           "0", "0", "100", "0", "0", "834,672", "23,366,721"]
    return {"stat": "OK", "date": "20261016", "fields": T86_FIELDS, "data": [row]}


def test_parse_t86_by_field_name():
    x = chips.parse_t86(_t86())["2317"]
    assert x == {"foreign_net": 22670749, "trust_net": -238700, "dealer_net": 934672}


def test_parse_t86_no_data():
    with pytest.raises(do.StaleDataError):
        chips.parse_t86({"stat": "很抱歉，沒有符合條件的資料!"})


def test_parse_qfiis():
    js = {"stat": "OK", "fields": ["證券代號", "證券名稱", "國際證券編碼", "發行股數", "外資及陸資尚可投資股數",
                                    "全體外資及陸資持有股數", "外資及陸資尚可投資比率", "全體外資及陸資持股比率",
                                    "外資及陸資共用法令投資上限比率"],
          "data": [["2330", "台積電", "x", "1", "1", "1", "26.3", "73.70", "100.00"]]}
    assert chips.parse_qfiis(js) == {"2330": 0.737}


def test_parse_tpex_keywords():
    recs = [{"Date": "1151016", "SecuritiesCompanyCode": "6488", "CompanyName": "環球晶",
             "ForeignInvestorsExcludeDealers-Difference": "1,000", "ForeignDealers-Difference": "5",
             "SecuritiesInvestmentTrustCompanies-Difference": "-200",
             "Dealers-Difference": "300", "TotalDifference": "1,100"}]
    d, out = chips.parse_tpex_3insti(recs)
    assert d == date(2026, 10, 16)
    assert out["6488"] == {"foreign_net": 1000, "trust_net": -200, "dealer_net": 300}


def test_parse_tpex_unknown_keys_raises():
    with pytest.raises(ValueError, match="probe"):
        chips.parse_tpex_3insti([{"Date": "1151016", "Code": "6488", "X": "1"}])


def test_aggregate_sums_and_days():
    days = [date(2026, 9, 18 + i) for i in range(0)]
    from trade_calendar import trade_dates_between
    days = trade_dates_between(date(2026, 9, 1), date(2026, 10, 16))[-20:]
    uni = [{"code": "2317", "market": "上市"}, {"code": "6488", "market": "上櫃"}]
    daily = {x: {"2317": {"foreign_net": 10.0, "trust_net": -1.0, "dealer_net": 0.0,
                          "foreign_hold_pct": 0.40 + i * 0.001}} for i, x in enumerate(days)}
    for x in days[-2:]:
        daily[x]["6488"] = {"foreign_net": 5.0, "trust_net": None, "dealer_net": 1.0, "foreign_hold_pct": None}
    vol = {"2317": {x: 100.0 for x in days}}
    rows = {r["code"]: r for r in chips.aggregate(days[-1], uni, days, daily, vol)}
    a = rows["2317"]
    assert (a["foreign_net_5d"], a["foreign_net_20d"], a["trust_net_20d"]) == (50, 200, -20)
    assert (a["volume_5d"], a["volume_20d"], a["days_20d"]) == (500, 2000, 20)
    assert a["foreign_hold_pct"] == pytest.approx(0.419) and a["foreign_hold_pct_20d_ago"] == pytest.approx(0.40)
    b = rows["6488"]
    assert (b["foreign_net_5d"], b["trust_net_5d"], b["days_5d"], b["volume_5d"]) == (10, None, 2, None)


def test_build_offline_writes_files(tmp_path, monkeypatch):
    uni = tmp_path / "universe.csv"
    uni.write_text("code,name,market,list_order\n2317,,上市,1\n6488,,上櫃,2\n", encoding="utf-8")
    monkeypatch.setattr(config, "UNIVERSE_PATH", str(uni))
    monkeypatch.setattr(config, "CHIPS_DIR", str(tmp_path / "chips"))
    from trade_calendar import trade_dates_between
    days = trade_dates_between(date(2026, 9, 1), date(2026, 10, 16))[-20:]
    universe = chips.load_universe()
    for x in days:
        chips.save_daily(x, {"2317": {"foreign_net": 1, "trust_net": 2, "dealer_net": 3, "foreign_hold_pct": 0.5}}, universe)
    res = chips.build(date(2026, 10, 16), fetch=False)
    assert res["missing"] == ["6488"]
    with open(tmp_path / "chips" / "2026-10-16.csv", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert list(rows[0].keys()) == chips.COLUMNS and rows[0]["foreign_net_20d"] == "20"
