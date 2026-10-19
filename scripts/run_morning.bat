@echo off
REM B8 morning run (Task Scheduler 07:45, after 07:30 data collection): run_all morning -> notify -> backup
cd /d "%~dp0.."
if not exist logs mkdir logs
echo ===== %date% %time% morning >> logs\run_all.log
".venv\Scripts\python.exe" run_all.py --phase morning >> logs\run_all.log 2>&1
set RC=%ERRORLEVEL%
".venv\Scripts\python.exe" notify.py run --phase morning --code %RC% >> logs\run_all.log 2>&1
".venv\Scripts\python.exe" backup.py >> logs\run_all.log 2>&1
exit /b %RC%
