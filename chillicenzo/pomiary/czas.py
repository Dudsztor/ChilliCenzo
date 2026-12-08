# pomiar szybkosci: ile sekund przetwarzania przypada na sekunde filmu (cel: najwyzej 0,8 s przy 1080p)
# python -m chillicenzo.pomiary.czas film1.mp4 [film2.mp4 ...]
# film idzie ta sama droga co w programie (broker, wszystkie modele, domyslne ustawienia zadania),
# czas liczymy razem z wczytaniem modeli; wynik trafia do folderu tymczasowego i jest od razu usuwany

import logging
import sys
import tempfile
import time
from pathlib import Path

from chillicenzo.kontrakty import UstawieniaZadania
from chillicenzo.potoki.broker.uruchom import przetworz_film
from chillicenzo.potoki.ffmpeg import odczytaj_film

# najwyzej tyle sekund przetwarzania na sekunde filmu 1080p
CEL_1080P = 0.8


# zwraca slownik: dlugosc filmu, czas przetwarzania i ich stosunek
def zmierz(film, ustawienia=None):
    info = odczytaj_film(film)
    with tempfile.TemporaryDirectory() as folder:
        start = time.perf_counter()
        statystyki = przetworz_film(film, Path(folder) / "wynik.mp4", ustawienia or UstawieniaZadania())
        czas = time.perf_counter() - start
    return {
        "rozmiar": (info["szerokosc"], info["wysokosc"]),
        "dlugosc": info["dlugosc"],
        "czas": czas,
        "na_sekunde": czas / max(info["dlugosc"], 0.001),
        "statystyki": statystyki,
    }


def main(filmy):
    if not filmy:
        print("Użycie: python -m chillicenzo.pomiary.czas film1.mp4 [film2.mp4 ...]")
        return 1
    for film in filmy:
        wynik = zmierz(film)
        szer, wys = wynik["rozmiar"]
        ocena = ""
        # cel dotyczy filmow 1080p, wieksze (np. 4K) sa tylko dla porownania
        if max(szer, wys) <= 1920:
            ocena = " -> CEL SPEŁNIONY" if wynik["na_sekunde"] <= CEL_1080P else " -> ZA WOLNO"
        print(f"{Path(film).name}: {szer}x{wys}, film {wynik['dlugosc']:.1f} s, przetwarzanie {wynik['czas']:.1f} s, "
              f"{wynik['na_sekunde']:.2f} s na sekundę filmu (cel {CEL_1080P} przy 1080p){ocena}")
        statystyki = wynik["statystyki"]
        print(f"  twarze: {statystyki.get('zamaskowane_twarze')}, klatki z tekstem: {statystyki.get('klatki_z_tekstem')}, "
              f"wyciszenia: {statystyki.get('wyciszenia')}")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    sys.exit(main(sys.argv[1:]))
