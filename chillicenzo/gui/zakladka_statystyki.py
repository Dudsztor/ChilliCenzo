# zakladka "Statystyki": ile slow usunieto, wydajnosc przetwarzania i ilosc przetworzonych danych

from PySide6.QtWidgets import (
    QFormLayout, QGroupBox, QLabel, QMessageBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from chillicenzo.dane import magazyn
from chillicenzo.gui.dostepnosc import ustaw_tabele
from chillicenzo.uslugi import zadania

# naglowki tabeli z przetworzonymi filmami
KOLUMNY = ["Nazwa", "Długość", "Czas przetwarzania", "Szybkość", "Usunięte słowa", "Twarze", "Oryginał", "Wynik"]


# bajty na tekst w MB albo GB
def na_rozmiar(bajty):
    mb = bajty / 1024 / 1024
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    return f"{mb:.1f} MB"


# sekundy na tekst godziny:minuty:sekundy
def na_czas(sekundy):
    sekundy = int(round(sekundy))
    godziny, reszta = divmod(sekundy, 3600)
    minuty, sekundy = divmod(reszta, 60)
    if godziny:
        return f"{godziny}:{minuty:02d}:{sekundy:02d}"
    return f"{minuty}:{sekundy:02d}"


class ZakladkaStatystyki(QWidget):
    def __init__(self):
        super().__init__()

        # napisy z wartosciami, uzupelniane w odswiez()
        self.napisy = {}
        nazwy_slow = [
            ("usuniete_slowa", "Usunięte (wyciszone) słowa:"),
            ("wyciszenia", "Wyciszone fragmenty mowy:"),
            ("twarze", "Rozmazane twarze:"),
            ("klatki_z_tekstem", "Klatki z rozmazanym tekstem:"),
        ]
        nazwy_wydajnosci = [
            ("szybkosc", "Szybkość (sekund filmu na sekundę pracy):"),
            ("klatki_na_sekunde", "Klatek na sekundę:"),
            ("mb_na_sekunde", "Przepustowość:"),
            ("sekundy_przetwarzania", "Łączny czas przetwarzania:"),
        ]
        nazwy_danych = [
            ("filmy", "Filmy w magazynie:"),
            ("przetworzone", "Przetworzone filmy:"),
            ("zaakceptowane", "Zaakceptowane / odrzucone:"),
            ("sekundy_filmu", "Łączna długość przetworzonych filmów:"),
            ("klatki", "Przetworzone klatki:"),
            ("bajty_wejscia", "Przetworzone dane (oryginały):"),
            ("bajty_wyniku", "Wyniki w magazynie:"),
        ]

        uklad = QVBoxLayout(self)
        for tytul, nazwy in [("Anonimizacja", nazwy_slow), ("Wydajność", nazwy_wydajnosci),
                             ("Ilość przetworzonych danych", nazwy_danych)]:
            formularz = QFormLayout()
            for klucz, opis in nazwy:
                napis = QLabel("–")
                napis.setAccessibleName(opis)
                self.napisy[klucz] = napis
                formularz.addRow(opis, napis)
            grupa = QGroupBox(tytul)
            grupa.setLayout(formularz)
            uklad.addWidget(grupa)

        self.tabela = QTableWidget(0, len(KOLUMNY))
        self.tabela.setHorizontalHeaderLabels(KOLUMNY)
        self.tabela.setAccessibleName("Statystyki przetworzonych filmów")
        ustaw_tabele(self.tabela)  # Tab wychodzi z tabeli, strzalki chodza po wierszach
        self.tabela.horizontalHeader().setStretchLastSection(True)
        napis_tabeli = QLabel("&Przetworzone filmy:")
        napis_tabeli.setBuddy(self.tabela)
        uklad.addWidget(napis_tabeli)
        self.pierwsze_pole = self.tabela
        uklad.addWidget(self.tabela, 1)

        self.odswiez()

    # policzenie wszystkiego na nowo (np. po przejsciu na zakladke)
    def odswiez(self):
        try:
            filmy = magazyn.wczytaj_liste()
        except magazyn.BladMagazynu as blad:
            filmy = []
            QMessageBox.warning(self, "Nie można wczytać listy filmów", str(blad))

        s = zadania.statystyki(filmy)
        self.napisy["usuniete_slowa"].setText(str(s["usuniete_slowa"]))
        self.napisy["wyciszenia"].setText(str(s["wyciszenia"]))
        self.napisy["twarze"].setText(str(s["twarze"]))
        self.napisy["klatki_z_tekstem"].setText(str(s["klatki_z_tekstem"]))
        self.napisy["szybkosc"].setText(f"{s['szybkosc']:.2f}×")
        self.napisy["klatki_na_sekunde"].setText(f"{s['klatki_na_sekunde']:.1f} kl/s")
        self.napisy["mb_na_sekunde"].setText(f"{s['mb_na_sekunde']:.2f} MB/s")
        self.napisy["sekundy_przetwarzania"].setText(na_czas(s["sekundy_przetwarzania"]))
        self.napisy["filmy"].setText(str(s["filmy"]))
        self.napisy["przetworzone"].setText(str(s["przetworzone"]))
        self.napisy["zaakceptowane"].setText(f"{s['zaakceptowane']} / {s['odrzucone']}")
        self.napisy["sekundy_filmu"].setText(na_czas(s["sekundy_filmu"]))
        self.napisy["klatki"].setText(str(s["klatki"]))
        self.napisy["bajty_wejscia"].setText(na_rozmiar(s["bajty_wejscia"]))
        self.napisy["bajty_wyniku"].setText(na_rozmiar(s["bajty_wyniku"]))

        # tabela: tylko filmy z wynikiem
        przetworzone = [f for f in filmy if f.get("wynik")]
        self.tabela.setRowCount(len(przetworzone))
        for wiersz, film in enumerate(przetworzone):
            czas = film.get("czas_przetwarzania_dokladny", film.get("czas_przetwarzania", 0))
            if czas > 0:
                szybkosc = f"{film.get('dlugosc', 0) / czas:.2f}×"
            else:
                szybkosc = "–"
            wartosci = [
                film["nazwa"],
                na_czas(film.get("dlugosc", 0)),
                na_czas(czas),
                szybkosc,
                str(film.get("usuniete_slowa", 0)),
                str(film.get("twarze", 0)),
                na_rozmiar(film.get("rozmiar", 0)),
                na_rozmiar(film.get("rozmiar_wyniku", 0)),
            ]
            for kolumna, tekst in enumerate(wartosci):
                self.tabela.setItem(wiersz, kolumna, QTableWidgetItem(tekst))
        self.tabela.resizeColumnsToContents()
