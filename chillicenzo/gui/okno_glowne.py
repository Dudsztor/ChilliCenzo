# glowne okno aplikacji: zakladki zalezne od roli zalogowanego uzytkownika
# klawiatura: Ctrl+1 ... Ctrl+9, Ctrl+0 = zakladka o tym numerze, Ctrl+Tab / Ctrl+Shift+Tab = nastepna / poprzednia,
# F1 = lista skrotow biezacej zakladki, Ctrl+Shift+K = "Moje konto"

import logging

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit,
    QPushButton, QTabWidget, QVBoxLayout, QWidget,
)

from chillicenzo.dane import magazyn
from chillicenzo.gui.dostepnosc import fokus_na_poczatek, oglos, skroty_alt
from chillicenzo.gui.odtwarzacz import Odtwarzacz
from chillicenzo.gui.zakladka_archiwum import ZakladkaArchiwum
from chillicenzo.gui.zakladka_do_akceptacji import ZakladkaDoAkceptacji
from chillicenzo.gui.zakladka_na_zywo import ZakladkaNaZywo
from chillicenzo.gui.zakladka_nowe_zadanie import ZakladkaNoweZadanie
from chillicenzo.gui.zakladka_reporterzy import ZakladkaReporterzy
from chillicenzo.gui.zakladka_statystyki import ZakladkaStatystyki
from chillicenzo.gui.okno_moje_konto import OknoMojeKonto
from chillicenzo.gui.zakladka_ustawienia import ZakladkaUstawienia
from chillicenzo.gui.zakladka_uzytkownicy import ZakladkaUzytkownicy
from chillicenzo.gui.zakladka_zaakceptowane import ZakladkaZaakceptowane
from chillicenzo.gui.zakladka_zadania import ZakladkaZadania
from chillicenzo.kontrakty import ROLA_ADMIN, ROLA_ARCHIWUM

# admin konfiguruje wszystko i widzi wszystkie zakladki, ale oryginalow w archiwum nie odtwarza
# "Na zywo" (strumien bez akceptacji redaktora) tylko admin
# konto "archiwum" widzi tylko archiwum i jako jedyne moze odtwarzac oryginaly
ZAKLADKI_DLA_ROLI = {
    ROLA_ADMIN: ["Zadania", "Nowe zadanie", "Na żywo", "Do akceptacji", "Zaakceptowane", "Archiwum", "Reporterzy",
                 "Statystyki", "Ustawienia i retencja", "Użytkownicy"],
    ROLA_ARCHIWUM: ["Archiwum"],
}

# co ile sprawdzamy retencje (najkrotszy czas przechowywania to 5 s)
CO_ILE_RETENCJA_MS = 5000

log = logging.getLogger(__name__)

# skroty dostepne zawsze (pokazywane w oknie F1)
SKROTY_OGOLNE = [
    ("Tab / Shift+Tab", "następny / poprzedni element"),
    ("Ctrl+1 … Ctrl+9, Ctrl+0", "zakładka o tym numerze (0 = dziesiąta)"),
    ("Ctrl+Tab / Ctrl+Shift+Tab", "następna / poprzednia zakładka"),
    ("Ctrl+Shift+K", "Moje konto (hasło i 2FA)"),
    ("F1", "ta lista skrótów"),
    ("Spacja", "naciśnięcie przycisku albo zaznaczenie pola"),
    ("Esc", "zamknięcie okienka (Anuluj)"),
]
SKROTY_ODTWARZACZA = [
    ("K (albo Spacja na suwaku)", "odtwórz / pauza"),
    ("Strzałki na suwaku", "5 s do tyłu / do przodu"),
    ("PageUp / PageDown", "30 s"),
    ("Home / End", "początek / koniec filmu"),
    ("M", "wycisz / włącz dźwięk"),
]


# opis skrotow biezacej zakladki: ogolne, Alt+litera z przyciskow i etykiet, Enter/Delete w listach, odtwarzacz
def tekst_skrotow(zakladka, nazwa):
    wiersze = ["Skróty ogólne:"] + [f"  {klawisz}: {opis}" for klawisz, opis in SKROTY_OGOLNE]
    wiersze += ["", f"Zakładka „{nazwa}”:"]
    for litera, opis, _ in sorted(skroty_alt(zakladka), key=lambda s: s[0]):
        wiersze.append(f"  Alt+{litera}: {opis}")
    for widok in zakladka.findChildren(QAbstractItemView):
        if widok.isVisibleTo(zakladka) and widok.accessibleDescription():
            wiersze.append(f"  {widok.accessibleName()}: {widok.accessibleDescription()}")
    odtwarzacze = [o for o in zakladka.findChildren(Odtwarzacz) if o.isVisibleTo(zakladka)]
    if odtwarzacze:
        wiersze += ["", "Odtwarzacz (fokus w odtwarzaczu):"]
        wiersze += [f"  {klawisz}: {opis}" for klawisz, opis in SKROTY_ODTWARZACZA]
    return "\n".join(wiersze)


class OknoSkrotow(QDialog):
    def __init__(self, tekst, rodzic=None):
        super().__init__(rodzic)
        self.setWindowTitle("Skróty klawiszowe")
        self.resize(560, 480)
        self.pole = QPlainTextEdit(tekst)
        self.pole.setReadOnly(True)
        self.pole.setTabChangesFocus(True)
        self.pole.setAccessibleName("Lista skrótów klawiszowych")
        przyciski = QDialogButtonBox(QDialogButtonBox.Close)
        przyciski.button(QDialogButtonBox.Close).setText("Zamknij")
        przyciski.rejected.connect(self.reject)
        uklad = QVBoxLayout(self)
        uklad.addWidget(self.pole)
        uklad.addWidget(przyciski)
        self.pole.setFocus()


# lista zakladek dla roli (pusta jak rola jest nieznana)
def zakladki_dla_roli(rola):
    return ZAKLADKI_DLA_ROLI.get(rola, [])


class OknoGlowne(QWidget):
    # uwierzytelnianie = chillicenzo.uslugi.logowanie.Uwierzytelnianie (konta i "Moje konto");
    # None = domyslne na prawdziwym magazynie (liste kont czyta dopiero zakladka "Uzytkownicy" po wejsciu)
    def __init__(self, uzytkownik, uwierzytelnianie=None):
        super().__init__()
        if uwierzytelnianie is None:
            from chillicenzo.uslugi.logowanie import Uwierzytelnianie
            uwierzytelnianie = Uwierzytelnianie()
        self.uzytkownik = uzytkownik
        self.uwierzytelnianie = uwierzytelnianie
        self.setWindowTitle("ChilliCenzo")
        self.resize(1000, 600)

        # kto jest zalogowany i "Moje konto", w prawym gornym rogu
        napis_uzytkownika = QLabel(f"Zalogowano jako: {uzytkownik.login} ({uzytkownik.rola})")
        napis_uzytkownika.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.przycisk_konto = QPushButton("Moje konto (Ctrl+Shift+K)")
        self.przycisk_konto.setAccessibleName("Moje konto: hasło i 2FA")
        self.przycisk_konto.clicked.connect(self.moje_konto)
        QShortcut(QKeySequence("Ctrl+Shift+K"), self, self.moje_konto)
        QShortcut(QKeySequence(Qt.Key_F1), self, self.pokaz_skroty)
        gora = QHBoxLayout()
        gora.addStretch()
        gora.addWidget(napis_uzytkownika)
        gora.addWidget(self.przycisk_konto)

        # zakladki, Ctrl+Tab przechodzi do nastepnej
        self.zakladki = QTabWidget()
        self.zakladki.setAccessibleName("Zakładki aplikacji")
        self.zakladki.setAccessibleDescription("Ctrl+1 do Ctrl+9 i Ctrl+0: zakładka o tym numerze. F1: lista skrótów.")
        self.zakladka_zadania = None
        self.zakladka_nowe_zadanie = None
        self.zakladka_na_zywo = None

        for nazwa in zakladki_dla_roli(uzytkownik.rola):
            if nazwa == "Zadania":
                self.zakladka_zadania = ZakladkaZadania(True)
                self.zakladki.addTab(self.zakladka_zadania, nazwa)
            elif nazwa == "Nowe zadanie":
                self.zakladka_nowe_zadanie = ZakladkaNoweZadanie()
                self.zakladki.addTab(self.zakladka_nowe_zadanie, nazwa)
            elif nazwa == "Na żywo":
                self.zakladka_na_zywo = ZakladkaNaZywo(uzytkownik)
                self.zakladki.addTab(self.zakladka_na_zywo, nazwa)
            elif nazwa == "Do akceptacji":
                self.zakladki.addTab(ZakladkaDoAkceptacji(uzytkownik), nazwa)
            elif nazwa == "Zaakceptowane":
                self.zakladki.addTab(ZakladkaZaakceptowane(), nazwa)
            elif nazwa == "Archiwum":
                self.zakladki.addTab(ZakladkaArchiwum(uzytkownik.rola == ROLA_ARCHIWUM), nazwa)
            elif nazwa == "Reporterzy":
                self.zakladki.addTab(ZakladkaReporterzy(), nazwa)
            elif nazwa == "Statystyki":
                self.zakladki.addTab(ZakladkaStatystyki(), nazwa)
            elif nazwa == "Ustawienia i retencja":
                self.zakladki.addTab(ZakladkaUstawienia(), nazwa)
            elif nazwa == "Użytkownicy":
                self.zakladki.addTab(ZakladkaUzytkownicy(uwierzytelnianie, uzytkownik), nazwa)

        # jak zadanie sie zmieni, odswiezamy tabele w zakladce "Zadania"
        if self.zakladka_nowe_zadanie is not None and self.zakladka_zadania is not None:
            self.zakladka_nowe_zadanie.zadania_zmienione.connect(self.zakladka_zadania.odswiez_tabele)

        # numery zakladek w podpowiedzi (widac je po najechaniu i slyszy czytnik ekranu)
        for indeks in range(self.zakladki.count()):
            skrot = f"Ctrl+{(indeks + 1) % 10}" if indeks < 10 else ""
            self.zakladki.setTabToolTip(indeks, skrot)
        for numer in range(min(self.zakladki.count(), 10)):
            QShortcut(QKeySequence(f"Ctrl+{(numer + 1) % 10}"), self,
                      lambda numer=numer: self.przejdz_do_zakladki(numer))

        # po przejsciu na zakladke wczytujemy jej dane na nowo (np. nowe filmy albo reporterow)
        self.zakladki.currentChanged.connect(self.zmiana_zakladki)

        uklad = QVBoxLayout(self)
        uklad.addLayout(gora)
        uklad.addWidget(self.zakladki)

        # retencja: co kilka sekund usuwamy oryginaly starsze niz ustawiony czas
        self.zegar_retencji = QTimer(self)
        self.zegar_retencji.timeout.connect(self.sprawdz_retencje)
        self.zegar_retencji.start(CO_ILE_RETENCJA_MS)

    def moje_konto(self):
        OknoMojeKonto(self.uwierzytelnianie, self.uzytkownik, self).exec()

    def pokaz_skroty(self):
        indeks = self.zakladki.currentIndex()
        tekst = tekst_skrotow(self.zakladki.widget(indeks), self.zakladki.tabText(indeks))
        OknoSkrotow(tekst, self).exec()

    # Ctrl+cyfra: zakladka i fokus na jej pierwsze pole
    def przejdz_do_zakladki(self, indeks):
        if indeks >= self.zakladki.count():
            return
        if indeks == self.zakladki.currentIndex():
            fokus_na_poczatek(self.zakladki.currentWidget())
        else:
            self.zakladki.setCurrentIndex(indeks)

    def zmiana_zakladki(self, indeks):
        zakladka = self.zakladki.widget(indeks)
        if hasattr(zakladka, "odswiez"):
            zakladka.odswiez()
        elif hasattr(zakladka, "odswiez_tabele"):
            zakladka.odswiez_tabele()
        # zmiana z klawiatury skrotem (Ctrl+cyfra, Ctrl+Tab): fokus na poczatek zakladki;
        # przy kliknieciu i strzalkach na pasku zakladek fokus zostaje tam, gdzie byl
        if QApplication.keyboardModifiers() & Qt.ControlModifier:
            fokus_na_poczatek(zakladka)

    # usuniecie starych oryginalow, a jak cos usunieto, to odswiezamy widoczna zakladke
    def sprawdz_retencje(self):
        try:
            usuniete = magazyn.usun_stare()
        except magazyn.BladMagazynu:
            log.exception("Retencja: nie udalo sie sprawdzic magazynu")
            return
        if not usuniete:
            return
        oglos(self.zakladki, f"Retencja: usunięto oryginały po czasie przechowywania ({usuniete}).")
        # odswiezamy tylko zakladki z oryginalami, "Do akceptacji" i "Zaakceptowane" pokazuja wyniki,
        # ktore zostaja (zeby nie przerywac ogladania)
        # archiwum tez sie odswiezy i zatrzyma usuniety oryginal, nawet jak ktos go wlasnie oglada
        zakladka = self.zakladki.currentWidget()
        if isinstance(zakladka, (ZakladkaArchiwum, ZakladkaZadania, ZakladkaNoweZadanie)):
            self.zmiana_zakladki(self.zakladki.currentIndex())

    # zamykanie okna: nie pozwalamy zamknac w trakcie wgrywania i przetwarzania, bo watek by sie urwal
    def closeEvent(self, event):
        if self.zakladka_zadania is not None and self.zakladka_zadania.trwa_wgrywanie():
            QMessageBox.information(self, "Trwa wgrywanie", "Poczekaj, aż film się wgra.")
            event.ignore()
        elif self.zakladka_nowe_zadanie is not None and self.zakladka_nowe_zadanie.trwa_przetwarzanie():
            QMessageBox.information(self, "Trwa przetwarzanie", "Poczekaj, aż film się przetworzy.")
            event.ignore()
        elif self.zakladka_na_zywo is not None and self.zakladka_na_zywo.trwa_strumien():
            QMessageBox.information(self, "Trwa strumień na żywo",
                                    "Najpierw zatrzymaj strumień w zakładce „Na żywo”.")
            event.ignore()
        else:
            event.accept()
