@echo off
REM B8' formal schedule (Kirito 10/23): 08:05 collect -> run_all -> backup -> notify (see scripts/daily.py)
cd /d "%~dp0.."
if not exist logs mkdir logs
".venv\Scripts\python.exe" -u scripts\daily.py morning
exit /b %ERRORLEVEL%
