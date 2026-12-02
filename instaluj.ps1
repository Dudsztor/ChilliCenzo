$ErrorActionPreference = "Continue"

Set-Location $PSScriptRoot

function Sprawdz-Polecenie($nazwa, $opis) {
    if (-not (Get-Command $nazwa -ErrorAction SilentlyContinue)) {
        throw "Brak programu '$nazwa' w PATH. $opis"
    }
}

function Odswiez-Path {
    $maszyna = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $uzytkownik = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = ($maszyna, $uzytkownik | Where-Object { $_ }) -join ";"
}

function Uruchom-Krok($opis, [scriptblock]$blok) {
    $global:LASTEXITCODE = 0
    & $blok
    if ($LASTEXITCODE -ne 0) {
        throw "$opis zakonczylo sie bledem (kod $LASTEXITCODE)."
    }
}

try {
    Write-Host "[1/6] Sprawdzanie narzedzi systemowych..."
    Sprawdz-Polecenie "python" "Zainstaluj Python 3.11-3.14 (64-bit) i dodaj do PATH."

    if (-not (Get-Command "ffmpeg" -ErrorAction SilentlyContinue) -or -not (Get-Command "ffprobe" -ErrorAction SilentlyContinue)) {
        if (Get-Command "winget" -ErrorAction SilentlyContinue) {
            Write-Host "Brak ffmpeg/ffprobe - instalowanie Gyan.FFmpeg przez winget..."
            winget install --id Gyan.FFmpeg -e --accept-source-agreements --accept-package-agreements
            Odswiez-Path
        }
    }

    Sprawdz-Polecenie "ffmpeg" "Zainstaluj pelna wersje FFmpeg (z librubberband) i dodaj do PATH."
    Sprawdz-Polecenie "ffprobe" "Zainstaluj FFmpeg (ffprobe) i dodaj do PATH."

    if (-not (Get-Command "gcc" -ErrorAction SilentlyContinue) -and -not (Test-Path "C:\msys64\ucrt64\bin\gcc.exe")) {
        Write-Warning "Nie znaleziono gcc (MSYS2 UCRT64). Do kompilacji brokera zainstaluj MSYS2 (np. winget install MSYS2.MSYS2) i: pacman -S mingw-w64-ucrt-x86_64-gcc"
    }

    Write-Host "[2/6] Tworzenie srodowiska .venv..."
    if (-not (Test-Path ".venv\Scripts\python.exe")) {
        Uruchom-Krok "Tworzenie .venv" { python -m venv .venv }
    }

    $py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
    Uruchom-Krok "Aktualizacja pip" { & $py -m pip install --upgrade pip }

    Write-Host "[3/6] Instalacja zaleznosci aplikacji i modeli AI..."
    Uruchom-Krok "Instalacja requirements-dev.txt" { & $py -m pip install -r requirements-dev.txt }
    Uruchom-Krok "Instalacja paczek AI" { & $py -m pip install opencv-python insightface faster-whisper spacy }
    Uruchom-Krok "Instalacja rapidocr_onnxruntime" { & $py -m pip install --no-deps rapidocr_onnxruntime pyclipper shapely PyYAML six }
    Uruchom-Krok "Pobieranie modelu spaCy pl_core_news_lg" { & $py -m spacy download pl_core_news_lg }

    Write-Host "[4/6] Konfiguracja DirectML (akceleracja GPU dla twarzy i OCR)..."
    & $py -m pip uninstall -y onnxruntime onnxruntime-directml | Out-Null
    $global:LASTEXITCODE = 0
    Uruchom-Krok "Instalacja onnxruntime-directml" { & $py -m pip install onnxruntime-directml }
    Uruchom-Krok "Weryfikacja DmlExecutionProvider" {
        & $py -c "import onnxruntime as ort; p = ort.get_available_providers(); print('ONNX Runtime providers:', p); assert 'DmlExecutionProvider' in p"
    }

    Write-Host "[5/6] Przygotowanie whisper.cpp Vulkan (jesli brak CUDA)..."
    try {
        Uruchom-Krok "Przygotowanie Vulkan" {
            & $py -c "from chillicenzo.potoki.audio.whisper_vulkan import przygotuj_vulkan_jesli_potrzeba; ok = przygotuj_vulkan_jesli_potrzeba(postep=print); print('Vulkan gotowy:', ok)"
        }
    } catch {
        Write-Warning "Nie udalo sie pobrac whisper.cpp Vulkan teraz ($_). Aplikacja sprobuje ponownie przy pierwszym starcie albo uzyje CPU/CUDA."
    }

    Write-Host ""
    Write-Host "[6/6] Gotowe! Uruchom aplikacje poleceniem:"
    Write-Host "  .\.venv\Scripts\python.exe app.py" -ForegroundColor Green
} catch {
    Write-Host ""
    Write-Host "[BLAD] $_" -ForegroundColor Red
    exit 1
}
