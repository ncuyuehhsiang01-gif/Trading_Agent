"""B1：颱風等臨時休市的緊急補登（A-N39）。"""
import shutil
from datetime import date
from pathlib import Path

import config
import trade_calendar as tc

ROOT = Path(tc.__file__).resolve().parent


def _clear():
    tc._load_holidays.cache_clear()
    tc._load_extra.cache_clear()


def test_add_holiday_extra_file(tmp_path, monkeypatch):
    """補登寫 state/holidays_extra.csv（不改 git 追蹤的檔），交易日曆立即生效；重複補登不重複寫。"""
    monkeypatch.setattr(config, "HOLIDAYS_PATH", tc.DEFAULT_HOLIDAYS_PATH)
    monkeypatch.setattr(config, "HOLIDAYS_EXTRA_PATH", str(tmp_path / "holidays_extra.csv"))
    _clear()
    d = date(2026, 11, 5)                                 # 週四
    assert tc.is_trade_date(d)
    tc.main(["--add-holiday", "2026-11-05", "--name", "颱風停止上班"])
    tc.add_holiday(d, "颱風停止上班")
    assert not tc.is_trade_date(d)
    assert tc.prev_trade_date(date(2026, 11, 6)) == date(2026, 11, 4)
    lines = (tmp_path / "holidays_extra.csv").read_text(encoding="utf-8").splitlines()
    assert lines == ["date,name,note", "2026-11-05,颱風停止上班,臨時休市"]
    _clear()


def test_extra_ignored_with_fixture_calendar(tmp_path, monkeypatch):
    """測試用的日曆（HOLIDAYS_PATH 不是預設值）不讀補登檔；--permanent 寫進日曆 CSV 本身。"""
    cal = tmp_path / "cal.csv"
    shutil.copy(ROOT / tc.DEFAULT_HOLIDAYS_PATH, cal)
    extra = tmp_path / "holidays_extra.csv"
    extra.write_text("date,name,note\n2026-11-05,x,\n", encoding="utf-8")
    monkeypatch.setattr(config, "HOLIDAYS_PATH", str(cal))
    monkeypatch.setattr(config, "HOLIDAYS_EXTRA_PATH", str(extra))
    _clear()
    assert tc.is_trade_date(date(2026, 11, 5))
    tc.add_holiday(date(2026, 11, 6), "颱風停止上班", permanent=True)
    assert not tc.is_trade_date(date(2026, 11, 6)) and "2026-11-06" in cal.read_text(encoding="utf-8")
    _clear()
