"""B14：本隊門檻檢查（介面 ④ `strategy_check.check`；P-A19）。

只檢查「比官方嚴」的 4 項；官方規則仍由 derive_orders.check_numbers 檢查。
門檻一律從 params/strategy.yaml 讀（A 維護，B 只讀）：

    1  當日有 BUY／ADD 的個股：投影權重 ≤ 個股上限       weights.stock_cap（0.10）、weights.stock_cap_overrides（2330 0.20）
    2  當日有買進的子產業：投影權重合計 ≤ 子產業上限      weights.industry_cap（0.25）；不在 industry_map.csv 的代號不計
    3  有委託時：投影現金比例 ∈ [底線, 內部上限]           cash.floor（0.03）、cash.internal_max（0.20）
    4  Active Share 最小值 ≥ 本隊內部門檻                  weights.active_share_min（0.20）；沒有 ETF 持股資料時只記 log

投影一律用 derive_orders.project(state, dplan 的 orders, prev_close)（T-1 收盤、不含費用）。
漲價造成的超限不報（只檢查當日有買進的代號與子產業，口徑同 B-N3）。
持股結構（24–30 檔、每子產業 4＋0–1）由 A9 配置保證，這裡不檢查。
呼叫位置：run_all 在 scoring／llm 決策來源通過 check_dplan 後呼叫；保底版不套用（A 決定）。
"""
from __future__ import annotations

import csv
import logging
from pathlib import Path

import config
import derive_orders as do

ROOT = Path(__file__).resolve().parent
PREFIX = "本隊門檻（strategy_check）："
log = logging.getLogger(__name__)

_cache: dict = {}


def _p(rel) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else ROOT / p


def load_thresholds(params_dir: str | Path | None = None) -> dict:
    """從 params/strategy.yaml 讀 4 項門檻。缺 key 時 raise（不自行決定數值）。"""
    import yaml

    d = Path(params_dir) if params_dir else ROOT / "params"
    with open(d / "strategy.yaml", encoding="utf-8") as f:
        s = yaml.safe_load(f)
    try:
        w, c = s["weights"], s["cash"]
        return {
            "stock_cap": float(w["stock_cap"]),
            "stock_cap_overrides": {str(k): float(v) for k, v in (w.get("stock_cap_overrides") or {}).items()},
            "industry_cap": float(w["industry_cap"]),
            "active_share_min": float(w["active_share_min"]),
            "cash_floor": float(c["floor"]),
            "cash_max": float(c["internal_max"]),
        }
    except KeyError as e:
        raise KeyError(f"params/strategy.yaml 缺少 strategy_check 需要的參數 {e}（請 A 補上）") from e


def load_industry_map(path: str | None = None) -> dict[str, str]:
    """代號 → 子產業（industry_map.csv，A 維護，B 只讀）。"""
    p = _p(path or getattr(config, "INDUSTRY_MAP_PATH", "industry_map.csv"))
    if not p.exists():
        return {}
    with open(p, encoding="utf-8-sig", newline="") as f:
        return {r["code"].strip(): (r.get("sub_industry") or "").strip() for r in csv.DictReader(f)}


def bought_codes(dplan: dict) -> set[str]:
    """當日有 BUY／ADD 的代號（決策 action 或委託 side 任一成立）。"""
    out = {str(o["ticker"]) for o in dplan.get("orders", []) if o.get("side") == "BUY"}
    out |= {str(d["ticker"]) for d in dplan.get("decisions", []) if d.get("action") in ("BUY", "ADD")}
    return out


def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def check(dplan: dict, state: dict, prev_close: dict, *, thresholds: dict | None = None,
          industry_map: dict[str, str] | None = None, holdings: dict | None = None) -> list[str]:
    """本隊比官方嚴的門檻；空清單 = 通過（P-A19）。

    thresholds、industry_map、holdings（ETF 前 15 大）可由測試傳入；省略時讀 params/、industry_map.csv、data/etf_holdings/。
    """
    th = thresholds or load_thresholds()
    imap = industry_map if industry_map is not None else load_industry_map()
    orders = dplan.get("orders", [])
    missing = sorted({str(o["ticker"]) for o in orders if str(o["ticker"]) not in prev_close})
    if missing:
        return [PREFIX + f"委託的股票沒有前日收盤價（{', '.join(missing)}），無法試算本隊門檻。"]
    held_missing = sorted(c for c, n in state.get("holdings", {}).items() if int(n) and c not in prev_close)
    if held_missing:
        return [PREFIX + f"持股沒有前日收盤價（{', '.join(held_missing)}），無法試算本隊門檻。"]

    p = do.project(state, orders, prev_close)
    wts = p["weights"]
    bought = bought_codes(dplan)
    errs: list[str] = []

    # 1 個股上限（只看當日有買進的代號）
    for code in sorted(bought):
        cap = th["stock_cap_overrides"].get(code, th["stock_cap"])
        w = wts.get(code, 0.0)
        if w > cap + 1e-12:
            errs.append(PREFIX + f"{code} 投影權重 {_pct(w)} 超過本隊上限 {_pct(cap)}（當日有買進或加碼）。")

    # 2 子產業上限（只看當日有買進的子產業）
    inds = sorted({imap[c] for c in bought if imap.get(c)})
    for ind in inds:
        total = sum(v for c, v in wts.items() if imap.get(c) == ind)
        if total > th["industry_cap"] + 1e-12:
            members = "、".join(f"{c} {_pct(v)}" for c, v in sorted(wts.items(), key=lambda kv: -kv[1])
                               if imap.get(c) == ind and v > 0)
            errs.append(PREFIX + f"子產業「{ind}」投影權重合計 {_pct(total)} 超過本隊上限 {_pct(th['industry_cap'])}"
                        f"（當日有買進；成員 {members}）。")

    # 3 現金（有委託時才檢查）
    if orders:
        cash = p["cash_pct"]
        if cash < th["cash_floor"] - 1e-12:
            errs.append(PREFIX + f"委託後投影現金 {_pct(cash)} 低於本隊底線 {_pct(th['cash_floor'])}，"
                        "請減少買進或增加賣出。")
        elif cash > th["cash_max"] + 1e-12:
            errs.append(PREFIX + f"委託後投影現金 {_pct(cash)} 高於本隊內部上限 {_pct(th['cash_max'])}，"
                        "請增加買進或減少賣出。")

    # 4 Active Share（一律檢查；沒有 ETF 持股資料時只記 log）
    import active_share
    v, etf = active_share.active_share(wts, holdings)
    if v is None:
        log.info("strategy_check：沒有主動型 ETF 持股資料，略過 Active Share 本隊門檻")
    elif v < th["active_share_min"] - 1e-12:
        errs.append(PREFIX + f"Active Share 最小值 {_pct(v)}（對 {etf}）低於本隊門檻 {_pct(th['active_share_min'])}，"
                    "請降低與該 ETF 前 15 大重疊的持股權重。")
    return errs
