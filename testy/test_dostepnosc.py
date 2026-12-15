# obsluga bez myszki (WCAG 2.1): Tab przechodzi przez wszystko i nigdzie nie utyka, skroty Alt sa unikalne,
# kazdy przycisk ma skrot, tabele nie lapia Taba, kazdy element ma nazwe dla czytnika ekranu,
# odtwarzacz dziala z klawiatury, pytania maja domyslnie "Nie"

import os
import re
from collections import Counter
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QAccessible
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QApplication, QMessageBox, QTableWidget, QWidget,
)

from chillicenzo.dane import magazyn, reporterzy
from chillicenzo.gui import dostepnosc
from chillicenzo.gui.okno_glowne import OknoGlowne, tekst_skrotow
from chillicenzo.kontrakty import ROLA_ADMIN, ROLA_ARCHIWUM, Uzytkownik
from chillicenzo.uslugi.logowanie import Uwierzytelnianie

FOLDER_GUI = Path(__file__).resolve().parent.parent / "chillicenzo" / "gui"

FILMY = [
    {"nazwa": "a.mp4", "plik": "1.mp4", "dlugosc": 65, "rozdzielczosc": "1920x1080", "kodek": "H.264",
     "status": "OCZEKUJE", "dodano": "2026-12-01 10:00"},
    {"nazwa": "b.mp4", "plik": "2.mp4", "dlugosc": 5, "rozdzielczosc": "320x240", "kodek": "H.264",
     "status": "DO_AKCEPTACJI", "dodano": "2026-12-01 11:00", "wynik": "w2.mp4"},
    {"nazwa": "c.mp4", "plik": "3.mp4", "dlugosc": 5, "rozdzielczosc": "320x240", "kodek": "H.264",
     "status": "ZAAKCEPTOWANY", "dodano": "2026-12-01 12:00", "wynik": "w3.mp4", "decyzja": "admin"},
]


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


# dane w pamieci, nic z prawdziwego magazynu; odtwarzacz nie odszyfrowuje filmow
@pytest.fixture(autouse=True)
def dane(monkeypatch):
    monkeypatch.setattr(magazyn, "wczytaj_liste", lambda: [dict(f) for f in FILMY])
    monkeypatch.setattr(magazyn, "wczytaj_strumienie", lambda: [])
    monkeypatch.setattr(magazyn, "usun_stare", lambda: 0)
    monkeypatch.setattr(magazyn, "wczytaj_retencje", lambda: magazyn.DOMYSLNA_RETENCJA)
    monkeypatch.setattr(reporterzy, "wczytaj_reporterow", lambda: [{"id": "r1", "nazwa": "Anna", "pliki": ["x"]}])
    from chillicenzo.gui import odtwarzacz
    monkeypatch.setattr(odtwarzacz.Odtwarzacz, "pokaz", lambda self, plik: None)


def okno_dla(rola, tmp_path):
    login = "admin" if rola == ROLA_ADMIN else "archiwum"
    okno = OknoGlowne(Uzytkownik("1", login, rola), Uwierzytelnianie(tmp_path))
    okno.zegar_retencji.stop()
    okno.show()
    okno.activateWindow()
    QTest.qWaitForWindowActive(okno)
    return okno


# wszystkie zakladki obu rol: (rola, indeks zakladki)
PRZYPADKI = [(ROLA_ADMIN, i) for i in range(10)] + [(ROLA_ARCHIWUM, 0)]


@pytest.fixture(params=PRZYPADKI, ids=lambda p: f"{p[0]}-{p[1]}")
def zakladka(request, app, tmp_path):
    rola, indeks = request.param
    okno = okno_dla(rola, tmp_path)
    okno.zakladki.setCurrentIndex(indeks)
    app.processEvents()
    yield okno, okno.zakladki.widget(indeks), okno.zakladki.tabText(indeks)
    okno.close()


def interaktywne(korzen):
    return [w for w in korzen.findChildren(QWidget) if dostepnosc.przyjmuje_fokus(w)]


# "Na zywo": Tab przechodzi z "Strumien RTSP" (przez adres i "Sprawdz zrodlo") na "Film z magazynu",
# Spacja go wybiera, a zaznaczone zostaje zawsze dokladnie jedno zrodlo
def test_tab_dochodzi_do_filmu_z_magazynu(app, tmp_path):
    okno = okno_dla(ROLA_ADMIN, tmp_path)
    strona = okno.zakladki.widget(2)
    okno.zakladki.setCurrentIndex(2)
    app.processEvents()
    strona.wybor_rtsp.setFocus()
    odwiedzone = []
    for _ in range(4):
        QTest.keyClick(QApplication.focusWidget(), Qt.Key_Tab)
        odwiedzone.append(QApplication.focusWidget())
        if odwiedzone[-1] is strona.wybor_filmu:
            break
    assert odwiedzone[-1] is strona.wybor_filmu, [type(w).__name__ for w in odwiedzone]

    QTest.keyClick(strona.wybor_filmu, Qt.Key_Space)
    assert strona.wybor_filmu.isChecked() and not strona.wybor_rtsp.isChecked()
    assert not strona.pole_adresu.isEnabled()
    # Spacja na juz zaznaczonym niczego nie odznacza
    QTest.keyClick(strona.wybor_filmu, Qt.Key_Space)
    assert strona.wybor_filmu.isChecked() and not strona.wybor_rtsp.isChecked()
    # i z powrotem: Shift+Tab wraca na "Strumien RTSP" (adres jest teraz wylaczony)
    QTest.keyClick(strona.wybor_filmu, Qt.Key_Backtab)
    assert QApplication.focusWidget() is strona.wybor_rtsp
    QTest.keyClick(strona.wybor_rtsp, Qt.Key_Space)
    assert strona.wybor_rtsp.isChecked() and not strona.wybor_filmu.isChecked()
    assert strona.pole_adresu.isEnabled()
    okno.close()


# 2.1.1 / 2.1.2: Tab od pierwszego pola obchodzi cale okno i wraca na poczatek, po drodze trafia
# w kazdy wlaczony element zakladki
def test_tab_obchodzi_cala_zakladke(zakladka):
    okno, strona, nazwa = zakladka
    start = dostepnosc.fokus_na_poczatek(strona)
    assert start is not None, f"{nazwa}: nic nie przyjmuje fokusu"
    odwiedzone = []
    for _ in range(300):
        QTest.keyClick(QApplication.focusWidget(), Qt.Key_Tab)
        teraz = QApplication.focusWidget()
        if teraz is start:
            break
        odwiedzone.append(teraz)
    else:
        pytest.fail(f"{nazwa}: Tab nie wraca na początek (pułapka fokusu?)")
    brakujace = [w for w in interaktywne(strona) if w is not start and w not in odwiedzone]
    assert not brakujace, f"{nazwa}: Tab omija {[type(w).__name__ + ':' + w.accessibleName() for w in brakujace]}"


# 2.1.4: na jednej zakladce (razem z gora okna) kazda litera Alt najwyzej raz
def test_skroty_alt_unikalne(zakladka):
    okno, strona, nazwa = zakladka
    litery = [litera for litera, _, _ in dostepnosc.skroty_alt(strona)]
    # gora okna (poza zakladkami) tez nie moze miec tej samej litery
    gora = [litera for litera, _, cel in dostepnosc.skroty_alt(okno) if not okno.zakladki.isAncestorOf(cel)]
    powtorzone = [litera for litera, ile in Counter(litery + gora).items() if ile > 1]
    assert litery, f"{nazwa}: brak skrótów Alt"
    assert not powtorzone, f"{nazwa}: powtórzone skróty Alt {powtorzone}"


# kazdy widoczny przycisk ma Alt+litera albo dochodzi sie do niego skrotem etykiety
def test_kazdy_przycisk_ma_skrot(zakladka):
    okno, strona, nazwa = zakladka
    cele = {id(cel) for _, _, cel in dostepnosc.skroty_alt(strona)}
    # (narozniki tabel to tez przyciski, ale bez fokusu i bez akcji z klawiatury)
    bez_skrotu = [p.text() for p in strona.findChildren(QAbstractButton)
                  if p.isVisibleTo(strona) and p.focusPolicy() & Qt.TabFocus and id(p) not in cele]
    assert not bez_skrotu, f"{nazwa}: przyciski bez skrótu {bez_skrotu}"


# 2.1.2: tabele nie lapia Taba (strzalki chodza po wierszach, Tab wychodzi)
def test_tabele_bez_tab_w_srodku(zakladka):
    okno, strona, nazwa = zakladka
    for widok in strona.findChildren(QAbstractItemView):
        assert not widok.tabKeyNavigation(), f"{nazwa}: {widok.accessibleName()} łapie Tab"


# 4.1.2: kazdy element, do ktorego dochodzi Tab, ma nazwe dla czytnika ekranu
def test_nazwy_dostepne(zakladka):
    okno, strona, nazwa = zakladka
    bez_nazwy = []
    for widget in interaktywne(strona):
        interfejs = QAccessible.queryAccessibleInterface(widget)
        if not (interfejs and interfejs.text(QAccessible.Name).strip()):
            bez_nazwy.append(type(widget).__name__)
    assert not bez_nazwy, f"{nazwa}: elementy bez nazwy {bez_nazwy}"


# F1: lista skrotow zakladki wziety z prawdziwych przyciskow
def test_lista_skrotow(zakladka):
    okno, strona, nazwa = zakladka
    tekst = tekst_skrotow(strona, nazwa)
    assert "Ctrl+Shift+K" in tekst
    for litera, _, _ in dostepnosc.skroty_alt(strona):
        assert f"Alt+{litera}" in tekst


# ---------- okno glowne ----------

# Ctrl+cyfra przelacza zakladke i daje fokus jej pierwszemu polu
def test_ctrl_cyfra(app, tmp_path):
    okno = okno_dla(ROLA_ADMIN, tmp_path)
    QTest.keyClick(okno, Qt.Key_7, Qt.ControlModifier)
    assert okno.zakladki.tabText(okno.zakladki.currentIndex()) == "Reporterzy"
    assert QApplication.focusWidget() is okno.zakladki.currentWidget().pierwsze_pole
    QTest.keyClick(okno, Qt.Key_0, Qt.ControlModifier)
    assert okno.zakladki.tabText(okno.zakladki.currentIndex()) == "Użytkownicy"
    QTest.keyClick(okno, Qt.Key_1, Qt.ControlModifier)
    assert QApplication.focusWidget() is okno.zakladka_zadania.przycisk_wgraj
    okno.close()


# ramka fokusu idzie za fokusem
def test_wskaznik_fokusu(app, tmp_path):
    wskaznik = dostepnosc.wlacz_wskaznik_fokusu(app)
    okno = okno_dla(ROLA_ADMIN, tmp_path)
    okno.zakladka_zadania.przycisk_wgraj.setFocus()
    app.processEvents()
    assert wskaznik.ramka.widget() is okno.zakladka_zadania.przycisk_wgraj
    okno.zakladka_zadania.tabela.setFocus()
    app.processEvents()
    assert wskaznik.ramka.widget() is okno.zakladka_zadania.tabela
    okno.close()
    app.focusChanged.disconnect(wskaznik.zmiana_fokusu)


# Delete na tabeli zadan = usuwanie (z pytaniem), Enter = zapis wyniku
def test_delete_i_enter_na_tabeli(app, tmp_path, monkeypatch):
    from chillicenzo.gui import zakladka_zadania
    pytania, zapisy = [], []
    monkeypatch.setattr(zakladka_zadania, "potwierdz", lambda *a: pytania.append(a[1]) or False)
    monkeypatch.setattr(zakladka_zadania.ZakladkaZadania, "zapisz_wynik", lambda self: zapisy.append(1))
    okno = okno_dla(ROLA_ADMIN, tmp_path)
    tabela = okno.zakladka_zadania.tabela
    tabela.setFocus()
    tabela.selectRow(0)
    QTest.keyClick(tabela, Qt.Key_Delete)
    assert pytania == ["Usunąć film?"]
    QTest.keyClick(tabela, Qt.Key_Return)
    assert zapisy == [1]
    okno.close()


# ---------- odtwarzacz ----------

def test_odtwarzacz_z_klawiatury(app, monkeypatch):
    from chillicenzo.gui import odtwarzacz
    przelaczenia = []
    monkeypatch.setattr(odtwarzacz.Odtwarzacz, "odtworz_pauza", lambda self: przelaczenia.append(1))
    o = odtwarzacz.Odtwarzacz()
    pozycje = []
    o.odtwarzacz.setPosition = pozycje.append
    o.suwak.setRange(0, 120_000)
    o.suwak.setValue(10_000)
    o.suwak.setEnabled(True)
    o.przycisk_odtworz.setEnabled(True)
    o.show()
    o.activateWindow()
    QTest.qWaitForWindowActive(o)
    o.suwak.setFocus()

    QTest.keyClick(o.suwak, Qt.Key_Right)
    QTest.keyClick(o.suwak, Qt.Key_PageUp)
    QTest.keyClick(o.suwak, Qt.Key_Home)
    assert pozycje == [15_000, 45_000, 0]
    QTest.keyClick(o.suwak, Qt.Key_Space)
    QTest.keyClick(o.suwak, Qt.Key_K)
    assert len(przelaczenia) == 2
    # M = wycisz (fokus gdziekolwiek w odtwarzaczu)
    QTest.keyClick(o.suwak, Qt.Key_M)
    assert o.przycisk_wycisz.isChecked() and o.dzwiek.isMuted()
    QTest.keyClick(o.glosnosc, Qt.Key_Left)
    assert o.glosnosc.value() == 95 and abs(o.dzwiek.volume() - 0.95) < 0.01
    # obraz nie zabiera fokusu
    assert o.ekran.focusPolicy() == Qt.NoFocus
    o.close()


# ---------- pytania ----------

def test_pytania_domyslnie_nie(app, monkeypatch):
    zapytane = []

    def pytanie(rodzic, tytul, tekst, przyciski, domyslny):
        zapytane.append(domyslny)
        return QMessageBox.No
    monkeypatch.setattr(QMessageBox, "question", pytanie)
    assert dostepnosc.potwierdz(None, "Usunąć?", "Na pewno?") is False
    assert zapytane == [QMessageBox.No]


# kazde pytanie w GUI idzie przez potwierdz (domyslne "Nie"), a nie przez QMessageBox.question wprost
def test_brak_pytan_bez_domyslnego_nie():
    for plik in FOLDER_GUI.glob("*.py"):
        if plik.name == "dostepnosc.py":
            continue
        assert not re.search(r"QMessageBox\.question", plik.read_text(encoding="utf-8")), plik.name


# kazda tabela w GUI jest ustawiana przez ustaw_tabele (albo wprost bez Tab w srodku)
def test_wszystkie_tabele_bez_tab(app, tmp_path):
    okno = okno_dla(ROLA_ADMIN, tmp_path)
    tabele = okno.findChildren(QTableWidget)
    assert len(tabele) >= 5
    assert all(not t.tabKeyNavigation() for t in tabele)
    okno.close()
