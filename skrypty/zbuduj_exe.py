"""Budowanie ChilliCenzo.exe (uruchamiacz) i gotowych programow brokera do paczki dla uzytkownikow.

Wymaga gcc z MSYS2 (tylko na komputerze, na ktorym przygotowujemy paczke). Po zbudowaniu uzytkownik
nie potrzebuje juz ani gcc, ani zainstalowanego Pythona: wystarczy dwuklik na ChilliCenzo.exe.

Uzycie z linii polecen:
    python skrypty/zbuduj_exe.py
"""

from pathlib import Path
import subprocess
import sys

FOLDER_PROJEKTU = Path(__file__).resolve().parents[1]
if str(FOLDER_PROJEKTU) not in sys.path:
    sys.path.insert(0, str(FOLDER_PROJEKTU))

from chillicenzo.potoki.broker.uruchom import FOLDER_PROGRAMOW, gcc, zbuduj_programy

ZRODLO = FOLDER_PROJEKTU / "skrypty" / "uruchamiacz.c"
PROGRAM = FOLDER_PROJEKTU / "ChilliCenzo.exe"


def main():
    # -static: bez bibliotek MSYS2; -municode: wWinMain; -mwindows: program okienkowy (bez konsoli)
    subprocess.run([gcc(), "-O2", "-static", "-municode", "-mwindows", "-finput-charset=UTF-8",
                    "-Wall", "-o", str(PROGRAM), str(ZRODLO)], check=True)
    print(f"Gotowe: {PROGRAM}")

    zbuduj_programy()
    print(f"Programy brokera: {FOLDER_PROGRAMOW}")


if __name__ == "__main__":
    main()
