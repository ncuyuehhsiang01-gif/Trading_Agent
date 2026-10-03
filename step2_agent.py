import json, re, sys, time
from datetime import datetime
import pandas as pd
from llm import ask_llm, MODEL

# ===== 規則參數：5 檔測試用；換成 150 檔時改成 10, 20, 0.10 =====
from config import MIN_N, MAX_N, CAP

TEMPLATE = """你是台股基金經理人。以下是候選股票的最新收盤價與 20 日報酬率（ret_20d 空白代表資料不足）。
請建立投資組合，規則：
- 選 <<MIN_N>> 到 <<MAX_N>> 檔
- 單一個股權重不超過 <<CAP>>
- 權重加總必須等於 1
- 只能使用表格中的股票代號
只輸出 JSON，不要任何其他文字，格式如下：
{"market_view": "偏多|中性|偏空",
 "holdings": [{"code": "2330", "weight": 0.25, "reason": "一句話理由"}]}

資料：
<<DATA>>
"""

def build_prompt(feat):
    data = feat[["code", "close", "ret_20d"]].to_csv(index=False)
    return (TEMPLATE.replace("<<MIN_N>>", str(MIN_N))
                    .replace("<<MAX_N>>", str(MAX_N))
                    .replace("<<CAP>>", str(CAP))
                    .replace("<<DATA>>", data))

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

if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    feat = pd.read_csv("data/features.csv", dtype={"code": str}, encoding="utf-8-sig")
    prompt = build_prompt(feat)

    ok = 0
    for k in range(1, n + 1):
        print(f"=== 第 {k}/{n} 輪（{MODEL}）===")
        result = run_once(prompt)
        if result is None:
            print("  ✗ 重試後仍失敗")
            continue
        ok += 1
        total = sum(h["weight"] for h in result["holdings"])
        print(f"  ✓ 看法：{result.get('market_view')}，{len(result['holdings'])} 檔，權重加總 {total:.4f}")
        for h in result["holdings"]:
            print(f"    {h['code']}  {h['weight']:.4f}  {h['reason']}")
        with open("data/llm_result.json", "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        if k < n:
            time.sleep(3)                         # 避免觸發免費方案的速率限制

    print(f"\n解析成功 {ok} / {n} 次")