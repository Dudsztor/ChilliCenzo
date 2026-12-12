# testy szyfrowania magazynu (AES-256-GCM), retencji i osobnego dzwieku MP3

import os
import subprocess
import time

import pytest

from chillicenzo.dane import magazyn, reporterzy, szyfrowanie
from chillicenzo.dane.magazyn import BladMagazynu
from chillicenzo.kontrakty import STATUS_DO_AKCEPTACJI, STATUS_PRZETWARZANIE, UstawieniaZadania
from chillicenzo.potoki.ffmpeg import BladFilmu, ma_dzwiek, odczytaj_film
from chillicenzo.uslugi import zadania
from conftest import wymaga_ffmpeg, zrob_film


# robi plik MP3 z piskiem o podanej dlugosci
def zrob_mp3(sciezka, dlugosc=2):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency=300:duration={dlugosc}",
                    str(sciezka)], check=True)
    return sciezka


# ---------- szyfrowanie ----------

# klucz ma 256 bitow
def test_klucz_256_bitow():
    assert len(szyfrowanie.wez_klucz()) == 32


# plik na kilka kawalkow: po zaszyfrowaniu nie ma jawnych danych, a odszyfrowany jest taki sam
def test_szyfrowanie_pliku(tmp_path):
    dane = os.urandom(szyfrowanie.ROZMIAR_KAWALKA * 2 + 123) + b"TAJNE DANE"
    (tmp_path / "jawny").write_bytes(dane)
    szyfrowanie.zaszyfruj_plik(tmp_path / "jawny", tmp_path / "szyfr")
    szyfr = (tmp_path / "szyfr").read_bytes()
    assert szyfr.startswith(szyfrowanie.MAGIA)
    assert b"TAJNE DANE" not in szyfr
    szyfrowanie.odszyfruj_plik(tmp_path / "szyfr", tmp_path / "odszyfr")
    assert (tmp_path / "odszyfr").read_bytes() == dane


# pusty plik tez sie szyfruje i odszyfrowuje
def test_pusty_plik(tmp_path):
    (tmp_path / "jawny").write_bytes(b"")
    szyfrowanie.zaszyfruj_plik(tmp_path / "jawny", tmp_path / "szyfr")
    szyfrowanie.odszyfruj_plik(tmp_path / "szyfr", tmp_path / "odszyfr")
    assert (tmp_path / "odszyfr").read_bytes() == b""


# zmieniony bajt albo uciety koniec = blad, a nie zle dane
def test_zmieniony_i_uciety_plik(tmp_path):
    (tmp_path / "jawny").write_bytes(os.urandom(szyfrowanie.ROZMIAR_KAWALKA + 10))
    szyfrowanie.zaszyfruj_plik(tmp_path / "jawny", tmp_path / "szyfr")
    szyfr = bytearray((tmp_path / "szyfr").read_bytes())

    zmieniony = bytearray(szyfr)
    zmieniony[100] ^= 1
    (tmp_path / "zmieniony").write_bytes(zmieniony)
    with pytest.raises(szyfrowanie.BladSzyfrowania):
        szyfrowanie.odszyfruj_plik(tmp_path / "zmieniony", tmp_path / "wynik")

    # tylko pierwszy kawalek (bez ostatniego) = uciety plik
    dlugosc = int.from_bytes(szyfr[4:8], "big")
    (tmp_path / "uciety").write_bytes(szyfr[:4 + 4 + 12 + dlugosc])
    with pytest.raises(szyfrowanie.BladSzyfrowania, match="ucięty"):
        szyfrowanie.odszyfruj_plik(tmp_path / "uciety", tmp_path / "wynik")


# inny klucz nie odszyfruje pliku
def test_inny_klucz(tmp_path, monkeypatch):
    (tmp_path / "jawny").write_bytes(b"film")
    szyfrowanie.zaszyfruj_plik(tmp_path / "jawny", tmp_path / "szyfr")
    monkeypatch.setattr(szyfrowanie, "PLIK_KLUCZA", tmp_path / "inny_klucz.bin")
    with pytest.raises(szyfrowanie.BladSzyfrowania):
        szyfrowanie.odszyfruj_plik(tmp_path / "szyfr", tmp_path / "wynik")


# lista filmow na dysku jest zaszyfrowana (nie widac nazw plikow)
def test_lista_zaszyfrowana(tmp_path):
    magazyn.zapisz_liste([{"nazwa": "Jan Kowalski wywiad.mp4", "plik": "1.mp4"}], tmp_path)
    assert b"Kowalski" not in (tmp_path / magazyn.NAZWA_LISTY).read_bytes()
    assert magazyn.wczytaj_liste(tmp_path)[0]["nazwa"] == "Jan Kowalski wywiad.mp4"


# stara, jawna lista i stare pliki szyfrujemy na starcie programu
def test_szyfrowanie_starych_plikow(tmp_path):
    (tmp_path / magazyn.NAZWA_LISTY).write_text('[{"nazwa": "a.mp4", "plik": "1.mp4"}]', encoding="utf-8")
    (tmp_path / "1.mp4").write_bytes(b"jawny film")
    magazyn.zaszyfruj_stare_pliki(tmp_path)
    assert szyfrowanie.czy_zaszyfrowany(tmp_path / "1.mp4")
    assert szyfrowanie.czy_zaszyfrowany(tmp_path / magazyn.NAZWA_LISTY)
    assert magazyn.wczytaj_liste(tmp_path)[0]["nazwa"] == "a.mp4"
    kopia = magazyn.odszyfruj_kopie("1.mp4", tmp_path)
    assert kopia.read_bytes() == b"jawny film"


# zdjecia reportera i lista reporterow sa zaszyfrowane
def test_reporter_zaszyfrowany(tmp_path):
    zdjecie = tmp_path / "anna.jpg"
    import cv2
    import numpy as np

    # prawdziwy (maly) obraz, bo plik, ktory nie jest zdjeciem, jest odrzucany
    cv2.imwrite(str(zdjecie), np.zeros((10, 10, 3), np.uint8))
    jawne = zdjecie.read_bytes()
    folder = tmp_path / "magazyn"
    reporter = reporterzy.dodaj_reportera("Anna Nowak", [zdjecie], folder)
    sciezka = reporterzy.pliki_reportera(reporter, folder)[0]
    assert szyfrowanie.czy_zaszyfrowany(sciezka)
    assert b"Nowak" not in (folder / reporterzy.NAZWA_LISTY).read_bytes()
    kopia, czy_kopia = magazyn.odszyfruj_sciezke(sciezka, folder)
    assert czy_kopia and kopia.read_bytes() == jawne


# film w magazynie jest zaszyfrowany, a jawne kopie znikaja po czyszczeniu
@wymaga_ffmpeg
def test_film_w_magazynie_zaszyfrowany(film_h264, tmp_path):
    folder = tmp_path / "magazyn"
    film = magazyn.wgraj_film(film_h264, folder)
    assert szyfrowanie.czy_zaszyfrowany(folder / film["plik"])
    assert film["rozmiar"] == film_h264.stat().st_size

    kopia = magazyn.odszyfruj_kopie(film["plik"], folder)
    assert kopia.read_bytes() == film_h264.read_bytes()
    magazyn.wyczysc_tymczasowe(folder)
    assert not kopia.exists()


# ---------- retencja ----------

def test_retencja_granice(tmp_path):
    with pytest.raises(BladMagazynu):
        magazyn.zapisz_retencje(4, tmp_path)
    with pytest.raises(BladMagazynu):
        magazyn.zapisz_retencje(7 * 24 * 3600 + 1, tmp_path)
    assert magazyn.wczytaj_retencje(tmp_path) == magazyn.DOMYSLNA_RETENCJA
    magazyn.zapisz_retencje(5, tmp_path)
    assert magazyn.wczytaj_retencje(tmp_path) == 5


# po czasie retencji oryginal znika, wynik zostaje, a przetwarzanego filmu nie ruszamy
def test_retencja_usuwa_oryginaly(tmp_path):
    teraz = time.time()
    for nazwa in ["stary.mp4", "nowy.mp4", "przetwarzany.mp4", "wynik.mp4", "dzwiek.mp3"]:
        (tmp_path / nazwa).write_bytes(b"x")
    magazyn.zapisz_liste([
        {"nazwa": "a", "plik": "stary.mp4", "dodano_czas": teraz - 60, "status": STATUS_DO_AKCEPTACJI,
         "wynik": "wynik.mp4", "dzwiek": "dzwiek.mp3"},
        {"nazwa": "b", "plik": "nowy.mp4", "dodano_czas": teraz - 1, "status": "OCZEKUJE"},
        {"nazwa": "c", "plik": "przetwarzany.mp4", "dodano_czas": teraz - 60, "status": STATUS_PRZETWARZANIE},
    ], tmp_path)
    magazyn.zapisz_retencje(10, tmp_path)

    assert magazyn.usun_stare(tmp_path, teraz) == 1
    assert not (tmp_path / "stary.mp4").exists()
    assert not (tmp_path / "dzwiek.mp3").exists()
    assert (tmp_path / "wynik.mp4").exists()
    assert (tmp_path / "nowy.mp4").exists()
    assert (tmp_path / "przetwarzany.mp4").exists()
    filmy = magazyn.wczytaj_liste(tmp_path)
    assert filmy[0]["oryginal_usuniety"] is True
    assert not filmy[1].get("oryginal_usuniety")

    # drugi raz nie ma juz czego usuwac
    assert magazyn.usun_stare(tmp_path, teraz) == 0

    # filmu bez oryginalu nie da sie przetworzyc jeszcze raz
    with pytest.raises(BladMagazynu, match="retencja"):
        zadania.ustaw_zadanie(filmy[0], UstawieniaZadania(), tmp_path)


# ---------- osobny dzwiek MP3 i statystyki ----------

def test_zly_plik_dzwieku(tmp_path):
    with pytest.raises(BladFilmu, match="MP3"):
        magazyn.sprawdz_dzwiek(tmp_path / "glos.wav")


# obraz z filmu, dzwiek z MP3: wynik ma dlugosc filmu, dzwiek z MP3 i jest zaszyfrowany
@wymaga_ffmpeg
@pytest.mark.parametrize("moduluj_glos", [True, False])
def test_zadanie_z_mp3(tmp_path, monkeypatch, moduluj_glos):
    from test_potok_wideo import podmien_modele
    podmien_modele(monkeypatch)
    folder = tmp_path / "magazyn"
    wejscie = zrob_film(tmp_path / "wej.mp4")  # sam obraz, 1 s
    mp3 = zrob_mp3(tmp_path / "glos.mp3", 2)  # dluzszy niz film
    ustawienia = UstawieniaZadania(moduluj_glos=moduluj_glos)

    film = zadania.utworz_zadanie(wejscie, ustawienia, folder, sciezka_mp3=mp3)
    assert film["nazwa_dzwieku"] == "glos.mp3"
    assert szyfrowanie.czy_zaszyfrowany(folder / film["dzwiek"])
    film = zadania.przetworz_zadanie(film, ustawienia, folder=folder)

    assert film["status"] == STATUS_DO_AKCEPTACJI
    assert szyfrowanie.czy_zaszyfrowany(folder / film["wynik"])
    kopia = magazyn.odszyfruj_kopie(film["wynik"], folder)
    assert ma_dzwiek(kopia)
    assert abs(odczytaj_film(kopia)["dlugosc"] - 1.0) < 0.2
    magazyn.usun_kopie(kopia)
    # po przetwarzaniu nie zostaja zadne jawne kopie
    assert list((folder / magazyn.FOLDER_TYMCZASOWY).iterdir()) == []

    # usuniecie filmu usuwa tez MP3
    magazyn.usun_film(film["plik"], folder)
    assert not (folder / film["dzwiek"]).exists()


def test_statystyki():
    filmy = [
        {"status": "ZAAKCEPTOWANY", "wynik": "a", "dlugosc": 60, "czas_przetwarzania_dokladny": 20,
         "usuniete_slowa": 4, "klatki": 600, "rozmiar": 2 * 1024 * 1024},
        {"status": "DO_AKCEPTACJI", "wynik": "b", "dlugosc": 40, "czas_przetwarzania_dokladny": 30,
         "usuniete_slowa": 1, "klatki": 400, "rozmiar": 3 * 1024 * 1024},
        {"status": "OCZEKUJE", "dlugosc": 100},
    ]
    s = zadania.statystyki(filmy)
    assert s["filmy"] == 3
    assert s["przetworzone"] == 2
    assert s["zaakceptowane"] == 1
    assert s["usuniete_slowa"] == 5
    assert s["szybkosc"] == 2.0  # 100 s filmu w 50 s
    assert s["klatki_na_sekunde"] == 20.0
    assert s["mb_na_sekunde"] == 0.1
    assert zadania.statystyki([])["szybkosc"] == 0.0
