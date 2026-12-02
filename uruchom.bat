@echo off
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto :start
echo [ChilliCenzo] Pierwsze uruchomienie - konfiguracja srodowiska i modeli...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0instaluj.ps1"
if errorlevel 1 goto :blad_instalacji

:start
".venv\Scripts\python.exe" "app.py" %*
if errorlevel 1 goto :blad_aplikacji
exit /b 0

:blad_instalacji
echo.
echo [ChilliCenzo] Instalacja nie powiodla sie. Sprawdz komunikaty powyzej.
pause
exit /b 1

:blad_aplikacji
set "KOD=%errorlevel%"
echo.
echo [ChilliCenzo] Aplikacja zakonczyla sie bledem: %KOD%
pause
exit /b %KOD%
