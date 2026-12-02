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
import wave

import numpy as np

log = logging.getLogger(__name__)

FOLDER_PROJEKTU = Path(__file__).resolve().parents[3]
DOMYSLNY_FOLDER_VULKAN = FOLDER_PROJEKTU / "narzedzia" / "whisper-vulkan"
WZORZEC_URZADZENIA_VULKAN = re.compile(r"ggml_vulkan:\s*(\d+)\s*=\s*([^|]+)\|\s*uma:\s*(\d+)")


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


def _wolny_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as gniazdo:
        gniazdo.bind(("127.0.0.1", 0))
        return int(gniazdo.getsockname()[1])


class WhisperVulkanClient:
    """Uruchamia whisper-server.exe z Vulkanem i wysyla chunki audio przez HTTP /inference."""

    def __init__(
        self,
        sciezka_serwera: Path,
        sciezka_modelu: Path,
        language: str = "pl",
        beam_size: int = 1,
        temperature: float = 0.0,
        gpu_id: int | None = None,
        sample_rate: int = 16000,
    ) -> None:
        self.sciezka_serwera = Path(sciezka_serwera)
        self.sciezka_modelu = Path(sciezka_modelu)
        self.language = language
        self.beam_size = max(1, int(beam_size))
        self.temperature = float(temperature)
        self.sample_rate = int(sample_rate)
        self.port = _wolny_port()
        self._proces: subprocess.Popen | None = None
        self._ostatnie_bledy: deque[str] = deque(maxlen=40)
        self._zamkniety = False

        bez_okna = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        pomoc = subprocess.run(
            [str(self.sciezka_serwera), "--help"],
            capture_output=True, text=True, timeout=15, creationflags=bez_okna,
        )
        wyjscie_pomocy = (pomoc.stdout or "") + "\n" + (pomoc.stderr or "")
        if "ggml_vulkan" not in wyjscie_pomocy:
            raise RuntimeError("whisper-server.exe nie wykryl backendu Vulkan (brak ggml-vulkan.dll).")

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
        )
        # stale oprozniamy stderr, inaczej po kilku zapytaniach zapcha sie bufor 4 KB na Windows
        threading.Thread(
            target=self._odprowadz_stderr,
            args=(self._proces.stderr,),
            name="whisper-vulkan-stderr",
            daemon=True,
        ).start()
        atexit.register(self.zamknij)

        try:
            self._czekaj_na_gotowosc(limit_s=30.0)
        except BaseException:
            self.zamknij()
            raise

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

        dane = json.loads(tresc)
        return parsuj_slowa_verbose_json(dane, chunk_offset_sec, word_token_cls)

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
