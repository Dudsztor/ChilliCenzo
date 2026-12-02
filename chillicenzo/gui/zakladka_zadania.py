# zakladka "Zadania": lista filmow i ich statusow, wgrywanie i usuwanie

from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QLabel, QMessageBox, QProgressBar,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from chillicenzo.dane import magazyn
from chillicenzo.kontrakty import STATUS_OCZEKUJE, STATUS_PRZETWARZANIE, STATUS_ZAAKCEPTOWANY
from chillicenzo.potoki.ffmpeg import BladFilmu

# naglowki kolumn w tabeli
KOLUMNY = ["Nazwa", "Status", "Długość", "Rozdzielczość", "Kodek", "Dodano"]


# wgrywanie filmu w osobnym watku, zeby okno nie zamarzalo przy duzych plikach
class WatekWgrywania(QThread):
    blad = Signal(str)  # wysylamy tekst bledu do okna

    def __init__(self, sciezka):
        super().__init__()
        self.sciezka = sciezka

    # to sie wykonuje w osobnym watku po wywolaniu start()
    def run(self):
        try:
            magazyn.wgraj_film(self.sciezka)
        except (BladFilmu, magazyn.BladMagazynu) as blad:
            self.blad.emit(str(blad))


class ZakladkaZadania(QWidget):
    # moze_wgrywac = czy pokazac przyciski wgrywania i usuwania (tylko dla operatora)
    def __init__(self, moze_wgrywac):
        super().__init__()
        self.filmy = []
        self.watek = None  # watek wgrywania, None = nic sie nie wgrywa

        # przyciski
        self.przycisk_wgraj = QPushButton("Wgraj film")
        self.przycisk_wgraj.clicked.connect(self.wgraj)  # po kliknieciu odpala sie wgraj()
        self.przycisk_usun = QPushButton("Usuń zaznaczony")
        self.przycisk_usun.clicked.connect(self.usun)
        # pobrac mozna tylko zaakceptowany film (WF-14)
        self.przycisk_zapisz = QPushButton("Zapisz wynik…")
        self.przycisk_zapisz.clicked.connect(self.zapisz_wynik)

        # pasek postepu, widoczny tylko podczas wgrywania
        # zakres 0-0 = pasek "w ruchu", bo nie wiemy ile procent juz jest
        self.pasek = QProgressBar()
        self.pasek.setRange(0, 0)
        self.pasek.setAccessibleName("Postęp wgrywania filmu")
        self.pasek.hide()
        self.napis_wgrywania = QLabel("")
        self.napis_wgrywania.hide()

        # tabela z filmami
        self.tabela = QTableWidget(0, len(KOLUMNY))  # 0 wierszy na start
        self.tabela.setHorizontalHeaderLabels(KOLUMNY)
        self.tabela.setAccessibleName("Lista zadań")
        self.tabela.setSelectionBehavior(QTableWidget.SelectRows)  # klikniecie zaznacza caly wiersz
        self.tabela.setSelectionMode(QTableWidget.SingleSelection)  # mozna zaznaczyc tylko jeden film
        self.tabela.setEditTriggers(QTableWidget.NoEditTriggers)  # zeby nie dalo sie edytowac komorek
        self.tabela.horizontalHeader().setStretchLastSection(True)  # ostatnia kolumna do konca okna

        # przyciski i pasek obok siebie
        przyciski = QHBoxLayout()
        przyciski.addWidget(self.przycisk_wgraj)
        przyciski.addWidget(self.przycisk_usun)
        przyciski.addWidget(self.przycisk_zapisz)
        przyciski.addWidget(self.napis_wgrywania)
        przyciski.addWidget(self.pasek)
        przyciski.addStretch()  # dosuwa przyciski do lewej

        # rola bez prawa wgrywania nie widzi przyciskow
        if not moze_wgrywac:
            self.przycisk_wgraj.hide()
            self.przycisk_usun.hide()

        # przyciski na gorze, tabela pod nimi
        uklad = QVBoxLayout(self)
        uklad.addLayout(przyciski)
        uklad.addWidget(self.tabela)

        self.odswiez_tabele()

    # czy wlasnie trwa wgrywanie (okno glowne pyta o to przy zamykaniu)
    def trwa_wgrywanie(self):
        return self.watek is not None and self.watek.isRunning()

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
                film.get("status", STATUS_OCZEKUJE),  # starsze wpisy nie maja statusu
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

        # na czas wgrywania blokujemy przyciski i pokazujemy pasek
        self.przycisk_wgraj.setEnabled(False)
        self.przycisk_usun.setEnabled(False)
        self.napis_wgrywania.setText("Wgrywanie filmu…")
        self.napis_wgrywania.show()
        self.pasek.show()

        # odpalamy watek, a jak skonczy (z bledem albo bez) to wywola koniec_wgrywania
        self.watek = WatekWgrywania(sciezka)
        self.watek.blad.connect(self.blad_wgrywania)
        self.watek.finished.connect(self.koniec_wgrywania)
        self.watek.start()

    # watek zglosil blad
    def blad_wgrywania(self, tekst):
        QMessageBox.warning(self, "Nie można wgrać filmu", tekst)

    # watek skonczyl prace
    def koniec_wgrywania(self):
        self.watek = None
        self.pasek.hide()
        self.napis_wgrywania.hide()
        self.przycisk_wgraj.setEnabled(True)
        self.przycisk_usun.setEnabled(True)
        self.odswiez_tabele()

    # usuwanie filmu
    def usun(self):
        zaznaczone = self.tabela.selectionModel().selectedRows()

        # pusta lista znaczy ze nic nie jest zaznaczone
        if not zaznaczone:
            return

        film = self.filmy[zaznaczone[0].row()]

        # filmu w trakcie przetwarzania nie usuwamy, bo potok wlasnie go czyta
        if film.get("status") == STATUS_PRZETWARZANIE:
            QMessageBox.information(self, "Trwa przetwarzanie", "Tego filmu nie można teraz usunąć.")
            return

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

    # zapisanie zaakceptowanego wyniku w wybranym miejscu
    def zapisz_wynik(self):
        zaznaczone = self.tabela.selectionModel().selectedRows()
        if not zaznaczone:
            return
        film = self.filmy[zaznaczone[0].row()]

        if film.get("status") != STATUS_ZAAKCEPTOWANY or not film.get("wynik"):
            QMessageBox.information(self, "Film niezaakceptowany",
                                    "Wynik można zapisać dopiero po akceptacji filmu.")
            return

        # proponujemy nazwe: oryginalna nazwa + "_ocenzurowany" i rozszerzenie wyniku
        rozszerzenie = Path(film["wynik"]).suffix
        propozycja = Path(film["nazwa"]).stem + "_ocenzurowany" + rozszerzenie
        sciezka, _ = QFileDialog.getSaveFileName(self, "Zapisz wynik", propozycja, f"Film (*{rozszerzenie})")
        if not sciezka:
            return

        # wynik w magazynie jest zaszyfrowany, uzytkownik dostaje zwykly film
        try:
            magazyn.eksportuj(film["wynik"], sciezka)
        except magazyn.BladMagazynu as blad:
            QMessageBox.warning(self, "Nie można zapisać wyniku", str(blad))
