#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [[ ! -f ".venv/Scripts/python.exe" ]]; then
    echo "[ChilliCenzo] Pierwsze uruchomienie - konfiguracja srodowiska i modeli..."
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "./instaluj.ps1"
fi

exec ./.venv/Scripts/python.exe app.py "$@"
