# testy brokera: film -> strumien RTSP -> procesy z modelami (atrapy) -> cenzor -> wyjscie
# atrapy sa w pracownik.py: twarz zawsze w [100:160, 80:140], napis w [10:60, 10:30], telefon w mowie 0.2-0.5 s

import subprocess

import numpy as np
import pytest

from chillicenzo.kontrakty import UstawieniaZadania
from chillicenzo.potoki.broker import uruchom, wspolne
from chillicenzo.potoki.ffmpeg import czytaj_dzwiek, czytaj_klatki, odczytaj_film
from conftest import wymaga_ffmpeg, zrob_film

# broker uzywa Windows (named pipes, pamiec wspolna)
pytestmark = [wymaga_ffmpeg, pytest.mark.skipif(not hasattr(subprocess, "CREATE_NO_WINDOW"), reason="tylko Windows")]


@pytest.fixture(autouse=True)
def atrapy(monkeypatch):
    monkeypatch.setattr(uruchom, "ATRAPY", "tak")


# film z szumem (kazdy piksel inny), zeby bylo widac pikselizacje
def film_z_szumem(sciezka, dzwiek=False):
    polecenie = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=1"]
    if dzwiek:
        polecenie += ["-f", "lavfi", "-i", "sine=duration=1"]
    polecenie += ["-vf", "noise=alls=100:allf=t", "-c:v", "libx264", "-crf", "0", "-pix_fmt", "yuv420p", str(sciezka)]
    subprocess.run(polecenie, check=True)
    return sciezka


# odchylenie jasnosci w kratkach (kratka po pikselizacji jest jednolita)
def szum_w_kratkach(klatka, x, y, kratka, ile=4):
    szare = klatka.mean(axis=2)
    return np.mean([szare[y + i * kratka + 1:y + (i + 1) * kratka - 1, x + 1:x + kratka - 1].std()
                    for i in range(ile)])


def test_rozmiar_wiadomosci():
    assert wspolne.ctypes.sizeof(wspolne.Wiadomosc) == 808
    assert wspolne.ctypes.sizeof(wspolne.NaglowekMiejsca) <= wspolne.NAGLOWEK


# caly film przez brokera: tyle samo klatek, twarz i napis zamazane, reszta nie, dzwiek z wyciszeniem
def test_caly_film(tmp_path):
    wejscie = film_z_szumem(tmp_path / "wej.mp4", dzwiek=True)
    wyjscie = tmp_path / "wyj.mp4"
    procenty = []

    wynik = uruchom.przetworz_film(wejscie, wyjscie, UstawieniaZadania(), [], procenty.append)

    assert wynik["klatki"] == 10
    assert wynik["zamaskowane_twarze"] == 1
    assert wynik["klatki_z_tekstem"] == 10
    assert wynik["usuniete_slowa"] == 5
    assert wynik["wyciszone"][0].startswith("PHONE+NUMER ")
    assert procenty[-1] == 100
    assert odczytaj_film(wyjscie)["szerokosc"] == 320
    kodek_dzwieku = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                                    "stream=codec_name", "-of", "csv=p=0", str(wyjscie)],
                                   capture_output=True, text=True).stdout.strip()
    assert kodek_dzwieku == "mp3"

    wej = list(czytaj_klatki(wejscie, 320, 240))
    wyj = list(czytaj_klatki(wyjscie, 320, 240))
    assert len(wyj) == 10
    for a, b in zip(wej, wyj):
        # twarz: kratki 7 px (60 px / 8), w srodku kratki jednolicie, na wejsciu szum
        assert szum_w_kratkach(a, 100, 80, 7) > 20
        assert szum_w_kratkach(b, 100, 80, 7) < 8
        # poza ramkami obraz zostaje (szum dalej jest)
        assert szum_w_kratkach(b, 220, 150, 7) > 12  # koder troche wygladza szum

    # w czasie "telefonu" ton beep 1 kHz, potem dzwiek z oryginalu
    probki = czytaj_dzwiek(wyjscie, 16000)
    fragment = probki[int(0.25 * 16000):int(0.45 * 16000)]
    assert np.sqrt(np.mean(fragment ** 2)) > 0.1
    widmo = np.abs(np.fft.rfft(fragment))
    assert abs(np.argmax(widmo) * 16000 / len(fragment) - 1000) < 30
    assert np.sqrt(np.mean(probki[int(0.85 * 16000):int(0.98 * 16000)] ** 2)) > 0.05
    # pliki tymczasowe (sam obraz, dzwiek) sprzatniete
    assert sorted(p.name for p in tmp_path.iterdir()) == ["wej.mp4", "wyj.mp4"]


# tylko tekst, bez twarzy i mowy: twarz zostaje, wynik w 720p
def test_bez_twarzy_skalowanie(tmp_path):
    wejscie = film_z_szumem(tmp_path / "wej.mp4")
    ustawienia = UstawieniaZadania(rozmazuj_twarze=False, moduluj_glos=False, rozdzielczosc_wyjscia=(640, 480))
    wynik = uruchom.przetworz_film(wejscie, tmp_path / "wyj.mp4", ustawienia)
    assert wynik["zamaskowane_twarze"] == 0
    assert wynik["wyciszenia"] == 0
    info = odczytaj_film(tmp_path / "wyj.mp4")
    assert (info["szerokosc"], info["wysokosc"]) == (640, 480)


# film z telefonu ze znacznikiem obrotu: wynik obrocony tak, jak pokazuje go odtwarzacz (nie do gory nogami)
@pytest.mark.parametrize("kat, rozmiar", [(180, (320, 240)), (-90, (240, 320))])
def test_obrocony_film(tmp_path, kat, rozmiar):
    zwykly = tmp_path / "zwykly.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=1",
                    "-c:v", "libx264", "-crf", "0", "-pix_fmt", "yuv420p", str(zwykly)], check=True)
    wejscie = tmp_path / "wej.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-display_rotation", str(kat), "-i", str(zwykly),
                    "-c", "copy", str(wejscie)], check=True)
    info = odczytaj_film(wejscie)
    assert (info["szerokosc"], info["wysokosc"]) == rozmiar

    ustawienia = UstawieniaZadania(rozmazuj_twarze=False, rozmazuj_tekst=False, moduluj_glos=False)
    uruchom.przetworz_film(wejscie, tmp_path / "wyj.mp4", ustawienia)
    wyjscie = odczytaj_film(tmp_path / "wyj.mp4")
    assert (wyjscie["szerokosc"], wyjscie["wysokosc"], wyjscie["obrot"]) == (*rozmiar, 0)

    # ffmpeg przy dekodowaniu pliku sam obraca obraz, wiec tak ma wygladac wynik
    wzor = next(czytaj_klatki(wejscie, *rozmiar)).astype(np.float32)
    wynik = next(czytaj_klatki(tmp_path / "wyj.mp4", *rozmiar)).astype(np.float32)
    assert np.abs(wzor - wynik).mean() < 10


# osobny MP3: dzwiek ze strumienia (MP3) idzie do mowy, wynik ma dlugosc obrazu
def test_osobny_mp3(tmp_path):
    wejscie = zrob_film(tmp_path / "wej.mp4")
    mp3 = tmp_path / "glos.mp3"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=duration=3", str(mp3)], check=True)
    wynik = uruchom.przetworz_film(wejscie, tmp_path / "wyj.mp4", UstawieniaZadania(), [], None, mp3)
    assert wynik["wyciszenia"] == 1
    assert abs(odczytaj_film(tmp_path / "wyj.mp4")["dlugosc"] - 1.0) < 0.2


# model sie nie wczytal: blad z opisem z procesu, zadnego wyniku
def test_blad_modelu(tmp_path, monkeypatch):
    monkeypatch.setattr(uruchom, "ATRAPY", "blad")
    wejscie = zrob_film(tmp_path / "wej.mp4")
    with pytest.raises(uruchom.BladBrokera, match="brak modelu"):
        uruchom.przetworz_film(wejscie, tmp_path / "wyj.mp4", UstawieniaZadania())
    assert sorted(p.name for p in tmp_path.iterdir()) == ["wej.mp4"]


# wielowatkowy worker Mowa: nie blokuje SHM, wykrywa PII na granicy chunkow i wysyla live audio po rubberband + beep
def test_mowa_wielowatkowa_i_live_rura(tmp_path):
    import json
    import threading
    import time
    import types
    import uuid
    from chillicenzo.potoki.audio.audio_censor_engine import _StreamState
    from chillicenzo.potoki.audio.pii_detector import WordToken
    from chillicenzo.potoki.broker import pracownik

    class PustePII:
        def detect(self, slowa):
            return []

    class WolnySilnik:
        def __init__(self):
            self._pii = PustePII()
            self._streams = {}
            self.okna = []

        def _get_state(self, stream_id="default"):
            if stream_id not in self._streams:
                self._streams[stream_id] = _StreamState()
            return self._streams[stream_id]

        def reset_stream(self, stream_id="default"):
            self._streams.pop(stream_id, None)

        def _transcribe_pcm(self, probki, offset):
            time.sleep(0.2)
            koniec = offset + len(probki) / 16000.0
            self.okna.append((round(offset, 2), round(koniec, 2)))
            tekst = "dzien 1.0 numer 2.3 600 2.6 123 3.1 456 3.4 ok 4.5".split()
            wszystkie = [
                WordToken(tekst[i], float(tekst[i + 1]), float(tekst[i + 1]) + 0.1)
                for i in range(0, len(tekst), 2)
            ]
            return [s for s in wszystkie if s.end > offset and s.start < koniec]

    class FakePolaczenie:
        def __init__(self, bloki):
            self.bloki = bloki

        def dzwiek(self, miejsce):
            return self.bloki[miejsce]

    rura = rf"\\.\pipe\chillicenzo_test_mowa_{uuid.uuid4().hex[:8]}"
    wynik_json = tmp_path / "mowa.json"
    args = types.SimpleNamespace(
        wynik=str(wynik_json),
        atrapy="tak",
        chunk_s=3.0,
        watki_audio=2,
        poltony=4.0,
        opoznienie_s=6.0,
        rura_audio_wyj=rura,
    )
    mowa = pracownik.Mowa(args, 320, 240)
    mowa.silnik = WolnySilnik()

    # podpinamy czytelnika rury live audio (symulacja kodera FFmpeg)
    odebrane = []

    def czytaj_rure():
        for _ in range(100):
            try:
                with open(rura, "rb") as f:
                    odebrane.append(f.read())
                return
            except OSError:
                time.sleep(0.02)

    watek_czyt = threading.Thread(target=czytaj_rure, daemon=True)
    watek_czyt.start()

    # 8 sekund czystego tonu 440 Hz w 1-sekundowych kawalkach int16
    t = np.arange(16000, dtype=np.float32) / 16000.0
    blok_i16 = (0.3 * 32767 * np.sin(2 * np.pi * 440 * t)).astype(np.int16)
    pol = FakePolaczenie([blok_i16 for _ in range(8)])

    czasy_przetworz = []
    for nr in range(8):
        t_start = time.perf_counter()
        odp = mowa.przetworz(pol, nr, nr)
        czasy_przetworz.append(time.perf_counter() - t_start)
        assert odp[0].rodzaj == wspolne.WIAD_ZROBIONE

    # przetworz() nie czeka na 0.2 s inferencji ani na rubberband
    assert max(czasy_przetworz) < 0.05

    _, ile_przedzialow = mowa.dokoncz()
    watek_czyt.join(timeout=5)
    assert ile_przedzialow == 1
    raport = json.loads(wynik_json.read_text(encoding="utf-8"))
    assert len(raport["przedzialy"]) == 1
    assert raport["przedzialy"][0]["slowa"] == 3
    assert raport["sekundy"] == pytest.approx(8.0)

    # weryfikacja live strumienia audio: rubberband (554 Hz) przed beepem (1000 Hz)
    wyj_pcm = np.frombuffer(b"".join(odebrane), dtype=np.float32)
    assert len(wyj_pcm) > 7 * 16000

    def dominujaca_hz(t0, t1):
        frag = wyj_pcm[int(t0 * 16000):int(t1 * 16000)]
        return float(np.argmax(np.abs(np.fft.rfft(frag))) * 16000 / len(frag))

    assert abs(dominujaca_hz(1.0, 2.0) - 554) < 20
    assert abs(dominujaca_hz(2.7, 3.4) - 1000) < 20
    assert abs(dominujaca_hz(4.5, 5.5) - 554) < 20


# dluzszy film (7 s) przez caly broker z chunk_s=3.0 i live muxingiem A/V -> MP3 + beep + rubberband
def test_mowa_chunki_przez_brokera(tmp_path):
    wejscie = tmp_path / "wej7.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=7",
        "-f", "lavfi", "-i", "sine=f=440:duration=7",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(wejscie),
    ], check=True)
    wyjscie = tmp_path / "wyj7.mp4"

    wynik = uruchom.przetworz_film(wejscie, wyjscie, UstawieniaZadania(), chunk_s=3.0, opoznienie_s=6.0)
    assert wynik["klatki"] == 70
    assert wynik["wyciszenia"] == 1
    assert wynik["usuniete_slowa"] == 5

    kodek = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                            "stream=codec_name", "-of", "csv=p=0", str(wyjscie)],
                           capture_output=True, text=True).stdout.strip()
    assert kodek == "mp3"

    probki = czytaj_dzwiek(wyjscie, 16000)

    def dominujaca_hz(t0, t1):
        frag = probki[int(t0 * 16000):int(t1 * 16000)]
        return float(np.argmax(np.abs(np.fft.rfft(frag))) * 16000 / len(frag))

    assert abs(dominujaca_hz(0.25, 0.45) - 1000) < 30
    assert abs(dominujaca_hz(4.0, 6.0) - 554) < 20


# bezposredni strumien RTSP (--rtsp-url w producent.c) z lokalnym serwerem RTSP
def test_producent_rtsp_url(tmp_path):
    import time
    from pathlib import Path

    feeder_c = Path(__file__).resolve().parents[1] / "tests" / "rtsp_feeder.c"
    if not feeder_c.exists():
        pytest.skip("brak tests/rtsp_feeder.c")
    feeder_exe = tmp_path / "rtsp_feeder.exe"
    subprocess.run([uruchom.gcc(), "-O2", "-o", str(feeder_exe), str(feeder_c), "-lws2_32"], check=True)

    wejscie = tmp_path / "wej_rtsp.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=8",
        "-f", "lavfi", "-i", "sine=f=440:duration=8",
        "-c:v", "libx264", "-g", "5", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "16000", "-ac", "1", str(wejscie),
    ], check=True)

    port = uruchom.wolny_port()
    rtsp_url = f"rtsp://127.0.0.1:{port}/live"
    wyjscie = tmp_path / "wyj_rtsp.mp4"

    feeder = subprocess.Popen(
        [str(feeder_exe), "--input", str(wejscie), "--port", str(port), "--path", "live", "--loop", "0"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        # czekamy chwile, az feeder i ffmpeg pusher zestawia strumien SDP
        time.sleep(1.0)
        wynik = uruchom.przetworz_film(
            None, wyjscie, UstawieniaZadania(), rtsp_url=rtsp_url, czas_rtsp=2.0,
            chunk_s=2.0, opoznienie_s=3.0, info_strumienia=(320, 240, 10.0, True),
        )
        assert wynik["klatki"] >= 10
        assert wynik["wyciszenia"] == 1
        assert odczytaj_film(wyjscie)["szerokosc"] == 320
        kodek = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                                "stream=codec_name", "-of", "csv=p=0", str(wyjscie)],
                               capture_output=True, text=True).stdout.strip()
        assert kodek == "mp3"
        probki = czytaj_dzwiek(wyjscie, 16000)
        frag = probki[int(0.25 * 16000):int(0.45 * 16000)]
        assert abs(float(np.argmax(np.abs(np.fft.rfft(frag))) * 16000 / len(frag)) - 1000) < 30
    finally:
        feeder.kill()
        feeder.wait(timeout=5)


# regresja: dluzszy film HD (250 klatek >> LICZBA_MIEJSC=32) z rubberband nie zakleszcza kodera ani SHM
def test_dlugi_hd_bez_zakleszczenia(tmp_path):
    wejscie = tmp_path / "wej_hd.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=25:duration=10",
        "-f", "lavfi", "-i", "sine=f=440:duration=10",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(wejscie),
    ], check=True)
    wyjscie = tmp_path / "wyj_hd.mp4"

    wynik = uruchom.przetworz_film(wejscie, wyjscie, UstawieniaZadania(), chunk_s=3.0, opoznienie_s=6.0)
    assert 248 <= wynik["klatki"] <= 252
    assert wynik["wyciszenia"] == 1
    probki = czytaj_dzwiek(wyjscie, 16000)

    def dominujaca_hz(t0, t1):
        frag = probki[int(t0 * 16000):int(t1 * 16000)]
        return float(np.argmax(np.abs(np.fft.rfft(frag))) * 16000 / len(frag))

    assert abs(dominujaca_hz(0.25, 0.45) - 1000) < 30
    assert abs(dominujaca_hz(6.0, 8.0) - 554) < 20
