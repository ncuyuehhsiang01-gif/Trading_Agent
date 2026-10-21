"""A4：每日一鍵執行（依每日循環產出交易日 T 的 D-Plan）。

用法（contracts.md ⑦）：
    python run_all.py [--phase evening|morning] [--now YYYY-MM-DDTHH:MM] [--no-submit] [--offline]

    --phase    evening（晚上主跑）或 morning（清晨重算）；不指定時依時間判斷（config.MORNING_BEFORE 以前為清晨）
    --now      以指定的台北時間執行（模擬過去或未來的某一天，M2 用）
    --no-submit 只產出、不提交（提交步驟尚未實作，目前都只產出，由輪值人上傳）
    --offline  不連網：略過官方價量收集、特徵表與 yfinance，只用已存在的檔案

晚上（evening）的步驟：
    ① trade_calendar        算出 T 與 T-1
    ② collect_daily.collect  收集 T-1 官方價量（B）
    ③ ledger.settle          T-1 結算後的帳務狀態 ③（B）；DataPack 未就緒時重試，仍不行改用自算帳務，
                             再不行改用前一份 ③ 並只交保底版
    ④ features.build         T-1 特徵表（B）
    ⑤ T-1 收盤價             官方價量 → DataPack 持股收盤價 → yfinance 未還原收盤價（逐檔取第一個有的）
    ⑥ 決策來源               依 config.DECISION_SOURCES 依序嘗試（預設 LLM → 保底 2）；每個來源都走同一個出口
                             derive_orders → build_dplan → check_dplan；可重寫的來源（LLM）不通過時附錯誤訊息
                             退回，最多 config.LLM_MAX_REWRITES 次
    ⑦ 存檔                   output/D-Plan_<team>_<T>.json → logs/submissions.csv（介面 ⑤）→ logs/run_history.csv

清晨（morning）：同樣跑 ①～⑤（TWSE 收盤資料晚更新，清晨才齊全），再用新的價格重算昨晚 D-Plan 的股數：
    股數相同 → 保留原檔；不同 → 同檔名重新產出（需要重繳）；原檔不存在或不再通過檢查 → 重跑 ⑥。

決策來源的介面（A6 的 agent_llm.decide、A8／A9 的評分引擎照這個寫）：
    decide(run: DailyRun, feedback: dict | None) -> dict
    - run 提供 trade_date、prev_date、state、prev_close、price_sources、price_ref、features_path、universe
    - feedback：第一次為 None；重寫時為 {"attempt": n, "errors": [錯誤訊息], "dplan": 重新編號後的 D-Plan}
    - 回傳決策來源共同格式（contracts.md 附錄，不含 orders），可另外帶 model_provider、model_version、
      input_tokens、output_tokens、tool_use_count
    - 暫時無法使用（尚未實作、缺資料、沒有金鑰）時 raise SourceUnavailable，run_all 直接改試下一個來源

結束代碼：0 = 主要決策來源（LLM 或評分引擎）的 D-Plan 通過檢查並存檔；2 = 改交保底版；1 = 沒有產出。
"""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import importlib
import importlib.util
import json
import os
import sys
import time
import traceback
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

import config
import trade_calendar as tc
from derive_orders import derive_orders
from dplan_builder import build_dplan, dplan_filename, get_code_version, make_agent_metadata, save_dplan
from dplan_check import check_dplan

ROOT = Path(__file__).resolve().parent
EXIT_PRIMARY, EXIT_NONE, EXIT_FALLBACK, EXIT_SKIPPED = 0, 1, 2, 3
FALLBACK = "fallback"

HISTORY_FIELDS = ["run_at", "phase", "trade_date", "prev_date", "code_version", "collect", "settle",
                  "state_source", "features", "prices", "sources_tried", "kind", "n_orders", "n_errors",
                  "file", "exit_code", "seconds", "notes"]
SUBMISSION_FIELDS = ["trade_date", "file", "sha256", "kind", "generated_at", "submitted_at", "status"]


class SourceUnavailable(RuntimeError):
    """決策來源目前無法使用（尚未實作、缺資料、沒有金鑰）；run_all 直接改試下一個來源。"""


def _p(rel) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else ROOT / p


def _rel(path) -> str:
    """紀錄用路徑：在專案資料夾內就寫相對路徑（/ 分隔）。"""
    p = Path(path).resolve()
    try:
        return p.relative_to(ROOT).as_posix()
    except ValueError:
        return p.as_posix()


def _short(e: BaseException) -> str:
    return f"{type(e).__name__}：{e}"


# ----------------------------------------------------------------------
# 一次執行的狀態
# ----------------------------------------------------------------------

@dataclass
class DailyRun:
    phase: str
    trade_date: date
    prev_date: date
    offline: bool = False
    no_submit: bool = False
    now_override: datetime | None = None
    started_mono: float = field(default_factory=time.monotonic)
    started_at: datetime | None = None
    universe: list[dict] = field(default_factory=list)
    state: dict | None = None
    state_source: str = ""
    state_stale: bool = False              # True：用的是 T-1 以前的帳務，只交保底版
    prev_close: dict[str, float] = field(default_factory=dict)
    price_sources: list[dict] = field(default_factory=list)
    price_ref: dict[str, int] = field(default_factory=dict)
    price_origin: dict[str, int] = field(default_factory=dict)
    features_path: str | None = None
    steps: dict[str, str] = field(default_factory=dict)
    tried: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def clock(self) -> datetime:
        """現在的台北時間；--now 模擬時為模擬時間加上已經過的秒數。"""
        if self.now_override is None:
            return tc.now_taipei()
        return self.now_override + timedelta(seconds=time.monotonic() - self.started_mono)

    def note(self, msg: str) -> None:
        print(f"  · {msg}")
        self.notes.append(msg)


@dataclass
class Result:
    exit_code: int
    kind: str | None = None
    file: str | None = None
    dplan: dict | None = None
    errors: list[str] = field(default_factory=list)
    run: DailyRun | None = None


# ----------------------------------------------------------------------
# ② ③ ④ B 的步驟
# ----------------------------------------------------------------------

def _summary(res: dict) -> str:
    if res.get("ok"):
        return "OK"
    missing = res.get("missing") or []
    return f"缺 {len(missing)}" if missing else "WARN"


def step_collect(run: DailyRun, collect_fn: Callable | None) -> None:
    if run.offline:
        run.steps["collect"] = "skip"
        return
    try:
        if collect_fn is None:
            import collect_daily
            collect_fn = collect_daily.collect
        res = collect_fn(run.prev_date)
        run.steps["collect"] = _summary(res)
        if res.get("missing"):
            run.note(f"官方價量 {run.prev_date} 缺 {len(res['missing'])} 檔（之後改用其他價格來源）")
    except Exception as e:
        run.steps["collect"] = "FAIL"
        run.note(f"官方價量收集失敗，改用已存在的檔案與其他價格來源：{_short(e)}")


def _initial_state(d: date) -> dict:
    cap = float(config.INITIAL_CAPITAL)
    return {"as_of": d.isoformat(), "nav": cap, "cash": cap, "holdings": {}, "reconciled": False,
            "source": "initial"}


def _latest_state_before(t: date) -> dict | None:
    """state/ 中 as_of 早於 T 的最新一份 ③。"""
    best = None
    for p in _p(config.STATE_DIR).glob("portfolio_*.json"):
        try:
            d = date.fromisoformat(p.stem.split("_", 1)[1])
        except ValueError:
            continue
        if d < t and (best is None or d > best[0]):
            best = (d, p)
    if best is None:
        return None
    with open(best[1], encoding="utf-8-sig") as f:
        return json.load(f)


def _write_state(state: dict) -> str:
    p = _p(config.STATE_DIR) / f"portfolio_{state['as_of']}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    return str(p)


def _no_datapack() -> Path:
    return _p(config.STATE_DIR) / "_no_datapack_.json"


def catch_up_settle(run: DailyRun, settle_fn: Callable) -> None:
    """帳務斷鏈時（最新一份 ③ 早於 T-1 的前一個交易日，例如試運行少跑一天），依序補結算中間缺的交易日。

    每一天先照常結算（有 DataPack 就用），失敗再改自算；任何一天補不了就停止，交給後面的正常流程處理。
    """
    d = run.prev_date
    latest = _latest_state_before(d)
    if latest is None or not latest.get("as_of"):
        return
    try:
        last = date.fromisoformat(str(latest["as_of"]))
        gap = tc.trade_dates_between(last + timedelta(days=1), tc.prev_trade_date(d))
    except Exception as e:
        run.note(f"帳務斷鏈檢查失敗（{_short(e)}），略過自動補結算")
        return
    if not gap:
        return
    if len(gap) > config.SETTLE_CATCHUP_MAX_DAYS:
        run.note(f"帳務斷鏈：最新帳務是 {last}，缺 {len(gap)} 個交易日，超過自動補結算上限 "
                 f"{config.SETTLE_CATCHUP_MAX_DAYS} 天；請依序手動執行 python ledger.py --date <日期>")
        return
    for x in gap:
        try:
            res = settle_fn(x)
        except Exception:
            try:
                res = settle_fn(x, datapack=_no_datapack())
            except Exception as e2:
                run.note(f"帳務斷鏈：自動補結算 {x} 失敗（{_short(e2)}），停止補結算")
                return
        run.note(f"帳務斷鏈：已自動補結算 {x}（{(res.get('state') or {}).get('source', '')}）")


def step_settle(run: DailyRun, settle_fn: Callable | None, sleep: Callable[[float], None]) -> None:
    """取得 T-1 結算後的 ③，存在 run.state。"""
    from ledger import DataPackNotReady
    if settle_fn is None:
        import ledger
        settle_fn = ledger.settle
    catch_up_settle(run, settle_fn)
    d = run.prev_date
    last = None
    for attempt in range(config.SETTLE_RETRIES + 1):
        try:
            res = settle_fn(d)
            run.state = res["state"]
            run.state_source = run.state.get("source", "")
            run.steps["settle"] = "OK" if res.get("ok") else "WARN"
            for n in (res.get("notes") or [])[:8]:
                run.note(f"帳務：{n}")
            return
        except DataPackNotReady as e:
            last = e
            if attempt < config.SETTLE_RETRIES:
                run.note(f"DataPack 尚未有結算資料，{config.SETTLE_RETRY_WAIT_SEC} 秒後重試（第 {attempt + 1} 次）")
                sleep(config.SETTLE_RETRY_WAIT_SEC)
                continue
            # 重試仍不行：改用自算帳務（不讀 DataPack）
            try:
                res = settle_fn(d, datapack=_no_datapack())
                run.state = res["state"]
                run.state_source = run.state.get("source", "self")
                run.steps["settle"] = "SELF"
                run.note(f"DataPack 仍未就緒（{e}）；暫用自算帳務（未核對），DataPack 就緒後請重跑")
                return
            except Exception as e2:
                last = e2
            break
        except Exception as e:
            last = e
            break

    # 結算失敗：沒有任何帳務且還沒開賽 → 全現金起始；否則用前一份 ③ 並只交保底版
    prev = _latest_state_before(run.trade_date)
    if prev is None and run.trade_date <= date.fromisoformat(config.FIRST_TRADE_DATE):
        run.state = _initial_state(d)
        run.state_source = "initial"
        run.steps["settle"] = "INIT"
        path = _write_state(run.state)
        run.note(f"無法結算 {d}（{_short(last)}），且找不到任何帳務；視為第一天，以全現金 "
                 f"{config.INITIAL_CAPITAL:,} 元起始並寫出 {_rel(path)}")
        return
    run.steps["settle"] = "FAIL"
    if prev is None:
        run.note(f"無法結算 {d}（{_short(last)}），也找不到 {run.trade_date} 以前的任何帳務，無法產出 D-Plan")
        return
    if prev.get("as_of") == d.isoformat():      # 今天稍早已結算過 T-1（例如晚上成功、清晨失敗）
        run.state, run.state_source = prev, f"{prev.get('source', '')}（沿用已存的 {d} 帳務）"
        run.steps["settle"] = "REUSE"
        run.note(f"無法重新結算 {d}（{_short(last)}）；沿用已存的 {d} 帳務")
        return
    run.state, run.state_source, run.state_stale = prev, f"stale:{prev.get('as_of')}", True
    run.note(f"無法結算 {d}（{_short(last)}）；改用 {prev.get('as_of')} 的帳務，今天只交保底版")


def first_day_guard(run: DailyRun) -> None:
    """開賽第一天（T = FIRST_TRADE_DATE）：帳務不是來自 DataPack 時，不接續試運行的自算帳務，一律以全現金起始。

    試運行（10/19–10/25）的持股只是演練；官方帳戶第一天是 10 億元全現金。試運行最後一份 ③ 另存為
    portfolio_<T-1>.trial.json（run_all 與 ledger 都不會讀），再寫出全現金的 portfolio_<T-1>.json。
    """
    if run.trade_date != date.fromisoformat(config.FIRST_TRADE_DATE):
        return
    st = run.state or {}
    if st.get("source") == "datapack" or (st.get("source") == "initial" and not st.get("holdings")):
        return
    d = run.prev_date
    path = _p(config.STATE_DIR) / f"portfolio_{d}.json"
    trial = path.with_name(f"portfolio_{d}.trial.json")
    if path.exists() and not trial.exists():
        trial.write_bytes(path.read_bytes())
    run.state, run.state_source, run.state_stale = _initial_state(d), "initial", False
    run.steps["settle"] = "INIT"
    _write_state(run.state)
    run.note(f"開賽第一天：帳務不是來自 DataPack（{st.get('source') or '無'}），不接續試運行的持股，以全現金 "
             f"{config.INITIAL_CAPITAL:,} 元起始" + (f"；試運行帳務另存為 {_rel(trial)}" if trial.exists() else ""))


def step_features(run: DailyRun, features_fn: Callable | None) -> None:
    path = _p(config.FEATURES_DIR) / f"{run.prev_date.isoformat()}.csv"
    if run.offline:
        run.steps["features"] = "skip"
    else:
        try:
            if features_fn is None:
                import features
                features_fn = features.build
            res = features_fn(run.prev_date)
            run.steps["features"] = _summary(res)
            if res.get("missing"):
                run.note(f"特徵表缺 {len(res['missing'])} 檔")
        except Exception as e:
            run.steps["features"] = "FAIL"
            run.note(f"特徵表失敗（需要特徵的決策來源會改走下一個）：{_short(e)}")
    run.features_path = str(path) if path.exists() else None


# ----------------------------------------------------------------------
# ⑤ T-1 收盤價
# ----------------------------------------------------------------------

def load_universe() -> list[dict]:
    with open(_p(config.UNIVERSE_PATH), encoding="utf-8-sig", newline="") as f:
        return [{k: (v or "").strip() for k, v in r.items()} for r in csv.DictReader(f)]


def _read_official(d: date) -> tuple[dict[str, float], list[dict]]:
    base = _p(config.OFFICIAL_DIR) / d.isoformat()
    close, sources = {}, []
    csv_path, src_path = base.with_suffix(".csv"), base.with_suffix(".sources.json")
    if csv_path.exists():
        with open(csv_path, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                if (r.get("close") or "").strip():
                    close[r["code"].strip()] = float(r["close"])
    if src_path.exists():
        with open(src_path, encoding="utf-8-sig") as f:
            sources = json.load(f)
    return close, sources


def yfinance_close(codes: list[str], d: date, markets: dict[str, str]) -> dict[str, float]:
    """yfinance 未還原收盤價（auto_adjust=False），只取日期剛好是 d 的那一根。"""
    import pandas as pd
    import yfinance as yf
    from features import SUFFIX
    tickers = {c + SUFFIX[markets[c]]: c for c in codes if markets.get(c) in SUFFIX}
    if not tickers:
        return {}
    raw = yf.download(list(tickers), start=d.isoformat(), end=(d + timedelta(days=1)).isoformat(),
                      auto_adjust=False, progress=False, group_by="ticker", threads=True)
    out = {}
    for t, c in tickers.items():
        try:
            s = raw[t]["Close"] if isinstance(raw.columns, pd.MultiIndex) else raw["Close"]
        except KeyError:
            continue
        s = s.dropna()
        s.index = pd.to_datetime(s.index).tz_localize(None)
        hit = s[s.index.date == d]
        if len(hit):
            out[c] = float(hit.iloc[-1])
    return out


def load_prev_close(run: DailyRun, yf_fetch: Callable | None = None) -> None:
    """依序用官方價量 → DataPack 持股收盤價 → yfinance 未還原收盤價，填 run.prev_close 與來源。"""
    d, state = run.prev_date, run.state or {}
    markets = {u["code"]: u.get("market", "") for u in run.universe}
    official, off_sources = _read_official(d)
    sources: list[dict] = []
    ref: dict[str, int] = {}
    prices: dict[str, float] = {}
    origin = {"official": 0, "datapack": 0, "yfinance": 0}

    idx_by_auth = {}
    for s in off_sources:
        if s.get("authority") in ("twse", "tpex") and s["authority"] not in idx_by_auth:
            idx_by_auth[s["authority"]] = len(sources)
            sources.append({k: v for k, v in s.items() if k != "source_id"})
    for c, px in official.items():
        auth = "twse" if markets.get(c) == "上市" else "tpex" if markets.get(c) == "上櫃" else None
        if auth in idx_by_auth:
            prices[c], ref[c] = px, idx_by_auth[auth]
            origin["official"] += 1
    if official and len(prices) < len(official):
        run.note(f"官方價量有 {len(official) - len(prices)} 檔沒有對應的市場來源資訊，改用其他價格來源")

    holdings = state.get("holdings") or {}
    dp_close = state.get("close") or {}
    use_dp = [c for c in holdings if c not in prices and dp_close.get(c)] if state.get("source") == "datapack" else []
    if use_dp:
        i = len(sources)
        sources.append({"authority": "other", "name": f"AI CUP 參賽者後台 DataPack 持股收盤價（{d}）",
                        "url": config.DATAPACK_SOURCE_URL, "content_as_of": f"{d.isoformat()}T13:30:00+08:00"})
        for c in use_dp:
            prices[c], ref[c] = float(dp_close[c]), i
        origin["datapack"] = len(use_dp)

    need = [u["code"] for u in run.universe if u["code"] not in prices]
    need += [c for c in holdings if c not in prices and c not in need]
    if need and not run.offline:
        try:
            got = (yf_fetch or yfinance_close)(need, d, markets)
        except Exception as e:
            got = {}
            run.note(f"yfinance 收盤價下載失敗：{_short(e)}")
        got = {c: float(v) for c, v in got.items() if v}
        if got:
            i = len(sources)
            sources.append({"authority": "vendor", "name": f"Yahoo Finance 未還原日收盤價（yfinance，{d}）",
                            "url": config.YFINANCE_SOURCE_URL, "content_as_of": f"{d.isoformat()}T13:30:00+08:00",
                            "fetched_at": run.clock().replace(microsecond=0).isoformat()})
            for c, px in got.items():
                prices[c], ref[c] = px, i
            origin["yfinance"] = len(got)

    run.prev_close, run.price_sources, run.price_ref, run.price_origin = prices, sources, ref, origin
    no_price = sorted(c for c in holdings if c not in prices)
    if no_price:
        run.note(f"以下持股沒有 {d} 收盤價：{', '.join(no_price)}")
    if origin["datapack"] or origin["yfinance"]:
        run.note(f"T-1 收盤價來源：官方 {origin['official']} 檔、DataPack {origin['datapack']} 檔、"
                 f"yfinance {origin['yfinance']} 檔（非官方價格清晨會用官方價重算）")


# ----------------------------------------------------------------------
# ⑥ 決策來源
# ----------------------------------------------------------------------

def _module_source(module: str, missing_msg: str) -> Callable:
    def decide(run: DailyRun, feedback: dict | None = None) -> dict:
        if importlib.util.find_spec(module) is None:
            raise SourceUnavailable(missing_msg)
        return importlib.import_module(module).decide(run, feedback)
    return decide


def fallback_source(run: DailyRun, feedback: dict | None = None) -> dict:
    import fallback_agent
    plan = fallback_agent.build_fallback(run.trade_date, run.state, run.prev_close, run.price_sources,
                                         price_source=run.price_ref)
    plan["model_provider"] = config.FALLBACK_MODEL_PROVIDER
    plan["model_version"] = config.FALLBACK_MODEL_VERSION
    return plan


def default_registry() -> dict[str, tuple[Callable, bool]]:
    """名稱 → (decide 函式, 不通過時是否退回重寫)。"""
    return {
        "llm": (_module_source("agent_llm", "LLM 決策來源尚未實作（A6 的 agent_llm.py）"), True),
        "scoring": (_module_source("scoring_engine", "評分引擎尚未實作（A8／A9）"), False),
        FALLBACK: (fallback_source, False),
    }


def assemble(run: DailyRun, plan: dict) -> tuple[dict, list[str]]:
    """單一出口：derive_orders → build_dplan → check_dplan。回傳 (D-Plan, 錯誤訊息)。"""
    errs = []
    try:
        orders = derive_orders(plan["decisions"], run.state, run.prev_close)
    except ValueError as e:
        orders, errs = [], [str(e)]
    meta = make_agent_metadata(plan.get("model_version") or "unknown", run.started_at, run.clock(),
                               plan.get("input_tokens"), plan.get("output_tokens"), plan.get("tool_use_count"),
                               model_provider=plan.get("model_provider"))
    dplan = build_dplan(run.trade_date, plan["sources"], plan["observations"], plan["market_view"],
                        plan["inferences"], plan["decisions"], plan["no_trade_decisions"], orders, meta,
                        team_id=config.TEAM_ID)
    if not errs:
        errs = check_dplan(dplan, run.state, run.prev_close, dplan_filename(run.trade_date, config.TEAM_ID))
    return dplan, errs


def decide(run: DailyRun, registry: dict, order) -> tuple[str, dict] | None:
    """依序嘗試決策來源，回傳第一個通過檢查的 (名稱, D-Plan)；全部失敗回傳 None。"""
    for name in order:
        if name not in registry:
            run.tried.append(f"{name}:未知")
            run.note(f"config.DECISION_SOURCES 中的 {name} 不是已知的決策來源")
            continue
        if run.state_stale and name != FALLBACK:
            run.tried.append(f"{name}:略過")
            continue
        fn, rewritable = registry[name]
        feedback = None
        for attempt in range(1 + (config.LLM_MAX_REWRITES if rewritable else 0)):
            try:
                plan = fn(run, feedback)
            except SourceUnavailable as e:
                run.tried.append(f"{name}:無法使用")
                run.note(f"{name}：{e}")
                break
            except Exception as e:
                run.tried.append(f"{name}:失敗")
                run.note(f"{name} 執行失敗：{_short(e)}")
                traceback.print_exc()
                break
            dplan, errs = assemble(run, plan)
            if not errs and name != FALLBACK and importlib.util.find_spec("strategy_check") is not None:
                errs = importlib.import_module("strategy_check").check(dplan, run.state, run.prev_close)  # B14（P-A19）
            if not errs:
                run.tried.append(f"{name}:通過" + (f"（重寫 {attempt} 次）" if attempt else ""))
                for n in plan.get("notes") or []:
                    run.note(f"{name}：{n}")
                return name, dplan
            run.note(f"{name} 第 {attempt + 1} 次產出未通過檢查（{len(errs)} 則）：" + "；".join(errs[:5]))
            feedback = {"attempt": attempt + 1, "errors": errs, "dplan": dplan}
        else:
            run.tried.append(f"{name}:不通過")
    return None


# ----------------------------------------------------------------------
# ⑦ 存檔與紀錄
# ----------------------------------------------------------------------

def _sha256(path) -> str:
    return "sha256:" + hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _append_csv(path: Path, fields: list[str], row: dict) -> None:
    """附加一列；舊檔的欄位不同（例如 MVP 版 run_history）時先改名保留，再建新檔。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        with open(path, encoding="utf-8-sig", newline="") as f:
            header = next(csv.reader(f), None)
        if header != fields:
            old = path.with_name(f"{path.stem}_old_{datetime.now():%Y%m%d%H%M%S}{path.suffix}")
            os.replace(path, old)
            print(f"  · {path.name} 欄位與新版不同，舊檔改名為 {old.name}")
    new = not path.exists()
    with open(path, "a", encoding="utf-8-sig" if new else "utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in fields})


def record_submission(run: DailyRun, path: str, kind: str) -> None:
    _append_csv(_p(config.SUBMISSIONS_PATH), SUBMISSION_FIELDS, {
        "trade_date": run.trade_date.isoformat(), "file": _rel(path), "sha256": _sha256(path), "kind": kind,
        "generated_at": run.clock().replace(microsecond=0).isoformat(), "submitted_at": "", "status": "generated"})


def _kind_of(path: Path, dplan: dict) -> str:
    if (dplan.get("agent_metadata") or {}).get("model_version") == config.FALLBACK_MODEL_VERSION:
        return FALLBACK
    sub = _p(config.SUBMISSIONS_PATH)
    kind = "llm"
    if sub.exists():
        with open(sub, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                if r.get("file") == _rel(path) and r.get("kind"):
                    kind = r["kind"]
    return kind


def _used_vendor_price(dplan: dict) -> bool:
    return any(s.get("authority") == "vendor" for s in dplan.get("sources") or [])


def _order_key(orders: list[dict]) -> list[tuple]:
    return sorted((o["ticker"], o["side"], int(o["shares"]), o.get("decision_ref")) for o in orders)


def morning_recheck(run: DailyRun) -> tuple[str, str | None, dict | None]:
    """清晨重算：回傳 ("keep" | "update" | "rerun", kind, D-Plan)。"""
    path = _p(config.OUTPUT_DIR) / dplan_filename(run.trade_date, config.TEAM_ID)
    if not path.exists():
        run.note("清晨：找不到昨晚的 D-Plan，重新產出")
        return "rerun", None, None
    with open(path, encoding="utf-8") as f:
        old = json.load(f)
    kind = _kind_of(path, old)
    fname = dplan_filename(run.trade_date, config.TEAM_ID)
    try:
        orders = derive_orders(old.get("decisions") or [], run.state, run.prev_close)
    except ValueError as e:
        run.note(f"清晨：昨晚的決策無法用新價格換算（{e}），重新產出")
        return "rerun", kind, None
    if _order_key(orders) == _order_key(old.get("orders") or []):
        errs = check_dplan(old, run.state, run.prev_close, fname)
        if not errs:
            if kind == FALLBACK and _used_vendor_price(old) and not run.price_origin.get("yfinance"):
                run.note("清晨：股數與昨晚相同，但昨晚的保底版引用了非官方價格（yfinance）；"
                         "改用官方價格重新產出，讓來源改為官方（需要重繳）")
                return "rerun", kind, None
            run.note("清晨：用新價格換算的股數與昨晚相同，保留原檔，不需重繳")
            return "keep", kind, old
        run.note(f"清晨：股數相同但昨晚的 D-Plan 已不通過檢查（{len(errs)} 則），重新產出：" + "；".join(errs[:3]))
        return "rerun", kind, None
    if kind == FALLBACK:
        run.note("清晨：股數與昨晚不同，保底版依新價格重新產出（需要重繳）")
        return "rerun", kind, None
    new = copy.deepcopy(old)
    new["orders"] = orders
    meta = new["agent_metadata"]
    meta["run_completed_at"] = run.clock().replace(microsecond=0).isoformat()
    meta["code_version"] = get_code_version()
    errs = check_dplan(new, run.state, run.prev_close, fname)
    if errs:
        run.note(f"清晨：依新價格換算後不通過檢查（{len(errs)} 則），重新產出：" + "；".join(errs[:3]))
        return "rerun", kind, None
    run.note(f"清晨：依官方價格重算股數後委託改變（{len(old.get('orders') or [])} → {len(orders)} 筆），同檔名重新產出，需要重繳")
    return "update", kind, new


def record_history(run: DailyRun, result: Result, code_version: str) -> None:
    po = run.price_origin
    row = {
        "run_at": run.clock().replace(microsecond=0).isoformat(), "phase": run.phase,
        "trade_date": run.trade_date.isoformat(), "prev_date": run.prev_date.isoformat(),
        "code_version": code_version, "collect": run.steps.get("collect", ""), "settle": run.steps.get("settle", ""),
        "state_source": run.state_source, "features": run.steps.get("features", ""),
        "prices": f"official={po.get('official', 0)} datapack={po.get('datapack', 0)} yfinance={po.get('yfinance', 0)}",
        "sources_tried": " ".join(run.tried), "kind": result.kind or "",
        "n_orders": "" if result.dplan is None else len(result.dplan.get("orders") or []),
        "n_errors": len(result.errors), "file": _rel(result.file) if result.file else "",
        "exit_code": result.exit_code, "seconds": round(time.monotonic() - run.started_mono, 1),
        "notes": " | ".join(run.notes)[:3000],
    }
    _append_csv(_p(config.RUN_HISTORY_PATH), HISTORY_FIELDS, row)


# ----------------------------------------------------------------------
# 主流程
# ----------------------------------------------------------------------

def _hhmm(s: str):
    h, m = s.split(":")
    return int(h), int(m)


def resolve_phase(now: datetime, phase: str | None) -> str:
    if phase:
        return phase
    return "morning" if (now.hour, now.minute) < _hhmm(config.MORNING_BEFORE) else "evening"


def run_daily(now: datetime | None = None, phase: str | None = None, offline: bool = False,
              no_submit: bool = False, *, collect_fn: Callable | None = None, settle_fn: Callable | None = None,
              features_fn: Callable | None = None, yf_fetch: Callable | None = None,
              registry: dict | None = None, order=None, sleep: Callable[[float], None] = time.sleep) -> Result:
    """執行一次每日流程，回傳 Result（測試可注入 B 的函式與決策來源）。"""
    real_now = tc.now_taipei()
    sim = tc.to_taipei(now) if now is not None else None
    cur = sim or real_now
    t = tc.next_trade_date(cur)
    run = DailyRun(phase=resolve_phase(cur, phase), trade_date=t, prev_date=tc.prev_trade_date(t),
                   offline=offline, no_submit=no_submit, now_override=sim)
    run.started_at = run.clock()
    run.universe = load_universe()
    code_version = get_code_version()
    print(f"=== run_all {run.phase}：T = {t}，T-1 = {run.prev_date}（{run.started_at:%Y-%m-%d %H:%M}）===")
    if code_version == "unknown" or code_version.endswith("-dirty"):
        run.note(f"程式版本 {code_version}：有未 commit 的修改或讀不到 git（比賽期間正式電腦不可如此）")
    if run.prev_date == cur.date() and (cur.hour, cur.minute) < _hhmm(config.RUN_NOT_BEFORE_CLOSE):
        # 例：清晨排程錯過 08:55 才補跑 → T 變成明天、T-1 是還沒收盤的今天，資料都還沒有
        run.note(f"T-1（{run.prev_date}）就是今天，但現在 {cur:%H:%M} 早於 {config.RUN_NOT_BEFORE_CLOSE}（尚未收盤、"
                 f"資料未出），不執行；{t} 的 D-Plan 由今晚的晚上版產出")
        result = Result(EXIT_SKIPPED, run=run)
        record_history(run, result, code_version)
        _print_result(run, result)
        return result
    open_at, close_at = tc.submission_window(t)
    if run.started_at < open_at:
        run.note(f"目前尚未開始收件（{open_at:%m/%d %H:%M} 開始）；檔案會先產出")
    elif run.started_at > close_at:
        run.note(f"已超過 {t} 的收件截止（{close_at:%m/%d %H:%M}）")

    step_collect(run, collect_fn)
    step_settle(run, settle_fn, sleep)
    first_day_guard(run)
    result = Result(EXIT_NONE, run=run)
    if run.state is not None:
        step_features(run, features_fn)
        load_prev_close(run, yf_fetch)
        result = _produce(run, registry or default_registry(), order or config.DECISION_SOURCES)
    if no_submit:
        run.note("--no-submit：只產出，不提交")
    elif result.file:
        run.note("提交步驟尚未實作（待官方確認提交方式），請輪值人於收件時間內上傳")
    record_history(run, result, code_version)
    _print_result(run, result)
    return result


def _produce(run: DailyRun, registry: dict, order) -> Result:
    if run.phase == "morning":
        action, kind, dplan = morning_recheck(run)
        if action == "keep":
            path = _p(config.OUTPUT_DIR) / dplan_filename(run.trade_date, config.TEAM_ID)
            run.tried.append(f"{kind}:保留")
            return Result(EXIT_FALLBACK if kind == FALLBACK else EXIT_PRIMARY, kind, str(path), dplan, run=run)
        if action == "update":
            path = save_dplan(dplan, out_dir=str(_p(config.OUTPUT_DIR)))
            record_submission(run, path, kind)
            run.tried.append(f"{kind}:重算股數")
            return Result(EXIT_PRIMARY if kind != FALLBACK else EXIT_FALLBACK, kind, path, dplan, run=run)

    if run.state_stale and not (run.state.get("holdings") or {}):
        run.note("帳務過期且沒有持股紀錄，保底版會重複建倉，不產出 D-Plan；請下載 DataPack 或補帳務後重跑")
        return Result(EXIT_NONE, run=run)
    got = decide(run, registry, order)
    if got is None:
        run.note("所有決策來源都沒有產出通過檢查的 D-Plan")
        return Result(EXIT_NONE, run=run)
    kind, dplan = got
    path = save_dplan(dplan, out_dir=str(_p(config.OUTPUT_DIR)))
    record_submission(run, path, kind)
    return Result(EXIT_FALLBACK if kind == FALLBACK else EXIT_PRIMARY, kind, path, dplan, run=run)


def _print_result(run: DailyRun, result: Result) -> None:
    print("=" * 50)
    print(f"步驟：收集 {run.steps.get('collect', '-')}／帳務 {run.steps.get('settle', '-')}（{run.state_source or '-'}）"
          f"／特徵 {run.steps.get('features', '-')}")
    print(f"決策來源：{' '.join(run.tried) or '-'}")
    if result.file:
        n = len((result.dplan or {}).get("orders") or [])
        label = "保底版" if result.kind == FALLBACK else result.kind
        print(f"✓ 已產出 {label} D-Plan：{_rel(result.file)}（委託 {n} 筆）")
    elif result.exit_code == EXIT_SKIPPED:
        print("— 時段不對，這次不執行（見上方說明）")
    else:
        print("✗ 沒有產出 D-Plan，請檢查上方訊息與 logs/run_history.csv")
    print(f"結束代碼：{result.exit_code}")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="每日一鍵執行：產出交易日 T 的 D-Plan（A4）")
    ap.add_argument("--phase", choices=["evening", "morning"],
                    help=f"evening＝晚上主跑；morning＝清晨重算；不指定時 {config.MORNING_BEFORE} 前為 morning")
    ap.add_argument("--now", help="以指定的台北時間執行，格式 YYYY-MM-DDTHH:MM（模擬用）")
    ap.add_argument("--no-submit", action="store_true", help="只產出、不提交")
    ap.add_argument("--offline", action="store_true", help="不連網，只用已存在的資料檔")
    args = ap.parse_args(argv)
    if args.now:
        try:
            args.now = tc.to_taipei(datetime.fromisoformat(args.now))
        except ValueError:
            ap.error(f"--now 格式應為 YYYY-MM-DDTHH:MM，收到 {args.now!r}")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    for stream in (sys.stdout, sys.stderr):      # 排程把輸出導到檔案時（cp950），✓ 等符號不能讓程式中斷
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    os.chdir(ROOT)      # 排程器從別的資料夾啟動時，相對路徑才不會錯
    try:
        return run_daily(args.now, args.phase, args.offline, args.no_submit).exit_code
    except Exception:
        traceback.print_exc()
        print("✗ run_all 發生未預期的錯誤，沒有產出 D-Plan")
        return EXIT_NONE


if __name__ == "__main__":
    sys.exit(main())
