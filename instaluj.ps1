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
    # przenosny Python pobrany wczesniej przez Pobierz-Python
    if (Test-Path $PythonPrzenosny) { $kandydaci += , @($PythonPrzenosny) }
    foreach ($k in $kandydaci) {
        if (Test-PythonWindows $k) { return , $k }
    }
    return $null
}

# Przenosny Python (oficjalna paczka NuGet od Python Software Foundation) do narzedzia\python.
# Nie instaluje sie w systemie: nie zmienia PATH ani rejestru. Wersja i suma SHA-512 sa przypiete.
$PythonWersja = "3.12.10"
$PythonUrl = "https://api.nuget.org/v3-flatcontainer/python/$PythonWersja/python.$PythonWersja.nupkg"
$PythonSha512 = "BBDA4DCF688A94211B62D50968A91B38F305D0B8D1ECD90269F74A86F8A0A4FCEBB7CA162A0753A47691EB3DF0C964009BD3D8194C6FD19AFAE8D5FD01E1CC0F"
$FolderPythona = Join-Path $PSScriptRoot "narzedzia\python"
$PythonPrzenosny = Join-Path $FolderPythona "tools\python.exe"

function Pobierz-Python {
    $paczka = Join-Path $env:TEMP "chillicenzo-python-$PythonWersja.zip"
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $staryPostep = $ProgressPreference
    $ProgressPreference = "SilentlyContinue"   # pasek postepu w PowerShell 5.1 spowalnia pobieranie wielokrotnie
    try {
        Invoke-WebRequest -Uri $PythonUrl -OutFile $paczka -UseBasicParsing
        $suma = (Get-FileHash -Path $paczka -Algorithm SHA512).Hash
        if ($suma -ne $PythonSha512) {
            throw "Pobrana paczka Pythona ma inna sume SHA-512 niz oczekiwana. Przerwano."
        }
        if (Test-Path $FolderPythona) { Remove-Item -Recurse -Force $FolderPythona }
        New-Item -ItemType Directory -Force $FolderPythona | Out-Null
        Expand-Archive -Path $paczka -DestinationPath $FolderPythona -Force
    } finally {
        $ProgressPreference = $staryPostep
        Remove-Item -Force $paczka -ErrorAction SilentlyContinue
    }
    if (-not (Test-PythonWindows @($PythonPrzenosny))) {
        throw "Pobrany Python nie uruchamia sie ($PythonPrzenosny)."
    }
}

try {
    Write-Host "[1/6] Sprawdzanie narzedzi systemowych..."
    $pythonBazowy = Znajdz-Python
    if (-not $pythonBazowy) {
        Write-Host "Brak Pythona 3.11-3.14 w systemie - pobieranie przenosnego Pythona $PythonWersja (ok. 14 MB) do narzedzia\python..."
        try {
            Pobierz-Python
        } catch {
            throw "Nie znaleziono Pythona 3.11-3.14 i nie udalo sie pobrac przenosnego ($_). Zainstaluj Pythona z python.org i uruchom ponownie."
        }
        $pythonBazowy = @($PythonPrzenosny)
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

    # gcc jest potrzebny tylko wtedy, gdy nie ma gotowych programow brokera (albo zmieniono ich zrodla)
    $brakProgramow = @("broker", "producent", "cenzor", "wyjscie") | Where-Object {
        -not (Test-Path (Join-Path $PSScriptRoot "chillicenzo\potoki\broker\bin\$_.exe"))
    }
    if ($brakProgramow -and -not (Get-Command "gcc" -ErrorAction SilentlyContinue) -and -not (Test-Path "C:\msys64\ucrt64\bin\gcc.exe")) {
        Write-Warning "Brak gotowych programow brokera i nie znaleziono gcc (MSYS2 UCRT64). Do kompilacji brokera zainstaluj MSYS2 (np. winget install MSYS2.MSYS2) i: pacman -S mingw-w64-ucrt-x86_64-gcc"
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
