"""B13 開賽判斷資料（scripts/news_report.py）。"""
import importlib.util
import json
from datetime import date
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]


def test_report_table(tmp_path):
    spec = importlib.util.spec_from_file_location("news_report", SRC / "scripts" / "news_report.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.ROOT = tmp_path
    (tmp_path / "data" / "news").mkdir(parents=True)
    (tmp_path / "data" / "news_scores").mkdir(parents=True)
    (tmp_path / "data" / "news" / "2026-10-22.jsonl").write_text(
        "\n".join(json.dumps({"news_id": f"cna:{i}", "source": "cna"}) for i in range(3)), encoding="utf-8")
    (tmp_path / "data" / "news_scores" / "2026-10-22.meta.json").write_text(json.dumps(
        {"status": "ok", "n_events": 10, "n_skipped_events": 2, "n_failed_events": 2, "n_llm_calls": 1,
         "input_tokens": 100, "output_tokens": 20, "tokens_estimated": False, "seconds": 42.0,
         "cutoff": "2026-10-22T19:05:00+08:00"}), encoding="utf-8")
    text = m.report(date(2026, 10, 22), date(2026, 10, 22))
    assert "| 2026-10-22 | 3 | cna 3 | 0 | ok | 8／2 | 75% |" in text and "| 42 | 19:05 |" in text
