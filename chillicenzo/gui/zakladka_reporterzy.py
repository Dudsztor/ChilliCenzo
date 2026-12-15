# zakladka "Reporterzy": lista osob z mikrofonem, ktorych nie rozmazujemy
# (reporter wystepuje w materiale swiadomie; pozostale osoby w kadrze sa zamazywane)

from pathlib import Path

from PySide6.QtWidgets import (
    QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from chillicenzo.dane import reporterzy
from chillicenzo.dane.magazyn import BladMagazynu
from chillicenzo.gui.dostepnosc import oglos, potwierdz, ustaw_liste
from chillicenzo.kontrakty import MAKS_ZDJEC_REPORTERA


# filtr w okienku wyboru plikow, np. "*.jpg *.jpeg *.png"
def wzorce(rozszerzenia):
    return " ".join("*" + rozszerzenie for rozszerzenie in rozszerzenia)


# filtry w okienku wyboru plikow, drugi pokazuje wszystkie pliki
FILTR_PLIKOW = f"Zdjęcia ({wzorce(reporterzy.ROZSZERZENIA_ZDJEC)});;Wszystkie pliki (*)"


class ZakladkaReporterzy(QWidget):
    def __init__(self):
        super().__init__()
        self.lista_reporterow = []
        self.pliki = []  # pliki wybrane dla nowego reportera

        # --- lista ---
        self.lista = QListWidget()
        self.lista.setAccessibleName("Lista reporterów")
        self.lista.setAccessibleDescription("Delete: usuń zaznaczonego reportera")
        ustaw_liste(self.lista, delete=self.usun)
        napis_listy = QLabel("&Lista reporterów:")
        napis_listy.setBuddy(self.lista)
        przycisk_usun = QPushButton("&Usuń zaznaczonego")
        przycisk_usun.clicked.connect(self.usun)

        # --- dodawanie ---
        self.pole_nazwa = QLineEdit()
        self.pole_nazwa.setAccessibleName("Nazwa reportera")
        self.napis_plikow = QLabel("brak")
        self.napis_plikow.setWordWrap(True)
        self.napis_plikow.setAccessibleName("Wybrane zdjęcia")
        # kazde wybranie dopisuje zdjecia do nowego reportera, wiec moga lezec w roznych folderach
        self.przycisk_pliki = QPushButton("Wy&bierz zdjęcia…")
        self.przycisk_pliki.setAccessibleName(
            f"Dodaj zdjęcia nowego reportera, razem od 1 do {MAKS_ZDJEC_REPORTERA}")
        self.przycisk_pliki.clicked.connect(self.wybierz_pliki)
        self.przycisk_usun_zdjecia = QPushButton("Usuń &zdjęcia")
        self.przycisk_usun_zdjecia.setAccessibleName("Usuń wszystkie wybrane zdjęcia nowego reportera")
        self.przycisk_usun_zdjecia.clicked.connect(self.usun_zdjecia)
        self.przycisk_usun_zdjecia.setEnabled(False)
        wiersz_plikow = QHBoxLayout()
        wiersz_plikow.addWidget(self.napis_plikow, 1)
        wiersz_plikow.addWidget(self.przycisk_pliki)
        wiersz_plikow.addWidget(self.przycisk_usun_zdjecia)
        przycisk_dodaj = QPushButton("&Dodaj reportera")
        przycisk_dodaj.clicked.connect(self.dodaj)

        formularz = QFormLayout()
        formularz.addRow("&Nazwa:", self.pole_nazwa)
        formularz.addRow(f"Zdjęcia twarzy (1–{MAKS_ZDJEC_REPORTERA}):", wiersz_plikow)
        formularz.addRow(przycisk_dodaj)
        grupa = QGroupBox("Nowy reporter")
        grupa.setLayout(formularz)

        uklad = QVBoxLayout(self)
        uklad.addWidget(QLabel("Twarze tych osób nie są rozmazywane, jeśli wybierzesz je w nowym zadaniu."))
        uklad.addWidget(napis_listy)
        uklad.addWidget(self.lista)
        uklad.addWidget(przycisk_usun)
        uklad.addWidget(grupa)

        self.pierwsze_pole = self.lista
        self.odswiez()

    # wczytanie listy na nowo
    def odswiez(self):
        try:
            self.lista_reporterow = reporterzy.wczytaj_reporterow()
        except BladMagazynu as blad:
            self.lista_reporterow = []
            QMessageBox.warning(self, "Nie można wczytać reporterów", str(blad))

        self.lista.clear()
        for reporter in self.lista_reporterow:
            self.lista.addItem(f"{reporter['nazwa']} ({len(reporter['pliki'])} plików)")

    def wybierz_pliki(self):
        sciezki, _ = QFileDialog.getOpenFileNames(self, "Wybierz zdjęcia reportera", "", FILTR_PLIKOW)
        if sciezki:
            self.dodaj_zdjecia(sciezki)

    # dopisanie zdjec do nowego reportera: kazde sprawdzamy od razu (czy to zdjecie i czy jest na nim twarz),
    # zle pomijamy i mowimy dlaczego, dobre zostaja
    def dodaj_zdjecia(self, sciezki):
        odrzucone = []
        dodane = 0
        for sciezka in sciezki:
            if any(Path(sciezka) == Path(wybrana) for wybrana in self.pliki):
                continue  # to zdjecie juz jest wybrane
            if len(self.pliki) >= MAKS_ZDJEC_REPORTERA:
                odrzucone.append(f"Reporter może mieć najwyżej {MAKS_ZDJEC_REPORTERA} zdjęć, "
                                 "reszta nie została dodana.")
                break
            try:
                reporterzy.sprawdz_zdjecie(sciezka)
            except BladMagazynu as blad:
                odrzucone.append(str(blad))
                continue
            self.pliki.append(sciezka)
            dodane += 1
        self.pokaz_zdjecia()
        if odrzucone:
            QMessageBox.warning(self, "Nie wszystkie zdjęcia zostały dodane", "\n".join(odrzucone))
        oglos(self.napis_plikow, f"Dodano zdjęć: {dodane}, razem wybrane: {len(self.pliki)}."
              + (f" Odrzucone: {len(odrzucone)}." if odrzucone else ""), pilne=bool(odrzucone))

    def usun_zdjecia(self):
        self.pliki = []
        self.pokaz_zdjecia()
        oglos(self.napis_plikow, "Usunięto wybrane zdjęcia.")
        self.przycisk_pliki.setFocus()  # przycisk "Usuń zdjęcia" wlasnie sie wylaczyl

    def pokaz_zdjecia(self):
        if self.pliki:
            self.napis_plikow.setText(f"{len(self.pliki)} z {MAKS_ZDJEC_REPORTERA}: "
                                      + ", ".join(Path(sciezka).name for sciezka in self.pliki))
        else:
            self.napis_plikow.setText("brak")
        self.przycisk_usun_zdjecia.setEnabled(bool(self.pliki))

    def dodaj(self):
        try:
            reporterzy.dodaj_reportera(self.pole_nazwa.text(), self.pliki)
        except BladMagazynu as blad:
            QMessageBox.warning(self, "Nie można dodać reportera", str(blad))
            self.pole_nazwa.setFocus()
            return
        oglos(self.lista, f"Dodano reportera „{self.pole_nazwa.text().strip()}”.")

        # czyscimy formularz
        self.pole_nazwa.clear()
        self.pliki = []
        self.pokaz_zdjecia()
        self.odswiez()

    def usun(self):
        wiersz = self.lista.currentRow()
        if wiersz < 0:
            return
        reporter = self.lista_reporterow[wiersz]
        if not potwierdz(self, "Usunąć reportera?",
                         f"Czy na pewno usunąć „{reporter['nazwa']}” razem z jego zdjęciami?"):
            return
        reporterzy.usun_reportera(reporter["id"])
        self.odswiez()
        oglos(self.lista, f"Usunięto reportera „{reporter['nazwa']}”.")
