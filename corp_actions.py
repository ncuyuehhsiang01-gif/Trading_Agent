"""B12：除權息事件（介面 ②「除權息」；B-N24，A-N30 接受）。

輸出 data/corp_actions/YYYY-MM-DD.csv（d = 收集日）與 .sources.json：

    code, ex_date, kind, cash_dividend, stock_ratio, prev_close, ref_price

    code           股票代號（只限官方標的池 150 檔）
    ex_date        除權息交易日 YYYY-MM-DD
    kind           息／權／權息
    cash_dividend  每股現金股利（元）；預告表才有，沒有留空
    stock_ratio    每股無償配股（股）；沒有留空
    prev_close     除權息前一日收盤價（計算結果表才有；尚未除權息的預告留空）
    ref_price      除權息參考價（同上）

內容 = 標的池在 d 之前 config.CORP_ACTIONS_PAST_DAYS 個日曆日到 d 之後 config.CORP_ACTIONS_FUTURE_DAYS 個日曆日內的事件。
A10 讀 ex_date = T-1 的列，以 ref_price ÷ prev_close 調整「買進後最高收盤」與停損價（備案：yfinance 還原比例）。

來源（網址在 config.py [B]）：
    上市 TWSE 除權除息計算結果表 TWT49U（可指定日期區間，含前收與參考價）
         TWSE 除權除息預告表 TWT48U（未來事件，含現金股利與配股率）
    上櫃 TPEx 除權除息（網址待實測；python corp_actions.py --probe 會從 TPEx swagger 找候選網址）
任何一個來源失敗只記在 notes，其他照常（ok = False）。欄位名稱用關鍵字比對。

用法：python corp_actions.py [--date YYYY-MM-DD]
      python corp_actions.py --probe        測試每個網址並列出 TPEx swagger 中與除權息有關的 API
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import config
from trade_calendar import TZ, now_taipei

ROOT = Path(__file__).resolve().parent
COLUMNS = ["code", "ex_date", "kind", "cash_dividend", "stock_ratio", "prev_close", "ref_price"]


def _p(rel) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else ROOT / p


def parse_date(s) -> date | None:
    """115年10月20日、115/10/20、1151020、2026-10-20、20261020 → date。"""
    s = str(s or "").strip()
    m = re.match(r"^(\d{2,4})\D+(\d{1,2})\D+(\d{1,2})", s)
    if m:
        y, mo, d = (int(x) for x in m.groups())
    else:
        digits = re.sub(r"\D", "", s)
        if len(digits) == 8:
            y, mo, d = int(digits[:4]), int(digits[4:6]), int(digits[6:])
        elif len(digits) == 7:
            y, mo, d = int(digits[:3]), int(digits[3:5]), int(digits[5:])
        else:
            return None
    if y < 1911:
        y += 1911
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def _num(v) -> float | None:
    s = str(v if v is not None else "").replace(",", "").strip()
    try:
        x = float(s)
    except ValueError:
        return None
    return x


def _kind(s) -> str | None:
    s = str(s or "")
    has_r, has_x = "權" in s, "息" in s
    if has_r and has_x:
        return "權息"
    if has_r:
        return "權"
    if has_x:
        return "息"
    return None


def to_records(js) -> list[dict]:
    """TWSE rwd（tables／fields＋data）、TPEx 網站版（tables 或 aaData）或 OpenAPI（list of dict）→ list of dict。"""
    if isinstance(js, list):
        return [r for r in js if isinstance(r, dict)]
    if not isinstance(js, dict):
        return []
    out = []
    tables = js.get("tables") or []
    if not tables and js.get("fields") is not None:
        tables = [{"fields": js.get("fields"), "data": js.get("data")}]
    for t in tables:
        f = [str(x).strip() for x in (t.get("fields") or [])]
        for row in t.get("data") or []:
            out.append({f[i]: row[i] for i in range(min(len(f), len(row)))})
    return out


def _key(keys, *alts, exclude=()):
    for words in alts:
        for k in keys:
            kk = k.replace(" ", "")
            if all(w in kk for w in words) and not any(x in kk for x in exclude):
                return k
    return None


def parse_events(records: list[dict], codes: set[str]) -> tuple[list[dict], list[str]]:
    """預告表或計算結果表的紀錄 → 事件列（只限 codes）。欄位用關鍵字比對；對不上 raise ValueError。"""
    if not records:
        return [], []
    keys = list(records[0].keys())
    k_code = _key(keys, ("代號",), ("Code",))
    k_date = _key(keys, ("除權", "日期"), ("除息", "日期"), ("資料日期",), ("Date",))
    if not k_code or not k_date:
        raise ValueError(f"除權息欄位對不上（找不到代號或日期）：{keys}")
    k_kind = _key(keys, ("權/息",), ("權息",), ("除權息",), exclude=("日期", "價", "率"))
    k_prev = _key(keys, ("前收盤",), ("前一日收盤",), ("除權息前",))
    k_ref = _key(keys, ("參考價",), exclude=("試算", "減除", "開盤"))
    k_cash = _key(keys, ("現金股利",), ("現金", "股利"), ("息值",), exclude=("增資",))
    k_stock = _key(keys, ("無償配股",), ("盈餘轉增資",), exclude=("增資認購",))
    out, notes = [], []
    for r in records:
        code = str(r.get(k_code, "")).strip()
        if code not in codes:
            continue
        ex = parse_date(r.get(k_date))
        if ex is None:
            notes.append(f"{code} 除權息日期看不懂：{r.get(k_date)!r}")
            continue
        out.append({
            "code": code, "ex_date": ex.isoformat(),
            "kind": _kind(r.get(k_kind)) if k_kind else None,
            "cash_dividend": (_num(r.get(k_cash)) if k_cash and not (k_cash.endswith("息值") and "權" in str(r.get(k_kind, "")))
                              else None),
            "stock_ratio": _num(r.get(k_stock)) if k_stock else None,
            "prev_close": _num(r.get(k_prev)) if k_prev else None,
            "ref_price": _num(r.get(k_ref)) if k_ref else None,
        })
    return out, notes


def merge(events: list[dict]) -> list[dict]:
    """同一（代號, 除權息日）合併：各欄取第一個非空值；kind 若預告與結果不同取較完整（權息）。"""
    by: dict[tuple, dict] = {}
    for e in events:
        k = (e["code"], e["ex_date"])
        if k not in by:
            by[k] = dict(e)
            continue
        cur = by[k]
        for c in COLUMNS[2:]:
            if cur.get(c) in (None, "") and e.get(c) not in (None, ""):
                cur[c] = e[c]
        if e.get("kind") == "權息":
            cur["kind"] = "權息"
    return sorted(by.values(), key=lambda e: (e["ex_date"], e["code"]))


# ----------------------------------------------------------------------
# 抓取
# ----------------------------------------------------------------------

def load_universe() -> list[dict]:
    with open(_p(config.UNIVERSE_PATH), encoding="utf-8-sig", newline="") as f:
        return [{"code": r["code"].strip(), "market": r["market"].strip()} for r in csv.DictReader(f)]


def source_urls(d: date) -> list[tuple[str, str, str]]:
    """(名稱, authority, 網址) 清單。"""
    start = d - timedelta(days=config.CORP_ACTIONS_PAST_DAYS)
    end = d + timedelta(days=config.CORP_ACTIONS_FUTURE_DAYS)
    fmt = dict(start=start.strftime("%Y%m%d"), end=end.strftime("%Y%m%d"),
               start_roc=f"{start.year - 1911}/{start:%m/%d}", end_roc=f"{end.year - 1911}/{end:%m/%d}",
               start_slash=start.strftime("%Y/%m/%d"), end_slash=end.strftime("%Y/%m/%d"))
    out = []
    for name, auth, url in config.CORP_ACTIONS_SOURCES:
        out.append((name, auth, url.format(**fmt)))
    return out


def build(d: date | None = None, fetch_json=None) -> dict:
    """收集 d 日的除權息事件並存檔（⑥ 格式）。fetch_json：測試時傳入假的下載函式（網址 → JSON）。"""
    import data_official as do

    d = d or now_taipei().date()
    fetch_json = fetch_json or do._get_any
    codes = {u["code"] for u in load_universe()}
    start = d - timedelta(days=config.CORP_ACTIONS_PAST_DAYS)
    end = d + timedelta(days=config.CORP_ACTIONS_FUTURE_DAYS)
    events, notes, missing, used = [], [], [], []
    fetched = now_taipei().astimezone(TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")
    for name, auth, url in source_urls(d):
        try:
            recs = to_records(fetch_json(url))
            ev, n = parse_events(recs, codes)
            events += ev
            notes += n
            used.append({"authority": auth, "name": name, "url": url,
                         "content_as_of": f"{d.isoformat()}T{config.OFFICIAL_CONTENT_TIME}:00+08:00", "fetched_at": fetched})
        except Exception as e:
            missing.append(name)
            notes.append(f"{name} 失敗：{e}")
    rows = [e for e in merge(events) if start.isoformat() <= e["ex_date"] <= end.isoformat()]
    if not used:
        raise RuntimeError("除權息來源全部失敗：" + "；".join(notes))
    out = _p(config.CORP_ACTIONS_DIR)
    out.mkdir(parents=True, exist_ok=True)
    csv_path, src_path = out / f"{d.isoformat()}.csv", out / f"{d.isoformat()}.sources.json"
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r[k]) for k in COLUMNS})
    with open(src_path, "w", encoding="utf-8") as f:
        json.dump(used, f, ensure_ascii=False, indent=2)
    n_today = sum(1 for r in rows if r["ex_date"] == d.isoformat())
    notes.append(f"{start}～{end} 共 {len(rows)} 筆除權息事件（{d} 當天 {n_today} 筆）")
    return {"ok": not missing, "missing": missing, "files": [str(csv_path), str(src_path)], "notes": notes,
            "n_total": len(rows)}


def probe(d: date) -> int:
    import data_official as do

    codes = {u["code"] for u in load_universe()}
    for name, auth, url in source_urls(d):
        print(f"\n[{name}] {url}")
        try:
            recs = to_records(do._get_any(url))
            print(f"  OK：{len(recs)} 筆；欄位：{list(recs[0].keys()) if recs else '（空）'}")
            ev, _ = parse_events(recs, codes)
            print(f"  標的池內 {len(ev)} 筆" + (f"；例：{ev[0]}" if ev else ""))
        except Exception as e:
            print(f"  失敗：{e}")
    print("\n[TPEx swagger 中與除權息有關的 API]")
    try:
        import requests
        j = requests.get("https://www.tpex.org.tw/openapi/swagger.json", timeout=30,
                         headers={"User-Agent": "Mozilla/5.0"}).json()
        for path, v in j.get("paths", {}).items():
            summary = (v.get("get") or {}).get("summary") or ""
            if "除權" in summary or "除息" in summary or "exright" in path.lower() or "dividend" in path.lower():
                print(f"  https://www.tpex.org.tw/openapi/v1{path} | {summary}")
    except Exception as e:
        print(f"  失敗：{e}")
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="除權息事件（B12）")
    ap.add_argument("--date", help="收集日 YYYY-MM-DD；預設今天")
    ap.add_argument("--probe", action="store_true")
    args = ap.parse_args(argv)
    d = date.fromisoformat(args.date) if args.date else now_taipei().date()
    if args.probe:
        return probe(d)
    try:
        res = build(d)
    except Exception as e:
        print(f"失敗：{e}")
        return 1
    print(f"完成：{res['n_total']} 筆 → {res['files'][0]}")
    for n in res["notes"]:
        print("  -", n)
    return 0 if res["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
