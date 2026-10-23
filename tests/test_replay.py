"""B16 重播腳本（scripts/replay.py）：用假的 run_all.py 測試副本隔離與輸出。"""
import csv
import importlib.util
import json
import shutil
from datetime import date
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1]
FAKE_RUN_ALL = r'''
import csv, json, sys
from pathlib import Path
now = sys.argv[sys.argv.index("--now") + 1]
d = now[:10]
Path("output").mkdir(exist_ok=True)
Path("logs").mkdir(exist_ok=True)
f = "output/D-Plan_TEAM_X_2026-10-21.json"
Path(f).write_text(json.dumps({"orders": [{"ticker": "A1", "side": "BUY", "shares": 100, "decision_ref": "D1"}]}), encoding="utf-8")
# 記錄副本裡看得到哪些 state 檔（測試檢查 D 之後的被刪掉）
Path("logs/seen_state.json").write_text(json.dumps(sorted(p.name for p in Path("state").glob("*"))), encoding="utf-8")
with open("logs/run_history.csv", "w", encoding="utf-8", newline="") as fh:
    w = csv.DictWriter(fh, fieldnames=["trade_date", "kind", "n_errors", "file", "notes"])
    w.writeheader()
    w.writerow({"trade_date": "2026-10-21", "kind": "scoring", "n_errors": 0, "file": f, "notes": "ok"})
sys.exit(0)
'''


@pytest.fixture
def fake_root(tmp_path, monkeypatch):
    root = tmp_path / "dev"
    for name in ("derive_orders.py", "active_share.py", "config.py", "trade_calendar.py", "trade_holidays.csv",
                 "collect_daily.py", "data_official.py", "etf_list.csv"):
        shutil.copy2(SRC / name, root / name) if root.exists() else (root.mkdir(), shutil.copy2(SRC / name, root / name))
    (root / "run_all.py").write_text(FAKE_RUN_ALL, encoding="utf-8")
    (root / "industry_map.csv").write_text("code,name,market,parent_industry,sub_industry\nA1,a,上市,x,PCB\n", encoding="utf-8")
    d = date(2026, 10, 20)
    for sub, name, body in (("data/official", f"{d}.csv", "code,market,close\nA1,上市,100\n"),
                            ("data/features", f"{d}.csv", "code\n"), ("data/chips", f"{d}.csv", "code\n"),
                            ("data/market", f"{d}.json", "{}"),
                            ("state", f"portfolio_{d}.json", json.dumps({"nav": 1_000_000, "cash": 1_000_000, "holdings": {}})),
                            ("state", "portfolio_2026-10-21.json", "{}"), (".git", "HEAD", "x")):
        (root / sub).mkdir(parents=True, exist_ok=True)
        (root / sub / name).write_text(body, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("replay_mod", SRC / "scripts" / "replay.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "ROOT", root)
    return mod, root, d


def test_replay_one_isolated_copy(fake_root):
    mod, root, d = fake_root
    row = mod.replay_one(d, keep=True)
    assert row["exit_code"] == 0 and row["kind"] == "scoring" and row["trade_date"] == "2026-10-21"
    assert row["n_holdings"] == 1 and row["cash_pct"] == 0.99 and row["max_stock_code"] == "A1"
    assert row["max_industry_name"] == "PCB"
    repo = Path(row["notes"].split("副本保留在 ")[1].split("；")[0])
    seen = json.loads((repo / "logs" / "seen_state.json").read_text(encoding="utf-8"))
    assert seen == [f"portfolio_{d}.json"]                       # D 之後的帳務在副本裡被刪掉
    assert not (repo / ".git").exists()
    assert not (root / "output").exists()                        # 開發資料夾沒有被寫入
    assert (root / "state" / "portfolio_2026-10-21.json").exists()
    shutil.rmtree(repo.parent)


def test_main_writes_csv(fake_root):
    mod, root, d = fake_root
    assert mod.main([d.isoformat()]) == 0
    out = list((root / "logs").glob("replay_*.csv"))
    assert len(out) == 1
    with open(out[0], encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["date"] == d.isoformat() and rows[0]["exit_code"] == "0"


def test_chain_uses_one_copy(fake_root):
    """連續重播：同一個副本，第二天看得到第一天的輸出。"""
    mod, root, d = fake_root
    d2 = date(2026, 10, 21)
    for sub, name in (("data/official", f"{d2}.csv"), ("data/features", f"{d2}.csv"), ("data/chips", f"{d2}.csv")):
        (root / sub / name).write_text((root / sub / name.replace(str(d2), str(d))).read_text(encoding="utf-8"), encoding="utf-8")
    (root / "data/market" / f"{d2}.json").write_text("{}", encoding="utf-8")
    rows = mod.replay_chain([d2, d], keep=True)
    assert [r["date"] for r in rows] == [str(d), str(d2)]
    repo = Path(rows[-1]["notes"].split("副本保留在 ")[1])
    assert len(list((repo / "output").glob("*.json"))) == 1 and repo.exists()
    shutil.rmtree(repo.parent)
