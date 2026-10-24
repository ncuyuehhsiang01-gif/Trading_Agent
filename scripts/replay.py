"""B16：M3a 歷史日期重播（協作約定第 4 節：重播 3 個歷史日期，全部 0 錯誤）。

只透過 ⑦ run_all 命令列執行，不 import A 的模組：
    python run_all.py --phase evening --now <D>T19:40 --offline --no-submit
D = 要重播的收盤日（T-1）；run_all 會產出 T = D 的下一個交易日的 D-Plan。

隔離：把開發資料夾（不含 .git、.venv、快取）複製到暫存資料夾，在那裡跑；
      副本裡刪掉 D 之後的帳務與策略狀態、T 以後的 D-Plan，讓 run_all 只看得到 D 以前的資料。
      絕對不要在正式資料夾（Trading_Agent_prod）執行本腳本；本腳本也不會寫回開發資料夾的 state/、output/。

輸出 logs/replay_<時間>.csv（開發資料夾），每個日期一列：
    date, trade_date, exit_code, kind, n_errors, errors, n_holdings, cash_pct, max_stock, max_stock_code,
    max_industry, max_industry_name, active_share_min, active_share_etf, seconds, file, notes

用法（在開發資料夾、已啟動 .venv）：
    python scripts\\replay.py                                 自動挑最近 3 個資料齊全的交易日
    python scripts\\replay.py 2026-10-16 2026-10-19 2026-10-20
    python scripts\\replay.py --prepare 2026-10-16             副本裡先補算缺的特徵／市場層（需要網路）
    python scripts\\replay.py --keep ...                       保留暫存副本（預設跑完刪除）
    python scripts\\replay.py --chain --prepare 2026-10-19 2026-10-20 2026-10-21
                                                             連續重播：同一個副本依日期順序跑，前一天的 D-Plan 會被下一天
                                                             自算結算接續（開發資料夾沒有 state/ 時自動使用）
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

COLUMNS = ["date", "trade_date", "exit_code", "kind", "n_errors", "errors", "n_holdings", "cash_pct",
           "max_stock", "max_stock_code", "max_industry", "max_industry_name", "active_share_min",
           "active_share_etf", "seconds", "file", "notes"]
IGNORE = shutil.ignore_patterns(".git", ".venv", "venv", "__pycache__", ".pytest_cache", "_b_patch", "_b7_patch",
                                "replay_*")
DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def data_ready(root: Path, d: date) -> list[str]:
    """d 日缺哪些檔（官方價量、特徵、籌碼、市場層；新聞可缺）。"""
    need = {"官方價量": root / "data" / "official" / f"{d}.csv", "特徵": root / "data" / "features" / f"{d}.csv",
            "籌碼": root / "data" / "chips" / f"{d}.csv", "市場層": root / "data" / "market" / f"{d}.json"}
    return [k for k, p in need.items() if not p.exists()]


def pick_dates(root: Path, n: int = 3) -> list[date]:
    from collect_daily import default_date
    from trade_calendar import prev_trade_date
    d, out = default_date(), []
    for _ in range(30):
        if not data_ready(root, d):
            out.append(d)
            if len(out) == n:
                break
        d = prev_trade_date(d)
    return sorted(out)


def make_copy(d: date, keep: bool) -> Path:
    from trade_calendar import next_trade_date
    from datetime import time as dtime
    tmp = Path(tempfile.mkdtemp(prefix=f"replay_{d}_"))
    repo = tmp / "repo"
    shutil.copytree(ROOT, repo, ignore=IGNORE)
    t = next_trade_date(datetime.combine(d, dtime(19, 40)))
    for sub, limit in (("state", d), ("output", None)):
        folder = repo / sub
        if not folder.exists():
            continue
        for p in folder.rglob("*"):
            m = DATE_RE.search(p.name)
            if not p.is_file() or not m:
                continue
            x = date.fromisoformat(m.group(1))
            if (sub == "state" and x > d and not p.name.lower().startswith("datapack_")) or (sub == "output" and x >= t):
                p.unlink()
    return repo


def prepare(repo: Path, d: date) -> list[str]:
    """副本裡補算缺的特徵、市場層（需要網路）。"""
    notes = []
    for script, what in (("market.py", "市場層"), ("chips.py", "籌碼"), ("features.py", "特徵")):
        r = subprocess.run([sys.executable, script, "--date", d.isoformat()], cwd=repo, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=900)
        notes.append(f"{what}補算結束代碼 {r.returncode}")
    return notes


def metrics(repo: Path, d: date, dplan_file: str) -> dict:
    import derive_orders as do
    import active_share
    out: dict = {}
    p = repo / dplan_file if dplan_file else None
    if not p or not p.exists():
        return out
    dplan = json.loads(p.read_text(encoding="utf-8"))
    states = sorted((repo / "state").glob(f"portfolio_{d}*.json"))
    state_p = next((s for s in states if s.name == f"portfolio_{d}.json"), states[0] if states else None)
    off = repo / "data" / "official" / f"{d}.csv"
    if not state_p or not off.exists():
        return out
    state = json.loads(state_p.read_text(encoding="utf-8"))
    with open(off, encoding="utf-8-sig", newline="") as f:
        prev_close = {r["code"]: float(r["close"]) for r in csv.DictReader(f) if r.get("close")}
    try:
        pj = do.project(state, dplan.get("orders", []), prev_close)
    except KeyError as e:
        out["notes"] = f"試算缺價格 {e}"
        return out
    w = {k: v for k, v in pj["weights"].items() if v > 0}
    imap = {}
    im = repo / "industry_map.csv"
    if im.exists():
        with open(im, encoding="utf-8-sig", newline="") as f:
            imap = {r["code"].strip(): r["sub_industry"].strip() for r in csv.DictReader(f)}
    ind: dict[str, float] = {}
    for c, v in w.items():
        if c in imap:
            ind[imap[c]] = ind.get(imap[c], 0.0) + v
    top = max(w.items(), key=lambda kv: kv[1]) if w else (None, None)
    topi = max(ind.items(), key=lambda kv: kv[1]) if ind else (None, None)
    asv, etf = active_share.active_share(w)
    out.update(n_holdings=pj["n_holdings"], cash_pct=round(pj["cash_pct"], 4),
               max_stock=round(top[1], 4) if top[1] is not None else "", max_stock_code=top[0] or "",
               max_industry=round(topi[1], 4) if topi[1] is not None else "", max_industry_name=topi[0] or "",
               active_share_min=round(asv, 4) if asv is not None else "", active_share_etf=etf or "")
    return out


def replay_one(d: date, keep: bool = False, do_prepare: bool = False) -> dict:
    repo = make_copy(d, keep)
    try:
        row = run_in(repo, d, do_prepare)
        if keep:
            row["notes"] = "；".join(x for x in (row.get("notes"), f"副本保留在 {repo}") if x)
    finally:
        if not keep:
            shutil.rmtree(repo.parent, ignore_errors=True)
    return row


def replay_chain(dates: list[date], keep: bool = False, do_prepare: bool = False) -> list[dict]:
    """同一個副本依日期順序重播：前一天產出的 D-Plan 由下一天的 run_all 自算結算接續。"""
    dates = sorted(dates)
    repo = make_copy(dates[0], keep)
    rows = []
    try:
        for d in dates:
            print(f"重播 {d}（T-1，連續）…", flush=True)
            row = run_in(repo, d, do_prepare)
            rows.append(row)
            _print_row(row)
        if keep and rows:
            rows[-1]["notes"] = "；".join(x for x in (rows[-1].get("notes"), f"副本保留在 {repo}") if x)
    finally:
        if not keep:
            shutil.rmtree(repo.parent, ignore_errors=True)
    return rows


def run_in(repo: Path, d: date, do_prepare: bool = False) -> dict:
    row = {"date": d.isoformat()}
    notes = []
    if do_prepare:
        notes += prepare(repo, d)
    miss = data_ready(repo, d)
    if miss:
        notes.append(f"缺 {'、'.join(miss)}")
    t0 = time.time()
    cmd = [sys.executable, "run_all.py", "--phase", "evening", "--now", f"{d}T19:40", "--offline", "--no-submit"]
    r = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
    row["exit_code"] = r.returncode
    row["seconds"] = round(time.time() - t0, 1)
    hist = repo / "logs" / "run_history.csv"
    last = {}
    if hist.exists():
        with open(hist, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        last = rows[-1] if rows else {}
    row.update(trade_date=last.get("trade_date", ""), kind=last.get("kind", ""),
               n_errors=last.get("n_errors", ""), file=last.get("file", ""))
    if last.get("notes"):
        notes.append(last["notes"][:300])
    errs = [ln.strip() for ln in (r.stdout + r.stderr).splitlines() if "錯誤" in ln or "Error" in ln or "Traceback" in ln]
    row["errors"] = " | ".join(errs[:5])[:500]
    m = metrics(repo, d, row["file"])
    notes += [m.pop("notes")] if "notes" in m else []
    row.update(m)
    row["notes"] = "；".join(n for n in notes if n)
    return row


def _print_row(row: dict) -> None:
    print(f"  結束代碼 {row.get('exit_code')}、來源 {row.get('kind') or '—'}、錯誤 {row.get('n_errors') or 0}、"
          f"持股 {row.get('n_holdings', '—')}、現金 {row.get('cash_pct', '—')}、最大個股 {row.get('max_stock', '—')}、"
          f"最大子產業 {row.get('max_industry', '—')}、Active Share {row.get('active_share_min', '—')}", flush=True)
    if row.get("notes"):
        print(f"  備註：{row['notes'][:300]}")


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="M3a 歷史日期重播（B16）")
    ap.add_argument("dates", nargs="*", help="要重播的收盤日 YYYY-MM-DD（T-1）；省略 = 最近 3 個資料齊全的交易日")
    ap.add_argument("--keep", action="store_true", help="保留暫存副本")
    ap.add_argument("--prepare", action="store_true", help="副本裡先補算市場層、籌碼與特徵（需要網路）")
    ap.add_argument("--chain", action="store_true", help="同一個副本依日期順序連續重播（沒有 state/ 時自動使用）")
    args = ap.parse_args(argv)
    if "prod" in ROOT.name.lower():
        print(f"✗ 這是正式資料夾（{ROOT}），請在開發資料夾執行重播。")
        return 1
    dates = [date.fromisoformat(x) for x in args.dates] or pick_dates(ROOT)
    if not dates:
        print("找不到資料齊全的交易日（需要官方價量、特徵、籌碼、市場層）；可用 --prepare 指定日期補算。")
        return 1
    out = ROOT / "logs" / f"replay_{datetime.now():%Y%m%d_%H%M%S}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    chain = args.chain or not any((ROOT / "state").glob("portfolio_*.json"))
    if chain and not args.chain:
        print("開發資料夾沒有 state/ 帳務 → 改用連續重播（第一天全現金建倉，之後每天接續）")
    rows = []
    if chain:
        rows = replay_chain(dates, keep=args.keep, do_prepare=args.prepare)
    else:
        for d in dates:
            print(f"重播 {d}（T-1）…", flush=True)
            row = replay_one(d, keep=args.keep, do_prepare=args.prepare)
            rows.append(row)
            _print_row(row)
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in COLUMNS})
    ok = all(str(r.get("exit_code")) == "0" and str(r.get("n_errors") or "0") == "0" for r in rows)
    print(f"\n{'✅ 全部 0 錯誤（M3a 重播通過）' if ok else '⚠️ 有日期不是結束代碼 0 或有錯誤，請看檔案'} → {out}")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
