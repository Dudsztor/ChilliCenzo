"""
audio_censor_engine.py
Główny silnik cenzury PII w dźwięku — odpowiednik FaceCensorEngine dla audio.

Co tu jest, a czego nie ma:
    - silnik trzyma model Whisper (transkrypcja ze znacznikami czasu słów) i detektor PII (spaCy + wzorce),
    - NIE decyduje sam, co wyciszyć: robi to glos.wykryj_w_kawalku(), które dokłada nasze reguły
      (reguly.py), marginesy i łączenie przedziałów,
    - samo wyciszenie próbek robi pracownik mowy (broker/pracownik.py) przez mute_pcm().

Jak to się składa w całość:
    pracownik mowy → glos.wykryj_w_kawalku(silnik, pcm) → _transcribe_pcm() → słowa z czasami
                                                        → _pii.detect(słowa) → przedziały PII
    pracownik mowy → mute_pcm(pcm, przedziały)          → dźwięk z tonem zamiast danych osobowych

Stan strumienia (stream_id):
    - film jest krojony na kawałki, a dane osobowe mogą wypaść na granicy dwóch kawałków,
      więc końcówkę poprzedniego kawałka (zakładkę) pamiętamy i doklejamy do następnego,
    - stan jest osobny dla każdego stream_id, żeby dwa strumienie nie mieszały sobie zakładek,
    - reset_stream() zwalnia go po zakończeniu pliku albo strumienia RTSP.
"""
from __future__ import annotations

import logging
import math
import time
from typing import Literal

import numpy as np

from chillicenzo.potoki.audio.pii_detector import PIIDetector, WordToken

logger = logging.getLogger(__name__)


# ── Stałe ─────────────────────────────────────────────────────────────────────

SAMPLE_RATE = 16_000          # Whisper wymaga 16 kHz
BEEP_FREQ_HZ = 1000           # częstotliwość tonu beepa (Hz)
BEEP_AMPLITUDE = 0.04         # amplituda beepa (0.0–1.0); ~-28 dBFS, żeby nie raził


# ── Stan strumienia ────────────────────────────────────────────────────────────

class _StreamState:
    """
    Stan jednego strumienia: zakładka, czyli końcówka poprzedniego kawałka dźwięku.

    overlap_pcm:          próbki zakładki (doklejane na początek następnego kawałka),
    overlap_start_sec:    w której sekundzie strumienia zakładka się zaczyna,
    processed_up_to_sec:  do której sekundy mowa jest już rozpoznana (informacyjnie).
    """

    __slots__ = ("overlap_pcm", "overlap_start_sec", "processed_up_to_sec")

    def __init__(self) -> None:
        self.overlap_pcm: np.ndarray = np.empty(0, dtype=np.float32)
        self.overlap_start_sec: float = 0.0
        self.processed_up_to_sec: float = 0.0


# ── Główna klasa ───────────────────────────────────────────────────────────────

# języki mowy, które rozpoznajemy (pierwszy = domyślny)
JEZYKI = ("pl", "en")


def wybierz_jezyk(prawdopodobienstwa, poprzedni: str = JEZYKI[0]) -> str:
    """
    Lepszy z naszych języków według Whispera.

    Args:
        prawdopodobienstwa: lista par (kod języka, prawdopodobieństwo) albo słownik; może być pusta
                            (np. sama cisza), wtedy zostaje język poprzedniego kawałka.
        poprzedni:          język poprzedniego kawałka (wygrywa też przy remisie).
    """
    szanse = dict(prawdopodobienstwa or {})
    najlepszy = poprzedni if poprzedni in JEZYKI else JEZYKI[0]
    for jezyk in JEZYKI:
        if szanse.get(jezyk, 0.0) > szanse.get(najlepszy, 0.0):
            najlepszy = jezyk
    return najlepszy


class AudioCensorEngine:
    """
    Silnik transkrypcji mowy i detekcji PII z izolacją stanu per stream_id.

    Parametry:
        model_size:    Rozmiar modelu Faster-Whisper ('tiny','base','small','medium').
                       Domyślnie 'small' — dobry kompromis szybkości i jakości dla PL.
        language:      Kod języka dla Whisper: 'pl', 'en' albo 'auto' (domyślnie) — wtedy Whisper
                       sam wybiera polski albo angielski dla każdego kawałka dźwięku.
        pii_types:     Zbiór typów encji do cenzurowania.
        device:        'cpu' albo 'cuda' (karta NVIDIA). Karty AMD/Intel nie idą tędy, tylko przez
                       `transcriber` (CTranslate2 nie wspiera Vulkana ani DirectML).
        compute_type:  Typ obliczeń CTranslate2 ('int8' na CPU = najszybszy, 'int8_float16' na karcie).
        cpu_threads:   Liczba wątków roboczych CPU dla transkrypcji (domyślnie 8).
        beam_size:     Parametr beam search Whisper (1 = greedy, szybszy; 5 = dokładniejszy).
        temperature:   0.0 = Whisper nie losuje, więc ten sam dźwięk daje zawsze ten sam tekst.
        transcriber:   Opcjonalny zewnętrzny silnik transkrypcji (klient whisper-server z Vulkanem,
                       patrz whisper_vulkan.py). Gdy jest podany, Faster-Whisper w ogóle się nie ładuje.
    """

    def __init__(
        self,
        model_size: str = "small",
        language: str = "auto",
        pii_types: set[str] | None = None,
        device: str = "cpu",
        compute_type: str = "int8",
        cpu_threads: int = 8,
        beam_size: int = 1,
        temperature: float = 0.0,
        transcriber=None,
    ) -> None:
        self.language = language
        # język ostatnio rozpoznanego kawałka ("pl" albo "en"); od niego zależy model spaCy i reguły
        self.jezyk = language if language in JEZYKI else JEZYKI[0]
        self.beam_size = beam_size
        self.temperature = temperature
        self._transcriber = transcriber

        # Faster-Whisper ładujemy dopiero przy pierwszej transkrypcji (właściwość `whisper` niżej):
        # model waży setki MB, a z zewnętrznym `transcriber` nie jest w ogóle potrzebny
        self._model_size = model_size
        self._device = device
        self._compute_type = compute_type
        self._cpu_threads = cpu_threads
        self._whisper = None   # type: ignore[assignment]

        # Detektor PII
        self._pii = PIIDetector(pii_types=pii_types)

        # Stan per stream_id
        self._streams: dict[str, _StreamState] = {}

    # ── Lazy load Faster-Whisper ───────────────────────────────────────────────

    @property
    def whisper(self):
        if self._whisper is None:
            try:
                from faster_whisper import WhisperModel
                logger.info(
                    "Ładowanie Faster-Whisper '%s' (device=%s, compute=%s, cpu_threads=%d)…",
                    self._model_size, self._device, self._compute_type, self._cpu_threads,
                )
                t0 = time.perf_counter()
                self._whisper = WhisperModel(
                    self._model_size,
                    device=self._device,
                    compute_type=self._compute_type,
                    cpu_threads=self._cpu_threads,
                )
                logger.info("Model załadowany w %.1f s.", time.perf_counter() - t0)
            except ImportError:
                raise RuntimeError(
                    "faster-whisper nie jest zainstalowany. "
                    "Uruchom: pip install faster-whisper"
                )
        return self._whisper

    # ── Zarządzanie stanem strumienia ──────────────────────────────────────────

    def _get_state(self, stream_id: str) -> _StreamState:
        if stream_id not in self._streams:
            self._streams[stream_id] = _StreamState()
        return self._streams[stream_id]

    def reset_stream(self, stream_id: str = "default") -> None:
        """Zwalnia bufor zakładki i stan transkrypcji dla danego strumienia."""
        self._streams.pop(stream_id, None)
        logger.debug("reset_stream: stream_id='%s'", stream_id)

    def close(self) -> None:
        """Zwalnia opcjonalny zewnetrzny backend transkrypcji (np. whisper-server Vulkan)."""
        if self._transcriber is not None:
            for metoda in ("zamknij", "close"):
                fn = getattr(self._transcriber, metoda, None)
                if callable(fn):
                    fn()
                    break

    # ── Transkrypcja ──────────────────────────────────────────────────────────

    def _transcribe_pcm(
        self,
        pcm: np.ndarray,
        chunk_offset_sec: float,
    ) -> list[WordToken]:
        """
        Transkrybuje surowy PCM (float32, mono, 16 kHz).
        Zwraca listę WordToken z timestampami przesuniętymi o chunk_offset_sec.
        """
        t0 = time.perf_counter()
        poprzedni_jezyk = self.jezyk

        if self._transcriber is not None:
            if callable(self._transcriber):
                words = self._transcriber(pcm, chunk_offset_sec)
            else:
                words = self._transcriber.transcribe_pcm(
                    pcm, chunk_offset_sec=chunk_offset_sec, word_token_cls=WordToken
                )
            # zewnętrzny backend (whisper.cpp) sam wybiera język i podaje go w polu `jezyk`
            jezyk = getattr(self._transcriber, "jezyk", None)
            if jezyk in JEZYKI:
                self.jezyk = jezyk
        else:
            opcje = dict(
                beam_size=self.beam_size,
                temperature=self.temperature,
                word_timestamps=True,
                vad_filter=True,          # pomija ciszę → szybciej
                vad_parameters={"min_silence_duration_ms": 300},
            )
            if self.language in JEZYKI:
                jezyk = self.language
                segments, _info = self.whisper.transcribe(pcm, language=jezyk, **opcje)
            else:
                # Whisper zgaduje język ze wszystkich, które zna, a my bierzemy lepszy z naszych dwóch:
                # krótki albo cichy kawałek potrafi „usłyszeć” np. po rosyjsku i zapisać cyrylicą
                # (samo wykrycie języka jest tanie: segmenty liczą się dopiero przy czytaniu)
                segments, info = self.whisper.transcribe(pcm, language=None, **opcje)
                jezyk = wybierz_jezyk(getattr(info, "all_language_probs", None), self.jezyk)
                if getattr(info, "language", None) != jezyk:
                    segments, _info = self.whisper.transcribe(pcm, language=jezyk, **opcje)
            self.jezyk = jezyk

            words = []
            for seg in segments:
                if seg.words is None:
                    continue
                for w in seg.words:
                    words.append(WordToken(
                        word=w.word,
                        start=round(w.start + chunk_offset_sec, 4),
                        end=round(w.end + chunk_offset_sec, 4),
                    ))

        # w ciszy Whisper nie ma z czego zgadywać języka, więc zostaje język poprzedniego kawałka
        if not words:
            self.jezyk = poprzedni_jezyk
        self._pii.language = self.jezyk

        elapsed = time.perf_counter() - t0
        audio_dur = len(pcm) / SAMPLE_RATE
        logger.debug(
            "Transkrypcja %.2f s audio (%s) → %d słów w %.3f s (RTF=%.2f)",
            audio_dur, self.jezyk, len(words), elapsed, elapsed / max(audio_dur, 1e-6),
        )
        return words

    # ── Wyciszanie PCM ────────────────────────────────────────────────────────
    # metoda statyczna, bo nie potrzebuje modelu: pracownik mowy woła ją na gotowych przedziałach

    @staticmethod
    def mute_pcm(
        pcm: np.ndarray,
        intervals: list[dict],
        sample_rate: int = SAMPLE_RATE,
        mode: Literal["silence", "beep"] = "silence",
    ) -> np.ndarray:
        """
        Nakłada ciszę lub beep na przedziały PII w buforze PCM.

        Args:
            pcm:         Bufor PCM float32 mono.
            intervals:   Lista dict z kluczami start_sec i end_sec (wynik glos.wykryj_w_kawalku).
            sample_rate: Częstotliwość próbkowania.
            mode:        'silence' — zastępuje próbki zerami;
                         'beep'    — nakłada ton 1 kHz.

        Returns:
            Nowy bufor PCM z wyciszonymi fragmentami.
        """
        result = pcm.copy()
        total = len(result)

        for span in intervals:
            if not span.get("censor", True):
                continue
            i_start = max(0, int(span["start_sec"] * sample_rate))
            i_end = min(total, int(span["end_sec"] * sample_rate))
            if i_start >= i_end:
                continue

            if mode == "silence":
                result[i_start:i_end] = 0.0
            else:  # beep
                length = i_end - i_start
                t = np.arange(length, dtype=np.float32) / sample_rate
                result[i_start:i_end] = (
                    BEEP_AMPLITUDE * np.sin(2.0 * math.pi * BEEP_FREQ_HZ * t)
                )

        return result
