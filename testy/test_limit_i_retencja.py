# limit dlugosci wgrywanego filmu (30 min) i retencja oryginalow w sytuacjach brzegowych:
# wyscig retencji ze startem zadania, film nadawany na zywo, plik otwarty w innym watku, archiwum w oknie

import logging
import subprocess
import time

import pytest

from chillicenzo.dane import magazyn
from chillicenzo.dane.magazyn import BladMagazynu
from chillicenzo.kontrakty import (
    MAKS_DLUGOSC_FILMU_S, STATUS_DO_AKCEPTACJI, STATUS_OCZEKUJE, STATUS_ODRZUCONY, STATUS_PRZETWARZANIE,
    TOLERANCJA_DLUGOSCI_S, UstawieniaZadania,
)
from chillicenzo.potoki.broker import uruchom
from chillicenzo.potoki.ffmpeg import BladFilmu, odczytaj_film
from chillicenzo.uslugi import zadania
from conftest import wymaga_ffmpeg

tylko_windows = pytest.mark.skipif(not hasattr(subprocess, "CREATE_NO_WINDOW"), reason="tylko Windows")


# ---------- limit 30 minut ----------

def udawany_film(monkeypatch, dlugosc):
    monkeypatch.setattr(magazyn, "odczytaj_film",
                        lambda sciezka: {"kodek": "h264", "szerokosc": 1920, "wysokosc": 1080, "dlugosc": dlugosc})


# film "na rowne 30:00" bywa o ulamek sekundy dluzszy (zaokraglenie w kontenerze): miesci sie w tolerancji
def test_limit_z_tolerancja(monkeypatch, tmp_path):
    assert MAKS_DLUGOSC_FILMU_S == 1800
    udawany_film(monkeypatch, 1800 + TOLERANCJA_DLUGOSCI_S - 0.1)
    assert magazyn.sprawdz_film(tmp_path / "film.mp4")["dlugosc"] > 1800


# dluzszy film odrzucamy z czytelnym komunikatem (z jego dlugoscia i limitem)
def test_za_dlugi_film_z_opisem(monkeypatch, tmp_path):
    udawany_film(monkeypatch, 1800 + TOLERANCJA_DLUGOSCI_S + 0.1)
    with pytest.raises(BladFilmu, match="30 minut") as blad:
        magazyn.sprawdz_film(tmp_path / "film.mp4")
    assert "30:01" in str(blad.value)


# do ilu sekund potok przycina wynik
def test_dlugosc_wyniku():
    limit = MAKS_DLUGOSC_FILMU_S + TOLERANCJA_DLUGOSCI_S
    # plik: zawsze limit, nawet jak metadane mowia, ze film jest krotszy (moga klamac)
    assert uruchom.dlugosc_wyniku(60.0, z_pliku=True) == limit
    assert uruchom.dlugosc_wyniku(None, z_pliku=True) == limit
    # osobny MP3: do dlugosci obrazu, ale nie dluzej niz limit
    assert uruchom.dlugosc_wyniku(60.0, z_pliku=True, sciezka_dzwieku="glos.mp3") == 60.0
    assert uruchom.dlugosc_wyniku(4000.0, z_pliku=True, sciezka_dzwieku="glos.mp3") == limit
    # strumien RTSP: bez limitu
    assert uruchom.dlugosc_wyniku(None, z_pliku=False) is None


def film_3s(sciezka, dzwiek):
    polecenie = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=3"]
    if dzwiek:
        polecenie += ["-f", "lavfi", "-i", "sine=duration=3"]
    polecenie += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(sciezka)]
    subprocess.run(polecenie, check=True)
    return sciezka


# twardy limit w potoku: film dluzszy niz limit (np. spreparowane metadane ominely sprawdzenie przy wgrywaniu)
# daje wynik przyciety do limitu, obraz i dzwiek; limit zmniejszamy do 1 s, zeby nie robic filmu 30 min
@wymaga_ffmpeg
@tylko_windows
@pytest.mark.parametrize("z_mowa", [False, True])
def test_potok_przycina_do_limitu(tmp_path, monkeypatch, z_mowa):
    monkeypatch.setattr(uruchom, "ATRAPY", "tak")
    monkeypatch.setattr(uruchom, "MAKS_DLUGOSC_FILMU_S", 1)
    monkeypatch.setattr(uruchom, "TOLERANCJA_DLUGOSCI_S", 0)
    wejscie = film_3s(tmp_path / "wej.mp4", dzwiek=True)
    ustawienia = UstawieniaZadania(moduluj_glos=z_mowa)

    wynik = uruchom.przetworz_film(wejscie, tmp_path / "wyj.mp4", ustawienia)

    # bez limitu byloby 30 klatek; nadajnik kopiuje obraz bez kodowania, wiec tnie na granicy pakietow
    # (kilka klatek zapasu)
    assert wynik["klatki"] <= 15
    assert odczytaj_film(tmp_path / "wyj.mp4")["dlugosc"] < 1.6


# ---------- retencja ----------

def zapisz_film(folder, plik="oryginal.mp4", status=STATUS_OCZEKUJE, wiek_s=60, **pola):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / plik).write_bytes(b"x")
    film = {"nazwa": "film.mp4", "plik": plik, "dodano_czas": time.time() - wiek_s, "status": status,
            "dlugosc": 1, "rozdzielczosc": "320x240", "kodek": "H.264", "dodano": "2026-12-05 10:00", **pola}
    magazyn.zapisz_liste(magazyn.wczytaj_liste(folder) + [film], folder)
    return film


# retencja zdazyla usunac oryginal, a okno trzyma stary slownik filmu: zadanie nie rusza,
# komunikat jest czytelny, status filmu zostaje, a wynik po odrzuceniu nie znika
def test_start_zadania_po_retencji(tmp_path):
    (tmp_path / "stary_wynik.mp4").write_bytes(b"w")
    film = zapisz_film(tmp_path, status=STATUS_ODRZUCONY, wynik="stary_wynik.mp4")
    magazyn.zapisz_retencje(10, tmp_path)
    assert magazyn.usun_stare(tmp_path) == 1

    with pytest.raises(BladMagazynu, match="retencja"):
        zadania.przetworz_zadanie(film, UstawieniaZadania(), folder=tmp_path)
    with pytest.raises(BladMagazynu, match="retencja"):
        zadania.ustaw_zadanie(film, UstawieniaZadania(), tmp_path)

    aktualny = magazyn.wez_film(film["plik"], tmp_path)
    assert aktualny["status"] == STATUS_ODRZUCONY
    assert (tmp_path / "stary_wynik.mp4").exists()


# poczatek przetwarzania: status PRZETWARZANIE, stary wynik usuniety, a retencja juz tego filmu nie rusza
def test_rozpocznij_przetwarzanie(tmp_path):
    (tmp_path / "stary_wynik.mp4").write_bytes(b"w")
    zapisz_film(tmp_path, status=STATUS_ODRZUCONY, wynik="stary_wynik.mp4", blad="cos")
    magazyn.zapisz_retencje(10, tmp_path)

    film = magazyn.rozpocznij_przetwarzanie("oryginal.mp4", tmp_path)

    assert film["status"] == STATUS_PRZETWARZANIE
    assert film["wynik"] == "" and film["blad"] == ""
    assert not (tmp_path / "stary_wynik.mp4").exists()
    assert magazyn.usun_stare(tmp_path) == 0
    assert (tmp_path / "oryginal.mp4").exists()


# film nadawany na zywo (status sie nie zmienia) jest chroniony do konca nadawania, potem retencja go usuwa
def test_ochrona_w_trakcie_strumienia(tmp_path):
    (tmp_path / "glos.mp3").write_bytes(b"m")
    zapisz_film(tmp_path, dzwiek="glos.mp3")
    magazyn.zapisz_retencje(10, tmp_path)

    with magazyn.chron_przed_retencja("oryginal.mp4", tmp_path) as film:
        assert film["plik"] == "oryginal.mp4"
        # drugi strumien z tego samego filmu naraz: ochrona liczy uzycia
        with magazyn.chron_przed_retencja("oryginal.mp4", tmp_path):
            pass
        assert magazyn.usun_stare(tmp_path) == 0
        assert (tmp_path / "oryginal.mp4").exists() and (tmp_path / "glos.mp3").exists()

    assert magazyn.w_uzyciu == {}
    assert magazyn.usun_stare(tmp_path) == 1
    assert not (tmp_path / "oryginal.mp4").exists() and not (tmp_path / "glos.mp3").exists()

    # po retencji strumienia z tego filmu nie da sie juz zaczac
    with pytest.raises(BladMagazynu, match="retencja"):
        with magazyn.chron_przed_retencja("oryginal.mp4", tmp_path):
            pass


# plik otwarty w innym watku (np. odszyfrowywany do podgladu) na Windows nie da sie usunac:
# retencja probuje znowu w nastepnym cyklu, a w logu jest tylko jedno ostrzezenie
@tylko_windows
def test_otwarty_plik(tmp_path, caplog):
    zapisz_film(tmp_path)
    magazyn.zapisz_retencje(10, tmp_path)
    magazyn.zgloszone_bledy_retencji.clear()

    with caplog.at_level(logging.WARNING, logger=magazyn.log.name):
        with open(tmp_path / "oryginal.mp4", "rb"):
            assert magazyn.usun_stare(tmp_path) == 0
            assert magazyn.usun_stare(tmp_path) == 0
        assert (tmp_path / "oryginal.mp4").exists()
        assert not magazyn.wczytaj_liste(tmp_path)[0].get("oryginal_usuniety")
        assert len([r for r in caplog.records if "oryginal.mp4" in r.getMessage()]) == 1

        assert magazyn.usun_stare(tmp_path) == 1
    assert not (tmp_path / "oryginal.mp4").exists()
    assert magazyn.zgloszone_bledy_retencji == set()


# MP3 dodane do filmu juz po usunieciu oryginalu (wyscig przy ustawianiu zadania) nie zostaje na zawsze
def test_pozostale_mp3_po_retencji(tmp_path):
    (tmp_path / "pozniejsze.mp3").write_bytes(b"m")
    zapisz_film(tmp_path, oryginal_usuniety=True, dzwiek="pozniejsze.mp3")
    (tmp_path / "oryginal.mp4").unlink()

    assert magazyn.usun_stare(tmp_path) == 0
    assert not (tmp_path / "pozniejsze.mp3").exists()
    assert magazyn.wczytaj_liste(tmp_path)[0]["dzwiek"] == ""


# caly obieg w oknie: konto "archiwum" oglada oryginal, mija czas retencji, zegar okna wola retencje,
# oryginal znika z dysku, w archiwum jest "usuniety (retencja)", a odtwarzacz konczy i kasuje jawna kopie
def test_retencja_w_oknie_archiwum(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from chillicenzo.gui.okno_glowne import OknoGlowne
    from chillicenzo.kontrakty import ROLA_ARCHIWUM, Uzytkownik

    app = QApplication.instance() or QApplication([])
    prawdziwe_wczytaj, prawdziwe_usun = magazyn.wczytaj_liste, magazyn.usun_stare
    monkeypatch.setattr(magazyn, "wczytaj_liste", lambda folder=tmp_path: prawdziwe_wczytaj(folder))
    monkeypatch.setattr(magazyn, "usun_stare", lambda: prawdziwe_usun(tmp_path))
    (tmp_path / "wynik.mp4").write_bytes(b"w")
    zapisz_film(tmp_path, status=STATUS_DO_AKCEPTACJI, wiek_s=0, wynik="wynik.mp4")
    magazyn.zapisz_retencje(5, tmp_path)

    okno = OknoGlowne(Uzytkownik("2", "archiwum", ROLA_ARCHIWUM))
    okno.zegar_retencji.stop()
    archiwum = okno.zakladki.currentWidget()
    assert archiwum.tabela.item(0, 6).text() == "zaszyfrowany"
    # udajemy, ze odtwarzacz gra podglad oryginalu (zaszyfrowany plik podgladu w folderze tymczasowym)
    kopia = tmp_path / magazyn.FOLDER_TYMCZASOWY / "kopia.mp4"
    kopia.parent.mkdir()
    kopia.write_bytes(b"x")
    archiwum.odtwarzacz.plik, archiwum.odtwarzacz.podglad = "oryginal.mp4", kopia

    # przed uplywem retencji nic sie nie dzieje
    okno.sprawdz_retencje()
    assert (tmp_path / "oryginal.mp4").exists() and kopia.exists()

    # po uplywie
    filmy = prawdziwe_wczytaj(tmp_path)
    filmy[0]["dodano_czas"] -= 10
    magazyn.zapisz_liste(filmy, tmp_path)
    okno.sprawdz_retencje()
    app.processEvents()

    assert not (tmp_path / "oryginal.mp4").exists()
    assert (tmp_path / "wynik.mp4").exists()
    assert archiwum.tabela.item(0, 6).text() == "usunięty (retencja)"
    assert archiwum.odtwarzacz.plik is None
    assert not kopia.exists()
    okno.close()


# zakladka "Zadania" pokazuje limit, zanim ktos wybierze plik
def test_wymagania_widoczne_przed_wgraniem(monkeypatch):
    from PySide6.QtWidgets import QApplication

    from chillicenzo.gui.zakladka_zadania import ZakladkaZadania

    QApplication.instance() or QApplication([])
    monkeypatch.setattr(magazyn, "wczytaj_liste", lambda: [])
    zakladka = ZakladkaZadania(True)
    assert "30 minut" in zakladka.napis_wymagan.text()
    assert not zakladka.napis_wymagan.isHidden()
    assert "30 minut" in zakladka.przycisk_wgraj.accessibleDescription()
    assert ZakladkaZadania(False).napis_wymagan.isHidden()
