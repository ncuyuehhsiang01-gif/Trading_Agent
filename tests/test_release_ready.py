"""上線前檢查：README 第 11 節「上線前必須替換的暫時設定」。

平常開發時全部略過；打 v3.2 標籤前（10/25 18:00）執行：
    $env:RELEASE_CHECK = "1"; pytest tests/test_release_ready.py -v; Remove-Item Env:RELEASE_CHECK
全部通過才能上線。
"""
import os
import re
from datetime import date, datetime
from pathlib import Path

import pytest

import config

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(os.environ.get("RELEASE_CHECK") != "1",
                                reason="上線前檢查；設定 RELEASE_CHECK=1 才執行")


def test_team_id_is_real():
    assert config.TEAM_ID != "TEAM_000", "config.TEAM_ID 還是暫填的 TEAM_000，請填主辦方配發的代號"
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,32}", config.TEAM_ID)


def test_no_stub_left():
    stubs = [p.name for p in ROOT.glob("*.py")
             if "raise NotImplementedError" in p.read_text(encoding="utf-8")]
    assert stubs == [], f"還有沒實作的空殼：{stubs}"


def test_legacy_removed():
    assert not hasattr(config, "CAP"), "config 的舊版相容常數 MIN_N, MAX_N, CAP 還沒刪除"
    left = [n for n in ("step1_fetch.py", "step2_agent.py", "step3_validate.py") if (ROOT / n).exists()]
    assert left == [], f"MVP 舊流程檔案還在：{left}"


def test_active_share_wired():
    src = (ROOT / "derive_orders.py").read_text(encoding="utf-8")
    assert "B6 完成後" not in src, "check_numbers 還沒接上 Active Share（B6）"


def test_no_todo_in_code():
    todos = [f"{p.name}:{i}" for p in ROOT.glob("*.py")
             for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if "TODO" in line]
    assert todos == [], f"程式中還有 TODO：{todos}"


def test_calendar_covers_competition():
    import trade_calendar as tc
    days = tc.trade_dates_between(date(2026, 10, 26), date(2026, 11, 27))
    assert len(days) == 24, f"初賽期間應有 24 個交易日，日曆算出 {len(days)} 個"
    assert tc.next_trade_date(datetime(2026, 11, 26, 20, 0, tzinfo=tc.TZ)) == date(2026, 11, 27)
