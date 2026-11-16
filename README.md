# ChilliCenzo

System cenzury danych w materiałach wideo: rozmazuje twarze i tekst w kadrze, moduluje głosy
i wycisza wypowiedziane dane osobowe. Aplikacja desktopowa w Pythonie i PySide6.

## Wymagania

- Python 3.11 lub nowszy
- FFmpeg (programy `ffmpeg` i `ffprobe` w zmiennej PATH), np. z https://www.gyan.dev/ffmpeg/builds/

## Instalacja

```bash
py -3.11 -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
```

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
