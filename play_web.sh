#!/usr/bin/env bash
cd "$(dirname "$0")"
export PYTHONUTF8=1
python3 -m pip install --quiet --disable-pip-version-check fastapi uvicorn >/dev/null 2>&1
exec python3 web/server.py --port 8000