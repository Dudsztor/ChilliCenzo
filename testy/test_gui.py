# testy okien bez pokazywania ich na ekranie

import os
import time

# "offscreen" = Qt rysuje okna w pamieci, nic nie wyskakuje na ekranie
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QDialog

from chillicenzo.atrapy import AtrapaUwierzytelniania
from chillicenzo.dane import magazyn, reporterzy
from chillicenzo.gui import zakladka_zadania
from chillicenzo.gui.okno_glowne import OknoGlowne, zakladki_dla_roli
from chillicenzo.gui.okno_logowania import OknoLogowania
from chillicenzo.kontrakty import ROLA_ADMIN, ROLA_ARCHIWUM, Uzytkownik
from chillicenzo.potoki.ffmpeg import BladFilmu
from conftest import jest_ffmpeg, zrob_film


# jedna aplikacja Qt na wszystkie testy
@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


# retencja i ustawienia nigdy nie moga dotknac prawdziwego folderu magazyn
@pytest.fixture(autouse=True)
def bez_prawdziwej_retencji(monkeypatch):
    monkeypatch.setattr(magazyn, "usun_stare", lambda: 0)
    monkeypatch.setattr(magazyn, "wczytaj_retencje", lambda: magazyn.DOMYSLNA_RETENCJA)
    # zakladka "Na zywo" nie moze czytac prawdziwej listy strumieni (testy maja inny klucz szyfrowania)
    monkeypatch.setattr(magazyn, "wczytaj_strumienie", lambda: [])


# zeby testy nie czytaly prawdziwego folderu magazyn
@pytest.fixture
def pusty_magazyn(monkeypatch):
    monkeypatch.setattr(magazyn, "wczytaj_liste", lambda: [])
    monkeypatch.setattr(magazyn, "wczytaj_strumienie", lambda: [])
    monkeypatch.setattr(reporterzy, "wczytaj_reporterow", lambda: [])


# ---------- zakladki ----------

# admin widzi wszystkie zakladki, konto "archiwum" tylko archiwum
def test_zakladki_dla_roli():
    assert zakladki_dla_roli(ROLA_ADMIN) == [
        "Zadania", "Nowe zadanie", "Na żywo", "Do akceptacji", "Zaakceptowane", "Archiwum", "Reporterzy", "Statystyki",
        "Ustawienia i retencja", "Użytkownicy",
    ]
    assert zakladki_dla_roli(ROLA_ARCHIWUM) == ["Archiwum"]
    assert zakladki_dla_roli("NIEZNANA") == []


# nazwy zakladek w oknie
def nazwy_zakladek(okno):
    return [okno.zakladki.tabText(i) for i in range(okno.zakladki.count())]


# admin widzi w oknie swoje zakladki i przyciski wgrywania
def test_okno_admina(app, pusty_magazyn):
    okno = OknoGlowne(Uzytkownik("1", "admin", ROLA_ADMIN))
    assert nazwy_zakladek(okno) == zakladki_dla_roli(ROLA_ADMIN)
    assert not okno.zakladka_zadania.przycisk_wgraj.isHidden()
    assert okno.zakladka_nowe_zadanie is not None


# archiwum pokazuje wszystkie oryginaly z magazynu, a "Do akceptacji" nie ma juz przelacznika na oryginal
def test_archiwum(app, monkeypatch):
    from chillicenzo.gui.zakladka_archiwum import ZakladkaArchiwum
    from chillicenzo.gui.zakladka_do_akceptacji import ZakladkaDoAkceptacji
    filmy = [
        {"nazwa": "a.mp4", "plik": "1.mp4", "dlugosc": 65, "rozdzielczosc": "1920x1080", "kodek": "H.264",
         "status": "OCZEKUJE", "dodano": "2026-12-01 10:00"},
        {"nazwa": "b.mp4", "plik": "2.mp4", "dlugosc": 5, "rozdzielczosc": "3840x2160", "kodek": "H.265",
         "status": "DO_AKCEPTACJI", "dodano": "2026-12-01 11:00", "wynik": "3.mp4"},
    ]
    monkeypatch.setattr(magazyn, "wczytaj_liste", lambda: filmy)
    archiwum = ZakladkaArchiwum()
    assert archiwum.tabela.rowCount() == 2
    assert archiwum.tabela.item(0, 0).text() == "a.mp4"
    assert archiwum.tabela.item(0, 2).text() == "1:05"
    assert not hasattr(archiwum, "tabela_strumieni")  # historia strumieni jest tylko w zakladce "Na zywo"
    assert not hasattr(ZakladkaDoAkceptacji(Uzytkownik("1", "admin", ROLA_ADMIN)), "pole_oryginal")


# oryginaly odtwarza tylko konto "archiwum", admin widzi sama liste
def test_archiwum_tylko_konto_archiwum(app, pusty_magazyn):
    admin = OknoGlowne(Uzytkownik("1", "admin", ROLA_ADMIN))
    archiwum_admina = admin.zakladki.widget(nazwy_zakladek(admin).index("Archiwum"))
    assert archiwum_admina.odtwarzacz is None

    konto = OknoGlowne(Uzytkownik("2", "archiwum", ROLA_ARCHIWUM))
    assert nazwy_zakladek(konto) == ["Archiwum"]
    assert konto.zakladki.widget(0).odtwarzacz is not None


# film po retencji: w archiwum "usuniety", w "Nowe zadanie" nie da sie go wybrac
def test_oryginal_po_retencji(app, monkeypatch):
    from chillicenzo.gui.zakladka_archiwum import ZakladkaArchiwum
    filmy = [{"nazwa": "a.mp4", "plik": "1.mp4", "dlugosc": 5, "rozdzielczosc": "320x240", "kodek": "H.264",
              "status": "OCZEKUJE", "dodano": "2026-12-01 10:00", "oryginal_usuniety": True}]
    monkeypatch.setattr(magazyn, "wczytaj_liste", lambda: filmy)
    monkeypatch.setattr(reporterzy, "wczytaj_reporterow", lambda: [])
    archiwum = ZakladkaArchiwum(True)
    assert archiwum.tabela.item(0, 6).text() == "usunięty (retencja)"
    okno = OknoGlowne(Uzytkownik("1", "admin", ROLA_ADMIN))
    assert okno.zakladka_nowe_zadanie.filmy == []


# zaakceptowane filmy maja swoja zakladke
def test_zaakceptowane(app, monkeypatch):
    from chillicenzo.gui.zakladka_zaakceptowane import ZakladkaZaakceptowane
    filmy = [
        {"nazwa": "a.mp4", "plik": "1.mp4", "status": "ZAAKCEPTOWANY", "dodano": "dzis", "wynik": "w1.mp4",
         "rozdzielczosc": "320x240", "usuniete_slowa": 3, "decyzja": "admin"},
        {"nazwa": "b.mp4", "plik": "2.mp4", "status": "DO_AKCEPTACJI", "dodano": "dzis", "wynik": "w2.mp4",
         "rozdzielczosc": "320x240"},
    ]
    monkeypatch.setattr(magazyn, "wczytaj_liste", lambda: filmy)
    zakladka = ZakladkaZaakceptowane()
    assert [f["nazwa"] for f in zakladka.filmy] == ["a.mp4"]
    assert "słów: 3" in zakladka.napis_info.text()
    assert zakladka.przycisk_zapisz.isEnabled()


# statystyki licza slowa, wydajnosc i dane
def test_zakladka_statystyki(app, monkeypatch):
    from chillicenzo.gui.zakladka_statystyki import ZakladkaStatystyki
    filmy = [{"nazwa": "a.mp4", "plik": "1.mp4", "status": "ZAAKCEPTOWANY", "wynik": "w.mp4", "dlugosc": 60,
              "czas_przetwarzania_dokladny": 30.0, "usuniete_slowa": 7, "klatki": 1800,
              "rozmiar": 10 * 1024 * 1024, "rozmiar_wyniku": 5 * 1024 * 1024},
             {"nazwa": "b.mp4", "plik": "2.mp4", "status": "DO_AKCEPTACJI", "wynik": "w2.mp4", "dlugosc": 30,
              "czas_przetwarzania_dokladny": 30.0, "usuniete_slowa": 2, "klatki": 900,
              "rozmiar": 20 * 1024 * 1024, "rozmiar_wyniku": 5 * 1024 * 1024},
             {"nazwa": "c.mp4", "plik": "3.mp4", "status": "OCZEKUJE", "dlugosc": 10}]
    monkeypatch.setattr(magazyn, "wczytaj_liste", lambda: filmy)
    zakladka = ZakladkaStatystyki()
    # na poczatku statystyki globalne: wszystkie filmy razem
    assert zakladka.pole_film.count() == 3  # wszystkie + dwa przetworzone (c.mp4 nie ma wyniku)
    assert zakladka.wybrany_film() is None
    assert zakladka.napisy["usuniete_slowa"].text() == "9"
    assert zakladka.napisy["szybkosc"].text() == "1.50×"
    assert zakladka.napisy["filmy"].text() == "3"
    assert zakladka.napisy["bajty_wejscia"].text() == "30.0 MB"
    assert zakladka.tabela.rowCount() == 2
    assert not zakladka.napisy["filmy"].isHidden() and zakladka.napisy["status"].isHidden()

    # jeden film: tylko jego liczby, wiersze globalne znikaja, pojawia sie status
    zakladka.pole_film.setCurrentIndex(1)
    assert zakladka.wybrany_film()["nazwa"] == "a.mp4"
    assert zakladka.napisy["usuniete_slowa"].text() == "7"
    assert zakladka.napisy["szybkosc"].text() == "2.00×"
    assert zakladka.napisy["klatki_na_sekunde"].text() == "60.0 kl/s"
    assert zakladka.napisy["bajty_wejscia"].text() == "10.0 MB"
    assert zakladka.napisy["status"].text() == "ZAAKCEPTOWANY"
    assert zakladka.napisy["filmy"].isHidden() and not zakladka.napisy["status"].isHidden()
    assert zakladka.tabela.rowCount() == 2  # tabela dalej pokazuje wszystkie przetworzone

    # odswiezenie (np. powrot na zakladke) zostawia wybor, a po zniknieciu filmu wraca do globalnych
    zakladka.pole_film.setCurrentIndex(2)
    zakladka.odswiez()
    assert zakladka.wybrany_film()["nazwa"] == "b.mp4"
    assert zakladka.napisy["usuniete_slowa"].text() == "2"
    del filmy[1]
    zakladka.odswiez()
    assert zakladka.wybrany_film() is None
    assert zakladka.napisy["usuniete_slowa"].text() == "7"


# retencja w formularzu: jednostki i granice
def test_zakladka_ustawienia(app, monkeypatch):
    from chillicenzo.gui import zakladka_ustawienia
    assert zakladka_ustawienia.na_jednostke(7 * 24 * 3600) == (7, 3)
    assert zakladka_ustawienia.na_jednostke(90) == (90, 0)
    assert zakladka_ustawienia.opis_czasu(3725) == "1 h 2 min 5 s"
    zapisane = []
    monkeypatch.setattr(magazyn, "zapisz_retencje", zapisane.append)
    zakladka = zakladka_ustawienia.ZakladkaUstawienia()
    assert zakladka.sekundy() == 7 * 24 * 3600
    # 8 dni to za duzo, nic nie zapisujemy
    monkeypatch.setattr(zakladka_ustawienia.QMessageBox, "warning", lambda *args: None)
    zakladka.pole_liczba.setValue(8)
    zakladka.zapisz()
    assert zapisane == []
    zakladka.pole_liczba.setValue(2)
    zakladka.zapisz()
    assert zapisane == [2 * 24 * 3600]



# odtwarzacz w "Do akceptacji" gra na obecnych domyslnych glosnikach Windows,
# a nie na tych, ktore byly domyslne przy starcie programu
def test_dzwiek_na_domyslne_glosniki(app, monkeypatch):
    from PySide6.QtMultimedia import QAudioDevice, QMediaDevices
    from chillicenzo.gui import zakladka_do_akceptacji
    monkeypatch.setattr(magazyn, "wczytaj_liste", lambda: [])
    zakladka = zakladka_do_akceptacji.ZakladkaDoAkceptacji(Uzytkownik("1", "admin", ROLA_ADMIN))
    odtwarzacz = zakladka.odtwarzacz
    odtwarzacz.dzwiek.setDevice(QAudioDevice())  # jak urzadzenie, ktorego juz nie ma
    odtwarzacz.ustaw_glosniki()
    assert odtwarzacz.dzwiek.device() == QMediaDevices.defaultAudioOutput()

# ---------- logowanie ----------

# wpisuje dane do okna logowania i klika Zaloguj
def zaloguj(okno, login, haslo, kod):
    okno.pole_login.setText(login)
    okno.pole_haslo.setText(haslo)
    okno.pole_kod.setText(kod)
    okno.zaloguj()


# poprawne dane = okno zamyka sie z uzytkownikiem
def test_dobre_logowanie(app):
    okno = OknoLogowania(AtrapaUwierzytelniania())
    zaloguj(okno, "admin", "haslo", "000000")
    assert okno.result() == QDialog.Accepted
    assert okno.uzytkownik.rola == ROLA_ADMIN


# zly kod 2FA = blad i okno dalej otwarte
def test_zly_kod(app):
    okno = OknoLogowania(AtrapaUwierzytelniania())
    zaloguj(okno, "admin", "haslo", "123456")
    assert okno.uzytkownik is None
    assert okno.etykieta_bledu.text() != ""
    assert okno.pole_kod.text() == ""  # kod wyczyszczony


# sa tylko konta admin i archiwum (z dowolnym haslem)
def test_tylko_admin_i_archiwum(app):
    okno = OknoLogowania(AtrapaUwierzytelniania())
    zaloguj(okno, "operator", "haslo", "000000")
    assert okno.uzytkownik is None
    assert "Nie ma takiego konta" in okno.etykieta_bledu.text()

    okno = OknoLogowania(AtrapaUwierzytelniania())
    zaloguj(okno, "archiwum", "cokolwiek", "000000")
    assert okno.uzytkownik.rola == ROLA_ARCHIWUM


# puste pola = blad bez pytania uwierzytelniania
def test_puste_pola(app):
    okno = OknoLogowania(AtrapaUwierzytelniania())
    zaloguj(okno, "", "", "")
    assert okno.uzytkownik is None
    assert "6-cyfrowy" in okno.etykieta_bledu.text()


# w pole kodu: cyfry albo kod zapasowy (litery, cyfry, kreska), innych znakow nie da sie wpisac
def test_pole_kodu(app):
    okno = OknoLogowania(AtrapaUwierzytelniania())
    okno.pole_kod.insert("AB2C-D3EF")
    assert okno.pole_kod.text() == "AB2C-D3EF"
    okno.pole_kod.clear()
    okno.pole_kod.insert("12 #4")
    assert " " not in okno.pole_kod.text() and "#" not in okno.pole_kod.text()
    # zla postac kodu: blad bez pytania uwierzytelniania
    zaloguj(okno, "admin", "haslo", "1234")
    assert "XXXX-XXXX" in okno.etykieta_bledu.text()


# ---------- wgrywanie w watku ----------

# podczas wgrywania przyciski sa zablokowane, a pasek widoczny; potem wszystko wraca
def test_wgrywanie_w_watku(app, pusty_magazyn, monkeypatch):
    def wolne_wgrywanie(sciezka):
        time.sleep(0.3)  # udajemy duzy plik

    monkeypatch.setattr(magazyn, "wgraj_film", wolne_wgrywanie)
    monkeypatch.setattr(zakladka_zadania.QFileDialog, "getOpenFileName",
                        lambda *args: ("film.mp4", ""))

    okno = OknoGlowne(Uzytkownik("1", "admin", ROLA_ADMIN))
    zakladka = okno.zakladka_zadania
    zakladka.wgraj()

    # w trakcie
    assert zakladka.trwa_wgrywanie()
    assert not zakladka.przycisk_wgraj.isEnabled()
    assert not zakladka.pasek.isHidden()

    # czekamy az watek skonczy i Qt obsluzy sygnal finished
    zakladka.watek.wait()
    app.processEvents()

    # po
    assert not zakladka.trwa_wgrywanie()
    assert zakladka.przycisk_wgraj.isEnabled()
    assert zakladka.pasek.isHidden()


# blad w watku trafia do okna jako tekst
def test_blad_w_watku(app, monkeypatch):
    def zly_film(sciezka):
        raise BladFilmu("Film jest dłuższy niż 30 minut.")

    monkeypatch.setattr(magazyn, "wgraj_film", zly_film)
    watek = zakladka_zadania.WatekWgrywania("film.mp4")
    bledy = []
    watek.blad.connect(bledy.append)
    watek.run()  # wywolujemy run() wprost, bez osobnego watku
    assert bledy == ["Film jest dłuższy niż 30 minut."]


# "Reporterzy": kazde wybranie dopisuje zdjecia (moga byc z roznych folderow), zle zdjecia sa pomijane,
# a "Usun zdjecia" czysci wybor bez restartu aplikacji
def test_reporterzy_zdjecia(app, monkeypatch):
    from chillicenzo.gui import zakladka_reporterzy
    from chillicenzo.kontrakty import MAKS_ZDJEC_REPORTERA

    def sprawdz(plik):
        if "zle" in plik:
            raise magazyn.BladMagazynu(f"Na zdjęciu {plik} nie wykryto twarzy.")

    ostrzezenia = []
    monkeypatch.setattr(reporterzy, "wczytaj_reporterow", lambda: [])
    monkeypatch.setattr(reporterzy, "sprawdz_zdjecie", sprawdz)
    monkeypatch.setattr(zakladka_reporterzy.QMessageBox, "warning", lambda *a: ostrzezenia.append(a[2]))
    zakladka = zakladka_reporterzy.ZakladkaReporterzy()
    assert not zakladka.przycisk_usun_zdjecia.isEnabled()

    zakladka.dodaj_zdjecia(["a/anna1.png", "a/zle.png"])
    assert zakladka.pliki == ["a/anna1.png"]
    assert "nie wykryto twarzy" in ostrzezenia[-1]
    # drugie wybranie dopisuje (inny folder), to samo zdjecie nie wchodzi dwa razy
    zakladka.dodaj_zdjecia(["b/anna2.png", "a/anna1.png"])
    assert zakladka.pliki == ["a/anna1.png", "b/anna2.png"]
    assert zakladka.napis_plikow.text().startswith(f"2 z {MAKS_ZDJEC_REPORTERA}: anna1.png, anna2.png")
    assert zakladka.przycisk_usun_zdjecia.isEnabled()
    # ponad limit nie da sie dodac
    zakladka.dodaj_zdjecia([f"c/{i}.png" for i in range(20)])
    assert len(zakladka.pliki) == MAKS_ZDJEC_REPORTERA
    assert "najwyżej" in ostrzezenia[-1]

    zakladka.usun_zdjecia()
    assert zakladka.pliki == [] and zakladka.napis_plikow.text() == "brak"
    assert not zakladka.przycisk_usun_zdjecia.isEnabled()
    zakladka.dodaj_zdjecia(["d/nowe.png"])
    assert zakladka.pliki == ["d/nowe.png"]


# po Starcie nie da sie zmienic reportera, formatu ani rozdzielczosci (do konca przetwarzania)
def test_nowe_zadanie_blokada_po_starcie(app, monkeypatch):
    from chillicenzo.gui import zakladka_nowe_zadanie

    class Sygnal:
        def connect(self, funkcja):
            pass

    class WatekAtrapa:
        postep = blad = gotowe = finished = Sygnal()

        def __init__(self, *argumenty):
            pass

        def start(self):
            pass

        def isRunning(self):
            return True

    film = {"nazwa": "a.mp4", "plik": "a.mp4", "status": "OCZEKUJE", "dodano": "dzis", "dlugosc": 5,
            "rozdzielczosc": "320x240", "kodek": "H.264"}
    monkeypatch.setattr(magazyn, "wczytaj_liste", lambda: [film])
    monkeypatch.setattr(reporterzy, "wczytaj_reporterow", lambda: [])
    monkeypatch.setattr(zakladka_nowe_zadanie, "WatekZadania", WatekAtrapa)
    zakladka = zakladka_nowe_zadanie.ZakladkaNoweZadanie()
    pola = [zakladka.pole_reporter, zakladka.pole_format, zakladka.pole_rozdzielczosc,
            zakladka.pole_film, zakladka.przycisk_mp3, zakladka.przycisk_bez_mp3,
            zakladka.pole_twarze, zakladka.pole_tekst, zakladka.pole_glos, zakladka.pole_poltony]
    assert all(pole.isEnabled() for pole in pola)

    zakladka.start()
    assert not any(pole.isEnabled() for pole in pola)
    assert not zakladka.przycisk_start.isEnabled()

    zakladka.koniec_watku()
    assert all(pole.isEnabled() for pole in pola)
    assert zakladka.przycisk_start.isEnabled()


# ---------- nowe zadanie ----------

# w "Nowe zadanie" mozna wybrac wgrany film i reportera z listy, nie ma probki glosu
def test_nowe_zadanie_listy(app, monkeypatch):
    filmy = []
    for nazwa, status in [("a.mp4", "OCZEKUJE"), ("b.mp4", "DO_AKCEPTACJI"), ("c.mp4", "ODRZUCONY")]:
        filmy.append({"nazwa": nazwa, "plik": nazwa, "status": status, "dodano": "dzis", "dlugosc": 5,
                      "rozdzielczosc": "320x240", "kodek": "H.264", "wynik": "w.mp4"})
    monkeypatch.setattr(magazyn, "wczytaj_liste", lambda: filmy)
    monkeypatch.setattr(reporterzy, "wczytaj_reporterow",
                        lambda: [{"id": "r1", "nazwa": "Anna", "pliki": ["reporterzy/r1/x.jpg"]}])

    okno = OknoGlowne(Uzytkownik("1", "admin", ROLA_ADMIN))
    zakladka = okno.zakladka_nowe_zadanie

    # do wyboru tylko filmy, ktore mozna przetworzyc
    assert [f["nazwa"] for f in zakladka.filmy] == ["a.mp4", "c.mp4"]
    assert zakladka.pole_film.isEnabled()
    assert not hasattr(zakladka, "pole_plik")  # nie ma juz opcji "Nowy plik"

    # reporter z listy trafia do ustawien
    assert zakladka.pole_reporter.count() == 2
    assert zakladka.ustawienia().zdjecia_reportera == []
    zakladka.pole_reporter.setCurrentIndex(1)
    assert zakladka.ustawienia().zdjecia_reportera[0].endswith("x.jpg")

    # nie ma juz pola na probke glosu
    assert not hasattr(zakladka, "probka_glosu")

    # osobny dzwiek MP3 mozna wybrac i wyczyscic
    zakladka.pole_mp3.setText("glos.mp3")
    zakladka.wyczysc()
    assert zakladka.pole_mp3.text() == ""



# ---------- odtwarzacz ----------

# odtwarzacz Qt nie umie H.265, wiec taki oryginal zamieniamy na H.264 tylko do podgladu
@pytest.mark.skipif(not jest_ffmpeg, reason="brak FFmpeg w PATH")
def test_podglad_h265(app, tmp_path, monkeypatch):
    from chillicenzo.gui import odtwarzacz
    from chillicenzo.potoki.ffmpeg import odczytaj_film
    folder = tmp_path / "magazyn"
    film = magazyn.wgraj_film(zrob_film(tmp_path / "h265.mp4", kodek="libx265"), folder)
    from chillicenzo.dane import serwer_plikow, szyfrowanie

    watek = odtwarzacz.WatekPodgladu(1, film["plik"], folder)
    gotowe = []
    bledy = []
    watek.gotowe.connect(lambda *wynik: gotowe.append(wynik))
    watek.blad.connect(lambda nr, tekst: bledy.append(tekst))
    watek.run()  # wprost, bez osobnego watku

    assert bledy == []
    nr, adres, podglad, dlugosc_ms = gotowe[0]
    # podglad H.264 gramy z lokalnego adresu, dlugosc znamy z ffprobe (Qt jej nie podaje dla takiego pliku)
    assert adres.startswith("http://127.0.0.1:")
    assert odczytaj_film(adres)["kodek"] == "h264"
    assert 500 < dlugosc_ms < 3000
    # na dysku jest tylko zaszyfrowany podglad, jawnego oryginalu H.265 ani jawnego podgladu nie bylo
    assert [p.name for p in (folder / magazyn.FOLDER_TYMCZASOWY).iterdir()] == [os.path.basename(podglad)]
    assert szyfrowanie.czy_zaszyfrowany(podglad)

    # odtwarzacz po zatrzymaniu cofa adres i usuwa podglad
    gracz = odtwarzacz.Odtwarzacz()
    gracz.film_gotowy(gracz.nr, adres, podglad, dlugosc_ms)
    assert gracz.suwak.maximum() == dlugosc_ms
    gracz.zatrzymaj()
    assert not os.path.exists(podglad)
    assert serwer_plikow.pliki == {}


# film H.264 gramy prosto z magazynu: lokalny adres, zadnego pliku na dysku
@pytest.mark.skipif(not jest_ffmpeg, reason="brak FFmpeg w PATH")
def test_podglad_h264_bez_kopii(app, tmp_path):
    from chillicenzo.gui import odtwarzacz
    folder = tmp_path / "magazyn"
    film = magazyn.wgraj_film(zrob_film(tmp_path / "h264.mp4"), folder)
    watek = odtwarzacz.WatekPodgladu(1, film["plik"], folder)
    gotowe = []
    watek.gotowe.connect(lambda *wynik: gotowe.append(wynik))
    watek.run()

    nr, adres, podglad, dlugosc_ms = gotowe[0]
    assert adres.startswith("http://127.0.0.1:") and podglad == ""
    assert not (folder / magazyn.FOLDER_TYMCZASOWY).exists()
    magazyn.cofnij(adres)


# ---------- na zywo ----------

# zakladka "Na zywo": kazde pole z nazwa dostepna, unikalne skroty, historia ze statusem tekstem
def test_zakladka_na_zywo(app, monkeypatch):
    from PySide6.QtWidgets import QAbstractButton, QComboBox, QDoubleSpinBox, QLineEdit
    from chillicenzo.gui.zakladka_na_zywo import ZakladkaNaZywo

    strumienie = [{"id": "a1", "nazwa": "RTSP kamera", "status": "ZAKONCZONY", "uruchomil": "admin",
                   "start": "2026-12-04 10:00:00", "start_czas": 1.0, "czas_trwania": 75,
                   "opoznienie_maks_s": 11.2, "wynik": "x.mp4", "zatrzymano": True}]
    filmy = [{"nazwa": f"{status}.mp4", "plik": f"{status}.mp4", "status": status, "dodano": "2026-12-04 09:00"}
             for status in ("OCZEKUJE", "DO_AKCEPTACJI", "ZAAKCEPTOWANY", "ODRZUCONY", "PRZETWARZANIE")]
    monkeypatch.setattr(magazyn, "wczytaj_liste", lambda: filmy)
    monkeypatch.setattr(reporterzy, "wczytaj_reporterow", lambda: [])
    monkeypatch.setattr(magazyn, "wczytaj_strumienie", lambda: strumienie)
    zakladka = ZakladkaNaZywo(Uzytkownik("1", "admin", ROLA_ADMIN))

    # do wyboru tylko filmy bez ocenzurowanej wersji
    assert [f["nazwa"] for f in zakladka.filmy] == ["OCZEKUJE.mp4", "ODRZUCONY.mp4"]

    # pola bez widocznego tekstu maja nazwe dla czytnika ekranu
    for pole in [p for typ in (QLineEdit, QComboBox, QDoubleSpinBox) for p in zakladka.findChildren(typ)
                 if not p.objectName().startswith("qt_")]:  # bez wewnetrznych czesci Qt (np. pole w spinboxie)
        assert pole.accessibleName(), pole
    # skroty Alt+litera sie nie powtarzaja
    skroty = [p.text().split("&")[1][0].lower() for p in zakladka.findChildren(QAbstractButton) if "&" in p.text()]
    assert len(skroty) == len(set(skroty))
    # historia: status i ocena opoznienia tekstem, nie tylko kolorem
    assert zakladka.tabela.item(0, 1).text() == "zakończony"
    assert zakladka.tabela.item(0, 4).text() == "0:01:15"
    assert zakladka.tabela.item(0, 5).text() == "11.2 s (blisko limitu)"
    assert zakladka.tabela.item(0, 6).text() == "usunięty"  # pliku wyniku nie ma juz w magazynie
    assert zakladka.tabela.item(0, 7).text() == "zatrzymany"
    # zly adres: komunikat przy polu, strumien nie startuje
    zakladka.pole_adresu.setText("http://kamera")
    monkeypatch.setattr("chillicenzo.gui.zakladka_na_zywo.QMessageBox.warning", lambda *a: None)
    zakladka.start()
    assert not zakladka.trwa_strumien()
    assert "rtsp://" in zakladka.napis_zrodla.text()
