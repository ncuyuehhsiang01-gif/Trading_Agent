@echo off
REM B8 evening run (Task Scheduler 19:40): run_all evening -> notify -> backup
cd /d "%~dp0.."
if not exist logs mkdir logs
echo ===== %date% %time% evening >> logs\run_all.log
".venv\Scripts\python.exe" run_all.py --phase evening >> logs\run_all.log 2>&1
set RC=%ERRORLEVEL%
".venv\Scripts\python.exe" notify.py run --phase evening --code %RC% >> logs\run_all.log 2>&1
".venv\Scripts\python.exe" backup.py >> logs\run_all.log 2>&1
exit /b %RC%
