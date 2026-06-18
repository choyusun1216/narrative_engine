@echo off
chcp 65001 >nul
cd /d "%~dp0"
title GENESIS
set PYTHONUTF8=1
py cli.py --save main
echo.
pause
