@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ChilliCenzo] Pierwsze uruchomienie - konfiguracja srodowiska i modeli...
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0instaluj.ps1"
    if errorlevel 1 (
        echo.
        echo [ChilliCenzo] Instalacja nie powiodla sie. Sprawdz komunikaty powyzej.
        pause
        exit /b 1
    )
)

".venv\Scripts\python.exe" "app.py" %*
if errorlevel 1 (
    echo.
    echo [ChilliCenzo] Aplikacja zakonczyla sie bledem (%errorlevel%).
    pause
    exit /b %errorlevel%
)
