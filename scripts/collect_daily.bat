@echo off
REM B2 daily collector for Windows Task Scheduler
cd /d "%~dp0.."
if not exist logs mkdir logs
".venv\Scripts\python.exe" collect_daily.py >> logs\collect_daily.log 2>&1
