"""B9：籌碼資料（介面 ② 籌碼；P-A8）。

每日原始資料存 data/chips/daily/YYYY-MM-DD.csv（code, market, foreign_net, trust_net, dealer_net, foreign_hold_pct），
再彙總成 data/chips/YYYY-MM-DD.csv 與 .sources.json：

    code, date,
    foreign_net_5d, foreign_net_20d      外資（不含外資自營商）買賣超股數，近 5／20 個交易日加總
    trust_net_5d, trust_net_20d          投信
    dealer_net_5d, dealer_net_20d        自營商（自行買賣＋避險）
    volume_5d, volume_20d                同期成交股數加總（官方價量 trade_volume；官方沒有的日子用 yfinance 成交量，下載有時間上限）
    foreign_hold_pct                     外資及陸資持股比率（小數；上市才有，上櫃留空）
    foreign_hold_pct_20d_ago             20 個交易日前的外資持股比率
    days_5d, days_20d                    實際有籌碼資料的天數（上櫃只能從開始收集那天累積）

來源：
    上市 三大法人 TWSE T86（可指定日期 → 可回補 20 日）
    上市 外資持股 TWSE MI_QFIIS（可指定日期；公布較晚，抓不到時沿用最近一天）
    上櫃 三大法人 TPEx OpenAPI tpex_3insti_daily_trading（只有最新一天 → 每天收集）
         ＋ TPEx 網站「三大法人買賣明細」依日期查詢（P-A16，回補缺的上櫃日；網址在 config.TPEX_3INSTI_HIST_URLS）

用法：python chips.py [--date YYYY-MM-DD]          計算並自動回補缺的上市日資料
      python chips.py --probe                       印出 TPEx API 的欄位名稱（欄位對不上時給 Claude 看）
      python chips.py --probe-hist YYYY-MM-DD       測試上櫃依日期查詢（P-A16）的每個網址
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import config
import data_official as do
from trade_calendar import TZ, now_taipei, trade_dates_between

ROOT = Path(__file__).resolve().parent
DAILY_COLUMNS = ["code", "market", "foreign_net", "trust_net", "dealer_net", "foreign_hold_pct"]
COLUMNS = ["code", "date", "foreign_net_5d", "foreign_net_20d", "trust_net_5d", "trust_net_20d",
           "dealer_net_5d", "dealer_net_20d", "volume_5d", "volume_20d",
           "foreign_hold_pct", "foreign_hold_pct_20d_ago", "days_5d", "days_20d"]


def _p(rel) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else ROOT / p


def _num(v) -> float | None:
    return do.to_number(v)


# ----------------------------------------------------------------------
# 解析（純函式）
# ----------------------------------------------------------------------

def parse_t86(js: dict) -> dict[str, dict]:
    """TWSE T86 → {代號: {foreign_net, trust_net, dealer_net}}（單位：股）。依欄位名稱找欄，不依位置。"""
    if js.get("stat") not in (None, "OK") or not js.get("data"):
        raise do.StaleDataError(f"TWSE T86 沒有資料（stat = {js.get('stat')!r}）")
    f = js["fields"]

    def col(*must, exclude=()):
        for i, name in enumerate(f):
            if all(m in name for m in must) and not any(x in name for x in exclude):
                return i
        raise ValueError(f"T86 找不到欄位 {must}（fields = {f}）")

    i_code = col("證券代號")
    i_f = col("外陸資買賣超股數")
    i_t = col("投信買賣超股數")
    i_d = col("自營商買賣超股數", exclude=("外資", "自行買賣", "避險"))
    out = {}
    for row in js["data"]:
        code = str(row[i_code]).strip()
        out[code] = {"foreign_net": _num(row[i_f]), "trust_net": _num(row[i_t]), "dealer_net": _num(row[i_d])}
    return out


def parse_qfiis(js: dict) -> dict[str, float]:
    """TWSE MI_QFIIS → {代號: 外資及陸資持股比率（小數）}。"""
    if js.get("stat") not in (None, "OK") or not js.get("data"):
        raise do.StaleDataError(f"TWSE MI_QFIIS 沒有資料（stat = {js.get('stat')!r}）")
    f = js["fields"]
    i_code = next(i for i, n in enumerate(f) if "證券代號" in n)
    i_pct = next(i for i, n in enumerate(f) if "持股比率" in n and "上限" not in n and "尚可" not in n)
    out = {}
    for row in js["data"]:
        x = _num(row[i_pct])
        if x is not None:
            out[str(row[i_code]).strip()] = round(x / 100, 6)
    return out


def _find_key(keys: list[str], must: tuple, exclude: tuple = ()) -> str | None:
    for k in keys:
        lk = k.lower()
        if all(m in lk for m in must) and not any(x in lk for x in exclude):
            return k
    return None


def parse_tpex_3insti(records: list[dict]) -> tuple[date | None, dict[str, dict]]:
    """TPEx OpenAPI 三大法人 → （資料日期, {代號: {...}}）。欄位名稱用關鍵字比對（英文或中文）。"""
    if not records:
        return None, {}
    keys = list(records[0].keys())
    k_code = _find_key(keys, ("code",)) or _find_key(keys, ("代號",))
    k_date = _find_key(keys, ("date",)) or _find_key(keys, ("日期",))
    net = ("difference", "net", "買賣超")
    def pick(must, exclude=()):
        for n in net:
            k = _find_key(keys, must + (n,), exclude)
            if k:
                return k
        return None
    k_f = pick(("foreign",), ("foreigndealer", "total")) or pick(("外資",), ("外資自營",))
    k_t = pick(("trust",)) or pick(("投信",))
    k_d = (pick(("dealer", "total"), ("foreign",)) or pick(("dealers",), ("foreign", "proprietary", "hedg"))
           or pick(("自營商",), ("外資", "自行", "避險")))
    if not (k_code and k_f and k_t and k_d):
        raise ValueError(f"TPEx 三大法人欄位對不上，請執行 python chips.py --probe 回報（keys = {keys}）")
    d = do.roc_to_date(records[0][k_date]) if k_date and records[0].get(k_date) else None
    out = {}
    for r in records:
        out[str(r[k_code]).strip()] = {"foreign_net": _num(r[k_f]), "trust_net": _num(r[k_t]),
                                       "dealer_net": _num(r[k_d])}
    return d, out


# 上櫃三大法人買賣明細（網站版，依日期）的標準 24 欄：
# 代號、名稱、外資及陸資(不含外資自營商) 買/賣/超、外資自營商 買/賣/超、外資及陸資 買/賣/超、
# 投信 買/賣/超、自營商(自行買賣) 買/賣/超、自營商(避險) 買/賣/超、自營商 買/賣/超、三大法人買賣超合計
TPEX_HIST_POS = {"code": 0, "foreign_net": 4, "trust_net": 13, "dealer_net": 22}


def tpex_hist_urls(x: date) -> list[str]:
    slash, roc = x.strftime("%Y/%m/%d"), f"{x.year - 1911}/{x.month:02d}/{x.day:02d}"
    return [u.format(slash=slash, roc=roc, yyyymmdd=x.strftime("%Y%m%d")) for u in config.TPEX_3INSTI_HIST_URLS]


def parse_tpex_hist(js: dict, x: date) -> dict[str, dict]:
    """TPEx 網站版「三大法人買賣明細」（新版 tables[0] 或舊版 aaData）→ {代號: {...}}。

    回應中的日期不是 x（例如查不到時回最新一天）→ ValueError；當天沒有資料（休市）→ 空 dict。
    """
    if not isinstance(js, dict):
        raise ValueError(f"回應不是 JSON 物件：{str(js)[:200]}")
    fields, data = None, None
    tables = js.get("tables")
    if isinstance(tables, list) and tables:
        fields, data = tables[0].get("fields"), tables[0].get("data")
    if data is None:
        data = js.get("aaData")
    if data is None:
        raise ValueError(f"找不到資料表（keys = {list(js.keys())}），請執行 python chips.py --probe-hist 回報")
    raw_date = js.get("date") or js.get("reportDate") or (tables[0].get("date") if tables else None)
    if raw_date:
        got = _parse_any_date(str(raw_date))
        if got and got != x:
            raise ValueError(f"回應日期是 {got}，不是要查的 {x}")
    if not data:
        return {}
    pos = dict(TPEX_HIST_POS)
    if fields and len(fields) == len(data[0]):
        f = [str(k).replace(" ", "") for k in fields]
        def find(*must, exclude=()):
            hits = [i for i, k in enumerate(f) if all(m in k for m in must) and not any(e in k for e in exclude)]
            return hits[0] if len(hits) == 1 else None
        found = {"code": find("代號"),
                 "foreign_net": find("外資", "不含", "買賣超"),
                 "trust_net": find("投信", "買賣超"),
                 "dealer_net": find("自營商", "買賣超", exclude=("外資", "自行", "避險"))}
        if all(v is not None for v in found.values()):
            pos = found
    if len(data[0]) < 24 and pos == TPEX_HIST_POS:
        raise ValueError(f"上櫃依日期查詢的欄數 {len(data[0])} 不是 24，請執行 python chips.py --probe-hist 回報")
    out = {}
    for row in data:
        code = str(row[pos["code"]]).strip()
        if code:
            out[code] = {k: _num(row[pos[k]]) for k in ("foreign_net", "trust_net", "dealer_net")}
    return out


def _parse_any_date(s: str) -> date | None:
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) == 8:
        try:
            return date(int(digits[:4]), int(digits[4:6]), int(digits[6:]))
        except ValueError:
            return None
    if len(digits) == 7:
        return do.roc_to_date(digits)
    return None


def aggregate(d: date, universe: list[dict], days: list[date], daily: dict[date, dict[str, dict]],
              volume: dict[str, dict[date, float]] | None = None) -> list[dict]:
    """把每日籌碼彙總成 5／20 日。days：d（含）以前的 20 個交易日（舊到新）。"""
    volume = volume or {}
    last5, last20 = days[-5:], days[-20:]
    rows = []
    for u in universe:
        code = u["code"]
        r = {"code": code, "date": d.isoformat()}
        for key in ("foreign_net", "trust_net", "dealer_net"):
            for n, span in (("5d", last5), ("20d", last20)):
                vals = [daily[x][code][key] for x in span if x in daily and code in daily[x]
                        and daily[x][code].get(key) is not None]
                r[f"{key}_{n}"] = int(sum(vals)) if vals else None
        r["days_5d"] = sum(1 for x in last5 if x in daily and code in daily[x])
        r["days_20d"] = sum(1 for x in last20 if x in daily and code in daily[x])
        v = volume.get(code, {})
        for n, span in (("5d", last5), ("20d", last20)):
            vals = [v[x] for x in span if x in v]
            r[f"volume_{n}"] = int(sum(vals)) if len(vals) == len(span) else None
        hold = [(x, daily[x][code].get("foreign_hold_pct")) for x in last20
                if x in daily and code in daily[x] and daily[x][code].get("foreign_hold_pct") is not None]
        r["foreign_hold_pct"] = hold[-1][1] if hold else None
        r["foreign_hold_pct_20d_ago"] = hold[0][1] if len(hold) >= 2 and hold[0][0] == last20[0] else None
        rows.append(r)
    return rows


# ----------------------------------------------------------------------
# 抓取與存檔
# ----------------------------------------------------------------------

def load_universe() -> list[dict]:
    with open(_p(config.UNIVERSE_PATH), encoding="utf-8-sig", newline="") as f:
        return [{"code": r["code"].strip(), "market": r["market"].strip()} for r in csv.DictReader(f)]


def daily_path(x: date) -> Path:
    return _p(config.CHIPS_DIR) / "daily" / f"{x.isoformat()}.csv"


def load_daily(x: date) -> dict[str, dict]:
    p = daily_path(x)
    if not p.exists():
        return {}
    with open(p, encoding="utf-8-sig", newline="") as f:
        return {r["code"]: {k: (float(r[k]) if r[k] not in ("", None) else None)
                            for k in DAILY_COLUMNS[2:]} | {"market": r["market"]}
                for r in csv.DictReader(f)}


def save_daily(x: date, data: dict[str, dict], universe: list[dict]) -> None:
    p = daily_path(x)
    p.parent.mkdir(parents=True, exist_ok=True)
    old = load_daily(x)
    with open(p, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=DAILY_COLUMNS)
        w.writeheader()
        for u in universe:
            rec = data.get(u["code"]) or old.get(u["code"])
            if rec:
                w.writerow({"code": u["code"], "market": u["market"],
                            **{k: ("" if rec.get(k) is None else rec[k]) for k in DAILY_COLUMNS[2:]}})


def collect_twse_day(x: date, universe: list[dict]) -> tuple[dict[str, dict], list[str]]:
    """抓 x 日上市三大法人與外資持股。"""
    codes = {u["code"] for u in universe if u["market"] == "上市"}
    notes = []
    t86 = parse_t86(do._get_any(config.TWSE_T86_URL.format(yyyymmdd=x.strftime("%Y%m%d"))))
    time.sleep(config.TWSE_RWD_SLEEP)
    try:
        hold = parse_qfiis(do._get_any(config.TWSE_QFIIS_URL.format(yyyymmdd=x.strftime("%Y%m%d"))))
    except Exception as e:
        hold = {}
        notes.append(f"{x} 上市外資持股比率抓不到（{e}）")
    time.sleep(config.TWSE_RWD_SLEEP)
    out = {}
    for c in codes:
        if c in t86:
            out[c] = {**t86[c], "foreign_hold_pct": hold.get(c)}
    return out, notes


def collect_tpex_latest(universe: list[dict]) -> tuple[date | None, dict[str, dict]]:
    d, data = parse_tpex_3insti(do._get_json(config.TPEX_3INSTI_URL))
    codes = {u["code"] for u in universe if u["market"] == "上櫃"}
    return d, {c: {**v, "foreign_hold_pct": None} for c, v in data.items() if c in codes}


def collect_tpex_day(x: date, universe: list[dict]) -> tuple[str, dict[str, dict]]:
    """依日期抓 x 日上櫃三大法人（P-A16）；依序試 config.TPEX_3INSTI_HIST_URLS，回傳 (網址, 資料)。"""
    codes = {u["code"] for u in universe if u["market"] == "上櫃"}
    errs = []
    for url in tpex_hist_urls(x):
        try:
            data = parse_tpex_hist(do._get_any(url), x)
            return url, {c: {**v, "foreign_hold_pct": None} for c, v in data.items() if c in codes}
        except Exception as e:
            errs.append(f"{url}：{e}")
    raise RuntimeError("；".join(errs))


def load_official_volume(days: list[date]) -> dict[str, dict[date, float]]:
    """data/official/<日>.csv 的成交股數 → {代號: {日: 股數}}（只取檔案存在的日子）。"""
    out: dict[str, dict[date, float]] = {}
    for x in days:
        p = _p(config.OFFICIAL_DIR) / f"{x.isoformat()}.csv"
        if not p.exists():
            continue
        with open(p, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                v = _num(r.get("trade_volume"))
                if v is not None and _num(r.get("close")) is not None:
                    out.setdefault(r["code"].strip(), {})[x] = v
    return out


def get_volume(universe: list[dict], days: list[date], notes: list[str]) -> dict[str, dict[date, float]]:
    """成交量：官方優先；官方缺的日子才用 yfinance（有時間上限，逾時就只用官方）。"""
    vol = load_official_volume(days)
    have_days = {x for v in vol.values() for x in v}
    need = [x for x in days if x not in have_days]
    if need:
        print(f"  成交量：官方有 {len(days) - len(need)} 天，其餘 {len(need)} 天下載 yfinance …", flush=True)
        try:
            yv = do.run_with_timeout(download_volume, config.YF_TIMEOUT_SEC, universe, need, what="yfinance 成交量下載")
            for code, m in yv.items():
                for x, v in m.items():
                    if x in need:
                        vol.setdefault(code, {})[x] = v
        except Exception as e:
            notes.append(f"yfinance 成交量下載失敗，缺官方資料的日子 volume 留空：{e}")
    return vol


def download_volume(universe: list[dict], days: list[date]) -> dict[str, dict[date, float]]:
    import pandas as pd
    import yfinance as yf

    from features import SUFFIX
    tickers = {u["code"] + SUFFIX[u["market"]]: u["code"] for u in universe}
    raw = yf.download(list(tickers), start=(days[0] - timedelta(days=3)).isoformat(),
                      end=(days[-1] + timedelta(days=1)).isoformat(), auto_adjust=False,
                      progress=False, group_by="ticker")
    out = {}
    for t, code in tickers.items():
        if t in raw.columns.get_level_values(0):
            s = raw[t]["Volume"].dropna()
            out[code] = {pd.Timestamp(i).date(): float(v) for i, v in s.items()}
    return out


def build(d: date, fetch: bool = True, volume: dict | None = None) -> dict:
    """彙總 d 日籌碼並存檔（P-A2 ⑥ 同格式）。fetch=True 時自動回補缺的上市日資料、收集最新上櫃資料。"""
    universe = load_universe()
    days = trade_dates_between(d - timedelta(days=45), d)[-20:]
    notes, missing = [], []
    if fetch:
        try:
            tp_date, tp = collect_tpex_latest(universe)
            if tp_date == d:
                save_daily(d, tp, universe)
            else:
                notes.append(f"TPEx 三大法人 API 目前是 {tp_date} 的資料（不是 {d}），上櫃 {d} 先缺")
                if tp_date in days:
                    save_daily(tp_date, tp, universe)
        except Exception as e:
            notes.append(f"上櫃三大法人抓取失敗：{e}")
        print("  上櫃三大法人（最新一天）完成；檢查要回補的上櫃日 …", flush=True)
        otc = [u["code"] for u in universe if u["market"] == "上櫃"]
        hist_ok = config.TPEX_HIST_BACKFILL
        n_otc = 0
        for x in days:
            if not hist_ok or any(c in load_daily(x) for c in otc):
                continue
            try:
                _, data = collect_tpex_day(x, universe)
                if data:
                    save_daily(x, data, universe)
                    n_otc += 1
                time.sleep(config.TWSE_RWD_SLEEP)
            except Exception as e:
                hist_ok = False          # 第一次就失敗多半是網址或格式問題，不再逐日重試
                notes.append(f"上櫃三大法人依日期回補失敗（{x}），之後的日期不再嘗試：{e}")
        if n_otc:
            notes.append(f"上櫃三大法人依日期回補 {n_otc} 天")
        print("  檢查要回補的上市日（T86、外資持股）…", flush=True)
        for x in days:
            have = load_daily(x)
            if any(u["code"] in have for u in universe if u["market"] == "上市"):
                continue
            print(f"    抓 {x} 上市三大法人 …", flush=True)
            try:
                data, n = collect_twse_day(x, universe)
                save_daily(x, data, universe)
                notes += n
            except Exception as e:
                notes.append(f"{x} 上市三大法人抓取失敗：{e}")
        if volume is None:
            volume = get_volume(universe, days, notes)
    daily = {x: load_daily(x) for x in days}
    daily = {x: v for x, v in daily.items() if v}
    if d not in daily:
        raise do.StaleDataError(f"{d} 沒有任何籌碼資料（上市 T86 與上櫃都抓不到）")
    rows = aggregate(d, universe, days, daily, volume)
    missing = [r["code"] for r in rows if r["days_5d"] < 5]

    out = _p(config.CHIPS_DIR)
    out.mkdir(parents=True, exist_ok=True)
    csv_path, src_path = out / f"{d.isoformat()}.csv", out / f"{d.isoformat()}.sources.json"
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r[k]) for k in COLUMNS})
    fetched = now_taipei().astimezone(TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")
    as_of = f"{d.isoformat()}T{config.OFFICIAL_CONTENT_TIME}:00+08:00"
    with open(src_path, "w", encoding="utf-8") as f:
        json.dump([
            {"authority": "twse", "name": "TWSE 三大法人買賣超日報（T86）與外資持股（MI_QFIIS）",
             "url": config.TWSE_T86_URL.format(yyyymmdd=d.strftime("%Y%m%d")), "content_as_of": as_of, "fetched_at": fetched},
            {"authority": "tpex", "name": "TPEx 上櫃三大法人買賣明細",
             "url": config.TPEX_3INSTI_URL, "content_as_of": as_of, "fetched_at": fetched},
        ], f, ensure_ascii=False, indent=2)
    n_tw = sum(1 for r in rows if r["days_20d"] >= 20)
    notes.append(f"20 日資料齊全 {n_tw} 檔；days_20d 欄位標示每檔實際天數（上櫃依日期回補失敗時只能從開始收集那天累積）")
    return {"ok": not missing, "missing": missing, "files": [str(csv_path), str(src_path)], "notes": notes}


def main(argv: list[str] | None = None) -> int:
    from collect_daily import default_date

    ap = argparse.ArgumentParser(description="籌碼資料（B9）")
    ap.add_argument("--date", help="計算日 YYYY-MM-DD；預設為最近一個已收盤交易日")
    ap.add_argument("--probe", action="store_true", help="印出 TPEx 三大法人 API 的欄位名稱與第一筆資料")
    ap.add_argument("--probe-hist", metavar="YYYY-MM-DD", help="測試上櫃三大法人依日期查詢（P-A16）的每個網址")
    args = ap.parse_args(argv)
    if args.probe_hist:
        x = date.fromisoformat(args.probe_hist)
        for url in tpex_hist_urls(x):
            print(f"\n{url}")
            try:
                js = do._get_any(url)
                keys = list(js.keys()) if isinstance(js, dict) else type(js).__name__
                print(f"  回應 keys：{keys}")
                if isinstance(js, dict) and js.get("tables"):
                    t = js["tables"][0]
                    print(f"  fields：{t.get('fields')}")
                    print(f"  第一列：{(t.get('data') or [None])[0]}")
                elif isinstance(js, dict) and js.get("aaData") is not None:
                    print(f"  第一列：{(js.get('aaData') or [None])[0]}")
                data = parse_tpex_hist(js, x)
                print(f"  解析成功：{len(data)} 檔；例：{next(iter(data.items()), None)}")
            except Exception as e:
                print(f"  失敗：{e}")
        return 0
    if args.probe:
        recs = do._get_json(config.TPEX_3INSTI_URL)
        print(f"共 {len(recs)} 筆；欄位：{list(recs[0].keys())}")
        print(json.dumps(recs[0], ensure_ascii=False))
        return 0
    d = date.fromisoformat(args.date) if args.date else default_date()
    print(f"計算 {d} 的籌碼資料（第一次會回補 20 個交易日，約 2 分鐘）…")
    try:
        res = build(d)
    except Exception as e:
        print(f"失敗：{e}")
        return 1
    print(f"完成：{150 - len(res['missing'])}/150 檔有 5 日籌碼；檔案 → {res['files'][0]}")
    for n in res["notes"]:
        print("  -", n)
    return 0 if res["ok"] else 2


if __name__ == "__main__":
    import data_official
    sys.exit(data_official.force_exit(main()))   # 下載逾時時背景執行緒可能還卡著 → 強制結束
