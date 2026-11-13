"""B8'：正式排程的串接執行（Kirito 10/23 決定：清晨 08:05、晚上 22:00 各一個排程，A12' 第 ③ 點）。

    晚上：收集（官方價量 → 籌碼 → 市場層 → 除權息 → 新聞收集 → 新聞評分）→ run_all evening → 備份 → 通知
    清晨：收集（官方價量 → 籌碼 → 市場層 → 新聞收集；不跑新聞評分）→ run_all morning → 備份 → 通知
    清晨補救模式（v3.2.6，A 11/4 建議；預設）：T 日的 D-Plan 昨晚已產出且通過檢查（logs/run_history.csv 最後一列
    是 T 日晚上版、結束代碼 0、錯誤 0、檔案存在）→ 不收集、不重算，只發「略過」通知；否則照上面完整重跑，
    通知寫明「請在 08:55 前上傳」。.env 設 MORNING_MODE=full 可改回每天清晨都重算。

- 收集部分總時間上限 config.DAILY_COLLECT_BUDGET_SEC（晚上 20 分鐘、清晨 10 分鐘）；每一步另有自己的上限，
  超時就結束那一步、繼續下一步；新聞評分拿收集剩餘的時間當 --max-sec（時間到就停止送 LLM、寫出已評的）。
- 收集任何一步失敗或超時，**都照樣跑 run_all**（run_all 會自己補收官方價、缺資料時走保底）。
- 備份在 run_all 之後（雲端資料夾裡的 D-Plan 是最新版），最後依 run_all 的結束代碼發通知；
  收集有失敗或超時時另發一則通知列出是哪一步。
- 紀錄：logs/daily.log（每一步的開始、結束、秒數、結束代碼與輸出）。程式的結束代碼 = run_all 的結束代碼。

用法（排程用 scripts\\daily_evening.bat、scripts\\daily_morning.bat）：
    python scripts\\daily.py evening
    python scripts\\daily.py morning
    python scripts\\daily.py evening --dry-run      只印出會執行的步驟
"""
from __future__ import annotations

import argparse
import csv
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# (腳本與參數, 這一步的時間上限秒數)；新聞評分的上限由收集剩餘時間決定
COLLECT = {
    "evening": [(["collect_daily.py"], 300), (["chips.py"], 420), (["market.py"], 300),
                (["corp_actions.py"], 180), (["news_collect.py"], 240), (["news_scoring.py"], None)],
    "morning": [(["collect_daily.py"], 240), (["chips.py"], 240), (["market.py"], 180),
                (["news_collect.py"], 180)],
}
RUN_ALL_TIMEOUT = 1800
BACKUP_TIMEOUT = 600
NOTIFY_TIMEOUT = 120
MIN_STEP_SEC = 30               # 剩餘時間少於這個就不再開始新的收集步驟
NET_WAIT_SEC = 300              # 開始收集前最多等網路幾秒（排程喚醒電腦時 Wi-Fi 常還沒連上；11/2 A）；0 = 不等
NET_WAIT_INTERVAL = 15


def _env(key: str) -> str | None:
    """環境變數優先，其次讀 .env（同 notify.py）；只讀這一個 key。"""
    v = os.environ.get(key)
    if v:
        return v.strip()
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8-sig").splitlines():
            if line.strip().startswith(key + "="):
                return line.split("=", 1)[1].strip().strip('"') or None
    return None


def evening_ok(t) -> dict | None:
    """T 日的 D-Plan 昨晚已產出且通過檢查 → 回傳那一列 run_history；否則 None（清晨要完整重跑）。
    看 run_history 中交易日 = T 的最後一列：晚上版、結束代碼 0（不是保底版）、錯誤 0、檔案存在。"""
    import config
    p = ROOT / config.RUN_HISTORY_PATH
    if not p.exists():
        return None
    try:
        with open(p, encoding="utf-8-sig", newline="") as f:
            rows = [r for r in csv.DictReader(f) if r.get("trade_date") == t.isoformat()]
    except (OSError, csv.Error):
        return None
    if not rows:
        return None
    r = rows[-1]
    if r.get("phase") != "evening" or str(r.get("exit_code")) != "0" or str(r.get("n_errors")) != "0":
        return None
    if not r.get("file") or not (ROOT / r["file"]).exists():
        return None
    return r


def morning_mode() -> str:
    return (_env("MORNING_MODE") or "rescue").lower()


def news_scoring_enabled() -> bool:
    """.env 的 NEWS_SCORING=off → 晚上排程不跑新聞評分（B13 是每晚 LLM 用量最大的一步；新聞模式 shadow 時不影響選股）。
    新聞模式 shadow 時 D-Plan 本來就不引用新聞，關閉只是不再累積新聞分數（之後評估新聞改 on 會少資料）；
    要評分時手動執行 python news_scoring.py。預設開啟（A 10/31：先跑到 11/6，評估後再決定是否關閉）。"""
    return (_env("NEWS_SCORING") or "on").lower() not in ("off", "0", "false", "no")


def _log(fh, text: str) -> None:
    fh.write(text if text.endswith("\n") else text + "\n")
    fh.flush()


def run_step(fh, args: list[str], timeout: float | None, python: str) -> tuple[int | None, float, bool]:
    """執行一個 python 腳本，輸出寫進紀錄檔；回傳 (結束代碼, 秒數, 是否超時)。"""
    t0 = time.time()
    _log(fh, f"--- {datetime.now():%H:%M:%S} 開始 {' '.join(args)}（上限 {int(timeout) if timeout else '—'} 秒）")
    try:
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}          # 子程式輸出一律 UTF-8，紀錄檔不會亂碼
        r = subprocess.run([python, "-u", *args], cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT, timeout=timeout, env=env)
        code, timed_out = r.returncode, False
    except subprocess.TimeoutExpired:
        code, timed_out = None, True
    sec = time.time() - t0
    _log(fh, f"--- {datetime.now():%H:%M:%S} 結束 {args[0]}：{'超時' if timed_out else f'結束代碼 {code}'}（{sec:.0f} 秒）")
    return code, sec, timed_out


def main(argv: list[str] | None = None, python: str | None = None, budget: float | None = None) -> int:
    ap = argparse.ArgumentParser(description="正式排程串接（收集 → run_all → 備份 → 通知）")
    ap.add_argument("phase", choices=["evening", "morning"])
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    python = python or sys.executable
    if budget is None:
        import config
        budget = config.DAILY_COLLECT_BUDGET_SEC[args.phase]
    steps = COLLECT[args.phase]
    if args.dry_run:
        for s, t in steps:
            if s[0] == "news_scoring.py" and not news_scoring_enabled():
                print("news_scoring.py 略過（NEWS_SCORING=off）")
                continue
            print(" ".join(s), t or "（剩餘時間）")
        print(f"run_all.py --phase {args.phase}；backup.py；notify.py run --phase {args.phase}")
        return 0

    (ROOT / "logs").mkdir(exist_ok=True)
    problems: list[str] = []
    rescue = args.phase == "morning" and morning_mode() != "full"
    if rescue:
        import trade_calendar as tc
        t = tc.next_trade_date(tc.now_taipei())
        r = evening_ok(t)
        if r:
            with open(ROOT / "logs" / "daily.log", "a", encoding="utf-8") as fh:
                _log(fh, f"===== {datetime.now():%Y-%m-%d %H:%M:%S} daily morning 略過（補救模式）：T = {t}，"
                         f"昨晚 {r.get('run_at')} 的 D-Plan 已通過檢查（{r.get('code_version')}、{r.get('kind')}、委託 {r.get('n_orders')} 筆、錯誤 0）")
                run_step(fh, ["notify.py", "text",
                              f"[Trading_Agent morning] ⏭ 清晨略過（補救模式）：T = {t} 的 D-Plan 昨晚 {r.get('run_at', '')[11:16]} 已產出並通過檢查"
                              f"（{r.get('code_version')}、{r.get('kind')}、委託 {r.get('n_orders')} 筆、錯誤 0），不重算。請確認已上傳（08:55 截止）"],
                         NOTIFY_TIMEOUT, python)
            return 0
    with open(ROOT / "logs" / "daily.log", "a", encoding="utf-8") as fh:
        _log(fh, f"===== {datetime.now():%Y-%m-%d %H:%M:%S} daily {args.phase}（收集上限 {int(budget)} 秒）")
        if rescue:
            _log(fh, f"--- 清晨補救模式：昨晚沒有 T 日通過檢查的 D-Plan → 完整重跑")
            problems.append("清晨補救：昨晚沒有通過檢查的 D-Plan，已完整重跑，請在 08:55 前審核並上傳")
        if NET_WAIT_SEC > 0:                    # 等網路的時間不算進收集上限
            import netwait
            ok, waited = netwait.wait(NET_WAIT_SEC, NET_WAIT_INTERVAL, log=lambda t: _log(fh, f"--- {datetime.now():%H:%M:%S} {t}"))
            if not ok:
                problems.append(f"等網路 {NET_WAIT_SEC} 秒仍連不上（DNS 失敗），照常繼續")
                _log(fh, f"--- 等網路 {NET_WAIT_SEC} 秒仍連不上，照常繼續")
            elif waited:
                _log(fh, f"--- {datetime.now():%H:%M:%S} 網路已連上（等了 {waited:.0f} 秒）")
        start = time.time()
        for script, limit in steps:
            left = budget - (time.time() - start)
            if left < MIN_STEP_SEC:
                problems.append(f"{script[0]} 沒有執行（收集時間用完）")
                _log(fh, f"--- 略過 {script[0]}：收集時間剩 {left:.0f} 秒")
                continue
            extra = []
            if script[0] == "news_scoring.py" and not news_scoring_enabled():
                _log(fh, "--- 略過 news_scoring.py：.env 設定 NEWS_SCORING=off（要評分時手動執行 python news_scoring.py）")
                continue
            if script[0] == "news_scoring.py":
                limit = left
                extra = ["--max-sec", str(int(max(0, left - 60)))]   # 留 60 秒寫檔
            code, sec, timed_out = run_step(fh, [*script, *extra], min(limit, left) if limit else left, python)
            if timed_out:
                problems.append(f"{script[0]} 超時（{sec:.0f} 秒）")
            elif code not in (0, 2):                 # 2 = 有缺漏但已存檔
                problems.append(f"{script[0]} 失敗（結束代碼 {code}）")
        rc, _, timed_out = run_step(fh, ["run_all.py", "--phase", args.phase], RUN_ALL_TIMEOUT, python)
        if timed_out or rc is None:
            rc = 1
            problems.append(f"run_all 超過 {RUN_ALL_TIMEOUT} 秒")
        brc, _, bto = run_step(fh, ["backup.py"], BACKUP_TIMEOUT, python)
        if bto or brc not in (0, 2):                # 2 = 沒有設定備份位置（B 備援資料夾）；Q-1030-01：備份失敗另發警告
            run_step(fh, ["notify.py", "text",
                          f"[Trading_Agent {args.phase}] ⚠️ 雲端備份失敗（{'超時' if bto else f'結束代碼 {brc}'}）："
                          "雲端資料夾沒有今晚最新的 D-Plan，請改從正式資料夾 output\\ 取檔上傳，"
                          "並檢查雲端硬碟的磁碟機代號與 .env 的 BACKUP_DIR"], NOTIFY_TIMEOUT, python)
        if problems:
            run_step(fh, ["notify.py", "text", f"[Trading_Agent {args.phase}] 收集有問題（run_all 照常執行）：" + "；".join(problems)],
                     NOTIFY_TIMEOUT, python)
        run_step(fh, ["notify.py", "run", "--phase", args.phase, "--code", str(rc)], NOTIFY_TIMEOUT, python)
        _log(fh, f"===== {datetime.now():%Y-%m-%d %H:%M:%S} daily {args.phase} 結束：run_all 結束代碼 {rc}；"
                 f"{'收集問題：' + '；'.join(problems) if problems else '收集正常'}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
