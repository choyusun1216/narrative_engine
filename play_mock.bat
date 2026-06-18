@echo off
chcp 65001 >nul
cd /d "%~dp0"
title GENESIS (mock - no API cost)
set PYTHONUTF8=1
py cli.py --mock --save mock
echo.
pause
