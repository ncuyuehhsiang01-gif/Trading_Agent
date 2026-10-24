"""B1：交易日曆與台北時區（介面 ①，B 提供、A 使用）。

對外介面（contracts.md ①）：
    next_trade_date(now)  依台北時間，回傳「現在要準備的那一份 D-Plan」的交易日 T
    prev_trade_date(d)    d 的前一個交易日（T-1：取收盤價、淨值、持股用）

輔助函式（不屬於介面，供 run_all、排程與測試使用）：
    is_trade_date(d)            d 是否為交易日
    trade_dates_between(a, b)   a～b（含頭尾）之間所有交易日
    submission_window(T)        T 的收件時間窗（前一日曆日 19:30 ～ T 日 08:55）
    now_taipei()、to_taipei()   取得／轉換台北時間

休市日來源：`trade_holidays.csv`（進 git），內容取自 TWSE 休市日 OpenAPI。
執行時不連網，確保結果可重現；要更新清單時執行 `python trade_calendar.py --update`。
颱風等臨時休市不在官方預排清單中（A-N39，10/23 颱風休市當晚因此產不出檔）：
  - 當天緊急補登（輪值）：`python trade_calendar.py --add-holiday 2026-11-05 --name 颱風停止上班`
    → 寫進 `state/holidays_extra.csv`（config.HOLIDAYS_EXTRA_PATH；不進 git、不改程式版本，兩台電腦都要做）；
  - 之後由 B 以 PR 補進 `trade_holidays.csv`（`--add-holiday … --permanent` 直接寫進 CSV；--update 會保留手動加的列）。
測試改用 tests/fixtures 的日曆時（config.HOLIDAYS_PATH 不是預設值），不讀 state/holidays_extra.csv。
"""
from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import config

TZ = ZoneInfo(config.TIMEZONE)
_ROOT = Path(__file__).resolve().parent
_MAX_GAP_DAYS = 31          # 連續休市不可能超過一個月；超過代表資料有問題


# ----------------------------------------------------------------------
# 時區
# ----------------------------------------------------------------------

def now_taipei() -> datetime:
    """目前的台北時間（帶時區）。"""
    return datetime.now(TZ)


def to_taipei(dt: datetime) -> datetime:
    """轉成台北時間。沒有時區的 datetime 視為台北時間（contracts.md ①）。"""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ)


def _hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


# ----------------------------------------------------------------------
# 休市日清單
# ----------------------------------------------------------------------

def _resolve(path: str | Path) -> Path:
    p = Path(path)
    return p if p.is_absolute() else _ROOT / p


@lru_cache(maxsize=None)
def _load_holidays(path: str) -> tuple[frozenset, frozenset]:
    """讀休市日 CSV，回傳（休市日集合, 有資料的年份集合）。"""
    days = set()
    with open(_resolve(path), encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            days.add(date.fromisoformat(row["date"].strip()))
    return frozenset(days), frozenset(d.year for d in days)


DEFAULT_HOLIDAYS_PATH = "trade_holidays.csv"


def _extra_path() -> str | None:
    """臨時休市補登檔；只在使用正式日曆（config.HOLIDAYS_PATH 為預設值）時讀。"""
    x = getattr(config, "HOLIDAYS_EXTRA_PATH", None)
    if not x or config.HOLIDAYS_PATH != DEFAULT_HOLIDAYS_PATH:
        return None
    return x if _resolve(x).exists() else None


@lru_cache(maxsize=None)
def _load_extra(path: str) -> frozenset:
    days = set()
    with open(_resolve(path), encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if (row.get("date") or "").strip():
                days.add(date.fromisoformat(row["date"].strip()))
    return frozenset(days)


def _holidays() -> frozenset:
    days = _load_holidays(config.HOLIDAYS_PATH)[0]
    extra = _extra_path()
    return days | _load_extra(extra) if extra else days


def add_holiday(d: date, name: str = "臨時休市", note: str = "", permanent: bool = False) -> Path:
    """補登一天休市（颱風等）。permanent = False 寫 state/holidays_extra.csv（緊急、不進 git），
    True 寫 trade_holidays.csv（之後走 PR）。已經有這一天就不重複寫。回傳寫入的檔案。"""
    d = date.fromisoformat(str(d))
    path = _resolve(config.HOLIDAYS_PATH if permanent else config.HOLIDAYS_EXTRA_PATH)
    rows = {}
    if path.exists():
        with open(path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                rows[row["date"].strip()] = row
    rows.setdefault(d.isoformat(), {"date": d.isoformat(), "name": name, "note": note})
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["date", "name", "note"])
        w.writeheader()
        for k in sorted(rows):
            w.writerow({c: rows[k].get(c, "") for c in ("date", "name", "note")})
    _load_holidays.cache_clear()
    _load_extra.cache_clear()
    return path


def _check_covered(d: date) -> None:
    years = _load_holidays(config.HOLIDAYS_PATH)[1]
    if d.year not in years:
        raise ValueError(
            f"交易日曆沒有 {d.year} 年的休市資料（{config.HOLIDAYS_PATH}），無法判斷 {d} 是否為交易日。"
            "請執行 python trade_calendar.py --update，或手動補上該年度休市日。"
        )


# ----------------------------------------------------------------------
# 交易日判斷（介面 ①）
# ----------------------------------------------------------------------

def is_trade_date(d: date) -> bool:
    """週一到週五、且不在休市日清單內，才是交易日。"""
    if isinstance(d, datetime):
        d = to_taipei(d).date()
    _check_covered(d)
    return d.weekday() < 5 and d not in _holidays()


def _step(d: date, direction: int) -> date:
    """從 d 往前（-1）或往後（+1）找最近的交易日，不含 d 本身。"""
    cur = d
    for _ in range(_MAX_GAP_DAYS):
        cur += timedelta(days=direction)
        if is_trade_date(cur):
            return cur
    raise RuntimeError(f"{d} 前後 {_MAX_GAP_DAYS} 天內找不到交易日，請檢查 {config.HOLIDAYS_PATH}")


def next_trade_date(now: datetime) -> date:
    """回傳現在要準備的 D-Plan 交易日 T。

    規則：今天是交易日且還沒到收件截止（08:55）→ T = 今天（清晨補跑）；
    否則 T = 今天之後的第一個交易日（晚上主跑、週末、假日）。
    例：週五 20:00 → 下週一；週日 20:00 → 週一；週一 05:00 → 週一；週一 09:00 → 週二。
    """
    now = to_taipei(now)
    today = now.date()
    if now.time() < _hhmm(config.SUBMIT_CLOSE) and is_trade_date(today):
        return today
    return _step(today, +1)


def prev_trade_date(d: date) -> date:
    """d 的前一個交易日（不含 d）。d 不必是交易日。"""
    if isinstance(d, datetime):
        d = to_taipei(d).date()
    return _step(d, -1)


def trade_dates_between(start: date, end: date) -> list[date]:
    """start～end（含頭尾）之間的所有交易日。"""
    out, cur = [], start
    while cur <= end:
        if is_trade_date(cur):
            out.append(cur)
        cur += timedelta(days=1)
    return out


def submission_window(t: date) -> tuple[datetime, datetime]:
    """T 的收件時間窗：前一個「日曆日」19:30 ～ T 日 08:55（台北時間）。"""
    open_at = datetime.combine(t - timedelta(days=1), _hhmm(config.SUBMIT_OPEN), tzinfo=TZ)
    close_at = datetime.combine(t, _hhmm(config.SUBMIT_CLOSE), tzinfo=TZ)
    return open_at, close_at


# ----------------------------------------------------------------------
# 更新休市日清單（手動執行，需要網路）
# ----------------------------------------------------------------------

def _roc_to_date(s: str) -> date:
    """民國日期字串 1151026 → 2026-10-26。"""
    s = s.strip()
    return date(int(s[:-4]) + 1911, int(s[-4:-2]), int(s[-2:]))


def parse_twse_holidays(records: list[dict]) -> list[dict]:
    """把 TWSE 休市日 API 的資料轉成 CSV 列；排除「開始交易日」「最後交易日」這類交易日標記。"""
    rows = {}
    for r in records:
        r = {str(k).lower(): v for k, v in r.items()}
        name = str(r.get("name", "")).strip()
        if "開始交易" in name or "最後交易" in name:
            continue
        d = _roc_to_date(str(r["date"]))
        note = str(r.get("description") or "").replace("<br>", "").strip()
        rows[d] = {"date": d.isoformat(), "name": name, "note": note}
    return [rows[d] for d in sorted(rows)]


def update_holidays(path: str | None = None, url: str | None = None) -> int:
    """從 TWSE 抓休市日並與現有 CSV 合併（保留手動加的列），回傳寫入的列數。"""
    import requests

    path = path or config.HOLIDAYS_PATH
    url = url or config.TWSE_HOLIDAY_URL
    resp = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
    resp.raise_for_status()
    new_rows = parse_twse_holidays(resp.json())

    merged = {}
    p = _resolve(path)
    if p.exists():
        with open(p, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                merged[row["date"]] = row
    for row in new_rows:
        merged[row["date"]] = row

    with open(p, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["date", "name", "note"])
        w.writeheader()
        for k in sorted(merged):
            w.writerow({c: merged[k].get(c, "") for c in ("date", "name", "note")})
    _load_holidays.cache_clear()
    return len(merged)


# ----------------------------------------------------------------------
# 命令列：python trade_calendar.py [--now 2026-10-25T20:00] [--update]
# ----------------------------------------------------------------------

def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="交易日曆（B1）")
    ap.add_argument("--now", help="模擬的台北時間，例如 2026-10-25T20:00")
    ap.add_argument("--update", action="store_true", help="從 TWSE 更新休市日清單")
    ap.add_argument("--add-holiday", metavar="YYYY-MM-DD", help="補登臨時休市（颱風等），預設寫 state/holidays_extra.csv")
    ap.add_argument("--name", default="颱風停止上班", help="--add-holiday 的名稱")
    ap.add_argument("--permanent", action="store_true", help="--add-holiday 改寫進 trade_holidays.csv（之後走 PR）")
    args = ap.parse_args(argv)

    if args.add_holiday:
        path = add_holiday(args.add_holiday, args.name, "臨時休市", args.permanent)
        d = date.fromisoformat(args.add_holiday)
        print(f"已補登 {d} 休市（{args.name}）→ {path}")
        print(f"  {d} 是交易日？{is_trade_date(d)}；之後的第一個交易日：{_step(d, 1)}")
        if not args.permanent:
            print("  另一台電腦也要執行同一行；之後請 B 以 PR 補進 trade_holidays.csv（--permanent）")
        return

    if args.update:
        n = update_holidays()
        print(f"已更新 {config.HOLIDAYS_PATH}，共 {n} 筆休市日")
        return

    now = to_taipei(datetime.fromisoformat(args.now)) if args.now else now_taipei()
    t = next_trade_date(now)
    t1 = prev_trade_date(t)
    open_at, close_at = submission_window(t)
    print(f"現在（台北）：{now:%Y-%m-%d %H:%M}")
    print(f"T  （要準備的 D-Plan）：{t}")
    print(f"T-1（取收盤價與淨值）：{t1}")
    print(f"收件時間窗：{open_at:%Y-%m-%d %H:%M} ～ {close_at:%Y-%m-%d %H:%M}")


if __name__ == "__main__":
    main()
