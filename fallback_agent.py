"""A3：規則型保底 Agent（保底 2，不使用 LLM）。

LLM 與評分引擎都失敗、驗證重寫仍不通過，或資料不足時，用這個 Agent 交出一份合規的 D-Plan。

規則
- 第一天（持股為空）：從 AI 供應鏈 103 檔（industry_map.csv）中，依 universe.csv 順序（官方清單，依市值排序）
  取前 FALLBACK_N_DAY1 檔有 T-1 收盤價、且換算後至少一張的股票，等權重 BUY（A3'）。
  買進預算 = min(現金 × (1 − c), 現金 − 淨值 × c)，c = FALLBACK_CASH_TARGET_DAY1（6%，選股設計 B7）。
  103 檔可買的不足時，才依清單順序用其他標的池股票補足（記在 notes）。
  Active Share 預檢（P-A11）：與主動型 ETF 的最小 Active Share 低於 ACTIVE_SHARE_INTERNAL_MIN（20%）時，
  把與該 ETF 重疊最大的入選股換成下一順位、不在該 ETF 前 15 大的候選，最多 FALLBACK_AS_MAX_SWAPS 次。
- 之後：全數續抱，只做三種合規修正
  1. 權重超過個股上限、且連續超限天數達 FALLBACK_TRIM_AT_OVERWEIGHT_DAYS（官方寬限 5 日）→ TRIM 到上限減緩衝
  2. 持股少於 20 檔 → 103 檔優先、依清單順序 BUY 補足
  3. 委託後現金高於 FALLBACK_CASH_REPAIR_ABOVE → 對未達上限的持股平均 ADD，回到約 FALLBACK_CASH_TARGET
- posture 與現金區間由委託後試算（derive_orders.project）反推，一定與委託一致；不使用 funding_for。

回傳格式（所有決策來源的共同格式；評分引擎、LLM 之後也回傳同樣的 dict）

    {"agent": "fallback", "mode": "day1" | "hold",
     "sources": [...], "observations": [...], "market_view": {...},
     "inferences": [...], "decisions": [...], "no_trade_decisions": [...],
     "notes": ["給 run_history 看的說明", ...]}

ID 使用暫時代號（src_*、O_*、I_*、D_*），由 dplan_builder.build_dplan 重新編號；
orders 不在這裡產生，一律由 derive_orders.derive_orders() 換算（單一出口）。
"""
from __future__ import annotations

import copy
import csv
import math
from datetime import date
from pathlib import Path

import active_share as asx
import config
import derive_orders as dor

_ROOT = Path(__file__).resolve().parent
AGENT_NAME = "fallback"


# ----------------------------------------------------------------------
# 小工具
# ----------------------------------------------------------------------

def load_universe(path: str = config.UNIVERSE_PATH) -> list[dict]:
    """官方標的池，保留檔案順序（上市 1–100、上櫃 1–50，依市值排序）。"""
    p = Path(path)
    p = p if p.is_absolute() else _ROOT / p
    with open(p, encoding="utf-8-sig", newline="") as f:
        return [{k: (v or "").strip() for k, v in r.items()} for r in csv.DictReader(f)]


def load_industry_map(path: str | None = None) -> dict[str, dict]:
    """AI 供應鏈 103 檔（code, name, market, parent_industry, sub_industry）；檔案不存在時回傳空 dict。"""
    p = Path(path or config.INDUSTRY_MAP_PATH)
    p = p if p.is_absolute() else _ROOT / p
    if not p.exists():
        return {}
    with open(p, encoding="utf-8-sig", newline="") as f:
        return {r["code"].strip(): {k: (v or "").strip() for k, v in r.items()} for r in csv.DictReader(f)}


def candidate_order(universe: list[dict], industry_map: dict[str, dict]) -> list[str]:
    """候選順序：先 industry_map 內的股票，再其他標的池股票；兩段都依官方清單順序。"""
    codes = [r["code"] for r in universe]
    return [c for c in codes if c in industry_map] + [c for c in codes if c not in industry_map]


def _load_etf_holdings() -> dict[str, dict[str, float]]:
    try:
        return asx.load_holdings()
    except Exception:
        return {}


def _pct(x: float) -> str:
    return f"{x * 100:.2f}%"


def _money(x: float) -> str:
    return f"{x:,.0f}"


def _price(x: float) -> str:
    return f"{x:,.2f}".rstrip("0").rstrip(".")


def _weights(holdings: dict[str, int], prev_close: dict[str, float], nav: float) -> dict[str, float]:
    return {c: s * prev_close[c] / nav for c, s in holdings.items()}


# ----------------------------------------------------------------------
# 事實層（由程式產生）
# ----------------------------------------------------------------------

class _Facts:
    """依需要產生 observations，避免重複；每筆都引用官方價量來源。"""

    def __init__(self, sources: list[dict], universe: dict[str, dict], price_ids: dict[str, str] | None = None):
        self.sources = sources
        self.universe = universe
        self.price_ids = price_ids or {}           # 代號 → 該檔價格的 source_id（A4 改用 DataPack／yfinance 時）
        self.authority = {s["source_id"]: s.get("authority") for s in sources}
        self.by_market = {}
        for s in sources:
            if s.get("authority") == "twse":
                self.by_market.setdefault("上市", s["source_id"])
            elif s.get("authority") == "tpex":
                self.by_market.setdefault("上櫃", s["source_id"])
        self.all_ids = [s["source_id"] for s in sources]
        self.obs: list[dict] = []
        self._stock: dict[str, str] = {}

    def _src(self, code: str) -> list[str]:
        if code in self.price_ids:
            return [self.price_ids[code]]
        market = self.universe.get(code, {}).get("market")
        return [self.by_market.get(market, self.all_ids[0])]

    def price_label(self, code: str) -> str:
        official = self.authority.get(self._src(code)[0]) in ("twse", "tpex")
        return "官方收盤價" if official else "收盤價"

    def add(self, obs_id: str, topic: str, statement: str, values: dict, refs: list[str]) -> str:
        self.obs.append({"obs_id": obs_id, "source_ref": refs, "topic": topic,
                         "statement": statement, "values": values})
        return obs_id

    def stock(self, code: str, close: float, nav: float, shares: int = 0) -> str:
        if code in self._stock:
            return self._stock[code]
        name = self.universe.get(code, {}).get("name", "")
        lot_pct = close * config.LOT_SIZE / nav
        values = {"close": close, "lot_pct_of_nav": round(lot_pct, 6)}
        text = f"{code} {name} T-1 {self.price_label(code)} {_price(close)} 元，一張占淨值 {_pct(lot_pct)}"
        if shares:
            w = shares * close / nav
            values.update({"shares": shares, "weight": round(w, 6)})
            text += f"；目前持有 {shares:,} 股，權重 {_pct(w)}"
        self._stock[code] = self.add(f"O_{code}", "stock_price", text, values, self._src(code))
        return self._stock[code]


# ----------------------------------------------------------------------
# 主要函式
# ----------------------------------------------------------------------

def build_fallback(trade_date: date,
                   state: dict,
                   prev_close: dict[str, float],
                   official_sources: list[dict],
                   price_source: dict[str, int] | None = None,
                   industry_map: dict[str, dict] | None = None,
                   etf_holdings: dict[str, dict[str, float]] | None = None) -> dict:
    """依保底規則產生 D-Plan 的各層（不含 orders），格式見模組說明。

    - state：介面 ③（nav、cash、holdings，選填 overweight_days）
    - prev_close：{代號: T-1 收盤價}；**每一檔持股都必須有價格**，第一天至少要有 20 檔候選股的價格
    - official_sources：價格的來源資訊（介面 ② 的 *.sources.json，或 A4 改用 DataPack／yfinance 時的來源），至少一筆
    - price_source：選填，{代號: official_sources 的索引}，指定每檔價格引用哪一筆來源；
      沒有指定的股票依市場引用 twse／tpex 來源
    - industry_map：選填，預設讀 config.INDUSTRY_MAP_PATH（測試可傳入）
    - etf_holdings：選填，主動型 ETF 前 15 大持股（active_share.load_holdings 的格式）；預設讀 data/etf_holdings/
    資料不足以產生合規計畫時 raise ValueError，訊息說明缺什麼。
    """
    if not official_sources:
        raise ValueError("保底 Agent 需要至少一筆價格來源（official_sources 為空）")
    nav, cash = float(state["nav"]), float(state["cash"])
    holdings = {str(c): int(s) for c, s in (state.get("holdings") or {}).items() if int(s) > 0}
    no_price = sorted(c for c in holdings if not prev_close.get(c))
    if no_price:
        raise ValueError(f"以下持股沒有 T-1 收盤價，無法試算：{', '.join(no_price)}")

    universe = load_universe()
    uni_map = {r["code"]: r for r in universe}
    imap = load_industry_map() if industry_map is None else industry_map
    order = candidate_order(universe, imap)
    etf = _load_etf_holdings() if etf_holdings is None else etf_holdings
    sources = copy.deepcopy(official_sources)
    for i, s in enumerate(sources, start=1):
        s["source_id"] = f"src_{s.get('authority', 'x')}_{i}"
    price_ids = {str(c): sources[i]["source_id"] for c, i in (price_source or {}).items() if 0 <= i < len(sources)}
    facts = _Facts(sources, uni_map, price_ids)
    all_official = all(s.get("authority") in ("twse", "tpex") for s in sources)
    price_word = "官方收盤價" if all_official else "收盤價"

    as_of = state.get("as_of", "")
    n_priced = sum(1 for r in universe if prev_close.get(r["code"]))
    o_mkt = facts.add("O_market", "market_coverage",
                      f"標的池 {len(universe)} 檔中，{n_priced} 檔取得 {as_of} {price_word}",
                      {"n_universe": len(universe), "n_priced": n_priced}, facts.all_ids)
    stock_value = sum(s * prev_close[c] for c, s in holdings.items())
    o_port = facts.add("O_portfolio", "portfolio",
                       f"依 {as_of} {price_word}計算，目前持股 {len(holdings)} 檔、股票市值 {_money(stock_value)} 元，"
                       f"占前日結算淨值 {_money(nav)} 元的 {_pct(stock_value / nav)}；現金 {_money(cash)} 元（{_pct(cash / nav)}）",
                      {"n_holdings": len(holdings), "stock_value": round(stock_value, 2), "nav": nav,
                       "cash": cash, "cash_pct": round(cash / nav, 6)}, facts.all_ids)

    if not holdings:
        mode, decisions, inferences, notes = "day1", *_day1(order, imap, etf, state, prev_close, nav,
                                                             facts, o_mkt, o_port)
    else:
        mode, decisions, inferences, notes = "hold", *_hold(order, state, holdings, prev_close, nav, facts, o_port)

    decisions, dropped = _drop_zero_change(decisions, holdings, prev_close, nav)
    notes += dropped
    notes.append(_active_share_note(mode, decisions, state, prev_close, etf))
    decided = {d["ticker"] for d in decisions}

    no_trade, i_hold = [], None
    keep = [c for c in sorted(holdings) if c not in decided]
    if keep:
        i_hold = "I_hold"
        inferences.append({
            "inf_id": i_hold, "premise_refs": [o_port, o_mkt],
            "logic": "保底規則：今日由規則型保底 Agent 產生計畫，不做個股研判；"
                     "未觸發合規修正（個股超限、檔數不足、現金過高）的持股一律維持不動，以穩定交件並避免不必要的交易成本",
            "conclusion": f"{len(keep)} 檔持股續抱", "counter_evidence": None})
        for c in keep:
            no_trade.append({"ticker": c, "reason_refs": [i_hold],
                             "reason": f"保底規則續抱，權重 {_pct(holdings[c] * prev_close[c] / nav)}"})

    market_view = _market_view(mode, decisions, state, prev_close, o_mkt, o_port)
    notes.append(f"保底 Agent（{mode}）：決策 {len(decisions)} 筆、續抱 {len(no_trade)} 檔；"
                 f"posture {market_view['posture']['net_exposure_intent']}，"
                 f"現金區間 {market_view['posture']['target_cash_pct_range']}")
    return {"agent": AGENT_NAME, "mode": mode, "sources": sources, "observations": facts.obs,
            "market_view": market_view, "inferences": inferences, "decisions": decisions,
            "no_trade_decisions": no_trade, "notes": notes}


# ----------------------------------------------------------------------
# 第一天：等權重建倉
# ----------------------------------------------------------------------

def _day1(order, imap, etf_holdings, state, prev_close, nav, facts, o_mkt, o_port):
    n = config.FALLBACK_N_DAY1
    c_t = config.FALLBACK_CASH_TARGET_DAY1
    cash = float(state["cash"])
    budget = max(0.0, min(cash * (1 - c_t), cash - nav * c_t))
    w = min(budget / nav / n, config.WEIGHT_CAP_DEFAULT - config.FALLBACK_TRIM_BUFFER)
    w = math.floor(w * 1e6) / 1e6
    eligible, skipped = [], []
    for c in order:
        close = prev_close.get(c)
        if not close:
            continue
        if dor.target_shares(w, nav, close) == 0:
            if len(eligible) < n:
                skipped.append(c)
            continue
        eligible.append(c)
    picked = eligible[:n]
    if len(picked) < config.MIN_HOLDINGS:
        raise ValueError(f"第一天只找到 {len(picked)} 檔有收盤價且至少一張的股票，少於 {config.MIN_HOLDINGS} 檔")
    picked, swapped, notes_as = _active_share_swaps(picked, eligible, w, nav, prev_close, etf_holdings)
    tw, n_topup = _top_up_lots(picked, w, budget, nav, prev_close)

    in_map = [c for c in eligible if c in imap]
    decisions, inferences = [], []
    for c in picked:
        o = facts.stock(c, prev_close[c], nav)
        sub = imap.get(c, {}).get("sub_industry")
        if c in swapped:
            why = f"Active Share 預檢時替換 {swapped[c]} 的下一順位候選"
        elif c in imap:
            why = f"103 檔中依官方標的池順序（市值排序）可買的第 {in_map.index(c) + 1} 檔"
        else:
            why = "103 檔可買的股票不足，依官方標的池順序補入"
        i_id = f"I_{c}"
        inferences.append({
            "inf_id": i_id, "premise_refs": [o, o_mkt, o_port],
            "logic": f"保底規則（第一天）：從 AI 供應鏈 103 檔中，依官方標的池順序取前 {len(picked)} 檔有收盤價且至少一張的股票"
                     f"等權重建倉，保留約 {_pct(c_t)} 現金；{c}{f'（{sub}）' if sub else ''}為{why}，"
                     f"目標權重 {_pct(w)}，以整張換算後為 {_pct(tw[c])}，低於個股上限 {_pct(config.weight_cap(c))}",
            "conclusion": f"新建 {c} 至 {_pct(tw[c])}", "counter_evidence": None})
        decisions.append({"decision_id": f"D_{c}", "ticker": c, "action": "BUY", "target_weight": tw[c],
                          "inference_refs": [i_id],
                          "risk_check": f"權重 {_pct(tw[c])} ≤ 上限 {_pct(config.weight_cap(c))}"})
    notes = [f"第一天等權重 {len(picked)} 檔、每檔目標 {_pct(w)}（目標現金 {_pct(c_t)}）；"
             f"整張取整後剩餘的預算再補 {n_topup} 張"]
    outside = [c for c in picked if c not in imap]
    if outside:
        notes.append(f"103 檔中可買的只有 {len(picked) - len(outside)} 檔，另依標的池順序補入：{', '.join(outside)}")
    if skipped:
        notes.append(f"一張超過目標權重而略過：{', '.join(skipped)}")
    return decisions, inferences, notes + notes_as


def _top_up_lots(picked, w, budget, nav, prev_close):
    """整張取整（無條件捨去）後剩下的預算，一次補一張給目前權重最低的股票，直到預算不夠或達到上限。

    高價股一張占淨值比例大，只捨去會讓現金比目標多出好幾個百分點（10/20 實價試算：8.7% vs 目標 6%）。
    回傳（{代號: target_weight}, 補了幾張）；target_weight 取「股數 + 半張」的權重，官方公式換算後剛好是該股數。
    """
    lot = config.LOT_SIZE
    cap = config.WEIGHT_CAP_DEFAULT - config.FALLBACK_TRIM_BUFFER
    lots = {c: dor.target_shares(w, nav, prev_close[c]) // lot for c in picked}
    value = {c: lot * prev_close[c] for c in picked}
    left = budget - sum(lots[c] * value[c] for c in picked)
    n = 0
    while True:
        ok = [c for c in picked if value[c] <= left and (lots[c] + 1) * value[c] / nav <= cap]
        if not ok:
            break
        c = min(ok, key=lambda x: (lots[x] * value[x], picked.index(x)))
        lots[c] += 1
        left -= value[c]
        n += 1
    return {c: round((lots[c] + 0.5) * value[c] / nav, 6) for c in picked}, n


def _active_share_swaps(picked, eligible, w, nav, prev_close, etf_holdings):
    """第一天 Active Share 預檢：低於內部門檻時，把與對照 ETF 重疊最大的入選股換成下一順位、不在該 ETF 前 15 大的候選。

    回傳（入選股, {換入: 換出}, notes）。沒有 ETF 持股資料時不做。
    """
    picked, swapped, notes = list(picked), {}, []
    if not etf_holdings:
        return picked, swapped, notes
    for _ in range(config.FALLBACK_AS_MAX_SWAPS):
        weights = {c: dor.target_shares(w, nav, prev_close[c]) * prev_close[c] / nav for c in picked}
        v, etf = asx.active_share(weights, etf_holdings)
        if v is None or v >= config.ACTIVE_SHARE_INTERNAL_MIN:
            break
        h = etf_holdings.get(etf, {})
        out = max(picked, key=lambda c: (h.get(c, 0.0), -picked.index(c)))
        repl = next((c for c in eligible if c not in picked and h.get(c, 0.0) <= 0), None)
        if h.get(out, 0.0) <= 0 or repl is None:
            notes.append(f"Active Share 預檢：與 {etf} 只有 {_pct(v)}，低於內部門檻 "
                         f"{_pct(config.ACTIVE_SHARE_INTERNAL_MIN)}，但已沒有可替換的候選")
            break
        picked[picked.index(out)] = repl
        swapped[repl] = swapped.pop(out, out)
        notes.append(f"Active Share 預檢：與 {etf} 只有 {_pct(v)}（內部門檻 {_pct(config.ACTIVE_SHARE_INTERNAL_MIN)}），"
                     f"把重疊最大的 {out} 換成 {repl}")
    return picked, swapped, notes


def _active_share_note(mode, decisions, state, prev_close, etf_holdings) -> str:
    """委託後試算權重的 Active Share（P-A11：active_share(project(...)["weights"])），寫進 notes 供 run_history 查看。"""
    skip = "Active Share 預檢：沒有主動型 ETF 持股資料（data/etf_holdings/），略過；請執行 python active_share.py --update"
    if not etf_holdings:
        return skip
    p = dor.project(state, dor.derive_orders(decisions, state, prev_close), prev_close)
    v, etf = asx.active_share(p["weights"], etf_holdings)
    if v is None:
        return skip
    msg = f"Active Share 預檢：委託後與主動型 ETF 的最小值 {_pct(v)}（{etf}）"
    if v < config.ACTIVE_SHARE_INTERNAL_MIN:
        msg += f"，低於內部門檻 {_pct(config.ACTIVE_SHARE_INTERNAL_MIN)}"
        if mode == "hold":
            msg += "（保底版續抱不調整；評分引擎版會處理）"
    return msg


# ----------------------------------------------------------------------
# 之後：全數續抱＋合規修正
# ----------------------------------------------------------------------

def _hold(order, state, holdings, prev_close, nav, facts, o_port):
    decisions, inferences, notes = [], [], []
    weights = _weights(holdings, prev_close, nav)
    over_days = state.get("overweight_days")
    buffer = config.FALLBACK_TRIM_BUFFER

    # 1. 個股超限 → 減碼
    for c in sorted(holdings):
        cap = config.weight_cap(c)
        if weights[c] <= cap:
            continue
        days = None if over_days is None else over_days.get(c)
        if days is not None and int(days) < config.FALLBACK_TRIM_AT_OVERWEIGHT_DAYS:
            notes.append(f"{c} 權重 {_pct(weights[c])} 超過上限，已連續 {days} 日，仍在寬限內，暫不減碼")
            continue
        target = round(cap - buffer, 6)
        o = facts.stock(c, prev_close[c], nav, holdings[c])
        i_id = f"I_trim_{c}"
        day_txt = "連續超限天數未知" if days is None else f"已連續 {days} 個交易日超限"
        inferences.append({
            "inf_id": i_id, "premise_refs": [o, o_port],
            "logic": f"{c} 權重 {_pct(weights[c])} 超過個股上限 {_pct(cap)}（{day_txt}；官方寬限 "
                     f"{config.OVERWEIGHT_GRACE_DAYS} 個交易日），依保底規則減碼至上限減 {_pct(buffer)} 緩衝",
            "conclusion": f"{c} 減碼至 {_pct(target)}", "counter_evidence": None})
        decisions.append({"decision_id": f"D_trim_{c}", "ticker": c, "action": "TRIM", "target_weight": target,
                          "inference_refs": [i_id], "risk_check": f"減碼後 {_pct(target)} ≤ 上限 {_pct(cap)}"})

    # 2. 檔數不足 → 依清單順序補買
    n_short = config.MIN_HOLDINGS - len(holdings)
    if n_short > 0:
        avg_w = sum(weights.values()) / len(weights)
        free = _projected_cash(decisions, state, prev_close) - config.FALLBACK_CASH_TARGET
        w = min(avg_w, free / n_short, config.WEIGHT_CAP_DEFAULT - buffer)
        w = math.floor(w * 1e6) / 1e6
        added = 0
        for c in order:
            if added == n_short:
                break
            if c in holdings or not prev_close.get(c) or w <= 0 or dor.target_shares(w, nav, prev_close[c]) == 0:
                continue
            o = facts.stock(c, prev_close[c], nav)
            i_id = f"I_fill_{c}"
            inferences.append({
                "inf_id": i_id, "premise_refs": [o, o_port],
                "logic": f"持股僅 {len(holdings)} 檔，少於下限 {config.MIN_HOLDINGS} 檔；依保底規則以 AI 供應鏈 103 檔優先、"
                         f"按官方標的池順序補入 "
                         f"{c}，權重 {_pct(w)}（現有持股平均權重與可用現金取小）",
                "conclusion": f"新建 {c} 至 {_pct(w)}", "counter_evidence": None})
            decisions.append({"decision_id": f"D_fill_{c}", "ticker": c, "action": "BUY", "target_weight": w,
                              "inference_refs": [i_id]})
            added += 1
        if added < n_short:
            notes.append(f"持股不足 {config.MIN_HOLDINGS} 檔，但只補入 {added} 檔（價格或現金不足）")

    # 3. 現金過高 → 平均加碼
    cash_after = _projected_cash(decisions, state, prev_close)
    if cash_after > config.FALLBACK_CASH_REPAIR_ABOVE:
        decided = {d["ticker"] for d in decisions}
        eligible = [c for c in sorted(holdings) if c not in decided and weights[c] < config.weight_cap(c) - buffer]
        if eligible:
            extra = (cash_after - config.FALLBACK_CASH_TARGET) / len(eligible)
            i_id = "I_cash"
            inferences.append({
                "inf_id": i_id, "premise_refs": [o_port],
                "logic": f"委託後預估現金 {_pct(cash_after)} 高於保底規則上限 {_pct(config.FALLBACK_CASH_REPAIR_ABOVE)}"
                         f"（官方現金須低於 {_pct(config.CASH_MAX)}），對 {len(eligible)} 檔未達上限的持股平均加碼，"
                         f"使現金回到約 {_pct(config.FALLBACK_CASH_TARGET)}",
                "conclusion": "平均加碼降低現金", "counter_evidence": None})
            for c in eligible:
                target = round(min(weights[c] + extra, config.weight_cap(c) - buffer), 6)
                decisions.append({"decision_id": f"D_add_{c}", "ticker": c, "action": "ADD", "target_weight": target,
                                  "inference_refs": [i_id]})
        else:
            notes.append(f"委託後預估現金 {_pct(cash_after)} 偏高，但沒有可加碼的持股")

    if len(holdings) > config.MAX_HOLDINGS:
        notes.append(f"持股 {len(holdings)} 檔超過上限 {config.MAX_HOLDINGS} 檔，保底規則不處理，請檢查帳務")
    return decisions, inferences, notes


# ----------------------------------------------------------------------
# 試算與宣告
# ----------------------------------------------------------------------

def _projected_cash(decisions: list[dict], state: dict, prev_close: dict[str, float]) -> float:
    orders = dor.derive_orders(decisions, state, prev_close)
    return dor.project(state, orders, prev_close)["cash_pct"]


def _drop_zero_change(decisions, holdings, prev_close, nav):
    """換算後股數不變（或新建倉為 0 股）的決策會被 check_numbers 擋下，改成續抱或略過。"""
    kept, notes = [], []
    for d in decisions:
        tgt = dor.target_shares(d["target_weight"], nav, prev_close[d["ticker"]])
        if tgt == holdings.get(d["ticker"], 0):
            notes.append(f"{d['ticker']} 的 {d['action']} 換算後股數不變，改為續抱")
            continue
        kept.append(d)
    return kept, notes


def _market_view(mode, decisions, state, prev_close, o_mkt, o_port) -> dict:
    nav = float(state["nav"])
    p = dor.project(state, dor.derive_orders(decisions, state, prev_close), prev_close)
    nf, cash = p["net_flow"], p["cash_pct"]
    tol = config.POSTURE_HOLD_TOLERANCE * nav
    intent = "hold" if abs(nf) <= tol * 0.99 else ("increase" if nf > 0 else "reduce")

    lo_d, hi_d = config.DEFAULT_CASH_RANGE
    lo = lo_d if cash >= lo_d else max(0.0, math.floor((cash - 0.005) * 1000) / 1000)
    hi = hi_d if cash <= hi_d else min(config.CASH_DECLARE_MAX, math.ceil((cash + 0.005) * 1000) / 1000)
    what = "第一天等權重建倉" if mode == "day1" else "全數續抱並只做合規修正"
    return {
        "basis_refs": [o_mkt, o_port],
        "logic": f"保底版不做市場走向研判，維持中性：依保底規則{what}；"
                 f"以 T-1 官方收盤價試算，委託淨{'買' if nf >= 0 else '賣'} {_money(abs(nf))} 元、委託後現金 {_pct(cash)}、"
                 f"持股 {p['n_holdings']} 檔，據此宣告 posture 與現金區間",
        "regime": "neutral",
        "stance": "neutral",
        "posture": {"net_exposure_intent": intent, "target_cash_pct_range": [lo, hi]},
        "counter_evidence": None,
    }
