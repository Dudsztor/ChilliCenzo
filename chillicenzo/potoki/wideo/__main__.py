# uruchamianie potoku wideo bez okna:
# python -m chillicenzo.potoki.wideo wej.mp4 wyj.mp4 [zdjecia reportera ...]

import sys

from chillicenzo.kontrakty import UstawieniaZadania
from chillicenzo.potoki.wideo.przebieg import przetworz_film
from chillicenzo.potoki.wideo.twarze import wektor_reportera, zrob_silnik

if len(sys.argv) < 3:
    print("Użycie: python -m chillicenzo.potoki.wideo wej.mp4 wyj.mp4 [zdjęcia reportera...]")
    sys.exit(1)

wejscie = sys.argv[1]
wyjscie = sys.argv[2]

silnik = zrob_silnik()
wektor = wektor_reportera(silnik, sys.argv[3:])


# wypisuje procent w jednej linijce
def pokaz_postep(procent):
    print(f"\r{procent}%", end="", flush=True)


wynik = przetworz_film(wejscie, wyjscie, UstawieniaZadania(), silnik, wektor, pokaz_postep)
print(f"\nGotowe: {wynik['klatki']} klatek, rozmazanych twarzy: {wynik['zamaskowane_twarze']}")
