"""B8 通知與備份的測試（不需網路）。"""
import csv
import json
import os
import time
from datetime import date

import config
import backup
import ledger
import notify


def test_run_message_levels():
    r = {"trade_date": "2026-10-20", "prev_date": "2026-10-19", "kind": "fallback", "n_orders": "25",
         "n_errors": "0", "collect": "OK", "settle": "SELF", "state_source": "self", "features": "OK",
         "prices": "official", "file": "output/D-Plan_TEAM_000_2026-10-20.json", "code_version": "git:abc1234",
         "notes": ""}
    assert "保底" in notify.run_message("evening", 2, r)
    assert "沒有產出" in notify.run_message("morning", 1, r) and "08:55" in notify.run_message("morning", 1, r)
    assert "2026-10-20" in notify.run_message("evening", 0, r)
    m3 = notify.run_message("morning", 3, r)                 # A-N34：時段不對、這次不執行
    assert "⏭ 略過（時段不對）" in m3 and m3.endswith("今天的 D-Plan 由晚上版產出，不需處理")


def test_send_writes_log_without_webhook(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "NOTIFY_LOG_PATH", str(tmp_path / "notify.log"))
    monkeypatch.setattr(notify, "_webhook", lambda: None)
    assert notify.send("測試訊息") is True
    assert "測試訊息" in (tmp_path / "notify.log").read_text(encoding="utf-8")


def test_send_prefix_marks_machine(tmp_path, monkeypatch):
    """NOTIFY_PREFIX：兩台電腦送到同一個頻道時，備援電腦的通知開頭加標示。"""
    monkeypatch.setattr(config, "NOTIFY_LOG_PATH", str(tmp_path / "notify.log"))
    monkeypatch.setattr(notify, "_webhook", lambda: None)
    monkeypatch.setenv("NOTIFY_PREFIX", "[B備援]")
    notify.send("晚上完成")
    assert "[B備援] 晚上完成" in (tmp_path / "notify.log").read_text(encoding="utf-8")


def test_backup_copies_new_and_changed_only(tmp_path):
    root, dest = tmp_path / "repo", tmp_path / "bk"
    (root / "data" / "official").mkdir(parents=True)
    (root / "logs").mkdir()
    f = root / "data" / "official" / "2026-10-16.csv"
    f.write_text("a", encoding="utf-8")
    (root / "logs" / "x.log").write_text("b", encoding="utf-8")
    assert backup.backup(dest, root)["copied"] == 2
    assert backup.backup(dest, root)["copied"] == 0                  # 沒變不重複複製
    time.sleep(0.01)
    f.write_text("aa", encoding="utf-8")
    os.utime(f, (time.time() + 5, time.time() + 5))
    assert backup.backup(dest, root)["copied"] == 1
    assert (dest / "data" / "official" / "2026-10-16.csv").read_text(encoding="utf-8") == "aa"


def test_ledger_reads_submissions(tmp_path, monkeypatch):
    """A-N16(2)：帳務讀 ⑤ 中 d 日最後一份非 rejected 的 D-Plan。"""
    out, logs = tmp_path / "output", tmp_path / "logs"
    out.mkdir(); logs.mkdir()
    monkeypatch.setattr(config, "OUTPUT_DIR", str(out))
    monkeypatch.setattr(config, "SUBMISSIONS_PATH", str(logs / "submissions.csv"))
    a, b = out / "D-Plan_TEAM_000_2026-10-20.json", out / "other_2026-10-20.json"
    a.write_text(json.dumps({"orders": [{"ticker": "2330", "side": "BUY", "shares": 1000}]}), encoding="utf-8")
    b.write_text(json.dumps({"orders": [{"ticker": "2317", "side": "BUY", "shares": 1000}]}), encoding="utf-8")
    with open(logs / "submissions.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["trade_date", "file", "sha256", "kind", "generated_at", "submitted_at", "status"])
        w.writerow(["2026-10-20", str(a), "", "fallback", "", "", "generated"])
        w.writerow(["2026-10-20", str(b), "", "llm", "", "", "rejected"])
    assert ledger.load_submitted_orders(date(2026, 10, 20))[0]["ticker"] == "2330"


def test_backup_mtime_tolerance(tmp_path):
    """Q-1030-03：雲端硬碟時間只到秒，目的地比來源早不到 2 秒也算沒變。"""
    root, dest = tmp_path / "src", tmp_path / "dst"
    (root / "output").mkdir(parents=True)
    f = root / "output" / "a.json"
    f.write_text("x", encoding="utf-8")
    assert backup.backup(dest, root)["copied"] == 1
    t = dest / "output" / "a.json"
    os.utime(t, (f.stat().st_mtime - 1.5, f.stat().st_mtime - 1.5))
    assert backup.backup(dest, root)["copied"] == 0
