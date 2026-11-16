# glowne okno aplikacji

from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QMessageBox,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from chillicenzo.dane import magazyn
from chillicenzo.potoki.ffmpeg import BladFilmu

# naglowki kolumn w tabeli
KOLUMNY = ["Nazwa", "Długość", "Rozdzielczość", "Kodek", "Dodano"]


class OknoGlowne(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("ChilliCenzo")
        self.resize(800, 450)
        self.filmy = []

        # przyciski
        przycisk_wgraj = QPushButton("Wgraj film")
        przycisk_wgraj.clicked.connect(self.wgraj)  # po kliknieciu odpala sie wgraj()
        przycisk_usun = QPushButton("Usuń zaznaczony")
        przycisk_usun.clicked.connect(self.usun)

        # tabela z filmami
        self.tabela = QTableWidget(0, len(KOLUMNY))  # 0 wierszy na start
        self.tabela.setHorizontalHeaderLabels(KOLUMNY)
        self.tabela.setSelectionBehavior(QTableWidget.SelectRows)  # klikniecie zaznacza caly wiersz
        self.tabela.setSelectionMode(QTableWidget.SingleSelection)  # mozna zaznaczyc tylko jeden film
        self.tabela.setEditTriggers(QTableWidget.NoEditTriggers)  # zeby nie dalo sie edytowac komorek
        self.tabela.horizontalHeader().setStretchLastSection(True)  # ostatnia kolumna do konca okna

        # przyciski obok siebie
        przyciski = QHBoxLayout()
        przyciski.addWidget(przycisk_wgraj)
        przyciski.addWidget(przycisk_usun)
        przyciski.addStretch()  # dosuwa przyciski do lewej

        # przyciski na gorze, tabela pod nimi
        uklad = QVBoxLayout(self)
        uklad.addLayout(przyciski)
        uklad.addWidget(self.tabela)

        self.odswiez_tabele()

    # odswiezanie tabeli
    def odswiez_tabele(self):
        # jak lista jest zepsuta to pokazujemy blad i pusta tabele
        try:
            self.filmy = magazyn.wczytaj_liste()
        except magazyn.BladMagazynu as blad:
            self.filmy = []
            QMessageBox.warning(self, "Nie można wczytać listy filmów", str(blad))

        self.tabela.setRowCount(len(self.filmy))

        # kazdy film to jeden wiersz
        for wiersz, film in enumerate(self.filmy):
            # sekundy na format minuty:sekundy, np. 65 -> 1:05
            minuty, sekundy = divmod(film["dlugosc"], 60)
            wartosci = [
                film["nazwa"],
                f"{minuty}:{sekundy:02d}",
                film["rozdzielczosc"],
                film["kodek"],
                film["dodano"],
            ]
            # wpisujemy wartosci do komorek
            for kolumna, tekst in enumerate(wartosci):
                self.tabela.setItem(wiersz, kolumna, QTableWidgetItem(tekst))

        self.tabela.resizeColumnsToContents()  # szerokosc kolumn pod tekst

    # wgrywanie filmu
    def wgraj(self):
        # okienko wyboru pliku, pokazuje tylko mp4 i mov
        sciezka, _ = QFileDialog.getOpenFileName(
            self, "Wybierz film", "", "Filmy (*.mp4 *.mov)"
        )

        # uzytkownik kliknal anuluj
        if not sciezka:
            return

        # probujemy wgrac, jak film sie nie nadaje albo magazyn nie dziala to pokazujemy blad
        try:
            magazyn.wgraj_film(sciezka)
        except (BladFilmu, magazyn.BladMagazynu) as blad:
            QMessageBox.warning(self, "Nie można wgrać filmu", str(blad))
            return

        self.odswiez_tabele()

    # usuwanie filmu
    def usun(self):
        zaznaczone = self.tabela.selectionModel().selectedRows()

        # pusta lista znaczy ze nic nie jest zaznaczone
        if not zaznaczone:
            return

        film = self.filmy[zaznaczone[0].row()]

        # pytamy czy na pewno usunac
        odpowiedz = QMessageBox.question(
            self, "Usunąć film?", f"Czy na pewno usunąć „{film['nazwa']}”?"
        )
        if odpowiedz != QMessageBox.Yes:
            return

        try:
            magazyn.usun_film(film["plik"])
        except magazyn.BladMagazynu as blad:
            QMessageBox.warning(self, "Nie można usunąć filmu", str(blad))

        self.odswiez_tabele()
