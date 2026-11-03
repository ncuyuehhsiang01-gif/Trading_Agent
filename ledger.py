"""B4：帳務（介面 ③ 的生產端；P-A2 的 settle、P-A12 以 DataPack 為準）。

每天晚上主辦方提供 DataPack（後台「文件繳交」→「下載資料包」），內容是最近一次結算後的
現金、持股與合規狀態。本模組：

1. 把 DataPack 轉成介面 ③ `state/portfolio_YYYY-MM-DD.json`（以 DataPack 為準）
   nav = account.nav_tradable（v4.3 規定的權重分母）、cash = account.cash、
   holdings = holdings[].shares（不含應收配股）
2. 用前一天的 ③、當天實際提交的委託與官方均價「自己算一次帳」，與 DataPack 交叉核對
   （均價成交、手續費 0.1425%、賣出證交稅 0.3%）；DataPack 拿不到時改用自算結果（備援）
3. 計算 overweight_days（P-A5）：每檔股票連續超過權重上限的交易日數

對外函式：
    settle(d) -> {"ok", "missing", "files", "state", "notes"}   產出並寫出 d 日結算後的 ③
    state_from_datapack(dp) -> dict                            DataPack → ③
    simulate(prev_state, orders, official, d, ...) -> dict    自算帳務
    reconcile(state, self_state) -> list[str]                  交叉核對，回傳差異說明

DataPack 檔名（A-N39）：程式名稱 state/datapack_<trade_date>.json；找不到時也接受官方下載的原始檔名
state/DataPack_<編號>_<trade_date>.json（含瀏覽器重複下載加的「 (1)」），讀檔確認 doc_type 與 trade_date 相符才用，
有多個時取 generated_at 最新的那個。DataPack 的結算日早於要結算的日期（官方還沒結算新的一天）時不使用，
改用自算帳務並在 notes 警告，重新下載後重跑即可以 DataPack 為準覆蓋。

命令列：python ledger.py --date 2026-10-27 [--datapack 檔案路徑]
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from datetime import date, datetime, time
from pathlib import Path

import config
from trade_calendar import next_trade_date, prev_trade_date, TZ

ROOT = Path(__file__).resolve().parent


class DataPackNotReady(RuntimeError):
    """DataPack 還沒有結算資料（missing 含 prev_settlement，account 為 null），請稍後重新下載。"""


def _p(rel: str | Path) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else ROOT / p


def _d(x) -> date:
    return x if isinstance(x, date) else date.fromisoformat(str(x))


# ----------------------------------------------------------------------
# 檔案路徑
# ----------------------------------------------------------------------

def trade_date_after(d: date) -> date:
    """d 之後的第一個交易日（d 結算後要交的 D-Plan 日期）。"""
    return next_trade_date(datetime.combine(_d(d), time(20, 0), tzinfo=TZ))


def datapack_path(trade_date: date) -> Path:
    """DataPack 存檔位置；檔名日期 = DataPack 的 trade_date（要繳交的那一天）。"""
    return _p(config.DATAPACK_PATTERN.format(trade_date=_d(trade_date).isoformat()))


def _gen_key(dp: dict) -> datetime:
    try:
        g = datetime.fromisoformat(str(dp.get("generated_at")).replace("Z", "+00:00"))
        return g if g.tzinfo else g.replace(tzinfo=TZ)
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=TZ)


def find_datapack(trade_date: date, notes: list[str] | None = None) -> Path:
    """找 trade_date 的 DataPack（A-N39）：先找 config.DATAPACK_PATTERN；沒有就找同一個資料夾裡官方原始檔名
    DataPack_<編號>_<日期>.json（不分大小寫、可含瀏覽器重複下載加的「 (1)」；datapack_<日期>.old.json 等其他檔名不算），讀檔確認 doc_type == "DataPack" 且 trade_date 相符，
    多個時取 generated_at 最新的。都沒有時回傳 config.DATAPACK_PATTERN 的路徑（不存在）。"""
    notes = notes if notes is not None else []
    p = datapack_path(trade_date)
    if p.exists():
        return p
    td = _d(trade_date).isoformat()
    pat = re.compile(rf"^datapack_[^_\s]+_{re.escape(td)}(\s*\(\d+\))?\.json$", re.I)   # B-N35：只認官方檔名（含「 (1)」），datapack_<日期>.old.json 等不算
    cands = []
    for q in sorted(p.parent.glob("*.json")) if p.parent.exists() else []:
        if q == p or not pat.match(q.name):
            continue
        try:
            j = load_json(q)
        except (OSError, ValueError) as e:
            notes.append(f"略過 {q.name}：無法讀取（{str(e)[:80]}）")
            continue
        if not isinstance(j, dict) or j.get("doc_type") != "DataPack" or str(j.get("trade_date")) != td:
            notes.append(f"略過 {q.name}：doc_type 或 trade_date 不是 DataPack {td}")
            continue
        cands.append((_gen_key(j), q.stat().st_mtime, q))
    if not cands:
        return p
    cands.sort(key=lambda x: (x[0], x[1]))
    best = cands[-1][2]
    more = f"（共 {len(cands)} 個，取 generated_at 最新）" if len(cands) > 1 else ""
    notes.append(f"使用官方檔名的 DataPack：{best.name}{more}")
    return best


def state_path(d: date) -> Path:
    return _p(config.STATE_DIR) / f"portfolio_{_d(d).isoformat()}.json"


def load_json(path: str | Path):
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def load_state(d: date) -> dict | None:
    p = state_path(d)
    return load_json(p) if p.exists() else None


def load_official(d: date) -> dict[str, dict] | None:
    """讀介面 ② 官方價量，回傳 {代號: {close, vwap}}；vwap 空白（無成交）為 None。"""
    p = _p(config.OFFICIAL_DIR) / f"{_d(d).isoformat()}.csv"
    if not p.exists():
        return None
    out = {}
    with open(p, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            out[r["code"].strip()] = {
                "close": float(r["close"]) if r["close"] else None,
                "vwap": float(r["vwap"]) if r.get("vwap") else None,
            }
    return out


def load_submitted_orders(d: date) -> list[dict] | None:
    """讀 d 日實際提交的 D-Plan 的 orders。

    優先讀介面 ⑤ logs/submissions.csv：d 日最後一列狀態不是 rejected 的檔案（A-N16）；
    ⑤ 不存在或沒有 d 日的紀錄時，退回讀 output/ 下檔名以 _YYYY-MM-DD.json 結尾的最新一份。
    """
    sub = _p(config.SUBMISSIONS_PATH)
    if sub.exists():
        with open(sub, encoding="utf-8-sig", newline="") as f:
            rows = [r for r in csv.DictReader(f)
                    if r.get("trade_date") == _d(d).isoformat() and r.get("status") != "rejected"]
        for r in reversed(rows):
            p = _p(r["file"])
            if p.exists():
                return load_json(p).get("orders", [])
    files = sorted(_p(config.OUTPUT_DIR).glob(f"*_{_d(d).isoformat()}.json"), key=lambda p: p.stat().st_mtime)
    if not files:
        return None
    return load_json(files[-1]).get("orders", [])


# ----------------------------------------------------------------------
# 1. DataPack → 介面 ③
# ----------------------------------------------------------------------

def state_from_datapack(dp: dict) -> dict:
    """把 DataPack 轉成介面 ③（P-A12）。結算資料還沒產生時 raise DataPackNotReady。"""
    if dp.get("doc_type") != "DataPack":
        raise ValueError(f"不是 DataPack 檔案（doc_type = {dp.get('doc_type')!r}）")
    missing = list(dp.get("missing") or [])
    acct = dp.get("account")
    if "prev_settlement" in missing or acct is None or dp.get("holdings") is None:
        raise DataPackNotReady(
            f"DataPack（trade_date {dp.get('trade_date')}）尚無前一交易日的結算資料"
            f"（missing = {missing}），請於結算產生後重新下載")

    trade_date = _d(dp["trade_date"])
    # as_of_date 為 null 且有 account：第一個交易日，account 是真值（全現金）
    as_of = _d(dp["as_of_date"]) if dp.get("as_of_date") else prev_trade_date(trade_date)

    holdings, receivable, close = {}, {}, {}
    for h in dp["holdings"]:
        code = str(h["code"]).strip()
        if int(h.get("shares") or 0) > 0:
            holdings[code] = int(h["shares"])
        if int(h.get("receivable_shares") or 0) > 0:
            receivable[code] = int(h["receivable_shares"])
        if h.get("close_price") is not None:
            close[code] = float(h["close_price"])

    pdo = dp.get("prev_day_orders") or {}
    comp = dp.get("compliance") or {}
    return {
        "as_of": as_of.isoformat(),
        "nav": float(acct["nav_tradable"]),
        "cash": float(acct["cash"]),
        "holdings": dict(sorted(holdings.items())),
        "reconciled": True,                       # DataPack 即主辦方後台的結算結果
        "source": "datapack",
        "trade_date": trade_date.isoformat(),
        "prev_outcome": pdo.get("outcome"),
        "excluded_codes": list(pdo.get("excluded_codes") or []),
        "void_reasons": list(pdo.get("void_reasons") or []),
        "receivable_shares": dict(sorted(receivable.items())),
        "violations": int(comp.get("violations") or 0),
        "notices": int(comp.get("notices") or 0),
        "missing": missing,
        "close": dict(sorted(close.items())),
    }


# ----------------------------------------------------------------------
# 2. 自算帳務（交叉核對與備援）
# ----------------------------------------------------------------------

def fill_orders(prev_state: dict, orders: list[dict], official: dict[str, dict],
                outcome: str = "executed", excluded: list[str] | tuple = ()) -> tuple[dict, float, list[dict], list[str]]:
    """以 T 日均價成交委託，回傳（成交後持股, 成交後現金, 成交明細, 未成交說明）。

    outcome 為 none／voided 時整批不成交；excluded 為主辦方排除的代號；當日無均價的股票不成交。
    """
    holdings = {k: int(v) for k, v in prev_state.get("holdings", {}).items()}
    cash = float(prev_state["cash"])
    fills, skipped = [], []
    if outcome in ("none", "voided"):
        return holdings, cash, fills, [f"前一交易日委託結果為 {outcome}，全部未成交"] if orders else []
    for o in orders:
        tk, n, side = str(o["ticker"]), int(o["shares"]), o["side"]
        vwap = (official.get(tk) or {}).get("vwap")
        if tk in excluded or vwap is None:
            skipped.append(f"{tk} {side} {n:,} 股未成交（{'主辦方排除' if tk in excluded else '當日無成交均價'}）")
            continue
        amount = n * vwap
        fee = amount * config.FEE_RATE
        tax = amount * config.SELL_TAX_RATE if side == "SELL" else 0.0
        if side == "BUY":
            holdings[tk] = holdings.get(tk, 0) + n
            cash -= amount + fee
        else:
            holdings[tk] = holdings.get(tk, 0) - n
            cash += amount - fee - tax
        fills.append({"ticker": tk, "side": side, "shares": n, "price": vwap,
                      "amount": amount, "fee": fee, "tax": tax})
    holdings = {k: v for k, v in holdings.items() if v > 0}
    return holdings, cash, fills, skipped


def simulate(prev_state: dict, orders: list[dict], official: dict[str, dict], d: date,
             outcome: str = "executed", excluded: list[str] | tuple = ()) -> dict:
    """自算 d 日結算後的 ③：均價成交、扣費用，再以 d 日收盤價計算淨值。"""
    holdings, cash, fills, skipped = fill_orders(prev_state, orders, official, outcome, excluded)
    close = {}
    missing_close = []
    for tk in holdings:
        c = (official.get(tk) or {}).get("close")
        if c is None:
            missing_close.append(tk)
        else:
            close[tk] = c
    nav = cash + sum(n * close.get(tk, 0.0) for tk, n in holdings.items())   # 無收盤價以 0 計（同主辦方）
    return {
        "as_of": _d(d).isoformat(),
        "nav": nav,
        "cash": cash,
        "holdings": dict(sorted(holdings.items())),
        "reconciled": False,
        "source": "self",
        "fills": fills,
        "skipped": skipped,
        "missing_close": missing_close,
        "close": dict(sorted(close.items())),
    }


def reconcile(state: dict, self_state: dict, cash_tol: float | None = None) -> list[str]:
    """比對 DataPack 與自算帳務；持股必須完全一致，現金與淨值差異在容差內。"""
    tol = config.RECONCILE_CASH_TOL if cash_tol is None else cash_tol
    diffs = []
    a, b = state.get("holdings", {}), self_state.get("holdings", {})
    for tk in sorted(set(a) | set(b)):
        if int(a.get(tk, 0)) != int(b.get(tk, 0)):
            diffs.append(f"{tk} 持股不一致：DataPack {int(a.get(tk, 0)):,} 股，自算 {int(b.get(tk, 0)):,} 股")
    for key, name in (("cash", "現金"), ("nav", "淨值")):
        gap = float(state[key]) - float(self_state[key])
        if abs(gap) > tol:
            diffs.append(f"{name}差 {gap:,.0f} 元（DataPack {float(state[key]):,.0f}，自算 {float(self_state[key]):,.0f}；容差 {tol:,.0f}）")
    return diffs


# ----------------------------------------------------------------------
# 3. overweight_days（P-A5）
# ----------------------------------------------------------------------

def compute_overweight_days(state: dict, prev_state: dict | None) -> dict[str, int]:
    """每檔股票連續超過 weight_cap 的交易日數（含今天）；沒超限的不列出。

    權重 = 股數 × 當日收盤價 ÷ nav（nav 為 nav_tradable）。check_numbers 依此判斷 5 日寬限。
    """
    prev = (prev_state or {}).get("overweight_days", {}) or {}
    nav = float(state["nav"])
    close = state.get("close", {})
    out = {}
    for tk, n in state.get("holdings", {}).items():
        c = close.get(tk)
        if c is None or nav <= 0:
            continue
        if n * c / nav > config.weight_cap(tk):
            out[tk] = int(prev.get(tk, 0)) + 1
    return dict(sorted(out.items()))


# ----------------------------------------------------------------------
# 4. 每日結算（P-A2）
# ----------------------------------------------------------------------

def settle(d: date, datapack: str | Path | dict | None = None, write: bool = True) -> dict:
    """產出 d 日結算後的介面 ③ 並寫出 state/portfolio_d.json。

    d：結算日（= 下一份 D-Plan 的 T-1）。DataPack 預設讀 state/datapack_<d 之後的交易日>.json。
    以 DataPack 為準；有前一天的 ③、d 日官方價量與 d 日提交的委託時，自算一次並交叉核對。
    DataPack 不存在時改用自算帳務（reconciled = false）。兩者都做不到時 raise。

    回傳 {"ok", "missing", "files", "state", "notes"}；ok = 以 DataPack 產出且核對無差異。
    """
    d = _d(d)
    notes, missing = [], []
    prev_d = prev_trade_date(d)
    prev_state = load_state(prev_d)
    official = load_official(d)
    orders = load_submitted_orders(d)

    # 讀 DataPack
    dp = None
    if isinstance(datapack, dict):
        dp = datapack
    else:
        path = Path(datapack) if datapack else find_datapack(trade_date_after(d), notes)
        if path.exists():
            dp = load_json(path)
        else:
            missing.append("datapack")
            notes.append(f"找不到 DataPack：{path}")

    self_state = None
    if prev_state is not None and official is not None:
        outcome = (dp or {}).get("prev_day_orders", {}).get("outcome", "executed")
        excluded = (dp or {}).get("prev_day_orders", {}).get("excluded_codes", [])
        if outcome == "unknown":
            notes.append("DataPack 的前日委託結果為 unknown，自算帳務假設全部成交")
        self_state = simulate(prev_state, orders or [], official, d, outcome, excluded)
        if orders is None:
            notes.append(f"output/ 沒有 {d} 的 D-Plan，自算帳務假設當日無委託")
        notes += self_state["skipped"]
    else:
        if prev_state is None:
            missing.append(f"portfolio_{prev_d}")
        if official is None:
            missing.append(f"official_{d}")

    dp_state = None
    if dp is not None:
        dp_state = state_from_datapack(dp)       # DataPackNotReady 直接往外丟
        if dp_state["as_of"] < d.isoformat() and self_state is not None:
            # A-N39：官方還沒結算 d（DataPack 落後）→ 不用這份，改用自算帳務；重新下載後重跑即可覆蓋
            missing.append("datapack")
            notes.append(f"DataPack 落後：結算日是 {dp_state['as_of']}，不是要結算的 {d}；暫用自算帳務"
                         f"（reconciled = false），請稍後重新下載 DataPack 後重跑")
            dp_state = None
        elif dp_state["as_of"] < d.isoformat():
            raise DataPackNotReady(f"DataPack 落後：結算日是 {dp_state['as_of']}，不是要結算的 {d}"
                                   f"（官方尚未結算），請稍後重新下載")
        elif dp_state["as_of"] != d.isoformat():
            raise ValueError(f"DataPack 的結算日是 {dp_state['as_of']}，不是要結算的 {d}")

    if dp_state is not None:
        state = dp_state
        if self_state is not None:
            diffs = reconcile(state, self_state)
            state["self_check"] = {"ok": not diffs, "diffs": diffs}
            notes += [f"核對差異：{x}" for x in diffs]
        else:
            notes.append("缺少前一天的帳務或當日官方價量，無法自算核對")
    elif self_state is not None:
        state = {k: v for k, v in self_state.items() if k not in ("skipped",)}
        if not any(n.startswith("DataPack 落後") for n in notes):
            notes.append("DataPack 不存在，暫用自算帳務（reconciled = false）；下載 DataPack 後請重跑")
    else:
        raise FileNotFoundError(f"無法結算 {d}：沒有 DataPack，也缺少自算所需的資料（{', '.join(missing)}）")

    state["overweight_days"] = compute_overweight_days(state, prev_state)
    for tk, n in state["overweight_days"].items():
        notes.append(f"{tk} 權重已連續 {n} 個交易日超過上限"
                     + ("，須在今天減碼" if n >= config.OVERWEIGHT_GRACE_DAYS else ""))
    if state.get("violations"):
        notes.append(f"DataPack 違規天數累計 {state['violations']} 天")

    files = []
    if write:
        p = state_path(d)
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        files.append(str(p))

    ok = state.get("source") == "datapack" and state.get("self_check", {"ok": True})["ok"]
    return {"ok": bool(ok), "missing": missing, "files": files, "state": state, "notes": notes}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="每日帳務結算（B4）")
    ap.add_argument("--date", required=True, help="結算日 YYYY-MM-DD（下一份 D-Plan 的 T-1）")
    ap.add_argument("--datapack", help="DataPack 檔案路徑；預設 state/datapack_<下一個交易日>.json，"
                                       "沒有時找官方檔名 state/DataPack_*_<下一個交易日>.json")
    args = ap.parse_args(argv)
    try:
        res = settle(_d(args.date), args.datapack)
    except Exception as e:
        print(f"失敗：{e}")
        return 1
    s = res["state"]
    print(f"{s['as_of']} 結算（來源 {s['source']}）：淨值 {s['nav']:,.0f}、現金 {s['cash']:,.0f}"
          f"（{s['cash'] / s['nav']:.2%}）、持股 {len(s['holdings'])} 檔 → {res['files'][0] if res['files'] else '未寫檔'}")
    for n in res["notes"]:
        print("  -", n)
    return 0 if res["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
