# ChilliCenzo

System cenzury danych w materiałach wideo: rozmazuje twarze i tekst w kadrze, moduluje głosy
i wycisza wypowiedziane dane osobowe. Aplikacja desktopowa w Pythonie i PySide6.

## Wymagania

- Python 3.11 lub nowszy
- FFmpeg (programy `ffmpeg` i `ffprobe` w zmiennej PATH), np. z https://www.gyan.dev/ffmpeg/builds/

## Instalacja

### Szybka instalacja i uruchomienie (Windows — 1 krok)

- **Dwuklik:** uruchom `ChilliCenzo.exe` (bez okna konsoli; przy pierwszym uruchomieniu pyta o zgodę i instaluje wszystko)
- **CMD:** uruchom `uruchom.bat`
- **Git Bash:** uruchom `./uruchom.sh`
- **Sama instalacja w PowerShell:** `.\instaluj.ps1`

Python i gcc nie są wymagane: gdy w systemie nie ma Pythona `3.11–3.14`, instalator pobiera przenośnego
(oficjalna paczka NuGet, do `narzedzia/python/`, bez zmian w systemie), a programy brokera są dołączone
jako gotowe pliki w `chillicenzo/potoki/broker/bin/`.

`ChilliCenzo.exe` musi leżeć w folderze programu (obok `app.py`). Błędy startu aplikacji zapisuje do
`logi/uruchomienie.log`. Po zmianie `skrypty/uruchamiacz.c` albo źródeł brokera przebuduj pliki exe
poleceniem `python skrypty\zbuduj_exe.py` (do tego potrzebny jest gcc z MSYS2).

Przy pierwszym uruchomieniu skrypt sam utworzy `.venv`, w razie potrzeby doinstaluje `Gyan.FFmpeg` przez `winget`, zainstaluje zależności razem z `onnxruntime-directml`, pobierze modele spaCy `pl_core_news_lg` i `en_core_web_md` (mowa po polsku i po angielsku) oraz przygotuje `whisper.cpp` (Vulkan), po czym otworzy aplikację. Aplikacja sprawdza i pobiera binarki Vulkan również automatycznie w tle przy starcie `app.py` (jeśli nie wykryje CUDA).

### Instalacja ręczna

```bash
py -3.11 -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
```

Modele do przetwarzania (twarze, tekst, mowa):

```bash
pip install opencv-python insightface faster-whisper spacy
pip install --no-deps rapidocr_onnxruntime pyclipper shapely PyYAML six
python -m spacy download pl_core_news_lg
python -m spacy download en_core_web_md
```

Broker (programy w C) jest dołączony jako gotowe pliki exe. Po zmianie źródeł kompiluje się sam przy starcie
aplikacji, do tego potrzebny jest gcc z [MSYS2](https://www.msys2.org/)
(`pacman -S mingw-w64-ucrt-x86_64-gcc`, w PATH albo w `C:\msys64\ucrt64\bin`).

InsightFace i faster-whisper ciągną ze sobą zwykły `onnxruntime`, który nadpisuje wersję na kartę
graficzną, więc po instalacji trzeba go podmienić (i powtórzyć to po każdej instalacji tych paczek):

```bash
pip uninstall -y onnxruntime onnxruntime-directml
pip install onnxruntime-directml
```

Sprawdzenie: `python -c "import onnxruntime; print(onnxruntime.get_available_providers())"`
powinno pokazać `DmlExecutionProvider`.

Na komputerze z kartą **AMD lub Intel** (albo NVIDIA bez CUDA) mowa działa na GPU przez **Vulkan (`whisper.cpp`)** — pobierany automatycznie przy pierwszym uruchomieniu `app.py` (albo ręcznie przez `python skrypty\pobierz_whisper_vulkan.py --model small` do `narzedzia/whisper-vulkan/`).

Na komputerze z kartą NVIDIA rozpoznawanie mowy może liczyć przez CUDA (najwyższa szybkość na NVIDIA). Potrzebne są biblioteki CUDA (ok. 1 GB):

```bash
pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
```

Bez nich (albo bez karty NVIDIA) mowa jest rozpoznawana na procesorze, w logach widać, gdzie liczy.

Modele twarzy (wykrywanie: RetinaFace, ok. 12,5 MB; rozpoznawanie: buffalo_l, ok. 280 MB) pobierają się same przy pierwszym przetwarzaniu do `~/.insightface`,
a model mowy (Whisper small, ok. 480 MB) do `~/.cache/huggingface`. Do zmiany głosu ffmpeg musi
mieć filtr `rubberband` (jest w pełnych buildach, np. gyan.dev).

## Uruchomienie

```bash
python app.py
```

## Testy

```bash
python -m pytest
```

Testy, które potrzebują FFmpeg, są pomijane, jeśli nie ma go w PATH.

## Struktura

```
app.py              # start aplikacji
chillicenzo/
  kontrakty.py      # wspólne typy danych i interfejsy modułów
  atrapy.py         # atrapy zgodne z kontraktami, do pracy równoległej
  gui/              # okna PySide6
  uslugi/           # logowanie, role, menedżer zadań, statystyki
  dane/             # baza, szyfrowany magazyn, retencja
  potoki/
    ffmpeg.py       # odczyt, dekodowanie, kodowanie
    wideo/          # twarze i śledzenie, tekst i tablice
    audio/          # transkrypcja, dane osobowe, głos
  pomiary/          # skrypty skuteczności
testy/
```

## Zasady pracy

- Gałąź na zadanie, PR do `main`, przegląd robi inna osoba niż autor.
- Zmiana w `kontrakty.py` wymaga zgody obu pozostałych osób.
- Żadne nagrania, zdjęcia ani próbki głosu nie trafiają do repozytorium.
