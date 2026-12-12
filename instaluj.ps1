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

function Test-PythonWindows([string[]]$kandydat) {
    # Zwraca $true tylko dla natywnego Pythona Windows 3.11-3.14 (nie MSYS2/Cygwin,
    # ktore tworza venv w ukladzie bin/ zamiast Scripts/).
    $exe = $kandydat[0]
    $argumenty = @($kandydat | Select-Object -Skip 1)
    try {
        $wynik = & $exe @argumenty -c "import sys, sysconfig; print(sysconfig.get_platform(), sys.version_info[0], sys.version_info[1])" 2>$null
    } catch {
        return $false
    }
    if ($LASTEXITCODE -ne 0 -or -not $wynik) { return $false }
    $czesci = "$wynik".Trim().Split(" ")
    if ($czesci.Count -lt 3) { return $false }
    if (-not $czesci[0].StartsWith("win")) { return $false }
    return ([int]$czesci[1] -eq 3 -and [int]$czesci[2] -ge 11 -and [int]$czesci[2] -le 14)
}

function Znajdz-Python {
    $kandydaci = @()
    if (Get-Command "py" -ErrorAction SilentlyContinue) {
        foreach ($wersja in "3.12", "3.13", "3.11", "3.14") { $kandydaci += , @("py", "-$wersja") }
    }
    foreach ($cmd in Get-Command "python" -All -ErrorAction SilentlyContinue) {
        $kandydaci += , @($cmd.Source)
    }
    foreach ($k in $kandydaci) {
        if (Test-PythonWindows $k) { return , $k }
    }
    return $null
}

try {
    Write-Host "[1/6] Sprawdzanie narzedzi systemowych..."
    $pythonBazowy = Znajdz-Python
    if (-not $pythonBazowy) {
        throw "Nie znaleziono natywnego Pythona Windows 3.11-3.14 (64-bit). Python z MSYS2/Cygwin nie jest obslugiwany. Zainstaluj Pythona z python.org lub Microsoft Store."
    }
    Write-Host "Uzywany Python: $($pythonBazowy -join ' ')"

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
    $py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path $py)) {
        if (Test-Path ".venv") {
            Write-Host "Usuwanie niepelnego/niezgodnego .venv..."
            Remove-Item -Recurse -Force ".venv"
        }
        $exe = $pythonBazowy[0]
        $argumenty = @($pythonBazowy | Select-Object -Skip 1)
        Uruchom-Krok "Tworzenie .venv" { & $exe @argumenty -m venv .venv }
        if (-not (Test-Path $py)) {
            throw "Po utworzeniu .venv brak pliku $py."
        }
    }

    Uruchom-Krok "Aktualizacja pip" { & $py -m pip install --upgrade pip }

    Write-Host "[3/6] Instalacja zaleznosci aplikacji i modeli AI..."
    Uruchom-Krok "Instalacja requirements-dev.txt" { & $py -m pip install -r requirements-dev.txt }
    Uruchom-Krok "Instalacja paczek AI" { & $py -m pip install opencv-python insightface faster-whisper spacy }
    Uruchom-Krok "Instalacja rapidocr_onnxruntime" { & $py -m pip install --no-deps rapidocr_onnxruntime pyclipper shapely PyYAML six }
    Uruchom-Krok "Pobieranie modelu spaCy pl_core_news_lg" { & $py -m spacy download pl_core_news_lg }
    Uruchom-Krok "Pobieranie modelu spaCy en_core_web_md" { & $py -m spacy download en_core_web_md }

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

    Write-Host "Pobieranie MediaMTX (lokalny serwer RTSP dla trybu na zywo)..."
    try {
        Uruchom-Krok "Pobieranie MediaMTX" { & $py (Join-Path $PSScriptRoot "skrypty\pobierz_mediamtx.py") }
    } catch {
        Write-Warning "Nie udalo sie pobrac MediaMTX teraz ($_). Tryb na zywo zadziala po uruchomieniu: .venv\Scripts\python.exe skrypty\pobierz_mediamtx.py"
    }

    Write-Host ""
    Write-Host "[6/6] Gotowe! Uruchom aplikacje poleceniem:"
    Write-Host "  .\.venv\Scripts\python.exe app.py" -ForegroundColor Green
} catch {
    Write-Host ""
    Write-Host "[BLAD] $_" -ForegroundColor Red
    exit 1
}
