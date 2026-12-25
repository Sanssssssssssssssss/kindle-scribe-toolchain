@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
python "%~dp0..\skills\kindle-scribe\scripts\kindle.py" updates check --text
set "result=%errorlevel%"
pause
exit /b %result%
