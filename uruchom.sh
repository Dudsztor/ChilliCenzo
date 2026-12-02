#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

PY=""
if [[ -f ".venv/Scripts/python.exe" ]]; then
    PY="./.venv/Scripts/python.exe"
elif [[ -f "venv/Scripts/python.exe" ]]; then
    PY="./venv/Scripts/python.exe"
elif [[ -f "../venv/Scripts/python.exe" ]]; then
    PY="../venv/Scripts/python.exe"
fi

if [[ -z "$PY" ]]; then
    echo "[ChilliCenzo] Pierwsze uruchomienie - konfiguracja srodowiska i modeli..."
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "./instaluj.ps1"
    PY="./.venv/Scripts/python.exe"
fi

exec "$PY" app.py "$@"
