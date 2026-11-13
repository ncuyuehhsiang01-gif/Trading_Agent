"""B8' 串接排程（scripts/daily.py）：用假的腳本測試順序、超時、失敗後照樣跑 run_all。"""
import importlib.util
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]


def _load(root):
    spec = importlib.util.spec_from_file_location("daily_mod", SRC / "scripts" / "daily.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.ROOT = root
    m.NET_WAIT_SEC = 0                                              # 測試不等網路（等網路另有測試）
    return m


def _fake(root, name, body):
    (root / name).write_text("import sys, time, pathlib\n"
                             "pathlib.Path('order.txt').open('a').write(sys.argv[0] + ' ' + ' '.join(sys.argv[1:]) + '\\n')\n"
                             + body, encoding="utf-8")


def test_evening_chain(tmp_path):
    for n in ("collect_daily.py", "market.py", "corp_actions.py", "news_collect.py", "backup.py", "notify.py"):
        _fake(tmp_path, n, "")
    _fake(tmp_path, "chips.py", "time.sleep(5)\n")                 # 超時
    _fake(tmp_path, "news_scoring.py", "sys.exit(1)\n")            # 失敗
    _fake(tmp_path, "run_all.py", "sys.exit(2)\n")
    m = _load(tmp_path)
    m.COLLECT = {"evening": [(["collect_daily.py"], 5), (["chips.py"], 1), (["market.py"], 5),
                             (["corp_actions.py"], 5), (["news_collect.py"], 5), (["news_scoring.py"], None)]}
    m.MIN_STEP_SEC = 0
    rc = m.main(["evening"], python=sys.executable, budget=60)
    assert rc == 2                                                  # = run_all 的結束代碼
    order = [ln.split()[0] for ln in (tmp_path / "order.txt").read_text().splitlines()]
    assert order == ["collect_daily.py", "chips.py", "market.py", "corp_actions.py", "news_collect.py",
                     "news_scoring.py", "run_all.py", "backup.py", "notify.py", "notify.py"]
    lines = (tmp_path / "order.txt").read_text().splitlines()
    assert "--max-sec" in lines[5] and "evening" in lines[6]
    assert "chips.py 超時" in lines[8] and "news_scoring.py 失敗" in lines[8]   # 收集問題另發通知
    assert lines[9].endswith("run --phase evening --code 2")
    log = (tmp_path / "logs" / "daily.log").read_text(encoding="utf-8")
    assert "daily evening 結束：run_all 結束代碼 2" in log


def test_budget_exhausted_still_runs_run_all(tmp_path):
    for n in ("collect_daily.py", "news_collect.py", "backup.py", "notify.py", "run_all.py"):
        _fake(tmp_path, n, "")
    _fake(tmp_path, "chips.py", "time.sleep(5)\n")
    m = _load(tmp_path)
    m.COLLECT = {"morning": [(["collect_daily.py"], 5), (["chips.py"], 30), (["news_collect.py"], 5)]}
    m.MIN_STEP_SEC = 1
    rc = m.main(["morning"], python=sys.executable, budget=2)     # chips 用完全部時間 → news_collect 略過
    assert rc == 0
    order = [ln.split()[0] for ln in (tmp_path / "order.txt").read_text().splitlines()]
    assert "news_collect.py" not in order
    assert order[order.index("run_all.py"):] == ["run_all.py", "backup.py", "notify.py", "notify.py"]


def test_news_scoring_off(tmp_path, monkeypatch):
    """NEWS_SCORING=off：晚上排程略過新聞評分，其他步驟照跑。"""
    for n in ("collect_daily.py", "chips.py", "market.py", "corp_actions.py", "news_collect.py", "news_scoring.py",
              "run_all.py", "backup.py", "notify.py"):
        _fake(tmp_path, n, "")
    (tmp_path / ".env").write_text("NEWS_SCORING=off\n", encoding="utf-8")
    monkeypatch.delenv("NEWS_SCORING", raising=False)
    m = _load(tmp_path)
    m.MIN_STEP_SEC = 0
    assert m.main(["evening"], python=sys.executable, budget=60) == 0
    order = [ln.split()[0] for ln in (tmp_path / "order.txt").read_text().splitlines()]
    assert "news_scoring.py" not in order and order[-3:] == ["run_all.py", "backup.py", "notify.py"]
    assert "NEWS_SCORING=off" in (tmp_path / "logs" / "daily.log").read_text(encoding="utf-8")
    monkeypatch.setenv("NEWS_SCORING", "on")                        # 環境變數優先
    assert m.news_scoring_enabled()


def test_wait_for_network_then_collect(tmp_path, monkeypatch):
    """11/2：排程喚醒時網路還沒連上 → 先等，連上才開始收集；等不到照常繼續並列入收集問題。"""
    import netwait
    for n in ("collect_daily.py", "chips.py", "market.py", "news_collect.py", "run_all.py", "backup.py", "notify.py"):
        _fake(tmp_path, n, "")
    m = _load(tmp_path)
    m.MIN_STEP_SEC = 0
    m.COLLECT = {"morning": [(["collect_daily.py"], 5)]}
    m.NET_WAIT_SEC, m.NET_WAIT_INTERVAL = 30, 15
    tries = iter([False, False, True])
    monkeypatch.setattr(netwait, "online", lambda hosts=None: next(tries))
    monkeypatch.setattr(netwait.time, "sleep", lambda s: None)
    assert m.main(["morning"], python=sys.executable, budget=60) == 0
    log = (tmp_path / "logs" / "daily.log").read_text(encoding="utf-8")
    assert "網路還沒連上" in log and "網路已連上（等了 30 秒）" in log
    monkeypatch.setattr(netwait, "online", lambda hosts=None: False)
    (tmp_path / "order.txt").unlink()
    m.main(["morning"], python=sys.executable, budget=60)
    lines = (tmp_path / "order.txt").read_text().splitlines()
    assert lines[0].startswith("collect_daily.py")                  # 等不到也照常收集
    assert any("等網路 30 秒仍連不上" in ln for ln in lines)          # 列入收集問題通知


def _history(root, rows):
    (root / "logs").mkdir(exist_ok=True)
    head = "run_at,phase,trade_date,code_version,kind,n_orders,n_errors,file,exit_code\n"
    (root / "logs" / "run_history.csv").write_text(head + "".join(r + "\n" for r in rows), encoding="utf-8")


def test_morning_rescue_skips_when_evening_ok(tmp_path, monkeypatch):
    """v3.2.6 清晨補救模式：T 日晚上版已通過檢查 → 不收集、不跑 run_all，只發「略過」通知。"""
    from datetime import date
    import trade_calendar
    for n in ("collect_daily.py", "run_all.py", "backup.py", "notify.py"):
        _fake(tmp_path, n, "")
    (tmp_path / "output").mkdir()
    (tmp_path / "output" / "D-Plan_TEAM_1_2026-11-04.json").write_text("{}", encoding="utf-8")
    _history(tmp_path, ["2026-11-03T22:05:00+08:00,evening,2026-11-04,git:abc,llm,10,0,output/D-Plan_TEAM_1_2026-11-04.json,0"])
    monkeypatch.setattr(trade_calendar, "next_trade_date", lambda now: date(2026, 11, 4))
    monkeypatch.delenv("MORNING_MODE", raising=False)
    m = _load(tmp_path)
    assert m.main(["morning"], python=sys.executable, budget=60) == 0
    lines = (tmp_path / "order.txt").read_text().splitlines()
    assert [ln.split()[0] for ln in lines] == ["notify.py"] and "清晨略過" in lines[0]


def test_morning_rescue_full_run_when_evening_missing_or_bad(tmp_path, monkeypatch):
    """晚上版沒有、保底版（結束代碼 2）、有錯誤或檔案不見 → 完整重跑，通知寫「08:55 前上傳」；MORNING_MODE=full 每天重算。"""
    from datetime import date
    import trade_calendar
    for n in ("collect_daily.py", "run_all.py", "backup.py", "notify.py"):
        _fake(tmp_path, n, "")
    monkeypatch.setattr(trade_calendar, "next_trade_date", lambda now: date(2026, 11, 4))
    monkeypatch.delenv("MORNING_MODE", raising=False)
    m = _load(tmp_path)
    m.COLLECT = {"morning": [(["collect_daily.py"], 5)]}
    m.MIN_STEP_SEC = 0
    for row in (None, "x,evening,2026-11-04,git:abc,fallback,10,0,output/a.json,2",
                "x,evening,2026-11-04,git:abc,llm,10,0,output/missing.json,0"):
        _history(tmp_path, [row] if row else [])
        (tmp_path / "order.txt").unlink(missing_ok=True)
        m.main(["morning"], python=sys.executable, budget=60)
        lines = (tmp_path / "order.txt").read_text().splitlines()
        assert lines[0].startswith("collect_daily.py") and any("08:55" in ln for ln in lines)
    (tmp_path / "output").mkdir()
    (tmp_path / "output" / "ok.json").write_text("{}", encoding="utf-8")
    _history(tmp_path, ["x,evening,2026-11-04,git:abc,llm,10,0,output/ok.json,0"])
    monkeypatch.setenv("MORNING_MODE", "full")
    (tmp_path / "order.txt").unlink()
    m.main(["morning"], python=sys.executable, budget=60)
    assert (tmp_path / "order.txt").read_text().startswith("collect_daily.py")


def test_backup_failure_sends_warning(tmp_path):
    """Q-1030-01：備份失敗（結束代碼 1）時另發警告；沒設定備份位置（2）不警告。"""
    for n in ("collect_daily.py", "run_all.py", "notify.py"):
        _fake(tmp_path, n, "")
    m = _load(tmp_path)
    m.COLLECT = {"evening": [(["collect_daily.py"], 5)]}
    m.MIN_STEP_SEC = 0
    for code, warn in ((1, True), (2, False), (0, False)):
        _fake(tmp_path, "backup.py", f"sys.exit({code})\n")
        (tmp_path / "order.txt").unlink(missing_ok=True)
        m.main(["evening"], python=sys.executable, budget=60)
        lines = (tmp_path / "order.txt").read_text().splitlines()
        assert any("雲端備份失敗" in ln for ln in lines) is warn
