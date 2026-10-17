"""B2 官方價量收集的測試（不需網路，用 tests/fixtures/b2/ 的樣本）。

執行：python -m pytest tests/test_official_data.py -v
"""
import csv
import json
from datetime import date, datetime
from pathlib import Path

import pytest

import collect_daily as cd
import config
import data_official as do

FIX = Path(__file__).parent / "fixtures"
D = date(2026, 10, 8)


def _raw():
    load = lambda n: json.loads((FIX / "b2" / n).read_text(encoding="utf-8"))
    at = datetime(2026, 10, 8, 19, 5, 12, tzinfo=do.TZ)
    return {"twse": load("twse_sample.json"), "twse_fetched_at": at,
            "tpex": load("tpex_sample.json"), "tpex_fetched_at": at}


UNIVERSE = [{"code": "2330", "market": "上市"}, {"code": "2317", "market": "上市"},
            {"code": "2891", "market": "上市"}, {"code": "6488", "market": "上櫃"},
            {"code": "8299", "market": "上櫃"}]


# ---------- 基本解析 ----------

def test_roc_to_date():
    assert do.roc_to_date("1151008") == date(2026, 10, 8)


@pytest.mark.parametrize("v,expected", [
    ("1,480.00", 1480.0), ("248.50", 248.5), ("--", None), (" ---", None), ("", None), (None, None),
])
def test_to_number(v, expected):
    assert do.to_number(v) == expected


def test_parse_records_both_markets():
    r = _raw()
    twse = do.parse_records(r["twse"], "twse")
    tpex = do.parse_records(r["tpex"], "tpex")
    assert twse["2330"] == {"date": D, "close": 1480.0, "trade_volume": 25000000, "trade_value": 37012500000,
                            "open": 1475.0, "high": 1490.0, "low": 1470.0}
    assert tpex["6488"]["close"] == 1130.0 and tpex["6488"]["trade_volume"] == 4000000
    assert tpex["8299"]["close"] is None          # " ---" = 無成交


# ---------- 組出 150 檔的列 ----------

def _rows(prev_close=None):
    r = _raw()
    return do.build_rows(D, UNIVERSE, do.parse_records(r["twse"], "twse"),
                         do.parse_records(r["tpex"], "tpex"), prev_close)


def test_vwap_is_value_over_volume():
    rows, missing, _ = _rows({"2891": 42.5, "8299": 2060.0})
    by = {x["code"]: x for x in rows}
    assert by["2330"]["vwap"] == pytest.approx(37012500000 / 25000000)
    assert by["6488"]["vwap"] == pytest.approx(1132.26)
    assert missing == []


def test_no_trade_carries_prev_close():
    rows, missing, notes = _rows({"2891": 42.5, "8299": 2060.0})
    by = {x["code"]: x for x in rows}
    assert by["2891"] == {"code": "2891", "market": "上市", "close": 42.5,
                          "trade_volume": 0, "trade_value": 0, "vwap": None,
                          "open": None, "high": None, "low": None}
    assert by["8299"]["close"] == 2060.0 and by["8299"]["vwap"] is None
    assert any("2891" in n and "無成交" in n for n in notes)


def test_no_trade_without_prev_close_is_missing():
    _, missing, _ = _rows({})
    assert missing == ["2891", "8299"]


def test_code_not_in_api_is_missing():
    r = _raw()
    universe = UNIVERSE + [{"code": "5274", "market": "上櫃"}]
    _, missing, _ = do.build_rows(D, universe, do.parse_records(r["twse"], "twse"),
                                  do.parse_records(r["tpex"], "tpex"), {"2891": 42.5, "8299": 2060.0})
    assert missing == ["5274"]


def test_stale_data_raises():
    """API 給的是 10/8，但我們要 10/12 → 不能存成 10/12。"""
    r = _raw()
    with pytest.raises(do.StaleDataError, match="2026-10-08"):
        do.build_rows(date(2026, 10, 12), UNIVERSE, do.parse_records(r["twse"], "twse"),
                      do.parse_records(r["tpex"], "tpex"))


# ---------- collect()：寫檔與介面格式 ----------

@pytest.fixture
def workdir(tmp_path, monkeypatch):
    uni = tmp_path / "universe.csv"
    with open(uni, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["code", "name", "market", "list_order"])
        w.writeheader()
        for i, u in enumerate(UNIVERSE, 1):
            w.writerow({"code": u["code"], "name": "", "market": u["market"], "list_order": i})
    monkeypatch.setattr(config, "UNIVERSE_PATH", str(uni))
    monkeypatch.setattr(config, "OFFICIAL_DIR", str(tmp_path / "official"))
    monkeypatch.setattr(config, "COLLECT_LOG_PATH", str(tmp_path / "logs" / "collect_history.csv"))
    # 前一交易日（10/7）的檔案，提供無成交股票的收盤價
    prev = tmp_path / "official"
    prev.mkdir()
    (prev / "2026-10-07.csv").write_text(
        "code,market,close,trade_volume,trade_value,vwap\n2891,上市,42.5,1,1,42.5\n8299,上櫃,2060.0,1,1,2060.0\n",
        encoding="utf-8")
    return tmp_path


def test_collect_writes_files_matching_contract(workdir):
    res = cd.collect(D, raw=_raw())
    assert set(res) >= {"ok", "missing", "files"}           # P-A2 回傳格式
    assert res["ok"] is True and res["missing"] == []

    csv_path = workdir / "official" / "2026-10-08.csv"
    header = csv_path.read_text(encoding="utf-8").splitlines()[0]
    sample_header = (FIX / "contracts" / "official_sample.csv").read_text(encoding="utf-8-sig").splitlines()[0]
    assert header.startswith(sample_header)                   # contracts 範例檔的欄位在前、順序相同
    assert header.endswith(",open,high,low")                  # P-A13 往右加欄

    with open(csv_path, encoding="utf-8") as f:
        rows = {r["code"]: r for r in csv.DictReader(f)}
    assert rows["2891"]["vwap"] == "" and rows["2891"]["trade_volume"] == "0"

    src = json.loads((workdir / "official" / "2026-10-08.sources.json").read_text(encoding="utf-8"))
    assert [s["authority"] for s in src] == ["twse", "tpex"]
    assert all("source_id" not in s for s in src)             # source_id 由 A 編號
    sample_keys = set(json.loads((FIX / "contracts" / "official_sample.sources.json").read_text(encoding="utf-8"))[0])
    assert set(src[0]) == sample_keys
    assert src[0]["content_as_of"].endswith("+08:00")

    assert (workdir / "official" / "raw" / "2026-10-08_twse.json").exists()
    assert (workdir / "logs" / "collect_history.csv").exists()


def test_collect_stale_raises_and_writes_nothing(workdir):
    with pytest.raises(do.StaleDataError):
        cd.collect(date(2026, 10, 12), raw=_raw())
    assert not (workdir / "official" / "2026-10-12.csv").exists()


# ---------- 預設收集日期 ----------

@pytest.mark.parametrize("now,expected", [
    (datetime(2026, 10, 9, 21, 0), date(2026, 10, 8)),     # 今天休市 → 前一交易日
    (datetime(2026, 10, 27, 19, 10), date(2026, 10, 27)),  # 交易日晚上 → 當天
    (datetime(2026, 10, 27, 10, 0), date(2026, 10, 23)),   # 交易日上午（還沒收盤）→ 前一交易日
    (datetime(2026, 10, 31, 19, 10), date(2026, 10, 30)),  # 週六 → 週五
])
def test_default_date(now, expected):
    assert cd.default_date(now.replace(tzinfo=do.TZ)) == expected


def test_single_stale_record_treated_as_no_trade():
    """個別股票的 API 日期是前一天（例如暫停交易）→ 該檔視為無成交，其他照常收集。"""
    r = _raw()
    r["twse"][2]["Date"] = "1151007"                      # 2317 留著 10/7 的資料
    rows, missing, notes = do.build_rows(D, UNIVERSE, do.parse_records(r["twse"], "twse"),
                                         do.parse_records(r["tpex"], "tpex"),
                                         {"2891": 42.5, "8299": 2060.0, "2317": 247.0})
    by = {x["code"]: x for x in rows}
    assert by["2317"]["close"] == 248.5 and by["2317"]["vwap"] is None and by["2317"]["trade_volume"] == 0
    assert by["2330"]["vwap"] is not None and missing == []
    assert any("2317" in n and "2026-10-07" in n for n in notes)


def test_one_market_stale_collects_the_other(workdir):
    """上市 API 還停在前一天、上櫃已更新 → 先收上櫃，上市列為 missing；之後上市更新再跑一次會合併補齊。"""
    r = _raw()
    for x in r["twse"]:
        x["Date"] = "1151007"
    res = cd.collect(D, raw=r)
    assert res["ok"] is False and set(res["missing"]) == {"2330", "2317", "2891"}
    assert any("上市" in n and "尚未更新" in n for n in res["notes"])
    assert (workdir / "official" / "raw" / "2026-10-07_twse.json").exists()     # 舊資料依實際日期存檔

    res2 = cd.collect(D, raw=_raw())                                              # 上市更新後重跑
    assert res2["ok"] is True
    with open(workdir / "official" / "2026-10-08.csv", encoding="utf-8") as f:
        assert len(list(csv.DictReader(f))) == 5


def test_partial_file_kept_when_other_market_later(workdir):
    """先收到上市、上櫃還沒更新；之後只有上櫃更新（上市換成下一天）時，已收的上市列要保留。"""
    r = _raw()
    for x in r["tpex"]:
        x["Date"] = "1151007"
    cd.collect(D, raw=r)
    r2 = _raw()
    for x in r2["twse"]:
        x["Date"] = "1151009"
    res = cd.collect(D, raw=r2)
    assert res["ok"] is True
    src = json.loads((workdir / "official" / "2026-10-08.sources.json").read_text(encoding="utf-8"))
    assert [s["authority"] for s in src] == ["twse", "tpex"]


def test_ohlc_columns():
    """P-A13：官方價量往右新增 open、high、low（有成交才填）。"""
    rows, _, _ = _rows({"2891": 42.5, "8299": 2060.0})
    by = {x["code"]: x for x in rows}
    assert (by["2330"]["open"], by["2330"]["high"], by["2330"]["low"]) == (1475.0, 1490.0, 1470.0)
    assert (by["6488"]["open"], by["6488"]["high"], by["6488"]["low"]) == (1120.0, 1135.0, 1118.0)
    assert by["2891"]["high"] is None



# ---------- TWSE MI_INDEX（可指定日期、可回補）----------

MI_FIELDS = ["證券代號", "證券名稱", "成交股數", "成交筆數", "成交金額", "開盤價", "最高價", "最低價", "收盤價",
             "漲跌(+/-)", "漲跌價差", "最後揭示買價", "最後揭示買量", "最後揭示賣價", "最後揭示賣量", "本益比"]


def _mi_index():
    return {"tables": [
        {"title": "價格指數", "fields": ["指數", "收盤指數", "漲跌(+/-)", "漲跌點數", "漲跌百分比(%)", "特殊處理註記"],
         "data": [["發行量加權股價指數", "23,412.50", "-", "146.20", "-0.62", ""]]},
        {"title": "每日收盤行情", "fields": MI_FIELDS, "data": [
            ["2330", "台積電", "25,000,000", "1", "37,012,500,000", "1,475.00", "1,490.00", "1,470.00", "1,480.00", "+", "5", "", "", "", "", ""],
            ["2891", "中信金", "0", "0", "0", "--", "--", "--", "--", " ", "0", "", "", "", "", ""]]}]}


def test_parse_mi_index_matches_stock_day_all_shape():
    recs = do.parse_mi_index(_mi_index(), D)
    twse = do.parse_records(recs, "twse")
    assert twse["2330"] == {"date": D, "close": 1480.0, "trade_volume": 25000000, "trade_value": 37012500000,
                            "open": 1475.0, "high": 1490.0, "low": 1470.0}
    assert twse["2891"]["close"] is None


def test_parse_mi_index_no_data_raises():
    with pytest.raises(do.StaleDataError):
        do.parse_mi_index({"stat": "很抱歉，沒有符合條件的資料!"}, D)


def test_incomplete_dates(workdir):
    """10/7 檔案只有 2 檔（不完整）、10/8 不存在 → 都要回補。"""
    days = cd.incomplete_dates(D, 2)
    assert days == [date(2026, 10, 7), D]
