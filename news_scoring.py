"""B13：新聞量化（介面 ②「新聞分數」P-A18；⑥ news_scoring.build）。原 A11，10/21 轉給 B（A-N31）。

依據：選股設計 v2.1 B10 第 2–6 階段、交接說明第 2 節。流程：

    1 讀新聞     data/news/*.jsonl（含 backfill/）中 published_at ∈ (cutoff − decay_days 天, cutoff] 的報導（含完全重複的轉載）
    2 同事件分群 dup_of 串起來；其餘 48 小時內、標題字元 bigram Jaccard ≥ NEWS_EVENT_SIM，或有共同代號且
                 較短標題 ≥ NEWS_EVENT_OVERLAP 的 bigram 出現在另一則 → 合併；
                 主文 = 來源可信度最高（mops > cna > udn > yahoo_tw）、再取最早的一篇
    3 LLM 理解   prompts/news.md（llm.ask，A 維護；temperature 0、每次呼叫上限 NEWS_LLM_TIMEOUT_SEC、回傳實際 token 數）：影響哪些股票（103 檔內）、D、I、N、T、fact_type、60 字摘要；
                 依內容雜湊快取在 data/news_scores/cache/（標題＋摘要＋prompt_version＋model_version），重跑結果相同
    4 量化       H1 = min(100, 48 小時內篇數（含重複）× NEWS_H1_PER_ARTICLE)
                 H2 = 熱度突增（params switches.h2 = false 時不計，權重依比例分給其他 H）
                 H3 = min(100, 不同來源數 × NEWS_H3_PER_SOURCE)
                 H4 = 該股近 NEWS_H4_DAYS 天中有新聞的天數 ÷ NEWS_H4_DAYS × 100（data/news_stats/ 計數歷史）
                 H  = 0.3 H1 ＋ 0.2 H2 ＋ 0.2 H3 ＋ 0.3 H4（params news.heat_weights）
                 單則分數 = D × (0.3 I ＋ 0.2 N ＋ 0.15 T ＋ 0.35 H)（params news.item_weights），−100～+100
    5 彙總       news_score = 3 日內各則分數依時間衰減加權平均（距 cutoff 每滿 1 天權重減半）；沒有新聞 = 0
    6 輸出       data/news_scores/{d}.csv（103 檔每檔一列）、{d}_items.jsonl（事件 × 代號）、{d}.meta.json；
                 計數歷史 data/news_stats/{d}.json

H1、H3、H4 的換算尺度與 H2 關閉時的權重處理是 B 的暫定（N2 原文確認前，常數在 config.py [B]）。
d = 收集日（與特徵檔同一天）；cutoff = min(現在, d 的 config.NEWS_SCORE_CUTOFF)。
csv 只在完成時寫出；LLM 全部失敗 → 只寫 meta（status = failed），A 端新聞權重 0。

用法：python news_scoring.py [--date YYYY-MM-DD]
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import config
from trade_calendar import TZ, is_trade_date, now_taipei, prev_trade_date

ROOT = Path(__file__).resolve().parent
CSV_COLUMNS = ["code", "news_score", "n_items", "n_events", "top_item_ids", "status"]
ITEM_FIELDS = ["item_id", "code", "primary_news_id", "news_ids", "title", "url", "archive_url", "source",
               "published_at", "fetched_at", "fact_type", "D", "I", "N", "T", "H", "H1", "H2", "H3", "H4",
               "item_score", "summary", "content_hash"]
FACT_TYPES = ("confirmed", "media_speculation", "analyst_speculation", "ai_inference")
SOURCE_RANK = {"mops": 0, "cna": 1, "udn": 2, "yahoo_tw": 3}


def _p(rel) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else ROOT / p


def scores_dir() -> Path:
    return _p(getattr(config, "NEWS_SCORES_DIR", "data/news_scores"))


def iso(dt: datetime) -> str:
    return dt.astimezone(TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def parse_ts(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=TZ)


# ----------------------------------------------------------------------
# 參數與輸入
# ----------------------------------------------------------------------

def load_news_params(params_dir: str | Path | None = None) -> dict:
    """params/strategy.yaml 的 news 與 switches（A 維護，B 只讀）。"""
    import yaml
    d = Path(params_dir) if params_dir else ROOT / "params"
    with open(d / "strategy.yaml", encoding="utf-8") as f:
        s = yaml.safe_load(f)
    n = s["news"]
    return {"heat_weights": {k: float(v) for k, v in n["heat_weights"].items()},
            "item_weights": {k: float(v) for k, v in n["item_weights"].items()},
            "decay_days": int(n.get("decay_days", 3)),
            "h2": bool((s.get("switches") or {}).get("h2", False)),
            "mode": n.get("mode")}


def load_universe103() -> list[dict]:
    p = _p(getattr(config, "INDUSTRY_MAP_PATH", "industry_map.csv"))
    with open(p, encoding="utf-8-sig", newline="") as f:
        return [{"code": r["code"].strip(), "name": r["name"].strip(), "sub_industry": r["sub_industry"].strip()}
                for r in csv.DictReader(f)]


def load_items(d: date, cutoff: datetime, days: int) -> list[dict]:
    """d 前後的新聞檔中，published_at ∈ (cutoff − days 天, cutoff] 的報導（同 news_id 只取一次）。"""
    start = cutoff - timedelta(days=days)
    news = _p(config.NEWS_DIR)
    files = []
    for i in range(days + 2, -2, -1):
        x = d - timedelta(days=i)
        files += [news / f"{x}.jsonl", news / "backfill" / f"{x}.jsonl"]
    seen, out = set(), []
    for p in files:
        if not p.exists():
            continue
        with open(p, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                pub = parse_ts(r.get("published_at"))
                if not r.get("news_id") or r["news_id"] in seen or pub is None or not (start < pub <= cutoff):
                    continue
                seen.add(r["news_id"])
                r["_pub"] = pub
                out.append(r)
    return sorted(out, key=lambda r: (r["_pub"], r["news_id"]))


# ----------------------------------------------------------------------
# 同事件分群
# ----------------------------------------------------------------------

def _norm_title(t: str) -> str:
    t = re.sub(r"^\s*\d{4}\s+", "", t or "")                         # MOPS 標題開頭的代號（保留簡稱）
    return re.sub(r"[【】\[\]（）()「」『』《》〈〉:：,，、。．.!！?？\-—_｜|/\s]", "", t)


def _bigrams(s: str) -> set[str]:
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) > 1 else {s}


def similarity(a: str, b: str) -> float:
    """標題字元 bigram 的 Jaccard 相似度。"""
    x, y = _bigrams(_norm_title(a)), _bigrams(_norm_title(b))
    return len(x & y) / len(x | y) if x and y else 0.0


def overlap(a: str, b: str) -> float:
    """較短標題的 bigram 有幾成出現在另一個標題（用於「同一檔股票」的報導，例：MOPS 公告與媒體轉述）。"""
    x, y = _bigrams(_norm_title(a)), _bigrams(_norm_title(b))
    return len(x & y) / min(len(x), len(y)) if x and y and min(len(x), len(y)) >= 6 else 0.0


def same_event(a: dict, b: dict, sim: float) -> bool:
    if abs((a["_pub"] - b["_pub"]).total_seconds()) > 48 * 3600:
        return False
    if a.get("source") == "mops" and b.get("source") == "mops":
        return False                     # 每則重大訊息都是獨立公告（完全重複的已由 dup_of 合併）
    if similarity(a["title"], b["title"]) >= sim:
        return True
    share_code = set(a.get("codes") or []) & set(b.get("codes") or [])
    return bool(share_code) and overlap(a["title"], b["title"]) >= config.NEWS_EVENT_OVERLAP


def group_events(items: list[dict], sim: float | None = None) -> list[dict]:
    """報導 → 事件。dup_of 一律同事件；其餘標題相似度 ≥ sim 且相差 48 小時內者合併。"""
    sim = config.NEWS_EVENT_SIM if sim is None else sim
    parent = {r["news_id"]: r["news_id"] for r in items}
    by_id = {r["news_id"]: r for r in items}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for r in items:
        if r.get("dup_of") and r["dup_of"] in parent:
            union(r["dup_of"], r["news_id"])
    roots = [r for r in items if not r.get("dup_of") or r["dup_of"] not in parent]
    for i, a in enumerate(roots):
        for b in roots[i + 1:]:
            if same_event(a, b, sim):
                union(a["news_id"], b["news_id"])
    groups: dict[str, list[dict]] = {}
    for r in items:
        groups.setdefault(find(r["news_id"]), []).append(r)
    events = []
    for members in groups.values():
        members.sort(key=lambda r: (SOURCE_RANK.get(r.get("source"), 9), r["_pub"], r["news_id"]))
        primary = members[0]
        codes = []
        for m in members:
            for c in m.get("codes") or []:
                if c not in codes:
                    codes.append(c)
        events.append({
            "event_id": "ev:" + hashlib.sha1(primary["news_id"].encode("utf-8")).hexdigest()[:10],
            "primary": primary, "members": members, "codes_hint": codes,
            "sources": sorted({m.get("source") for m in members if m.get("source")}),
        })
    return sorted(events, key=lambda e: (e["primary"]["_pub"], e["event_id"]))


# ----------------------------------------------------------------------
# LLM 與快取
# ----------------------------------------------------------------------

def prompt_text() -> str:
    return (ROOT / "prompts" / "news.md").read_text(encoding="utf-8")


def prompt_version(text: str | None = None) -> str:
    return hashlib.sha1((text or prompt_text()).encode("utf-8")).hexdigest()[:10]


def content_hash(ev: dict, pv: str, mv: str) -> str:
    p = ev["primary"]
    return hashlib.sha1(f"{p.get('title', '')}\n{p.get('summary', '')}\n{pv}\n{mv}".encode("utf-8")).hexdigest()


def stocks_block(universe: list[dict]) -> str:
    return "\n".join(f"{u['code']} {u['name']}｜{u['sub_industry']}" for u in universe)


def make_prompt(template: str, universe: list[dict], batch: list[dict]) -> str:
    evs = [{"event_id": f"E{i}", "title": e["primary"].get("title"), "summary": e["primary"].get("summary"),
            "source": e["primary"].get("source"), "published_at": e["primary"].get("published_at"),
            "n_articles": len(e["members"]), "codes_hint": e["codes_hint"]}
           for i, e in enumerate(batch, 1)]
    return template.replace("{stocks}", stocks_block(universe)).replace(
        "{events}", json.dumps(evs, ensure_ascii=False, indent=1))


def _extract_json(text: str) -> dict:
    text = (text or "").strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1)
    start = text.find("{")
    if start > 0:
        text = text[start:]
    return json.loads(text)


def _clip(x, lo=0.0, hi=100.0) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if math.isnan(v):
        return None
    return max(lo, min(hi, v))


def clean_impacts(raw: list, codes103: set[str]) -> list[dict]:
    out, seen = [], set()
    for x in raw or []:
        if not isinstance(x, dict):
            continue
        code = str(x.get("code", "")).strip()
        if code not in codes103 or code in seen:
            continue
        try:
            dval = int(float(x.get("D")))
        except (TypeError, ValueError):
            continue
        if dval not in (-1, 1):
            continue
        seen.add(code)
        ft = x.get("fact_type") if x.get("fact_type") in FACT_TYPES else None
        out.append({"code": code, "D": dval, "I": _clip(x.get("I")), "N": _clip(x.get("N")), "T": _clip(x.get("T")),
                    "fact_type": ft, "summary": str(x.get("summary") or "")[:60] or None})
    return out


def parse_response(text: str, batch: list[dict], codes103: set[str]) -> dict[str, dict]:
    """LLM 回覆 → {event_id（ev:…）: {"old_news", "impacts"}}；沒有回到的事件不在結果中。"""
    js = _extract_json(text)
    out = {}
    for e in js.get("events", []):
        if not isinstance(e, dict):
            continue
        m = re.fullmatch(r"E(\d+)", str(e.get("event_id", "")))
        if not m or not (1 <= int(m.group(1)) <= len(batch)):
            continue
        ev = batch[int(m.group(1)) - 1]
        out[ev["event_id"]] = {"old_news": bool(e.get("old_news")), "impacts": clean_impacts(e.get("impacts"), codes103)}
    return out


def is_quota_error(e: Exception) -> bool:
    """Gemini 額度或頻率限制（429 RESOURCE_EXHAUSTED）。"""
    t = str(e)
    return "429" in t or "RESOURCE_EXHAUSTED" in t or "quota" in t.lower()


def is_fatal_error(e: Exception) -> bool:
    """再試也不會好的錯誤：預付額度用完（402）、金鑰無效或沒有權限（400 API_KEY_INVALID、401、403）、模型不存在（404）。"""
    t = str(e)
    return any(k in t for k in ("402", "PAYMENT_REQUIRED", "API_KEY_INVALID", "API key not valid", "401", "UNAUTHENTICATED",
                                "403", "PERMISSION_DENIED", "404", "NOT_FOUND"))


def is_transient_error(e: Exception) -> bool:
    """模型暫時忙碌或逾時（503 UNAVAILABLE、500、逾時）：等一下再試通常會好。"""
    t = str(e)
    return any(k in t for k in ("503", "UNAVAILABLE", "500", "INTERNAL", "timed out", "Timeout", "timeout", "DEADLINE"))


def needs_llm(ev: dict, codes103: set[str], keywords: tuple[str, ...]) -> bool:
    """額度有限時只送「有 103 檔代號」或「標題含產業關鍵字」的事件（config.NEWS_LLM_FILTER）。"""
    if set(ev["codes_hint"]) & codes103:
        return True
    if all(mm.get("source") == "mops" for mm in ev["members"]):
        return False                     # 103 檔以外公司的重大訊息
    if not config.NEWS_LLM_FILTER:
        return True
    text = f"{ev['primary'].get('title') or ''} {ev['primary'].get('summary') or ''}"
    return any(k in text for k in keywords)


def cache_path(h: str) -> Path:
    return scores_dir() / "cache" / f"{h}.json"


# ----------------------------------------------------------------------
# 量化與彙總（純函式）
# ----------------------------------------------------------------------

def heat(n_articles_48h: int, n_sources: int, days_with_news: int, h2: float | None, weights: dict) -> dict:
    h1 = float(min(100.0, n_articles_48h * config.NEWS_H1_PER_ARTICLE))
    h3 = float(min(100.0, n_sources * config.NEWS_H3_PER_SOURCE))
    h4 = float(min(100.0, days_with_news / config.NEWS_H4_DAYS * 100))
    parts = {"h1": h1, "h3": h3, "h4": h4}
    w = dict(weights)
    if h2 is None:                       # H2 關閉：權重依比例分給其他 H（暫定，待 A／策略組確認）
        w.pop("h2", None)
    else:
        parts["h2"] = h2
    total_w = sum(w[k] for k in parts if k in w)
    H = sum(w[k] * parts[k] for k in parts if k in w) / total_w if total_w else 0.0
    return {"H1": round(h1, 2), "H2": None if h2 is None else round(h2, 2), "H3": round(h3, 2), "H4": round(h4, 2),
            "H": round(H, 2)}


def item_score(D: int, I, N, T, H, weights: dict) -> float:
    """D × (0.3 I ＋ 0.2 N ＋ 0.15 T ＋ 0.35 H)；None 的項目以 0 計。"""
    v = (weights["impact"] * (I or 0) + weights["novelty"] * (N or 0) + weights["trust"] * (T or 0)
         + weights["heat"] * (H or 0))
    return round(max(-100.0, min(100.0, D * v)), 2)


def decay_weight(published: datetime, cutoff: datetime) -> float:
    """距 cutoff 每滿 1 天權重減半（0–24 小時 = 1、24–48 = 0.5…）。"""
    age = max(0.0, (cutoff - published).total_seconds()) / 86400
    return 0.5 ** math.floor(age)


def aggregate(items: list[dict], cutoff: datetime) -> tuple[float, list[str]]:
    """同一檔的各則 → (news_score, top_item_ids)。"""
    if not items:
        return 0.0, []
    ws = [(decay_weight(parse_ts(it["published_at"]), cutoff), it) for it in items]
    tot = sum(w for w, _ in ws)
    score = sum(w * it["item_score"] for w, it in ws) / tot if tot else 0.0
    top = sorted(ws, key=lambda x: (-abs(x[0] * x[1]["item_score"]), x[1]["item_id"]))[:3]
    return round(score, 2), [it["item_id"] for _, it in top]


def load_days_with_news(d: date, code_today: set[str]) -> dict[str, int]:
    """H4：近 NEWS_H4_DAYS 天（含 d）中，每檔有新聞的天數（d 用本次結果，之前用 data/news_stats/）。"""
    out: dict[str, int] = {c: 1 for c in code_today}
    for i in range(1, config.NEWS_H4_DAYS):
        p = _p(config.NEWS_STATS_DIR) / f"{d - timedelta(days=i)}.json"
        if not p.exists():
            continue
        try:
            stats = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        for c, v in (stats.get("events_by_code") or {}).items():
            if v:
                out[c] = out.get(c, 0) + 1
    return out


def score_key_date(d: date) -> date:
    """輸出檔名的日期（A-N40）：最近一個 ≤ d 的交易日 = 晚上版的 T-1，與特徵檔同一天。
    交易日執行時就是 d；休市日（例：10/26 補假、颱風）執行時是前一個交易日，A 讀 {T-1}.csv 才拿得到最新的新聞。"""
    return d if is_trade_date(d) else prev_trade_date(d)


def archive_old(out_dir: Path, key: date, d: date) -> str | None:
    """休市日執行、要寫到前一個交易日的檔名時，先把該交易日當晚的舊結果移到 history/（保留重播與審查用）。"""
    old = [out_dir / f"{key}{suf}" for suf in (".csv", "_items.jsonl", ".meta.json")]
    if key == d or not any(x.exists() for x in old):
        return None
    hist = out_dir / "history"
    hist.mkdir(parents=True, exist_ok=True)
    tag = "old"
    try:
        tag = json.loads(old[2].read_text(encoding="utf-8"))["cutoff"][:16].replace("-", "").replace(":", "").replace("T", "_")
    except Exception:
        pass
    for x in old:
        if x.exists():
            x.replace(hist / x.name.replace(str(key), f"{key}_cutoff{tag}", 1))
    return f"history/{key}_cutoff{tag}.*"


# ----------------------------------------------------------------------
# 流程（⑥）
# ----------------------------------------------------------------------

def _deadline(now: datetime, d: date) -> datetime:
    """晚上排程：d 當天 NEWS_SCORE_DEADLINE（22:14）前要寫完；其他時間只限總秒數。"""
    budget = now + timedelta(seconds=config.NEWS_SCORE_MAX_SEC)
    h, m = (int(x) for x in config.NEWS_SCORE_DEADLINE.split(":"))
    hard = datetime(d.year, d.month, d.day, h, m, tzinfo=TZ)
    return min(budget, hard) if now < hard else budget


def build(d: date | None = None, llm=None, now: datetime | None = None, params: dict | None = None,
          max_sec: float | None = None) -> dict:
    """計算 d 日新聞分數並存檔（P-A18、⑥）。llm：測試時傳入假的函式（prompt → 文字）。"""
    started = now or now_taipei()
    d = d or started.date()                 # 收集日：決定讀哪些新聞與 cutoff
    key = score_key_date(d)                 # 輸出檔名日期（A-N40）：休市日執行時 = 前一個交易日
    h, m = (int(x) for x in config.NEWS_SCORE_CUTOFF.split(":"))
    cutoff = min(started, datetime(d.year, d.month, d.day, h, m, tzinfo=TZ))
    prm = params or load_news_params()
    universe = load_universe103()
    codes103 = {u["code"] for u in universe}
    template = prompt_text()
    pv = prompt_version(template)
    tok = {"in": 0, "out": 0, "real": False}
    if llm is None:
        import llm as llm_mod          # A 的 llm.py（唯讀）
        mv = getattr(llm_mod, "MODEL", "unknown")
        if hasattr(llm_mod, "ask"):    # A-N36：回傳實際 token 數、有逾時
            def ask(prompt):
                r = llm_mod.ask(prompt, temperature=0.0, seed=0, json_mode=True,
                                timeout_sec=config.NEWS_LLM_TIMEOUT_SEC)
                if r.input_tokens is not None:
                    tok["real"] = True
                    tok["in"] += r.input_tokens or 0
                    tok["out"] += r.output_tokens or 0
                return r.text
        else:
            ask = llm_mod.ask_llm
    else:
        ask, mv = llm, getattr(llm, "model_version", "test-llm")
    out_dir = scores_dir()
    (out_dir / "cache").mkdir(parents=True, exist_ok=True)
    notes: list[str] = []

    items = load_items(d, cutoff, prm["decay_days"])
    events = group_events(items)
    results: dict[str, dict] = {}
    todo = []
    skipped = 0
    keywords = tuple(config.NEWS_LLM_KEYWORDS) + tuple(u["name"] for u in universe)
    for ev in events:
        ev["hash"] = content_hash(ev, pv, mv)
        cp = cache_path(ev["hash"])
        if cp.exists():
            results[ev["event_id"]] = json.loads(cp.read_text(encoding="utf-8"))
        elif not needs_llm(ev, codes103, keywords):
            results[ev["event_id"]] = {"old_news": False, "impacts": []}   # 不送 LLM（103 檔以外的公告、與 AI 供應鏈無關）
            skipped += 1
        else:
            todo.append(ev)
    cache_hits = len(events) - len(todo) - skipped
    deadline = _deadline(started if now else now_taipei(), d)
    if max_sec is not None:                         # scripts/daily.py 依收集剩餘時間給的上限
        deadline = min(deadline, (started if now else now_taipei()) + timedelta(seconds=max(0, max_sec)))
    n_calls, in_chars, out_chars, failed_events = 0, 0, 0, []
    batch_size = config.NEWS_LLM_BATCH
    quota_stop, quota_waited, last_call = False, False, 0.0
    transient_left = config.NEWS_LLM_BUSY_RETRIES          # 整次執行最多因 503 額外等幾次
    sleep = time.sleep if now is None else (lambda s: None)       # 測試（傳入 now）時不等待
    for i in range(0, len(todo), batch_size):
        batch = todo[i:i + batch_size]
        if quota_stop or (now_taipei() if now is None else started) > deadline:
            failed_events += batch
            continue
        prompt = make_prompt(template, universe, batch)
        got = None
        attempt = 0
        while attempt <= config.NEWS_LLM_RETRIES:
            wait = config.NEWS_LLM_MIN_INTERVAL_SEC - (time.time() - last_call)
            if wait > 0 and last_call:
                sleep(wait)                                   # 免費額度有每分鐘次數限制
            try:
                n_calls += 1
                in_chars += len(prompt)
                last_call = time.time()
                text = ask(prompt)
                out_chars += len(text or "")
                got = parse_response(text, batch, codes103)
                break
            except Exception as e:
                if is_quota_error(e):
                    if not quota_waited:                      # 第一次遇到額度限制：等 1 分鐘再試同一批
                        quota_waited = True
                        notes.append(f"LLM 額度或頻率限制（429），等 {config.NEWS_LLM_QUOTA_WAIT_SEC} 秒後再試")
                        sleep(config.NEWS_LLM_QUOTA_WAIT_SEC)
                        continue
                    quota_stop = True                         # 再遇到就停止，剩下的事件留給下次（快取會保留已評分的）
                    notes.append("LLM 額度用完（429 RESOURCE_EXHAUSTED），本次停止評分；已評分的存在快取，下次只評剩下的")
                    break
                if is_fatal_error(e):                         # 402 預付額度用完、金鑰無效、模型不存在：重試沒用，直接停止
                    quota_stop = True
                    notes.append(f"LLM 無法使用（額度用完、金鑰或模型錯誤），本次停止評分：{str(e)[:160]}")
                    break
                attempt += 1
                notes.append(f"LLM 第 {attempt} 次失敗（{len(batch)} 個事件）：{str(e)[:120]}")
                if is_transient_error(e) and transient_left > 0:  # 503 模型忙碌：等久一點再試，不算重試次數
                    transient_left -= 1
                    attempt -= 1
                    sleep(config.NEWS_LLM_BUSY_WAIT_SEC)
        for ev in batch:
            if got is not None and ev["event_id"] in got:
                results[ev["event_id"]] = got[ev["event_id"]]
                cache_path(ev["hash"]).write_text(json.dumps(got[ev["event_id"]], ensure_ascii=False), encoding="utf-8")
            else:
                failed_events.append(ev)

    finished = now_taipei() if now is None else started
    meta = {"status": "ok", "collect_date": d.isoformat(), "cutoff": iso(cutoff), "started_at": iso(started), "finished_at": iso(finished),
            "model_version": mv, "prompt_version": pv,
            "input_tokens": tok["in"] if tok["real"] else in_chars // config.NEWS_CHARS_PER_TOKEN,
            "output_tokens": tok["out"] if tok["real"] else out_chars // config.NEWS_CHARS_PER_TOKEN,
            "tokens_estimated": not tok["real"], "seconds": None, "n_llm_calls": n_calls, "cache_hits": cache_hits, "h2_enabled": prm["h2"],
            "n_articles": len(items), "n_events": len(events), "n_skipped_events": skipped, "n_failed_events": len(failed_events),
            "news_mode": prm.get("mode")}
    meta_path = out_dir / f"{key}.meta.json"
    if events and failed_events and len(failed_events) == len(events) - skipped:
        meta["status"] = "failed"
        meta["seconds"] = round((finished - started).total_seconds(), 1)
        old_csv, old_meta = out_dir / f"{key}.csv", None
        if meta_path.exists():
            try:
                old_meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                old_meta = None
        if old_csv.exists() and old_meta and old_meta.get("status") in ("ok", "partial"):
            # 同一天先前已有成功或部分成功的分數（例：換模型測試、額度用完）→ 保留舊結果，失敗紀錄另存
            fail_path = out_dir / f"{key}.failed.meta.json"
            fail_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            notes.append(f"{len(events)} 個事件全部評分失敗 → 保留同一天先前的分數（{old_meta.get('status')}），"
                         f"失敗紀錄在 {fail_path.name}")
            return {"ok": False, "missing": [], "files": [str(old_csv), str(fail_path)], "notes": notes, "n_total": 0}
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        if old_csv.exists():
            old_csv.unlink()      # 舊檔不是完成的結果 → 刪掉，避免 A 讀到
        notes.append(f"{len(events)} 個事件全部評分失敗 → 只寫 meta（status = failed），A 端新聞權重 0")
        return {"ok": False, "missing": sorted(codes103), "files": [str(meta_path)], "notes": notes, "n_total": 0}
    if failed_events:
        meta["status"] = "partial"
        notes.append(f"{len(failed_events)}／{len(events)} 個事件沒有評分（LLM 失敗或超過時限）")

    # 量化：事件 × 代號
    by_code_events: dict[str, list[dict]] = {}
    for ev in events:
        r = results.get(ev["event_id"])
        if not r or r.get("old_news"):
            continue
        for imp in r["impacts"]:
            by_code_events.setdefault(imp["code"], []).append(ev)
    days_with = load_days_with_news(d, set(by_code_events))
    rows_items: list[dict] = []
    h2_val = None if not prm["h2"] else 0.0     # H2 計算待 30 天基準（開賽版關閉）
    for ev in events:
        r = results.get(ev["event_id"])
        if not r or r.get("old_news"):
            continue
        p = ev["primary"]
        n48 = sum(1 for mm in ev["members"] if (cutoff - mm["_pub"]).total_seconds() <= 48 * 3600)
        for imp in r["impacts"]:
            hh = heat(n48, len(ev["sources"]), days_with.get(imp["code"], 0), h2_val, prm["heat_weights"])
            score = item_score(imp["D"], imp["I"], imp["N"], imp["T"], hh["H"], prm["item_weights"])
            rows_items.append({
                "item_id": f"{ev['event_id']}:{imp['code']}", "code": imp["code"], "primary_news_id": p["news_id"],
                "news_ids": [mm["news_id"] for mm in ev["members"]], "title": p.get("title"), "url": p.get("url"),
                "archive_url": p.get("archive_url"), "source": p.get("source"), "published_at": p.get("published_at"),
                "fetched_at": p.get("fetched_at"), "fact_type": imp["fact_type"], "D": imp["D"], "I": imp["I"],
                "N": imp["N"], "T": imp["T"], **hh, "item_score": score, "summary": imp["summary"],
                "content_hash": ev["hash"]})
    failed_codes = {c for ev in failed_events for c in ev["codes_hint"] if c in codes103}
    csv_rows = []
    for u in universe:
        its = [it for it in rows_items if it["code"] == u["code"]]
        score, top = aggregate(its, cutoff)
        status = "ok" if its else ("llm_failed" if u["code"] in failed_codes else "no_news")
        n_articles = sum(len(it["news_ids"]) for it in its)
        csv_rows.append({"code": u["code"], "news_score": score, "n_items": n_articles, "n_events": len(its),
                         "top_item_ids": ";".join(top), "status": status})

    moved = archive_old(out_dir, key, d)
    if key != d:
        notes.append(f"{d} 不是交易日：分數寫到 {key}（晚上版的 T-1）" + (f"；{key} 當晚的舊結果移到 {moved}" if moved else ""))
    items_path = out_dir / f"{key}_items.jsonl"
    with open(items_path, "w", encoding="utf-8", newline="\n") as f:
        for it in sorted(rows_items, key=lambda x: (x["code"], x["published_at"] or "", x["item_id"])):
            f.write(json.dumps({k: it.get(k) for k in ITEM_FIELDS}, ensure_ascii=False) + "\n")
    stats_dir = _p(config.NEWS_STATS_DIR)
    stats_dir.mkdir(parents=True, exist_ok=True)
    (stats_dir / f"{d}.json").write_text(json.dumps({
        "date": d.isoformat(), "cutoff": iso(cutoff), "n_articles": len(items), "n_events": len(events),
        "events_by_code": {c: len(v) for c, v in sorted(by_code_events.items())},
        "articles_by_source": {s: sum(1 for it in items if it.get("source") == s) for s in sorted({it.get("source") for it in items})},
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    meta["finished_at"] = iso(now_taipei() if now is None else started)
    meta["seconds"] = round((parse_ts(meta["finished_at"]) - started).total_seconds(), 1)
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    csv_path = out_dir / f"{key}.csv"
    tmp = csv_path.with_suffix(".csv.tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:          # 寫完才改名：A 不會讀到寫一半的檔
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        w.writeheader()
        w.writerows(csv_rows)
    tmp.replace(csv_path)
    n_news = sum(1 for r in csv_rows if r["status"] == "ok")
    notes.append(f"{len(items)} 篇報導 → {len(events)} 個事件（快取 {cache_hits}、LLM 呼叫 {n_calls} 次）→ "
                 f"{len(rows_items)} 則（事件 × 代號）；{n_news}／{len(universe)} 檔有新聞")
    missing = sorted(r["code"] for r in csv_rows if r["status"] == "llm_failed")
    return {"ok": meta["status"] == "ok", "missing": missing, "files": [str(csv_path), str(items_path), str(meta_path)],
            "notes": notes, "n_total": len(universe)}


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="新聞量化（B13）")
    ap.add_argument("--date", help="收集日 YYYY-MM-DD；預設今天（台北時間）")
    ap.add_argument("--max-sec", type=float, help="最多花幾秒送 LLM（時間到就停止，已評的寫出、狀態 partial）")
    args = ap.parse_args(argv)
    d = date.fromisoformat(args.date) if args.date else None
    t0 = time.time()
    try:
        res = build(d, max_sec=args.max_sec)
    except Exception as e:
        print(f"失敗：{e}")
        return 1
    print(f"完成（{time.time() - t0:.0f} 秒）：{res['files'][0]}")
    for n in res["notes"]:
        print("  -", n)
    return 0 if res["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
