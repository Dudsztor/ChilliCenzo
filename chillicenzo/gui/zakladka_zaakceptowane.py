# zakladka "Zaakceptowane": ogladanie zaakceptowanych (ocenzurowanych) filmow i zapis wyniku na dysk

from pathlib import Path

from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QLabel, QListWidget, QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from chillicenzo.dane import magazyn
from chillicenzo.gui.dostepnosc import ustaw_liste
from chillicenzo.gui.odtwarzacz import Odtwarzacz
from chillicenzo.gui.zakladka_do_akceptacji import opis_filmu
from chillicenzo.kontrakty import STATUS_ZAAKCEPTOWANY


class ZakladkaZaakceptowane(QWidget):
    def __init__(self):
        super().__init__()
        self.filmy = []

        self.lista = QListWidget()
        self.lista.setAccessibleName("Zaakceptowane filmy")
        self.lista.currentRowChanged.connect(self.wybierz_film)
        self.napis_pusto = QLabel("Brak zaakceptowanych filmów.")

        self.lista.setAccessibleDescription("Enter: odtwórz wybrany film")
        lewa = QVBoxLayout()
        napis_listy = QLabel("&Filmy zaakceptowane:")
        napis_listy.setBuddy(self.lista)
        lewa.addWidget(napis_listy)
        lewa.addWidget(self.lista)
        lewa.addWidget(self.napis_pusto)

        self.odtwarzacz = Odtwarzacz("Podgląd zaakceptowanego filmu")

        self.napis_info = QLabel("")
        self.napis_info.setWordWrap(True)
        self.przycisk_zapisz = QPushButton("&Zapisz na dysku…")
        self.przycisk_zapisz.clicked.connect(self.zapisz)
        dol = QHBoxLayout()
        dol.addWidget(self.napis_info, 1)
        dol.addWidget(self.przycisk_zapisz)

        prawa = QVBoxLayout()
        prawa.addWidget(self.odtwarzacz, 1)
        prawa.addLayout(dol)

        uklad = QHBoxLayout(self)
        uklad.addLayout(lewa, 1)
        uklad.addLayout(prawa, 3)

        ustaw_liste(self.lista, enter=lambda: self.odtwarzacz.odtworz_z_listy())
        self.pierwsze_pole = self.lista
        self.odswiez()

    # wczytanie listy na nowo (np. po przejsciu na zakladke)
    def odswiez(self):
        try:
            wszystkie = magazyn.wczytaj_liste()
        except magazyn.BladMagazynu as blad:
            wszystkie = []
            QMessageBox.warning(self, "Nie można wczytać listy filmów", str(blad))

        self.filmy = [f for f in wszystkie if f.get("status") == STATUS_ZAAKCEPTOWANY and f.get("wynik")]

        self.lista.blockSignals(True)
        self.lista.clear()
        for film in self.filmy:
            self.lista.addItem(f"{film['nazwa']} ({film['dodano']})")
        self.lista.blockSignals(False)

        self.napis_pusto.setVisible(not self.filmy)
        if self.filmy:
            self.lista.setCurrentRow(0)
        self.wybierz_film(self.lista.currentRow())

    # aktualnie wybrany film albo None
    def wybrany_film(self):
        wiersz = self.lista.currentRow()
        if wiersz < 0 or wiersz >= len(self.filmy):
            return None
        return self.filmy[wiersz]

    def wybierz_film(self, wiersz):
        film = self.wybrany_film()
        self.przycisk_zapisz.setEnabled(film is not None)
        if film is None:
            self.odtwarzacz.pokaz(None)
            self.napis_info.setText("")
            return
        self.napis_info.setText(opis_filmu(film) + f"\nZaakceptował(a): {film.get('decyzja', '?')}")
        # odszyfrowujemy dopiero, jak ktos patrzy na zakladke
        if self.isVisible():
            self.odtwarzacz.pokaz(film["wynik"])

    def showEvent(self, event):
        super().showEvent(event)
        film = self.wybrany_film()
        if film is not None:
            self.odtwarzacz.pokaz(film["wynik"])

    # zapis odszyfrowanego wyniku w wybranym miejscu
    def zapisz(self):
        film = self.wybrany_film()
        if film is None:
            return
        rozszerzenie = Path(film["wynik"]).suffix
        propozycja = Path(film["nazwa"]).stem + "_ocenzurowany" + rozszerzenie
        sciezka, _ = QFileDialog.getSaveFileName(self, "Zapisz wynik", propozycja, f"Film (*{rozszerzenie})")
        if not sciezka:
            return
        try:
            magazyn.eksportuj(film["wynik"], sciezka)
        except magazyn.BladMagazynu as blad:
            QMessageBox.warning(self, "Nie można zapisać wyniku", str(blad))
