"""B6：Active Share 檢查（介面 ④ check_numbers 第 8 項；P-A11 預檢函式）。

官方規則（競賽辦法 10/05 版）：本隊前 15 大持股與「每一檔」主動型 ETF 的前 15 大比較，
Active Share = ½ × Σ |W_本隊 − W_ETF|（對兩邊前 15 大的聯集加總），不得低於 15%；
連續 2 個交易日低於即可取消資格。主動型 ETF 以官方列表（2026/9/11）為準：etf_list.csv。

權重口徑（待官方確認，config.ACTIVE_SHARE_RENORMALIZE）：
    False（預設）：直接用占淨值的權重（較嚴格：兩邊前 15 大合計都不到 100%）
    True：兩邊前 15 大各自正規化成合計 100%

ETF 持股來源：MoneyDJ ETF 持股頁（每月更新，名稱比對代號；B 每週更新一次）
    python active_share.py --update          抓 30 檔主動型 ETF 的前 15 大，存 data/etf_holdings/
    python active_share.py --probe 00981A    印出單一 ETF 抓到的內容（解析失敗時給 Claude 看）
另外可手動放 data/etf_holdings/manual.csv（etf,code,name,weight），會覆蓋同一檔 ETF 的抓取結果。

對外函式：
    active_share(weights, holdings=None) -> (最小值, 對照 ETF 代號)       P-A11 預檢
    active_share_all(weights, holdings=None) -> {ETF: 值}
    check(weights) -> list[str]                                           給 check_numbers 用的錯誤訊息
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from datetime import date
from pathlib import Path

import config

ROOT = Path(__file__).resolve().parent
HOLDING_COLUMNS = ["etf", "rank", "code", "name", "weight", "data_date"]


def _p(rel) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else ROOT / p


# ----------------------------------------------------------------------
# 計算（純函式）
# ----------------------------------------------------------------------

def top_n(weights: dict[str, float], n: int | None = None, renormalize: bool | None = None) -> dict[str, float]:
    n = n or config.ACTIVE_SHARE_TOP_N
    renormalize = config.ACTIVE_SHARE_RENORMALIZE if renormalize is None else renormalize
    top = dict(sorted(((k, float(v)) for k, v in weights.items() if v and v > 0),
                      key=lambda kv: (-kv[1], kv[0]))[:n])
    if renormalize:
        s = sum(top.values())
        top = {k: v / s for k, v in top.items()} if s > 0 else top
    return top


def active_share_one(ours: dict[str, float], etf: dict[str, float], renormalize: bool | None = None) -> float:
    a, b = top_n(ours, renormalize=renormalize), top_n(etf, renormalize=renormalize)
    return 0.5 * sum(abs(a.get(k, 0.0) - b.get(k, 0.0)) for k in set(a) | set(b))


def active_share_all(weights: dict[str, float], holdings: dict[str, dict[str, float]] | None = None) -> dict[str, float]:
    holdings = load_holdings() if holdings is None else holdings
    return {etf: round(active_share_one(weights, h), 6) for etf, h in holdings.items() if h}


def active_share(weights: dict[str, float], holdings: dict[str, dict[str, float]] | None = None) -> tuple[float | None, str | None]:
    """P-A11：回傳（與各主動型 ETF 比較的最小 Active Share, 對照 ETF）；沒有持股資料時回傳 (None, None)。"""
    allv = active_share_all(weights, holdings)
    if not allv:
        return None, None
    etf = min(allv, key=lambda k: (allv[k], k))
    return allv[etf], etf


def check(weights: dict[str, float], holdings: dict[str, dict[str, float]] | None = None) -> list[str]:
    """check_numbers 第 8 項：低於門檻時回傳錯誤訊息；沒有 ETF 持股資料時不檢查。"""
    v, etf = active_share(weights, holdings)
    if v is None or v >= config.ACTIVE_SHARE_MIN:
        return []
    h = (load_holdings() if holdings is None else holdings).get(etf, {})
    overlap = sorted(set(top_n(weights)) & set(top_n(h)), key=lambda c: -weights.get(c, 0))[:5]
    return [f"委託後前 {config.ACTIVE_SHARE_TOP_N} 大持股與主動型 ETF {etf} 的 Active Share 為 {v * 100:.2f}%，"
            f"低於 {config.ACTIVE_SHARE_MIN * 100:.0f}%（連續 2 日低於可取消資格）；重疊最多的是 {', '.join(overlap)}，"
            "請降低這些股票的權重或換成其他股票"]


# ----------------------------------------------------------------------
# 持股資料
# ----------------------------------------------------------------------

def load_etf_list() -> list[dict]:
    with open(_p(config.ACTIVE_ETF_LIST_PATH), encoding="utf-8-sig", newline="") as f:
        return [{"code": r["code"].strip(), "name": r["name"].strip()} for r in csv.DictReader(f)]


def _has_rows(p: Path) -> bool:
    try:
        with open(p, encoding="utf-8-sig", newline="") as f:
            return next(csv.DictReader(f), None) is not None
    except OSError:
        return False


def _latest_file() -> Path | None:
    """最新一個有資料的持股檔（Q-1030-02：10/25 網路斷線寫出只有表頭的檔案，蓋過了舊資料）。"""
    files = sorted((p for p in _p(config.ETF_HOLDINGS_DIR).glob("20*.csv")), reverse=True)
    return next((p for p in files if _has_rows(p)), None)


def load_holdings(path: str | Path | None = None) -> dict[str, dict[str, float]]:
    """{ETF: {代號（對不到代號時為 'NAME:名稱'）: 權重}}；manual.csv 覆蓋同一檔 ETF。"""
    out: dict[str, dict[str, float]] = {}
    for p in ([Path(path)] if path else [_latest_file()]) + [_p(config.ETF_HOLDINGS_DIR) / "manual.csv"]:
        if p is None or not p.exists():
            continue
        part: dict[str, dict[str, float]] = {}
        with open(p, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                key = r["code"].strip() or f"NAME:{r['name'].strip()}"
                part.setdefault(r["etf"].strip(), {})[key] = float(r["weight"])
        out.update(part)
    return out


def _norm(name: str) -> str:
    return re.sub(r"[\s\*＊]|-KY|－KY|股份有限公司|公司", "", str(name)).upper()


def name_to_code() -> dict[str, str]:
    """標的池 150 檔的名稱 → 代號（去掉 *、-KY 等後綴比對）。"""
    with open(_p(config.UNIVERSE_PATH), encoding="utf-8-sig", newline="") as f:
        return {_norm(r["name"]): r["code"].strip() for r in csv.DictReader(f)}


def parse_moneydj(html: str) -> tuple[str | None, list[tuple[str, float]]]:
    """MoneyDJ 持股頁 → （資料日期, [(名稱或代號, 權重小數)]）。找表頭含「股票名稱」與「比例」的表格。"""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    m = re.search(r"資料日期[：:]\s*(\d{4}/\d{2}/\d{2})", soup.get_text(" "))
    data_date = m.group(1).replace("/", "-") if m else None
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        header_i, cols = None, []
        for i, tr in enumerate(rows):
            cells = [c.get_text(strip=True) for c in tr.find_all(["th", "td"])]
            if any("名稱" in c for c in cells) and any("比例" in c for c in cells):
                header_i, cols = i, cells
                break
        if header_i is None:
            continue
        i_name = next(i for i, c in enumerate(cols) if "名稱" in c)
        i_pct = next(i for i, c in enumerate(cols) if "比例" in c)
        out = []
        for tr in rows[header_i + 1:]:
            cells = [c.get_text(strip=True) for c in tr.find_all(["th", "td"])]
            if len(cells) <= max(i_name, i_pct):
                continue
            try:
                pct = float(cells[i_pct].replace("%", "").replace(",", ""))
            except ValueError:
                continue
            out.append((cells[i_name], pct / 100))
        if out:
            return data_date, out
    return data_date, []


def fetch_etf(etf: str) -> tuple[str | None, list[tuple[str, float]], str]:
    import requests

    url = config.MONEYDJ_HOLDINGS_URL.format(etf=etf)
    last = None
    for i in range(config.FETCH_RETRIES):
        try:
            r = requests.get(url, timeout=config.FETCH_TIMEOUT, headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            r.encoding = r.apparent_encoding or "utf-8"
            return (*parse_moneydj(r.text), url)
        except Exception as e:
            last = e
            time.sleep(config.FETCH_BACKOFF_SEC * (i + 1))
    raise RuntimeError(f"抓取失敗：{url}：{last}")


def update(today: date | None = None) -> dict:
    """抓 30 檔主動型 ETF 的前 15 大，存 data/etf_holdings/YYYY-MM-DD.csv 與 .sources.json。"""
    from trade_calendar import now_taipei

    today = today or now_taipei().date()
    names = name_to_code()
    rows, notes, missing, sources = [], [], [], []
    for e in load_etf_list():
        try:
            dd, items, url = fetch_etf(e["code"])
        except Exception as ex:
            missing.append(e["code"])
            notes.append(f"{e['code']}：{ex}")
            continue
        if not items:
            missing.append(e["code"])
            notes.append(f"{e['code']}：頁面沒有持股表（可執行 --probe {e['code']} 檢查）")
            continue
        items = sorted(items, key=lambda x: -x[1])[:config.ACTIVE_SHARE_TOP_N]
        for rank, (name, w) in enumerate(items, 1):
            code = name if re.fullmatch(r"\d{4}", name) else names.get(_norm(name), "")
            rows.append({"etf": e["code"], "rank": rank, "code": code, "name": name,
                         "weight": round(w, 6), "data_date": dd or ""})
        sources.append({"authority": "vendor", "name": f"MoneyDJ {e['code']} {e['name']} 持股",
                        "url": url, "content_as_of": f"{dd}T00:00:00+08:00" if dd else "",
                        "fetched_at": now_taipei().strftime("%Y-%m-%dT%H:%M:%S+08:00")})
        time.sleep(1)
    out = _p(config.ETF_HOLDINGS_DIR)
    if not rows:                                    # 全部抓不到（例：網路斷線）→ 不寫空檔，保留舊資料（Q-1030-02）
        old = _latest_file()
        notes.append(f"30 檔都沒有抓到，不寫新檔；Active Share 預檢繼續用 {old.name if old else '（沒有舊檔）'}")
        return {"ok": False, "missing": missing, "files": [str(old) if old else ""], "notes": notes, "n_etf": 0}
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{today.isoformat()}.csv"
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HOLDING_COLUMNS)
        w.writeheader()
        w.writerows(rows)
    with open(out / f"{today.isoformat()}.sources.json", "w", encoding="utf-8") as f:
        json.dump(sources, f, ensure_ascii=False, indent=2)
    return {"ok": not missing, "missing": missing, "files": [str(path)], "notes": notes,
            "n_etf": len({r['etf'] for r in rows})}


def portfolio_weights_from_state(state: dict, close: dict[str, float]) -> dict[str, float]:
    nav = float(state["nav"])
    return {c: n * close[c] / nav for c, n in state.get("holdings", {}).items() if c in close}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Active Share（B6）")
    ap.add_argument("--update", action="store_true", help="抓 30 檔主動型 ETF 的前 15 大持股")
    ap.add_argument("--probe", metavar="ETF", help="印出單一 ETF 的抓取結果")
    ap.add_argument("--state", help="計算某份帳務狀態 ③ 的 Active Share（例：state/portfolio_2026-10-16.json）")
    args = ap.parse_args(argv)
    if args.probe:
        dd, items, url = fetch_etf(args.probe)
        print(f"{url}\n資料日期 {dd}；{len(items)} 筆")
        for name, w in items[:20]:
            print(f"  {name}\t{w:.4f}")
        return 0 if items else 2
    if args.update:
        import netwait                          # 週日排程喚醒電腦時先等網路（10/25、11/01 都是連不上 MoneyDJ）
        ok, waited = netwait.wait(300, 15, log=print)
        if not ok:
            print("等網路 300 秒仍連不上，照常嘗試抓取")
        res = update()
        print(f"完成：{res['n_etf']}/30 檔 ETF；檔案 → {res['files'][0]}")
        for n in res["notes"]:
            print("  -", n)
        return 0 if res["ok"] else 2
    if args.state:
        state = json.loads(Path(args.state).read_text(encoding="utf-8"))
        w = portfolio_weights_from_state(state, state.get("close", {}))
        allv = active_share_all(w)
        for etf, v in sorted(allv.items(), key=lambda kv: kv[1])[:10]:
            print(f"  {etf}  {v * 100:6.2f}%")
        v, etf = active_share(w)
        print(f"最小 Active Share：{v} （{etf}）")
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
