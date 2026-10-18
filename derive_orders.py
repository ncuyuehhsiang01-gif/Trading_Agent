"""B3：決策 → 委託換算與數字檢查（介面 ④，A 呼叫、B 提供）。

格式與檢查項目以 contracts.md ④ 為準：
    derive_orders(decisions, state, prev_close) -> list[dict]   官方公式換算委託
    project(state, orders, prev_close) -> dict                   委託後試算（T-1 收盤價、不含費用）
    check_numbers(dplan, state, prev_close) -> list[str]         數字類檢查，回傳錯誤訊息

state：介面 ③ 帳務狀態（nav、cash、holdings）；prev_close：{代號: T-1 收盤價}（介面 ②）。
錯誤訊息寫成 LLM 看得懂的句子，A 會直接交給 LLM 重寫。
"""
from __future__ import annotations

import csv
import math
from functools import lru_cache
from pathlib import Path

import config

_ROOT = Path(__file__).resolve().parent
_SELL_ACTIONS = {"TRIM", "SELL_ALL"}
_BUY_ACTIONS = {"BUY", "ADD"}


def _fmt(x: float) -> str:
    """金額加千分位：2650000 → 2,650,000。"""
    return f"{x:,.0f}"


def _pct(x: float) -> str:
    return f"{x * 100:.2f}%"


@lru_cache(maxsize=None)
def _universe(path: str) -> frozenset:
    p = Path(path)
    p = p if p.is_absolute() else _ROOT / p
    with open(p, encoding="utf-8-sig", newline="") as f:
        return frozenset(r["code"].strip() for r in csv.DictReader(f))


# ----------------------------------------------------------------------
# 1. 官方公式換算
# ----------------------------------------------------------------------

def target_shares(target_weight: float, nav: float, close: float) -> int:
    """目標股數 = floor(target_weight × 前日淨值 ÷ 前日收盤價 ÷ 1000) × 1000。

    計算順序照官方文件逐字（先乘再依序除），浮點誤差才會與主辦方一致。
    """
    lot = config.LOT_SIZE
    return math.floor(target_weight * nav / close / lot) * lot


def derive_orders(decisions: list[dict], state: dict, prev_close: dict[str, float]) -> list[dict]:
    """依官方公式把決策換算成委託；換算為 0 股的決策不產生委託。

    只讀 decision_id、ticker、action、target_weight；其他欄位忽略。
    缺少收盤價時 raise ValueError（無法換算），由 check_numbers 轉成錯誤訊息。
    """
    holdings = state.get("holdings", {})
    nav = float(state["nav"])
    orders = []
    for d in decisions:
        tk = str(d["ticker"])
        if tk not in prev_close or not prev_close[tk]:
            raise ValueError(f"{d['decision_id']}（{tk}）沒有前日收盤價，無法換算股數")
        delta = target_shares(float(d["target_weight"]), nav, float(prev_close[tk])) - int(holdings.get(tk, 0))
        if delta == 0:
            continue
        orders.append({"ticker": tk, "side": "BUY" if delta > 0 else "SELL",
                       "shares": abs(delta), "decision_ref": d["decision_id"]})
    return orders


# ----------------------------------------------------------------------
# 2. 委託後試算（官方 C12 口徑）
# ----------------------------------------------------------------------

def project(state: dict, orders: list[dict], prev_close: dict[str, float]) -> dict:
    """委託後試算：T-1 收盤價、不含手續費與證交稅。

    net_flow = 買進金額 − 賣出金額（正 = 淨買超）；cash_pct = (cash − net_flow) ÷ nav；
    weights = 委託後股數 × prev_close ÷ nav。
    """
    nav = float(state["nav"])
    after = {k: int(v) for k, v in state.get("holdings", {}).items()}
    net_flow = 0.0
    for o in orders:
        tk, n = str(o["ticker"]), int(o["shares"])
        amount = n * float(prev_close[tk])
        if o["side"] == "BUY":
            after[tk] = after.get(tk, 0) + n
            net_flow += amount
        else:
            after[tk] = after.get(tk, 0) - n
            net_flow -= amount
    after = {k: v for k, v in after.items() if v != 0}
    return {
        "cash_pct": (float(state["cash"]) - net_flow) / nav,
        "n_holdings": sum(1 for v in after.values() if v > 0),
        "weights": {k: v * float(prev_close[k]) / nav for k, v in after.items()},
        "net_flow": net_flow,
        "holdings": after,
    }


# ----------------------------------------------------------------------
# 3. 數字類檢查
# ----------------------------------------------------------------------

def _check_orders_match(dplan, expected) -> list[str]:
    """① 委託與官方公式一致（以 decision_ref 對齊）。"""
    errs = []
    exp = {o["decision_ref"]: o for o in expected}
    got = {}
    for o in dplan.get("orders", []):
        ref = o.get("decision_ref")
        if ref in got:
            errs.append(f"{ref} 對應到多筆委託；每筆決策最多只能有一筆委託")
        got[ref] = o
    for ref, e in exp.items():
        g = got.get(ref)
        if g is None:
            errs.append(f"{ref}（{e['ticker']}）依官方公式應有委託 {e['side']} {e['shares']:,} 股，但 orders 中沒有")
        elif (g.get("ticker"), g.get("side"), g.get("shares")) != (e["ticker"], e["side"], e["shares"]):
            errs.append(f"{ref}（{e['ticker']}）委託 {g.get('side')} {g.get('shares'):,} 股，"
                        f"但依官方公式應為 {e['side']} {e['shares']:,} 股")
    for ref, g in got.items():
        if ref not in exp:
            errs.append(f"委託 {g.get('ticker')} {g.get('side')} {g.get('shares')} 股（{ref}）"
                        "依官方公式換算不出這筆委託（決策不存在，或換算結果為 0 股）")
    return errs


def _check_decisions(dplan, state, prev_close) -> list[str]:
    """② 0 股決策、③ action 與持股是否相符、④ 清單外股票。"""
    errs = []
    holdings = state.get("holdings", {})
    nav = float(state["nav"])
    universe = _universe(config.UNIVERSE_PATH)
    for d in dplan.get("decisions", []):
        did, tk, act, tw = d["decision_id"], str(d["ticker"]), d["action"], float(d["target_weight"])
        if tk not in prev_close:
            continue                                  # 已在換算時回報
        cur = int(holdings.get(tk, 0))
        tgt = target_shares(tw, nav, float(prev_close[tk]))
        if act in _BUY_ACTIONS and tk not in universe:
            errs.append(f"{did}：{tk} 不在官方 150 檔標的池內，不能買進")
        if tgt == cur:
            errs.append(f"{did}（{tk}）target_weight {tw} 換算後目標 {tgt:,} 股，等於現有股數，"
                        "不會產生委託；不調整請改寫在 no_trade_decisions")
            continue
        if act == "BUY" and cur > 0:
            errs.append(f"{did}（{tk}）action 為 BUY（新建倉），但目前已持有 {cur:,} 股；加碼請用 ADD")
        elif act == "ADD" and (cur == 0 or tgt < cur):
            errs.append(f"{did}（{tk}）action 為 ADD，但{'目前未持有（新建倉請用 BUY）' if cur == 0 else f'目標 {tgt:,} 股少於現有 {cur:,} 股'}")
        elif act == "TRIM" and (cur == 0 or tgt > cur or tgt == 0):
            reason = "目前未持有" if cur == 0 else ("目標為 0 股（全數賣出請用 SELL_ALL）" if tgt == 0 else f"目標 {tgt:,} 股多於現有 {cur:,} 股")
            errs.append(f"{did}（{tk}）action 為 TRIM，但{reason}")
        elif act == "SELL_ALL" and (cur == 0 or tgt != 0):
            errs.append(f"{did}（{tk}）action 為 SELL_ALL，target_weight 應為 0，"
                        f"目前換算目標為 {tgt:,} 股（現有 {cur:,} 股）")
    return errs


def _check_oversell(dplan, state) -> list[str]:
    """⑤ 不超賣（超賣整份拒收）。"""
    holdings = state.get("holdings", {})
    errs = []
    for o in dplan.get("orders", []):
        if o.get("side") == "SELL" and int(o["shares"]) > int(holdings.get(str(o["ticker"]), 0)):
            errs.append(f"{o.get('decision_ref')}（{o['ticker']}）賣出 {int(o['shares']):,} 股，"
                        f"超過目前持有 {int(holdings.get(str(o['ticker']), 0)):,} 股（超賣會整份拒收）")
    return errs


def _check_portfolio(p, dplan, state) -> list[str]:
    """⑥ 委託後 20–30 檔、個股上限、現金 0–25%。"""
    errs = []
    n = p["n_holdings"]
    if not config.MIN_HOLDINGS <= n <= config.MAX_HOLDINGS:
        errs.append(f"委託後持股 {n} 檔，必須在 {config.MIN_HOLDINGS}–{config.MAX_HOLDINGS} 檔之間")
    bought = {str(o["ticker"]) for o in dplan.get("orders", []) if o.get("side") == "BUY"}
    over_days = state.get("overweight_days", {}) or {}
    for tk, w in sorted(p["weights"].items()):
        cap = config.weight_cap(tk)
        if w <= cap:
            continue
        if tk in bought:
            errs.append(f"{tk} 委託後權重 {_pct(w)}，超過上限 {_pct(cap)}（因加碼超限當日即警告）")
        elif int(over_days.get(tk, 0)) >= config.OVERWEIGHT_GRACE_DAYS:
            errs.append(f"{tk} 權重 {_pct(w)} 已連續 {over_days[tk]} 個交易日超過上限 {_pct(cap)}，"
                        f"超過 {config.OVERWEIGHT_GRACE_DAYS} 日寬限，今天必須減碼")
    if p["cash_pct"] < config.CASH_MIN:
        errs.append(f"委託後預估現金 {_pct(p['cash_pct'])} 為負數，現金不可為負")
    elif p["cash_pct"] >= config.CASH_MAX:
        errs.append(f"委託後預估現金 {_pct(p['cash_pct'])}，必須低於 {_pct(config.CASH_MAX)}")
    return errs


def _check_posture(p, dplan, state) -> list[str]:
    """⑦ posture 淨買賣方向、⑧ 現金區間（官方 C12）。"""
    errs = []
    posture = dplan.get("market_view", {}).get("posture", {})
    intent = posture.get("net_exposure_intent")
    nf, nav = p["net_flow"], float(state["nav"])
    tol = config.POSTURE_HOLD_TOLERANCE * nav
    if intent == "increase" and not nf > 0:
        errs.append(f"posture 宣告 increase（淨買超），但委託淨{'賣超' if nf < 0 else '買賣'} {_fmt(abs(nf))} 元")
    elif intent == "reduce" and not nf < 0:
        errs.append(f"posture 宣告 reduce（淨賣超），但委託淨買超 {_fmt(nf)} 元")
    elif intent == "hold" and abs(nf) > tol:
        errs.append(f"posture 宣告 hold，但委託淨{'買超' if nf > 0 else '賣超'} {_fmt(abs(nf))} 元，"
                    f"超過容差 {_fmt(tol)} 元（淨值的 {_pct(config.POSTURE_HOLD_TOLERANCE)}）")

    rng = posture.get("target_cash_pct_range") or []
    if len(rng) == 2:
        lo, hi = float(rng[0]), float(rng[1])
        if lo > hi:
            errs.append(f"target_cash_pct_range 的下限 {lo} 大於上限 {hi}")
        elif not lo <= p["cash_pct"] <= hi:
            errs.append(f"委託後預估現金 {_pct(p['cash_pct'])}，不在宣告的現金區間 [{_pct(lo)}, {_pct(hi)}] 內")
    return errs


def _check_funding(dplan, state, prev_close) -> list[str]:
    """⑨ funding_for：指向同日 BUY/ADD，且拿掉調度賣出後現金會跌破宣告下限（官方 C14）。"""
    decisions = {d["decision_id"]: d for d in dplan.get("decisions", [])}
    funding = [d for d in decisions.values() if d.get("funding_for")]
    if not funding:
        return []
    errs = []
    for d in funding:
        if d["action"] not in _SELL_ACTIONS:
            errs.append(f"{d['decision_id']}（{d['ticker']}）標記 funding_for，但 action 是 {d['action']}；只有 TRIM／SELL_ALL 能標記")
        for ref in d["funding_for"]:
            target = decisions.get(ref)
            if target is None or target["action"] not in _BUY_ACTIONS:
                errs.append(f"{d['decision_id']} 的 funding_for 指向 {ref}，但 {ref} 不是同日的 BUY／ADD 決策")

    rng = dplan.get("market_view", {}).get("posture", {}).get("target_cash_pct_range") or []
    if len(rng) == 2:
        refs = {d["decision_id"] for d in funding}
        rest = [o for o in dplan.get("orders", []) if o.get("decision_ref") not in refs]
        p = project(state, rest, prev_close)
        lo = float(rng[0])
        if p["cash_pct"] >= lo:
            errs.append(f"標記為資金調度的賣出（{', '.join(sorted(refs))}）拿掉後，預估現金仍有 {_pct(p['cash_pct'])}，"
                        f"不低於宣告下限 {_pct(lo)}，代表沒有資金缺口；請移除 funding_for")
    return errs


def check_numbers(dplan: dict, state: dict, prev_close: dict[str, float]) -> list[str]:
    """數字類檢查，回傳錯誤訊息清單；空清單代表通過（contracts.md ④）。

    股數與方向依官方公式換算比對；檔數、權重、現金、posture、funding_for
    用 D-Plan 實際的 orders 試算（與官方反例的口徑相同）。
    """
    errs: list[str] = []
    decisions = dplan.get("decisions", [])

    try:
        expected = derive_orders(decisions, state, prev_close)
    except ValueError as e:
        return [str(e)]
    missing_price = [str(o["ticker"]) for o in dplan.get("orders", []) if str(o["ticker"]) not in prev_close]
    if missing_price:
        return [f"委託的股票沒有前日收盤價：{', '.join(missing_price)}"]

    errs += _check_orders_match(dplan, expected)
    errs += _check_decisions(dplan, state, prev_close)
    errs += _check_oversell(dplan, state)

    p = project(state, dplan.get("orders", []), prev_close)
    errs += _check_portfolio(p, dplan, state)
    errs += _check_posture(p, dplan, state)
    errs += _check_funding(dplan, state, prev_close)
    # ⑧ Active Share（B6）：用委託後權重；沒有 ETF 持股資料時不檢查
    if config.ACTIVE_SHARE_CHECK:
        import active_share
        errs += active_share.check(p["weights"])
    return errs
