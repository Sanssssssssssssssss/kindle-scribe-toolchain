@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
python "%~dp0..\skills\kindle-scribe\scripts\kindle.py" library overview --text --open
set "result=%errorlevel%"
if not "%result%"=="0" pause
exit /b %result%
