"""B13：新聞開賽判斷資料（交接說明第 2 節：10/23 21:00 前交 10/20–10/23 的收集篇數、評分成功率、耗時、token）。

讀 data/news/*.jsonl、logs/news_history.csv、data/news_scores/*.meta.json，印出 Markdown 表格並存 logs/news_report_<時間>.md。
在正式資料夾執行（分數以正式電腦為準）：
    python scripts\\news_report.py                     預設 2026-10-20 到今天
    python scripts\\news_report.py 2026-10-20 2026-10-23
"""
from __future__ import annotations

import csv
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def collect_stats(d: date) -> dict:
    p = ROOT / "data" / "news" / f"{d}.jsonl"
    by_src: dict[str, int] = {}
    n = 0
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            n += 1
            by_src[r.get("source", "?")] = by_src.get(r.get("source", "?"), 0) + 1
    fails = 0
    h = ROOT / "logs" / "news_history.csv"
    if h.exists():
        with open(h, encoding="utf-8-sig", newline="") as f:
            fails = sum(1 for r in csv.DictReader(f) if r.get("file_date") == d.isoformat() and r.get("ok") == "False")
    return {"n": n, "by_src": by_src, "fails": fails}


def score_stats(d: date) -> dict | None:
    p = ROOT / "data" / "news_scores" / f"{d}.meta.json"
    if not p.exists():
        return None
    m = json.loads(p.read_text(encoding="utf-8"))
    to_score = (m.get("n_events") or 0) - (m.get("n_skipped_events") or 0)
    ok = to_score - (m.get("n_failed_events") or 0)
    m["success_rate"] = ok / to_score if to_score else None
    if m.get("seconds") is None and m.get("started_at") and m.get("finished_at"):
        m["seconds"] = (datetime.fromisoformat(m["finished_at"]) - datetime.fromisoformat(m["started_at"])).total_seconds()
    csvp = ROOT / "data" / "news_scores" / f"{d}.csv"
    if csvp.exists():
        with open(csvp, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        m["n_codes_news"] = sum(1 for r in rows if r["status"] == "ok")
    return m


def report(start: date, end: date) -> str:
    lines = [f"## B13 新聞實跑結果（{start}～{end}，{ROOT.name}）", "",
             "| 日期 | 收集篇數 | 來源（篇） | 收集失敗次數 | 評分狀態 | 事件（送 LLM／略過） | 評分成功率 | 有新聞的檔數 | LLM 呼叫 | token（入／出） | 耗時（秒） | cutoff |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    d = start
    while d <= end:
        c, m = collect_stats(d), score_stats(d)
        src = "、".join(f"{k} {v}" for k, v in sorted(c["by_src"].items())) or "—"
        if m:
            sent = (m.get("n_events") or 0) - (m.get("n_skipped_events") or 0)
            rate = f"{m['success_rate']:.0%}" if m.get("success_rate") is not None else "—"
            tok = f"{m.get('input_tokens')}／{m.get('output_tokens')}" + ("（估）" if m.get("tokens_estimated") else "")
            lines.append(f"| {d} | {c['n']} | {src} | {c['fails']} | {m.get('status')} | {sent}／{m.get('n_skipped_events') or 0} | "
                         f"{rate} | {m.get('n_codes_news', '—')} | {m.get('n_llm_calls')} | {tok} | "
                         f"{round(m['seconds']) if m.get('seconds') is not None else '—'} | {m.get('cutoff', '')[11:16]} |")
        elif c["n"]:
            lines.append(f"| {d} | {c['n']} | {src} | {c['fails']} | 沒有評分 | — | — | — | — | — | — | — |")
        d += timedelta(days=1)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    args = argv if argv is not None else sys.argv[1:]
    start = date.fromisoformat(args[0]) if args else date(2026, 10, 20)
    end = date.fromisoformat(args[1]) if len(args) > 1 else date.today()
    text = report(start, end)
    print(text)
    out = ROOT / "logs" / f"news_report_{datetime.now():%Y%m%d_%H%M%S}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + "\n", encoding="utf-8")
    print(f"\n→ {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
