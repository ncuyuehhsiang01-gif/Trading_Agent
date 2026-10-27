"""A10'：出場與每週調整（選股設計 v2.3 B8、B9；問卷 v3 U9–U12、U16、U17；W2–W4 暫定）。

每天（晚上版，用 T-1 收盤後的資料）：
1. 更新持股紀錄 state/strategy_<d>.json：新進場的股票記進場日與買進價（進場當天官方成交均價；
   加碼後加權平均）、進場後最高收盤、停損、連續收在 MA20 之下的天數、持有計時起點；除權息日依 ref_price ÷ prev_close 調整（B12）。
2. 停損：T-1 收盤 ≤ max(初始停損, 移動停損) → SELL_ALL；初始停損 = max(買進價 × (1 − 8%), 買進價 − 2.5 × ATR14)（W2）；
   移動停損 = max(昨日移動停損, 最高收盤 − 2.0 × ATR14)。
3. 籌碼分數 < −20 → SELL_ALL（U10）。
4. 連續 2 日收盤跌破 MA20 → SELL_ALL（W3；只適用買進時為 A、B 層的持股，`exits.ma20_break_tiers`，策略組 10/27）。
5. 持有滿 N 個交易日（`exits.max_hold_days`；W4 策略組不採用 → null 不檢查）：仍是主力子產業前 4 名或全池最佳 → 重新計時；否則 SELL_ALL。
6. MOPS 重大負面 → SELL_ALL。
7. 個股漲價超過上限（10%）→ 隔日 TRIM 回上限（C9）。

每週最後一個交易日的晚上（結果用於下一個交易日，C8）：
8. 依產業動能重排子產業：前 6 名正常；第 7–10 名 → 該子產業持股 × 0.5；跌出前 10 名或連續 2 週跌出前 6 名 → 0（U9、U17）；
   當週 > 50% 持股觸及停損 → × 0.5；> 70% → 0（C7）；新進前 6 名 → 由 A9 建倉。
9. 留在前 6 名的子產業：持股分數落到子產業第 5 名以後才換股（C5）；不再是全池最佳、也不在前 4 名的「最佳」持股 → 賣出（U16）。
10. 不在 industry_map.csv 的持股（例如保底版舊持股）→ 出清（B1）。

舊角色 trend／rebound 一律視為 main（v3.0 的持股紀錄可直接沿用）。預警換股與超跌反彈已移除（v2.2）。
這裡只決定「賣、減碼、續抱」與本週的主力子產業；買進、補位與每週權重調整交給 allocation.allocate。
ATR 一律用「特徵的 ATR% × 官方收盤價」換成元，與官方價同一尺度。
"""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import config
import trade_calendar as tc

ROOT = Path(__file__).resolve().parent
LEGACY_ROLES = {"trend": "main", "rebound": "main"}     # v3.0 的角色 → v3.2


def _p(rel) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else ROOT / p


# ----------------------------------------------------------------------
# 持股紀錄 state/strategy_<d>.json
# ----------------------------------------------------------------------

def strategy_path(d: date) -> Path:
    return _p(config.STATE_DIR) / f"strategy_{d.isoformat()}.json"


def load_strategy(before: date) -> dict:
    """state/ 中日期早於 before 的最新一份持股紀錄；沒有就回傳空紀錄。"""
    best = None
    for p in _p(config.STATE_DIR).glob("strategy_*.json"):
        try:
            d = date.fromisoformat(p.stem.split("_", 1)[1])
        except ValueError:
            continue
        if d < before and (best is None or d > best[0]):
            best = (d, p)
    if best is None:
        return {"as_of": None, "positions": {}, "weekly": {}}
    with open(best[1], encoding="utf-8-sig") as f:
        return json.load(f)


def save_strategy(st: dict) -> str:
    p = strategy_path(date.fromisoformat(st["as_of"]))
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    return str(p)


def load_official(d: date) -> dict[str, dict]:
    p = _p(config.OFFICIAL_DIR) / f"{d.isoformat()}.csv"
    if not p.exists():
        return {}
    out = {}
    with open(p, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            def num(k):
                try:
                    return float(r.get(k) or "nan") if (r.get(k) or "").strip() else None
                except ValueError:
                    return None
            out[r["code"].strip()] = {"close": num("close"), "vwap": num("vwap")}
    return out


def load_corp_actions(d: date) -> dict[str, dict]:
    """B12 除權息事件（data/corp_actions/<d>.csv，B-N24 格式）中 ex_date = d 者；檔案不存在回傳空 dict。"""
    p = _p("data/corp_actions") / f"{d.isoformat()}.csv"
    if not p.exists():
        return {}
    out = {}
    with open(p, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if (r.get("ex_date") or "").strip() == d.isoformat():
                try:
                    out[r["code"].strip()] = {"ratio": float(r["ref_price"]) / float(r["prev_close"])}
                except (KeyError, ValueError, ZeroDivisionError):
                    continue
    return out


def update_positions(prev: dict, state: dict, d: date, official: dict[str, dict], atr_pct: dict[str, float | None],
                     roles: dict[str, str] | None, subs: dict[str, str], P,
                     corp: dict[str, dict] | None = None, below_ma20: dict[str, bool] | None = None) -> dict:
    """依 d 日結算後的 ③ 更新持股紀錄。roles = d 日執行的 D-Plan 對每檔的角色（main／best／main+best／fill；沒有則沿用）；
    below_ma20 = d 日收盤是否低於 MA20（特徵 ma20_gap < 0）。"""
    X = P.strategy["exits"]
    holdings = {str(c): int(s) for c, s in (state.get("holdings") or {}).items() if int(s) > 0}
    old = prev.get("positions") or {}
    corp = corp or {}
    pos: dict[str, dict] = {}
    for c, n in holdings.items():
        o = dict(old.get(c) or {})
        px = official.get(c) or {}
        close, vwap = px.get("close"), px.get("vwap") or px.get("close")
        if not o:                                     # 新進場：買進價 = 進場當天官方成交均價
            o = {"entry_date": d.isoformat(), "entry_price": vwap, "shares": n, "high_close": close,
                 "trail_stop": None, "role": (roles or {}).get(c, "main"), "sub_industry": subs.get(c, ""),
                 "hold_start": d.isoformat()}
        else:
            if c in corp:                             # 除權息：最高收盤、買進價與移動停損依參考價比例調整
                k = corp[c]["ratio"]
                for key in ("high_close", "entry_price", "trail_stop"):
                    if o.get(key) is not None:
                        o[key] = o[key] * k
                o["corp_adjusted"] = d.isoformat()
            if n > o.get("shares", 0) and vwap:       # 加碼：加權平均成本（C2）
                add = n - o["shares"]
                o["entry_price"] = (o["entry_price"] * o["shares"] + vwap * add) / n
            o["shares"] = n
            if close is not None:
                o["high_close"] = max(o.get("high_close") or close, close)
            if roles and c in roles:
                o["role"] = roles[c]
        o["role"] = LEGACY_ROLES.get(o.get("role"), o.get("role") or "main")
        o.setdefault("hold_start", o.get("entry_date") or d.isoformat())
        if below_ma20 is not None and c in below_ma20:
            o["below_ma20_days"] = (o.get("below_ma20_days") or 0) + 1 if below_ma20[c] else 0
        atr = (atr_pct.get(c) or 0) * close if close else None
        if atr and o.get("high_close") is not None:
            t = o["high_close"] - X["trail_k"] * atr
            o["trail_stop"] = max(o.get("trail_stop") or t, t)
        if atr and o.get("entry_price"):
            o["init_stop"] = max(o["entry_price"] * (1 - X["fixed_stop_pct"]), o["entry_price"] - X["stop_k"] * atr)
        o["stop"] = max(x for x in (o.get("init_stop"), o.get("trail_stop")) if x is not None) \
            if (o.get("init_stop") is not None or o.get("trail_stop") is not None) else None
        o["last_close"] = close
        pos[c] = o
    return {"as_of": d.isoformat(), "positions": pos, "weekly": dict(prev.get("weekly") or {})}


# ----------------------------------------------------------------------
# 每日出場
# ----------------------------------------------------------------------

@dataclass
class ExitPlan:
    sells: dict[str, str] = field(default_factory=dict)        # 代號 → 理由
    trims: dict[str, tuple[float, str]] = field(default_factory=dict)   # 代號 → (目標權重, 理由)
    keep: set[str] = field(default_factory=set)
    warnings: dict[str, str] = field(default_factory=dict)     # 預警但沒有換
    industries: list[str] | None = None                         # 本週主力子產業（每週調整日才重排）
    demoted: dict[str, float] = field(default_factory=dict)     # 子產業 → 權重倍數（0.5 或 0）
    weekly: bool = False
    notes: list[str] = field(default_factory=list)


def is_week_end(d: date) -> bool:
    """d 是否為該週最後一個交易日（下一個交易日在下週，C8）。"""
    nxt = tc._step(d, +1)
    return nxt.isocalendar()[:2] != d.isocalendar()[:2]


def trade_days_between(a: date, b: date, limit: int = 400) -> int:
    """a 之後到 b（含）的交易日數；a ≥ b 回傳 0。"""
    n, cur = 0, a
    while cur < b and n < limit:
        cur = tc._step(cur, +1)
        n += 1
    return n


def in_top(c: str, scores: dict, P, main_subs) -> bool:
    """c 是否仍是主力子產業內 AIMomentumScore 前 4 名（只比較有分層的股票與 c 自己）。"""
    st = scores["stocks"]
    s = st.get(c)
    if not s or s["sub_industry"] not in (main_subs or ()):
        return False
    ranked = sorted((d for d, x in st.items() if x["sub_industry"] == s["sub_industry"] and (x.get("tier") or d == c)),
                    key=lambda d: (-(st[d]["ai_momentum"] or 0), d))
    return c in ranked[:P.strategy["holdings"]["per_industry"]]


def daily_exits(positions: dict, scores: dict, state: dict, prev_close: dict[str, float], P,
                mops: dict[str, str] | None = None, *, d: date | None = None, main_subs=None,
                best=None) -> ExitPlan:
    """每日出場。d = T-1（持有天數用；None 則不檢查 20 日到期）；main_subs／best = 本週主力子產業與全池最佳。"""
    X, W = P.strategy["exits"], P.strategy["weights"]
    st = scores["stocks"]
    nav = float(state["nav"])
    plan = ExitPlan()
    holdings = {str(c): int(s) for c, s in (state.get("holdings") or {}).items() if int(s) > 0}
    mops = mops or scores.get("mops_negative") or {}
    for c in sorted(holdings):
        o = positions.get(c) or {}
        close = prev_close.get(c)
        stop = o.get("stop")
        if c in mops:
            plan.sells[c] = f"MOPS 重大負面：{mops[c]}"
            continue
        if stop is not None and close is not None and close <= stop:
            plan.sells[c] = (f"停損：T-1 收盤 {close:g} ≤ 停損價 {stop:.2f}（初始 {o.get('init_stop') or 0:.2f}、"
                             f"移動 {o.get('trail_stop') or 0:.2f}）")
            continue
        chs = ((st.get(c) or {}).get("chips") or {}).get("score")
        if chs is not None and chs < X["chips_exit_max"]:
            plan.sells[c] = f"籌碼轉弱：籌碼分數 {chs:g} < {X['chips_exit_max']:g}（U10）"
            continue
        nb = o.get("below_ma20_days") or 0
        mt = X.get("ma20_break_tiers")
        if nb >= X["ma20_break_days"] and (mt is None or o.get("tier") in mt):
            plan.sells[c] = f"連續 {nb} 日收盤跌破 MA20（W3；{o.get('tier')} 層持股）"
            continue
        if d is not None and X.get("max_hold_days") and o.get("hold_start"):
            try:
                hs = date.fromisoformat(o["hold_start"])
            except ValueError:
                hs = None
            if hs is not None and trade_days_between(hs, d) >= X["max_hold_days"]:
                if c in (best or ()) or in_top(c, scores, P, main_subs):
                    o["hold_start"] = d.isoformat()
                    plan.notes.append(f"{c} 持有滿 {X['max_hold_days']} 個交易日，仍為主力子產業前 4 名或全池最佳 → 重新計時（W4）")
                else:
                    plan.sells[c] = (f"持有滿 {X['max_hold_days']} 個交易日，已不是主力子產業前 4 名或全池最佳 → 出場（W4 暫定）")
                    continue
        cap = float(W["stock_cap_overrides"].get(c, W["stock_cap"]))
        w = holdings[c] * (close or 0) / nav
        if w > cap:
            plan.trims[c] = (round(cap - config.FALLBACK_TRIM_BUFFER, 6), f"漲價超過本隊上限 {cap:.0%}（{w:.2%}），隔日減回（C9）")
    plan.keep = {c for c in holdings if c not in plan.sells}
    return plan


# ----------------------------------------------------------------------
# 每週調整（B9）
# ----------------------------------------------------------------------

def weekly_adjust(plan: ExitPlan, positions: dict, scores: dict, state: dict, weekly_prev: dict, P,
                  selected: list[str], industry_map: dict, best: list[str] | None = None) -> dict:
    """更新 plan（賣出、降碼、主力子產業），回傳新的 weekly 紀錄。selected = 本週依 A9 規則選出的主力子產業。"""
    D = P.strategy["industry"]["demote"]
    st = scores["stocks"]
    holdings = {str(c): int(s) for c, s in (state.get("holdings") or {}).items() if int(s) > 0}
    nav = float(state["nav"])
    plan.weekly = True
    plan.industries = list(selected)
    rank = {it["sub_industry"]: it["rank"] for it in scores["industries"]}
    out_weeks = dict(weekly_prev.get("out_weeks") or {})
    stops = dict(weekly_prev.get("week_stops") or {})
    held_subs = {}
    for c in holdings:
        sub = (industry_map.get(c) or {}).get("sub_industry")
        if not sub:
            plan.sells.setdefault(c, "不在 AI 供應鏈 103 檔（industry_map.csv），每週調整日出清（B1）")
            continue
        held_subs.setdefault(sub, []).append(c)
    for sub, cs in held_subs.items():
        live = [c for c in cs if c not in plan.sells]
        hit = len(set(stops.get(sub, [])) | {c for c in cs if plan.sells.get(c, "").startswith("停損")})
        ratio = hit / max(1, len(cs))
        factor = 1.0
        if sub not in selected and rank.get(sub, 99) > D["rank_cutoff"]:
            out_weeks[sub] = out_weeks.get(sub, 0) + 1
            far = rank.get(sub, 99) > D["half_until_rank"]
            factor = 0.0 if far or out_weeks[sub] >= D["weeks_to_zero"] else D["first_cut"]
            why = (f"跌出前 {D['half_until_rank']} 名" if far else
                   f"連續 {out_weeks[sub]} 週跌出前 {D['rank_cutoff']} 名")
            plan.notes.append(f"{sub} 第 {rank.get(sub)} 名、{why} → 權重 ×{factor:g}（U9）")
        else:
            out_weeks.pop(sub, None)
        if ratio > D["stop_ratio_zero"]:
            factor = 0.0
            plan.notes.append(f"{sub} 本週 {ratio:.0%} 持股觸及停損（> {D['stop_ratio_zero']:.0%}）→ 降為 0")
        elif ratio > D["stop_ratio_half"]:
            factor = min(factor, D["first_cut"])
            plan.notes.append(f"{sub} 本週 {ratio:.0%} 持股觸及停損（> {D['stop_ratio_half']:.0%}）→ 降 50%")
        if factor < 1.0:
            plan.demoted[sub] = factor
            for c in live:
                if factor == 0.0:
                    plan.sells[c] = f"子產業 {sub} 降為 0（每週調整）"
                else:
                    w = holdings[c] * (positions.get(c, {}).get("last_close") or 0) / nav
                    plan.trims[c] = (round(w * factor, 6), f"子產業 {sub} 降碼 50%（每週調整）")
        elif sub in selected:
            # 留在前 6 名：分數落到子產業第 5 名以後才換（C5）
            ranked = sorted((d for d, s in st.items() if s["sub_industry"] == sub),
                            key=lambda d: -(st[d]["ai_momentum"] or 0))
            for c in live:
                role = positions.get(c, {}).get("role")
                if role in ("best", "fill"):
                    continue
                if c in ranked and ranked.index(c) >= P.strategy["holdings"]["per_industry"]:
                    plan.sells[c] = f"每週調整：{c} 在 {sub} 的 AIMomentumScore 排第 {ranked.index(c) + 1} 名（第 5 名以後換股，C5）"
    # 全池最佳每週重選（U16）：舊的「最佳」持股不再是最佳、也不在主力子產業前 4 名 → 賣出
    if best is not None:
        for c in holdings:
            role = (positions.get(c) or {}).get("role")
            if role == "best" and c not in plan.sells and c not in best and not in_top(c, scores, P, selected):
                plan.sells[c] = f"每週調整：{c} 不再是全池最佳 {P.strategy['holdings']['best_n']} 檔，也不在主力子產業前 4 名（U16）"
    plan.keep = {c for c in holdings if c not in plan.sells}
    for c in list(plan.trims):
        if c in plan.sells:
            plan.trims.pop(c)
    return {"date": scores["date"], "selected": list(selected), "out_weeks": out_weeks, "week_stops": {},
            "best": list(best or [])}


def record_stops(weekly: dict, plan: ExitPlan, positions: dict) -> dict:
    """把當天停損出場的代號記進本週紀錄（C7：停損比例以當週計）。"""
    ws = dict(weekly.get("week_stops") or {})
    for c, why in plan.sells.items():
        if why.startswith("停損"):
            sub = (positions.get(c) or {}).get("sub_industry", "")
            ws.setdefault(sub, [])
            if c not in ws[sub]:
                ws[sub].append(c)
    return {**weekly, "week_stops": ws}
