# glowne okno aplikacji: zakladki zalezne od roli zalogowanego uzytkownika

import logging

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QLabel, QMessageBox, QTabWidget, QVBoxLayout, QWidget

from chillicenzo.dane import magazyn
from chillicenzo.gui.zakladka_archiwum import ZakladkaArchiwum
from chillicenzo.gui.zakladka_do_akceptacji import ZakladkaDoAkceptacji
from chillicenzo.gui.zakladka_na_zywo import ZakladkaNaZywo
from chillicenzo.gui.zakladka_nowe_zadanie import ZakladkaNoweZadanie
from chillicenzo.gui.zakladka_reporterzy import ZakladkaReporterzy
from chillicenzo.gui.zakladka_statystyki import ZakladkaStatystyki
from chillicenzo.gui.zakladka_ustawienia import ZakladkaUstawienia
from chillicenzo.gui.zakladka_zaakceptowane import ZakladkaZaakceptowane
from chillicenzo.gui.zakladka_zadania import ZakladkaZadania
from chillicenzo.kontrakty import ROLA_ADMIN, ROLA_ARCHIWUM

# admin konfiguruje wszystko i widzi wszystkie zakladki, ale oryginalow w archiwum nie odtwarza
# "Na zywo" (strumien bez akceptacji redaktora) tylko admin
# konto "archiwum" widzi tylko archiwum i jako jedyne moze odtwarzac oryginaly
ZAKLADKI_DLA_ROLI = {
    ROLA_ADMIN: ["Zadania", "Nowe zadanie", "Na żywo", "Do akceptacji", "Zaakceptowane", "Archiwum", "Reporterzy",
                 "Statystyki", "Ustawienia i retencja"],
    ROLA_ARCHIWUM: ["Archiwum"],
}

# co ile sprawdzamy retencje (najkrotszy czas przechowywania to 5 s)
CO_ILE_RETENCJA_MS = 5000

log = logging.getLogger(__name__)


# lista zakladek dla roli (pusta jak rola jest nieznana)
def zakladki_dla_roli(rola):
    return ZAKLADKI_DLA_ROLI.get(rola, [])


class OknoGlowne(QWidget):
    def __init__(self, uzytkownik):
        super().__init__()
        self.uzytkownik = uzytkownik
        self.setWindowTitle("ChilliCenzo")
        self.resize(1000, 600)

        # kto jest zalogowany, w prawym gornym rogu
        napis_uzytkownika = QLabel(f"Zalogowano jako: {uzytkownik.login} ({uzytkownik.rola})")
        napis_uzytkownika.setAlignment(Qt.AlignRight)

        # zakladki, Ctrl+Tab przechodzi do nastepnej
        self.zakladki = QTabWidget()
        self.zakladki.setAccessibleName("Zakładki aplikacji")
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

        # jak zadanie sie zmieni, odswiezamy tabele w zakladce "Zadania"
        if self.zakladka_nowe_zadanie is not None and self.zakladka_zadania is not None:
            self.zakladka_nowe_zadanie.zadania_zmienione.connect(self.zakladka_zadania.odswiez_tabele)

        # po przejsciu na zakladke wczytujemy jej dane na nowo (np. nowe filmy albo reporterow)
        self.zakladki.currentChanged.connect(self.zmiana_zakladki)

        uklad = QVBoxLayout(self)
        uklad.addWidget(napis_uzytkownika)
        uklad.addWidget(self.zakladki)

        # retencja: co kilka sekund usuwamy oryginaly starsze niz ustawiony czas
        self.zegar_retencji = QTimer(self)
        self.zegar_retencji.timeout.connect(self.sprawdz_retencje)
        self.zegar_retencji.start(CO_ILE_RETENCJA_MS)

    def zmiana_zakladki(self, indeks):
        zakladka = self.zakladki.widget(indeks)
        if hasattr(zakladka, "odswiez"):
            zakladka.odswiez()
        elif hasattr(zakladka, "odswiez_tabele"):
            zakladka.odswiez_tabele()

    # usuniecie starych oryginalow, a jak cos usunieto, to odswiezamy widoczna zakladke
    def sprawdz_retencje(self):
        try:
            usuniete = magazyn.usun_stare()
        except magazyn.BladMagazynu:
            log.exception("Retencja: nie udalo sie sprawdzic magazynu")
            return
        if not usuniete:
            return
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
