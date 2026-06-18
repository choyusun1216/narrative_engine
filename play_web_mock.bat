@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
py -m pip install --quiet --disable-pip-version-check fastapi uvicorn >nul 2>&1
echo  narrative_engine web (MOCK, cost 0) - port 8000
py web\server.py --mock --port 8000
pause