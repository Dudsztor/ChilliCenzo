# obsluga magazynu z filmami

import json
import shutil
import subprocess
import uuid
from datetime import datetime
from pathlib import Path

# wymagania z DIW
DOZWOLONE_ROZSZERZENIA = [".mp4", ".mov"]
DOZWOLONE_KODEKI = {"h264": "H.264", "hevc": "H.265"}  # nazwa z ffprobe -> ladna nazwa
MAKS_DLUGOSC_SEKUNDY = 1800

# folder magazyn obok programu
FOLDER_MAGAZYNU = Path(__file__).parent / "magazyn"


# wlasny blad, jak film sie nie nadaje
class BladFilmu(Exception):
    pass


# odczytanie informacji o filmie
def odczytaj_film(sciezka):
    # pytamy ffprobe o kodek, rozdzielczosc i dlugosc
    wynik = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=codec_name,width,height:format=duration",
         "-of", "json", str(sciezka)],
        capture_output=True, text=True,
    )

    # ffprobe sie wywalil = plik to nie film albo jest uszkodzony
    if wynik.returncode != 0:
        raise BladFilmu("Nie udało się odczytać pliku. Może to nie jest film?")

    # ffprobe zwraca jsona, zamieniamy go na slownik
    dane = json.loads(wynik.stdout)

    # brak sciezki wideo = np. sam dzwiek
    if not dane.get("streams"):
        raise BladFilmu("Plik nie zawiera obrazu.")

    # bierzemy tylko to co nas interesuje
    obraz = dane["streams"][0]
    return {
        "kodek": obraz["codec_name"],
        "szerokosc": obraz["width"],
        "wysokosc": obraz["height"],
        "dlugosc": float(dane["format"]["duration"]),
    }


# sprawdzenie czy film spelnia wymagania
def sprawdz_film(sciezka):
    sciezka = Path(sciezka)

    # sprawdzamy rozszerzenie
    if sciezka.suffix.lower() not in DOZWOLONE_ROZSZERZENIA:
        raise BladFilmu("Dozwolone są tylko pliki MP4 i MOV.")

    info = odczytaj_film(sciezka)

    # sprawdzamy kodek
    if info["kodek"] not in DOZWOLONE_KODEKI:
        raise BladFilmu("Dozwolone są tylko kodeki H.264 i H.265.")

    # sprawdzamy dlugosc
    if info["dlugosc"] > MAKS_DLUGOSC_SEKUNDY:
        raise BladFilmu("Film jest dłuższy niż 30 minut.")

    return info


# wczytanie listy filmow z pliku
def wczytaj_liste(folder=FOLDER_MAGAZYNU):
    plik = Path(folder) / "filmy.json"

    # jak nie ma pliku to nie ma jeszcze filmow
    if not plik.exists():
        return []
    return json.loads(plik.read_text(encoding="utf-8"))


# zapisanie listy filmow do pliku
def zapisz_liste(filmy, folder=FOLDER_MAGAZYNU):
    plik = Path(folder) / "filmy.json"
    # ensure_ascii=False zeby polskie znaki byly normalne w pliku
    plik.write_text(json.dumps(filmy, ensure_ascii=False, indent=2), encoding="utf-8")


# wgrywanie filmu
def wgraj_film(sciezka, folder=FOLDER_MAGAZYNU):
    sciezka = Path(sciezka)
    folder = Path(folder)

    # najpierw sprawdzamy czy film jest ok
    info = sprawdz_film(sciezka)

    # tworzymy folder jak go nie ma
    folder.mkdir(parents=True, exist_ok=True)

    # losowa nazwa, zeby dwa filmy o tej samej nazwie sie nie nadpisaly
    nowa_nazwa = uuid.uuid4().hex + sciezka.suffix.lower()

    # kopiujemy film do magazynu (oryginal zostaje tam gdzie byl)
    shutil.copy(sciezka, folder / nowa_nazwa)

    # dane filmu ktore zapisujemy na liscie
    film = {
        "nazwa": sciezka.name,
        "plik": nowa_nazwa,
        "dlugosc": round(info["dlugosc"]),
        "rozdzielczosc": f"{info['szerokosc']}x{info['wysokosc']}",
        "kodek": DOZWOLONE_KODEKI[info["kodek"]],
        "dodano": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }

    # dopisujemy film do listy i zapisujemy
    filmy = wczytaj_liste(folder)
    filmy.append(film)
    zapisz_liste(filmy, folder)
    return film


# usuwanie filmu
def usun_film(nazwa_pliku, folder=FOLDER_MAGAZYNU):
    folder = Path(folder)

    # usuwamy plik z dysku
    (folder / nazwa_pliku).unlink(missing_ok=True)

    # zostawiamy na liscie wszystkie filmy oprocz usunietego
    filmy = [f for f in wczytaj_liste(folder) if f["plik"] != nazwa_pliku]
    zapisz_liste(filmy, folder)
