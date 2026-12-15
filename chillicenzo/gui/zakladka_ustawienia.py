# zakladka "Ustawienia i retencja": jak dlugo trzymamy oryginaly w archiwum (od 5 sekund do 7 dni)
# po tym czasie oryginal (i osobny dzwiek MP3) jest usuwany, a ocenzurowany wynik zostaje

from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSpinBox, QVBoxLayout,
    QWidget,
)

from chillicenzo.dane import magazyn
from chillicenzo.gui.dostepnosc import oglos, potwierdz

# jednostki do wyboru: nazwa i ile to sekund
JEDNOSTKI = [("sekundy", 1), ("minuty", 60), ("godziny", 3600), ("dni", 24 * 3600)]


# sekundy na czytelny tekst, np. 90 -> "1 min 30 s"
def opis_czasu(sekundy):
    dni, reszta = divmod(int(sekundy), 24 * 3600)
    godziny, reszta = divmod(reszta, 3600)
    minuty, sekundy = divmod(reszta, 60)
    kawalki = []
    if dni:
        kawalki.append(f"{dni} d")
    if godziny:
        kawalki.append(f"{godziny} h")
    if minuty:
        kawalki.append(f"{minuty} min")
    if sekundy or not kawalki:
        kawalki.append(f"{sekundy} s")
    return " ".join(kawalki)


# najwieksza jednostka, w ktorej czas wychodzi rowno, np. 7200 -> (2, "godziny")
def na_jednostke(sekundy):
    for indeks in range(len(JEDNOSTKI) - 1, -1, -1):
        mnoznik = JEDNOSTKI[indeks][1]
        if sekundy % mnoznik == 0:
            return sekundy // mnoznik, indeks
    return sekundy, 0


class ZakladkaUstawienia(QWidget):
    def __init__(self):
        super().__init__()

        self.pole_liczba = QSpinBox()
        self.pole_liczba.setRange(1, magazyn.MAKS_RETENCJA)
        self.pole_liczba.setAccessibleName("Czas przechowywania oryginałów")
        self.pole_jednostka = QComboBox()
        for nazwa, _ in JEDNOSTKI:
            self.pole_jednostka.addItem(nazwa)
        self.pole_jednostka.setAccessibleName("Jednostka czasu przechowywania")

        wiersz = QHBoxLayout()
        wiersz.addWidget(self.pole_liczba)
        wiersz.addWidget(self.pole_jednostka)
        wiersz.addStretch()

        self.napis_obecna = QLabel("")
        przycisk_zapisz = QPushButton("&Zapisz")
        przycisk_zapisz.clicked.connect(self.zapisz)

        formularz = QFormLayout()
        etykieta = QLabel("&Przechowuj oryginały przez:")
        etykieta.setBuddy(self.pole_liczba)  # Alt+P przenosi do liczby (wiersz to uklad, nie pole)
        formularz.addRow(etykieta, wiersz)
        formularz.addRow("Obecnie:", self.napis_obecna)
        formularz.addRow(QLabel("Dozwolone od 5 sekund do 7 dni. Po tym czasie oryginał filmu i dźwięk MP3 "
                                "są usuwane z archiwum,\na ocenzurowany wynik zostaje. Czas liczymy od wgrania filmu. "
                                "Usunięcie następuje w ciągu kilku sekund po upływie tego czasu."))
        formularz.addRow(przycisk_zapisz)
        grupa = QGroupBox("Retencja danych w archiwum")
        grupa.setLayout(formularz)

        uklad = QVBoxLayout(self)
        uklad.addWidget(grupa)
        uklad.addWidget(QLabel("Filmy, dźwięk, zdjęcia reporterów i listy są zaszyfrowane (AES-256)."))
        uklad.addStretch()

        self.pierwsze_pole = self.pole_liczba
        self.odswiez()

    # wczytanie obecnego ustawienia
    def odswiez(self):
        sekundy = magazyn.wczytaj_retencje()
        liczba, indeks = na_jednostke(sekundy)
        self.pole_liczba.setValue(liczba)
        self.pole_jednostka.setCurrentIndex(indeks)
        self.napis_obecna.setText(opis_czasu(sekundy))

    # retencja w sekundach z formularza
    def sekundy(self):
        return self.pole_liczba.value() * JEDNOSTKI[self.pole_jednostka.currentIndex()][1]

    def zapisz(self):
        sekundy = self.sekundy()
        if sekundy < magazyn.MIN_RETENCJA or sekundy > magazyn.MAKS_RETENCJA:
            QMessageBox.warning(self, "Zły czas", "Czas przechowywania musi wynosić od 5 sekund do 7 dni.")
            return

        # przy krotkim czasie ostrzegamy, bo oryginaly znikna prawie od razu
        if sekundy < 3600:
            if not potwierdz(self, "Krótki czas przechowywania",
                             f"Oryginały starsze niż {opis_czasu(sekundy)} zostaną usunięte. "
                             "Filmów bez oryginału nie da się przetworzyć jeszcze raz. Zapisać?"):
                return

        try:
            magazyn.zapisz_retencje(sekundy)
            usuniete = magazyn.usun_stare()
        except (OSError, magazyn.BladMagazynu) as blad:
            QMessageBox.warning(self, "Nie można zapisać ustawienia", str(blad))
            return
        self.odswiez()
        oglos(self.napis_obecna, f"Zapisano: oryginały przechowywane przez {opis_czasu(sekundy)}.")
        if usuniete:
            QMessageBox.information(self, "Retencja", f"Usunięto oryginały: {usuniete}.")
