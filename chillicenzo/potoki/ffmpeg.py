# obsluga ffmpeg i ffprobe
# na razie tylko odczyt informacji o filmie, w Etapie 2 dojdzie dekodowanie i kodowanie

import json
import subprocess

# po tylu sekundach uznajemy ze ffprobe sie zawiesil
LIMIT_CZASU = 60


# wlasny blad, jak film sie nie nadaje
class BladFilmu(Exception):
    pass


# zamiana tekstu na liczbe, bo ffprobe czasem zwraca "N/A" albo nic
def na_liczbe(tekst):
    try:
        return float(tekst)
    except (TypeError, ValueError):
        return None


# odczytanie informacji o filmie
def odczytaj_film(sciezka):
    # pytamy ffprobe o kodek, rozdzielczosc i dlugosc
    try:
        wynik = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name,width,height,duration:format=duration",
             "-of", "json", str(sciezka)],
            capture_output=True, text=True, timeout=LIMIT_CZASU,
        )
    except FileNotFoundError:
        # nie ma ffprobe na komputerze albo nie ma go w PATH
        raise BladFilmu("Nie znaleziono programu ffprobe. Zainstaluj FFmpeg i dodaj go do PATH.")
    except subprocess.TimeoutExpired:
        # ffprobe sie zawiesil, pewnie przez uszkodzony plik
        raise BladFilmu("Odczyt pliku trwał zbyt długo. Plik może być uszkodzony.")

    # ffprobe sie wywalil = plik to nie film albo jest uszkodzony
    if wynik.returncode != 0:
        raise BladFilmu("Nie udało się odczytać pliku. Może to nie jest film?")

    # ffprobe zwraca jsona, zamieniamy go na slownik
    try:
        dane = json.loads(wynik.stdout)
    except json.JSONDecodeError:
        raise BladFilmu("Nie udało się odczytać informacji o filmie.")

    # brak sciezki wideo = np. sam dzwiek
    if not dane.get("streams"):
        raise BladFilmu("Plik nie zawiera obrazu.")

    obraz = dane["streams"][0]

    # dlugosc bierzemy z kontenera, a jak jej tam nie ma to ze sciezki wideo
    dlugosc = na_liczbe(dane.get("format", {}).get("duration"))
    if dlugosc is None:
        dlugosc = na_liczbe(obraz.get("duration"))
    if dlugosc is None:
        raise BladFilmu("Nie udało się ustalić długości filmu. Plik może być uszkodzony.")

    # bez rozdzielczosci tez nic nie zrobimy
    if not obraz.get("width") or not obraz.get("height"):
        raise BladFilmu("Nie udało się ustalić rozdzielczości filmu.")

    # bierzemy tylko to co nas interesuje
    return {
        "kodek": obraz.get("codec_name", ""),
        "szerokosc": int(obraz["width"]),
        "wysokosc": int(obraz["height"]),
        "dlugosc": dlugosc,
    }
