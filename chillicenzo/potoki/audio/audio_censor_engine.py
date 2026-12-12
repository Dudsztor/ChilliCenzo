"""
audio_censor_engine.py
Główny silnik cenzury PII w dźwięku — odpowiednik FaceCensorEngine dla audio.

Architektura:
    broker (FFmpeg) → process_chunk(pcm, ...) → lista przedziałów PII
                                               → opcjonalnie mute_pcm()

Kontrakt z brokerem:
    - Wejście:  chunk PCM (numpy float32, mono, 16 kHz)
    - Wyjście:  lista dict {entity_type, text, start_sec, end_sec, censor}
    - Pomocnik: mute_pcm() nakłada ciszę lub beep na bufor PCM

Stan strumienia (stream_id):
    - Izolowany per stream_id (jak FaceCensorEngine)
    - Zakładka (overlap) między chunkami kompensuje encje na granicach
    - reset_stream() zwalnia zasoby po zakończeniu pliku/RTSP
"""
from __future__ import annotations

import logging
import math
import time
from typing import Literal

import numpy as np

from chillicenzo.potoki.audio.pii_detector import PIIDetector, PIISpan, WordToken

logger = logging.getLogger(__name__)


# ── Stałe ─────────────────────────────────────────────────────────────────────

SAMPLE_RATE = 16_000          # Whisper wymaga 16 kHz
BEEP_FREQ_HZ = 1000           # częstotliwość tonu beepa (Hz)
BEEP_AMPLITUDE = 0.4          # amplituda beepa (0.0–1.0)


# ── Stan strumienia ────────────────────────────────────────────────────────────

class _StreamState:
    """Utrzymuje stan bufora zakładki per stream_id."""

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
        overlap_sec:   Długość zakładki między chunkami (s). Kompensuje encje na granicy.
        device:        'cpu' (zalecane — CTranslate2 nie wspiera DirectML).
        compute_type:  Typ obliczeń CTranslate2 ('int8' na CPU = najszybszy).
        cpu_threads:   Liczba wątków roboczych CPU dla transkrypcji (domyślnie 8).
        beam_size:     Parametr beam search Whisper (1 = greedy, szybszy; 5 = dokładniejszy).
    """

    def __init__(
        self,
        model_size: str = "small",
        language: str = "auto",
        pii_types: set[str] | None = None,
        overlap_sec: float = 0.5,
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
        self.overlap_sec = overlap_sec
        self.beam_size = beam_size
        self.temperature = temperature
        self._transcriber = transcriber

        # Załadowanie Faster-Whisper (lazy przy pierwszym process_chunk)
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

    # ── Publiczne API ─────────────────────────────────────────────────────────

    def process_chunk(
        self,
        pcm: np.ndarray,
        chunk_start_sec: float,
        stream_id: str = "default",
        sample_rate: int = SAMPLE_RATE,
    ) -> list[dict]:
        """
        Przetwarza chunk PCM i zwraca wykryte przedziały PII.

        Args:
            pcm:            Bufor PCM mono float32 w zakresie [-1.0, 1.0].
                            Musi być próbkowany z częstotliwością `sample_rate`.
            chunk_start_sec: Pozycja czasowa początku chunka w całym strumieniu (s).
            stream_id:      Identyfikator strumienia — izoluje stan zakładki.
            sample_rate:    Częstotliwość próbkowania wejściowego PCM.
                            Zostanie przewyżkowany do 16 kHz jeśli różni się.

        Returns:
            Lista dict z kluczami:
                entity_type (str), text (str),
                start_sec (float), end_sec (float), censor (bool).
        """
        # Normalizacja do float32 mono 16 kHz
        pcm = self._normalize_pcm(pcm, sample_rate)

        state = self._get_state(stream_id)

        # Dołącz zakładkę z poprzedniego chunka
        if state.overlap_pcm.size > 0:
            combined_pcm = np.concatenate([state.overlap_pcm, pcm])
            combined_offset = state.overlap_start_sec
        else:
            combined_pcm = pcm
            combined_offset = chunk_start_sec

        # Zapisz nową zakładkę (koniec bieżącego chunka)
        overlap_samples = int(self.overlap_sec * SAMPLE_RATE)
        state.overlap_pcm = pcm[-overlap_samples:].copy() if len(pcm) > overlap_samples else pcm.copy()
        state.overlap_start_sec = chunk_start_sec + (len(pcm) - len(state.overlap_pcm)) / SAMPLE_RATE

        # Transkrypcja
        words = self._transcribe_pcm(combined_pcm, chunk_offset_sec=combined_offset)

        # Filtruj słowa już przetworzone (z zakładki poprzedniego chunka)
        words = [w for w in words if w.end > state.processed_up_to_sec]

        # Detekcja PII
        spans = self._pii.detect(words)

        # Aktualizuj wskaźnik przetworzonych sekund
        # (zakładka będzie ponownie przetworzona w następnym chunka — OK)
        state.processed_up_to_sec = chunk_start_sec + len(pcm) / SAMPLE_RATE - self.overlap_sec

        logger.debug(
            "stream='%s' chunk=[%.2f, %.2f] → %d encji PII",
            stream_id, chunk_start_sec,
            chunk_start_sec + len(pcm) / SAMPLE_RATE,
            len(spans),
        )

        return [s.to_dict() for s in spans]

    def process_file(
        self,
        pcm: np.ndarray,
        sample_rate: int = SAMPLE_RATE,
        stream_id: str = "file",
        return_transcript: bool = False,
    ) -> list[dict] | tuple[list[dict], str]:
        """
        Wygodna metoda — przetwarza cały plik PCM jednym wywołaniem (tryb offline).
        Resetuje stan po zakończeniu. Zwraca wszystkie encje PII (i opcjonalnie pełny tekst transkrypcji).
        """
        self.reset_stream(stream_id)
        pcm = self._normalize_pcm(pcm, sample_rate)
        words = self._transcribe_pcm(pcm, chunk_offset_sec=0.0)
        spans = self._pii.detect(words)
        self.reset_stream(stream_id)
        span_dicts = [s.to_dict() for s in spans]
        if return_transcript:
            transcript = " ".join(w.word.strip() for w in words if w.word.strip())
            return span_dicts, transcript
        return span_dicts

    # ── Wyciszanie PCM (helper dla brokera / testów) ──────────────────────────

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
            intervals:   Lista dict z kluczami start_sec i end_sec (output process_chunk).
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

    # ── Narzędzia wewnętrzne ──────────────────────────────────────────────────

    @staticmethod
    def _normalize_pcm(pcm: np.ndarray, source_rate: int) -> np.ndarray:
        """
        Upewnia się, że PCM jest float32 mono 16 kHz.
        Przewyżkowuje liniowo jeśli source_rate != 16000.
        """
        # Konwersja int → float32
        if pcm.dtype == np.int16:
            pcm = pcm.astype(np.float32) / 32768.0
        elif pcm.dtype == np.int32:
            pcm = pcm.astype(np.float32) / 2_147_483_648.0
        elif pcm.dtype != np.float32:
            pcm = pcm.astype(np.float32)

        # Stereo → mono
        if pcm.ndim == 2:
            pcm = pcm.mean(axis=1)

        # Resampling (prosta interpolacja liniowa — wystarczy dla Whisper)
        if source_rate != SAMPLE_RATE:
            target_len = int(len(pcm) * SAMPLE_RATE / source_rate)
            pcm = np.interp(
                np.linspace(0, len(pcm) - 1, target_len),
                np.arange(len(pcm)),
                pcm,
            ).astype(np.float32)

        return pcm
