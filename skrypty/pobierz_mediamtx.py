"""Pobieranie MediaMTX (lokalny serwer RTSP dla trybu na zywo) do ChilliCenzo/narzedzia/mediamtx/.

Wersja i suma SHA-256 sa przypiete w chillicenzo/potoki/serwer_rtsp.py.

Uzycie z linii polecen:
    python skrypty/pobierz_mediamtx.py
"""

from pathlib import Path
import sys

FOLDER_PROJEKTU = Path(__file__).resolve().parents[1]
if str(FOLDER_PROJEKTU) not in sys.path:
    sys.path.insert(0, str(FOLDER_PROJEKTU))

from chillicenzo.potoki.serwer_rtsp import zapewnij_mediamtx


def main():
    program = zapewnij_mediamtx(postep=lambda tekst: print(tekst, flush=True))
    print(f"Gotowe: {program}")


if __name__ == "__main__":
    main()
