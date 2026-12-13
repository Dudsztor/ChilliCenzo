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


# siatka 10 x 10 malych ramek (np. kartka pelna napisow) z dwoma grupami: zamiast calej klatki
def ramki_siatki():
    ramki = []
    for i in range(100):
        x0 = 20 + (i % 10) * 30 + (1000 if i >= 50 else 0)
        y0 = 20 + (i // 10 % 5) * 20
        ramki.append((x0, y0, x0 + 20, y0 + 10, 4 + i % 3, 2))
    return ramki


def obrys(r):
    x1, y1, x2, y2, _, z = r
    return max(0, x1 - z), max(0, y1 - z), x2 + z, y2 + z


def sprawdz_polaczone(ramki, polaczone, maks):
    assert len(polaczone) <= maks
    for r in ramki:  # kazda ramka (z zapasem) dalej cala zamazana, co najmniej tak gruba kratka
        x0, y0, x1, y1 = obrys(r)
        assert any(p[0] <= x0 and p[1] <= y0 and p[2] >= x1 and p[3] >= y1 and q[4] >= r[4]
                   for q in polaczone for p in [obrys(q)])
    # dwie grupy daleko od siebie nie zlaly sie w jedna ramke na cala szerokosc
    assert max(q[2] - q[0] for q in polaczone) < 1000


# za duzo ramek: laczymy sasiednie zamiast zamazywac cala klatke (migniecia, WCAG 2.3.1)
def test_polacz_ramki():
    ramki = ramki_siatki()
    polaczone = wspolne.polacz_ramki(ramki)
    sprawdz_polaczone(ramki, polaczone, wspolne.MAKS_RAMEK)
    assert wspolne.polacz_ramki(ramki[:10]) == ramki[:10]  # malo ramek: bez zmian
    w = wspolne.wiadomosc(wspolne.WIAD_WYNIK, wspolne.ROLA_TEKST, 0, 0)
    wspolne.dodaj_ramki(w, ramki)
    assert w.ile_ramek <= wspolne.MAKS_RAMEK and not (w.flagi & wspolne.FLAGA_CALA_KLATKA)


# to samo w broker.c (twarze i tekst razem ponad MAKS_RAMEK): broker.c skompilowany z malym programem testowym
def test_polacz_ramki_w_brokerze(tmp_path):
    ramki = ramki_siatki()
    zrodlo = tmp_path / "test.c"
    tablica = ",".join("{%d,%d,%d,%d,%d,%d}" % (x1, y1, x2 - x1, y2 - y1, k, z) for x1, y1, x2, y2, k, z in ramki)
    zrodlo.write_text(f"""
#define main main_brokera
#include "{(uruchom.FOLDER / 'broker.c').as_posix()}"
#undef main
int main(void) {{
    StanMiejsca s = {{0}};
    Ramka r[] = {{{tablica}}};
    memcpy(s.ramki, r, sizeof(r));
    s.ile_ramek = {len(ramki)};
    polacz_ramki(s.ramki, &s.ile_ramek, MAKS_RAMEK);
    for (uint32_t i = 0; i < s.ile_ramek; ++i) {{
        Ramka *q = &s.ramki[i];
        printf("%u %u %u %u %u %u\\n", q->x, q->y, q->x + q->szer, q->y + q->wys, q->kratka, q->zapas);
    }}
    return 0;
}}
""", encoding="utf-8")
    program = tmp_path / "test.exe"
    subprocess.run([uruchom.gcc(), "-O2", "-o", str(program), str(zrodlo)], check=True)
    wynik = subprocess.run([str(program)], capture_output=True, text=True, check=True).stdout
    polaczone = [tuple(int(x) for x in linia.split()) for linia in wynik.splitlines()]
    sprawdz_polaczone(ramki, polaczone, wspolne.MAKS_RAMEK)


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
    assert raport["przedzialy"][0]["slowa"] == 4  # trzy kawalki numeru i slowo "numer" tuz przed nim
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


# na zywo: obraz plynie, a dzwieku nie ma -> w jego miejsce idzie cisza (muxer nie czeka na dzwiek),
# spozniony dzwiek z tych chwil przepada, a pozniejszy trafia na swoje miejsce
def test_mowa_na_zywo_cisza_gdy_brak_dzwieku(tmp_path, monkeypatch):
    import threading
    import time
    import types
    import uuid
    from chillicenzo.potoki.broker import pracownik

    monkeypatch.setattr(pracownik, "CISZA_BEZ_DZWIEKU_S", 0.2)

    class FakePolaczenie:
        def __init__(self, bloki):
            self.bloki = bloki

        def dzwiek(self, miejsce):
            return self.bloki[miejsce]

    rura = rf"\\.\pipe\chillicenzo_test_cisza_{uuid.uuid4().hex[:8]}"
    args = types.SimpleNamespace(
        wynik=str(tmp_path / "mowa.json"), atrapy="tak", chunk_s=1.0, watki_audio=None, poltony=0.0,
        opoznienie_s=6.0, rura_audio_wyj=rura, na_zywo=True, fps=10.0,
    )
    mowa = pracownik.Mowa(args, 320, 240)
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
    try:
        # zrodlo stoi (ani obrazu, ani dzwieku): ciszy nie przybywa, bo rozjechalaby dzwiek z obrazem
        time.sleep(0.5)
        assert mowa.cisza_s == 0.0
        # 10 klatek (1 s) obrazu poszlo do kodera, dzwieku dalej nie ma
        mowa.obraz(10)
        koniec = time.time() + 5
        while mowa.cisza_s < 1.0 and time.time() < koniec:
            time.sleep(0.02)
        assert mowa.cisza_s == pytest.approx(1.0)

        # dzwiek przychodzi dopiero teraz: 4 s tonu, pierwsza sekunda jest juz zajeta przez cisze
        t = np.arange(16000, dtype=np.float32) / 16000.0
        blok = (0.3 * 32767 * np.sin(2 * np.pi * 440 * t)).astype(np.int16)
        pol = FakePolaczenie([blok] * 4)
        for nr in range(4):
            mowa.przetworz(pol, nr, nr)
        mowa.dokoncz()
        watek_czyt.join(timeout=10)
    finally:
        mowa.zamknij()

    wyj = np.frombuffer(b"".join(odebrane), dtype=np.float32)
    assert len(wyj) == 4 * 16000  # 1 s ciszy + 3 s dzwieku: dlugosc sie zgadza, wiec dzwiek nie rozjezdza sie z obrazem
    assert not wyj[:16000].any()
    assert np.abs(wyj[16000:]).max() > 0.2
    assert mowa.pominiete_s == pytest.approx(1.0)
    assert mowa.cisza_s == pytest.approx(1.0)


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


# ---------- tryb na zywo, etap 1: opoznienie, zatrzymanie, zerwane zrodlo ----------

# lokalny serwer RTSP z tests/rtsp_feeder.c, ktory w petli nadaje 8-sekundowy film (strumien bez konca)
@pytest.fixture
def strumien_rtsp(tmp_path):
    import time
    from pathlib import Path

    feeder_c = Path(__file__).resolve().parents[1] / "tests" / "rtsp_feeder.c"
    if not feeder_c.exists():
        pytest.skip("brak tests/rtsp_feeder.c")
    feeder_exe = tmp_path / "rtsp_feeder.exe"
    subprocess.run([uruchom.gcc(), "-O2", "-o", str(feeder_exe), str(feeder_c), "-lws2_32"], check=True)
    film = tmp_path / "zrodlo.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=8",
        "-f", "lavfi", "-i", "sine=f=440:duration=8",
        "-c:v", "libx264", "-g", "5", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "16000", "-ac", "1", str(film),
    ], check=True)
    port = uruchom.wolny_port()
    feeder = subprocess.Popen(
        [str(feeder_exe), "--input", str(film), "--port", str(port), "--path", "live", "--loop", "1"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    time.sleep(1.0)
    try:
        yield f"rtsp://127.0.0.1:{port}/live", feeder
    finally:
        feeder.kill()
        feeder.wait(timeout=5)


# przetworz_film w osobnym watku (strumien bez konca konczy dopiero zatrzymanie albo zerwanie zrodla)
def przetworz_w_tle(rtsp_url, wyjscie, **opcje):
    import threading

    wynik = {}

    def praca():
        try:
            wynik["statystyki"] = uruchom.przetworz_film(
                None, wyjscie, UstawieniaZadania(), rtsp_url=rtsp_url, chunk_s=2.0, opoznienie_s=3.0,
                info_strumienia=(320, 240, 10.0, True), **opcje)
        except BaseException as blad:
            wynik["blad"] = blad

    watek = threading.Thread(target=praca, daemon=True)
    watek.start()
    return watek, wynik


def czekaj_az(warunek, limit_s):
    import time

    koniec = time.time() + limit_s
    while time.time() < koniec:
        if warunek():
            return True
        time.sleep(0.1)
    return False


# Stop w trakcie strumienia: potok dokancza kolejke, wynik jest kompletny, a co sekunde szlo opoznienie
def test_zatrzymanie_strumienia(tmp_path, strumien_rtsp):
    import threading
    import time

    rtsp_url, _ = strumien_rtsp
    wyjscie = tmp_path / "wyj.mp4"
    zatrzymaj = threading.Event()
    stany = []
    watek, wynik = przetworz_w_tle(rtsp_url, wyjscie, stan=stany.append, zatrzymaj=zatrzymaj)

    # kilka sekund strumienia (pierwszy pomiar opoznienia = strumien juz idzie)
    assert czekaj_az(lambda: len(stany) >= 3 or not watek.is_alive(), 120), "brak pomiarow opoznienia"
    assert watek.is_alive(), wynik.get("blad")
    zatrzymaj.set()
    poczatek = time.time()
    watek.join(timeout=uruchom.LIMIT_DOKONCZENIA_S + 15)
    assert not watek.is_alive(), "potok nie zakonczyl sie po zatrzymaniu"
    assert "blad" not in wynik, wynik.get("blad")
    assert time.time() - poczatek < uruchom.LIMIT_DOKONCZENIA_S

    statystyki = wynik["statystyki"]
    assert statystyki["zatrzymano"] and not statystyki["zrodlo_przerwane"]
    assert statystyki["klatki"] >= 20
    assert 0 < statystyki["opoznienie_maks_s"] < 15
    assert all(0 <= s["opoznienie_s"] <= s["opoznienie_maks_s"] for s in stany)
    # plik kompletny: da sie odczytac i ma tyle klatek, ile zapisal broker
    assert odczytaj_film(wyjscie)["szerokosc"] == 320
    klatki = sum(1 for _ in czytaj_klatki(wyjscie, 320, 240))
    assert abs(klatki - statystyki["klatki"]) <= 1


# Stop jeszcze przed startem strumienia (modele sie wczytuja): od razu wyjatek, bez wyniku i bez wiszacych procesow
def test_zatrzymanie_przed_startem(tmp_path, strumien_rtsp):
    import threading

    rtsp_url, _ = strumien_rtsp
    wyjscie = tmp_path / "wyj.mp4"
    zatrzymaj = threading.Event()
    zatrzymaj.set()
    watek, wynik = przetworz_w_tle(rtsp_url, wyjscie, zatrzymaj=zatrzymaj)
    watek.join(timeout=60)
    assert not watek.is_alive()
    assert isinstance(wynik.get("blad"), uruchom.Zatrzymano)
    assert not wyjscie.exists()


# zrodlo przestaje nadawac w trakcie: to, co przyszlo, jest ocenzurowane i zapisane (a nie blad zadania)
def test_zerwane_zrodlo(tmp_path, strumien_rtsp):
    import time

    rtsp_url, feeder = strumien_rtsp
    wyjscie = tmp_path / "wyj.mp4"
    stany = []
    watek, wynik = przetworz_w_tle(rtsp_url, wyjscie, stan=stany.append)
    assert czekaj_az(lambda: len(stany) >= 3 or not watek.is_alive(), 120)
    assert watek.is_alive(), wynik.get("blad")
    feeder.kill()
    poczatek = time.time()
    watek.join(timeout=60)
    assert not watek.is_alive()
    assert "blad" not in wynik, wynik.get("blad")
    # limit ciszy zrodla w producencie to 5 s, plus dokonczenie potoku
    assert time.time() - poczatek < 25
    statystyki = wynik["statystyki"]
    assert statystyki["zrodlo_przerwane"] and not statystyki["zatrzymano"]
    assert statystyki["klatki"] >= 20
    assert odczytaj_film(wyjscie)["szerokosc"] == 320


# zwykly plik tez ma statystyki opoznienia (czas klatki w potoku)
def test_opoznienie_w_statystykach(tmp_path):
    wejscie = film_z_szumem(tmp_path / "wej.mp4")
    wynik = uruchom.przetworz_film(wejscie, tmp_path / "wyj.mp4", UstawieniaZadania(moduluj_glos=False))
    assert 0 < wynik["opoznienie_maks_s"] < 15
    assert 0 < wynik["opoznienie_srednie_s"] <= wynik["opoznienie_maks_s"]
    assert not wynik["zatrzymano"] and not wynik["zrodlo_przerwane"]


# zrodlo, ktore wisi (polaczenie otwarte, ale nic nie przychodzi): po limicie producenta (5 s) koniec zrodla
def test_zawieszone_zrodlo(tmp_path, strumien_rtsp):
    import ctypes
    import time

    rtsp_url, feeder = strumien_rtsp
    wyjscie = tmp_path / "wyj.mp4"
    stany = []
    watek, wynik = przetworz_w_tle(rtsp_url, wyjscie, stan=stany.append)
    assert czekaj_az(lambda: len(stany) >= 3 or not watek.is_alive(), 120)
    assert watek.is_alive(), wynik.get("blad")
    # zamrozony serwer: gniazdo zostaje otwarte, ale dane przestaja plynac
    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtSuspendProcess.argtypes = [ctypes.c_void_p]
    ntdll.NtSuspendProcess(int(feeder._handle))
    poczatek = time.time()
    watek.join(timeout=60)
    assert not watek.is_alive()
    assert "blad" not in wynik, wynik.get("blad")
    assert time.time() - poczatek < 25
    assert wynik["statystyki"]["zrodlo_przerwane"]
    assert odczytaj_film(wyjscie)["szerokosc"] == 320
