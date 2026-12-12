"""Klient lokalnego serwera whisper.cpp (Vulkan) do transkrypcji audio na GPU (AMD / Intel / NVIDIA)."""

import atexit
from collections import deque
import http.client
import io
import json
import logging
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
import wave
import zipfile

import numpy as np

log = logging.getLogger(__name__)

FOLDER_PROJEKTU = Path(__file__).resolve().parents[3]
DOMYSLNY_FOLDER_VULKAN = FOLDER_PROJEKTU / "narzedzia" / "whisper-vulkan"
WZORZEC_URZADZENIA_VULKAN = re.compile(r"ggml_vulkan:\s*(\d+)\s*=\s*([^|]+)\|\s*uma:\s*(\d+)")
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
_NAGLOWKI_HTTP = {"User-Agent": "ChilliCenzo"}
_BLOKADA_POBIERANIA = threading.Lock()


def znajdz_serwer_vulkan() -> Path | None:
    """Zwraca sciezke do whisper-server.exe, jesli jest dostepny lokalnie."""
    kandydaci = []
    env = os.environ.get("CHILLICENZO_WHISPER_VULKAN")
    if env:
        kandydaci.append(Path(env))
    kandydaci.append(DOMYSLNY_FOLDER_VULKAN / "whisper-server.exe")
    z_path = shutil.which("whisper-server")
    if z_path:
        kandydaci.append(Path(z_path))
    for sciezka in kandydaci:
        if sciezka.is_file():
            return sciezka
    return None


def znajdz_model_ggml(model_name: str = "small") -> Path | None:
    """Zwraca sciezke do pliku modelu ggml-<model_name>.bin, jesli istnieje."""
    env = os.environ.get("CHILLICENZO_WHISPER_GGML")
    if env:
        sciezka = Path(env)
        if sciezka.is_file():
            return sciezka
    sciezka = DOMYSLNY_FOLDER_VULKAN / f"ggml-{model_name}.bin"
    return sciezka if sciezka.is_file() else None


def wybierz_urzadzenie_vulkan(wyjscie_pomocy: str, gpu_id: int | None = None) -> int:
    """Wybiera indeks GPU Vulkan: jawne gpu_id/env, a w przeciwnym razie pierwsza dedykowana karte (uma=0)."""
    if gpu_id is not None:
        return max(0, int(gpu_id))
    env = os.environ.get("CHILLICENZO_GPU_ID")
    if env:
        return max(0, int(env))
    urzadzenia = [
        (int(m.group(1)), int(m.group(3)))
        for m in WZORZEC_URZADZENIA_VULKAN.finditer(wyjscie_pomocy)
    ]
    for idx, uma in urzadzenia:
        if uma == 0:
            return idx
    return urzadzenia[0][0] if urzadzenia else 0


def _pcm_na_wav_bajty(pcm: np.ndarray, sample_rate: int = 16000) -> bytes:
    """Pakuje jednokanalowy PCM float32 [-1, 1] do WAV 16-bit w pamieci."""
    probki = np.asarray(pcm, dtype=np.float32)
    if probki.ndim > 1:
        probki = probki.mean(axis=1)
    probki_i16 = np.clip(probki * 32767.0, -32768.0, 32767.0).astype("<i2")
    bufor = io.BytesIO()
    with wave.open(bufor, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(probki_i16.tobytes())
    return bufor.getvalue()


def parsuj_slowa_verbose_json(dane: dict, chunk_offset_sec: float, word_token_cls) -> list:
    """Konwertuje odpowiedz verbose_json z whisper-server na liste WordToken (scalajac podslowa BPE)."""
    slowa = []

    def dodaj_token(tekst: str, t0: float, t1: float) -> None:
        if not tekst or not tekst.strip():
            return
        start = round(float(t0) + chunk_offset_sec, 4)
        end = round(max(float(t1), float(t0)) + chunk_offset_sec, 4)
        # whisper.cpp zwraca podslowa BPE (np. " K", "ow", "als", "ki"): kontynuacja nie ma spacji na poczatku
        if slowa and not tekst[0].isspace():
            poprzednie = slowa[-1]
            slowa[-1] = word_token_cls(
                word=poprzednie.word + tekst,
                start=poprzednie.start,
                end=max(poprzednie.end, end),
            )
        else:
            slowa.append(word_token_cls(word=tekst, start=start, end=end))

    if isinstance(dane.get("words"), list) and dane["words"]:
        for w in dane["words"]:
            dodaj_token(w.get("word", ""), w.get("start", 0.0), w.get("end", 0.0))
        return slowa

    for seg in dane.get("segments") or []:
        seg_words = seg.get("words")
        if isinstance(seg_words, list) and seg_words:
            for w in seg_words:
                dodaj_token(w.get("word", ""), w.get("start", 0.0), w.get("end", 0.0))
            continue

        tekst_seg = (seg.get("text") or "").strip()
        if not tekst_seg:
            continue
        czesci = tekst_seg.split()
        t0 = float(seg.get("start", 0.0))
        t1 = max(t0, float(seg.get("end", t0)))
        krok = (t1 - t0) / max(len(czesci), 1)
        for i, czesc in enumerate(czesci):
            slowa.append(
                word_token_cls(
                    word=" " + czesc,
                    start=round(t0 + i * krok + chunk_offset_sec, 4),
                    end=round(t0 + (i + 1) * krok + chunk_offset_sec, 4),
                )
            )
    return slowa


def srodowisko_vulkan() -> dict:
    """Zmienne srodowiska dla whisper-server.exe bez nakladek Vulkan.

    Nakladki z OBS, Steama i Epica potrafia zawiesic start Vulkana na zawsze
    (serwer nic nie wypisuje i wisi), wtedy mowa szla na procesor zamiast na karte.
    """
    srodowisko = dict(os.environ)
    srodowisko["VK_LOADER_LAYERS_DISABLE"] = "~implicit~"
    return srodowisko


def _wolny_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as gniazdo:
        gniazdo.bind(("127.0.0.1", 0))
        return int(gniazdo.getsockname()[1])


# jezyki mowy, ktore rozpoznajemy (pierwszy = domyslny), i ich nazwy w odpowiedzi whisper-server
JEZYKI = ("pl", "en")
NAZWY_JEZYKOW = {"polish": "pl", "english": "en"}


def jezyk_z_odpowiedzi(dane: dict, poprzedni: str = JEZYKI[0]) -> tuple[str, bool]:
    """Jezyk kawalka wedlug whisper-server: (kod "pl" / "en", czy serwer liczyl wlasnie w tym jezyku).

    Serwer zgaduje jezyk ze wszystkich, ktore zna; jak wybral inny niz nasze dwa, bierzemy lepszy z nich
    (wedlug language_probabilities, a bez nich jezyk poprzedniego kawalka) i kawalek trzeba policzyc jeszcze raz.
    """
    wykryty = str(dane.get("detected_language") or dane.get("language") or "").strip().lower()
    wykryty = NAZWY_JEZYKOW.get(wykryty, wykryty)
    if wykryty in JEZYKI:
        return wykryty, True
    szanse = dane.get("language_probabilities")
    szanse = szanse if isinstance(szanse, dict) else {}
    najlepszy = poprzedni if poprzedni in JEZYKI else JEZYKI[0]
    for jezyk in JEZYKI:
        if float(szanse.get(jezyk) or 0.0) > float(szanse.get(najlepszy) or 0.0):
            najlepszy = jezyk
    return najlepszy, False


class WhisperVulkanClient:
    """Uruchamia whisper-server.exe z Vulkanem i wysyla chunki audio przez HTTP /inference.

    language: "pl", "en" albo "auto" (domyslnie): wtedy serwer sam wybiera jezyk kazdego kawalka,
    a pole `jezyk` mowi, ktory z naszych dwoch wyszedl ostatnio.
    """

    def __init__(
        self,
        sciezka_serwera: Path,
        sciezka_modelu: Path,
        language: str = "auto",
        beam_size: int = 1,
        temperature: float = 0.0,
        gpu_id: int | None = None,
        sample_rate: int = 16000,
    ) -> None:
        self.sciezka_serwera = Path(sciezka_serwera)
        self.sciezka_modelu = Path(sciezka_modelu)
        self.language = language
        self.jezyk = language if language in JEZYKI else JEZYKI[0]
        self.beam_size = max(1, int(beam_size))
        self.temperature = float(temperature)
        self.sample_rate = int(sample_rate)
        self.port = _wolny_port()
        self._proces: subprocess.Popen | None = None
        self._ostatnie_bledy: deque[str] = deque(maxlen=40)
        self._zamkniety = False

        bez_okna = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        start = time.time()
        pomoc = subprocess.run(
            [str(self.sciezka_serwera), "--help"],
            capture_output=True, text=True, timeout=15, creationflags=bez_okna,
            env=srodowisko_vulkan(),
        )
        wyjscie_pomocy = (pomoc.stdout or "") + "\n" + (pomoc.stderr or "")
        if "ggml_vulkan" not in wyjscie_pomocy:
            raise RuntimeError("whisper-server.exe nie wykryl backendu Vulkan (brak ggml-vulkan.dll).")
        czas_pomocy = time.time() - start

        self.device_id = wybierz_urzadzenie_vulkan(wyjscie_pomocy, gpu_id=gpu_id)
        polecenie = [
            str(self.sciezka_serwera),
            "-m", str(self.sciezka_modelu),
            "--host", "127.0.0.1",
            "--port", str(self.port),
            "-l", self.language,
            "-dev", str(self.device_id),
            "-bs", str(self.beam_size),
            "-nf",
            "-sow",
        ]
        self._proces = subprocess.Popen(
            polecenie,
            cwd=str(self.sciezka_serwera.parent),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=bez_okna,
            env=srodowisko_vulkan(),
        )
        # stale oprozniamy stderr, inaczej po kilku zapytaniach zapcha sie bufor 4 KB na Windows
        threading.Thread(
            target=self._odprowadz_stderr,
            args=(self._proces.stderr,),
            name="whisper-vulkan-stderr",
            daemon=True,
        ).start()
        atexit.register(self.zamknij)

        start = time.time()
        try:
            self._czekaj_na_gotowosc(limit_s=30.0)
        except BaseException:
            self.zamknij()
            raise
        # do szukania, czemu start czasem trwa 2 s, a czasem kilkanascie
        log.info("whisper-server: sprawdzenie Vulkana %.1f s, start serwera %.1f s", czas_pomocy, time.time() - start)

    def _odprowadz_stderr(self, potok) -> None:
        if potok is None:
            return
        try:
            for linia in iter(potok.readline, b""):
                tekst = linia.decode("utf-8", errors="replace").rstrip()
                if tekst:
                    self._ostatnie_bledy.append(tekst)
        except OSError:
            pass
        finally:
            try:
                potok.close()
            except OSError:
                pass

    def _czekaj_na_gotowosc(self, limit_s: float = 30.0) -> None:
        koniec = time.monotonic() + limit_s
        while time.monotonic() < koniec:
            if self._proces is not None and self._proces.poll() is not None:
                err = " | ".join(self._ostatnie_bledy)[-300:]
                raise RuntimeError(f"whisper-server.exe zakonczyl sie przed startem: {err}")
            try:
                pol = http.client.HTTPConnection("127.0.0.1", self.port, timeout=1.0)
                pol.request("GET", "/")
                pol.getresponse().read()
                pol.close()
                return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("whisper-server.exe nie odpowiedzial na czas.")

    def transcribe_pcm(self, pcm: np.ndarray, chunk_offset_sec: float = 0.0, word_token_cls=None) -> list:
        """Wysyla chunk PCM do whisper-server (/inference) i zwraca liste WordToken."""
        if word_token_cls is None:
            from chillicenzo.potoki.audio.audio_censor_engine import WordToken
            word_token_cls = WordToken

        if self._proces is None or self._proces.poll() is not None:
            raise RuntimeError("Serwer whisper-server.exe nie dziala.")

        wav_bajty = _pcm_na_wav_bajty(pcm, sample_rate=self.sample_rate)
        if self.language in JEZYKI:
            self.jezyk = self.language
            dane = self._zapytaj(wav_bajty, self.language)
        else:
            dane = self._zapytaj(wav_bajty, "auto")
            self.jezyk, policzony = jezyk_z_odpowiedzi(dane, self.jezyk)
            # serwer wybral jezyk spoza naszych dwoch (zdarza sie na krotkim albo cichym kawalku)
            if not policzony:
                dane = self._zapytaj(wav_bajty, self.jezyk)
        return parsuj_slowa_verbose_json(dane, chunk_offset_sec, word_token_cls)

    def _zapytaj(self, wav_bajty: bytes, jezyk: str) -> dict:
        """Jedno zapytanie /inference w podanym jezyku ("auto" = serwer wybiera sam), zwraca verbose_json."""
        granica = "----ChilliCenzoBoundary7e4b"
        cialo = (
            f"--{granica}\r\n"
            'Content-Disposition: form-data; name="file"; filename="chunk.wav"\r\n'
            "Content-Type: audio/wav\r\n\r\n"
        ).encode("utf-8") + wav_bajty + (
            f"\r\n--{granica}\r\n"
            'Content-Disposition: form-data; name="response_format"\r\n\r\n'
            "verbose_json\r\n"
            f"--{granica}\r\n"
            'Content-Disposition: form-data; name="temperature"\r\n\r\n'
            f"{self.temperature}\r\n"
            f"--{granica}\r\n"
            'Content-Disposition: form-data; name="language"\r\n\r\n'
            f"{jezyk}\r\n"
            f"--{granica}--\r\n"
        ).encode("utf-8")

        pol = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60.0)
        try:
            pol.request(
                "POST",
                "/inference",
                body=cialo,
                headers={"Content-Type": f"multipart/form-data; boundary={granica}"},
            )
            odp = pol.getresponse()
            tresc = odp.read().decode("utf-8", errors="replace")
            if odp.status != 200:
                raise RuntimeError(f"whisper-server zwrocil HTTP {odp.status}: {tresc[:200]}")
        finally:
            pol.close()

        return json.loads(tresc)

    def zamknij(self) -> None:
        if self._zamkniety:
            return
        self._zamkniety = True
        proc = self._proces
        self._proces = None
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
        if proc.stderr is not None:
            try:
                proc.stderr.close()
            except OSError:
                pass


def _pobierz_json(url: str):
    req = urllib.request.Request(url, headers=_NAGLOWKI_HTTP)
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
    req = urllib.request.Request(url, headers=_NAGLOWKI_HTTP)
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def _pobierz_do_pliku(url: str, cel: Path, postep=None, opis: str = "") -> None:
    if postep:
        postep(opis)
    tymczasowy = cel.with_suffix(cel.suffix + ".part")
    req = urllib.request.Request(url, headers=_NAGLOWKI_HTTP)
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

    Zwraca (sciezka_serwera, sciezka_modelu). Bezpieczne przy wywolaniu z wielu watkow.
    """
    with _BLOKADA_POBIERANIA:
        cel = Path(folder) if folder is not None else DOMYSLNY_FOLDER_VULKAN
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

        bez_okna = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        wynik = subprocess.run(
            [str(serwer), "--help"], capture_output=True, text=True, timeout=15, creationflags=bez_okna,
            env=srodowisko_vulkan(),
        )
        if wynik.returncode != 0 or "ggml_vulkan" not in (wynik.stdout + wynik.stderr):
            raise RuntimeError("whisper-server.exe nie zaladowal backendu Vulkan.")

        return serwer, model


def przygotuj_vulkan_jesli_potrzeba(model_name: str | None = None, postep=None) -> bool:
    """Przy pierwszym uruchomieniu na Windows bez CUDA pobiera whisper.cpp Vulkan w tle.

    Zwraca True, jesli Vulkan jest gotowy (juz byl albo wlasnie zostal pobrany).
    """
    if os.name != "nt":
        return False
    backend = os.environ.get("CHILLICENZO_BACKEND_AUDIO", "auto").strip().lower()
    if backend not in ("auto", "vulkan"):
        return False
    nazwa = model_name or os.environ.get("CHILLICENZO_MODEL_WHISPER") or "small"
    if znajdz_serwer_vulkan() is not None and znajdz_model_ggml(nazwa) is not None:
        return True
    if backend == "auto":
        from chillicenzo.potoki.audio import glos
        if glos.czy_whisper_na_karcie():
            return False
    zapewnij_whisper_vulkan(model_name=nazwa, postep=postep)
    return True
