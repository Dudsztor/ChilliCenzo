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
    # zdjecie czytamy w pamieci, bez jawnej kopii na dysku (zwykly plik tez da sie tak wczytac)
    assert szyfrowanie.wczytaj_bajty(sciezka) == jawne
    assert szyfrowanie.wczytaj_bajty(zdjecie) == jawne
    assert not (folder / magazyn.FOLDER_TYMCZASOWY).exists()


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


# ---------- jawna tresc bez kopii na dysku ----------

MB = szyfrowanie.ROZMIAR_KAWALKA


def zaszyfrowany(tmp_path, jawne, nazwa="plik.mp4"):
    (tmp_path / "jawny.bin").write_bytes(jawne)
    szyfrowanie.zaszyfruj_plik(tmp_path / "jawny.bin", tmp_path / nazwa)
    return tmp_path / nazwa


# dowolny fragment zaszyfrowanego pliku czytamy bez odszyfrowywania calosci, tez na granicach kawalkow
@pytest.mark.parametrize("rozmiar", [0, 1, MB - 1, MB, MB + 1, 2 * MB, 2 * MB + 12345])
def test_czytnik_dowolny_fragment(tmp_path, rozmiar):
    jawne = os.urandom(rozmiar)
    czytnik = szyfrowanie.CzytnikZaszyfrowanego(zaszyfrowany(tmp_path, jawne))
    assert czytnik.rozmiar == rozmiar
    assert czytnik.czytaj(0, rozmiar + 100) == jawne
    for poczatek, dlugosc in [(0, 10), (MB - 5, 10), (MB, 1), (2 * MB - 1, 2), (rozmiar - 3, 100), (rozmiar, 5)]:
        poczatek = max(0, poczatek)
        assert czytnik.czytaj(poczatek, dlugosc) == jawne[poczatek:poczatek + dlugosc]


# plik uciety (tez rowno na granicy kawalka), zmieniony albo niezaszyfrowany nie da sie przeczytac
def test_czytnik_zepsuty_plik(tmp_path):
    plik = zaszyfrowany(tmp_path, os.urandom(2 * MB + 500))
    bajty = plik.read_bytes()

    # bez ostatniego kawalka: przedostatni nie jest oznaczony jako ostatni
    plik.write_bytes(bajty[:len(szyfrowanie.MAGIA) + 2 * szyfrowanie.ROZMIAR_REKORDU])
    with pytest.raises(szyfrowanie.BladSzyfrowania):
        szyfrowanie.CzytnikZaszyfrowanego(plik).czytaj(MB, 10)
    plik.write_bytes(bajty[:-520])
    with pytest.raises(szyfrowanie.BladSzyfrowania):
        szyfrowanie.CzytnikZaszyfrowanego(plik).czytaj(2 * MB, 10)

    # zmieniony jeden bajt w drugim kawalku: pierwszy sie czyta, drugi nie
    zmienione = bytearray(bajty)
    zmienione[len(szyfrowanie.MAGIA) + szyfrowanie.ROZMIAR_REKORDU + 100] ^= 1
    plik.write_bytes(zmienione)
    czytnik = szyfrowanie.CzytnikZaszyfrowanego(plik)
    assert len(czytnik.czytaj(0, 10)) == 10
    with pytest.raises(szyfrowanie.BladSzyfrowania):
        czytnik.czytaj(MB + 5, 10)

    with pytest.raises(szyfrowanie.BladSzyfrowania):
        szyfrowanie.CzytnikZaszyfrowanego(tmp_path / "jawny.bin")


def pobierz(adres, zakres=None, metoda="GET"):
    import urllib.error
    import urllib.request
    zapytanie = urllib.request.Request(adres, method=metoda, headers={"Range": zakres} if zakres else {})
    try:
        with urllib.request.urlopen(zapytanie, timeout=10) as odpowiedz:
            return odpowiedz.status, odpowiedz.read(), odpowiedz.headers
    except urllib.error.HTTPError as blad:
        return blad.code, b"", blad.headers


# lokalny serwer oddaje jawna tresc (cala i zakresy), tylko pod adresem z tokenem i tylko do cofniecia
def test_serwer_plikow(tmp_path):
    from urllib.parse import urlsplit
    from chillicenzo.dane import serwer_plikow
    jawne = os.urandom(MB + 4321)
    adres = serwer_plikow.wystaw(zaszyfrowany(tmp_path, jawne))
    try:
        assert urlsplit(adres).hostname == "127.0.0.1" and adres.endswith(".mp4")
        # serwer slucha tylko na 127.0.0.1
        assert serwer_plikow.stan["serwer"].server_address[0] == "127.0.0.1"

        kod, tresc, naglowki = pobierz(adres)
        assert kod == 200 and tresc == jawne and naglowki["Accept-Ranges"] == "bytes"
        kod, tresc, naglowki = pobierz(adres, metoda="HEAD")
        assert kod == 200 and tresc == b"" and int(naglowki["Content-Length"]) == len(jawne)

        kod, tresc, naglowki = pobierz(adres, "bytes=1048570-1048585")
        assert kod == 206 and tresc == jawne[1048570:1048586]
        assert naglowki["Content-Range"] == f"bytes 1048570-1048585/{len(jawne)}"
        assert pobierz(adres, f"bytes={MB}-")[1] == jawne[MB:]
        assert pobierz(adres, "bytes=-100")[1] == jawne[-100:]
        assert pobierz(adres, f"bytes={len(jawne)}-")[0] == 416

        # bez tokenu (albo ze zlym) nic nie ma, listy plikow tez nie
        baza = adres.rsplit("/", 1)[0]
        assert pobierz(baza + "/")[0] == 404
        assert pobierz(baza + "/plik.mp4")[0] == 404
        assert pobierz(baza + "/" + "0" * 64 + ".mp4")[0] == 404
    finally:
        serwer_plikow.cofnij(adres)
    # po cofnieciu adres przestaje dzialac
    assert pobierz(adres)[0] == 404


# przetwarzanie dostaje oryginal i MP3 jako lokalne adresy, a zdjecia reportera zaszyfrowane:
# w czasie przetwarzania na dysku nie ma zadnej jawnej kopii
@wymaga_ffmpeg
def test_zadanie_bez_jawnych_kopii(film_h264, tmp_path, monkeypatch):
    import cv2
    import numpy as np
    folder = tmp_path / "magazyn"
    cv2.imwrite(str(tmp_path / "anna.jpg"), np.zeros((10, 10, 3), np.uint8))
    reporter = reporterzy.dodaj_reportera("Anna Nowak", [tmp_path / "anna.jpg"], folder)
    zdjecia = [str(p) for p in reporterzy.pliki_reportera(reporter, folder)]
    mp3 = zrob_mp3(tmp_path / "glos.mp3", 1)
    ustawienia = UstawieniaZadania(zdjecia_reportera=zdjecia)
    film = zadania.utworz_zadanie(film_h264, ustawienia, folder, sciezka_mp3=mp3)
    widziane = {}

    def atrapa(wejscie, wyjscie, ustawienia, zdjecia_reportera, postep, sciezka_dzwieku):
        widziane["adresy"] = [wejscie, sciezka_dzwieku]
        assert pobierz(wejscie)[1] == film_h264.read_bytes()
        assert pobierz(sciezka_dzwieku)[1] == mp3.read_bytes()
        assert odczytaj_film(wejscie)["kodek"] == "h264"
        assert zdjecia_reportera == zdjecia and all(szyfrowanie.czy_zaszyfrowany(z) for z in zdjecia_reportera)
        # folder tymczasowy jest pusty (wynik dopiero powstanie)
        assert list((folder / magazyn.FOLDER_TYMCZASOWY).iterdir()) == []
        wyjscie.write_bytes(b"wynik")
        return {"zamaskowane_twarze": 0, "klatki_z_tekstem": 0, "wyciszenia": 0, "wyciszone": [],
                "usuniete_slowa": 0, "klatki": 1}

    monkeypatch.setattr(zadania, "przetworz_film", atrapa)
    film = zadania.przetworz_zadanie(film, ustawienia, folder=folder)

    assert film["status"] == STATUS_DO_AKCEPTACJI
    assert list((folder / magazyn.FOLDER_TYMCZASOWY).iterdir()) == []
    # po przetwarzaniu adresy juz nie dzialaja
    assert [pobierz(adres)[0] for adres in widziane["adresy"]] == [404, 404]


# pliki tymczasowe programu leza w folderze uzytkownika, a nie w magazynie; sprzatanie czysci tez dawne miejsce
def test_folder_tymczasowy_i_sprzatanie(tmp_path, monkeypatch):
    from chillicenzo.dane import serwer_plikow
    assert magazyn.folder_tymczasowy(tmp_path) == tmp_path / magazyn.FOLDER_TYMCZASOWY
    assert magazyn.FOLDER_MAGAZYNU not in magazyn.folder_tymczasowy().parents

    nowy = tmp_path / "uzytkownik" / "tymczasowe"
    monkeypatch.setattr(magazyn, "FOLDER_MAGAZYNU", tmp_path / "magazyn")
    monkeypatch.setattr(magazyn, "FOLDER_TYMCZASOWY_UZYTKOWNIKA", nowy)
    stary = tmp_path / "magazyn" / magazyn.FOLDER_TYMCZASOWY
    # folder powstaje od razu, a sciezka jest prawdziwym polozeniem na dysku (widocznym tez dla ffmpeg)
    assert magazyn.folder_tymczasowy(tmp_path / "magazyn") == nowy and nowy.is_dir()
    for miejsce in [nowy, stary]:
        miejsce.mkdir(parents=True, exist_ok=True)
        (miejsce / "jawny.mp4").write_bytes(b"x")
    adres = serwer_plikow.wystaw(zaszyfrowany(tmp_path, b"abc"))

    magazyn.sprzatnij_na_koniec(tmp_path / "magazyn")

    assert list(nowy.iterdir()) == [] and list(stary.iterdir()) == []
    # serwer wylaczony: adres nie odpowiada wcale
    import urllib.error
    with pytest.raises(urllib.error.URLError):
        pobierz(adres)
    # nastepne wystawienie uruchamia serwer od nowa
    adres = serwer_plikow.wystaw(tmp_path / "plik.mp4")
    assert pobierz(adres)[1] == b"abc"
    serwer_plikow.cofnij(adres)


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
