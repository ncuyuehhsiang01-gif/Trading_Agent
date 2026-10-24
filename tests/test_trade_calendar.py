"""B1 交易日曆的測試。

日期依據：TWSE 休市日 OpenAPI（2026 年），重點是
  10/9（國慶日補假）、10/26（光復節補假）、12/25（行憲紀念日）休市。
執行：python -m pytest tests/test_trade_calendar.py -v
"""
from datetime import date, datetime, timezone

import pytest

from trade_calendar import (
    is_trade_date,
    next_trade_date,
    parse_twse_holidays,
    prev_trade_date,
    submission_window,
    trade_dates_between,
)

D = date
T = datetime  # 沒有時區 = 台北時間


# ---------- is_trade_date ----------

@pytest.mark.parametrize("d,expected", [
    (D(2026, 10, 8), True),     # 週四
    (D(2026, 10, 9), False),    # 國慶日補假
    (D(2026, 10, 10), False),   # 週六
    (D(2026, 10, 26), False),   # 光復節補假（週一）
    (D(2026, 10, 27), True),    # 週二
    (D(2026, 12, 25), False),   # 行憲紀念日
])
def test_is_trade_date(d, expected):
    assert is_trade_date(d) is expected


# ---------- next_trade_date ----------

@pytest.mark.parametrize("now,expected", [
    # 開賽前後：10/26 休市，第一個交易日是 10/27
    (T(2026, 10, 23, 19, 30), D(2026, 10, 27)),   # 週五晚上
    (T(2026, 10, 25, 20, 0), D(2026, 10, 27)),    # 週日晚上（contracts.md 原例寫 10/26，需更正）
    (T(2026, 10, 26, 5, 0), D(2026, 10, 27)),     # 休市日清晨
    # 一般交易日：08:55 前是今天、08:55 起是下一個交易日
    (T(2026, 10, 27, 5, 0), D(2026, 10, 27)),
    (T(2026, 10, 27, 8, 54), D(2026, 10, 27)),
    (T(2026, 10, 27, 8, 55), D(2026, 10, 28)),
    (T(2026, 10, 27, 19, 30), D(2026, 10, 28)),
    # 週末：週五晚上 → 下週一
    (T(2026, 10, 30, 19, 30), D(2026, 11, 2)),
    # 其他假日
    (T(2026, 10, 8, 20, 0), D(2026, 10, 12)),     # 10/9 補假
    (T(2026, 12, 24, 20, 0), D(2026, 12, 28)),    # 12/25 行憲紀念日
])
def test_next_trade_date(now, expected):
    assert next_trade_date(now) == expected


def test_next_trade_date_converts_timezone():
    # UTC 10/26 21:00 = 台北 10/27 05:00 → T = 10/27
    now = datetime(2026, 10, 26, 21, 0, tzinfo=timezone.utc)
    assert next_trade_date(now) == D(2026, 10, 27)


# ---------- prev_trade_date ----------

@pytest.mark.parametrize("d,expected", [
    (D(2026, 10, 27), D(2026, 10, 22)),   # 跳過 10/23 颱風休市、週末與 10/26
    (D(2026, 10, 28), D(2026, 10, 27)),
    (D(2026, 11, 2), D(2026, 10, 30)),    # 週一 → 上週五
    (D(2026, 10, 12), D(2026, 10, 8)),    # 跳過 10/9 補假
    (D(2026, 10, 26), D(2026, 10, 22)),   # 輸入本身是休市日也可以
])
def test_prev_trade_date(d, expected):
    assert prev_trade_date(d) == expected


# ---------- 比賽期間 ----------

def test_competition_has_24_trade_dates():
    """官方：初賽 10/26–11/27 共 24 個交易日。這也證實 10/26 休市。"""
    days = trade_dates_between(D(2026, 10, 26), D(2026, 11, 27))
    assert len(days) == 24
    assert days[0] == D(2026, 10, 27)
    assert days[-1] == D(2026, 11, 27)


def test_submission_window():
    open_at, close_at = submission_window(D(2026, 10, 27))
    assert (open_at.date(), open_at.hour, open_at.minute) == (D(2026, 10, 26), 19, 30)
    assert (close_at.date(), close_at.hour, close_at.minute) == (D(2026, 10, 27), 8, 55)
    assert open_at.utcoffset().total_seconds() == 8 * 3600


def test_uncovered_year_raises():
    with pytest.raises(ValueError, match="2027"):
        is_trade_date(D(2027, 1, 4))


# ---------- 解析 TWSE 休市日 API ----------

def test_parse_twse_holidays():
    records = [
        {"Name": "國曆新年開始交易日", "Date": "1150102", "Weekday": "五", "Description": "國曆新年開始交易。"},
        {"Name": "臺灣光復暨金門古寧頭大捷紀念日", "Date": "1151026", "Weekday": "一", "Description": "補假<br>"},
        {"Name": "中華民國開國紀念日", "Date": "1150101", "Weekday": "四", "Description": "依規定放假1日。"},
    ]
    rows = parse_twse_holidays(records)
    assert [r["date"] for r in rows] == ["2026-01-01", "2026-10-26"]   # 排除開始交易日、依日期排序
    assert rows[1]["note"] == "補假"


def test_typhoon_closure_2026_10_23():
    """10/23 颱風（薔琵）臨時休市：不是交易日；10/22 的下一個交易日是 10/27。"""
    from trade_calendar import is_trade_date
    assert is_trade_date(D(2026, 10, 23)) is False
    assert is_trade_date(D(2026, 10, 22)) is True
