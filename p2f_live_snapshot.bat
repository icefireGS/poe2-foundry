@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY=C:\Users\11969\AppData\Local\Programs\Python\Python312\python.exe"
if not exist "%PY%" set "PY=python"
if "%~1"=="" (
  "%PY%" p2f_live_snapshot.py
  echo.
  pause
) else (
  "%PY%" p2f_live_snapshot.py %*
)
