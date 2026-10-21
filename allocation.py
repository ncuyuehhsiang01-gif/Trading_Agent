"""A9：配置（選股設計 v2.1 B5–B7、問卷 T2、T4、T11、T14 暫定）。

輸入 A8 的分數（scoring.score_day 的結果）與帳務 ③，決定：
1. 主力子產業（前 6 名；不足時依 T4／T14 的順序放寬）
2. 每個子產業的趨勢股（4 檔）與超跌反彈股（0–1 檔，全組合 ≤ 6）
3. 目標現金（第一天 6%；一般日 min(10%, clip(3% × 倍數, 3%, 10%) ＋ 3% × 買進金額 ÷ 淨值)）
4. 子產業預算（依產業動能分數比例或等權，單一 ≤ 25%）→ 子產業內趨勢股 80%（依 AIMomentumScore 比例）、超跌反彈股 20%
5. 個股上限 min(10%（2330 為 20%）, ATR 風險預算 0.6% ÷ (2.5 × ATR%))，超出部分溢出給同子產業、再給其他子產業
6. 整張換算（B 的 target_shares）、一張超過目標的股票移除並重新分配、剩餘預算補張
7. Active Share 預檢（內部門檻 20%）：先降 2330、再降與該 ETF 重疊最大的個股
8. 下單前現金保護（扣買進手續費後 ≥ 淨值 3%，R6）

只做「建倉／補位」的配置：要續抱哪些持股（keep）由 A10 出場與週調整決定後傳進來；
續抱的股票維持現有股數，不在這裡加減碼。所有數字由程式依 params/ 計算，不使用 LLM。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import config
import derive_orders as dor

try:
    import active_share as asx
except Exception:            # pragma: no cover
    asx = None


class InsufficientCandidates(RuntimeError):
    """依所有放寬步驟仍湊不滿官方下限 20 檔；run_all 改走保底版。"""


@dataclass
class Allocation:
    shares: dict[str, int]                       # 目標股數（含續抱）
    weights: dict[str, float]                    # 目標股數 × T-1 收盤 ÷ 淨值
    target_weight: dict[str, float]              # 給 D-Plan decisions 的 target_weight（換算後剛好等於目標股數）
    roles: dict[str, str]                        # trend／rebound／fill／kept
    industries: list[dict]                       # 入選子產業：{sub_industry, rank, score, level, budget, codes}
    cash_target: float
    projected_cash: float
    steps: list[str] = field(default_factory=list)      # 用到的放寬步驟（給 inference 寫理由）
    notes: list[str] = field(default_factory=list)
    dropped: dict[str, str] = field(default_factory=dict)


# ----------------------------------------------------------------------
# 候選池（B3、T4、T14）
# ----------------------------------------------------------------------

def _ok_at(st: dict, tech_min: float) -> bool:
    """基本資格通過，且趨勢股門檻除了「技術分」以外都通過、技術分 ≥ tech_min。"""
    if st["eligibility_fails"]:
        return False
    others = [f for f in st["trend_entry_fails"] if not f.startswith("技術分")]
    return not others and st["tech"]["score"] >= tech_min


def _ok_t14(st: dict, P) -> bool:
    """T14 暫定 ⑤：只要求基本資格、當日漲幅 ≤ 7%、沒有過熱扣分。"""
    chg = st["raw"].get("chg_1d")
    return (not st["eligibility_fails"] and chg is not None and chg <= P.strategy["entry"]["chg_1d_max"]
            and st["tech"]["overheat"] == 0)


def candidate_levels(P) -> list[tuple[str, callable]]:
    E = P.strategy["entry"]
    levels = [("門檻", lambda s: s["trend_ok"])]
    for th in E.get("tech_min_relax", []):
        levels.append((f"技術分放寬至 {th}", lambda s, th=th: _ok_at(s, th)))
    levels.append(("T14 補足", lambda s: _ok_t14(s, P)))
    return levels


def _pool(scores: dict, sub: str, pred, exclude: set) -> list[str]:
    cs = [c for c, s in scores["stocks"].items() if s["sub_industry"] == sub and c not in exclude and pred(s)]
    return sorted(cs, key=lambda c: (-(scores["stocks"][c]["ai_momentum"] or 0), c))


# ----------------------------------------------------------------------
# 選子產業與個股（B2、B4.4、B5、T4、T14）
# ----------------------------------------------------------------------

def pick(scores: dict, P, keep: set[str] | None = None, exclude: set[str] | None = None,
         min_total: int | None = None, fixed: list[str] | None = None,
         kept_roles: dict[str, str] | None = None) -> tuple[list[dict], list[str]]:
    """回傳（入選子產業清單, 用到的放寬步驟）。每個子產業：{sub_industry, rank, score, level, trend, rebound}。

    keep：續抱的持股（不重複選入）；exclude：今天不買的代號（例如 A10 剛賣出的）；
    min_total：續抱＋新選至少要幾檔（官方下限 20）；6 個子產業湊不滿時再往下加子產業。
    fixed：本週已決定的主力子產業（非每週調整日由 A10 傳入）；只在這些子產業補空位。
    kept_roles：續抱持股的角色（trend／fill／rebound），用來算每個子產業還有幾個空位。"""
    I, H, R = P.strategy["industry"], P.strategy["holdings"], P.strategy["rebound"]
    keep = set(keep or ()) | set(exclude or ())
    n_main, per = I["n_main"], H["trend_per_industry"]
    lim = I["max_rank_search"]
    ranked = [it for it in scores["industries"] if it["score"] is not None]
    levels = candidate_levels(P)
    chosen: dict[str, dict] = {}
    steps: list[str] = []
    kept_roles = kept_roles or {}
    sub_of = {c: s["sub_industry"] for c, s in scores["stocks"].items()}
    kept_trend = {}
    kept_rb = set()
    for c, r in kept_roles.items():
        sub = sub_of.get(c)
        if r == "rebound":
            kept_rb.add(sub)
        else:
            kept_trend[sub] = kept_trend.get(sub, 0) + 1
    if fixed is not None:
        order = {it["sub_industry"]: it for it in ranked}
        for sub in fixed:
            it = order.get(sub, {"sub_industry": sub, "rank": 99, "score": 0.0})
            chosen[sub] = {"sub_industry": sub, "rank": it["rank"], "score": it["score"], "level": "本週主力",
                           "trend": [], "slots": max(0, per - kept_trend.get(sub, 0))}

    def try_add(it, level_name, pred, need, search_lim):
        if it["sub_industry"] in chosen or it["rank"] > search_lim or len(chosen) >= n_main:
            return
        pool = _pool(scores, it["sub_industry"], pred, keep)
        if len(pool) >= need:
            chosen[it["sub_industry"]] = {"sub_industry": it["sub_industry"], "rank": it["rank"], "score": it["score"],
                                          "level": level_name, "trend": pool[:per]}

    # ① 門檻、4 檔；② 門檻、3 檔（T4）；④ 技術分放寬（4、3 檔）；⑤ T14（4、3 檔，14 個子產業都找）
    for li, (name, pred) in enumerate(levels if fixed is None else []):
        search = len(ranked) if name.startswith("T14") else lim
        for need in (per, per - 1):
            if need == per - 1 and not I.get("allow_three_after_search", True):
                continue
            before = len(chosen)
            for it in ranked:
                try_add(it, name if need == per else f"{name}（3 檔）", pred, need, search)
            if len(chosen) > before and (li > 0 or need < per):
                steps.append(f"{name}{'' if need == per else '（3 檔）'}：補入 {len(chosen) - before} 個子產業")
        if len(chosen) >= n_main:
            break

    # 子產業內不足 4 檔：用較寬的候選池補到 4 檔
    used = set(keep) | {c for v in chosen.values() for c in v["trend"]}
    for v in chosen.values():
        want = v.get("slots", per)
        for name, pred in levels:
            if len(v["trend"]) >= want:
                break
            more = [c for c in _pool(scores, v["sub_industry"], pred, used) if c not in v["trend"]]
            add = more[:want - len(v["trend"])]
            if add:
                v["trend"] += add
                used |= set(add)
                if name != "門檻" or fixed is None:
                    steps.append(f"{v['sub_industry']}：以「{name}」補 {len(add)} 檔")

    # 全組合仍不足官方下限：6 個子產業之外依排名再加子產業（任一放寬層級，至少 3 檔）
    n_keep = len(set(keep) - set(exclude or ()))
    if min_total and fixed is None:
        for it in ranked:
            if n_keep + sum(len(v["trend"]) for v in chosen.values()) >= min_total:
                break
            if it["sub_industry"] in chosen:
                continue
            for name, pred in levels:
                pool = _pool(scores, it["sub_industry"], pred, used)
                if len(pool) >= per - 1:
                    chosen[it["sub_industry"]] = {"sub_industry": it["sub_industry"], "rank": it["rank"],
                                                  "score": it["score"], "level": f"{name}（湊滿 {min_total} 檔）",
                                                  "trend": pool[:per]}
                    used |= set(pool[:per])
                    steps.append(f"檔數不足 {min_total}：加入第 {it['rank']} 名 {it['sub_industry']}（{name}）")
                    break

    # 超跌反彈股：每個子產業最多 1 檔、全組合最多 6 檔（B4.4）
    total_rb = 0
    for v in sorted(chosen.values(), key=lambda x: x["rank"]):
        v["rebound"] = None
        if total_rb >= R["max_total"] or v["sub_industry"] in kept_rb:
            continue
        cands = [c for c, s in scores["stocks"].items()
                 if s["sub_industry"] == v["sub_industry"] and s["rebound_ok"] and c not in used]
        if cands:
            best = max(cands, key=lambda c: (scores["stocks"][c]["rebound_rank"] or 0, c))
            v["rebound"] = best
            used.add(best)
            total_rb += 1
    out = sorted(chosen.values(), key=lambda x: x["rank"])
    return out, steps


# ----------------------------------------------------------------------
# 現金（B7、T11）
# ----------------------------------------------------------------------

def market_multiplier(taiex_ret_5d: float | None, P) -> float:
    C = P.strategy["cash"]
    r5 = taiex_ret_5d or 0.0
    return 1 + C["market_multiplier_k"] * max(0.0, -r5)


def cash_target(day1: bool, taiex_ret_5d: float | None, buy_ratio: float, P) -> float:
    C = P.strategy["cash"]
    if day1:
        return float(C["day1_target"])
    c = min(C["max"], max(C["base"], C["base"] * market_multiplier(taiex_ret_5d, P)))
    return min(C["max"], c + C["buy_buffer"] * max(0.0, buy_ratio))


# ----------------------------------------------------------------------
# 權重（B6）
# ----------------------------------------------------------------------

def stock_cap(code: str, st: dict, P) -> float:
    W, E = P.strategy["weights"], P.strategy["entry"]
    cap = float(W["stock_cap_overrides"].get(code, W["stock_cap"]))
    atr = st["raw"].get("atr_pct")
    if atr:
        cap = min(cap, E["atr_risk_budget"] / (P.strategy["exits"]["stop_k"] * atr))
    return cap


def industry_budgets(inds: list[dict], equity: float, P) -> dict[str, float]:
    """B_i = E × S_i ÷ ΣS（或等權），單一子產業 ≤ industry_cap，超出部分依比例分給其他（反覆至無超出）。"""
    I = P.strategy["industry"]
    cap = float(P.strategy["weights"]["industry_cap"])
    if I.get("allocation", "score") == "equal":
        base = {v["sub_industry"]: 1.0 for v in inds}
    else:
        base = {v["sub_industry"]: max(float(v["score"] or 0), 1e-6) for v in inds}
    budget: dict[str, float] = {}
    free = dict(base)
    remain = equity
    for _ in range(len(inds) + 1):
        tot = sum(free.values())
        if tot <= 0:
            break
        over = {s: remain * w / tot for s, w in free.items() if remain * w / tot > cap}
        if not over:
            for s, w in free.items():
                budget[s] = remain * w / tot
            break
        for s in over:
            budget[s] = cap
            remain -= cap
            free.pop(s)
    return budget


def stock_weights(inds: list[dict], budget: dict[str, float], scores: dict, P) -> tuple[dict[str, float], dict[str, str], list[str]]:
    """子產業內：趨勢股 80% 依 AIMomentumScore 比例、超跌反彈股 20%；超過個股上限的部分溢出。"""
    R = P.strategy["rebound"]
    st = scores["stocks"]
    w: dict[str, float] = {}
    roles: dict[str, str] = {}
    notes: list[str] = []
    for v in inds:
        b = budget[v["sub_industry"]]
        trend = v["trend"]
        rb_share = R["industry_budget"] if v.get("rebound") else 0.0
        ai = {c: max(st[c]["ai_momentum"] or 0.0, 1e-6) for c in trend}
        tot = sum(ai.values())
        for c in trend:
            w[c] = b * (1 - rb_share) * ai[c] / tot
            roles[c] = "trend" if v["level"] == "門檻" else "fill"
        if v.get("rebound"):
            w[v["rebound"]] = b * rb_share
            roles[v["rebound"]] = "rebound"
    # 溢出（B6 第 5 點）：先給同子產業未達上限者（依 AIMomentumScore 比例），再給其他子產業
    caps = {c: stock_cap(c, st[c], P) for c in w}
    sub_of = {c: st[c]["sub_industry"] for c in w}
    leftover = 0.0
    for _ in range(20):
        excess = {c: w[c] - caps[c] for c in w if w[c] > caps[c] + 1e-12}
        if not excess:
            break
        for c, x in excess.items():
            w[c] = caps[c]
            same = [d for d in w if sub_of[d] == sub_of[c] and w[d] < caps[d] - 1e-12]
            others = [d for d in w if w[d] < caps[d] - 1e-12]
            tgt = same or others
            if not tgt:
                leftover += x
                continue
            tot = sum(max(st[d]["ai_momentum"] or 0, 1e-6) for d in tgt)
            for d in tgt:
                w[d] += x * max(st[d]["ai_momentum"] or 0, 1e-6) / tot
    if leftover > 1e-9:
        notes.append(f"個股上限（含 ATR 風險預算）使 {leftover:.2%} 的預算無法分配，留為現金")
    return w, roles, notes


# ----------------------------------------------------------------------
# 整張換算與補張
# ----------------------------------------------------------------------

def to_lots(w: dict[str, float], nav: float, prev_close: dict[str, float], budget: float,
            caps: dict[str, float]) -> tuple[dict[str, int], list[str]]:
    """無條件捨去成整張，再把剩餘預算一次一張補給「目標與實際差最多」的股票（不超過上限與預算）。"""
    lot = config.LOT_SIZE
    lots = {c: dor.target_shares(x, nav, prev_close[c]) // lot for c, x in w.items()}
    zero = [c for c, n in lots.items() if n == 0]
    val = {c: lot * prev_close[c] for c in w}
    left = budget - sum(lots[c] * val[c] for c in w)
    for _ in range(100000):
        cand = [c for c in w if lots[c] > 0 and val[c] <= left and (lots[c] + 1) * val[c] / nav <= caps[c] + 1e-12]
        if not cand:
            break
        c = max(cand, key=lambda x: (w[x] - lots[x] * val[x] / nav, x))
        if w[c] - lots[c] * val[c] / nav <= -val[c] / nav * 0.5:
            break                                   # 都已達目標，不再超買
        lots[c] += 1
        left -= val[c]
    return {c: n * lot for c, n in lots.items()}, zero


def weight_for_shares(shares: int, price: float, nav: float) -> float:
    """官方公式換算後剛好等於 shares 的 target_weight（取「股數 + 半張」，避免浮點誤差）。"""
    if shares == 0:
        return 0.0
    return round((shares / config.LOT_SIZE + 0.5) * config.LOT_SIZE * price / nav, 6)


# ----------------------------------------------------------------------
# Active Share 預檢（B6 第 7 點、S7 暫定）
# ----------------------------------------------------------------------

def active_share_adjust(w: dict[str, float], kept_w: dict[str, float], etf: dict, P, scores: dict,
                        max_iter: int = 10) -> tuple[dict[str, float], list[str]]:
    th = float(P.strategy["weights"]["active_share_min"])
    notes: list[str] = []
    if not etf or asx is None:
        return w, ["Active Share 預檢：沒有主動型 ETF 持股資料，略過"]
    w = dict(w)
    for _ in range(max_iter):
        allw = {**kept_w, **w}
        v, name = asx.active_share(allw, etf)
        if v is None or v >= th:
            if notes:
                notes.append(f"Active Share 預檢：調整後最小值 {v:.2%}（{name}）")
            return w, notes or [f"Active Share 預檢：最小值 {v:.2%}（{name}）≥ {th:.0%}"]
        h = etf.get(name, {})
        overl = [c for c in w if h.get(c, 0) > 0]
        if not overl:
            break
        c = "2330" if "2330" in overl else max(overl, key=lambda x: (min(w[x], h[x]), x))
        cut = w[c] * 0.25
        w[c] -= cut
        recv = [d for d in w if h.get(d, 0) <= 0]
        if not recv:
            break
        tot = sum(max(scores["stocks"][d]["ai_momentum"] or 0, 1e-6) for d in recv)
        for d in recv:
            w[d] += cut * max(scores["stocks"][d]["ai_momentum"] or 0, 1e-6) / tot
        notes.append(f"Active Share 預檢：與 {name} 只有 {v:.2%}，{c} 權重降 25%，分給未重疊的持股")
    allw = {**kept_w, **w}
    v, name = asx.active_share(allw, etf)
    notes.append(f"Active Share 預檢：調整後仍為 {v:.2%}（{name}），低於內部門檻 {th:.0%}")
    return w, notes


# ----------------------------------------------------------------------
# 主要函式
# ----------------------------------------------------------------------

def allocate(scores: dict, state: dict, prev_close: dict[str, float], P=None, *, keep: set[str] | None = None,
             exclude: set[str] | None = None, etf_holdings: dict | None = None,
             industries: list[str] | None = None, kept_roles: dict[str, str] | None = None,
             max_total: int | None = None, trim_to: dict[str, float] | None = None) -> Allocation:
    """建倉／補位配置。keep = 續抱的持股（由 A10 決定；None = 全部續抱）；exclude = 今天不買的代號
    （預設 = 不續抱的持股，避免同一天賣了又買）。第一天（沒有持股）建完整組合。
    industries：本週主力子產業（A10 傳入；None = 依分數重選）；kept_roles：續抱持股的角色（算空位用）；
    trim_to：續抱但今天減碼的持股 → 減碼後的目標權重（減碼釋出的現金可用來補位）。"""
    if P is None:
        import scoring
        P = scoring.load_params()
    H = P.strategy["holdings"]
    nav, cash = float(state["nav"]), float(state["cash"])
    holdings = {str(c): int(s) for c, s in (state.get("holdings") or {}).items() if int(s) > 0}
    keep = set(holdings) if keep is None else set(keep) & set(holdings)
    day1 = not holdings
    st = scores["stocks"]
    if etf_holdings is None and asx is not None:
        try:
            etf_holdings = asx.load_holdings()
        except Exception:
            etf_holdings = {}

    exclude = (set(holdings) - keep) | set(exclude or ())
    kept_roles = {c: (kept_roles or {}).get(c, "trend") for c in keep}
    inds, steps = pick(scores, P, keep, exclude, min_total=config.MIN_HOLDINGS, fixed=industries,
                       kept_roles=kept_roles)
    notes: list[str] = []
    # 超過 30 檔（T12 暫定）：先刪排序分數最低的新超跌反彈股，再刪 AIMomentumScore 最低的新趨勢股
    cap_total = max_total or H["total_max"]
    while len(keep) + sum(len(v["trend"]) + (1 if v.get("rebound") else 0) for v in inds) > cap_total:
        rbs = [v for v in inds if v.get("rebound")]
        if rbs:
            v = min(rbs, key=lambda x: (st[x["rebound"]]["rebound_rank"] or 0, x["rebound"]))
            notes.append(f"持股會超過 {cap_total} 檔：不買超跌反彈股 {v['rebound']}（T12）")
            v["rebound"] = None
            continue
        cand = [(st[c]["ai_momentum"] or 0, c, v) for v in inds for c in v["trend"]]
        if not cand:
            break
        _, c, v = min(cand)
        v["trend"].remove(c)
        notes.append(f"持股會超過 {cap_total} 檔：不買 AIMomentumScore 最低的 {c}（T12）")
    inds = [v for v in inds if v["trend"] or v.get("rebound") or any(
        st.get(c, {}).get("sub_industry") == v["sub_industry"] for c in keep)]
    n_new = sum(len(v["trend"]) + (1 if v.get("rebound") else 0) for v in inds)
    if len(keep) + n_new < config.MIN_HOLDINGS and not (keep and industries is not None):
        raise InsufficientCandidates(
            f"所有放寬步驟後只有 {n_new} 檔新候選＋{len(keep)} 檔續抱，少於官方下限 {config.MIN_HOLDINGS} 檔")
    if len(keep) + n_new < H["total_min"]:
        notes.append(f"持股 {len(keep) + n_new} 檔，少於本隊結構下限 {H['total_min']} 檔（官方下限 20 檔已滿足）")

    kept_value = sum(holdings[c] * prev_close[c] for c in keep)
    kept_w = {c: holdings[c] * prev_close[c] / nav for c in keep}
    sells = sum(holdings[c] * prev_close[c] for c in holdings if c not in keep)
    for c, tw in (trim_to or {}).items():
        if c in keep:
            freed = max(0.0, holdings[c] * prev_close[c] - tw * nav)
            sells += freed
            kept_value -= freed
            kept_w[c] = tw
    cash_after_sell = cash + sells * (1 - config.FEE_RATE - config.SELL_TAX_RATE)

    # 目標現金：一般日需要知道買進金額，反覆兩次
    buy_ratio = max(0.0, 1 - kept_value / nav - P.strategy["cash"]["base"])
    for _ in range(2):
        c_t = cash_target(day1, scores.get("taiex_ret_5d"), buy_ratio, P)
        equity_new = max(0.0, 1 - c_t - kept_value / nav)
        buy_ratio = equity_new
    if day1:
        C = P.strategy["cash"]
        budget_amt = max(0.0, min(cash * C["day1_budget_ratio"], cash - nav * C["day1_target"]))
    else:
        budget_amt = max(0.0, cash_after_sell - nav * c_t)
    budget_amt /= (1 + config.FEE_RATE)                    # 買進手續費
    equity_new = min(equity_new, budget_amt / nav)

    if keep:
        # 補位：子產業預算以「全部股票曝險」計，新股票依它在子產業內（含續抱）的分數比例分配，總額不超過可用預算
        budgets = industry_budgets(inds, 1 - c_t, P)
        w, roles, n2 = {}, {}, []
        for v in inds:
            kept_in = [c for c, r in kept_roles.items() if st.get(c, {}).get("sub_industry") == v["sub_industry"]
                       and r != "rebound"]
            ai_all = sum(max(st[c]["ai_momentum"] or 0, 1e-6) for c in kept_in + v["trend"]) or 1.0
            share = 1 - (P.strategy["rebound"]["industry_budget"] if (v.get("rebound") or any(
                kept_roles.get(c) == "rebound" and st.get(c, {}).get("sub_industry") == v["sub_industry"]
                for c in kept_roles)) else 0.0)
            for c in v["trend"]:
                w[c] = budgets[v["sub_industry"]] * share * max(st[c]["ai_momentum"] or 0, 1e-6) / ai_all
                roles[c] = "trend" if st[c]["trend_ok"] else "fill"
            if v.get("rebound"):
                w[v["rebound"]] = budgets[v["sub_industry"]] * P.strategy["rebound"]["industry_budget"]
                roles[v["rebound"]] = "rebound"
        for c in w:
            w[c] = min(w[c], stock_cap(c, st[c], P))
        tot = sum(w.values())
        if tot > equity_new > 0:
            w = {c: x * equity_new / tot for c, x in w.items()}
            n2.append(f"補位的目標權重合計 {tot:.2%} 超過可用預算 {equity_new:.2%}，等比例縮小")
    else:
        budgets = industry_budgets(inds, equity_new, P)
        w, roles, n2 = stock_weights(inds, budgets, scores, P)
    notes += n2
    w, n3 = active_share_adjust(w, kept_w, etf_holdings or {}, P, scores)
    notes += n3
    caps = {c: stock_cap(c, st[c], P) for c in w}

    dropped: dict[str, str] = {}
    for _ in range(3):
        shares, zero = to_lots(w, nav, prev_close, budget_amt, caps)
        if not zero:
            break
        for c in zero:
            dropped[c] = f"一張 {config.LOT_SIZE * prev_close[c] / nav:.2%} 超過目標權重 {w[c]:.2%}"
            sub = st[c]["sub_industry"]
            x = w.pop(c)
            roles.pop(c, None)
            same = [d for d in w if st[d]["sub_industry"] == sub] or list(w)
            tot = sum(max(st[d]["ai_momentum"] or 0, 1e-6) for d in same)
            for d in same:
                w[d] += x * max(st[d]["ai_momentum"] or 0, 1e-6) / tot
        caps = {c: stock_cap(c, st[c], P) for c in w}
    shares = {c: n for c, n in shares.items() if n > 0}
    if len(keep) + len(shares) < config.MIN_HOLDINGS and not (keep and industries is not None):
        raise InsufficientCandidates(f"整張換算後只剩 {len(keep) + len(shares)} 檔，少於官方下限 {config.MIN_HOLDINGS} 檔")

    # 下單前現金保護（R6）：買進金額含手續費後，現金不得低於淨值 floor
    floor = P.strategy["cash"]["floor"]
    buy_amt = sum(shares[c] * prev_close[c] for c in shares)
    cash_left = cash_after_sell - buy_amt * (1 + config.FEE_RATE)
    if cash_left < nav * floor:
        notes.append(f"下單前現金保護：預估現金 {cash_left / nav:.2%} 低於 {floor:.0%}，等比例降低新買進")
        scale = max(0.0, (cash_after_sell - nav * floor) / (buy_amt * (1 + config.FEE_RATE)))
        shares = {c: (int(n * scale) // config.LOT_SIZE) * config.LOT_SIZE for c, n in shares.items()}
        shares = {c: n for c, n in shares.items() if n > 0}
        buy_amt = sum(shares[c] * prev_close[c] for c in shares)
        cash_left = cash_after_sell - buy_amt * (1 + config.FEE_RATE)

    final = {**{c: holdings[c] for c in keep}, **shares}
    for c in keep:
        roles[c] = "kept"
    weights = {c: n * prev_close[c] / nav for c, n in final.items()}
    tw = {c: weight_for_shares(n, prev_close[c], nav) for c, n in shares.items()}
    for v in inds:
        v["budget"] = round(budgets.get(v["sub_industry"], 0.0), 6)
        v["codes"] = [c for c in v["trend"] + ([v["rebound"]] if v.get("rebound") else []) if c in shares]
    proj_cash = (cash_after_sell - buy_amt) / nav               # 與 derive_orders.project 一致（不含手續費）
    return Allocation(shares=final, weights=weights, target_weight=tw, roles={c: roles[c] for c in final},
                      industries=inds, cash_target=round(c_t, 6), projected_cash=round(proj_cash, 6),
                      steps=steps, notes=notes, dropped=dropped)
