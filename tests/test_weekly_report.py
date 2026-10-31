"""B：週報資料（scripts/weekly_report.py）：逐檔歸因合計應等於淨值變化（扣除未解釋的小額差）。"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import weekly_report as wr  # noqa: E402


def _dp(root, t, as_of, cash, nav, holdings):
    (root / "state").mkdir(exist_ok=True)
    d = {"doc_type": "DataPack", "trade_date": t, "as_of_date": as_of, "generated_at": f"{t}T21:00:00+08:00",
         "account": {"cash": cash, "nav_tradable": nav, "cash_ratio_tradable": cash / nav},
         "holdings": [{"code": c, "shares": s, "close_price": p} for c, s, p in holdings]}
    (root / "state" / f"DataPack_396_{t}.json").write_text(json.dumps(d), encoding="utf-8")


def test_attribution_reconciles(tmp_path, capsys):
    # 10/27：現金 1,000,000 → 以均價 100 買 1,000 股，收盤 101
    fee = 1000 * 100 * 0.001425
    cash1 = 1_000_000 - 100_000 - fee
    _dp(tmp_path, "2026-10-27", None, 1_000_000, 1_000_000, [])
    _dp(tmp_path, "2026-10-28", "2026-10-27", cash1, cash1 + 101_000, [("2330", 1000, 101.0)])
    (tmp_path / "data" / "official").mkdir(parents=True)
    (tmp_path / "data" / "official" / "2026-10-27.csv").write_text("code,close,vwap\n2330,101,100\n", encoding="utf-8")
    wr.main(["--root", str(tmp_path), "--start", "2026-10-27", "--end", "2026-10-27", "--taiex", "2026-10-27=0.5"])
    out = capsys.readouterr().out
    assert "| 2026-10-27 | 1,000,000 | 1,000,858 |" in out          # 101,000 − 100,000 − 142.5（四捨五入）
    assert "| 0 | 1 |" in out                                       # 未解釋 0、持股 1
    assert "| 2330 |" in out and "+0.10%" in out and "開賽累積 +0.09%" in out   # 成交時點 1,000 元 = 0.10%


def test_reason_classification():
    # 10/28 實際的推論文字：「籌碼分數為 -22.5，跌破 -20 門檻……符合停損標準」要算籌碼，不是停損
    assert wr.reason("由於籌碼分數為 -22.5，跌破 -20 門檻，顯示籌碼層面持續失守，符合停損標準") == "籌碼"
    assert wr.reason("籌碼分數為 -22.5，已低於 -20 門檻") == "籌碼"
    assert wr.reason("收盤跌破移動停損價 197.39") == "停損"
    assert wr.reason("MOPS 重大訊息：解任") == "MOPS 重大訊息"
    assert wr.reason("沒有對應的文字") == "其他"


def test_structure_section(tmp_path, capsys):
    _dp(tmp_path, "2026-10-27", None, 1_000_000, 1_000_000, [])
    _dp(tmp_path, "2026-10-28", "2026-10-27", 899_857.5, 1_000_857.5, [("2330", 1000, 101.0)])
    (tmp_path / "state" / "strategy_2026-10-27.json").write_text(
        json.dumps({"positions": {"2330": {"tier": "B", "role": "main"}}}), encoding="utf-8")
    wr.main(["--root", str(tmp_path), "--start", "2026-10-27", "--end", "2026-10-27"])
    out = capsys.readouterr().out
    assert "## 期末持股結構（2026-10-27 收盤，DataPack 2026-10-28）" in out
    assert "層級分布（state/strategy）：B 1 檔；角色：main 1 檔。" in out
