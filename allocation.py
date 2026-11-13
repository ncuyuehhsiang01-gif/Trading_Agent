"""A9'：配置（選股設計 v2.3 B5–B7；問卷 v3 U2–U17）。

輸入 A8 的分數（scoring.score_day 的結果）與帳務 ③，決定：
1. 主力子產業：本週 6 個（A10 傳入；沒有則依產業動能前 6 名，V2 不設門檻）
2. 每個主力子產業 4 個名額，依 AIMomentumScore 排名給固定權重 4.50／4.05／3.45／3.00%（占可投資預算，U5）；
   名額由 A 層 → B 層（同子產業）→ C 層（全池）遞補（B3、U13、U14）
3. 全池最佳 2 檔（A 或 B 層 AIMomentumScore 最高）各 5%；與主力重疊時加權，合併上限 10%（U3、U4）；每週重選（U16）
4. 總持股至少 20 檔（C 層補足）、至多 30 檔
5. 剩餘預算平均分給 AIMomentumScore 前 5 檔（單檔 ≤ 10%，B6 註 2）；子產業 ≤ 25%
6. 目標現金：首次建倉 6%；一般日 clip(3% × (1 + 10 × max(0, −TAIEX 5 日報酬)), 3%, 10%)（T11）；
   個股波動緩衝：買進金額 × (1 + max(20 日、5 日日報酬標準差)) × 0.425%（U8）
7. 每週調整日：續抱股依新排名調整權重，差 ≥ 0.5 個百分點才下單（U15）；其他日子續抱股不加減碼
8. 整張換算、Active Share 預檢（內部 20%）、下單前現金保護（3%，R6）

要賣哪些、降碼哪些由 A10 出場與週調整決定後傳進來（keep、trim_to）。所有數字由程式依 params/ 計算，不使用 LLM。
"""
from __future__ import annotations

import csv
import math
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import config
import derive_orders as dor

try:
    import active_share as asx
except Exception:            # pragma: no cover
    asx = None

_ROOT = Path(__file__).resolve().parent


class InsufficientCandidates(RuntimeError):
    """三層遞補後仍湊不滿官方下限 20 檔；run_all 改走保底版。"""


@dataclass
class Allocation:
    shares: dict[str, int]                       # 目標股數（含續抱）
    weights: dict[str, float]                    # 目標股數 × T-1 收盤 ÷ 淨值
    target_weight: dict[str, float]              # 新買進與調整股的 target_weight（換算後剛好等於目標股數）
    roles: dict[str, str]                        # main／best／main+best／fill（C 層補足）／kept
    industries: list[dict]                       # 主力子產業：{sub_industry, rank, score, level, budget, codes, slots}
    cash_target: float
    projected_cash: float
    steps: list[str] = field(default_factory=list)      # 遞補紀錄（給 inference 寫理由）
    notes: list[str] = field(default_factory=list)
    dropped: dict[str, str] = field(default_factory=dict)
    tiers: dict[str, str] = field(default_factory=dict)          # 代號 → A／B／C
    slot_rank: dict[str, int] = field(default_factory=dict)      # 代號 → 子產業內第幾名（1–4）
    best: list[str] = field(default_factory=list)                # 本週全池最佳
    adjust: dict[str, int] = field(default_factory=dict)         # 每週調整：續抱股的新股數
    slot_sub: dict[str, str] = field(default_factory=dict)       # 代號 → 占用的是哪個主力子產業的名額


# ----------------------------------------------------------------------
# 小工具
# ----------------------------------------------------------------------

def _ai(st: dict, c: str) -> float:
    return float((st.get(c) or {}).get("ai_momentum") or 0.0)


def stock_cap(code: str, st: dict | None, P) -> float:
    """個股上限（占淨值）；選股設計 v2.2 起 ATR 名目曝險只當進場門檻，不再當權重上限。"""
    W = P.strategy["weights"]
    return float(W["stock_cap_overrides"].get(code, W["stock_cap"]))


def market_multiplier(taiex_ret_5d: float | None, P) -> float:
    C = P.strategy["cash"]
    return 1 + C["market_multiplier_k"] * max(0.0, -(taiex_ret_5d or 0.0))


def cash_target(day1: bool, taiex_ret_5d: float | None, P) -> float:
    C = P.strategy["cash"]
    if day1:
        return float(C["day1_target"])
    return min(C["max"], max(C["base"], C["base"] * market_multiplier(taiex_ret_5d, P)))


def vol5_map(d: date | None, codes, days: int = 5) -> dict[str, float]:
    """最近 days 個交易日特徵檔的 chg_1d → 日報酬標準差（樣本數 < 3 不算）。不改介面（B14 表）。"""
    if d is None:
        return {}
    try:
        import trade_calendar as tc
        ds, cur = [], d
        for _ in range(days):
            ds.append(cur)
            cur = tc._step(cur, -1)
    except Exception:
        return {}
    vals: dict[str, list[float]] = {}
    for x in ds:
        p = Path(config.FEATURES_DIR)
        p = (p if p.is_absolute() else _ROOT / p) / f"{x.isoformat()}.csv"
        if not p.exists():
            continue
        with open(p, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                c = (r.get("code") or "").strip()
                if c in codes:
                    try:
                        vals.setdefault(c, []).append(float(r.get("chg_1d")))
                    except (TypeError, ValueError):
                        pass
    out = {}
    for c, v in vals.items():
        if len(v) >= 3:
            m = sum(v) / len(v)
            out[c] = math.sqrt(sum((x - m) ** 2 for x in v) / (len(v) - 1))
    return out


def vol_buffer(codes_amt: dict[str, float], scores: dict, P) -> float:
    """個股波動緩衝（U8）：Σ 買進金額 × (1 + max(20 日、5 日日報酬標準差)) × rate。"""
    rate = float(P.strategy["cash"].get("vol_buffer_rate") or 0.0)
    if not rate or not codes_amt:
        return 0.0
    st = scores["stocks"]
    try:
        d = date.fromisoformat(scores.get("date"))
    except (TypeError, ValueError):
        d = None
    v5 = vol5_map(d, set(codes_amt))
    tot = 0.0
    for c, amt in codes_amt.items():
        v20 = ((st.get(c) or {}).get("raw") or {}).get("vol_20d")
        v20d = v20 / math.sqrt(252) if v20 else 0.0           # 特徵 vol_20d 是年化值 → 換成日報酬標準差
        tot += amt * (1 + max(v20d, v5.get(c, 0.0))) * rate
    return tot


def mcap_rank() -> dict[str, int]:
    """官方標的池順序（上市 1–100、上櫃 1–50，各依市值）→ 名次；上市在前。"""
    import csv
    p = Path(config.UNIVERSE_PATH)
    p = p if p.is_absolute() else Path(__file__).resolve().parent / p
    try:
        with open(p, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    except OSError:
        return {}
    rows.sort(key=lambda r: (r.get("market") != "上市", int(r.get("list_order") or 999)))
    return {r["code"].strip(): i for i, r in enumerate(rows)}


def _pool(st: dict, sub: str | None, tiers: tuple, used: set, block: set | None = None) -> list[str]:
    """block：冷卻期中不得由 C 層買回的代號（A、B 層重新符合資格仍可買，策略組 10/31）。"""
    block = block or set()
    cs = [c for c, s in st.items() if (sub is None or s["sub_industry"] == sub) and c not in used
          and s.get("tier") in tiers and not (s.get("tier") == "C" and c in block)]
    if sub is None:                                         # C 層（全池）：只依 AIMomentumScore
        return sorted(cs, key=lambda c: (-_ai(st, c), c))
    order = {"A": 0, "B": 1, "C": 2}                        # 同子產業：A 層優先，再 B 層
    return sorted(cs, key=lambda c: (order[st[c]["tier"]], -_ai(st, c), c))


def main_industries(scores: dict, P, fixed: list[str] | None = None) -> list[dict]:
    ranked = [it for it in scores["industries"] if it["score"] is not None]
    by = {it["sub_industry"]: it for it in ranked}
    if fixed is not None:
        return [{"sub_industry": s, "rank": by.get(s, {}).get("rank", 99), "score": by.get(s, {}).get("score"),
                 "level": "本週主力"} for s in fixed]
    return [{"sub_industry": it["sub_industry"], "rank": it["rank"], "score": it["score"], "level": "前 6 名"}
            for it in ranked[:P.strategy["industry"]["n_main"]]]


def pick_best(scores: dict, P, exclude: set) -> list[str]:
    """全池最佳 n 檔：A 或 B 層 AIMomentumScore 最高（U3）。"""
    st = scores["stocks"]
    n = P.strategy["holdings"]["best_n"]
    cs = [c for c, s in st.items() if s.get("tier") in ("A", "B") and c not in exclude]
    return sorted(cs, key=lambda c: (-_ai(st, c), c))[:n]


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
             max_total: int | None = None, trim_to: dict[str, float] | None = None,
             weekly: bool = False, best: list[str] | None = None,
             cooldown: set[str] | None = None, no_add: set[str] | None = None) -> Allocation:
    """建倉／補位／每週調整的配置。

    keep：續抱的持股（A10 決定；None = 全部續抱）；exclude：今天不買的代號（預設含不續抱的持股，避免同一天賣了又買）；
    industries：本週主力子產業（None = 依分數前 6 名）；kept_roles：續抱持股的角色（main／best／main+best／fill）；
    trim_to：今天減碼的持股 → 目標權重；weekly：每週調整日（續抱股依新排名調整權重、全池最佳重選）；
    best：上週選出的全池最佳（非每週調整日沿用）；cooldown：冷卻期中的代號（不得由 C、D 層買進，策略組 10/31）；
    no_add：出場計數已開始累計的續抱股（目標權重不高於目前、不分剩餘預算；可以減碼，v3.2.5）。"""
    if P is None:
        import scoring
        P = scoring.load_params()
    H, W = P.strategy["holdings"], P.strategy["weights"]
    nav, cash = float(state["nav"]), float(state["cash"])
    holdings = {str(c): int(s) for c, s in (state.get("holdings") or {}).items() if int(s) > 0}
    keep = set(holdings) if keep is None else set(keep) & set(holdings)
    day1 = not holdings
    st = scores["stocks"]
    trim_to = dict(trim_to or {})
    kept_roles = {c: (kept_roles or {}).get(c, "main") for c in keep}
    if etf_holdings is None and asx is not None:
        try:
            etf_holdings = asx.load_holdings()
        except Exception:
            etf_holdings = {}
    exclude = (set(holdings) - keep) | set(exclude or ())
    CDT = set(((P.strategy["exits"].get("cooldown") or {}).get("tiers")) or ("C", "D"))
    block = set(cooldown or ()) if "C" in CDT else set()
    block_d = set(cooldown or ()) if "D" in CDT else set()
    cap_total = max_total or H["total_max"]
    notes: list[str] = []
    steps: list[str] = []

    c_t = cash_target(day1, scores.get("taiex_ret_5d"), P)
    CS = P.strategy["cash"]
    rg = scores.get("regime")
    rg = rg.get("label") if isinstance(rg, dict) else rg
    ro = bool(CS.get("risk_off_target")) and rg == "risk_off" and not day1   # v3.2.7 方案 E：risk_off 時提高目標現金（參數空白＝關閉）
    if ro:
        c_t = max(c_t, float(CS["risk_off_target"]))
    inv = 1 - c_t                                           # 可投資預算（占淨值）
    rw = [float(x) for x in W["rank_weights"]]
    inds = main_industries(scores, P, industries)
    main_subs = [v["sub_industry"] for v in inds]

    # ---- 1. 主力子產業的名額（A → B 層，同子產業）----
    used = set(keep) | set(exclude)
    tiers: dict[str, str] = {}
    slot_of: dict[str, tuple[str, int]] = {}                # 代號 → (子產業, 名次)
    vacancies: list[tuple[str, int]] = []
    new: list[str] = []
    for v in inds:
        sub = v["sub_industry"]
        kept_here = [c for c in keep if (st.get(c) or {}).get("sub_industry") == sub
                     and kept_roles.get(c) != "best"]
        cands = _pool(st, sub, ("A", "B"), used)
        n_new = max(0, H["per_industry"] - len(kept_here))
        add = cands[:n_new]
        mo = int(H.get("min_own_per_industry") or 0)        # 每個主力子產業至少保留幾檔自己的股票（策略組 10/27）
        if n_new and len(kept_here) + len(add) < mo:
            own_c = _pool(st, sub, ("C",), used | set(add), block)[:mo - len(kept_here) - len(add)]
            if own_c:
                steps.append(f"{sub}：A、B 層不足 {mo} 檔，保留本子產業 C 層 {'、'.join(own_c)}（每個主力子產業至少 {mo} 檔自己的股票）")
            add += own_c
        used |= set(add)
        new += add
        for c in add:
            tiers[c] = st[c]["tier"]
        members = sorted(kept_here + add, key=lambda c: (-_ai(st, c), c))
        for k, c in enumerate(members):
            slot_of[c] = (sub, min(k, len(rw) - 1))
        for k in range(len(members), H["per_industry"]):
            vacancies.append((sub, k))
        if n_new and len(add) < n_new:
            steps.append(f"{sub}：A、B 層只有 {len(add)} 檔可買，{n_new - len(add)} 個名額由 C 層（全池）遞補")
        v["slots"] = [{"code": c, "rank": slot_of[c][1] + 1, "tier": st.get(c, {}).get("tier"),
                       "kept": c in keep} for c in members]

    # ---- 2. C 層：空名額由全池遞補（沿用名額的排名權重，U14）----
    for sub, k in vacancies:
        pool = _pool(st, None, ("A", "B", "C"), used, block)
        if not pool:
            break
        c = pool[0]
        used.add(c)
        new.append(c)
        tiers[c] = st[c]["tier"]
        slot_of[c] = (sub, min(k, len(rw) - 1))
        steps.append(f"{sub} 第 {k + 1} 名的名額由 {c}（{st[c]['sub_industry']}，{st[c]['tier']} 層）遞補")

    # ---- 3. 全池最佳 2 檔（U3、U16）----
    if weekly or day1 or best is None:
        best = pick_best(scores, P, set(exclude))
    else:
        best = [c for c in best if c not in exclude and c in st]
    best_only = []
    for c in best:
        if c not in slot_of and c not in keep and c not in used:
            used.add(c)
            new.append(c)
            tiers[c] = st[c]["tier"]
            best_only.append(c)
        elif c in keep and c not in slot_of:
            best_only.append(c)

    # ---- 4. 官方下限 20 檔：C 層補足；仍不足時用最後補足層（D，暫定）----
    n_now = len(keep) + len(new)
    while n_now < H["total_min"]:
        pool = _pool(st, None, ("A", "B", "C"), used, block)
        if not pool:
            break
        c = pool[0]
        used.add(c)
        new.append(c)
        tiers[c] = st[c]["tier"]
        steps.append(f"總持股不足 {H['total_min']} 檔：C 層補入 {c}")
        n_now += 1
    TD = (P.strategy.get("tiers") or {}).get("D") or {}

    def d_pool(relax_ai: bool = False) -> list[str]:
        """最後補足層（D，暫定）的候選：沒有層級、通過基本資格、籌碼 ≥ 下限、當日漲幅 ≤ 上限。
        relax_ai：不套用 ai_min（AI ≥ 45 的候選湊不滿官方下限 20 檔時才用）。"""
        if not TD.get("enabled"):
            return []
        cmin = (P.strategy.get("tiers") or {}).get("chips_min")
        if TD.get("order") == "mcap":                       # v3.2.7：依官方標的池順序（市值）補大型權值股，不看 AI 分數
            rank = mcap_rank()
            return sorted((c for c, x in st.items() if c not in used and c not in block_d and not x.get("tier")
                           and ((x.get("raw") or {}).get("chg_1d") is not None) and x["raw"]["chg_1d"] <= TD["chg_1d_max"]
                           and c in rank), key=lambda c: (rank[c], c))
        amin = None if relax_ai else TD.get("ai_min")       # v3.2.7：補足層的 AIMomentumScore 下限（空白＝不限）
        return sorted((c for c, x in st.items() if c not in used and c not in block_d and not x.get("tier") and not x.get("eligibility_fails")
                       and (cmin is None or (x.get("chips") or {}).get("score") is None or x["chips"]["score"] >= cmin)
                       and ((x.get("raw") or {}).get("chg_1d") is not None)
                       and x["raw"]["chg_1d"] <= TD["chg_1d_max"]
                       and (amin is None or _ai(st, c) >= float(amin))), key=lambda c: (-_ai(st, c), c))
    if n_now < H["total_min"] and TD.get("enabled"):
        pool = d_pool()
        for c in pool[:H["total_min"] - n_now]:
            used.add(c)
            new.append(c)
            tiers[c] = "D"
            steps.append(f"A／B／C 層不足 {H['total_min']} 檔：最後補足層補入 {c}（AIMomentumScore {_ai(st, c):.1f}，暫定）")
            n_now += 1
    if n_now < config.MIN_HOLDINGS and TD.get("enabled") and TD.get("ai_min") is not None:
        # 補足層 AI ≥ 45 的候選湊不滿官方下限 20 檔 → 只為湊到 20 檔放寬分數門檻（官方下限優先；否則整份改交保底版、停損也不會執行）
        capx = float(W["industry_cap"]) - float(W.get("industry_cap_margin", 0.005))
        subw: dict = {}
        for k in keep:
            sk = (st.get(k) or {}).get("sub_industry") or ""
            subw[sk] = subw.get(sk, 0.0) + holdings[k] * prev_close[k] / float(state["nav"])
        for k in new:
            sk = (st.get(k) or {}).get("sub_industry") or ""
            subw[sk] = subw.get(sk, 0.0) + rw[-1] * inv
        relax = []
        for c in d_pool(relax_ai=True):                     # 優先補還有空間的子產業，避免子產業超限、整份不通過
            sk = (st.get(c) or {}).get("sub_industry") or ""
            if subw.get(sk, 0.0) + rw[-1] * inv <= capx:
                relax.append(c)
                subw[sk] = subw.get(sk, 0.0) + rw[-1] * inv
            if len(relax) >= config.MIN_HOLDINGS - n_now:
                break
        for c in relax:
            used.add(c)
            new.append(c)
            tiers[c] = "D"
            steps.append(f"補足層 AI ≥ {TD['ai_min']} 的候選不足官方下限 {config.MIN_HOLDINGS} 檔：放寬分數補入 {c}"
                         f"（AIMomentumScore {_ai(st, c):.1f}）")
            n_now += 1
    if n_now < config.MIN_HOLDINGS:
        raise InsufficientCandidates(f"三層遞補後只有 {n_now} 檔（含續抱 {len(keep)} 檔），少於官方下限 {config.MIN_HOLDINGS} 檔")
    # 上限 30 檔：先刪 C 層補足、再刪分數最低的新買進
    while len(keep) + len(new) > cap_total:
        c = min(new, key=lambda x: ({"D": -1, "C": 0, "B": 1, "A": 2}[tiers[x]], _ai(st, x), x))
        new.remove(c)
        slot_of.pop(c, None)
        if c in best_only:
            best_only.remove(c)
        notes.append(f"持股會超過 {cap_total} 檔：不買 {c}（T12）")

    # ---- 5. 目標權重（占淨值）----
    target: dict[str, float] = {}
    roles: dict[str, str] = {}
    fill_extra = [c for c in new if c not in slot_of and c not in best]
    for c, (sub, k) in slot_of.items():
        target[c] = rw[k] * inv
        roles[c] = "main" if st.get(c, {}).get("sub_industry") == sub else "fill"     # 跨子產業遞補的 C 層 = fill
    for c in fill_extra:
        target[c] = rw[-1] * inv
        roles[c] = "fill"
    for c in best:
        if c in target:
            target[c] = min(float(W["combined_cap"]), target[c] + float(W["best_weight"]) * inv)
            roles[c] = "main+best"
        elif c in keep or c in new:
            target[c] = float(W["best_weight"]) * inv
            roles[c] = "best"
    for c in keep:
        roles.setdefault(c, kept_roles.get(c, "main"))
    cur_w = {c: holdings[c] * prev_close[c] / nav for c in keep}
    for c in keep:                                          # 沒有名額也不是最佳的續抱股（例如 C 層補足）：維持現有權重
        target.setdefault(c, cur_w[c])
    if not weekly:                                          # 非每週調整日：續抱股不加減碼
        for c in keep:
            target[c] = cur_w[c]
    for c, tw in trim_to.items():
        if c in keep:
            target[c] = tw

    no_add = set(no_add or ()) & keep - set(trim_to)
    for c in no_add:
        target[c] = min(target[c], cur_w[c])

    # ---- 6. 剩餘預算 → 前 5 檔（單檔 ≤ 上限）----
    if TD.get("floor_weight", True):                       # v3.2.7：最後補足層只給最低名額權重，不分剩餘預算（策略組 11/9）
        for c in new:
            if tiers.get(c) == "D":
                target[c] = rw[-1] * inv
    if ro and not weekly and keep:                          # 方案 E：risk_off 且現金比目標少 2% 以上 → 不新買、續抱股等比例減碼
        kept_sum = sum(cur_w[c] for c in keep)
        k = (1 - c_t - sum(target[c] for c in new)) / kept_sum if kept_sum else 1.0
        if k < 0.98 and len(keep) >= H["total_min"]:
            for c in list(new):
                new.remove(c)
                target.pop(c, None)
                notes.append(f"risk_off 目標現金 {c_t:.1%}：{c} 今日不買")
            k = (1 - c_t) / kept_sum
        if k < 0.98:
            for c in keep:
                if c not in trim_to:
                    trim_to[c] = cur_w[c] * max(0.0, k)
                    target[c] = trim_to[c]
            notes.append(f"risk_off 目標現金 {c_t:.1%}：續抱股等比例減碼（× {k:.2f}）")
    movable = [c for c in target if (weekly or c in new) and c not in trim_to and c not in no_add
               and not (tiers.get(c) == "D" and TD.get("floor_weight", True))]

    m_cap = float(W.get("stock_cap_margin", 0.005))         # 留給整張進位與隔日漲價（個股上限 10%）

    def cap_of(c: str) -> float:
        cap = min(stock_cap(c, None, P), float(W["combined_cap"])) if c in best else stock_cap(c, None, P)
        return cap - m_cap
    left = inv - sum(target.values())
    if left > 1e-6 and movable:
        top = sorted(movable, key=lambda c: (-_ai(st, c), c))
        first = top[:int(W["leftover_top_n"])]
        for group in (first, top):
            for _ in range(10):
                room = [c for c in group if target[c] < cap_of(c) - 1e-9]
                if left <= 1e-6 or not room:
                    break
                each = left / len(room)
                for c in room:
                    add = min(each, cap_of(c) - target[c])
                    target[c] += add
                    left -= add
        notes.append(f"剩餘預算分給 AIMomentumScore 前 {W['leftover_top_n']} 檔（B6 註 2）"
                     + (f"；仍有 {left:.2%} 無法分配" if left > 1e-4 else ""))

    # 每週調整：續抱股權重變動不到 adjust_min 不會下單 → 以目前權重計算子產業上限（v3.2.6；重播 T = 11/02 時
    # IC 設計以目標 9.5% 計算、實際仍是 9.7% → 投影 25.1% 超過本隊上限、改交保底版）
    if weekly:
        for c in keep:
            if c not in trim_to and c in target and abs(target[c] - cur_w[c]) < float(W["adjust_min"]):
                target[c] = cur_w[c]
                if c in movable:                            # 子產業上限也不再小幅調整它（調了也不會下單）
                    movable.remove(c)

    # ---- 7. 子產業 ≤ 25%（以實際所屬子產業計，含續抱股；留 0.5 個百分點給整張進位與價格變動）----
    capi = float(W["industry_cap"]) - float(W.get("industry_cap_margin", 0.005))

    def sub_of(c: str) -> str:
        return st.get(c, {}).get("sub_industry", "")

    def by_sub() -> dict[str, float]:
        out: dict[str, float] = {}
        for c, x in target.items():
            out[sub_of(c)] = out.get(sub_of(c), 0.0) + x
        return out
    floor_w = rw[-1] * inv
    for _ in range(10):
        bs = by_sub()
        over = {x: v - capi for x, v in bs.items() if v > capi + 1e-9}
        if not over:
            break
        freed = 0.0
        for sub, x in over.items():
            mine = sorted([c for c in target if sub_of(c) == sub and c in movable], key=lambda c: (_ai(st, c), c))
            for lo in (floor_w, 0.0):                      # 先降到最低名額權重，不夠再整檔不買
                for c in mine:
                    if x <= 1e-9:
                        break
                    cut = min(x, max(0.0, target[c] - lo))
                    target[c] -= cut
                    x -= cut
                    freed += cut
            if x > 1e-9:
                notes.append(f"子產業 {sub} 的續抱股合計已超過 {capi:.1%}，今天不再買進該子產業（減碼由每週調整處理）")
        for c in [c for c in new if target.get(c, 0) <= 1e-9]:
            new.remove(c)
            target.pop(c, None)
            movable.remove(c)
            notes.append(f"子產業上限：{c} 不買")
        bs = by_sub()
        recv = [d for d in movable if bs.get(sub_of(d), 0) < capi - 1e-9 and target[d] < cap_of(d) - 1e-9]
        for d in sorted(recv, key=lambda c: (-_ai(st, c), c)):
            if freed <= 1e-9:
                break
            add = min(freed / max(1, len(recv)) * 2, cap_of(d) - target[d], capi - by_sub().get(sub_of(d), 0))
            if add > 0:
                target[d] += add
                freed -= add
        if "子產業上限" not in " ".join(notes):
            notes.append(f"子產業上限 {float(W['industry_cap']):.0%}（內部 {capi:.1%}）：超過的部分已改分給其他子產業")

    # ---- 7b. 子產業上限刪掉新買進後低於本隊下限 → 由還有空間的子產業再補（v3.2.5；11/03 刪掉 2454、3661 後回到 20 檔）----
    goal = min(H["total_min"], cap_total)
    if len(keep) + len(new) < goal:
        bs = by_sub()
        cands = [(c, st[c]["tier"]) for c in _pool(st, None, ("A", "B", "C"), used, block)] + [(c, "D") for c in d_pool()]
        for c, tr in cands:
            if len(keep) + len(new) >= goal:
                break
            if c in used or bs.get(sub_of(c), 0.0) + floor_w > capi + 1e-9:
                continue
            used.add(c)
            new.append(c)
            tiers[c] = tr
            target[c] = floor_w
            roles[c] = "fill"
            if tr != "D" or not TD.get("floor_weight", True):
                movable.append(c)
            bs[sub_of(c)] = bs.get(sub_of(c), 0.0) + floor_w
            steps.append(f"子產業上限刪除新買進後只剩 {len(keep) + len(new) - 1} 檔（本隊下限 {H['total_min']}）："
                         f"改補 {c}（{sub_of(c)}，{tr} 層，AIMomentumScore {_ai(st, c):.1f}）")
        if len(keep) + len(new) < goal:
            notes.append(f"子產業上限處理後只有 {len(keep) + len(new)} 檔，其他子產業也沒有可補的股票（本隊下限 {H['total_min']}）")

    # ---- 7c. 現金上限保護（v3.2.8，A 11/9）：補足層只給最低權重後，試算現金可能過高（重播 11/09 達 18.2%）；
    # 超過 cash.projected_max 的部分依序加給新買進（A／B／C 層優先、再補足層）與每週調整可動的續抱股，
    # 每檔不超過個股上限、所屬子產業不超過內部上限。方案 E 的 risk_off 目標現金較高時以目標現金為準。
    pmax = CS.get("projected_max")
    if pmax is not None:
        pmax = max(float(pmax), c_t)
        excess = (1 - sum(target.values())) - pmax
        if excess > 1e-4:
            rank = {"A": 0, "B": 1, "C": 2, "D": 3}
            rcv = sorted([c for c in new] + [c for c in movable if c in keep],
                         key=lambda c: (c not in new, rank.get(tiers.get(c, "C"), 2), -_ai(st, c), c))
            given = 0.0
            for _ in range(20):
                bs = by_sub()
                room = {c: min(cap_of(c) - target[c], capi - bs.get(sub_of(c), 0.0)) for c in rcv}
                open_ = [c for c in rcv if room[c] > 1e-6]
                if excess - given <= 1e-6 or not open_:
                    break
                each = (excess - given) / len(open_)
                for c in open_:
                    bs = by_sub()
                    add = min(each, cap_of(c) - target[c], capi - bs.get(sub_of(c), 0.0))
                    if add > 0:
                        target[c] += add
                        given += add
            notes.append(f"現金上限保護：試算現金 {excess + pmax:.1%} 超過 {pmax:.0%}，"
                         f"{given:.1%} 加給新買進與可調整的持股" + ("" if excess - given <= 1e-4 else f"（仍有 {excess - given:.1%} 無處可加）"))

    # ---- 8. 預算（可用現金）與 Active Share 預檢 ----
    sells = sum(holdings[c] * prev_close[c] for c in holdings if c not in keep)
    for c, tw in trim_to.items():
        if c in keep:
            sells += max(0.0, holdings[c] * prev_close[c] - tw * nav)
    cash_after_sell = cash + sells * (1 - config.FEE_RATE - config.SELL_TAX_RATE)
    if day1:
        C = P.strategy["cash"]
        budget_amt = max(0.0, min(cash * C["day1_budget_ratio"], cash - nav * C["day1_target"]))
    else:
        budget_amt = max(0.0, cash_after_sell - nav * c_t)
    buys = {c: target[c] for c in new}
    adds = {c: target[c] - cur_w[c] for c in keep if weekly and c not in trim_to
            and target[c] - cur_w[c] >= float(W["adjust_min"])}
    reduces = {c: target[c] for c in keep if weekly and c not in trim_to
               and cur_w[c] - target[c] >= float(W["adjust_min"])}
    for c, tw in reduces.items():
        budget_amt += (cur_w[c] - tw) * nav * (1 - config.FEE_RATE - config.SELL_TAX_RATE)
    want = sum(buys.values()) * nav + sum(adds.values()) * nav
    buf = vol_buffer({**{c: x * nav for c, x in buys.items()}, **{c: x * nav for c, x in adds.items()}}, scores, P)
    room = max(0.0, budget_amt / (1 + config.FEE_RATE) - buf)
    if want > room > 0:
        mode = str(W.get("fill_mode") or "scale")
        need = max(0, H["total_min"] - len(keep))           # 新買進至少幾檔才不會低於 20 檔
        done = False
        if mode == "rank" and room / want < float(W.get("fill_rank_below") or 1.0):
            left = room - sum(adds.values()) * nav
            if left > 0:
                chosen: dict[str, float] = {}
                order = sorted(buys, key=lambda x: (-_ai(st, x), x))
                for c in order:
                    amt = buys[c] * nav
                    if amt <= left:                          # 放不下的跳過，繼續看下一檔
                        chosen[c], left = buys[c], left - amt
                mp = float(W.get("fill_min_position") or 0)  # 剩下的預算 ≥ 最小部位 → 給下一順位（部分權重）；否則留為現金
                rest = [c for c in order if c not in chosen]
                if rest and mp and left / nav >= mp:
                    chosen[rest[0]], left = left / nav, 0.0
                if len(chosen) >= need:
                    dropped_r = [c for c in buys if c not in chosen]
                    buys = chosen
                    for c in dropped_r:
                        notes.append(f"預算不足：依 AIMomentumScore 排序給足權重，{c} 今日不買（fill_mode = rank）")
                    notes.append(f"新買進與加碼合計 {want / nav:.2%} 超過可用預算 {room / nav:.2%}（已扣手續費與波動緩衝 {buf / nav:.2%}），"
                                 f"依 AIMomentumScore 由高到低給足權重：買 {len(chosen)} 檔、不買 {len(dropped_r)} 檔")
                    done = True
                else:
                    notes.append(f"fill_mode = rank 只能給足 {len(chosen)} 檔，少於維持 {H['total_min']} 檔所需的 {need} 檔，改為等比例縮小")
        if not done:
            k = room / want
            buys = {c: x * k for c, x in buys.items()}
            adds = {c: x * k for c, x in adds.items()}
            notes.append(f"新買進與加碼合計 {want / nav:.2%} 超過可用預算 {room / nav:.2%}（已扣手續費與波動緩衝 {buf / nav:.2%}），等比例縮小")
    mnp = float(W.get("min_new_position") or 0)            # 新買進最小部位（v3.2.3，Q-1029-02）：處理完仍 < 2% 就不買
    if mnp:
        for c in sorted(buys, key=lambda x: (buys[x], x)):
            if buys[c] >= mnp - 1e-9:
                continue
            if len(keep) + len(buys) - 1 < H["total_min"]:
                notes.append(f"{c} 目標權重只有 {buys[c]:.2%}（< {mnp:.0%}），但不買會少於 {H['total_min']} 檔，仍買進")
                continue
            notes.append(f"{c} 經子產業上限與預算處理後只剩 {buys[c]:.2%}，低於最小部位 {mnp:.0%}，今日不買（留為現金）")
            buys.pop(c)
            new.remove(c)
    kept_w = {c: (target[c] if c in reduces or c in trim_to else cur_w[c]) for c in keep}
    buys, n3 = active_share_adjust(buys, {**kept_w, **{c: cur_w[c] + x for c, x in adds.items()}},
                                   etf_holdings or {}, P, scores)
    notes += n3

    # ---- 9. 整張換算 ----
    caps = {c: cap_of(c) for c in buys}
    dropped: dict[str, str] = {}
    shares, zero = to_lots(buys, nav, prev_close, sum(buys.values()) * nav, caps)
    for c in zero:
        dropped[c] = f"一張 {config.LOT_SIZE * prev_close[c] / nav:.2%} 超過目標權重 {buys[c]:.2%}"
    shares = {c: n for c, n in shares.items() if n > 0}
    adjust: dict[str, int] = {}
    for c, x in adds.items():
        n = dor.target_shares(cur_w[c] + x, nav, prev_close[c])
        if n > holdings[c]:
            adjust[c] = n
    for c, tw in reduces.items():
        n = dor.target_shares(tw, nav, prev_close[c])
        if 0 < n < holdings[c]:
            adjust[c] = n
    if len(keep) + len(shares) < config.MIN_HOLDINGS:
        raise InsufficientCandidates(f"整張換算後只剩 {len(keep) + len(shares)} 檔，少於官方下限 {config.MIN_HOLDINGS} 檔")

    # ---- 10. 下單前現金保護（R6）----
    floor = P.strategy["cash"]["floor"]

    def spend(sh, adj):
        b = sum(sh[c] * prev_close[c] for c in sh) + sum(max(0, n - holdings[c]) * prev_close[c] for c, n in adj.items())
        s_ = sum(max(0, holdings[c] - n) * prev_close[c] for c, n in adj.items())
        return b, s_
    b_amt, s_amt = spend(shares, adjust)
    cash_left = cash_after_sell + s_amt * (1 - config.FEE_RATE - config.SELL_TAX_RATE) - b_amt * (1 + config.FEE_RATE) \
        - vol_buffer({c: shares[c] * prev_close[c] for c in shares}, scores, P)
    order = sorted(shares, key=lambda c: (_ai(st, c), c))
    while cash_left < nav * floor and order:
        c = order.pop(0)
        if len(keep) + len(shares) - 1 < config.MIN_HOLDINGS:
            scale = max(0.0, 1 - (nav * floor - cash_left) / max(1.0, sum(shares[x] * prev_close[x] for x in shares)))
            shares = {x: (int(n * scale) // config.LOT_SIZE) * config.LOT_SIZE for x, n in shares.items()}
            shares = {x: n for x, n in shares.items() if n > 0}
            notes.append("下單前現金保護：刪除會低於 20 檔，改為等比例降低新買進")
        else:
            notes.append(f"下單前現金保護：預估現金低於 {floor:.0%}，刪除分數最低的新買進 {c}")
            shares.pop(c)
        b_amt, s_amt = spend(shares, adjust)
        cash_left = cash_after_sell + s_amt * (1 - config.FEE_RATE - config.SELL_TAX_RATE) - b_amt * (1 + config.FEE_RATE)

    final = {**{c: holdings[c] for c in keep}, **{c: n for c, n in adjust.items()}, **shares}
    for c in keep:
        roles[c] = roles.get(c) or "kept"
    weights = {c: n * prev_close[c] / nav for c, n in final.items()}
    tw = {c: weight_for_shares(n, prev_close[c], nav) for c, n in {**shares, **adjust}.items()}
    for v in inds:
        v["budget"] = round(sum(weights.get(c, 0) for c, (s_, _) in slot_of.items() if s_ == v["sub_industry"]), 6)
        v["codes"] = [c for c, (s_, _) in slot_of.items() if s_ == v["sub_industry"] and c in shares]
        v["own_codes"] = [c for c in final if st.get(c, {}).get("sub_industry") == v["sub_industry"]]
        v["own_weight"] = round(sum(weights[c] for c in v["own_codes"]), 6)
        v["fill_codes"] = [c for c, (s_, _) in slot_of.items() if s_ == v["sub_industry"] and c in final
                           and st.get(c, {}).get("sub_industry") != v["sub_industry"]]
    proj_cash = (cash_after_sell + s_amt - b_amt) / nav
    return Allocation(shares=final, weights=weights, target_weight=tw,
                      roles={c: roles.get(c, "main") for c in final}, industries=inds,
                      cash_target=round(c_t, 6), projected_cash=round(proj_cash, 6), steps=steps, notes=notes,
                      dropped=dropped, tiers={c: tiers.get(c) or st.get(c, {}).get("tier") for c in final},
                      slot_rank={c: k + 1 for c, (_, k) in slot_of.items() if c in final},
                      slot_sub={c: s_ for c, (s_, _) in slot_of.items() if c in final},
                      best=[c for c in best if c in final], adjust=adjust)
