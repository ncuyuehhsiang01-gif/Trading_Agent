"""B2：每日收集官方價量（介面 ② 的生產端；P-A2 的 collect 函式）。

用法：
    python collect_daily.py                 收集最近一個「已收盤」交易日
    python collect_daily.py --date 2026-10-08

產出（d = 資料所屬交易日）：
    data/official/d.csv            介面 ② 官方價量（150 檔）
    data/official/d.sources.json   介面 ② 來源資訊
    data/official/raw/d_twse.json、d_tpex.json   原始回應（抽檢與審查的證據）
    logs/collect_history.csv       每次執行紀錄
結束代碼：0 = 150 檔齊全；2 = 有缺資料（已存檔）；1 = 失敗（沒有存檔）
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import date, datetime, time, timedelta
import time as _time
from pathlib import Path

import config
import data_official as do
from trade_calendar import is_trade_date, now_taipei, prev_trade_date

ROOT = Path(__file__).resolve().parent


def _p(rel: str) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else ROOT / p


def default_date(now: datetime | None = None) -> date:
    """最近一個已收盤、資料應已公布的交易日。

    今天是交易日且已過 config.OFFICIAL_READY_TIME → 今天；否則 → 前一個交易日。
    """
    now = now or now_taipei()
    h, m = config.OFFICIAL_READY_TIME.split(":")
    today = now.date()
    if is_trade_date(today) and now.time() >= time(int(h), int(m)):
        return today
    return prev_trade_date(today)


def load_universe() -> list[dict]:
    with open(_p(config.UNIVERSE_PATH), encoding="utf-8-sig", newline="") as f:
        return [{"code": r["code"].strip(), "market": r["market"].strip()} for r in csv.DictReader(f)]


def load_close(d: date) -> dict[str, float]:
    """讀某一天官方價量檔的收盤價；檔案不存在回傳空字典。"""
    p = _p(config.OFFICIAL_DIR) / f"{d.isoformat()}.csv"
    if not p.exists():
        return {}
    with open(p, encoding="utf-8-sig", newline="") as f:
        return {r["code"]: float(r["close"]) for r in csv.DictReader(f) if r["close"]}


def _write_csv(path: Path, rows: list[dict]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=do.COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r[k] is None else r[k]) for k in do.COLUMNS})


def _log(d: date, result: dict, error: str = "") -> None:
    p = _p(config.COLLECT_LOG_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    new = not p.exists()
    with open(p, "a", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["run_at", "date", "ok", "n_missing", "missing", "error"])
        w.writerow([now_taipei().strftime("%Y-%m-%dT%H:%M:%S"), d.isoformat(),
                    result.get("ok", False), len(result.get("missing", [])),
                    " ".join(result.get("missing", [])), error])


def collect(d: date, raw: dict | None = None) -> dict:
    """收集 d 日官方價量並存檔（P-A2）。

    回傳 {"ok": bool, "missing": [代號], "files": [路徑], "notes": [訊息]}；
    ok = 150 檔都有收盤價。抓取失敗或資料日期不對時 raise，由呼叫端（run_all）改走保底。
    raw：測試時可直接傳入 fetch_all() 格式的資料，跳過網路。
    """
    try:
        raw = raw or do.fetch_all(d)
        if raw.get("note"):
            notes_pre = [raw["note"]]
        else:
            notes_pre = []
        universe = load_universe()
        twse = do.parse_records(raw["twse"], "twse")
        tpex = do.parse_records(raw["tpex"], "tpex")
        rows, missing, notes = do.build_rows(d, universe, twse, tpex, load_close(prev_trade_date(d)))
        notes = notes_pre + notes
    except Exception as e:
        _log(d, {}, str(e))
        raise

    out = _p(config.OFFICIAL_DIR)
    (out / "raw").mkdir(parents=True, exist_ok=True)
    csv_path = out / f"{d.isoformat()}.csv"
    src_path = out / f"{d.isoformat()}.sources.json"
    dates = do.market_dates(universe, twse, tpex)
    fresh = {"twse": dates["上市"] == d, "tpex": dates["上櫃"] == d}

    # 合併：已存在的檔案中、這次沒拿到的股票（例如另一個市場先收過）保留舊列
    new_codes = {r["code"] for r in rows}
    if csv_path.exists():
        with open(csv_path, encoding="utf-8-sig", newline="") as f:
            old = [r for r in csv.DictReader(f) if r["code"] not in new_codes and r["close"]]
        for r in old:
            rows.append({k: (r.get(k) or None) for k in do.COLUMNS})
        order = {u["code"]: i for i, u in enumerate(universe)}
        rows.sort(key=lambda r: order.get(r["code"], 10**6))
    have = {r["code"] for r in rows if r["close"] not in (None, "")}
    missing = [u["code"] for u in universe if u["code"] not in have]

    _write_csv(csv_path, rows)
    sources = [s for s in do.build_sources(d, raw["twse_fetched_at"], raw["tpex_fetched_at"], raw.get("twse_url")) if fresh[s["authority"]]]
    if src_path.exists():
        got = {s["authority"] for s in sources}
        with open(src_path, encoding="utf-8") as f:
            sources += [s for s in json.load(f) if s["authority"] not in got]
    sources.sort(key=lambda s: s["authority"] != "twse")
    with open(src_path, "w", encoding="utf-8") as f:
        json.dump(sources, f, ensure_ascii=False, indent=2)

    raw_paths = []
    for key, market in (("twse", "上市"), ("tpex", "上櫃")):
        if dates[market] is None:
            continue
        path = out / "raw" / f"{dates[market].isoformat()}_{key}.json"   # 依資料實際日期存原始回應
        if fresh[key] or not path.exists():
            with open(path, "w", encoding="utf-8") as f:
                json.dump(raw[key], f, ensure_ascii=False)
            raw_paths.append(path)

    result = {"ok": not missing, "missing": missing, "n_total": len(universe),
              "files": [str(csv_path), str(src_path), *map(str, raw_paths)], "notes": notes}
    _log(d, result)
    return result


def incomplete_dates(end: date, n: int) -> list[date]:
    """end（含）往前 n 個交易日中，官方價量檔不存在或有缺漏的日期（由舊到新）。"""
    from trade_calendar import trade_dates_between
    days = [x for x in trade_dates_between(end - timedelta(days=n * 3), end)][-n:]
    universe = {u["code"] for u in load_universe()}
    out = []
    for x in days:
        if len(load_close(x).keys() & universe) < len(universe):
            out.append(x)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="每日收集官方價量（B2）")
    ap.add_argument("--date", help="資料所屬交易日 YYYY-MM-DD；預設為最近一個已收盤交易日，並自動回補最近幾天的缺漏")
    args = ap.parse_args(argv)
    if args.date:
        targets = [date.fromisoformat(args.date)]
    else:
        d0 = default_date()
        targets = [x for x in incomplete_dates(d0, config.COLLECT_BACKFILL_DAYS) if x != d0] + [d0]

    code = 0
    for i, d in enumerate(targets):
        if i:
            _time.sleep(config.TWSE_RWD_SLEEP)          # TWSE 網站有頻率限制
        print(f"收集 {d} 的官方價量 …")
        try:
            res = collect(d)
        except Exception as e:
            print(f"  失敗：{e}")
            code = max(code, 1) if d == targets[-1] else code
            continue
        n = res["n_total"] - len(res["missing"])
        print(f"  完成：{n}/{res['n_total']} 檔有收盤價；檔案 → {res['files'][0]}")
        for msg in res["notes"]:
            print("    -", msg)
        if d == targets[-1] and not res["ok"]:
            code = max(code, 2)
    return code


if __name__ == "__main__":
    sys.exit(main())
