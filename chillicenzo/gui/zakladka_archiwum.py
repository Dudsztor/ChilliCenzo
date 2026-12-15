# zakladka "Archiwum": spis oryginalnych (nieocenzurowanych) filmow w magazynie
# admin widzi tylko liste, a oryginaly moze odtwarzac wylacznie konto "archiwum"
# oryginaly sa zaszyfrowane i po czasie retencji (zakladka "Ustawienia i retencja") znikaja

from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QMessageBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from chillicenzo.dane import magazyn
from chillicenzo.gui.dostepnosc import oglos, ustaw_tabele
from chillicenzo.kontrakty import STATUS_OCZEKUJE

# naglowki kolumn w tabeli
KOLUMNY = ["Nazwa", "Dodano", "Długość", "Rozdzielczość", "Kodek", "Status", "Oryginał"]


class ZakladkaArchiwum(QWidget):
    # moze_odtwarzac = True tylko dla konta "archiwum"
    def __init__(self, moze_odtwarzac=False):
        super().__init__()
        self.filmy = []
        self.odtwarzacz = None

        self.tabela = QTableWidget(0, len(KOLUMNY))
        self.tabela.setHorizontalHeaderLabels(KOLUMNY)
        self.tabela.setAccessibleName("Spis oryginalnych filmów")
        # Tab wychodzi z tabeli; Enter = odtworz wybrany oryginal (konto "archiwum")
        ustaw_tabele(self.tabela, enter=self.odtworz if moze_odtwarzac else None)
        self.tabela.horizontalHeader().setStretchLastSection(True)

        self.napis_pusto = QLabel("Brak filmów w archiwum.")

        lewa = QVBoxLayout()
        napis_tabeli = QLabel("Oryginalne filmy (przed cenzurą) zapisane w &magazynie:")
        napis_tabeli.setBuddy(self.tabela)
        lewa.addWidget(napis_tabeli)
        lewa.addWidget(self.tabela)
        lewa.addWidget(self.napis_pusto)

        uklad = QHBoxLayout(self)
        uklad.addLayout(lewa, 1)

        if moze_odtwarzac:
            # import tutaj, zeby admin w ogole nie tworzyl odtwarzacza oryginalow
            from chillicenzo.gui.odtwarzacz import Odtwarzacz
            self.odtwarzacz = Odtwarzacz("Podgląd oryginalnego filmu")
            self.tabela.itemSelectionChanged.connect(self.wybierz_film)
            uklad.addWidget(self.odtwarzacz, 1)
            self.tabela.setAccessibleDescription("Enter: odtwórz wybrany oryginał")
        else:
            lewa.addWidget(QLabel("Oryginały może odtwarzać tylko konto „archiwum”."))

        self.pierwsze_pole = self.tabela
        self.usuniete = set()  # pliki, ktorych oryginal juz usunela retencja (do ogloszenia nowych)
        self.odswiez()

    # wczytanie listy na nowo (np. po przejsciu na zakladke)
    def odswiez(self):
        try:
            self.filmy = magazyn.wczytaj_liste()
        except magazyn.BladMagazynu as blad:
            self.filmy = []
            QMessageBox.warning(self, "Nie można wczytać listy filmów", str(blad))

        self.tabela.blockSignals(True)
        self.tabela.setRowCount(len(self.filmy))
        for wiersz, film in enumerate(self.filmy):
            # sekundy na format minuty:sekundy, np. 65 -> 1:05
            minuty, sekundy = divmod(film["dlugosc"], 60)
            if film.get("oryginal_usuniety"):
                oryginal = "usunięty (retencja)"
            else:
                oryginal = "zaszyfrowany"
            wartosci = [
                film["nazwa"],
                film["dodano"],
                f"{minuty}:{sekundy:02d}",
                film["rozdzielczosc"],
                film["kodek"],
                film.get("status", STATUS_OCZEKUJE),  # starsze wpisy nie maja statusu
                oryginal,
            ]
            for kolumna, tekst in enumerate(wartosci):
                self.tabela.setItem(wiersz, kolumna, QTableWidgetItem(tekst))
        self.tabela.clearSelection()
        self.tabela.blockSignals(False)
        self.tabela.resizeColumnsToContents()
        self.napis_pusto.setVisible(not self.filmy)
        if self.odtwarzacz is not None:
            self.odtwarzacz.pokaz(None)

        # retencja usunela oryginal od ostatniego odswiezenia: mowimy o tym (np. komus, kto wlasnie oglada)
        usuniete = {f["plik"] for f in self.filmy if f.get("oryginal_usuniety")}
        nowe = [f["nazwa"] for f in self.filmy if f["plik"] in usuniete - self.usuniete]
        if nowe and self.isVisible():
            oglos(self.tabela, "Oryginał usunięty po czasie przechowywania: " + ", ".join(nowe) + ".")
        self.usuniete = usuniete

    # Enter na tabeli: fokus do odtwarzacza i start, jak film jest juz gotowy
    def odtworz(self):
        if self.odtwarzacz is None or not self.tabela.selectionModel().selectedRows():
            return
        self.wybierz_film()
        self.odtwarzacz.odtworz_z_listy()

    # wybrany wiersz w tabeli -> oryginal do odtwarzacza
    def wybierz_film(self):
        zaznaczone = self.tabela.selectionModel().selectedRows()
        if not zaznaczone:
            self.odtwarzacz.pokaz(None)
            return
        film = self.filmy[zaznaczone[0].row()]
        if film.get("oryginal_usuniety"):
            self.odtwarzacz.pokaz(None)
            QMessageBox.information(self, "Brak oryginału",
                                    "Oryginał tego filmu został usunięty po czasie przechowywania.")
            return
        self.odtwarzacz.pokaz(film["plik"])
