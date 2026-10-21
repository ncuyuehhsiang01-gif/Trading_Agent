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


# ---------- P-A16：上櫃三大法人依日期回補 ----------

def _row24(code, f, t, d):
    r = [code, "名稱"] + ["0"] * 22
    r[4], r[13], r[22] = f, t, d
    return r


def test_parse_tpex_hist_new_and_old_format():
    x = date(2026, 10, 16)
    new = {"date": "20261016", "tables": [{"fields": [f"c{i}" for i in range(24)],
                                            "data": [_row24("6488", "1,000", "-200", "300")]}]}
    assert chips.parse_tpex_hist(new, x)["6488"] == {"foreign_net": 1000, "trust_net": -200, "dealer_net": 300}
    old = {"reportDate": "115/10/16", "aaData": [_row24("6488", "5", "6", "7")]}
    assert chips.parse_tpex_hist(old, x)["6488"] == {"foreign_net": 5, "trust_net": 6, "dealer_net": 7}


def test_parse_tpex_hist_by_field_names():
    fields = ["代號", "名稱", "外資及陸資(不含外資自營商)-買賣超股數", "投信-買賣超股數", "自營商-買賣超股數"]
    js = {"date": "20261016", "tables": [{"fields": fields, "data": [["6488", "環球晶", "10", "20", "30"]]}]}
    assert chips.parse_tpex_hist(js, date(2026, 10, 16))["6488"] == {"foreign_net": 10, "trust_net": 20, "dealer_net": 30}


def test_parse_tpex_hist_wrong_date_or_shape():
    with pytest.raises(ValueError, match="不是要查的"):
        chips.parse_tpex_hist({"date": "20261015", "tables": [{"data": [_row24("6488", "1", "1", "1")]}]}, date(2026, 10, 16))
    with pytest.raises(ValueError, match="probe-hist"):
        chips.parse_tpex_hist({"date": "20261016", "tables": [{"data": [["6488", "x", "1"]]}]}, date(2026, 10, 16))
    assert chips.parse_tpex_hist({"date": "20261016", "tables": [{"data": []}]}, date(2026, 10, 16)) == {}


def test_tpex_hist_urls():
    urls = chips.tpex_hist_urls(date(2026, 10, 16))
    assert "date=2026/10/16" in urls[0] and "d=115/10/16" in urls[1]


def test_build_backfills_otc_by_date(tmp_path, monkeypatch):
    uni = tmp_path / "universe.csv"
    uni.write_text("code,name,market,list_order\n2317,,上市,1\n6488,,上櫃,2\n", encoding="utf-8")
    monkeypatch.setattr(config, "UNIVERSE_PATH", str(uni))
    monkeypatch.setattr(config, "CHIPS_DIR", str(tmp_path / "chips"))
    monkeypatch.setattr(config, "TWSE_RWD_SLEEP", 0)
    from trade_calendar import trade_dates_between
    d = date(2026, 10, 16)
    days = trade_dates_between(date(2026, 9, 1), d)[-20:]
    universe = chips.load_universe()
    for x in days:     # 上市已收齊 → 不會去抓 T86
        chips.save_daily(x, {"2317": {"foreign_net": 1, "trust_net": 2, "dealer_net": 3, "foreign_hold_pct": 0.5}}, universe)
    monkeypatch.setattr(chips, "collect_tpex_latest", lambda u: (d, {}))
    calls = []

    def fake_get_any(url):
        calls.append(url)
        x = date.fromisoformat(url.split("date=")[1][:10].replace("/", "-"))
        return {"date": x.strftime("%Y%m%d"), "tables": [{"data": [_row24("6488", "10", "20", "30")]}]}

    monkeypatch.setattr(chips.do, "_get_any", fake_get_any)
    res = chips.build(d, fetch=True, volume={})
    assert res["missing"] == [] and len(calls) == 20
    with open(tmp_path / "chips" / "2026-10-16.csv", encoding="utf-8") as f:
        rows = {r["code"]: r for r in csv.DictReader(f)}
    assert rows["6488"]["foreign_net_20d"] == "200" and rows["6488"]["days_20d"] == "20"
    assert rows["2317"]["foreign_net_20d"] == "20"            # 上市資料保留
    assert any("回補 20 天" in n for n in res["notes"])


def test_build_otc_backfill_failure_stops_early(tmp_path, monkeypatch):
    uni = tmp_path / "universe.csv"
    uni.write_text("code,name,market,list_order\n2317,,上市,1\n6488,,上櫃,2\n", encoding="utf-8")
    monkeypatch.setattr(config, "UNIVERSE_PATH", str(uni))
    monkeypatch.setattr(config, "CHIPS_DIR", str(tmp_path / "chips"))
    from trade_calendar import trade_dates_between
    d = date(2026, 10, 16)
    universe = chips.load_universe()
    for x in trade_dates_between(date(2026, 9, 1), d)[-20:]:
        chips.save_daily(x, {"2317": {"foreign_net": 1, "trust_net": 2, "dealer_net": 3, "foreign_hold_pct": 0.5}}, universe)
    monkeypatch.setattr(chips, "collect_tpex_latest", lambda u: (d, {}))
    calls = []

    def boom(url):
        calls.append(url)
        raise RuntimeError("HTTP 404")

    monkeypatch.setattr(chips.do, "_get_any", boom)
    res = chips.build(d, fetch=True, volume={})
    assert len(calls) == len(config.TPEX_3INSTI_HIST_URLS)        # 第一天失敗就停
    assert res["missing"] == ["6488"] and any("不再嘗試" in n for n in res["notes"])


def test_volume_prefers_official(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "OFFICIAL_DIR", str(tmp_path / "official"))
    (tmp_path / "official").mkdir()
    d1, d2 = date(2026, 10, 15), date(2026, 10, 16)
    (tmp_path / "official" / f"{d2}.csv").write_text("code,market,close,trade_volume\n6488,上櫃,100,5000\n", encoding="utf-8")
    calls = []

    def fake_dl(universe, days):
        calls.append(days)
        return {"6488": {d1: 7000.0, d2: 9999.0}}

    monkeypatch.setattr(chips, "download_volume", fake_dl)
    notes = []
    vol = chips.get_volume([{"code": "6488", "market": "上櫃"}], [d1, d2], notes)
    assert calls == [[d1]] and vol["6488"] == {d2: 5000.0, d1: 7000.0}     # 官方有的日子不用 yfinance

    def slow(universe, days):
        raise chips.do.FetchTimeout("yfinance 成交量下載超過 240 秒沒有回應")

    monkeypatch.setattr(chips, "download_volume", slow)
    notes = []
    vol = chips.get_volume([{"code": "6488", "market": "上櫃"}], [d1, d2], notes)
    assert vol["6488"] == {d2: 5000.0} and "volume 留空" in notes[0]


def test_run_with_timeout():
    import time as _t
    assert chips.do.run_with_timeout(lambda: 5, 1) == 5
    with pytest.raises(chips.do.FetchTimeout):
        chips.do.run_with_timeout(_t.sleep, 0.2, 2)
    chips.do.TIMED_OUT = False
