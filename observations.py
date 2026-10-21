"""A5：事實層（observations 與 sources，由程式產生）。

D-Plan 的 observations 只准放「可核對的事實」（官方 schema：禁止推論性語句；values 只收數字，
抽檢時逐值回對證據包快照）。本模組把 T-1 的價格、官方價量、特徵表與帳務整理成：
  - sources：本份事實實際用到的資料來源（暫時 ID src_*，由 build_dplan 重新編號成 S1…）
  - observations：市場涵蓋、組合現況、每檔股票一筆（暫時 ID O_*，重新編號成 O1…）
評分引擎（A8／A9）與 LLM（A6）都從這裡取事實與 O 編號，自己不產生數字。

規則（策略無關，策略組的參數不影響這裡）
- 每檔股票一筆 observation：價格（T-1 收盤價、一張占淨值）、持股（股數、權重）、
  官方價量（成交量、成交金額、均價、開高低；只有價格來自官方時才放）、特徵表的指標
- N/A 不寫入：空白、NaN、inf 的指標直接略過（JSON 不允許 NaN）；整檔沒有數值的股票不產生
- 數量：持股一定先放；候選股依傳入順序放到名額用完為止，留 config.OBS_RESERVED 筆給市場層等其他事實
- source_ref 只引用該筆數字真正的來源：價格的來源（官方／DataPack／yfinance）、特徵表（vendor）、
  籌碼（twse／tpex）、帳務來自 DataPack 時另加 DataPack 來源
- A5'：市場層（TAIEX、美股前一晚）一筆 O_market；個股事實加三大法人與外資持股；
  子產業與新聞事實由呼叫端用 add_source／add 加入（名額由 reserve 預留）

主要函式
    build_facts(trade_date, state, prev_close, price_sources, ...) -> Facts
    for_run(run, candidates=None) -> Facts          # run_all.DailyRun 的便利包裝
    default_candidates(universe, prev_close, features, exclude=(), limit=...) -> list[str]
    load_features(path) -> (每檔指標, 來源, 資料日期)
    load_market(path) -> (市場層數值, 來源)；load_chips(path) -> (每檔籌碼, 來源, 資料日期)
    load_news_items(path) -> list[dict]；add_news(facts, items, codes, ...) -> {代號: [obs_id]}
    check_facts(facts) -> list[str]                  # 數量、型別、長度的自我檢查（空清單 = 通過）
"""
from __future__ import annotations

import copy
import csv
import json
import math
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import config

_ROOT = Path(__file__).resolve().parent
OFFICIAL_AUTHORITIES = ("twse", "tpex")
OFFICIAL_EXTRA = ("trade_volume", "trade_value", "vwap", "open", "high", "low")
MARKET_KEYS = ("taiex_close", "taiex_chg_1d", "taiex_ret_5d", "taiex_ret_20d", "taiex_ma20", "taiex_ma20_gap",
               "taiex_vol_20d", "taiex_vol_pct_252", "nasdaq_ret_1d", "sox_ret_1d")
CHIPS_KEYS = ("foreign_net_5d", "foreign_net_20d", "trust_net_5d", "trust_net_20d", "dealer_net_5d", "dealer_net_20d",
              "volume_5d", "volume_20d", "foreign_hold_pct", "foreign_hold_pct_20d_ago")
NEWS_VALUE_KEYS = ("item_score", "D", "I", "N", "T", "H")
STATEMENT_MAX = 500

# statement 裡怎麼寫各指標（其他指標只放在 values）
_FMT = {
    "ret_5d": ("近 5 日報酬", "pct_signed"),
    "ret_20d": ("近 20 日報酬", "pct_signed"),
    "vol_20d": ("20 日年化波動", "pct"),
    "ma20_gap": ("距 MA20", "pct_signed"),
    "rsi14": ("RSI14", "num1"),
    "adx14": ("ADX14", "num1"),
    "atr_pct": ("ATR14 占股價", "pct"),
    "avg_trade_value_20d": ("20 日均成交金額", "yi"),
    "volume_ratio": ("5／20 日均量比", "num2"),
}


def _p(rel) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else _ROOT / p


def _num(x):
    """轉成有限的 int／float；空白、NaN、inf、非數字回傳 None。"""
    if x is None or isinstance(x, bool):
        return None
    if isinstance(x, str):
        x = x.strip()
        if not x:
            return None
        try:
            x = float(x)
        except ValueError:
            return None
    if not isinstance(x, (int, float)) or not math.isfinite(x):
        return None
    return int(x) if float(x).is_integer() and abs(x) < 1e15 else float(x)


def _pct(x: float, signed: bool = False) -> str:
    return f"{x * 100:+.2f}%" if signed else f"{x * 100:.2f}%"


def _price(x: float) -> str:
    return f"{x:,.2f}".rstrip("0").rstrip(".")


def _show(key: str, v) -> str:
    label, kind = _FMT[key]
    if kind == "pct":
        s = _pct(v)
    elif kind == "pct_signed":
        s = _pct(v, True)
    elif kind == "num1":
        s = f"{v:.1f}"
    elif kind == "num2":
        s = f"{v:.2f}"
    else:   # 億元
        s = f"{v / 1e8:,.1f} 億元"
    return f"{label} {s}"


# ----------------------------------------------------------------------
# 讀檔
# ----------------------------------------------------------------------

def load_universe() -> list[dict]:
    with open(_p(config.UNIVERSE_PATH), encoding="utf-8-sig", newline="") as f:
        return [{k: (v or "").strip() for k, v in r.items()} for r in csv.DictReader(f)]


def load_features(path) -> tuple[dict[str, dict], list[dict], str | None]:
    """讀特徵表 data/features/d.csv 與同名 .sources.json。

    回傳（{代號: {指標: 數值}}（已去掉 N/A）, 來源清單, 資料日期）；檔案不存在回傳 ({}, [], None)。
    """
    p = _p(path)
    if not p.exists():
        return {}, [], None
    rows, day = {}, None
    keys = config.OBS_FEATURE_KEYS
    with open(p, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            code = (r.get("code") or "").strip()
            if not code:
                continue
            day = day or (r.get("date") or "").strip() or None
            vals = {}
            for k, v in r.items():
                if k in ("code", "date") or (keys is not None and k not in keys):
                    continue
                n = _num(v)
                if n is not None:
                    vals[k] = n
            rows[code] = vals
    src_path = p.with_suffix(".sources.json")
    sources = json.loads(src_path.read_text(encoding="utf-8-sig")) if src_path.exists() else []
    return rows, sources, day


def _load_sources(p: Path) -> list[dict]:
    s = p.with_suffix(".sources.json")
    return json.loads(s.read_text(encoding="utf-8-sig")) if s.exists() else []


def load_market(path) -> tuple[dict, list[dict]]:
    """讀市場層 data/market/d.json 與 .sources.json；回傳（{欄位: 數值}（已去掉 N/A）＋ us_date, 來源）。"""
    p = _p(path)
    if not p.exists():
        return {}, []
    raw = json.loads(p.read_text(encoding="utf-8-sig"))
    vals = {k: n for k in MARKET_KEYS if (n := _num(raw.get(k))) is not None}
    if vals and raw.get("us_date"):
        vals["us_date"] = str(raw["us_date"])
    return vals, _load_sources(p)


def load_chips(path) -> tuple[dict[str, dict], list[dict], str | None]:
    """讀籌碼 data/chips/d.csv 與 .sources.json；回傳（{代號: {欄位: 數值}}, 來源, 資料日期）。"""
    p = _p(path)
    if not p.exists():
        return {}, [], None
    rows, day = {}, None
    with open(p, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            code = (r.get("code") or "").strip()
            if not code:
                continue
            day = day or (r.get("date") or "").strip() or None
            vals = {k: n for k in CHIPS_KEYS if (n := _num(r.get(k))) is not None}
            if vals:
                rows[code] = vals
    return rows, _load_sources(p), day


def load_news_items(path) -> list[dict]:
    """讀 B13 的 data/news_scores/{d}_items.jsonl（P-A18）；檔案不存在回傳空清單，壞掉的行略過。"""
    p = _p(path)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            it = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(it, dict) and it.get("code") and it.get("url") and it.get("title"):
            out.append(it)
    return out


def load_official_extra(path) -> dict[str, dict]:
    """官方價量的成交量、成交金額、均價、開高低（沒有的欄位略過）。"""
    p = _p(path)
    if not p.exists():
        return {}
    out = {}
    with open(p, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            vals = {k: n for k in OFFICIAL_EXTRA if (n := _num(r.get(k))) is not None}
            out[(r.get("code") or "").strip()] = vals
    return out


# ----------------------------------------------------------------------
# 結果
# ----------------------------------------------------------------------

@dataclass
class Facts:
    sources: list[dict] = field(default_factory=list)          # 暫時 ID src_*
    observations: list[dict] = field(default_factory=list)     # 暫時 ID O_*
    stock_obs: dict[str, str] = field(default_factory=dict)    # 代號 → obs_id
    coverage_obs: str = ""
    portfolio_obs: str = ""
    market_obs_id: str = ""                                    # A5'：市場層（TAIEX、美股）
    feature_src: str | None = None                             # 特徵表的暫時來源 ID（子產業事實引用）
    market_src: str | None = None                              # 市場層的暫時來源 ID
    group_obs: dict[str, str] = field(default_factory=dict)    # 子產業名稱 → obs_id（呼叫端加入）
    news_obs: dict[str, list[str]] = field(default_factory=dict)   # 代號 → 新聞事實 obs_id
    stock_values: dict[str, dict] = field(default_factory=dict)  # 代號 → 寫進 values 的數值（評分引擎可直接讀）
    omitted: list[str] = field(default_factory=list)           # 名額不足沒放進去的候選股
    notes: list[str] = field(default_factory=list)
    max_observations: int = config.MAX_OBSERVATIONS

    @property
    def market_obs(self) -> list[str]:
        return [o for o in (self.market_obs_id, self.coverage_obs, self.portfolio_obs) if o]

    def add_source(self, src: dict) -> str:
        """加入一筆來源（src 要有 source_id）；同 ID 已存在就直接回傳；超過上限 raise ValueError。"""
        sid = src["source_id"]
        if any(s["source_id"] == sid for s in self.sources):
            return sid
        if len(self.sources) >= config.MAX_SOURCES:
            raise ValueError(f"sources 已達上限 {config.MAX_SOURCES} 筆，無法加入 {sid}")
        self.sources.append(dict(src))
        return sid

    def refs_for(self, code: str) -> list[str]:
        """推論引用某檔股票時建議的 premise_refs：該股事實＋組合現況。"""
        refs = [self.stock_obs[code]] if code in self.stock_obs else []
        return refs + ([self.portfolio_obs] if self.portfolio_obs else [])

    def remaining(self) -> int:
        return self.max_observations - len(self.observations)

    def add(self, obs_id: str, topic: str, statement: str, values: dict, source_ids: list[str]) -> str:
        """加入其他事實（例如之後的市場層）；名額用完時 raise ValueError。"""
        if self.remaining() <= 0:
            raise ValueError(f"observations 已達上限 {self.max_observations} 筆，無法加入 {obs_id}")
        clean = {k: n for k, v in values.items() if (n := _num(v)) is not None}
        if not clean:
            raise ValueError(f"{obs_id} 沒有任何數值（values 至少要一個數字）")
        self.observations.append({"obs_id": obs_id, "source_ref": list(dict.fromkeys(source_ids))[:10],
                                  "topic": topic, "statement": statement[:STATEMENT_MAX], "values": clean})
        return obs_id

    def payload(self) -> dict:
        """給決策來源共同格式用：{"sources": [...], "observations": [...]}（深拷貝）。"""
        return {"sources": copy.deepcopy(self.sources), "observations": copy.deepcopy(self.observations)}


# ----------------------------------------------------------------------
# 主要函式
# ----------------------------------------------------------------------

def default_candidates(universe: list[dict], prev_close: dict[str, float], features: dict[str, dict],
                       exclude=(), limit: int | None = None) -> list[str]:
    """暫用的候選股清單：依官方標的池順序（市值排序），取有 T-1 收盤價且有特徵的股票。

    正式的候選股由評分引擎（A8）排序後傳入 build_facts；這裡只是不依賴策略參數的預設。
    """
    limit = config.OBS_DEFAULT_CANDIDATES if limit is None else limit
    skip = set(exclude)
    out = [u["code"] for u in universe
           if u["code"] not in skip and prev_close.get(u["code"]) and features.get(u["code"])]
    return out[:limit]


def build_facts(trade_date: date,
                state: dict,
                prev_close: dict[str, float],
                price_sources: list[dict],
                price_ref: dict[str, int] | None = None,
                candidates=(),
                features_path=None,
                official_path=None,
                universe: list[dict] | None = None,
                chips_path=None,
                market_path=None,
                max_observations: int | None = None,
                reserve: int | None = None) -> Facts:
    """產生事實層。

    - state：介面 ③；prev_close：{代號: T-1 收盤價}
    - price_sources／price_ref：價格來源清單與 {代號: 索引}（run_all.load_prev_close 的結果）；
      沒有 price_ref 的代號依市場對應 twse／tpex 來源
    - candidates：要放進事實層的非持股代號，依優先順序（評分引擎排序後的結果）
    - features_path：特徵表 data/features/{T-1}.csv；official_path：官方價量 data/official/{T-1}.csv
    - chips_path：籌碼 data/chips/{T-1}.csv；market_path：市場層 data/market/{T-1}.json（A5'，選填）
    """
    max_obs = config.MAX_OBSERVATIONS if max_observations is None else max_observations
    reserve = config.OBS_RESERVED if reserve is None else reserve
    universe = universe if universe is not None else load_universe()
    names = {u["code"]: u.get("name", "") for u in universe}
    markets = {u["code"]: u.get("market", "") for u in universe}
    nav = float(state["nav"])
    cash = float(state.get("cash", 0.0))
    holdings = {str(c): int(s) for c, s in (state.get("holdings") or {}).items() if int(s) > 0}
    as_of = state.get("as_of", "")
    facts = Facts(max_observations=max_obs)

    # --- 來源 ---
    price_ids: list[str] = []
    for i, s in enumerate(price_sources):
        src = {k: v for k, v in s.items() if k != "source_id"}
        src["source_id"] = f"src_price_{i + 1}"
        facts.sources.append(src)
        price_ids.append(src["source_id"])
    by_auth = {}
    for sid, s in zip(price_ids, price_sources):
        by_auth.setdefault(s.get("authority"), sid)

    def price_src(code: str) -> str | None:
        if price_ref and code in price_ref and 0 <= price_ref[code] < len(price_ids):
            return price_ids[price_ref[code]]
        auth = "twse" if markets.get(code) == "上市" else "tpex" if markets.get(code) == "上櫃" else None
        return by_auth.get(auth)

    auth_of = {sid: s.get("authority") for sid, s in zip(price_ids, price_sources)}

    feats, feat_sources, feat_day = ({}, [], None)
    if features_path is not None:
        feats, feat_sources, feat_day = load_features(features_path)
        if feats and feat_day and as_of and feat_day != as_of:
            facts.notes.append(f"特徵表日期 {feat_day} 不是 T-1（{as_of}），不使用特徵")
            feats = {}
        if feats and not feat_sources:
            facts.notes.append("特徵表沒有來源資訊（.sources.json），不使用特徵")
            feats = {}
    feat_id = None
    if feats:
        src = {k: v for k, v in feat_sources[0].items() if k != "source_id"}
        feat_id = src["source_id"] = "src_features"
        facts.sources.append(src)
        facts.feature_src = feat_id

    chips, chip_src_by_auth = {}, {}
    if chips_path is not None:
        chips, chip_sources, chip_day = load_chips(chips_path)
        if chips and chip_day and as_of and chip_day != as_of:
            facts.notes.append(f"籌碼檔日期 {chip_day} 不是 T-1（{as_of}），不使用籌碼")
            chips = {}
        if chips and not chip_sources:
            facts.notes.append("籌碼檔沒有來源資訊（.sources.json），不使用籌碼")
            chips = {}
        for i, s in enumerate(chip_sources if chips else []):
            src = {k: v for k, v in s.items() if k != "source_id"}
            src["source_id"] = f"src_chips_{s.get('authority') or i + 1}"
            facts.sources.append(src)
            chip_src_by_auth.setdefault(s.get("authority"), src["source_id"])

    dp_id = None
    if state.get("source") == "datapack":
        dp_id = "src_datapack"
        facts.sources.append({"source_id": dp_id, "authority": "other",
                              "name": f"AI CUP 參賽者後台 DataPack（{as_of} 結算後帳戶與持股）",
                              "url": config.DATAPACK_SOURCE_URL,
                              "content_as_of": f"{as_of}T13:30:00+08:00"})

    official = load_official_extra(official_path) if official_path is not None else {}

    # --- 市場涵蓋與組合現況 ---
    if not price_ids:
        raise ValueError("事實層需要至少一筆價格來源（price_sources 為空）")
    all_official = all(s.get("authority") in OFFICIAL_AUTHORITIES for s in price_sources)
    word = "官方收盤價" if all_official else "收盤價"
    n_priced = sum(1 for u in universe if prev_close.get(u["code"]))
    cov_vals = {"n_universe": len(universe), "n_priced": n_priced}
    if feats:
        cov_vals["n_features"] = sum(1 for u in universe if feats.get(u["code"]))
    cov_refs = price_ids + ([feat_id] if feat_id else [])
    facts.coverage_obs = facts.add(
        "O_coverage", "market_coverage",
        f"標的池 {len(universe)} 檔中，{n_priced} 檔取得 {as_of} {word}"
        + (f"，{cov_vals['n_features']} 檔取得技術指標（{feat_day}）" if feats else ""),
        cov_vals, cov_refs)

    missing_px = sorted(c for c in holdings if not prev_close.get(c))
    stock_value = sum(s * prev_close[c] for c, s in holdings.items() if prev_close.get(c))
    port_vals = {"n_holdings": len(holdings), "stock_value": round(stock_value, 2), "nav": nav,
                 "cash": cash, "cash_pct": round(cash / nav, 6) if nav else None}
    port_refs = ([dp_id] if dp_id else []) + sorted({price_src(c) for c in holdings if price_src(c)} or set(price_ids))
    facts.portfolio_obs = facts.add(
        "O_portfolio", "portfolio",
        f"{as_of} 結算後淨值 {nav:,.0f} 元、現金 {cash:,.0f} 元（{_pct(cash / nav) if nav else '—'}）；"
        f"持股 {len(holdings)} 檔，依{word}計算股票市值 {stock_value:,.0f} 元"
        + (f"（{', '.join(missing_px)} 沒有收盤價，未計入）" if missing_px else ""),
        port_vals, port_refs)

    # --- 市場層（A5'）---
    if market_path is not None:
        mkt, mkt_sources = load_market(market_path)
        nums = {k: v for k, v in mkt.items() if k in MARKET_KEYS}
        if nums and not mkt_sources:
            facts.notes.append("市場層沒有來源資訊（.sources.json），不寫入市場事實")
        elif nums:
            src = {k: v for k, v in mkt_sources[0].items() if k != "source_id"}
            src["source_id"] = facts.market_src = "src_market"
            facts.sources.append(src)
            parts = []
            if "taiex_close" in nums:
                parts.append(f"加權指數 {as_of} 收盤 {nums['taiex_close']:,.2f}"
                             + (f"（當日 {_pct(nums['taiex_chg_1d'], True)}）" if "taiex_chg_1d" in nums else ""))
            for k, label in (("taiex_ret_5d", "近 5 日"), ("taiex_ret_20d", "近 20 日"), ("taiex_ma20_gap", "距 MA20")):
                if k in nums:
                    parts.append(f"{label} {_pct(nums[k], True)}")
            if "taiex_vol_20d" in nums:
                parts.append(f"20 日年化波動 {_pct(nums['taiex_vol_20d'])}"
                             + (f"（近 252 日百分位 {nums['taiex_vol_pct_252'] * 100:.0f}）"
                                if "taiex_vol_pct_252" in nums else ""))
            us = [f"{label} {_pct(nums[k], True)}" for k, label in (("nasdaq_ret_1d", "NASDAQ"), ("sox_ret_1d", "費城半導體"))
                  if k in nums]
            if us:
                parts.append(f"美股 {mkt.get('us_date', '前一晚')}：" + "、".join(us))
            facts.market_obs_id = facts.add("O_market", "market", "；".join(parts) or "市場層數值", nums,
                                            [facts.market_src])
    if missing_px:
        facts.notes.append(f"以下持股沒有 T-1 收盤價，沒有產生個股事實：{', '.join(missing_px)}")

    # --- 個股 ---
    order = sorted(holdings) + [c for c in dict.fromkeys(map(str, candidates)) if c not in holdings]
    for code in order:
        held = code in holdings
        close = prev_close.get(code)
        if not close:
            if not held:
                facts.notes.append(f"候選股 {code} 沒有 T-1 收盤價，略過")
            continue
        if facts.remaining() <= (0 if held else reserve):      # 持股優先；候選股要留 reserve 筆名額
            facts.omitted.append(code)
            continue
        psrc = price_src(code)
        if psrc is None:
            facts.notes.append(f"{code} 的價格找不到對應來源，略過")
            continue
        official_px = auth_of.get(psrc) in OFFICIAL_AUTHORITIES
        vals = {"close": close, "lot_pct_of_nav": round(close * config.LOT_SIZE / nav, 6)}
        text = (f"{code} {names.get(code, '')}：{as_of} {'官方收盤價' if official_px else '收盤價'} "
                f"{_price(close)} 元，一張占淨值 {_pct(vals['lot_pct_of_nav'])}")
        refs = [psrc]
        if held:
            w = holdings[code] * close / nav
            vals.update({"shares": holdings[code], "weight": round(w, 6)})
            text += f"；持有 {holdings[code]:,} 股、權重 {_pct(w)}"
            if dp_id:
                refs.append(dp_id)
        if official_px and official.get(code):
            ex = official[code]
            vals.update(ex)
            if "trade_value" in ex:
                text += f"；成交金額 {ex['trade_value'] / 1e8:,.1f} 億元"
        cv = chips.get(code) or {}
        csrc = chip_src_by_auth.get("twse" if markets.get(code) == "上市" else "tpex" if markets.get(code) == "上櫃"
                                    else None)
        if cv and csrc:
            vals.update(cv)
            flows = [f"{label} {cv[k] / config.LOT_SIZE:+,.0f} 張" for k, label in
                     (("foreign_net_5d", "外資"), ("trust_net_5d", "投信"), ("dealer_net_5d", "自營商")) if k in cv]
            if flows:
                text += "；三大法人 5 日淨買超 " + "、".join(flows)
            if "foreign_hold_pct" in cv:
                text += f"；外資持股 {_pct(cv['foreign_hold_pct'])}"
            refs.append(csrc)
        fv = feats.get(code) or {}
        if fv and feat_id:
            for k, v in fv.items():
                vals.setdefault(k, v)
            shown = [_show(k, fv[k]) for k in config.OBS_STATEMENT_KEYS if k in fv and k in _FMT]
            if shown:
                text += f"；技術指標（{feat_day}，還原價）" + "、".join(shown)
            refs.append(feat_id)
        facts.stock_obs[code] = facts.add(f"O_{code}", "stock", text, vals, refs)
        facts.stock_values[code] = facts.observations[-1]["values"]
    if facts.omitted:
        facts.notes.append(f"observations 名額不足，{len(facts.omitted)} 檔候選股沒有放入：{', '.join(facts.omitted[:10])}"
                           + ("…" if len(facts.omitted) > 10 else ""))

    # 沒被引用的來源拿掉（例如沒有任何 yfinance 價格被用到）
    used = {r for o in facts.observations for r in o["source_ref"]}
    facts.sources = [s for s in facts.sources if s["source_id"] in used]
    return facts


def _news_source(it: dict, sid: str) -> dict:
    src_name = str(it.get("source") or "")
    authority = "mops" if src_name.lower() == "mops" or str(it.get("source_type") or "") == "mops" else "media"
    src = {"source_id": sid, "authority": authority,
           "name": f"{src_name}：{it.get('title', '')}"[:300], "url": it.get("archive_url") or it["url"]}
    for k in ("published_at", "fetched_at"):
        if it.get(k):
            src["content_as_of" if k == "published_at" else k] = it[k]
    return src


def add_news(facts: Facts, items: list[dict], codes, max_items: int | None = None,
             per_code: int | None = None) -> dict[str, list[str]]:
    """把新聞事實加進 facts（A5'；B13 的 _items.jsonl）。

    - codes：要引用新聞的股票，依優先順序（例如當天有買賣的股票在前）；每檔依 |item_score| 由大到小取 per_code 則
    - 總數不超過 max_items（config.OBS_NEWS_MAX）、observations 與 sources 的剩餘名額
    - statement 只放標題、來源、時間與 B13 的摘要（只根據新聞內容）；values 放 D、I、N、T、H 與單則分數
    回傳 {代號: [obs_id]}，同時記在 facts.news_obs。
    """
    max_items = config.OBS_NEWS_MAX if max_items is None else max_items
    per_code = config.OBS_NEWS_PER_STOCK if per_code is None else per_code
    by_code: dict[str, list[dict]] = {}
    for it in items:
        by_code.setdefault(str(it["code"]), []).append(it)
    out: dict[str, list[str]] = {}
    n = 0
    queue = []
    for code in dict.fromkeys(map(str, codes)):
        picks = sorted(by_code.get(code, []), key=lambda x: (-abs(_num(x.get("item_score")) or 0), str(x.get("item_id"))))
        queue += [(code, it) for it in picks[:per_code]]
    for code, it in queue:
        if n >= max_items or facts.remaining() <= 0 or len(facts.sources) >= config.MAX_SOURCES:
            break
        vals = {k: v for k in NEWS_VALUE_KEYS if (v := _num(it.get(k))) is not None}
        if not vals:
            continue
        key = str(it.get("item_id") or it.get("content_hash") or n)
        sid = facts.add_source(_news_source(it, f"src_news_{key}"))
        when = str(it.get("published_at") or "")[:16].replace("T", " ")
        text = (f"{code}：{it['title']}（{it.get('source', '')}，{when}）"
                + (f"。摘要：{it['summary']}" if it.get("summary") else ""))
        oid = facts.add(f"O_news_{key}_{code}", "news", text, vals, [sid])
        out.setdefault(code, []).append(oid)
        n += 1
    for c, ids in out.items():
        facts.news_obs.setdefault(c, []).extend(ids)
    return out


def for_run(run, candidates=None) -> Facts:
    """run_all.DailyRun 的便利包裝；candidates 為 None 時用 default_candidates。"""
    features_path = run.features_path
    feats = load_features(features_path)[0] if features_path else {}
    if candidates is None:
        candidates = default_candidates(run.universe, run.prev_close, feats,
                                        exclude=(run.state.get("holdings") or {}))
    official_path = _p(config.OFFICIAL_DIR) / f"{run.prev_date.isoformat()}.csv"
    return build_facts(run.trade_date, run.state, run.prev_close, run.price_sources, run.price_ref,
                       candidates=candidates, features_path=features_path, official_path=official_path,
                       universe=run.universe)


def check_facts(facts: Facts) -> list[str]:
    """產出前的自我檢查（官方 schema 的數量與型別限制）；空清單 = 通過。"""
    errs = []
    if not 1 <= len(facts.sources) <= config.MAX_SOURCES:
        errs.append(f"sources 有 {len(facts.sources)} 筆，須在 1–{config.MAX_SOURCES} 筆之間")
    if not 1 <= len(facts.observations) <= config.MAX_OBSERVATIONS:
        errs.append(f"observations 有 {len(facts.observations)} 筆，須在 1–{config.MAX_OBSERVATIONS} 筆之間")
    src_ids = {s["source_id"] for s in facts.sources}
    seen = set()
    for o in facts.observations:
        oid = o["obs_id"]
        if oid in seen:
            errs.append(f"{oid} 重複")
        seen.add(oid)
        if not 5 <= len(o["statement"]) <= STATEMENT_MAX:
            errs.append(f"{oid} 的 statement 長度 {len(o['statement'])}，須在 5–{STATEMENT_MAX} 字之間")
        if not o["values"] or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                                  for v in o["values"].values()):
            errs.append(f"{oid} 的 values 必須至少一個、且全部是有限的數字")
        if not 1 <= len(o["source_ref"]) <= 10 or any(r not in src_ids for r in o["source_ref"]):
            errs.append(f"{oid} 的 source_ref 必須 1–10 個且都存在於 sources：{o['source_ref']}")
    return errs
