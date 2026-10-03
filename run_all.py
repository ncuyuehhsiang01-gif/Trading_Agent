"""一鍵執行：L1/L2 抓資料 → L3 LLM 決策 → L4/L5 驗證輸出

用法：
  python run_all.py

每次執行的結果會附加到 logs/run_history.csv，方便日後檢查哪一天出過問題。
結束代碼（exit code）：0 = 有產出今日組合，1 = 沒有產出（之後排程可依此判斷是否要通知）。
"""
import csv, os, sys, time, traceback
from datetime import datetime

# 切換到本檔所在資料夾：之後由排程器從別的位置啟動時，相對路徑（data/、logs/）才不會錯
os.chdir(os.path.dirname(os.path.abspath(__file__)))
for d in ("data", "logs", "output"):
    os.makedirs(d, exist_ok=True)

import step1_fetch, step2_agent, step3_validate

HISTORY = "logs/run_history.csv"


def run_step(name, func, *args):
    """執行一個步驟；出錯時印出完整錯誤，但不讓整個程式中斷。回傳 (是否成功, 回傳值)。"""
    print(f"\n{'=' * 15} {name} {'=' * 15}")
    t0 = time.time()
    try:
        out, ok = func(*args), True
    except Exception:
        traceback.print_exc()
        out, ok = None, False
    print(f"--- {name}：{'完成' if ok else '失敗'}（{time.time() - t0:.1f} 秒）")
    return ok, out


def record(row):
    new_file = not os.path.exists(HISTORY)
    with open(HISTORY, "a", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(row.keys()))
        if new_file:
            writer.writeheader()
        writer.writerow(row)


def main():
    start = time.time()
    row = {"time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "step1": "", "step2": "", "step3": "", "final": "", "seconds": ""}

    ok1, _ = run_step("步驟 1：抓資料與特徵", step1_fetch.main)
    row["step1"] = "OK" if ok1 else "FAIL"

    if not ok1:
        # 沒有今天的資料就不產出新組合，避免用過期資料做決策
        row["final"] = "未產出（步驟 1 失敗）"
    else:
        ok2, result = run_step("步驟 2：LLM 決策", step2_agent.main, 1)
        row["step2"] = "OK" if (ok2 and result) else "FAIL"   # 失敗時 step3 會自動走備援

        ok3, status = run_step("步驟 3：驗證與輸出", step3_validate.main)
        row["step3"] = "OK" if ok3 else "FAIL"
        row["final"] = status if ok3 else "未產出（步驟 3 失敗）"

    row["seconds"] = round(time.time() - start, 1)
    record(row)

    produced = row["step3"] == "OK"
    print(f"\n{'=' * 40}")
    print(f"結果：{row['final']}（共 {row['seconds']} 秒）")
    print("✓ 今日組合已產出" if produced else "✗ 今日沒有產出組合，請檢查上方錯誤訊息")
    return 0 if produced else 1


if __name__ == "__main__":
    sys.exit(main())