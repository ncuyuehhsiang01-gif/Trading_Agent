"""L3：把特徵表交給 LLM，取得投資組合 JSON → data/llm_result.json

用法：
  python step2_agent.py      呼叫 1 次
  python step2_agent.py 5    連續呼叫 5 次（測試穩定性）
"""
import json, os, re, sys, time
from datetime import datetime
import pandas as pd
from config import MIN_N, MAX_N, CAP
from llm import ask_llm, MODEL

RESULT_PATH = "data/llm_result.json"

TEMPLATE = """你是台股基金經理人 AI。請「只根據下方表格的數據」建立投資組合。

【欄位說明】
- ret_5d、ret_20d：近 5 日、近 20 日報酬率（%）
- vol_20d：近 20 日年化波動度（%），數值越高代表價格波動越大、風險越高
- ma20_gap：收盤價相對 20 日均線的偏離（%），正值代表股價在均線之上
- volume_ratio：近 5 日平均成交量 ÷ 近 20 日平均成交量，大於 1 代表近期量能放大
- 欄位空白代表資料不足

【組合規則】
- 選 <<MIN_N>> 到 <<MAX_N>> 檔
- 單一個股權重不超過 <<CAP>>
- 權重加總必須等於 1
- 只能使用表格中的股票代號

【理由規則】
- 每檔的 reason 必須引用表格中至少一個欄位的實際數值，例如「ret_20d 15.8%、vol_20d 32.1%」
- 不得使用表格以外的資訊：不要提到公司名稱、產業、基本面、營收、新聞、市場地位或股價高低等級
- market_view_reason 也只能根據表格整體數據說明

只輸出 JSON，不要任何其他文字，格式如下：
{"market_view": "偏多|中性|偏空",
 "market_view_reason": "一句話，引用表格整體數據",
 "holdings": [{"code": "XXXX", "weight": 0.25, "reason": "引用表格數值的一句話"}]}

資料：
<<DATA>>
"""

# 理由中出現這些詞，代表模型可能用了表格以外的知識（只警告、不擋下）
OUTSIDE_TERMS = ["基本面", "營收", "財報", "獲利", "EPS", "產業", "龍頭", "權值",
                 "千金股", "高價股", "半導體", "IC設計", "伺服器", "市場地位", "領導地位", "新聞"]


def to_prompt_table(feat):
    """把比例轉成百分比、四捨五入，讓模型容易閱讀與引用。"""
    t = feat[["code", "close", "ret_5d", "ret_20d", "vol_20d", "ma20_gap", "volume_ratio"]].copy()
    for col in ["ret_5d", "ret_20d", "vol_20d", "ma20_gap"]:
        t[col] = (t[col] * 100).round(2)
    t["volume_ratio"] = t["volume_ratio"].round(2)
    return t.to_csv(index=False)


def build_prompt(feat):
    return (TEMPLATE.replace("<<MIN_N>>", str(MIN_N))
                    .replace("<<MAX_N>>", str(MAX_N))
                    .replace("<<CAP>>", str(CAP))
                    .replace("<<DATA>>", to_prompt_table(feat)))


def save_log(prompt, text):
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    with open(f"logs/{ts}.txt", "w", encoding="utf-8") as f:
        f.write(f"=== MODEL: {MODEL} ===\n\n=== PROMPT ===\n{prompt}\n\n=== RESPONSE ===\n{text}")


def parse_json(text):
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)   # 前後若有多餘文字，取出 {...}
        if m:
            return json.loads(m.group())
        raise


def normalize(holdings):
    """統一代號格式：轉字串、去空白、去 .TW/.TWO；權重轉成數字。"""
    out = []
    for h in holdings:
        code = str(h.get("code", "")).strip().upper()
        code = code.removesuffix(".TWO").removesuffix(".TW")
        weight = float(h.get("weight"))          # 不是數字會丟出錯誤 → 視為解析失敗
        out.append({"code": code, "weight": weight, "reason": str(h.get("reason", ""))})
    return out


def check_reasons(result):
    """檢查理由是否只引用表格資料。回傳警告清單（不影響結果）。"""
    warnings = []
    texts = [("market_view_reason", result.get("market_view_reason", ""))]
    texts += [(h["code"], h["reason"]) for h in result["holdings"]]
    for who, text in texts:
        hits = [w for w in OUTSIDE_TERMS if w in text]
        if hits:
            warnings.append(f"{who} 的理由出現表格外資訊：{hits}")
        if not re.search(r"\d", text):
            warnings.append(f"{who} 的理由沒有引用任何數值")
    return warnings


def run_once(prompt, retries=3):
    for i in range(1, retries + 1):
        try:
            text = ask_llm(prompt)
        except Exception as e:                    # API 錯誤（限流、網路等）
            print(f"  第 {i} 次 API 錯誤：{e}")
            time.sleep(10 * i)
            continue
        save_log(prompt, text)                    # 不論成功或失敗都存原始回覆
        try:
            result = parse_json(text)
            if not isinstance(result, dict) or not isinstance(result.get("holdings"), list):
                raise ValueError("JSON 缺少 holdings 清單")
            result["holdings"] = normalize(result["holdings"])
            return result
        except (json.JSONDecodeError, ValueError, TypeError) as e:
            print(f"  第 {i} 次解析失敗：{e}")
    return None


def main(n=1):
    # 先刪掉舊結果：這次失敗時，step3 才不會誤用昨天的 LLM 結果
    if os.path.exists(RESULT_PATH):
        os.remove(RESULT_PATH)

    feat = pd.read_csv("data/features.csv", dtype={"code": str}, encoding="utf-8-sig")
    prompt = build_prompt(feat)

    ok, last = 0, None
    for k in range(1, n + 1):
        print(f"=== 第 {k}/{n} 輪（{MODEL}）===")
        result = run_once(prompt)
        if result is None:
            print("  ✗ 重試後仍失敗")
            continue
        ok += 1
        result["warnings"] = check_reasons(result)
        total = sum(h["weight"] for h in result["holdings"])
        print(f"  ✓ 看法：{result.get('market_view')}（{result.get('market_view_reason', '')}）")
        print(f"    {len(result['holdings'])} 檔，權重加總 {total:.4f}")
        for h in result["holdings"]:
            print(f"    {h['code']}  {h['weight']:.4f}  {h['reason']}")
        for w in result["warnings"]:
            print(f"    ⚠ {w}")
        with open(RESULT_PATH, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        last = result
        if k < n:
            time.sleep(3)                         # 避免觸發免費方案的速率限制

    print(f"\n解析成功 {ok} / {n} 次")
    return last


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 1)