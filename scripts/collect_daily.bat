@echo off
REM B2/B9/B11/B7 daily data collection for Windows Task Scheduler (19:10 and 07:30)
cd /d "%~dp0.."
if not exist logs mkdir logs
echo ===== %date% %time% >> logs\collect_daily.log
".venv\Scripts\python.exe" -u collect_daily.py >> logs\collect_daily.log 2>&1
".venv\Scripts\python.exe" -u chips.py >> logs\collect_daily.log 2>&1
".venv\Scripts\python.exe" -u market.py >> logs\collect_daily.log 2>&1
".venv\Scripts\python.exe" -u news_collect.py >> logs\collect_daily.log 2>&1
echo ===== end %date% %time% >> logs\collect_daily.log
