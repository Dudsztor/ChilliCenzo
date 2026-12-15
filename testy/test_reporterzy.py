# testy listy reporterow i decyzji o akceptacji

import cv2
import numpy as np
import pytest

from chillicenzo.dane import magazyn, reporterzy
from chillicenzo.dane.magazyn import BladMagazynu
from chillicenzo.kontrakty import (
    STATUS_DO_AKCEPTACJI, STATUS_ODRZUCONY, STATUS_PRZETWARZANIE, STATUS_ZAAKCEPTOWANY,
)
from chillicenzo.uslugi import zadania


# male zdjecie (bez twarzy, ale do listy reporterow wystarczy)
@pytest.fixture
def wektor(tmp_path):
    plik = tmp_path / "anna.png"
    cv2.imwrite(str(plik), np.zeros((10, 10, 3), np.uint8))
    return str(plik)


# dodanie reportera kopiuje jego pliki do magazynu
def test_dodaj_reportera(tmp_path, wektor):
    folder = tmp_path / "magazyn"
    reporter = reporterzy.dodaj_reportera("  Anna Nowak ", [wektor], folder)

    assert reporter["nazwa"] == "Anna Nowak"
    assert reporterzy.wczytaj_reporterow(folder) == [reporter]
    pliki = reporterzy.pliki_reportera(reporter, folder)
    assert pliki[0].endswith(".png")


# zle dane sa odrzucane
def test_zly_reporter(tmp_path, wektor):
    folder = tmp_path / "magazyn"
    with pytest.raises(BladMagazynu):
        reporterzy.dodaj_reportera("", [wektor], folder)  # bez nazwy
    with pytest.raises(BladMagazynu):
        reporterzy.dodaj_reportera("Anna", [], folder)  # bez plikow
    with pytest.raises(BladMagazynu):
        reporterzy.dodaj_reportera("Anna", [wektor] * 16, folder)  # za duzo plikow
    with pytest.raises(BladMagazynu):
        reporterzy.dodaj_reportera("Anna", ["film.mp4"], folder)  # zly typ pliku
    with pytest.raises(BladMagazynu):
        reporterzy.dodaj_reportera("Anna", ["anna.npy"], folder)  # wektorow juz nie przyjmujemy

    reporterzy.dodaj_reportera("Anna", [wektor], folder)
    with pytest.raises(BladMagazynu):
        reporterzy.dodaj_reportera("anna", [wektor], folder)  # ta sama nazwa


# 15 plikow to jeszcze w porzadku
def test_15_zdjec(tmp_path, wektor):
    reporter = reporterzy.dodaj_reportera("Anna", [wektor] * 15, tmp_path / "magazyn")
    assert len(reporter["pliki"]) == 15


# usuniecie reportera usuwa tez jego pliki
def test_usun_reportera(tmp_path, wektor):
    folder = tmp_path / "magazyn"
    reporter = reporterzy.dodaj_reportera("Anna", [wektor], folder)
    plik = reporterzy.pliki_reportera(reporter, folder)[0]

    reporterzy.usun_reportera(reporter["id"], folder)
    assert reporterzy.wczytaj_reporterow(folder) == []
    assert not (folder / "reporterzy" / reporter["id"]).exists()


# ---------- akceptacja ----------

def film_do_akceptacji(folder):
    film = {"nazwa": "a.mp4", "plik": "1.mp4", "status": STATUS_DO_AKCEPTACJI, "wynik": "2.mp4"}
    folder.mkdir(parents=True, exist_ok=True)
    magazyn.zapisz_liste([film], folder)
    return film


def test_akceptacja(tmp_path):
    folder = tmp_path / "magazyn"
    film = zadania.zdecyduj(film_do_akceptacji(folder), True, "admin", folder)
    assert film["status"] == STATUS_ZAAKCEPTOWANY
    assert film["decyzja"] == "admin"


def test_odrzucenie(tmp_path):
    folder = tmp_path / "magazyn"
    film = zadania.zdecyduj(film_do_akceptacji(folder), False, "admin", folder)
    assert film["status"] == STATUS_ODRZUCONY


# drugi raz nie da sie zdecydowac o tym samym filmie
def test_decyzja_tylko_raz(tmp_path):
    folder = tmp_path / "magazyn"
    film = zadania.zdecyduj(film_do_akceptacji(folder), True, "admin", folder)
    with pytest.raises(BladMagazynu):
        zadania.zdecyduj(film, False, "admin", folder)


# program zamkniety w trakcie przetwarzania: film wraca do kolejki, niedokonczony wynik znika
def test_naprawa_po_przerwaniu(tmp_path):
    folder = tmp_path / "magazyn"
    folder.mkdir()
    (folder / "film.mp4").write_bytes(b"oryginal")
    (folder / "wynik_ok.mp4").write_bytes(b"wynik")
    (folder / "niedokonczony.mp4").write_bytes(b"polowa")
    (folder / "reporterzy.json").write_text("[]")
    magazyn.zapisz_liste([
        {"plik": "film.mp4", "status": STATUS_PRZETWARZANIE, "wynik": ""},
        {"plik": "wynik_ok.mp4", "status": "OCZEKUJE", "wynik": ""},
    ], folder)

    magazyn.napraw_po_przerwaniu(folder)

    filmy = magazyn.wczytaj_liste(folder)
    assert filmy[0]["status"] == "OCZEKUJE"
    assert "przerwane" in filmy[0]["blad"]
    assert (folder / "film.mp4").exists()
    assert (folder / "wynik_ok.mp4").exists()
    assert not (folder / "niedokonczony.mp4").exists()
    assert (folder / "reporterzy.json").exists()  # pliki, ktore nie sa filmami, zostaja


# plik z rozszerzeniem zdjecia, ktory zdjeciem nie jest, jest odrzucany (i nic po nim nie zostaje)
def test_reporter_falszywe_zdjecie(tmp_path, wektor):
    folder = tmp_path / "magazyn"
    falszywe = tmp_path / "notatka.png"
    falszywe.write_text("to nie jest obraz", encoding="utf-8")
    puste = tmp_path / "puste.jpg"
    puste.write_bytes(b"")
    for plik in (falszywe, puste):
        with pytest.raises(BladMagazynu, match="nie da się otworzyć"):
            reporterzy.dodaj_reportera("Anna", [wektor, str(plik)], folder)
    assert reporterzy.wczytaj_reporterow(folder) == []
    assert not (folder / "reporterzy").exists()
    # prawdziwe zdjecie w folderze z polskimi znakami przechodzi
    polski = tmp_path / "zdjęcia żółć"
    polski.mkdir()
    zdjecie = polski / "łąka.png"
    zdjecie.write_bytes(open(wektor, "rb").read())
    assert reporterzy.dodaj_reportera("Anna", [str(zdjecie)], folder)["nazwa"] == "Anna"


# zdjecie reportera musi pokazywac twarz: puste zdjecie i rysunek sa odrzucane (prawdziwy model wykrywania)
@pytest.mark.prawdziwe_twarze
def test_reporter_zdjecie_bez_twarzy(tmp_path):
    pytest.importorskip("insightface")
    from insightface.data import get_image

    folder = tmp_path / "magazyn"
    biale = tmp_path / "biale.png"
    cv2.imwrite(str(biale), np.full((600, 600, 3), 255, np.uint8))
    # rysunek "buzki": kolo, dwie kropki i kreska
    rysunek = np.full((600, 600, 3), (200, 230, 120), np.uint8)
    cv2.circle(rysunek, (300, 300), 150, (200, 220, 250), -1)
    cv2.circle(rysunek, (250, 270), 15, (0, 0, 200), -1)
    cv2.circle(rysunek, (350, 270), 15, (0, 0, 200), -1)
    cv2.line(rysunek, (260, 360), (340, 360), (0, 0, 0), 4)
    plik_rysunku = tmp_path / "rysunek.png"
    cv2.imwrite(str(plik_rysunku), rysunek)
    twarz = tmp_path / "twarz.jpg"
    cv2.imwrite(str(twarz), get_image("t1"))

    for plik in (biale, plik_rysunku):
        assert not reporterzy.czy_twarz(plik)
        with pytest.raises(BladMagazynu, match="nie wykryto twarzy"):
            reporterzy.dodaj_reportera("Anna", [str(twarz), str(plik)], folder)
    assert reporterzy.wczytaj_reporterow(folder) == []
    assert not (folder / "reporterzy").exists()
    assert reporterzy.czy_twarz(twarz)
    assert reporterzy.dodaj_reportera("Anna", [str(twarz)], folder)["nazwa"] == "Anna"
