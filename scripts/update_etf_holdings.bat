@echo off
REM B8 weekly: update active ETF top-15 holdings (Task Scheduler, Sunday 20:00)
cd /d "%~dp0.."
if not exist logs mkdir logs
echo ===== %date% %time% >> logs\active_share.log
".venv\Scripts\python.exe" active_share.py --update >> logs\active_share.log 2>&1
