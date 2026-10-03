"""L4 + L5：驗證 LLM 權重 → 修正或備援 → 輸出交易檔與決策紀錄

用法：
  python step3_validate.py          讀取 data/llm_result.json，輸出 output/
  python step3_validate.py --test   用內建的錯誤權重測試驗證功能（不寫檔）
"""
import json, sys, glob, os
from datetime import datetime
import pandas as pd
from config import MIN_N, MAX_N, CAP

TOL = 1e-4
TODAY = datetime.now().strftime("%Y%m%d")


def load_tradable():
    """可交易標的 = 步驟 1 有抓到資料的股票（保留 universe 順序）"""
    feat = pd.read_csv("data/features.csv", dtype={"code": str}, encoding="utf-8-sig")
    return list(feat["code"])


def to_weights(holdings):
    w, reasons, dup = {}, {}, []
    for h in holdings:
        c = h["code"]
        if c in w:
            dup.append(c)
        w[c] = w.get(c, 0) + h["weight"]
        reasons.setdefault(c, h.get("reason", ""))
    return w, reasons, dup


def validate(w, tradable, dup=()):
    errs = []
    if dup:
        errs.append(f"代號重複：{sorted(set(dup))}")
    bad = [c for c in w if c not in tradable]
    if bad:
        errs.append(f"代號不在標的池：{bad}")
    neg = [c for c, v in w.items() if v < 0]
    if neg:
        errs.append(f"負權重：{neg}")
    over = [c for c, v in w.items() if v > CAP + TOL]
    if over:
        errs.append(f"超過單檔上限 {CAP}：{over}")
    n = sum(1 for v in w.values() if v > 0)
    if not MIN_N <= n <= MAX_N:
        errs.append(f"持股 {n} 檔，不在 {MIN_N}–{MAX_N} 檔範圍")
    s = sum(w.values())
    if abs(s - 1) > TOL:
        errs.append(f"權重加總 {s:.4f} ≠ 1")
    return errs


def cap_weights(w, cap):
    """反覆裁切：超過上限的固定在 cap，剩餘權重依比例分給其他檔，直到沒有超標。"""
    fixed = set()
    while True:
        free = {c: v for c, v in w.items() if c not in fixed}
        s = sum(free.values())
        if s <= 0:
            return None
        rest = 1 - cap * len(fixed)
        scaled = {c: v / s * rest for c, v in free.items()}
        over = [c for c, v in scaled.items() if v > cap + 1e-12]
        if not over:
            return {**{c: cap for c in fixed}, **scaled}
        fixed.update(over)


def fix(w, tradable):
    w = {c: v for c, v in w.items() if c in tradable and v > 0}   # 去掉無效代號與非正權重
    if len(w) > MAX_N:                                            # 太多檔：保留權重最大的
        w = dict(sorted(w.items(), key=lambda x: -x[1])[:MAX_N])
    if len(w) < MIN_N or len(w) * CAP < 1 - TOL:                  # 太少檔：無法修正
        return None
    return cap_weights(w, CAP)


def fallback(tradable):
    files = sorted(f for f in glob.glob("output/portfolio_*.csv") if TODAY not in f)
    if files:
        prev = pd.read_csv(files[-1], dtype={"code": str}, encoding="utf-8-sig")
        w = dict(zip(prev["code"], prev["weight"]))
        if not validate(w, tradable):
            return w, f"沿用前一日組合（{os.path.basename(files[-1])}）"
    codes = tradable[:MAX_N]
    return {c: 1 / len(codes) for c in codes}, "等權重備援"


def decide(result, tradable):
    if not result:
        w, reasons, errs = {}, {}, ["沒有可用的 LLM 結果"]
    else:
        w, reasons, dup = to_weights(result["holdings"])
        errs = validate(w, tradable, dup)
        if not errs:
            return w, reasons, "通過", errs
    fixed = fix(w, tradable) if w else None
    if fixed and not validate(fixed, tradable):
        return fixed, reasons, "已修正", errs
    fb, note = fallback(tradable)
    return fb, {c: f"備援：{note}" for c in fb}, note, errs


def save_output(w, reasons):
    df = pd.DataFrame([{"code": c, "weight": round(v, 6), "reason": reasons.get(c, "")}
                       for c, v in w.items()]).sort_values("weight", ascending=False)
    df.iloc[0, df.columns.get_loc("weight")] += round(1 - df["weight"].sum(), 6)  # 修正四捨五入誤差
    path = f"output/portfolio_{TODAY}.csv"
    df.to_csv(path, index=False, encoding="utf-8-sig")
    return path, df


def save_report(result, status, errs):
    """決策紀錄（決策報告的雛形）：市場看法、驗證結果、理由警告。"""
    report = {
        "date": TODAY,
        "status": status,
        "validation_errors": errs,
        "market_view": (result or {}).get("market_view"),
        "market_view_reason": (result or {}).get("market_view_reason"),
        "reason_warnings": (result or {}).get("warnings", []),
    }
    path = f"output/report_{TODAY}.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    return path


# ===== 測試案例：故意餵入錯誤權重 =====
CASES = {
    "正常":        [("2330", .4), ("2454", .3), ("6488", .3)],
    "加總 1.2":    [("2330", .4), ("2454", .4), ("6488", .4)],
    "負權重":      [("2330", .5), ("2454", .4), ("6488", .3), ("5274", -.2)],
    "不存在代號":  [("2330", .3), ("2454", .3), ("6488", .2), ("9999", .2)],
    "單檔 0.6":    [("2330", .6), ("2454", .2), ("6488", .2)],
    "代號重複":    [("2330", .3), ("2330", .3), ("2454", .4)],
    "只有 2 檔":   [("2330", .5), ("2454", .5)],
}


def run_tests(tradable):
    all_ok = True
    for name, pairs in CASES.items():
        result = {"holdings": [{"code": c, "weight": v, "reason": ""} for c, v in pairs]}
        w, _, status, errs = decide(result, tradable)
        final_ok = not validate(w, tradable)
        all_ok &= final_ok
        print(f"【{name}】→ {status}  {'✓' if final_ok else '✗ 最終結果仍不合規'}")
        for e in errs:
            print(f"    偵測：{e}")
        print("    結果：" + ", ".join(f"{c}={v:.3f}" for c, v in w.items()))
    print("\n全部測試通過" if all_ok else "\n有測試失敗")
    return all_ok


def main():
    tradable = load_tradable()
    try:
        with open("data/llm_result.json", encoding="utf-8") as f:
            result = json.load(f)
    except FileNotFoundError:
        result = None

    w, reasons, status, errs = decide(result, tradable)
    path, df = save_output(w, reasons)
    report_path = save_report(result, status, errs)

    print(f"狀態：{status}")
    for e in errs:
        print(f"  偵測到：{e}")
    print(df.to_string(index=False))
    print(f"\n已輸出：{path}、{report_path}")
    return status


if __name__ == "__main__":
    if "--test" in sys.argv:
        run_tests(load_tradable())
    else:
        main()