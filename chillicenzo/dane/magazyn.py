# obsluga magazynu z filmami
# UWAGA: na razie lista w pliku json i filmy bez szyfrowania,
# w Etapie 1 zamieniamy to na baze SQLite i szyfrowanie AES-256

import json
import os
import shutil
import uuid
from datetime import datetime
from pathlib import Path

from chillicenzo.kontrakty import STATUS_OCZEKUJE
from chillicenzo.potoki.ffmpeg import BladFilmu, odczytaj_film

# wymagania z DIW
DOZWOLONE_ROZSZERZENIA = [".mp4", ".mov"]
DOZWOLONE_KODEKI = {"h264": "H.264", "hevc": "H.265"}  # nazwa z ffprobe -> ladna nazwa
MAKS_DLUGOSC_SEKUNDY = 1800

# folder magazyn w glownym folderze projektu (dwa poziomy wyzej niz ten plik)
FOLDER_MAGAZYNU = Path(__file__).parent.parent.parent / "magazyn"
NAZWA_LISTY = "filmy.json"


# wlasny blad, jak cos jest nie tak z magazynem (np. zepsuta lista albo brak miejsca)
class BladMagazynu(Exception):
    pass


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
    plik = Path(folder) / NAZWA_LISTY

    # jak nie ma pliku to nie ma jeszcze filmow
    if not plik.exists():
        return []

    # jak plik jest zepsuty to zglaszamy blad, zeby go potem nie nadpisac i nie stracic listy
    try:
        filmy = json.loads(plik.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as blad:
        raise BladMagazynu(f"Lista filmów ({plik}) jest uszkodzona: {blad}")

    # w pliku musi byc lista
    if not isinstance(filmy, list):
        raise BladMagazynu(f"Lista filmów ({plik}) ma zły format.")
    return filmy


# zapisanie listy filmow do pliku
def zapisz_liste(filmy, folder=FOLDER_MAGAZYNU):
    plik = Path(folder) / NAZWA_LISTY
    tymczasowy = Path(folder) / (NAZWA_LISTY + ".tmp")

    # najpierw zapisujemy do pliku tymczasowego, a potem podmieniamy
    # dzieki temu jak program sie wywali w trakcie zapisu, to stara lista zostaje cala
    # ensure_ascii=False zeby polskie znaki byly normalne w pliku
    tymczasowy.write_text(json.dumps(filmy, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tymczasowy, plik)


# wgrywanie filmu
def wgraj_film(sciezka, folder=FOLDER_MAGAZYNU):
    sciezka = Path(sciezka)
    folder = Path(folder)

    # najpierw sprawdzamy czy film jest ok
    info = sprawdz_film(sciezka)

    # i czy lista nie jest zepsuta, zanim cokolwiek skopiujemy
    filmy = wczytaj_liste(folder)

    # losowa nazwa, zeby dwa filmy o tej samej nazwie sie nie nadpisaly
    nowa_nazwa = uuid.uuid4().hex + sciezka.suffix.lower()

    # kopiujemy film do magazynu (oryginal zostaje tam gdzie byl)
    try:
        folder.mkdir(parents=True, exist_ok=True)  # tworzymy folder jak go nie ma
        shutil.copy(sciezka, folder / nowa_nazwa)
    except OSError as blad:
        # np. brak miejsca na dysku, usuwamy niedokonczona kopie
        (folder / nowa_nazwa).unlink(missing_ok=True)
        raise BladMagazynu(f"Nie udało się skopiować filmu: {blad}")

    # dane filmu ktore zapisujemy na liscie
    film = {
        "nazwa": sciezka.name,
        "plik": nowa_nazwa,
        "dlugosc": round(info["dlugosc"]),
        "rozdzielczosc": f"{info['szerokosc']}x{info['wysokosc']}",
        "kodek": DOZWOLONE_KODEKI[info["kodek"]],
        "status": STATUS_OCZEKUJE,  # nowy film czeka na przetworzenie
        "dodano": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }

    # dopisujemy film do listy i zapisujemy
    filmy.append(film)
    zapisz_liste(filmy, folder)
    return film


# usuwanie filmu
def usun_film(nazwa_pliku, folder=FOLDER_MAGAZYNU):
    folder = Path(folder)

    # najpierw wczytujemy liste, jak jest zepsuta to nic nie usuwamy
    # zostawiamy na liscie wszystkie filmy oprocz usunietego
    filmy = [f for f in wczytaj_liste(folder) if f["plik"] != nazwa_pliku]

    # usuwamy plik z dysku
    try:
        (folder / nazwa_pliku).unlink(missing_ok=True)
    except OSError as blad:
        raise BladMagazynu(f"Nie udało się usunąć pliku: {blad}")

    zapisz_liste(filmy, folder)
