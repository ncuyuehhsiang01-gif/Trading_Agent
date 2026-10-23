"""B8：通知（run_all 與資料收集的結果）。

    python notify.py run --phase evening --code 2     依 run_all 結束代碼與 logs/run_history.csv 最後一列發通知
    python notify.py text "訊息"                      直接送一則

通知一律寫進 logs/notify.log；.env 有 NOTIFY_WEBHOOK_URL 時另外 POST（Discord 用 content、Slack 用 text，兩個欄位都送）。
結束代碼（contracts ⑦）：0 正常、2 改交保底版（警告）、1 沒有產出（緊急）、3 時段不對這次不執行（A-N34）。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path

import config
from trade_calendar import now_taipei

ROOT = Path(__file__).resolve().parent
LEVEL = {0: "✅ 正常", 2: "⚠️ 改交保底版", 1: "🚨 沒有產出 D-Plan", 3: "⏭ 略過（時段不對）"}


def _p(rel) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else ROOT / p


def _env(key: str) -> str | None:
    v = os.environ.get(key)
    if v:
        return v.strip()
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8-sig").splitlines():
            if line.strip().startswith(key + "="):
                v = line.split("=", 1)[1].strip().strip('"')
                return v or None
    return None


def _webhook() -> str | None:
    return _env("NOTIFY_WEBHOOK_URL")


def send(text: str) -> bool:
    """寫 log，並在有 webhook 時送出；送出失敗不會 raise。回傳是否送出成功（沒有 webhook 視為 True）。"""
    prefix = _env("NOTIFY_PREFIX")          # 選填：區分是哪一台電腦送的（例：B 的備援資料夾填「[B備援]」）
    if prefix:
        text = f"{prefix} {text}"
    p = _p(config.NOTIFY_LOG_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(f"[{now_taipei():%Y-%m-%d %H:%M:%S}] {text}\n")
    url = _webhook()
    if not url:
        return True
    try:
        import requests
        r = requests.post(url, json={"content": text[:1900], "text": text}, timeout=15)
        return r.status_code < 300
    except Exception as e:
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"  （webhook 送出失敗：{e}）\n")
        return False


def last_run() -> dict:
    p = _p(config.RUN_HISTORY_PATH)
    if not p.exists():
        return {}
    with open(p, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    return rows[-1] if rows else {}


def run_message(phase: str, code: int, r: dict | None = None) -> str:
    r = last_run() if r is None else r
    head = f"[Trading_Agent {phase}] {LEVEL.get(code, f'結束代碼 {code}')}"
    if not r:
        return head + "（沒有 run_history 紀錄）"
    lines = [head,
             f"T = {r.get('trade_date')}（T-1 = {r.get('prev_date')}）　來源 {r.get('kind') or '—'}　委託 {r.get('n_orders') or 0} 筆　錯誤 {r.get('n_errors') or 0}",
             f"收集 {r.get('collect')}｜帳務 {r.get('settle')}（{r.get('state_source')}）｜特徵 {r.get('features')}｜價格 {r.get('prices')}",
             f"檔案 {r.get('file') or '—'}　版本 {r.get('code_version')}"]
    if r.get("notes"):
        lines.append(f"備註 {r['notes'][:300]}")
    if code == 3:
        lines.append("今天的 D-Plan 由晚上版產出，不需處理")
    elif code == 1:
        lines.append("請立刻檢查 logs/run_history.csv；08:55 前沒有檔案就會被記警告")
    elif code == 2:
        lines.append("已交保底版；請在 08:30 前確認檔案已上傳")
    else:
        lines.append("請確認已上傳 D-Plan")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="通知（B8）")
    sub = ap.add_subparsers(dest="cmd")
    a = sub.add_parser("run")
    a.add_argument("--phase", default="evening")
    a.add_argument("--code", type=int, required=True)
    b = sub.add_parser("text")
    b.add_argument("message")
    args = ap.parse_args(argv)
    if args.cmd == "run":
        msg = run_message(args.phase, args.code)
    elif args.cmd == "text":
        msg = args.message
    else:
        ap.print_help()
        return 0
    print(msg)
    send(msg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
