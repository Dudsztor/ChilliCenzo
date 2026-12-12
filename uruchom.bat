@echo off
setlocal
cd /d "%~dp0"

set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not defined PY if exist "venv\Scripts\python.exe" set "PY=venv\Scripts\python.exe"
if not defined PY if exist "..\venv\Scripts\python.exe" set "PY=..\venv\Scripts\python.exe"
if not defined PY goto :instaluj

"%PY%" -c "import PySide6, cv2, onnxruntime, faster_whisper, spacy, pl_core_news_lg, en_core_web_md" >nul 2>nul
if not errorlevel 1 goto :start

:instaluj
echo [ChilliCenzo] Pierwsze uruchomienie lub niepelne srodowisko - konfiguracja paczek i modeli...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0instaluj.ps1"
if errorlevel 1 goto :blad_instalacji
set "PY=.venv\Scripts\python.exe"

:start
"%PY%" "app.py" %*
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
