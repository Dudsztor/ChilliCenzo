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

    wej = list(czytaj_klatki(wejscie, 320, 240))
    wyj = list(czytaj_klatki(wyjscie, 320, 240))
    assert len(wyj) == 10
    for a, b in zip(wej, wyj):
        # twarz: kratki 7 px (60 px / 8), w srodku kratki jednolicie, na wejsciu szum
        assert szum_w_kratkach(a, 100, 80, 7) > 20
        assert szum_w_kratkach(b, 100, 80, 7) < 8
        # poza ramkami obraz zostaje (szum dalej jest)
        assert szum_w_kratkach(b, 220, 150, 7) > 12  # koder troche wygladza szum

    # w czasie "telefonu" cisza, potem dzwiek
    probki = czytaj_dzwiek(wyjscie, 16000)
    assert np.sqrt(np.mean(probki[int(0.25 * 16000):int(0.45 * 16000)] ** 2)) < 0.01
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
