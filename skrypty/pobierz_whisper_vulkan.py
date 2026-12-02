"""Pobieranie binarek whisper.cpp (Vulkan) i modelu GGML do ChilliCenzo/narzedzia/whisper-vulkan/.

Uzycie z linii polecen:
    python skrypty/pobierz_whisper_vulkan.py --model small
"""

import argparse
from pathlib import Path
import sys

FOLDER_PROJEKTU = Path(__file__).resolve().parents[1]
if str(FOLDER_PROJEKTU) not in sys.path:
    sys.path.insert(0, str(FOLDER_PROJEKTU))

from chillicenzo.potoki.audio.whisper_vulkan import DOMYSLNY_FOLDER_VULKAN, zapewnij_whisper_vulkan


def main():
    parser = argparse.ArgumentParser(description="Pobierz whisper.cpp (Vulkan) i model GGML.")
    parser.add_argument("--model", default="small", help="Nazwa modelu GGML (domyslnie: small)")
    parser.add_argument("--folder", type=Path, default=DOMYSLNY_FOLDER_VULKAN)
    parser.add_argument("--nadpisz", action="store_true")
    arg = parser.parse_args()
    serwer, model = zapewnij_whisper_vulkan(
        model_name=arg.model,
        folder=arg.folder,
        postep=lambda msg: print(msg, flush=True),
        nadpisz=arg.nadpisz,
    )
    print(f"Gotowe:\n  serwer: {serwer}\n  model:  {model}")


if __name__ == "__main__":
    main()
