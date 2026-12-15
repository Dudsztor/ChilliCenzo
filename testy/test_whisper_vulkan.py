"""Testy jednostkowe i integracyjne backendu whisper.cpp Vulkan oraz 3-stopniowego wyboru silnika audio."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
from pathlib import Path
import threading
import types
import wave

import numpy as np
import pytest

from chillicenzo.potoki.audio import glos, whisper_vulkan
from chillicenzo.potoki.audio.audio_censor_engine import AudioCensorEngine, WordToken


def test_pcm_na_wav_bajty_poprawny_naglowek():
    pcm = np.linspace(-0.5, 0.5, 1600, dtype=np.float32)
    wav_bytes = whisper_vulkan._pcm_na_wav_bajty(pcm, sample_rate=16000)
    with wave.open(io.BytesIO(wav_bytes), "rb") as w:
        assert w.getnchannels() == 1
        assert w.getsampwidth() == 2
        assert w.getframerate() == 16000
        assert w.getnframes() == 1600


def test_wybierz_urzadzenie_vulkan_preferuje_dedykowana_karte(monkeypatch):
    wyjscie = (
        "ggml_vulkan: Found 2 Vulkan devices:\n"
        "ggml_vulkan: 0 = AMD Radeon(TM) Graphics | uma: 1 | fp16: 1\n"
        "ggml_vulkan: 1 = AMD Radeon RX 7600S | uma: 0 | fp16: 1\n"
    )
    monkeypatch.delenv("CHILLICENZO_GPU_ID", raising=False)
    assert whisper_vulkan.wybierz_urzadzenie_vulkan(wyjscie) == 1
    assert whisper_vulkan.wybierz_urzadzenie_vulkan(wyjscie, gpu_id=0) == 0


def test_parsuj_slowa_scala_podslowa_bpe_i_przesuwa_czas():
    dane = {
        "segments": [
            {
                "start": 0.0,
                "end": 2.0,
                "text": " Nazywam sie Jan Kowalski.",
                "words": [
                    {"word": " Naz", "start": 0.1, "end": 0.3},
                    {"word": "ywam", "start": 0.3, "end": 0.6},
                    {"word": " sie", "start": 0.6, "end": 0.8},
                    {"word": " Jan", "start": 0.9, "end": 1.1},
                    {"word": " K", "start": 1.2, "end": 1.3},
                    {"word": "ow", "start": 1.3, "end": 1.5},
                    {"word": "als", "start": 1.5, "end": 1.7},
                    {"word": "ki", "start": 1.7, "end": 1.9},
                    {"word": ".", "start": 1.9, "end": 1.9},
                ],
            }
        ]
    }
    slowa = whisper_vulkan.parsuj_slowa_verbose_json(dane, chunk_offset_sec=10.0, word_token_cls=WordToken)
    assert [w.word for w in slowa] == [" Nazywam", " sie", " Jan", " Kowalski."]
    assert slowa[0].start == 10.1 and slowa[0].end == 10.6
    assert slowa[-1].start == 11.2 and slowa[-1].end == 11.9


def test_parsuj_slowa_fallback_gdy_brak_words():
    dane = {"segments": [{"start": 1.0, "end": 3.0, "text": "Jan Nowak"}]}
    slowa = whisper_vulkan.parsuj_slowa_verbose_json(dane, chunk_offset_sec=5.0, word_token_cls=WordToken)
    assert [w.word for w in slowa] == [" Jan", " Nowak"]
    assert slowa[0].start == 6.0 and slowa[0].end == 7.0
    assert slowa[1].start == 7.0 and slowa[1].end == 8.0


def test_audio_engine_z_transcriber_i_mock_http(monkeypatch):
    odpowiedz = {
        "segments": [
            {
                "words": [
                    {"word": " Nazywam", "start": 0.1, "end": 0.5},
                    {"word": " się", "start": 0.5, "end": 0.8},
                    {"word": " Jan", "start": 0.8, "end": 1.2},
                    {"word": " Kowalski", "start": 1.2, "end": 1.8},
                ]
            }
        ]
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def do_POST(self):
            dl = int(self.headers.get("Content-Length", 0))
            _ = self.rfile.read(dl)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(odpowiedz).encode("utf-8"))

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    watek = threading.Thread(target=srv.serve_forever, daemon=True)
    watek.start()

    try:
        klient = whisper_vulkan.WhisperVulkanClient.__new__(whisper_vulkan.WhisperVulkanClient)
        klient.port = port
        klient.sample_rate = 16000
        klient.temperature = 0.0
        klient.language = "auto"
        klient.jezyk = "pl"
        klient._zamkniety = False
        klient._proces = types.SimpleNamespace(poll=lambda: None, terminate=lambda: None, wait=lambda timeout=None: 0, stderr=None)

        silnik = AudioCensorEngine(transcriber=klient)
        wyniki = glos.wykryj_w_kawalku(silnik, np.zeros(32000, np.float32), start_sec=4.0, stream_id="s1")
        assert len(wyniki) >= 1
        assert wyniki[0]["start_sec"] >= 4.0
        assert wyniki[0]["end_sec"] > wyniki[0]["start_sec"]
        silnik.close()
    finally:
        srv.shutdown()
        srv.server_close()


# whisper-server sam wybiera jezyk: polski i angielski bierzemy od razu, przy innym pytamy jeszcze raz
def test_jezyk_z_odpowiedzi_serwera():
    assert whisper_vulkan.jezyk_z_odpowiedzi({"language": "english"}) == ("en", True)
    assert whisper_vulkan.jezyk_z_odpowiedzi({"detected_language": "Polish", "language": "english"}) == ("pl", True)
    # jezyk spoza naszych dwoch: lepszy z nich wedlug prawdopodobienstw, a bez nich poprzedni
    odpowiedz = {"language": "russian", "language_probabilities": {"ru": 0.6, "en": 0.3, "pl": 0.1}}
    assert whisper_vulkan.jezyk_z_odpowiedzi(odpowiedz) == ("en", False)
    assert whisper_vulkan.jezyk_z_odpowiedzi({"language": "russian"}, poprzedni="en") == ("en", False)
    assert whisper_vulkan.jezyk_z_odpowiedzi({}) == ("pl", False)


# klient pyta serwer o jezyk "auto", a przy jezyku spoza polskiego i angielskiego liczy kawalek jeszcze raz
def test_klient_vulkan_wybiera_jezyk(monkeypatch):
    klient = whisper_vulkan.WhisperVulkanClient.__new__(whisper_vulkan.WhisperVulkanClient)
    klient.sample_rate = 16000
    klient.language = "auto"
    klient.jezyk = "pl"
    klient._proces = types.SimpleNamespace(poll=lambda: None)
    pytania = []
    odpowiedzi = {
        "auto": {"language": "english", "words": [{"word": " hello", "start": 0.0, "end": 0.4}]},
        "en": {"language": "english", "words": [{"word": " again", "start": 0.0, "end": 0.4}]},
    }

    def zapytaj(wav, jezyk):
        pytania.append(jezyk)
        return odpowiedzi[jezyk]

    monkeypatch.setattr(klient, "_zapytaj", zapytaj)
    slowa = klient.transcribe_pcm(np.zeros(1600, np.float32), word_token_cls=WordToken)
    assert (pytania, klient.jezyk, slowa[0].word) == (["auto"], "en", " hello")

    # serwer "uslyszal" rosyjski: drugie pytanie w jezyku poprzedniego kawalka
    odpowiedzi["auto"] = {"language": "russian", "words": [{"word": " привет", "start": 0.0, "end": 0.4}]}
    slowa = klient.transcribe_pcm(np.zeros(1600, np.float32), word_token_cls=WordToken)
    assert (pytania, klient.jezyk, slowa[0].word) == (["auto", "auto", "en"], "en", " again")

    # jezyk ustawiony na sztywno: bez zgadywania
    klient.language = "en"
    klient.transcribe_pcm(np.zeros(1600, np.float32), word_token_cls=WordToken)
    assert pytania[-1] == "en" and len(pytania) == 4


def test_trojstopniowy_wybor_backendu(monkeypatch):
    wywolania = []

    class UdanyEngine:
        def __init__(self, **kwargs):
            wywolania.append(("cpu", kwargs))
            self.whisper = object()
            self._pii = types.SimpleNamespace(nlp=object())

    monkeypatch.setitem(
        __import__("sys").modules,
        "faster_whisper",
        types.SimpleNamespace(),
    )
    monkeypatch.setitem(
        __import__("sys").modules,
        "spacy",
        types.SimpleNamespace(util=types.SimpleNamespace(is_package=lambda name: True)),
    )
    monkeypatch.setitem(
        __import__("sys").modules,
        "chillicenzo.potoki.audio.audio_censor_engine",
        types.SimpleNamespace(AudioCensorEngine=UdanyEngine),
    )

    # 1. CUDA ma najwyzszy priorytet przy auto
    cuda_sentinel = types.SimpleNamespace(_pii=types.SimpleNamespace(nlp=object()))
    vulkan_sentinel = types.SimpleNamespace(_pii=types.SimpleNamespace(nlp=object()), _transcriber=types.SimpleNamespace(device_id=1))
    monkeypatch.setattr(glos, "silnik_na_karcie", lambda cls: cuda_sentinel)
    monkeypatch.setattr(glos, "silnik_vulkan", lambda cls, model_name=None: vulkan_sentinel)
    monkeypatch.setenv("CHILLICENZO_BACKEND_AUDIO", "auto")
    assert glos.zrob_silnik_audio() is cuda_sentinel

    # 2. Brak CUDA -> wybiera Vulkan
    monkeypatch.setattr(glos, "silnik_na_karcie", lambda cls: None)
    assert glos.zrob_silnik_audio() is vulkan_sentinel

    # 3. Wymuszenie CPU pomija Vulkan i ustawia temperature=0.0
    monkeypatch.setenv("CHILLICENZO_BACKEND_AUDIO", "cpu")
    silnik = glos.zrob_silnik_audio(watki=6)
    assert isinstance(silnik, UdanyEngine)
    assert wywolania[-1][1]["temperature"] == 0.0
    assert wywolania[-1][1]["cpu_threads"] == 6


def test_prawdziwy_whisper_vulkan_smoke():
    serwer = whisper_vulkan.znajdz_serwer_vulkan()
    model = whisper_vulkan.znajdz_model_ggml("small")
    if serwer is None or model is None:
        pytest.skip("brak whisper-server.exe lub ggml-small.bin w narzedzia/whisper-vulkan")
    klient = whisper_vulkan.WhisperVulkanClient(serwer, model, language="pl", beam_size=1)
    try:
        assert klient.device_id >= 0
        # 10 kolejnych zapytan weryfikuje, ze bufor stderr serwera nigdy sie nie zapycha
        for i in range(10):
            slowa = klient.transcribe_pcm(np.zeros(16000, np.float32), chunk_offset_sec=float(i), word_token_cls=WordToken)
            assert isinstance(slowa, list)
    finally:
        klient.zamknij()


def test_przygotuj_vulkan_jesli_potrzeba(monkeypatch, tmp_path):
    pobrane = []

    def atrapa_zapewnij(model_name="small", folder=None, postep=None, nadpisz=False):
        pobrane.append(model_name)
        return tmp_path / "whisper-server.exe", tmp_path / f"ggml-{model_name}.bin"

    monkeypatch.setattr(whisper_vulkan, "zapewnij_whisper_vulkan", atrapa_zapewnij)

    # 1. Wymuszone CPU -> nic nie pobiera
    monkeypatch.setenv("CHILLICENZO_BACKEND_AUDIO", "cpu")
    assert whisper_vulkan.przygotuj_vulkan_jesli_potrzeba() is False
    assert pobrane == []

    # 2. Pliki juz obecne -> zwraca True bez pobierania
    monkeypatch.setenv("CHILLICENZO_BACKEND_AUDIO", "auto")
    monkeypatch.setattr(whisper_vulkan, "znajdz_serwer_vulkan", lambda: tmp_path / "whisper-server.exe")
    monkeypatch.setattr(whisper_vulkan, "znajdz_model_ggml", lambda m="small": tmp_path / f"ggml-{m}.bin")
    assert whisper_vulkan.przygotuj_vulkan_jesli_potrzeba() is True
    assert pobrane == []

    # 3. Brak plikow, ale CUDA jest dostepna -> pomija pobieranie
    monkeypatch.setattr(whisper_vulkan, "znajdz_serwer_vulkan", lambda: None)
    monkeypatch.setattr(whisper_vulkan, "znajdz_model_ggml", lambda m="small": None)
    monkeypatch.setattr(glos, "czy_whisper_na_karcie", lambda: True)
    assert whisper_vulkan.przygotuj_vulkan_jesli_potrzeba() is False
    assert pobrane == []

    # 4. Brak plikow i brak CUDA -> pobiera automatycznie
    monkeypatch.setattr(glos, "czy_whisper_na_karcie", lambda: False)
    assert whisper_vulkan.przygotuj_vulkan_jesli_potrzeba() is True
    assert pobrane == ["small"]
