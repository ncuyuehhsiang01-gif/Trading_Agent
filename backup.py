"""B8：每日備份 data/、logs/、output/、state/（不進 git，是抽檢與 12/2 審查的證據）。

備份位置：.env 的 BACKUP_DIR（建議 Google 雲端硬碟電腦版同步的資料夾，例：G:\\我的雲端硬碟\\TradingAgent_backup）。
只複製新增或修改過的檔案、不刪除備份端的任何檔案。

    python backup.py            依 .env 的 BACKUP_DIR 備份
    python backup.py --to D:\\backup
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

import config

ROOT = Path(__file__).resolve().parent


def backup_dir() -> Path | None:
    v = os.environ.get("BACKUP_DIR")
    env = ROOT / ".env"
    if not v and env.exists():
        for line in env.read_text(encoding="utf-8-sig").splitlines():
            if line.strip().startswith("BACKUP_DIR="):
                v = line.split("=", 1)[1].strip().strip('"')
    return Path(v) if v else None


def backup(dest: Path, root: Path = ROOT) -> dict:
    """把 root 下的 BACKUP_SUBDIRS 複製到 dest（只複製較新或不存在的檔案）。"""
    copied, skipped = 0, 0
    for sub in config.BACKUP_SUBDIRS:
        src = root / sub
        if not src.exists():
            continue
        for f in src.rglob("*"):
            if not f.is_file() or "__pycache__" in f.parts:
                continue
            t = dest / f.relative_to(root)
            # 雲端硬碟的修改時間只到秒（本地有小數）→ 留 2 秒容差，否則每次都重抄全部檔案（Q-1030-03）
            if t.exists() and t.stat().st_mtime >= f.stat().st_mtime - 2 and t.stat().st_size == f.stat().st_size:
                skipped += 1
                continue
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, t)
            copied += 1
    return {"ok": True, "copied": copied, "skipped": skipped, "dest": str(dest)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="每日備份（B8）")
    ap.add_argument("--to", help="備份目的地；預設讀 .env 的 BACKUP_DIR")
    args = ap.parse_args(argv)
    dest = Path(args.to) if args.to else backup_dir()
    if not dest:
        print("沒有設定備份位置：請在 .env 加一行 BACKUP_DIR=你的雲端硬碟資料夾")
        return 2
    res = backup(dest)
    print(f"備份完成：新增或更新 {res['copied']} 個檔案、略過 {res['skipped']} 個 → {res['dest']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
