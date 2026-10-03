"""L1 + L2：抓股價與成交量，計算「每檔一列」的特徵表 → data/features.csv

特徵（全部只用價格與成交量計算）：
  close         最新收盤價
  ret_5d        近 5 日報酬率
  ret_20d       近 20 日報酬率
  vol_20d       近 20 日年化波動度（日報酬標準差 × √252）
  ma20_gap      收盤價相對 20 日均線的偏離
  volume_ratio  近 5 日均量 ÷ 近 20 日均量（> 1 代表量能放大）
"""
import pandas as pd
import yfinance as yf
from config import HISTORY_PERIOD

SUFFIX = {"上市": ".TW", "上櫃": ".TWO"}
MIN_DAYS = 21          # 計算 20 日指標至少需要 21 個交易日
FEATURES = ["ret_5d", "ret_20d", "vol_20d", "ma20_gap", "volume_ratio"]


def load_universe(path="universe.csv"):
    uni = pd.read_csv(path, dtype={"code": str}, encoding="utf-8-sig")
    uni["code"] = uni["code"].str.strip()
    uni["market"] = uni["market"].str.strip()
    bad = uni[~uni["market"].isin(SUFFIX.keys())]["code"].tolist()
    uni = uni[uni["market"].isin(SUFFIX.keys())].copy()
    uni["ticker"] = uni["code"] + uni["market"].map(SUFFIX)
    return uni, bad


def download(tickers):
    """回傳 (收盤價表, 成交量表)，每一欄是一檔股票。"""
    raw = yf.download(tickers, period=HISTORY_PERIOD, auto_adjust=True, progress=False)
    close, volume = raw["Close"], raw["Volume"]
    if isinstance(close, pd.Series):          # 只有 1 檔時的保險
        close = close.to_frame(tickers[0])
        volume = volume.to_frame(tickers[0])
    return close, volume


def compute_one(c, v):
    """c：單檔收盤價（已去空值），v：同日期的成交量。回傳特徵 dict。"""
    daily = c.pct_change().dropna()           # 每日報酬率
    avg20 = v.iloc[-20:].mean()
    return {
        "ret_5d": c.iloc[-1] / c.iloc[-6] - 1,
        "ret_20d": c.iloc[-1] / c.iloc[-21] - 1,
        "vol_20d": daily.iloc[-20:].std() * 252 ** 0.5,
        "ma20_gap": c.iloc[-1] / c.iloc[-20:].mean() - 1,
        "volume_ratio": v.iloc[-5:].mean() / avg20 if avg20 > 0 else None,
    }


def compute_features(close, volume, uni):
    """逐檔計算，單檔出問題不影響其他檔。回傳 (特徵表, 問題清單)。"""
    rows, problems = [], []
    for code, t in zip(uni["code"], uni["ticker"]):
        c = close[t].dropna() if t in close.columns else pd.Series(dtype=float)
        if c.empty:
            problems.append((code, f"抓不到 {t}（代號或上市/上櫃可能有誤）"))
            continue

        row = {"code": code,
               "date": c.index[-1].strftime("%Y-%m-%d"),
               "close": round(float(c.iloc[-1]), 2)}

        if len(c) < MIN_DAYS:
            problems.append((code, f"只有 {len(c)} 天資料，無法計算 20 日指標"))
            row.update({f: None for f in FEATURES})
        else:
            v = volume[t].reindex(c.index).fillna(0)
            feats = compute_one(c, v)
            row.update({k: (round(float(x), 4) if x is not None else None)
                        for k, x in feats.items()})
        rows.append(row)

    feat = pd.DataFrame(rows)

    # 最新日期落後的股票（可能停牌）
    if not feat.empty:
        latest = feat["date"].max()
        for _, r in feat[feat["date"] < latest].iterrows():
            problems.append((r["code"], f"最新資料停在 {r['date']}，可能停牌"))
    return feat, problems


def main():
    uni, bad = load_universe()
    if bad:
        print("⚠ market 欄位無法辨識：", bad)

    close, volume = download(uni["ticker"].tolist())
    feat, problems = compute_features(close, volume, uni)
    if feat.empty:
        raise RuntimeError("沒有任何股票抓到資料，請檢查網路或代號")

    feat.to_csv("data/features.csv", index=False, encoding="utf-8-sig")

    print(feat.to_string(index=False))
    print(f"\n成功 {len(feat)} / {len(uni)} 檔，已存到 data/features.csv")
    for code, why in problems:
        print("⚠", code, why)
    return feat


if __name__ == "__main__":
    main()