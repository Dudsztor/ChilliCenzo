"""Pobieranie binarek whisper.cpp (Vulkan) i modelu GGML do ChilliCenzo/narzedzia/whisper-vulkan/.

Uzycie z linii polecen:
    python skrypty/pobierz_whisper_vulkan.py --model small
"""

import argparse
import io
import json
import os
from pathlib import Path
import subprocess
import urllib.request
import zipfile

FOLDER_PROJEKTU = Path(__file__).resolve().parents[1]
DOMYSLNY_FOLDER = FOLDER_PROJEKTU / "narzedzia" / "whisper-vulkan"

WYMAGANE_PLIKI_WHISPER = {
    "whisper-server.exe",
    "whisper.dll",
    "ggml.dll",
    "ggml-base.dll",
    "ggml-cpu-x64.dll",
    "ggml-cpu-haswell.dll",
    "ggml-cpu-alderlake.dll",
    "ggml-cpu-icelake.dll",
}

NAGLOWKI = {"User-Agent": "ChilliCenzo"}


def _pobierz_json(url: str):
    req = urllib.request.Request(url, headers=NAGLOWKI)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _znajdz_asset_github(repo: str, predykat) -> str:
    wydania = _pobierz_json(f"https://api.github.com/repos/{repo}/releases?per_page=10")
    for wydanie in wydania:
        for asset in wydanie.get("assets", []):
            if predykat(asset.get("name", "")):
                return asset["browser_download_url"]
    raise RuntimeError(f"Nie znaleziono paczki Windows w wydaniach {repo}.")


def _pobierz_bajty(url: str, postep=None, opis: str = "") -> bytes:
    if postep:
        postep(opis)
    req = urllib.request.Request(url, headers=NAGLOWKI)
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def _pobierz_do_pliku(url: str, cel: Path, postep=None, opis: str = "") -> None:
    if postep:
        postep(opis)
    tymczasowy = cel.with_suffix(cel.suffix + ".part")
    req = urllib.request.Request(url, headers=NAGLOWKI)
    with urllib.request.urlopen(req, timeout=180) as resp, open(tymczasowy, "wb") as wyj:
        while True:
            blok = resp.read(1 << 20)
            if not blok:
                break
            wyj.write(blok)
    os.replace(tymczasowy, cel)


def zapewnij_whisper_vulkan(
    model_name: str = "small",
    folder: Path | None = None,
    postep=None,
    nadpisz: bool = False,
) -> tuple[Path, Path]:
    """Pobiera whisper-server.exe + ggml-vulkan.dll + ggml-<model_name>.bin jesli ich brak.

    Zwraca (sciezka_serwera, sciezka_modelu).
    """
    cel = Path(folder) if folder is not None else DOMYSLNY_FOLDER
    cel.mkdir(parents=True, exist_ok=True)

    serwer = cel / "whisper-server.exe"
    vulkan_dll = cel / "ggml-vulkan.dll"
    model = cel / f"ggml-{model_name}.bin"

    if nadpisz or not serwer.exists() or not (cel / "whisper.dll").exists():
        url_whisper = _znajdz_asset_github(
            "ggml-org/whisper.cpp",
            lambda nazwa: nazwa == "whisper-bin-x64.zip",
        )
        dane = _pobierz_bajty(url_whisper, postep, f"Pobieranie whisper-server.exe ({url_whisper})...")
        with zipfile.ZipFile(io.BytesIO(dane)) as arch:
            for pozycja in arch.namelist():
                if pozycja.endswith("/"):
                    continue
                nazwa = os.path.basename(pozycja)
                if nazwa in WYMAGANE_PLIKI_WHISPER:
                    with open(cel / nazwa, "wb") as wyj:
                        wyj.write(arch.read(pozycja))

    if nadpisz or not vulkan_dll.exists():
        url_vulkan = _znajdz_asset_github(
            "ggml-org/llama.cpp",
            lambda nazwa: "win-vulkan-x64.zip" in nazwa.lower(),
        )
        dane = _pobierz_bajty(url_vulkan, postep, f"Pobieranie ggml-vulkan.dll ({url_vulkan})...")
        with zipfile.ZipFile(io.BytesIO(dane)) as arch:
            for pozycja in arch.namelist():
                if os.path.basename(pozycja) == "ggml-vulkan.dll":
                    with open(vulkan_dll, "wb") as wyj:
                        wyj.write(arch.read(pozycja))
                    break

    if nadpisz or not model.exists():
        url_model = f"https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-{model_name}.bin"
        _pobierz_do_pliku(url_model, model, postep, f"Pobieranie modelu ggml-{model_name}.bin...")

    if not serwer.exists() or not vulkan_dll.exists() or not model.exists():
        raise RuntimeError("Nie udalo sie przygotowac kompletu plikow whisper.cpp Vulkan.")

    wynik = subprocess.run([str(serwer), "--help"], capture_output=True, text=True, timeout=15)
    if wynik.returncode != 0 or "ggml_vulkan" not in (wynik.stdout + wynik.stderr):
        raise RuntimeError("whisper-server.exe nie zaladowal backendu Vulkan.")

    return serwer, model


def main():
    parser = argparse.ArgumentParser(description="Pobierz whisper.cpp (Vulkan) i model GGML.")
    parser.add_argument("--model", default="small", help="Nazwa modelu GGML (domyslnie: small)")
    parser.add_argument("--folder", type=Path, default=DOMYSLNY_FOLDER)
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
