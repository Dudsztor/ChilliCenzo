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

if [[ -z "$PY" ]] || ! "$PY" -c "import PySide6, cv2, onnxruntime, faster_whisper, spacy, pl_core_news_lg, en_core_web_md" >/dev/null 2>&1; then
    echo "[ChilliCenzo] Pierwsze uruchomienie lub niepelne srodowisko - konfiguracja paczek i modeli..."
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "./instaluj.ps1"
    PY="./.venv/Scripts/python.exe"
fi

exec "$PY" app.py "$@"
