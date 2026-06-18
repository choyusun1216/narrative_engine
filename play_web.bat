@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
echo.
echo  narrative_engine web - checking dependencies...
py -m pip install --quiet --disable-pip-version-check fastapi uvicorn >nul 2>&1
echo  starting on port 8000 - browser opens automatically.
echo  Phone on same WiFi: use the http://<IP>:8000 URL shown below.
echo.
py web\server.py --port 8000
pause