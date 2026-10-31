"""週報資料（B，協作約定 v1.5 第 12.3 節）：每日績效、逐檔歸因、交易成本、換手與出場原因、持股結構。

讀一個資料夾（正式資料夾或雲端備份的複本），只讀不寫：
    state/DataPack_*_<T>.json   官方帳務（as_of = T 的前一交易日；持股、收盤價、淨值）
    data/official/<d>.csv       官方價量（vwap = 成交均價、close）
    output/D-Plan_TEAM_*_<T>.json  上傳的 D-Plan（決策與推論文字 → 出場原因）
    data/market/taiex_history.csv  加權指數（沒有的日期可用 --taiex 補）
    industry_map.csv            子產業

用法：
    python scripts/weekly_report.py --root <資料夾> --start 2026-10-27 --end 2026-10-30 [--taiex 2026-10-29=-1.42 ...] [--out 週報資料.md]

歸因（每個交易日 t，以官方帳務為準）：
    續抱：min(前日股數, 當日股數) × (收盤_t − 收盤_t-1)
    買進：買進股數 × (收盤_t − 成交均價_t) − 手續費 0.1425%
    賣出：賣出股數 × (成交均價_t − 收盤_t-1) − 手續費 0.1425% − 證交稅 0.3%
    買賣股數 = 當日結算後持股 − 前日持股（DataPack，假設全數依均價成交）。
    合計與淨值變化的差額列為「未解釋」（手續費取整、配息、除權息等）。
"""
from __future__ import annotations

import argparse
import csv
import glob
import json
import os
import re
from collections import defaultdict
from datetime import date

FEE, TAX = 0.001425, 0.003


def load_json(p):
    with open(p, encoding="utf-8-sig") as f:
        return json.load(f)


def datapacks(root):
    """trade_date → DataPack（官方檔名或程式檔名都可；同一天多個取 generated_at 最新）。"""
    out = {}
    for p in glob.glob(os.path.join(root, "state", "*.json")):
        if not re.match(r"(?i)^datapack_", os.path.basename(p)):
            continue
        try:
            d = load_json(p)
        except Exception:
            continue
        if d.get("doc_type") != "DataPack" or not d.get("account"):
            continue
        t = str(d["trade_date"])
        if t not in out or str(d.get("generated_at")) > str(out[t].get("generated_at")):
            out[t] = d
    return out


def official(root, d):
    p = os.path.join(root, "data", "official", f"{d}.csv")
    if not os.path.exists(p):
        return None
    out = {}
    with open(p, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            def num(k):
                try:
                    return float(r[k]) if r.get(k) not in (None, "") else None
                except ValueError:
                    return None
            out[r["code"].strip()] = {"close": num("close"), "vwap": num("vwap")}
    return out


def taiex(root, extra):
    out = {}
    p = os.path.join(root, "data", "market", "taiex_history.csv")
    if os.path.exists(p):
        rows = list(csv.DictReader(open(p, encoding="utf-8-sig")))
        for a, b in zip(rows, rows[1:]):
            out[b["date"]] = float(b["close"]) / float(a["close"]) - 1
    for kv in extra or []:
        k, v = kv.split("=")
        out[k] = float(v) / 100
    return out


def industry(root):
    p = os.path.join(root, "industry_map.csv")
    if not os.path.exists(p):
        return {}
    return {r["code"]: (r["name"], r["sub_industry"]) for r in csv.DictReader(open(p, encoding="utf-8-sig"))}


REASONS = [("籌碼", r"籌碼(分數)?.{0,30}(低於|跌破|<|＜)\s*-?\s*20|籌碼.{0,10}轉弱"), ("停損", r"停損"),
           ("MOPS 重大訊息", r"MOPS|重大(負面)?訊息|解任"), ("MA20", r"MA20"),
           ("每週換股（第 5 名以後）", r"第\s*5\s*名以後|換股"), ("子產業降碼／移出主力", r"降碼|降為\s*0|跌出前|不再是主力|移出"),
           ("超過個股上限減碼", r"超過.{0,6}上限|10%"), ("全池最佳更換", r"全池最佳")]


def reason(text):
    for name, pat in REASONS:
        if re.search(pat, text or ""):
            return name
    return "其他"


def dplan(root, t):
    ps = glob.glob(os.path.join(root, "output", f"D-Plan_*_{t}.json"))
    return load_json(ps[0]) if ps else None


def holdings(dp):
    return {h["code"]: (int(h["shares"]), h.get("close_price")) for h in dp.get("holdings") or []}


def structure(root, dps, end, ind):
    """期末持股結構：as_of ≤ end 的最後一份 DataPack（官方權重）＋ state/strategy_<as_of>.json 的層級與角色。"""
    cands = [d for d in dps.values() if d.get("as_of_date") and str(d["as_of_date"]) <= end]
    if not cands:
        return []
    dp = max(cands, key=lambda d: str(d["as_of_date"]))
    asof = str(dp["as_of_date"])
    hs = dp.get("holdings") or []
    L = [f"\n## 期末持股結構（{asof} 收盤，DataPack {dp.get('trade_date')}）\n",
         f"持股 {len(hs)} 檔、現金 {dp['account']['cash_ratio_tradable'] * 100:.2f}%。\n"]
    sub = defaultdict(lambda: [0, 0.0])
    for h in hs:
        k = ind.get(h["code"], ("", "（未知）"))[1]
        sub[k][0] += 1; sub[k][1] += h.get("tradable_weight") or 0
    L.append("| 子產業 | 檔數 | 權重 |\n| --- | ---: | ---: |")
    for k, (n, w) in sorted(sub.items(), key=lambda x: -x[1][1]):
        L.append(f"| {k} | {n} | {w * 100:.2f}% |")
    top = sorted(hs, key=lambda h: -(h.get("tradable_weight") or 0))[:5]
    L.append("\n最大 5 檔：" + "、".join(f"{h['code']} {ind.get(h['code'], ('', ''))[0]} {(h.get('tradable_weight') or 0) * 100:.2f}%" for h in top) + "。")
    sp = os.path.join(root, "state", f"strategy_{asof}.json")
    st = load_json(sp) if os.path.exists(sp) else None
    if st:
        pos = st.get("positions") or {}
        pos = pos if isinstance(pos, dict) else {q.get("code"): q for q in pos}
        held = {h["code"] for h in hs}
        tier, role = defaultdict(int), defaultdict(int)
        for c, q in pos.items():
            if c in held:
                tier[q.get("tier") or "（未記）"] += 1; role[q.get("role") or "（未記）"] += 1
        L.append("\n層級分布（state/strategy）：" + "、".join(f"{k} {v} 檔" for k, v in sorted(tier.items())) + "；角色：" + "、".join(f"{k} {v} 檔" for k, v in sorted(role.items())) + "。")
    else:
        L.append(f"\n（沒有 state/strategy_{asof}.json，層級分布略過）")
    return L


def pct(x, d=2):
    return "—" if x is None else f"{x * 100:+.{d}f}%"


def main(argv=None):
    ap = argparse.ArgumentParser(description="週報資料（B）")
    ap.add_argument("--root", required=True)
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--taiex", nargs="*", help="補加權指數日報酬（%），例：2026-10-29=-1.42")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    dps = datapacks(a.root)
    tx = taiex(a.root, a.taiex)
    ind = industry(a.root)
    tds = sorted(t for t in dps if a.start <= t)
    days = [t for t in tds if t <= a.end]
    L = []
    perf, stock_pnl, costs, parts = [], defaultdict(float), defaultdict(float), []
    sub_pnl = defaultdict(float)
    turnover, reasons = [], defaultdict(lambda: [0, 0.0])
    missing = []
    for t in days:
        nxt = [x for x in tds if x > t]
        if not nxt:
            missing.append(f"{t}：沒有下一份 DataPack（結算 {t} 的 as_of 帳務）")
            continue
        d0, d1 = dps[t], dps[nxt[0]]
        if str(d1.get("as_of_date")) != t:
            missing.append(f"{t}：下一份 DataPack 的 as_of_date 是 {d1.get('as_of_date')}")
            continue
        off = official(a.root, t)
        if off is None:
            missing.append(f"{t}：沒有 data/official/{t}.csv（成交均價）")
            continue
        nav0, nav1 = d0["account"]["nav_tradable"], d1["account"]["nav_tradable"]
        h0, h1 = holdings(d0), holdings(d1)
        day = defaultdict(float)
        fee = tax = buy_amt = sell_amt = 0.0
        hold_eff = exe_eff = 0.0
        for c in set(h0) | set(h1):
            s0, p0 = h0.get(c, (0, None))
            s1, p1 = h1.get(c, (0, None))
            vw = (off.get(c) or {}).get("vwap")
            keep = min(s0, s1)
            if keep and p0 is not None and p1 is not None:
                day[c] += keep * (p1 - p0)
                hold_eff += keep * (p1 - p0)
            if s1 > s0 and vw:
                n = s1 - s0
                f = n * vw * FEE
                day[c] += n * (p1 - vw) - f
                exe_eff += n * (p1 - vw)
                fee += f; buy_amt += n * vw
            if s0 > s1 and vw:
                n = s0 - s1
                f, x = n * vw * FEE, n * vw * TAX
                day[c] += n * (vw - p0) - f - x
                exe_eff += n * (vw - p0)
                fee += f; tax += x; sell_amt += n * vw
        expl = sum(day.values())
        perf.append((t, nav0, nav1, nav1 / nav0 - 1, tx.get(t), expl, nav1 - nav0 - expl, len(h1), d1["account"]["cash_ratio_tradable"]))
        parts.append((t, hold_eff / nav0, exe_eff / nav0, -(fee + tax) / nav0))
        for c, v in day.items():
            stock_pnl[c] += v
            sub_pnl[ind.get(c, ("", "（未知）"))[1]] += v
        costs["手續費"] += fee; costs["證交稅"] += tax
        turnover.append((t, buy_amt / nav0, sell_amt / nav0))
        p = dplan(a.root, t)
        if p:
            inf = {i.get("inf_id"): i for i in p.get("inferences", [])}
            for dcs in p["decisions"]:
                if dcs["action"] in ("SELL_ALL", "TRIM"):
                    txt = " ".join((inf.get(r) or {}).get("logic", "") for r in dcs.get("inference_refs", []))
                    r = reason(txt) + ("（減碼）" if dcs["action"] == "TRIM" else "")
                    w = h0.get(dcs["ticker"], (0, 0))[0] * (h0.get(dcs["ticker"], (0, 0))[1] or 0) / nav0
                    reasons[r][0] += 1; reasons[r][1] += w if dcs["action"] == "SELL_ALL" else 0
    nav_start = perf[0][1] if perf else None
    L.append(f"## 每日績效（官方 DataPack）\n\n| T 日 | 期初淨值 | 期末淨值 | 日報酬 | 加權指數 | 超額 | 逐檔合計 | 未解釋 | 持股 | 現金 |\n| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for t, n0, n1, r, m, e, u, nh, cash in perf:
        L.append(f"| {t} | {n0:,.0f} | {n1:,.0f} | {pct(r)} | {pct(m)} | {pct(r - m) if m is not None else '—'} | {e:,.0f} | {u:,.0f} | {nh} | {cash * 100:.2f}% |")
    if perf:
        cum = perf[-1][2] / dps[min(dps)]["account"]["nav_tradable"] - 1   # 最早一份 DataPack（開賽第一天 = 起始資金）
        wk = perf[-1][2] / nav_start - 1
        mk = 1.0
        for p_ in perf:
            mk *= 1 + (p_[4] or 0)
        L.append(f"\n本週報酬 {pct(wk)}（加權指數 {pct(mk - 1)}）；開賽累積 {pct(cum)}（期末淨值 {perf[-1][2]:,.0f}）。")
    L.append("\n## 報酬拆解（占期初淨值）\n\n| T 日 | 續抱股價格變動 | 買賣的成交時點（均價 vs 收盤） | 手續費與證交稅 |\n| --- | ---: | ---: | ---: |")
    for t, h, e, c in parts:
        L.append(f"| {t} | {pct(h)} | {pct(e)} | {pct(c)} |")
    L.append("\n- 成交時點：買進 = 收盤 − 成交均價；賣出 = 成交均價 − 前日收盤（官方以 T 日成交均價成交）。")
    L.append("\n## 交易成本與換手\n\n| T 日 | 買進 ÷ 期初淨值 | 賣出 ÷ 期初淨值 |\n| --- | ---: | ---: |")
    for t, b, s in turnover:
        L.append(f"| {t} | {b * 100:.1f}% | {s * 100:.1f}% |")
    tot = costs["手續費"] + costs["證交稅"]
    L.append(f"\n手續費 {costs['手續費']:,.0f} 元、證交稅 {costs['證交稅']:,.0f} 元，合計 {tot:,.0f} 元"
             + (f"（約期初淨值 {tot / nav_start * 100:.2f}%）" if nav_start else "") + "。")
    L.append("\n## 出場與減碼原因（D-Plan 推論文字分類）\n\n| 原因 | 筆數 | 出清部位合計（占期初淨值） |\n| --- | ---: | ---: |")
    for k, (n, w) in sorted(reasons.items(), key=lambda x: -x[1][0]):
        L.append(f"| {k} | {n} | {w * 100:.1f}% |")
    L.append("\n## 子產業歸因（本週損益，元）\n\n| 子產業 | 損益 | 占期初淨值 |\n| --- | ---: | ---: |")
    for k, v in sorted(sub_pnl.items(), key=lambda x: x[1]):
        L.append(f"| {k} | {v:,.0f} | {v / nav_start * 100:+.2f}% |" if nav_start else f"| {k} | {v:,.0f} | — |")
    L.append("\n## 個股歸因（本週損益，前後各 8 檔）\n\n| 代號 | 名稱 | 子產業 | 損益 | 占期初淨值 |\n| --- | --- | --- | ---: | ---: |")
    items = sorted(stock_pnl.items(), key=lambda x: x[1])
    sel = items[:8] + [x for x in items[-8:] if x not in items[:8]]
    for c, v in sel:
        nm, sb = ind.get(c, ("", ""))
        L.append(f"| {c} | {nm} | {sb} | {v:,.0f} | {v / nav_start * 100:+.2f}% |" if nav_start else f"| {c} | {nm} | {sb} | {v:,.0f} | — |")
    L += structure(a.root, dps, a.end, ind)
    if missing:
        L.append("\n## 缺資料\n\n" + "\n".join(f"- {m}" for m in missing))
    text = "\n".join(L) + "\n"
    if a.out:
        open(a.out, "w", encoding="utf-8").write(text)
    print(text)


if __name__ == "__main__":
    main()
