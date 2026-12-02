# lista reporterow (osob z mikrofonem, ktorych nie rozmazujemy)
# kazdy reporter ma nazwe i od 1 do MAKS_ZDJEC_REPORTERA zdjec twarzy
# tak jak filmy: lista i zdjecia sa zaszyfrowane AES-256 (szyfrowanie.py)

import shutil
import uuid
from pathlib import Path

from chillicenzo.dane import szyfrowanie
from chillicenzo.dane.magazyn import FOLDER_MAGAZYNU, BladMagazynu
from chillicenzo.kontrakty import MAKS_ZDJEC_REPORTERA

NAZWA_LISTY = "reporterzy.json"
# jfif i jpe to tez JPEG, np. Windows tak zapisuje zdjecia z przegladarki
ROZSZERZENIA_ZDJEC = [".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".bmp", ".webp"]


# wczytanie listy reporterow
def wczytaj_reporterow(folder=FOLDER_MAGAZYNU):
    plik = Path(folder) / NAZWA_LISTY
    if not plik.exists():
        return []
    try:
        reporterzy = szyfrowanie.wczytaj_json(plik)
    except (OSError, ValueError, szyfrowanie.BladSzyfrowania) as blad:
        raise BladMagazynu(f"Lista reporterów ({plik}) jest uszkodzona: {blad}")
    if not isinstance(reporterzy, list):
        raise BladMagazynu(f"Lista reporterów ({plik}) ma zły format.")
    return reporterzy


# zapis listy, tak samo jak w magazynie: zaszyfrowana, najpierw plik tymczasowy, potem podmiana
def zapisz_reporterow(reporterzy, folder=FOLDER_MAGAZYNU):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    szyfrowanie.zapisz_json(folder / NAZWA_LISTY, reporterzy)


# dodanie reportera: kopiujemy jego pliki do magazynu
def dodaj_reportera(nazwa, pliki, folder=FOLDER_MAGAZYNU):
    folder = Path(folder)
    nazwa = nazwa.strip()

    # sprawdzamy dane
    if not nazwa:
        raise BladMagazynu("Wpisz nazwę reportera.")
    if len(pliki) < 1 or len(pliki) > MAKS_ZDJEC_REPORTERA:
        raise BladMagazynu(f"Reporter musi mieć od 1 do {MAKS_ZDJEC_REPORTERA} zdjęć.")
    for plik in pliki:
        if Path(plik).suffix.lower() not in ROZSZERZENIA_ZDJEC:
            raise BladMagazynu(f"Plik {Path(plik).name} nie jest zdjęciem (JPG, PNG, BMP, WEBP).")

    reporterzy = wczytaj_reporterow(folder)
    for reporter in reporterzy:
        if reporter["nazwa"].lower() == nazwa.lower():
            raise BladMagazynu(f"Reporter „{nazwa}” już jest na liście.")

    # kazdy reporter ma swoj folder, pliki dostaja losowe nazwy
    id_reportera = uuid.uuid4().hex
    folder_reportera = folder / "reporterzy" / id_reportera
    skopiowane = []
    try:
        folder_reportera.mkdir(parents=True, exist_ok=True)
        for plik in pliki:
            nowa_nazwa = uuid.uuid4().hex + Path(plik).suffix.lower()
            # zdjecie twarzy to dane osobowe, wiec od razu szyfrujemy
            szyfrowanie.zaszyfruj_plik(plik, folder_reportera / nowa_nazwa)
            skopiowane.append("reporterzy/" + id_reportera + "/" + nowa_nazwa)
    except (OSError, szyfrowanie.BladSzyfrowania) as blad:
        shutil.rmtree(folder_reportera, ignore_errors=True)
        raise BladMagazynu(f"Nie udało się skopiować plików reportera: {blad}")

    reporter = {"id": id_reportera, "nazwa": nazwa, "pliki": skopiowane}
    reporterzy.append(reporter)
    zapisz_reporterow(reporterzy, folder)
    return reporter


# usuniecie reportera razem z jego plikami
def usun_reportera(id_reportera, folder=FOLDER_MAGAZYNU):
    folder = Path(folder)
    reporterzy = [r for r in wczytaj_reporterow(folder) if r["id"] != id_reportera]
    shutil.rmtree(folder / "reporterzy" / id_reportera, ignore_errors=True)
    zapisz_reporterow(reporterzy, folder)


# pelne sciezki do (zaszyfrowanych) plikow reportera, przed policzeniem wektora odszyfrowujemy je w zadania.py
def pliki_reportera(reporter, folder=FOLDER_MAGAZYNU):
    return [str(Path(folder) / plik) for plik in reporter["pliki"]]


# zaszyfrowanie zdjec i listy sprzed szyfrowania (na starcie programu)
def zaszyfruj_stare_pliki(folder=FOLDER_MAGAZYNU):
    folder = Path(folder)
    folder_zdjec = folder / "reporterzy"
    if folder_zdjec.exists():
        for plik in list(folder_zdjec.rglob("*")):
            if plik.is_file() and not szyfrowanie.czy_zaszyfrowany(plik):
                szyfrowanie.zaszyfruj_w_miejscu(plik)
    lista = folder / NAZWA_LISTY
    if lista.exists() and not szyfrowanie.czy_zaszyfrowany(lista):
        zapisz_reporterow(wczytaj_reporterow(folder), folder)
