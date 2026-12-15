# zakladka "Zadania": lista filmow i ich statusow, wgrywanie i usuwanie

from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QLabel, QMessageBox, QProgressBar,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from chillicenzo.dane import magazyn
from chillicenzo.gui.dostepnosc import oglos, potwierdz, ustaw_tabele
from chillicenzo.kontrakty import (
    OPIS_LIMITU_DLUGOSCI, STATUS_OCZEKUJE, STATUS_PRZETWARZANIE, STATUS_ZAAKCEPTOWANY,
)
from chillicenzo.potoki.ffmpeg import BladFilmu

# wymagania dla wgrywanego filmu: widoczne, zanim ktos wybierze plik (WCAG 3.3.2)
WYMAGANIA_FILMU = f"Film MP4 lub MOV (H.264 albo H.265), {OPIS_LIMITU_DLUGOSCI}."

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
    # moze_wgrywac = czy pokazac przyciski wgrywania i usuwania (tylko dla administratora)
    def __init__(self, moze_wgrywac):
        super().__init__()
        self.filmy = []
        self.watek = None  # watek wgrywania, None = nic sie nie wgrywa
        self.moze_wgrywac = moze_wgrywac
        self.blad_ostatniego = False  # czy ostatnie wgrywanie skonczylo sie bledem (do ogloszenia)

        # przyciski
        self.przycisk_wgraj = QPushButton("&Wgraj film")
        self.przycisk_wgraj.clicked.connect(self.wgraj)  # po kliknieciu odpala sie wgraj()
        self.przycisk_usun = QPushButton("&Usuń zaznaczony")
        self.przycisk_usun.clicked.connect(self.usun)
        # pobrac mozna tylko zaakceptowany film: wynik, ktorego nikt nie obejrzal, moze miec przeoczone dane osobowe
        self.przycisk_zapisz = QPushButton("&Zapisz wynik…")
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
        self.tabela.setAccessibleDescription("Enter: zapisz zaakceptowany wynik, Delete: usuń film")
        # caly wiersz, jeden film, bez edycji komorek; Tab wychodzi z tabeli, Enter = zapisz wynik, Delete = usun
        ustaw_tabele(self.tabela, enter=self.zapisz_wynik, delete=self.usun)
        self.tabela.horizontalHeader().setStretchLastSection(True)  # ostatnia kolumna do konca okna

        # przyciski i pasek obok siebie
        przyciski = QHBoxLayout()
        przyciski.addWidget(self.przycisk_wgraj)
        przyciski.addWidget(self.przycisk_usun)
        przyciski.addWidget(self.przycisk_zapisz)
        przyciski.addWidget(self.napis_wgrywania)
        przyciski.addWidget(self.pasek)
        przyciski.addStretch()  # dosuwa przyciski do lewej

        self.napis_wymagan = QLabel(WYMAGANIA_FILMU)
        # przycisk "Wgraj film" ma w opisie dostepnym te same wymagania (czytnik ekranu przeczyta je przy fokusie)
        self.przycisk_wgraj.setAccessibleDescription(WYMAGANIA_FILMU)

        # rola bez prawa wgrywania nie widzi przyciskow
        if not moze_wgrywac:
            self.przycisk_wgraj.hide()
            self.przycisk_usun.hide()
            self.napis_wymagan.hide()

        # przyciski na gorze, pod nimi wymagania i tabela
        uklad = QVBoxLayout(self)
        uklad.addLayout(przyciski)
        uklad.addWidget(self.napis_wymagan)
        uklad.addWidget(self.tabela)

        # po przejsciu na zakladke z klawiatury fokus tutaj
        self.pierwsze_pole = self.przycisk_wgraj if moze_wgrywac else self.tabela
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
            self, f"Wybierz film ({OPIS_LIMITU_DLUGOSCI})", "", "Filmy MP4 i MOV (*.mp4 *.mov)"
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
        self.blad_ostatniego = False
        oglos(self.napis_wgrywania, "Wgrywanie filmu, proszę czekać.")

        # odpalamy watek, a jak skonczy (z bledem albo bez) to wywola koniec_wgrywania
        self.watek = WatekWgrywania(sciezka)
        self.watek.blad.connect(self.blad_wgrywania)
        self.watek.finished.connect(self.koniec_wgrywania)
        self.watek.start()

    # watek zglosil blad
    def blad_wgrywania(self, tekst):
        self.blad_ostatniego = True
        QMessageBox.warning(self, "Nie można wgrać filmu", tekst)

    # watek skonczyl prace
    def koniec_wgrywania(self):
        self.watek = None
        self.pasek.hide()
        self.napis_wgrywania.hide()
        self.przycisk_wgraj.setEnabled(True)
        self.przycisk_usun.setEnabled(True)
        self.odswiez_tabele()
        if not self.blad_ostatniego:
            oglos(self.tabela, "Film wgrany. Jest na liście zadań.")
        self.przycisk_wgraj.setFocus()

    # usuwanie filmu
    def usun(self):
        zaznaczone = self.tabela.selectionModel().selectedRows()

        # pusta lista znaczy ze nic nie jest zaznaczone (Delete na tabeli dziala tylko dla roli z wgrywaniem)
        if not zaznaczone or not self.moze_wgrywac:
            return

        film = self.filmy[zaznaczone[0].row()]

        # filmu w trakcie przetwarzania nie usuwamy, bo potok wlasnie go czyta
        if film.get("status") == STATUS_PRZETWARZANIE:
            QMessageBox.information(self, "Trwa przetwarzanie", "Tego filmu nie można teraz usunąć.")
            return

        # pytamy czy na pewno usunac
        if not potwierdz(self, "Usunąć film?", f"Czy na pewno usunąć „{film['nazwa']}”?"):
            return

        try:
            magazyn.usun_film(film["plik"])
        except magazyn.BladMagazynu as blad:
            QMessageBox.warning(self, "Nie można usunąć filmu", str(blad))
        else:
            oglos(self.tabela, f"Usunięto „{film['nazwa']}”.")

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
