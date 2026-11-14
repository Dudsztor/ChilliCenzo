# glowne okno aplikacji
# uruchamianie: python app.py

import sys

from PySide6.QtWidgets import (
    QApplication, QFileDialog, QHBoxLayout, QMessageBox,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

import magazyn

# naglowki kolumn w tabeli
KOLUMNY = ["Nazwa", "Długość", "Rozdzielczość", "Kodek", "Dodano"]


class OknoGlowne(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("ChilliCenzo")
        self.resize(800, 450)

        # przyciski
        przycisk_wgraj = QPushButton("Wgraj film")
        przycisk_wgraj.clicked.connect(self.wgraj)  # po kliknieciu odpala sie wgraj()
        przycisk_usun = QPushButton("Usuń zaznaczony")
        przycisk_usun.clicked.connect(self.usun)

        # tabela z filmami
        self.tabela = QTableWidget(0, len(KOLUMNY))  # 0 wierszy na start
        self.tabela.setHorizontalHeaderLabels(KOLUMNY)
        self.tabela.setSelectionBehavior(QTableWidget.SelectRows)  # klikniecie zaznacza caly wiersz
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
        self.filmy = magazyn.wczytaj_liste()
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

        # probujemy wgrac, jak film sie nie nadaje to pokazujemy blad
        try:
            magazyn.wgraj_film(sciezka)
        except magazyn.BladFilmu as blad:
            QMessageBox.warning(self, "Nie można wgrać filmu", str(blad))
            return

        self.odswiez_tabele()

    # usuwanie filmu
    def usun(self):
        wiersz = self.tabela.currentRow()

        # -1 znaczy ze nic nie jest zaznaczone
        if wiersz < 0:
            return

        film = self.filmy[wiersz]

        # pytamy czy na pewno usunac
        odpowiedz = QMessageBox.question(
            self, "Usunąć film?", f"Czy na pewno usunąć „{film['nazwa']}”?"
        )
        if odpowiedz == QMessageBox.Yes:
            magazyn.usun_film(film["plik"])
            self.odswiez_tabele()


# start programu
if __name__ == "__main__":
    app = QApplication(sys.argv)
    okno = OknoGlowne()
    okno.show()
    sys.exit(app.exec())  # program dziala dopoki nie zamkniemy okna
