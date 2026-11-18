# testy okien bez pokazywania ich na ekranie

import os
import time

# "offscreen" = Qt rysuje okna w pamieci, nic nie wyskakuje na ekranie
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QDialog

from chillicenzo.atrapy import AtrapaUwierzytelniania
from chillicenzo.dane import magazyn
from chillicenzo.gui import zakladka_zadania
from chillicenzo.gui.okno_glowne import OknoGlowne, zakladki_dla_roli
from chillicenzo.gui.okno_logowania import OknoLogowania
from chillicenzo.kontrakty import (
    ROLA_ADMIN, ROLA_OPERATOR, ROLA_ZATWIERDZAJACY, Uzytkownik,
)
from chillicenzo.potoki.ffmpeg import BladFilmu


# jedna aplikacja Qt na wszystkie testy
@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


# zeby testy nie czytaly prawdziwego folderu magazyn
@pytest.fixture
def pusty_magazyn(monkeypatch):
    monkeypatch.setattr(magazyn, "wczytaj_liste", lambda: [])


# ---------- zakladki ----------

# akceptuje tylko zatwierdzajacy, retencje ustawia tylko admin
def test_zakladki_dla_roli():
    assert "Do akceptacji" in zakladki_dla_roli(ROLA_ZATWIERDZAJACY)
    assert "Do akceptacji" not in zakladki_dla_roli(ROLA_OPERATOR)
    assert "Do akceptacji" not in zakladki_dla_roli(ROLA_ADMIN)
    assert "Ustawienia i retencja" in zakladki_dla_roli(ROLA_ADMIN)
    assert "Ustawienia i retencja" not in zakladki_dla_roli(ROLA_OPERATOR)
    assert "Nowe zadanie" in zakladki_dla_roli(ROLA_OPERATOR)
    assert zakladki_dla_roli("NIEZNANA") == []


# nazwy zakladek w oknie
def nazwy_zakladek(okno):
    return [okno.zakladki.tabText(i) for i in range(okno.zakladki.count())]


# kazda rola widzi w oknie dokladnie swoje zakladki
def test_okno_pokazuje_zakladki_roli(app, pusty_magazyn):
    for rola in [ROLA_OPERATOR, ROLA_ZATWIERDZAJACY, ROLA_ADMIN]:
        okno = OknoGlowne(Uzytkownik("1", "test", rola))
        assert nazwy_zakladek(okno) == zakladki_dla_roli(rola)


# przyciski wgrywania widzi tylko operator
def test_przyciski_tylko_dla_operatora(app, pusty_magazyn):
    operator = OknoGlowne(Uzytkownik("1", "op", ROLA_OPERATOR))
    zatwierdzajacy = OknoGlowne(Uzytkownik("2", "zat", ROLA_ZATWIERDZAJACY))
    assert not operator.zakladka_zadania.przycisk_wgraj.isHidden()
    assert zatwierdzajacy.zakladka_zadania.przycisk_wgraj.isHidden()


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


# puste pola = blad bez pytania uwierzytelniania
def test_puste_pola(app):
    okno = OknoLogowania(AtrapaUwierzytelniania())
    zaloguj(okno, "", "", "")
    assert okno.uzytkownik is None
    assert "6-cyfrowy" in okno.etykieta_bledu.text()


# w pole kodu nie da sie wpisac liter
def test_kod_tylko_cyfry(app):
    okno = OknoLogowania(AtrapaUwierzytelniania())
    okno.pole_kod.setFocus()
    okno.pole_kod.insert("12ab34")
    assert okno.pole_kod.text().isdigit() or okno.pole_kod.text() == ""


# ---------- wgrywanie w watku ----------

# podczas wgrywania przyciski sa zablokowane, a pasek widoczny; potem wszystko wraca
def test_wgrywanie_w_watku(app, pusty_magazyn, monkeypatch):
    def wolne_wgrywanie(sciezka):
        time.sleep(0.3)  # udajemy duzy plik

    monkeypatch.setattr(magazyn, "wgraj_film", wolne_wgrywanie)
    monkeypatch.setattr(zakladka_zadania.QFileDialog, "getOpenFileName",
                        lambda *args: ("film.mp4", ""))

    okno = OknoGlowne(Uzytkownik("1", "op", ROLA_OPERATOR))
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
