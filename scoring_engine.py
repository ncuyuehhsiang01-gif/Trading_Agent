"""評分引擎決策來源（run_all 的 "scoring"；A8 評分＋A10 出場＋A9 配置 → 共同格式）。

流程（晚上版；T-1 = d）：
1. scoring.score_day(d) → 103 檔分數，存 state/scores_<d>.json
2. 持股紀錄：exits.update_positions（新進場的買進價、最高收盤、停損）
3. 第一天（沒有持股）：allocation.allocate 建完整組合
   之後：exits.daily_exits（停損、籌碼轉弱、跌破 MA20、MOPS、超限減碼）；週末再 exits.weekly_adjust（子產業降碼、換股、全池最佳重選）；
   allocation.allocate 只補空位（本週主力子產業內）
4. 產生 sources／observations（observations.build_facts：市場層、組合、個股含籌碼；A5' 再加 14 個子產業事實、
   新聞模式開啟時加新聞事實）、market_view、inferences、decisions、no_trade_decisions；
   委託一律由 run_all 的 derive_orders 換算（單一出口）
5. 存 state/strategy_<d>.json（持股紀錄、本週主力子產業、T 日每檔的角色）

不使用 LLM：model_provider = other、model_version = config.SCORING_MODEL_VERSION。
特徵表不是 T-1 的（例如 yfinance 尚未更新）→ raise SourceUnavailable，run_all 改走下一個來源（保底版）。
"""
from __future__ import annotations

import json
import math
from datetime import date
from pathlib import Path

import allocation as al
import config
import derive_orders as dor
import exits as ex
import observations as obs
import scoring

AGENT_NAME = "scoring"


def _unavailable(msg: str):
    """回傳 run_all 實際在用的 SourceUnavailable。直接執行 `python run_all.py` 時 run_all 是 __main__，
    `import run_all` 會載入第二份模組、例外類別不同，run_all 抓不到 → 印 Traceback 並顯示「失敗」（10/23 前的外觀問題）。"""
    import sys
    cls = getattr(sys.modules.get("__main__"), "SourceUnavailable", None)
    if not (isinstance(cls, type) and issubclass(cls, Exception)):
        import run_all
        cls = run_all.SourceUnavailable
    return cls(msg)


def st_ai(scores: dict, c: str) -> float:
    return (scores["stocks"].get(c) or {}).get("ai_momentum") or 0.0


def _pct(x: float) -> str:
    return f"{x * 100:.2f}%"


def _pct_s(x) -> str:
    return "—" if x is None else f"{x * 100:+.2f}%"


def add_industry_facts(facts, scores: dict, d: date) -> list[str]:
    """A5'：14 個子產業各一筆事實（成員等權報酬與相對大盤），供產業推論與個股推論引用。

    只放可由特徵表與市場層核對的數字；產業動能分數、排名與入選結果屬推論，寫在 inferences。
    """
    notes = []
    if not facts.feature_src:
        return ["沒有特徵表來源，子產業事實未寫入"]
    bench_taiex = (scores.get("regime") or {}).get("taiex_ret_20d") is not None
    refs = [facts.feature_src] + ([facts.market_src] if bench_taiex and facts.market_src else [])
    bench = "TAIEX" if bench_taiex else "103 檔等權"
    b20, b5 = scores.get("taiex_ret_20d"), scores.get("taiex_ret_5d")
    for i, it in enumerate(scores.get("industries") or [], start=1):
        vals = {k: it.get(k) for k in ("n_members", "n_scored", "ret_20d", "ret_5d", "rs20", "rs5")}
        vals.update({"benchmark_ret_20d": b20, "benchmark_ret_5d": b5})
        if all(vals.get(k) is None for k in ("ret_20d", "ret_5d", "rs20", "rs5")):
            continue
        if facts.remaining() <= 0:
            notes.append(f"observations 名額不足，子產業事實只寫到第 {i - 1} 個")
            break
        sub = it["sub_industry"]
        text = (f"{sub}（{it.get('n_members')} 檔，{it.get('n_scored')} 檔有技術指標）：成員等權近 20 日報酬 "
                f"{_pct_s(it.get('ret_20d'))}、近 5 日 {_pct_s(it.get('ret_5d'))}；相對 {bench} 20 日 "
                f"{_pct_s(it.get('rs20'))}、5 日 {_pct_s(it.get('rs5'))}（{d}，還原價）")
        facts.group_obs[sub] = facts.add(f"O_sub_{i}", "industry", text, vals, refs)
    return notes


def fill_tiers(positions: dict, planned: dict) -> list[str]:
    """持股的買進層級（MA20 出場只適用 A、B 層，v3.2.2）：先用昨晚 D-Plan 記下的層級；舊持股沒有紀錄時，
    從進場日前一個交易日的分數檔（state/scores_<T-1>.json，即買進當時的依據）補上。"""
    import trade_calendar as tc
    notes, cache = [], {}
    for c, o in positions.items():
        if o.get("tier"):
            continue
        t = planned.get(c)
        if t is None and o.get("entry_date"):
            try:
                d0 = tc._step(date.fromisoformat(o["entry_date"]), -1)
                if d0 not in cache:
                    p = Path(config.STATE_DIR)
                    p = (p if p.is_absolute() else Path(__file__).resolve().parent / p) / f"scores_{d0.isoformat()}.json"
                    cache[d0] = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
                t = ((cache[d0].get("stocks") or {}).get(c) or {}).get("tier")
                if t:
                    notes.append(f"{c} 的買進層級由 {d0} 的分數檔補上：{t} 層")
            except (ValueError, OSError, json.JSONDecodeError):
                t = None
        if t:
            o["tier"] = t
    return notes


def _ind_alloc_text(v: dict) -> str:
    """主力子產業的配置說明（v3.2.1）：本子產業自己的持股與權重，以及由其他子產業遞補的名額。"""
    own, fill = v.get("own_codes") or [], v.get("fill_codes") or []
    txt = (f"本子產業持股 {len(own)} 檔（{'、'.join(own)}），合計權重 {_pct(v.get('own_weight') or 0)}" if own
           else "本子產業持股 0 檔（A、B 層沒有可買的股票）")
    if fill:
        txt += f"；{len(fill)} 個名額由其他子產業 C 層遞補（{'、'.join(fill)}）"
    return txt


def _cap(refs: list[str], n: int = 10) -> list[str]:
    return list(dict.fromkeys(r for r in refs if r))[:n]


def _market_view(regime: dict, decisions: list[dict], state: dict, prev_close: dict, basis: list[str],
                 cash_t: float, n_ind: int) -> dict:
    nav = float(state["nav"])
    p = dor.project(state, dor.derive_orders(decisions, state, prev_close), prev_close)
    nf, cash = p["net_flow"], p["cash_pct"]
    tol = config.POSTURE_HOLD_TOLERANCE * nav
    intent = "hold" if abs(nf) <= tol * 0.99 else ("increase" if nf > 0 else "reduce")
    lo = max(0.0, math.floor((cash - 0.01) * 1000) / 1000)
    hi = min(config.CASH_DECLARE_MAX, math.ceil((cash + 0.01) * 1000) / 1000)
    label = regime.get("label", "neutral")
    stance = {"risk_on": "aggressive", "risk_off": "defensive"}.get(label, "neutral")
    parts = regime.get("parts") or {}
    pt = "、".join(f"{k} {v:g}" for k, v in parts.items() if v is not None) or "沒有市場層資料"
    return {"basis_refs": basis,
            "logic": (f"市場狀態依風險表市場項（TAIEX 對 MA20、波動率百分位、美股前一晚）加權為 {regime.get('score')}"
                      f"（{pt}），判定 {label}；市場狀態只影響風險控管分數；目標現金依 TAIEX 5 日報酬調整（3%–10%，第一天 6%）。"
                      f"依產業動能選 {n_ind} 個主力子產業，目標現金 {_pct(cash_t)}；以 T-1 收盤價試算，"
                      f"委託淨{'買' if nf >= 0 else '賣'} {abs(nf):,.0f} 元、委託後現金 {_pct(cash)}、持股 {p['n_holdings']} 檔"),
            "regime": label, "stance": stance,
            "posture": {"net_exposure_intent": intent, "target_cash_pct_range": [lo, hi]},
            "counter_evidence": _market_ce(label, regime.get("score"), intent, cash_t)}


def _market_ce(label: str, score, intent: str, cash_t: float) -> str | None:
    """與研判相反的市場訊號（v3.2.1）：市場狀態與本日淨買賣方向相反時寫出。"""
    if label == "risk_off" and intent == "increase":
        return (f"市場狀態為 risk_off（風險表市場項加權 {score}），但本隊規則的目標現金只依 TAIEX 5 日報酬調整"
                f"（今日 {_pct(cash_t)}），仍淨買進；下跌風險由個股停損、籌碼與 MA20 出場控管")
    if label == "risk_on" and intent == "reduce":
        return f"市場狀態為 risk_on（風險表市場項加權 {score}），但今日因出場與週調整淨賣出"
    return None


def stock_ce(s: dict | None, tier: str | None, P) -> str | None:
    """個股的反向訊號（v3.2.1）：技術分或籌碼為負、收盤低於 MA20、籌碼接近出場門檻、放寬層級。"""
    if not s:
        return None
    out = []
    t = (s.get("tech") or {}).get("score")
    ch = (s.get("chips") or {}).get("score")
    gap = (s.get("raw") or {}).get("ma20_gap")
    if t is not None and t < 0:
        out.append(f"技術面分數 {t} 為負")
    if ch is not None and ch < 0:
        ex = P.strategy["exits"]["chips_exit_max"]
        out.append(f"籌碼分數 {ch} 為負" + (f"，距出場門檻 {ex:g} 不到 10 分" if ch - ex < 10 else ""))
    if gap is not None and gap < 0:
        mt = P.strategy["exits"].get("ma20_break_tiers")
        txt = f"收盤低於 MA20（距離 {gap:.2%}）"
        if mt is None or tier in mt:                         # MA20 出場只適用 A、B 層（策略組 10/27；v3.2.3 Q-1029-05）
            txt += f"；連續 {P.strategy['exits']['ma20_break_days']} 日跌破 MA20 會出場"
        out.append(txt)
    if tier in ("C", "D"):
        out.append(f"{'C 層' if tier == 'C' else '最後補足層'}只要求 AIMomentumScore 與當日漲幅，未通過 A、B 層的技術條件")
    return "；".join(out)[:500] or None


def build(run, *, scores: dict | None = None, P=None, etf_holdings: dict | None = None,
          save: bool = True, exclude: set[str] | None = None) -> dict:
    """依 run（run_all.DailyRun）產生共同格式。測試可傳入 scores、P、etf_holdings。

    - exclude：當日不買進的代號（A6 LLM 否決；只影響新買進，名額由配置規則遞補）
    - save=False：不存 state/scores_<d>.json 與 state/strategy_<d>.json；要存時呼叫 save_artifacts(結果)
    回傳值另含 "_scores"、"_strategy"、"_scores_computed"（給 A6 重跑與存檔用，run_all 不讀）。
    """
    P = P or scoring.load_params()
    d = run.prev_date
    veto = {str(c) for c in (exclude or ())}
    computed = scores is None
    if scores is None:
        if not run.features_path or not Path(run.features_path).exists():
            raise _unavailable(f"沒有 {d} 的特徵表（評分引擎需要 T-1 的特徵）")
        try:
            scores = scoring.score_day(d, params=P)
        except FileNotFoundError as e:
            raise _unavailable(str(e))
        stale = sum(1 for s in scores["stocks"].values() if any("特徵日期" in f for f in s["eligibility_fails"]))
        if stale > len(scores["stocks"]) / 2:
            raise _unavailable(f"特徵表多數股票的日期不是 {d}（{stale} 檔），評分引擎不使用過期資料")
        if save:
            scoring.save_scores(scores)
    imap = scoring.load_industry_map()
    subs = {c: v["sub_industry"] for c, v in imap.items()}
    state, prev_close = run.state, run.prev_close
    nav = float(state["nav"])
    holdings = {str(c): int(s) for c, s in (state.get("holdings") or {}).items() if int(s) > 0}
    notes: list[str] = []

    # 持股紀錄
    prev = ex.load_strategy(d)
    official = ex.load_official(d)
    atr = {c: s["raw"].get("atr_pct") for c, s in scores["stocks"].items()}
    planned = (prev.get("planned") or {}).get(d.isoformat())
    below = {c: (s["raw"].get("ma20_gap") is not None and s["raw"]["ma20_gap"] < 0) for c, s in scores["stocks"].items()}
    strat = ex.update_positions(prev, state, d, official, atr, planned, subs, P, corp=ex.load_corp_actions(d),
                                below_ma20=below)
    positions = strat["positions"]
    notes += fill_tiers(positions, (prev.get("planned_tiers") or {}).get(d.isoformat()) or {})

    # 出場與每週調整
    plan = ex.ExitPlan()
    industries = None
    weekly_run = False
    best_prev = (strat.get("weekly") or {}).get("best")
    if holdings:
        wk = strat.get("weekly") or {}
        plan = ex.daily_exits(positions, scores, state, prev_close, P, d=d, main_subs=wk.get("selected"),
                              best=best_prev)
        strat["weekly"] = ex.record_stops(wk, plan, positions)
        selected = scoring.select_industries(scores, P)["selected"]
        if ex.is_week_end(d) or not (strat.get("weekly") or {}).get("selected"):
            weekly_run = True
            best_prev = al.pick_best(scores, P, set(plan.sells) | veto)
            strat["weekly"] = ex.weekly_adjust(plan, positions, scores, state, strat.get("weekly") or {}, P,
                                               selected, imap, best=best_prev)
            notes.append(f"每週調整（{d}）：本週主力子產業 {'、'.join(selected)}；全池最佳 {'、'.join(best_prev) or '無'}")
        industries = [s for s in strat["weekly"]["selected"] if s not in plan.demoted]
    kept_roles = {c: (positions.get(c) or {}).get("role", "main") for c in plan.keep}
    total_max = P.strategy["holdings"]["total_max"]

    pend = ex.pending_exits(positions, set(holdings), P) if holdings else {}   # 含今天要賣的（換股續抱時也要套用，v3.2.7）
    if pend and weekly_run:
        notes.append("出場計數已開始累計的續抱股，今天不加碼（可以減碼；v3.2.5）："
                     + "；".join(f"{c}（{w}）" for c, w in pend.items() if c not in plan.trims and c in plan.keep))

    def fixed_w(pl) -> dict[str, float]:
        """減碼目標＋停損暫停而續抱的股票（權重固定在目前，不加碼，策略組 10/31）。"""
        out = {c: tw for c, (tw, _) in pl.trims.items()}
        for c in pl.paused:
            if c in holdings and c not in out and prev_close.get(c):
                out[c] = holdings[c] * prev_close[c] / float(state["nav"])
        return out
    # 冷卻期（策略組 10/31）：籌碼、停損、MOPS、C／D 層 AI 轉弱出場的股票，出場後 3 個交易日內不由 C、D 層買回
    if "exits_log" in prev:
        exits_log = dict(prev.get("exits_log") or {})
    else:
        exits_log, n_bf = ex.backfill_exits_log(d, set(holdings))
        notes += n_bf
    cool = ex.cooldown_codes(exits_log, run.trade_date, P)
    cool_set = set(cool) - set(holdings)
    if cool_set:
        notes.append("冷卻期（出場後 3 個交易日內不由 C、D 層買回；A、B 層重新符合資格仍可買）："
                     + "、".join(f"{c}（{cool[c]['date']} {cool[c]['type']}）" for c in sorted(cool_set)))
    for _ in range(40):
        try:
            a = al.allocate(scores, state, prev_close, P, keep=plan.keep if holdings else None,
                            exclude=set(plan.sells) | veto, etf_holdings=etf_holdings, industries=industries,
                            kept_roles=kept_roles, trim_to=fixed_w(plan),
                            weekly=weekly_run, best=best_prev, max_total=10 ** 6, cooldown=cool_set, no_add=set(pend))
        except al.InsufficientCandidates as e:
            raise _unavailable(f"配置失敗：{e}")
        over = len(a.shares) - total_max
        if over <= 0 or not holdings:
            break
        # 超過 30 檔（T12）：先賣降碼子產業／減碼中 AIMomentumScore 最低的續抱股，再交給 allocate 刪新買進
        demoted_kept = sorted((c for c in plan.keep if (positions.get(c) or {}).get("sub_industry") in plan.demoted
                               or c in plan.trims), key=lambda c: (st_ai(scores, c), c))
        if not demoted_kept:
            a = al.allocate(scores, state, prev_close, P, keep=plan.keep, exclude=set(plan.sells) | veto,
                            etf_holdings=etf_holdings, industries=industries, kept_roles=kept_roles,
                            trim_to=fixed_w(plan), weekly=weekly_run, best=best_prev,
                            cooldown=cool_set, no_add=set(pend))
            break
        c = demoted_kept[0]
        plan.sells[c] = f"持股會超過 {total_max} 檔：賣出降碼子產業中分數最低的 {c}（T12）"
        plan.kinds[c] = "t12"
        plan.trims.pop(c, None)
        plan.keep.discard(c)
        kept_roles.pop(c, None)
    # 每週換股：補足層（C、D 層）要買的股票分數低於「第 5 名以後」要賣的持股時，改為續抱該持股（v3.2.3，Q-1102-01）
    if weekly_run and holdings and P.strategy["weights"].get("keep_better_than_fill"):
        swap_out: set[str] = set()
        for _ in range(10):
            c5 = sorted((c for c, k in plan.kinds.items() if k == "c5" and c in plan.sells and c not in pend),   # 出場倒數中不續抱（v3.2.7，3231）
                        key=lambda c: (-st_ai(scores, c), c))
            fills = [c for c in a.shares if c not in holdings and a.tiers.get(c) in ("C", "D")]
            if not c5 or not fills:
                break
            k_c, f_c = c5[0], min(fills, key=lambda c: (st_ai(scores, c), c))
            if st_ai(scores, k_c) <= st_ai(scores, f_c):
                break
            plan.sells.pop(k_c)
            plan.kinds.pop(k_c, None)
            plan.keep.add(k_c)
            kept_roles[k_c] = (positions.get(k_c) or {}).get("role", "main")
            swap_out.add(f_c)
            b = al.allocate(scores, state, prev_close, P, keep=plan.keep, exclude=set(plan.sells) | veto | swap_out,
                            etf_holdings=etf_holdings, industries=industries, kept_roles=kept_roles,
                            trim_to=fixed_w(plan), weekly=weekly_run, best=best_prev,
                            max_total=10 ** 6, cooldown=cool_set, no_add=set(pend))
            if len(b.shares) > total_max:
                plan.sells[k_c], plan.kinds[k_c] = "每週調整：第 5 名以後換股（C5）", "c5"
                plan.keep.discard(k_c)
                kept_roles.pop(k_c, None)
                break
            a = b
            notes.append(f"每週調整：{k_c}（AIMomentumScore {st_ai(scores, k_c):.1f}）原本因第 5 名以後換股要賣出，"
                         f"但補足層要買的 {f_c}（{st_ai(scores, f_c):.1f}）分數較低 → 續抱 {k_c}、不買 {f_c}（v3.2.3）")
    strat["exits_log"] = ex.update_exits_log(exits_log, plan, run.trade_date)
    if not holdings:
        strat["weekly"] = {"date": d.isoformat(), "selected": [v["sub_industry"] for v in a.industries],
                           "out_weeks": {}, "week_stops": {}, "best": list(a.best)}
    notes += a.notes + plan.notes
    if veto:
        notes.append(f"當日不買進（LLM 否決）：{'、'.join(sorted(veto))}；名額依配置規則遞補")

    # ---- 事實層 ----
    new_codes = [c for c in a.shares if c not in holdings]
    news_on = scores.get("news_mode", "off") == "on"          # 只有新聞真的計分時才引用新聞事實（shadow 不引用）
    reserve = max(config.OBS_RESERVED, len(scores.get("industries") or []) + (config.OBS_NEWS_MAX if news_on else 0))
    facts = obs.build_facts(run.trade_date, state, prev_close, run.price_sources, run.price_ref,
                            candidates=new_codes, features_path=run.features_path,
                            official_path=Path(config.OFFICIAL_DIR) / f"{d.isoformat()}.csv",
                            universe=run.universe,
                            chips_path=Path(config.CHIPS_DIR) / f"{d.isoformat()}.csv",
                            market_path=Path(config.MARKET_DIR) / f"{d.isoformat()}.json",
                            reserve=reserve)
    notes += facts.notes
    notes += add_industry_facts(facts, scores, d)
    if news_on:
        items = obs.load_news_items(Path(config.NEWS_SCORES_DIR) / f"{d.isoformat()}_items.jsonl")
        if items:
            order = list(plan.sells) + list(plan.trims) + new_codes + sorted(holdings)
            added = obs.add_news(facts, items, order)
            notes.append(f"新聞事實：{sum(len(v) for v in added.values())} 則（{len(added)} 檔）")
        else:
            notes.append(f"新聞模式 {scores.get('news_mode')}，但沒有 {d} 的新聞分數明細（{config.NEWS_SCORES_DIR}），不引用新聞")
    market_refs = facts.market_obs or [facts.observations[0]["obs_id"]]

    def stock_refs(c: str) -> list[str]:
        s = scores["stocks"].get(c) or {}
        return _cap((facts.refs_for(c) or market_refs[:1]) + [facts.group_obs.get(s.get("sub_industry"))]
                    + facts.news_obs.get(c, []))

    st = scores["stocks"]
    inferences, decisions, no_trade = [], [], []
    ind_inf: dict[str, str] = {}
    for i, v in enumerate(a.industries, start=1):
        iid = f"I_ind_{i}"
        ind_inf[v["sub_industry"]] = iid
        it = next((x for x in scores["industries"] if x["sub_industry"] == v["sub_industry"]), {})
        p = it.get("parts") or {}
        inferences.append({
            "inf_id": iid, "premise_refs": _cap([facts.group_obs.get(v["sub_industry"])] + market_refs),
            "logic": (f"產業動能分數（RS20 百分位 {p.get('rs20')}、RS5 百分位 {p.get('rs5')}、籌碼 {p.get('chips')}、"
                      f"技術面健康度 {p.get('tech_health')}）加權為 {it.get('score')}，在 14 個子產業排第 {it.get('rank')} 名；"
                      f"入選方式：{v['level']}；" + _ind_alloc_text(v)),
            "conclusion": f"{v['sub_industry']} 列為主力子產業",
            "counter_evidence": (("本子產業沒有可買的股票（A、B 層 0 檔），"
                                  + ("名額由其他子產業的股票遞補" if v.get("fill_codes") else "名額空出、預算改分給其他持股"))
                                 if not v.get("own_codes") else None)})

    def stock_logic(c: str) -> str:
        s = st.get(c)
        if not s:
            return f"{c} 不在評分範圍"
        t = s["tech"]
        return (f"{c} {s['name']}（{s['sub_industry']}）AIMomentumScore {s['ai_momentum']}："
                f"技術面 {t['score']}（ADX ×{t['adx_coef']:g}、過熱扣 {t['overheat']:g}）、籌碼 {s['chips']['score']}、"
                f"風險控管 {s['risk']['score']}、產業動能 {s['ai_parts'].get('industry')}")

    for c, why in sorted(plan.sells.items()):
        iid = f"I_sell_{c}"
        inferences.append({"inf_id": iid, "premise_refs": stock_refs(c),
                           "logic": f"{why}。{stock_logic(c)}"[:1000], "conclusion": f"{c} 全數出清",
                           "counter_evidence": None})
        decisions.append({"decision_id": f"D_sell_{c}", "ticker": c, "action": "SELL_ALL", "target_weight": 0.0,
                          "inference_refs": [iid]})
    for c, (tw, why) in sorted(plan.trims.items()):
        iid = f"I_trim_{c}"
        inferences.append({"inf_id": iid, "premise_refs": stock_refs(c),
                           "logic": f"{why}。{stock_logic(c)}"[:1000], "conclusion": f"{c} 減碼至 {_pct(tw)}",
                           "counter_evidence": None})
        decisions.append({"decision_id": f"D_trim_{c}", "ticker": c, "action": "TRIM", "target_weight": tw,
                          "inference_refs": [iid]})
    roles_txt = {"main": "主力子產業持股", "best": "全池最佳", "main+best": "主力子產業持股兼全池最佳",
                 "fill": "遞補其他子產業的名額"}
    tier_txt = {"A": "A 層（通過買進門檻與籌碼條件）", "B": "B 層（技術面 ≥ 30 的放寬條件）", "C": "C 層（全池遞補）",
                "D": f"最後補足層（A／B／C 層不足 {P.strategy['holdings']['total_min']} 檔時，暫定）"}

    def role_line(c: str) -> str:
        role = a.roles.get(c, "main")
        rk = a.slot_rank.get(c)
        parts = [f"角色：{roles_txt.get(role, role)}"]
        if a.tiers.get(c):
            parts.append(tier_txt.get(a.tiers[c], a.tiers[c]))
        if rk:
            ss = a.slot_sub.get(c)
            own = (st.get(c) or {}).get("sub_industry")
            where = f"{ss} 的" if ss and ss != own else "所屬子產業的"
            parts.append(f"占用{where}第 {rk} 個名額（排名權重 {_pct(P.strategy['weights']['rank_weights'][rk - 1])} × 可投資預算）")
        if "best" in role:
            parts.append(f"全池最佳加權 {_pct(P.strategy['weights']['best_weight'])}（合併上限 {_pct(P.strategy['weights']['combined_cap'])}）")
        return "；".join(parts)

    for c in new_codes:
        s = st[c]
        iid = f"I_buy_{c}"
        inferences.append({"inf_id": iid, "premise_refs": stock_refs(c),
                           "logic": (f"{stock_logic(c)}；{role_line(c)}；"
                                     f"目標權重 {_pct(a.weights[c])}，不超過個股上限 {_pct(al.stock_cap(c, s, P))}")[:1000],
                           "conclusion": f"新建 {c} 至 {_pct(a.weights[c])}",
                           "counter_evidence": stock_ce(s, a.tiers.get(c), P)})
        refs = [iid] + ([ind_inf[s["sub_industry"]]] if s["sub_industry"] in ind_inf else [])
        decisions.append({"decision_id": f"D_buy_{c}", "ticker": c, "action": "BUY",
                          "target_weight": a.target_weight[c], "inference_refs": refs,
                          "risk_check": f"權重 {_pct(a.weights[c])} ≤ 上限 {_pct(al.stock_cap(c, s, P))}"})
    for c, n in sorted(a.adjust.items()):                   # 每週調整：續抱股依新排名加碼／減碼（差 ≥ 0.5 個百分點，U15）
        if c in plan.sells or c in plan.trims:
            continue
        cur = holdings[c]
        w0, w1 = cur * prev_close[c] / nav, n * prev_close[c] / nav
        act = "ADD" if n > cur else "TRIM"
        iid = f"I_adj_{c}"
        inferences.append({"inf_id": iid, "premise_refs": stock_refs(c),
                           "logic": (f"每週調整：{stock_logic(c)}；{role_line(c)}；目標權重由 {_pct(w0)} 調整為 {_pct(w1)}，"
                                     f"差距 ≥ {_pct(P.strategy['weights']['adjust_min'])} 才下單（U15）")[:1000],
                           "conclusion": f"{c} {'加碼' if act == 'ADD' else '減碼'}至 {_pct(w1)}", "counter_evidence": None})
        decisions.append({"decision_id": f"D_adj_{c}", "ticker": c, "action": act,
                          "target_weight": a.target_weight[c], "inference_refs": [iid],
                          **({"risk_check": f"權重 {_pct(w1)} ≤ 上限 {_pct(al.stock_cap(c, st.get(c), P))}"} if act == "ADD" else {})})
    decided = {x["ticker"] for x in decisions}
    keep_list = [c for c in sorted(holdings) if c not in decided]
    if keep_list:
        iid = "I_keep"
        warn = "；".join(f"{c} {w}" for c, w in plan.warnings.items())
        inferences.append({"inf_id": iid, "premise_refs": market_refs,
                           "logic": ("續抱規則：未觸發停損（買進價 × 92% 與買進價 − 2.5 × ATR 取高者，再與移動停損取高者）、"
                                     f"籌碼分數連續 {P.strategy['exits'].get('chips_exit_days') or 1} 日 < −20、"
                                     f"連續 {P.strategy['exits']['ma20_break_days']} 日跌破 MA20（{'、'.join(P.strategy['exits'].get('ma20_break_tiers') or ['所有'])} 層持股）"
                                     + ((lambda AE: f"、AIMomentumScore 連續 {AE['days']} 日 < {AE['min']:g}（{'、'.join(AE.get('tiers') or [])} 層持股）")(P.strategy["exits"]["ai_exit"])
                                        if P.strategy["exits"].get("ai_exit") else "")
                                     + ("、持有 20 日到期" if P.strategy["exits"].get("max_hold_days") else "")
                                     + "、MOPS 重大負面與個股上限，"
                                     "且每週調整權重差距未達 0.5 個百分點的持股維持不動，以避免不必要的交易成本（選股設計 B8、B9）"
                                     + (f"；{warn}" if warn else ""))[:1000],
                           "conclusion": f"{len(keep_list)} 檔續抱", "counter_evidence": None})
        for c in keep_list:
            o = positions.get(c) or {}
            stop = f"，停損價 {o['stop']:.2f}" if o.get("stop") else ""
            no_trade.append({"ticker": c, "reason_refs": [iid],
                             "reason": f"續抱，權重 {_pct(holdings[c] * prev_close[c] / nav)}{stop}"[:300]})

    mv = _market_view(scores["regime"], decisions, state, prev_close, market_refs, a.cash_target, len(a.industries))

    # T 日每檔的角色（明天更新持股紀錄用）
    roles_t = {c: a.roles.get(c, (positions.get(c) or {}).get("role", "main")) for c in a.shares}
    strat.setdefault("planned", {})
    strat["planned"] = {run.trade_date.isoformat(): roles_t}
    strat["planned_tiers"] = {run.trade_date.isoformat(): {c: a.tiers.get(c) for c in a.shares if a.tiers.get(c)}}
    if save:
        ex.save_strategy(strat)
    notes.append(f"評分引擎：入選子產業 {len(a.industries)} 個、新買 {len(new_codes)} 檔、賣出 {len(plan.sells)} 檔、"
                 f"減碼 {len(plan.trims)} 檔、續抱 {len(keep_list)} 檔；目標現金 {_pct(a.cash_target)}"
                 + (f"；放寬：{'；'.join(a.steps)}" if a.steps else ""))
    payload = facts.payload()
    return {"agent": AGENT_NAME, "mode": "day1" if not holdings else ("weekly" if plan.weekly else "daily"),
            "sources": payload["sources"], "observations": payload["observations"], "market_view": mv,
            "inferences": inferences, "decisions": decisions, "no_trade_decisions": no_trade, "notes": notes,
            "model_provider": config.FALLBACK_MODEL_PROVIDER, "model_version": config.SCORING_MODEL_VERSION,
            "_scores": scores, "_strategy": strat, "_scores_computed": computed}


def save_artifacts(plan: dict) -> None:
    """存 build(save=False) 的分數與持股紀錄（A6 採用最後版本後才存），並拿掉內部欄位。"""
    if plan.get("_scores_computed") and plan.get("_scores") is not None:
        scoring.save_scores(plan["_scores"])
    if plan.get("_strategy") is not None:
        ex.save_strategy(plan["_strategy"])
    strip_private(plan)


def strip_private(plan: dict) -> dict:
    for k in [k for k in plan if k.startswith("_")]:
        plan.pop(k)
    return plan


def decide(run, feedback: dict | None = None) -> dict:
    """run_all 的決策來源介面。"""
    return strip_private(build(run))
