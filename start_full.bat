@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
python p2f_start.py --install %*
if errorlevel 1 (
  echo Check Python 3.10+ and pip. See PORTABLE.md.
  pause
  exit /b 1
)
