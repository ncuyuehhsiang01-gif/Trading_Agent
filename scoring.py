"""A8：評分引擎（選股設計 v2.1 B2–B4、B11；規則與數字在 params/）。

對 AI 供應鏈 103 檔（industry_map.csv）算出：
- 市場狀態 regime（F4 市場部分，B11）
- 個股：一般趨勢技術分（N5）、籌碼分（N4）、風險控管分數（F4 個股＋反向百分位）、超跌反彈分數
- 篩選：基本資格 5 項、趨勢股買進門檻 5 項＋當日不追買、超跌反彈股買進門檻 8 項（失敗原因逐條記下）
- 子產業：14 個子產業的產業動能分數（IndustryMomentumScore，0–100）與排名
- 綜合：AIMomentumScore（0–100）、超跌反彈排序分數（0–100）

只算分數與排名，不決定權重（A9 配置）、不處理出場（A10）。所有分數由程式依規則計算，不使用 LLM。

用法：
    python scoring.py [--date YYYY-MM-DD]     算 d 日（T-1）收盤後的分數，存 state/scores_<d>.json 並印出摘要
程式內：
    res = scoring.score_day(d)                 # 讀 data/ 下的特徵、籌碼、市場層、官方價量
    res = scoring.score_day(d, features=..., chips=..., market=..., official_volume=...)   # 測試可直接傳入
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import math
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

import config

ROOT = Path(__file__).resolve().parent
PARAMS_DIR = ROOT / "params"
NA = None


def _p(rel) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else ROOT / p


# ----------------------------------------------------------------------
# 參數
# ----------------------------------------------------------------------

@dataclass
class Params:
    strategy: dict
    technical: dict
    risk: dict
    chips: list[dict]


def load_params(params_dir: str | Path | None = None) -> Params:
    d = Path(params_dir) if params_dir else PARAMS_DIR
    with open(d / "strategy.yaml", encoding="utf-8") as f:
        strategy = yaml.safe_load(f)
    with open(d / "technical_rules.yaml", encoding="utf-8") as f:
        technical = yaml.safe_load(f)
    with open(d / "risk_rules.yaml", encoding="utf-8") as f:
        risk = yaml.safe_load(f)
    with open(d / "chips_rules.csv", encoding="utf-8-sig", newline="") as f:
        chips = [{k: (v or "").strip() for k, v in r.items()} for r in csv.DictReader(f)]
    for name, w in (("technical_rules.yaml factor_weights", technical["factor_weights"]),
                    ("strategy.yaml stock_score.weights", strategy["stock_score"]["weights"]),
                    ("strategy.yaml industry.weights", strategy["industry"]["weights"]),
                    ("chips_rules.csv weight", {r["factor"]: float(r["weight"]) for r in chips})):
        if abs(sum(float(v) for v in w.values()) - 1.0) > 1e-9:
            raise ValueError(f"{name} 合計不是 1：{w}")
    return Params(strategy, technical, risk, chips)


# ----------------------------------------------------------------------
# 小工具
# ----------------------------------------------------------------------

def _num(v):
    """CSV 字串或數字 → float；空白、None、NaN → None。"""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return None if (isinstance(v, float) and math.isnan(v)) else float(v)
    s = str(v).strip()
    if s == "" or s.lower() in ("nan", "none", "null"):
        return None
    try:
        x = float(s)
    except ValueError:
        return None
    return None if math.isnan(x) else x


_OPS = {">": lambda a, b: a > b, ">=": lambda a, b: a >= b, "<": lambda a, b: a < b,
        "<=": lambda a, b: a <= b, "==": lambda a, b: a == b}


def band(x: float | None, rows: list) -> float | None:
    """級距表：[[運算子, 門檻, 分數], ..., ["else", None, 分數]]，由上往下第一個成立者。x 為 None → None。"""
    if x is None:
        return None
    for op, th, score in rows:
        if op == "else" or _OPS[op](x, float(th)):
            return float(score)
    return None


def _cond(row: dict, when: dict) -> bool | None:
    """條件全部成立 → True；任一欄位缺值 → None（無法判斷）。"""
    for fld, (op, th) in when.items():
        v = row.get(fld[:-3] if fld.endswith("_le") else fld)      # 同一欄位要兩個條件時，第二個寫成 <欄位>_le
        if v is None:
            return None
        if not _OPS[op](v, float(th)):
            return False
    return True


def to01(x: float | None, clip: float = 100.0) -> float | None:
    """−100～+100 的分數夾住後換成 0–100：(x + 100) ÷ 2（R2）。"""
    if x is None:
        return None
    x = max(-clip, min(clip, x))
    return (x + 100.0) / 2.0


def percentile(values: dict[str, float | None]) -> dict[str, float | None]:
    """百分位（0–100，平手取平均名次）；只對有值的項目排名，只有一個值時為 50。"""
    have = {k: v for k, v in values.items() if v is not None}
    n = len(have)
    out: dict[str, float | None] = {k: None for k in values}
    if n == 0:
        return out
    if n == 1:
        out[next(iter(have))] = 50.0
        return out
    vals = sorted(have.values())
    for k, v in have.items():
        less = sum(1 for x in vals if x < v)
        eq = sum(1 for x in vals if x == v)
        out[k] = (less + (eq - 1) / 2) / (n - 1) * 100.0
    return out


def _weighted(parts: dict[str, float | None], weights: dict[str, float], drop: set[str] = frozenset()) -> float | None:
    """加權平均；None 或在 drop 裡的項目權重歸零、其餘依比例放大。全部沒有 → None。"""
    use = {k: float(weights[k]) for k in weights if k not in drop and parts.get(k) is not None and float(weights[k]) > 0}
    tot = sum(use.values())
    if tot <= 0:
        return None
    return sum(parts[k] * w for k, w in use.items()) / tot


def _r(x, nd=2):
    return None if x is None else round(float(x), nd)


# ----------------------------------------------------------------------
# 讀檔
# ----------------------------------------------------------------------

def load_industry_map(path: str | None = None) -> dict[str, dict]:
    p = _p(path or config.INDUSTRY_MAP_PATH)
    with open(p, encoding="utf-8-sig", newline="") as f:
        return {r["code"].strip(): {k: (v or "").strip() for k, v in r.items()} for r in csv.DictReader(f)}


def _read_csv_by_code(p: Path) -> dict[str, dict]:
    with open(p, encoding="utf-8-sig", newline="") as f:
        return {r["code"].strip(): {k: (v.strip() if isinstance(v, str) else v) for k, v in r.items()}
                for r in csv.DictReader(f)}


def load_features(d: date) -> dict[str, dict]:
    p = _p(config.FEATURES_DIR) / f"{d.isoformat()}.csv"
    if not p.exists():
        raise FileNotFoundError(f"找不到特徵表 {p}（先執行 python features.py --date {d}）")
    return _read_csv_by_code(p)


def load_chips(d: date) -> dict[str, dict]:
    p = _p(config.CHIPS_DIR) / f"{d.isoformat()}.csv"
    return _read_csv_by_code(p) if p.exists() else {}


def load_market(d: date) -> dict:
    p = _p(config.MARKET_DIR) / f"{d.isoformat()}.json"
    if not p.exists():
        return {}
    with open(p, encoding="utf-8-sig") as f:
        return json.load(f)


def load_official_volume(d: date) -> dict[str, float | None]:
    p = _p(config.OFFICIAL_DIR) / f"{d.isoformat()}.csv"
    if not p.exists():
        return {}
    return {c: _num(r.get("trade_volume")) for c, r in _read_csv_by_code(p).items()}


def load_news_scores(d: date, scores_dir: str | Path | None = None) -> tuple[dict[str, float | None], str, list[str]]:
    """讀 B13 的新聞分數 data/news_scores/{d}.csv 與 {d}.meta.json（P-A18，contracts v1.7）。

    回傳（{代號: news_score}, 狀態, notes）：
    - 狀態 ok／partial：照用；列的 status = no_news → 0、llm_failed → None（當作沒有資料，不加不扣）
    - csv 不存在或 meta status = failed → ({}, "missing"／"failed", notes)：新聞權重 0（由 score_day 處理）
    """
    base = _p(scores_dir or getattr(config, "NEWS_SCORES_DIR", "data/news_scores"))
    csv_p, meta_p = base / f"{d.isoformat()}.csv", base / f"{d.isoformat()}.meta.json"
    meta = {}
    if meta_p.exists():
        try:
            meta = json.loads(meta_p.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            meta = {}
    status = str(meta.get("status") or ("ok" if csv_p.exists() else "missing"))
    if status == "failed":
        return {}, "failed", [f"{d} 的新聞分數 meta 狀態為 failed：新聞權重 0，其餘依比例放大"]
    if not csv_p.exists():
        return {}, "missing", [f"沒有 {d} 的新聞分數（{csv_p.parent.name}/{csv_p.name}）：新聞權重 0，其餘依比例放大"]
    out: dict[str, float | None] = {}
    n_failed = 0
    for c, r in _read_csv_by_code(csv_p).items():
        st = (r.get("status") or "ok").strip()
        if st == "llm_failed":
            out[c], n_failed = None, n_failed + 1
        elif st == "no_news":
            out[c] = 0.0
        else:
            out[c] = _num(r.get("news_score"))
    notes = [f"新聞分數 {d}：狀態 {status}、{sum(1 for v in out.values() if v)} 檔有分數"
             + (f"、{n_failed} 檔評分失敗（當作沒有資料）" if n_failed else "")]
    return out, status, notes


def load_news_items(d: date, days: int = 7, ahead: int = 4) -> list[dict]:
    """d 前 days 天到 d 後 ahead 天的新聞檔（data/news/YYYY-MM-DD.jsonl，檔名 = 抓取日）。

    晚上版在 d 當晚或隔天凌晨執行，當時的新聞檔名是 d 或 d 之後的日期，所以要往後多讀幾天；
    要不要計入由各則的 published_at 決定。沒有檔案時回傳空 list。
    """
    from datetime import timedelta
    out = []
    for i in range(-ahead, days):
        p = _p(config.NEWS_DIR) / f"{(d - timedelta(days=i)).isoformat()}.jsonl"
        if not p.exists():
            continue
        with open(p, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
    return out


_MOPS_TEMPLATE = re.compile(r"[（(][^（()）]*?(?:請輸入|請填|請選|請勾選)[^（()）]*?[)）]")
_MOPS_FIELD = re.compile(r"(?:(?<=\s)|^)\d{1,2}\s*[.、]")
_MOPS_EMPTY = {"無", "不適用", "na", "n/a", "否", "-", "—"}


def mops_text(it: dict) -> str:
    """關鍵字比對用的 MOPS 文字（v3.2.3，Q-1029-01）：只看標題與公告「實際填寫的內容」。

    重大訊息的內文是「1.欄位:內容 2.欄位:內容…」。範本的選項說明（例：「異動情形（請輸入「辭職」…或「解任」）」）
    與欄位名稱（例：「表示反對或保留意見之獨立董事姓名:無」）都不算；內容是「無」「不適用」的欄位略過；
    「無保留意見」（正面）不算「保留意見」。"""
    body = _MOPS_TEMPLATE.sub("", str(it.get("summary") or ""))
    pieces = [x for x in _MOPS_FIELD.split(body) if x.strip()] or [body]
    vals = []
    for x in pieces:
        m = re.search(r"[:：]", x)
        v = (x[m.end():] if m else x).strip()
        if v and v.strip(" 。.").lower() not in _MOPS_EMPTY:
            vals.append(v)
    return f"{it.get('title', '')} {' '.join(vals)}".replace("無保留意見", "")


def mops_negative(news_items: list[dict], d: date, window_days: int, keywords: list[str],
                  codes: set[str]) -> dict[str, str]:
    """MOPS 重大訊息中含負面關鍵字者（有效 window_days 個交易日）→ {代號: 主旨}。暫定：A11 改 LLM 判斷（B6）。"""
    import trade_calendar as tc
    start = d
    for _ in range(max(0, window_days - 1)):
        start = tc.prev_trade_date(start)
    out: dict[str, str] = {}
    for it in news_items:
        if it.get("source") != "mops":
            continue
        pub = str(it.get("published_at") or "")[:10]
        try:
            pd_ = date.fromisoformat(pub)
        except ValueError:
            continue
        if not (start <= pd_ <= d):
            continue
        text = mops_text(it)
        hit = next((k for k in keywords if k in text), None)
        if hit is None:
            continue
        for c in it.get("codes") or []:
            if c in codes and c not in out:
                out[c] = f"{pub} {it.get('title', '')}（關鍵字：{hit}）"
    return out


# ----------------------------------------------------------------------
# 每檔股票的原始值整理
# ----------------------------------------------------------------------

FEATURE_FIELDS = ("ret_5d", "ret_20d", "vol_20d", "ma20_gap", "volume_ratio", "ma5", "ma10", "ma20", "ma60",
                  "ma60_slope_20d", "macd_dif", "macd_dea", "macd_hist", "macd_hist_5d_ago", "rsi14",
                  "plus_di", "minus_di", "adx14", "atr14", "atr_pct", "chg_1d", "gap_flag",
                  "avg_trade_value_20d", "high_60d", "mdd_20d", "beta_60d", "below_ma60_days",
                  "trade_days_20d", "close_pos", "up_streak_days", "up_streak_ret")


def _stock_row(code: str, feat: dict) -> dict:
    row = {k: _num(feat.get(k)) for k in FEATURE_FIELDS}
    row["code"] = code
    row["date"] = (feat.get("date") or "").strip()
    # 還原收盤 ≈ MA20 × (1 + 乖離)；與 high_60d 同一套還原價，用來算距 60 日高點
    close = row["ma20"] * (1 + row["ma20_gap"]) if row["ma20"] is not None and row["ma20_gap"] is not None else None
    row["close_adj"] = close
    row["dist_high60"] = (row["high_60d"] / close - 1) if close and row["high_60d"] else None
    row["vol_ratio_1d"] = _num(feat.get("vol_ratio_1d"))       # N5 的量比 = 今日量 ÷ 20 日均量（P-A17 後由特徵表提供）
    return row


def fill_vol_ratio_1d(rows: dict[str, dict], official_volume: dict, chips: dict, notes: list[str]) -> None:
    """特徵表沒有 vol_ratio_1d 時：今日官方成交量 ÷（籌碼檔 volume_20d ÷ 20）；仍沒有 → 暫用 5 日均量 ÷ 20 日均量。"""
    n_off = n_fb = 0
    for c, r in rows.items():
        if r["vol_ratio_1d"] is not None:
            continue
        v = official_volume.get(c) if official_volume else None
        v20 = _num((chips.get(c) or {}).get("volume_20d"))
        if v is not None and v20:
            r["vol_ratio_1d"] = v / (v20 / 20.0)
            n_off += 1
        elif r["volume_ratio"] is not None:
            r["vol_ratio_1d"] = r["volume_ratio"]
            n_fb += 1
    if n_off:
        notes.append(f"量比（今日量 ÷ 20 日均量）{n_off} 檔以官方成交量 ÷ 籌碼檔 20 日成交量計算（特徵表尚無 vol_ratio_1d，P-A17）")
    if n_fb:
        notes.append(f"量比 {n_fb} 檔沒有官方成交量或籌碼成交量，暫用 5 日均量 ÷ 20 日均量（volume_ratio）代替")


# ----------------------------------------------------------------------
# 市場狀態（F4 市場部分，B11）
# ----------------------------------------------------------------------

def score_regime(market: dict, P: Params) -> dict:
    rr, rg = P.risk["market"], P.strategy["regime"]
    nas, sox = _num(market.get("nasdaq_ret_1d")), _num(market.get("sox_ret_1d"))
    us = None if nas is None and sox is None else (sum(x for x in (nas, sox) if x is not None)
                                                   / sum(1 for x in (nas, sox) if x is not None))
    parts = {"taiex_ma20": band(_num(market.get("taiex_ma20_gap")), rr["taiex_ma20"]),
             "vol_pct": band(_num(market.get("taiex_vol_pct_252")), rr["vol_pct"]),
             "us": band(us, rr["us"])}
    score = _weighted(parts, rg["weights"])
    if score is None:
        label = "neutral"
    elif score >= rg["risk_on_min"]:
        label = "risk_on"
    elif score <= rg["risk_off_max"]:
        label = "risk_off"
    else:
        label = "neutral"
    notes = []
    gap, fr = _num(market.get("taiex_ma20_gap")), rg.get("force_risk_off_ma20_gap")   # v3.2.7（空白＝關閉）
    if fr is not None and gap is not None and gap < float(fr) and label != "risk_off":
        notes.append(f"加權指數距月線 {gap:.1%} < {float(fr):.0%}：直接判定 risk_off（原分數 {score}）")
        label = "risk_off"
    return {"label": label, "score": _r(score, 1), "parts": parts, "us_ret_1d": _r(us, 4),
            "taiex_ret_5d": _num(market.get("taiex_ret_5d")), "taiex_ret_20d": _num(market.get("taiex_ret_20d")),
            "notes": notes}


# ----------------------------------------------------------------------
# N5 一般趨勢技術分（B4.1）
# ----------------------------------------------------------------------

def _ma_alignment(r: dict, cfg: dict) -> float | None:
    m5, m20, m60 = r["ma5"], r["ma20"], r["ma60"]
    if None in (m5, m20, m60):
        return None
    if m5 > m20:
        return float(cfg["bull"] if m20 > m60 else cfg["short_up"])
    return float(cfg["short_down"] if m20 > m60 else cfg["bear"])


def _macd(r: dict, step: float) -> float | None:
    dif, dea, h, h5 = r["macd_dif"], r["macd_dea"], r["macd_hist"], r["macd_hist_5d_ago"]
    if None in (dif, dea, h, h5):
        return None
    sgn = lambda x: (x > 0) - (x < 0)
    return float(step * (sgn(dif - dea) + sgn(h) + sgn(h - h5)))


def _dmi(r: dict, cfg: dict) -> float | None:
    p, m = r["plus_di"], r["minus_di"]
    if p is None or m is None:
        return None
    return float(cfg["above"] if p > m else (cfg["equal"] if p == m else cfg["below"]))


def _volume_price(r: dict, cfg: dict) -> tuple[float | None, str]:
    unknown = False
    for rule in cfg["rules"]:
        ok = _cond(r, rule["when"])
        if ok is None:
            unknown = True
            continue
        if ok:
            return float(rule["score"]), rule["name"]
    if unknown and r.get("vol_ratio_1d") is None:
        return None, "資料不足"
    return float(cfg["other"]), "其他"


def is_stall(r: dict, cfg: dict) -> bool | None:
    """爆量滯漲：距 60 日高點 < 3%、量比 > 1.5、當日漲幅 < 1%。"""
    if None in (r["dist_high60"], r["vol_ratio_1d"], r["chg_1d"]):
        return None
    return (r["dist_high60"] < cfg["dist_high60_max"] and r["vol_ratio_1d"] > cfg["volume_ratio_min"]
            and r["chg_1d"] < cfg["chg_1d_max"])


def overheat(r: dict, P: Params) -> tuple[float, list[str]]:
    oh, stall_cfg = P.technical["overheat"], P.strategy["entry"]["stall"]
    total, hits = 0.0, []
    for it in oh["items"]:
        kind = it.get("kind", "field")
        pen = 0.0
        if kind == "field":
            pen = band(r.get(it["field"]), [[op, th, p] for op, th, p in it["levels"]] + [["else", None, 0]]) or 0.0
        elif kind == "streak":
            d_, ret = r["up_streak_days"], r["up_streak_ret"]
            if d_ is not None and ret is not None and d_ >= it["min_days"] and ret > it["min_ret"]:
                pen = float(it["penalty"])
        elif kind == "volume_weak":
            vr, chg, cp = r["vol_ratio_1d"], r["chg_1d"], r["close_pos"]
            if vr is not None and vr > it["volume_ratio_min"] and (
                    (chg is not None and chg < it["chg_1d_max"]) or (cp is not None and cp < it["close_pos_max"])):
                pen = float(it["penalty"])
        elif kind == "stall":
            if is_stall(r, stall_cfg):
                pen = float(it["penalty"])
        if pen:
            total += pen
            hits.append(f"{it['name']} −{pen:g}")
    return min(total, float(oh["cap"])), hits


def score_technical(r: dict, sub_ret20: float | None, taiex_ret20: float | None, P: Params) -> dict:
    T = P.technical
    ind_rs = None if sub_ret20 is None or taiex_ret20 is None else sub_ret20 - taiex_ret20
    stk_rs = None if r["ret_20d"] is None or sub_ret20 is None else r["ret_20d"] - sub_ret20
    vp, vp_rule = _volume_price(r, T["volume_price"])
    factors = {"industry_rs": band(ind_rs, T["bands"]["rs"]),
               "stock_rs": band(stk_rs, T["bands"]["rs"]),
               "ma_alignment": _ma_alignment(r, T["ma_alignment"]),
               "ma60_slope": band(r["ma60_slope_20d"], T["bands"]["ma60_slope"]),
               "macd": _macd(r, T["macd"]["step"]),
               "rsi": band(r["rsi14"], T["bands"]["rsi"]),
               "dmi": _dmi(r, T["dmi"]),
               "volume_price": vp}
    w = T["factor_weights"]
    na = [k for k, v in factors.items() if v is None]
    weighted = sum(float(w[k]) * v for k, v in factors.items() if v is not None)
    coef = band(r["adx14"], T["bands"]["adx_coef"])
    if coef is None:
        na.append("adx")
        coef = 1.0
    oh, oh_hits = overheat(r, P)
    pen = P.strategy["stock_score"]["na_penalty"]
    score = weighted * coef - oh - pen * len(na)
    return {"score": round(score, 2), "weighted": round(weighted, 2), "adx_coef": coef, "overheat": oh,
            "overheat_hits": oh_hits, "factors": factors, "na": na, "volume_price_rule": vp_rule,
            "industry_rs": _r(ind_rs, 4), "stock_rs": _r(stk_rs, 4)}


# ----------------------------------------------------------------------
# N4 籌碼分（B4.2）
# ----------------------------------------------------------------------

def score_chips(ch: dict | None, market_name: str, P: Params) -> dict:
    pen = P.strategy["stock_score"]["na_penalty"]
    if not ch:
        return {"score": None, "factors": {}, "na": ["all"], "skipped": [], "notes": ["沒有籌碼資料"]}
    v = {k: _num(x) for k, x in ch.items()}
    days5, days20 = v.get("days_5d"), v.get("days_20d")
    otc = market_name == "上櫃"
    factors, na, skipped = {}, [], []

    def ratio(num, den):
        if v.get(num) is None or not v.get(den):
            return None
        return v[num] / v[den]

    for rule in P.chips:
        f, kind = rule["factor"], rule["kind"]
        rows = [[">=", float(rule["ge_p100"]), 100]] if rule["ge_p100"] else []
        for col, sc in (("ge_p50", 50), ("ge_0", 0), ("ge_m50", -50)):
            if rule[col]:
                rows.append([">=", float(rule[col]), sc])
        rows.append(["else", None, -100])
        need20 = rule["den"].endswith("20d") or f.endswith("20d")
        short = (days20 if need20 else days5)
        full = 20 if need20 else 5
        if kind == "ratio":
            x = ratio(rule["num"], rule["den"])
            s = band(x, rows)
        elif kind == "consensus":
            th = float(rule["ge_p100"])
            rs = [ratio(n, "volume_5d") for n in ("foreign_net_5d", "trust_net_5d", "dealer_net_5d")]
            if any(x is None for x in rs):
                s = None
            else:
                b = sum(1 for x in rs if x >= th)
                sl = sum(1 for x in rs if x <= -th)
                s = 100.0 if b == 3 else 50.0 if (b == 2 and sl == 0) else -100.0 if sl == 3 else \
                    -50.0 if (sl == 2 and b == 0) else 0.0
        elif kind == "hold_change":
            a, b_ = v.get(rule["num"]), v.get(rule["den"])
            if otc and a is None:
                skipped.append(f)            # G8：上櫃沒有外資持股比例 → 資料來源沒有，不扣分
                continue
            s = band(None if a is None or b_ is None else (a - b_) * 100.0, rows)
        else:
            raise ValueError(f"chips_rules.csv 不認得的 kind：{kind}")
        if s is None and otc and short is not None and short < full:
            skipped.append(f)                # G8：上櫃資料累積期間 → 來源沒有，不扣分
            continue
        factors[f] = s
        if s is None:
            na.append(f)
    weights = {r["factor"]: float(r["weight"]) for r in P.chips if r["factor"] not in skipped}
    tot = sum(weights.values())
    if tot <= 0:
        return {"score": None, "factors": factors, "na": na, "skipped": skipped, "notes": ["籌碼因子全部沒有資料"]}
    score = sum(weights[k] * (factors[k] or 0.0) for k in weights) / tot - pen * len(na)
    return {"score": round(score, 2), "factors": factors, "na": na, "skipped": skipped, "notes": []}


# ----------------------------------------------------------------------
# 風險控管（B4.3）
# ----------------------------------------------------------------------

def risk_f4_stock(r: dict, P: Params, nav: float) -> float | None:
    S = P.risk["stock"]
    order = nav * float(S["liquidity_order_weight"])
    liq = order / r["avg_trade_value_20d"] if r["avg_trade_value_20d"] else None
    parts = {"liquidity": band(liq, S["liquidity"]),
             "atr_pct": band(r["atr_pct"], S["atr_pct"]),
             "gap": band(r["gap_flag"], S["gap"]) if S.get("gap") else None}
    return _weighted(parts, S["weights"])


def risk_scores(rows: dict[str, dict], regime: str, P: Params, nav: float | None = None) -> dict[str, dict]:
    nav = float(nav or config.INITIAL_CAPITAL)
    S = P.risk["stock"]
    inv = {}
    for fld, direction in S["inverse_pctl"].items():
        pct = percentile({c: r.get(fld) for c, r in rows.items()})
        inv[fld] = {c: (None if v is None else (v if direction > 0 else 100.0 - v)) for c, v in pct.items()}
    out = {}
    pen = P.strategy["regime"]["risk_off_penalty"] if regime == "risk_off" else 0.0
    for c, r in rows.items():
        f4 = risk_f4_stock(r, P, nav)
        ivals = [inv[f][c] for f in inv if inv[f][c] is not None]
        ip = sum(ivals) / len(ivals) if ivals else None
        share = float(S["f4_share"])
        if f4 is None and ip is None:
            score = None
        elif f4 is None:
            score = ip
        elif ip is None:
            score = f4
        else:
            score = share * f4 + (1 - share) * ip
        if score is not None:
            score = max(0.0, min(100.0, score - pen))
        out[c] = {"score": _r(score), "f4": _r(f4), "inverse_pctl": _r(ip)}
    return out


# ----------------------------------------------------------------------
# 超跌反彈（B4.4）
# ----------------------------------------------------------------------

def rebound_score(r: dict, regime: str, news_ok: bool, mops_bad: bool, P: Params) -> tuple[float, list[str]]:
    R = P.strategy.get("rebound")
    if not R:                                   # 選股設計 v2.2：超跌反彈股刪除
        return 0.0, ["超跌反彈股已停用"]
    why = []
    if regime == "risk_off":
        return 0.0, ["市場狀態 risk_off"]
    if not news_ok:
        return 0.0, ["news_score ≤ −60"]
    if mops_bad:
        return 0.0, ["MOPS 重大負面"]
    if r["ret_20d"] is None or r["rsi14"] is None:
        return 0.0, ["資料不足"]
    if not (r["ret_20d"] <= R["oversold_ret_20d_max"] and r["rsi14"] <= R["oversold_rsi_max"]):
        return 0.0, ["未超跌"]
    up = r["chg_1d"] is not None and r["chg_1d"] > 0
    above = r["close_adj"] is not None and r["ma5"] is not None and r["close_adj"] > r["ma5"]
    if not (up or above):
        return 0.0, ["超跌但價格未確認（未收紅、未站上 MA5）"]
    why.append("超跌且價格確認")
    strong = (r["vol_ratio_1d"] is not None and r["vol_ratio_1d"] >= R["strong_volume_ratio_min"]
              and r["macd_hist"] is not None and r["macd_hist_5d_ago"] is not None
              and r["macd_hist"] > r["macd_hist_5d_ago"])
    if strong:
        why.append("量比與 MACD 柱轉強")
        return float(R["score_strong"]), why
    return float(R["score_basic"]), why


# ----------------------------------------------------------------------
# 篩選（B3、B4.4）
# ----------------------------------------------------------------------

def atr_weight_cap(r: dict, P: Params) -> float | None:
    """ATR 風險預算的權重上限 = 0.6% ÷ (停損倍數 × ATR%)（B11）。"""
    if not r["atr_pct"]:
        return None
    return P.strategy["entry"]["atr_risk_budget"] / (P.strategy["exits"]["stop_k"] * r["atr_pct"])


def eligibility(r: dict, d: date, vol_ok: bool | None, liq_pct: float | None, news_score: float | None,
                mops_bad: str | None, P: Params) -> list[str]:
    E = P.strategy["eligibility"]
    fails = []
    if r["date"] != d.isoformat():
        fails.append(f"特徵日期 {r['date'] or '無'} ≠ {d}")
    if r["trade_days_20d"] is None or r["trade_days_20d"] < E["require_trade_days_20d"]:
        fails.append(f"近 20 日有成交天數 {r['trade_days_20d']}")
    if vol_ok is False:
        fails.append("T-1 官方成交量為 0（停牌或無成交）")
    if mops_bad:
        fails.append(f"MOPS 重大負面：{mops_bad}")
    if news_score is not None and news_score <= E["news_score_min"]:
        fails.append(f"news_score {news_score:.0f} ≤ {E['news_score_min']}")
    if liq_pct is None:
        fails.append("沒有 20 日日均成交金額")
    elif liq_pct < E["liquidity_bottom_pct"] * 100:
        fails.append(f"20 日日均成交金額在 103 檔後 {E['liquidity_bottom_pct']:.0%}")
    return fails


def trend_entry(r: dict, tech: float, P: Params, tech_min: float | None = None,
                market_ok: bool | None = None) -> list[str]:
    """A 層買進門檻 8 項＋不追買（N5 10/23）。market_ok = 大盤收盤 > 大盤 MA20（None = 沒有市場層，不檢查）。"""
    E = P.strategy["entry"]
    tmin = E["tech_min"] if tech_min is None else tech_min
    fails = []
    if tech < tmin:
        fails.append(f"技術分 {tech:.1f} < {tmin}")
    st = is_stall(r, E["stall"])
    if st:
        fails.append("爆量滯漲")
    cap = atr_weight_cap(r, P)
    if cap is None:
        fails.append("沒有 ATR%")
    elif cap < E["atr_min_weight"]:
        fails.append(f"ATR 權重上限 {cap:.2%} < {E['atr_min_weight']:.0%}")
    if r["chg_1d"] is None or r["chg_1d"] > E["chg_1d_max"]:
        chg = "無" if r["chg_1d"] is None else f"{r['chg_1d']:.2%}"
        fails.append(f"當日漲幅 {chg} > {E['chg_1d_max']:.0%}")
    if r["close_pos"] is None or r["close_pos"] < E["close_pos_min"]:
        fails.append(f"收盤位置 {r['close_pos']} < {E['close_pos_min']}")
    nc = E["no_chase"]
    if r["ma20_gap"] is not None and r["ma20_gap"] > nc["ma20_gap_max"]:
        fails.append(f"不追買：收盤 > MA20 × {1 + nc['ma20_gap_max']:.2f}")
    if r["rsi14"] is not None and r["rsi14"] > nc["rsi_max"]:
        fails.append(f"不追買：RSI14 {r['rsi14']:.1f} > {nc['rsi_max']}")
    if nc.get("market_above_ma20") and market_ok is False:
        fails.append("不追買：大盤收盤 ≤ 大盤 MA20（只用在 A 層，暫定 W5）")
    return fails


def chips_buy_fails(ch: dict | None, chs: dict, market_name: str, P: Params) -> list[str]:
    """籌碼面買進條件 4 項（A 層，U6）：總分 ≥ 50、外資 5 日比值 > 0、投信 5 日比值 > 0、一致性 ≥ 50。"""
    C = P.strategy.get("chips_buy")
    if not C:
        return []
    fails = []
    if chs.get("score") is None or chs["score"] < C["score_min"]:
        fails.append(f"籌碼總分 {chs.get('score')} < {C['score_min']}")
    v = {k: _num(x) for k, x in (ch or {}).items()}

    def ratio(n):
        return None if v.get(n) is None or not v.get("volume_5d") else v[n] / v["volume_5d"]
    fr, tr = ratio("foreign_net_5d"), ratio("trust_net_5d")
    if fr is None or fr <= C["foreign_5d_min"]:
        fails.append("外資 5 日未淨買超")
    if tr is None:
        if not (market_name == "上櫃" and "trust_5d" in (chs.get("skipped") or [])):
            fails.append("沒有投信 5 日資料")
    elif tr <= C["trust_5d_min"]:
        fails.append("投信 5 日未淨買超")
    cons = (chs.get("factors") or {}).get("consensus_5d")
    if cons is None or cons < C["consensus_min"]:
        fails.append(f"三大法人一致性 {cons} < {C['consensus_min']}")
    return fails


def chips_floor_ok(st: dict, P: Params) -> bool:
    """買進的籌碼下限（tiers.chips_min，v3.2.1）：籌碼分數 < 下限 → 不買（與出場門檻一致）；N/A 不擋。"""
    m = (P.strategy.get("tiers") or {}).get("chips_min")
    sc = (st.get("chips") or {}).get("score")
    return m is None or sc is None or sc >= m


def assign_tier(st: dict, r: dict, P: Params) -> str | None:
    """三層遞補（B3）：A = 基本資格＋A 層門檻＋籌碼條件；B、C 見 strategy.yaml tiers。"""
    if st["eligibility_fails"]:
        return None
    T = P.strategy.get("tiers") or {}
    if not chips_floor_ok(st, P):
        return None
    if not st["trend_entry_fails"] and not st["chips_buy_fails"]:
        return "A"
    ai, chg = st.get("ai_momentum"), r["chg_1d"]
    B = T.get("B")
    if B and ai is not None and chg is not None:
        ok = (st["tech"]["score"] >= B["tech_min"] and ai > B["ai_min"] and chg <= B["chg_1d_max"])
        if B.get("above_ma20"):
            ok = ok and r["ma20_gap"] is not None and r["ma20_gap"] > 0
        if B.get("rsi_max") is not None:
            ok = ok and r["rsi14"] is not None and r["rsi14"] <= B["rsi_max"]
        if B.get("no_stall"):
            ok = ok and not is_stall(r, P.strategy["entry"]["stall"])
        if ok:
            return "B"
    C = T.get("C")
    if C and ai is not None and chg is not None and ai > C["ai_min"] and chg <= C["chg_1d_max"]:
        return "C"
    return None


def rebound_entry(r: dict, rb: float, oh: float, regime: str, P: Params) -> list[str]:
    R, E = P.strategy.get("rebound"), P.strategy["entry"]
    if not R:
        return ["超跌反彈股已停用"]
    fails = []
    if rb < R["entry_score_min"]:
        fails.append(f"超跌反彈分數 {rb:g} < {R['entry_score_min']}")
        return fails
    if is_stall(r, E["stall"]):
        fails.append("爆量滯漲")
    cap = atr_weight_cap(r, P)
    if cap is None or cap < E["atr_min_weight"]:
        fails.append("ATR 名目曝險過高" if cap is not None else "沒有 ATR%")
    if oh > 0:
        fails.append(f"有過熱扣分 {oh:g}")
    if r["below_ma60_days"] is None or r["below_ma60_days"] > R["below_ma60_days_max"]:
        fails.append(f"連續收盤 < MA60 {r['below_ma60_days']} 日")
    if r["mdd_20d"] is None or r["mdd_20d"] <= R["mdd_20d_min"]:
        fails.append(f"20 日最大回撤 {r['mdd_20d']}")
    if r["beta_60d"] is None or r["beta_60d"] > R["beta_60d_max"]:
        fails.append(f"Beta {r['beta_60d']}")
    if regime == "risk_off":
        fails.append("市場狀態 risk_off")
    return fails


# ----------------------------------------------------------------------
# 主要函式
# ----------------------------------------------------------------------

def _news_weights(weights: dict, mode: str) -> tuple[dict, set]:
    return weights, ({"news"} if mode != "on" else set())


def score_day(d: date, *, features: dict | None = None, chips: dict | None = None, market: dict | None = None,
              official_volume: dict | None = None, news_scores: dict | None = None, news_items: list | None = None,
              industry_map: dict | None = None, params: Params | None = None, nav: float | None = None) -> dict:
    """算 d 日（T-1）收盤後的分數。缺少的資料依規則處理並寫進 notes；特徵表是唯一必要的輸入。"""
    P = params or load_params()
    imap = industry_map if industry_map is not None else load_industry_map()
    feats = features if features is not None else load_features(d)
    chips_d = chips if chips is not None else load_chips(d)
    mkt = market if market is not None else load_market(d)
    vol = official_volume if official_volume is not None else load_official_volume(d)
    S = P.strategy
    mode = S["news"]["mode"] or "off"
    if mode is False:
        mode = "off"
    notes = []
    news_status = "given" if news_scores is not None else "off"
    if news_scores is None and mode != "off":
        news_scores, news_status, nn = load_news_scores(d)
        notes += nn
    news_scores = news_scores or {}
    if mode == "on" and not news_scores:
        notes.append("新聞模式 on，但沒有可用的新聞分數：今天新聞權重 0")
        mode = "on_missing"            # 權重比照 off（_news_weights 只有 "on" 才計入新聞）
    use_news = mode == "on"
    if not chips_d:
        notes.append(f"沒有 {d} 的籌碼資料（data/chips/）：籌碼分為 N/A，產業與個股的籌碼權重依比例放大")
    if not mkt:
        notes.append(f"沒有 {d} 的市場層資料（data/market/）：regime 視為 neutral，產業相對強弱改用 103 檔等權報酬代替 TAIEX")
    if mode != "on":
        notes.append(f"新聞模式 {mode}：新聞權重 0，其餘依比例放大")
    items = news_items if news_items is not None else load_news_items(d, days=7)
    mops = mops_negative(items, d, S["eligibility"]["mops_window_days"],
                         S["eligibility"]["mops_negative_keywords"], set(imap))
    if not items:
        notes.append("沒有新聞檔（data/news/）：MOPS 重大負面未檢查")

    rows = {c: _stock_row(c, feats[c]) for c in imap if c in feats}
    missing = sorted(set(imap) - set(rows))
    if missing:
        notes.append(f"特徵表缺 {len(missing)} 檔：{', '.join(missing[:10])}{' …' if len(missing) > 10 else ''}")
    fill_vol_ratio_1d(rows, vol, chips_d, notes)
    if not P.risk["stock"].get("gap"):
        notes.append("風險表的跳空風險需要近 10 日跳空紀錄，暫列 N/A（權重依比例放大，P-A17）")
    regime = score_regime(mkt, P)
    notes += regime["notes"]
    gap = _num(mkt.get("taiex_ma20_gap")) if mkt else None
    market_ok = None if gap is None else gap > 0          # 大盤收盤 > 大盤 MA20（A 層，暫定 W5）
    if market_ok is False:
        notes.append("大盤收盤 ≤ 大盤 MA20：A 層今天不新增買進（暫定 W5），名額由 B、C 層遞補")

    # 子產業等權報酬（只用 103 檔內、有值者）
    subs: dict[str, list[str]] = {}
    for c, info in imap.items():
        subs.setdefault(info["sub_industry"], []).append(c)

    def sub_mean(fld):
        out = {}
        for s, cs in subs.items():
            vals = [rows[c][fld] for c in cs if c in rows and rows[c][fld] is not None]
            out[s] = sum(vals) / len(vals) if vals else None
        return out
    sub_r20, sub_r5 = sub_mean("ret_20d"), sub_mean("ret_5d")
    taiex20, taiex5 = regime["taiex_ret_20d"], regime["taiex_ret_5d"]
    if taiex20 is None:
        allv = [r["ret_20d"] for r in rows.values() if r["ret_20d"] is not None]
        taiex20 = sum(allv) / len(allv) if allv else None
    if taiex5 is None:
        allv = [r["ret_5d"] for r in rows.values() if r["ret_5d"] is not None]
        taiex5 = sum(allv) / len(allv) if allv else None

    liq = percentile({c: r["avg_trade_value_20d"] for c, r in rows.items()})
    risk = risk_scores(rows, regime["label"], P, nav)

    stocks: dict[str, dict] = {}
    for c, r in rows.items():
        info = imap[c]
        sub = info["sub_industry"]
        tech = score_technical(r, sub_r20[sub], taiex20, P)
        chs = score_chips(chips_d.get(c), info["market"], P)
        ns = news_scores.get(c) if mode != "off" else None       # shadow 只記錄，不影響選股
        ns_used = ns if use_news else None
        news_ok = ns_used is None or ns_used > S["eligibility"]["news_score_min"]
        rb, rb_why = rebound_score(r, regime["label"], news_ok, c in mops, P)
        v = vol.get(c) if vol else None
        elig = eligibility(r, d, None if not vol else (v is not None and v > 0), liq[c], ns_used, mops.get(c), P)
        stocks[c] = {
            "code": c, "name": info["name"], "market": info["market"], "sub_industry": sub,
            "tech": tech, "chips": chs, "risk": risk[c], "news_score": ns,
            "rebound": {"score": rb, "why": rb_why},
            "eligibility_fails": elig,
            "trend_entry_fails": trend_entry(r, tech["score"], P, market_ok=market_ok),
            "chips_buy_fails": chips_buy_fails(chips_d.get(c), chs, info["market"], P),
            "rebound_entry_fails": rebound_entry(r, rb, tech["overheat"], regime["label"], P),
            "atr_weight_cap": _r(atr_weight_cap(r, P), 4),
            "raw": {k: r.get(k) for k in ("ret_5d", "ret_20d", "rsi14", "atr_pct", "close_pos", "vol_ratio_1d", "volume_ratio", "vol_20d",
                                      "ma20_gap", "chg_1d", "avg_trade_value_20d")},
        }

    # 產業動能（B2）
    W = S["industry"]["weights"]
    rs20 = {s: (None if sub_r20[s] is None or taiex20 is None else sub_r20[s] - taiex20) for s in subs}
    rs5 = {s: (None if sub_r5[s] is None or taiex5 is None else sub_r5[s] - taiex5) for s in subs}
    p20, p5 = percentile(rs20), percentile(rs5)
    industries = []
    for s, cs in subs.items():
        mem = [stocks[c] for c in cs if c in stocks]
        chv = [m["chips"]["score"] for m in mem if m["chips"]["score"] is not None]
        tv = [max(-100.0, min(100.0, m["tech"]["score"])) for m in mem]
        nv = [m["news_score"] for m in mem if m["news_score"] is not None]
        parts = {"rs20": p20[s], "rs5": p5[s],
                 "news": to01(sum(nv) / len(nv)) if nv else None,
                 "chips": to01(sum(chv) / len(chv)) if chv else None,
                 "tech_health": to01(sum(tv) / len(tv)) if tv else None}
        _, drop = _news_weights(W, mode)
        score = _weighted(parts, W, drop)
        n_trend_ok = sum(1 for m in mem if not m["eligibility_fails"] and not m["trend_entry_fails"]
                         and not m["chips_buy_fails"])
        industries.append({"sub_industry": s, "n_members": len(cs), "n_scored": len(mem),
                           "ret_20d": _r(sub_r20[s], 4), "ret_5d": _r(sub_r5[s], 4),
                           "rs20": _r(rs20[s], 4), "rs5": _r(rs5[s], 4),
                           "parts": {k: _r(v) for k, v in parts.items()}, "score": _r(score),
                           "n_trend_eligible": n_trend_ok})
    industries.sort(key=lambda x: (-(x["score"] if x["score"] is not None else -1), x["sub_industry"]))
    for i, it in enumerate(industries, start=1):
        it["rank"] = i
    ind_score = {it["sub_industry"]: it["score"] for it in industries}

    # AIMomentumScore 與超跌反彈排序分數（B4、B4.4）
    SW = S["stock_score"]["weights"]
    RW = (S.get("rebound") or {}).get("rank_weights") or {"rebound": 1.0}
    for c, st in stocks.items():
        parts = {"tech": to01(st["tech"]["score"]), "news": to01(st["news_score"]),
                 "chips": to01(st["chips"]["score"]), "industry": ind_score.get(st["sub_industry"]),
                 "risk": st["risk"]["score"]}
        _, drop = _news_weights(SW, mode)
        st["ai_momentum"] = _r(_weighted(parts, SW, drop))
        st["ai_parts"] = {k: _r(v) for k, v in parts.items()}
        rparts = {"rebound": st["rebound"]["score"], "news": parts["news"], "chips": parts["chips"],
                  "risk": parts["risk"]}
        _, drop = _news_weights(RW, mode)
        st["rebound_rank"] = _r(_weighted(rparts, RW, drop)) if st["rebound"]["score"] > 0 else None
        st["tier"] = assign_tier(st, rows[c], P)
        st["trend_ok"] = st["tier"] == "A"
        st["rebound_ok"] = False                    # 超跌反彈股已刪除（選股設計 v2.2）

    return {"date": d.isoformat(), "params_version": {"strategy": S.get("version"),
                                                      "technical": P.technical.get("version"),
                                                      "risk": P.risk.get("version")},
            "news_mode": mode, "news_status": news_status, "market_above_ma20": market_ok, "regime": regime, "taiex_ret_20d": _r(taiex20, 4), "taiex_ret_5d": _r(taiex5, 4),
            "industries": industries, "stocks": stocks, "mops_negative": mops, "notes": notes}


def select_industries(res: dict, P: Params | None = None) -> dict:
    """B2 的入選規則（選股設計 v2.2）：依產業動能排名取前 n_main 個，不設門檻（V2）；
    名額不足由三層遞補補足（B3），不再因合格股票不足而跳過子產業。"""
    P = P or load_params()
    n = P.strategy["industry"]["n_main"]
    ranked = [it for it in res["industries"] if it["score"] is not None]
    chosen = [it["sub_industry"] for it in ranked[:n]]
    return {"selected": chosen, "relaxed_to_three": [], "skipped": []}


def save_scores(res: dict, out_dir: str | None = None) -> str:
    p = _p(out_dir or config.STATE_DIR) / f"scores_{res['date']}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    return str(p)


def _summary(res: dict, sel: dict, top: int = 8) -> str:
    lines = [f"=== 評分 {res['date']}（regime {res['regime']['label']}，分數 {res['regime']['score']}；新聞 {res['news_mode']}）==="]
    lines.append("子產業排名（產業動能 0–100｜RS20、RS5 百分位、籌碼、技術健康｜通過門檻的趨勢股）：")
    for it in res["industries"]:
        p = it["parts"]
        mark = "★" if it["sub_industry"] in sel["selected"] else " "
        lines.append(f" {mark}{it['rank']:>2}. {it['sub_industry']:<16} {it['score'] if it['score'] is not None else '-':>6}"
                     f" ｜{p['rs20']} {p['rs5']} {p['chips']} {p['tech_health']}｜{it['n_trend_eligible']}/{it['n_scored']}")
    ok = sorted((s for s in res["stocks"].values() if s["trend_ok"]), key=lambda s: -(s["ai_momentum"] or 0))
    lines.append(f"通過趨勢股門檻 {len(ok)} 檔，AIMomentumScore 前 {top}：")
    for s in ok[:top]:
        lines.append(f"   {s['code']} {s['name']:<6} {s['ai_momentum']:>6}（技術 {s['tech']['score']}、籌碼 "
                     f"{s['chips']['score']}、風險 {s['risk']['score']}）{s['sub_industry']}")
    rb = sorted((s for s in res["stocks"].values() if s["rebound_ok"]), key=lambda s: -(s["rebound_rank"] or 0))
    lines.append(f"通過超跌反彈門檻 {len(rb)} 檔" + ("：" + "、".join(f"{s['code']}({s['rebound_rank']})" for s in rb[:6]) if rb else ""))
    for n in res["notes"]:
        lines.append(f"  · {n}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="A8 評分引擎：算 d 日收盤後的分數")
    ap.add_argument("--date", help="資料日（T-1），預設 = 最近一個已收盤交易日")
    ap.add_argument("--no-save", action="store_true", help="只印摘要，不存 state/scores_<d>.json")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    if a.date:
        d = date.fromisoformat(a.date)
    else:
        import trade_calendar as tc
        d = tc.prev_trade_date(tc.next_trade_date(tc.now_taipei()))
    res = score_day(d)
    sel = select_industries(res)
    res["selection"] = sel
    print(_summary(res, sel))
    if not a.no_save:
        print(f"已存 {save_scores(res)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
