import pandas as pd
import yfinance as yf

SUFFIX = {"上市": ".TW", "上櫃": ".TWO"}

# 讀取標的池
uni = pd.read_csv("universe.csv", dtype={"code": str}, encoding="utf-8-sig")
uni["code"] = uni["code"].str.strip()
uni["market"] = uni["market"].str.strip()

bad = uni[~uni["market"].isin(SUFFIX.keys())]
if not bad.empty:
    print("⚠ market 欄位無法辨識：", bad["code"].tolist())
uni = uni[uni["market"].isin(SUFFIX.keys())].copy()
uni["ticker"] = uni["code"] + uni["market"].map(SUFFIX)

# 一次抓全部（約 3 個月，足夠計算 20 日報酬）
px = yf.download(uni["ticker"].tolist(), period="3mo",
                 auto_adjust=True, progress=False)["Close"]
if isinstance(px, pd.Series):          # 只有 1 檔時的保險
    px = px.to_frame(uni["ticker"].iloc[0])

# 逐檔計算，單檔出問題不影響其他檔
rows, problems = [], []
for code, t in zip(uni["code"], uni["ticker"]):
    s = px[t].dropna() if t in px.columns else pd.Series(dtype=float)
    if s.empty:
        problems.append((code, f"抓不到 {t}（代號或上市/上櫃可能有誤）"))
        continue
    ret = None
    if len(s) < 21:
        problems.append((code, f"只有 {len(s)} 天資料，無法計算 20 日報酬"))
    else:
        ret = round(float(s.iloc[-1] / s.iloc[-21] - 1), 4)
    rows.append({
        "code": code,
        "date": s.index[-1].strftime("%Y-%m-%d"),
        "close": round(float(s.iloc[-1]), 2),
        "ret_20d": ret,
    })

feat = pd.DataFrame(rows)

# 檢查是否有股票的最新日期落後（可能停牌）
if not feat.empty:
    latest = feat["date"].max()
    for _, r in feat[feat["date"] < latest].iterrows():
        problems.append((r["code"], f"最新資料停在 {r['date']}，可能停牌"))

feat.to_csv("data/features.csv", index=False, encoding="utf-8-sig")

print(feat.to_string(index=False))
print(f"\n成功 {len(feat)} / {len(uni)} 檔，已存到 data/features.csv")
for code, why in problems:
    print("⚠", code, why)