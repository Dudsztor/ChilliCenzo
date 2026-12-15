# zakladka "Nowe zadanie": wybor filmu i opcji, a potem przetwarzanie w osobnym watku
# (osobny watek, zeby okno nie zamarzalo na czas liczenia filmu i moglo pokazywac postep)

from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from chillicenzo.dane import magazyn, reporterzy
from chillicenzo.gui.dostepnosc import oglos
from chillicenzo.kontrakty import STATUS_OCZEKUJE, STATUS_ODRZUCONY, UstawieniaZadania
from chillicenzo.uslugi import zadania

# rozdzielczosci do wyboru (od 720p do 4K, te same granice sprawdza UstawieniaZadania.bledy), None = jak w oryginale
ROZDZIELCZOSCI = [
    ("Jak w oryginale", None),
    ("1280×720", (1280, 720)),
    ("1920×1080", (1920, 1080)),
    ("2560×1440", (2560, 1440)),
    ("3840×2160", (3840, 2160)),
]

# ktore wgrane filmy mozna jeszcze przetworzyc (odrzucony mozna przetworzyc jeszcze raz)
STATUSY_DO_WYBORU = [STATUS_OCZEKUJE, STATUS_ODRZUCONY]


# utworzenie i przetworzenie zadania w osobnym watku, zeby okno nie zamarzalo
class WatekZadania(QThread):
    postep = Signal(int)  # procent
    blad = Signal(str)
    gotowe = Signal(dict)  # dane filmu po przetworzeniu

    # film = slownik wgranego filmu z listy
    # sciezka_mp3 = osobny dzwiek (obraz z filmu, dzwiek z MP3) albo None
    def __init__(self, film, ustawienia, sciezka_mp3=None):
        super().__init__()
        self.film = film
        self.ustawienia = ustawienia
        self.sciezka_mp3 = sciezka_mp3

    def run(self):
        try:
            film = zadania.ustaw_zadanie(self.film, self.ustawienia, sciezka_mp3=self.sciezka_mp3)
            # zglaszamy 0%, zeby tabela mogla juz pokazac zadanie
            self.postep.emit(0)
            film = zadania.przetworz_zadanie(film, self.ustawienia, self.postep.emit)
            self.gotowe.emit(film)
        except Exception as blad:
            # kazdy blad pokazujemy w oknie, zeby aplikacja sie nie wywrocila
            self.blad.emit(str(blad))


class ZakladkaNoweZadanie(QWidget):
    # sygnal dla glownego okna, ze lista zadan sie zmienila
    zadania_zmienione = Signal()

    def __init__(self):
        super().__init__()
        self.watek = None
        self.filmy = []  # wgrane filmy do wyboru
        self.lista_reporterow = []

        # --- zrodlo: film wgrany w zakladce "Zadania" ---
        self.pole_film = QComboBox()
        self.pole_film.setAccessibleName("Film z listy wgranych")

        wiersz_listy = QHBoxLayout()
        napis_filmu = QLabel("&Wgrany film:")
        napis_filmu.setBuddy(self.pole_film)  # skrot Alt+W
        wiersz_listy.addWidget(napis_filmu)
        wiersz_listy.addWidget(self.pole_film, 1)

        # osobny dzwiek: obraz bierzemy z filmu, a dzwiek z pliku MP3
        self.pole_mp3 = QLineEdit()
        self.pole_mp3.setReadOnly(True)
        self.pole_mp3.setPlaceholderText("brak – dźwięk z filmu")
        self.pole_mp3.setAccessibleName("Osobny dźwięk MP3")
        self.przycisk_mp3 = QPushButton("Wybierz MP3…")
        self.przycisk_mp3.setAccessibleName("Wybierz plik MP3 z dysku")
        self.przycisk_mp3.clicked.connect(self.wybierz_mp3)
        self.przycisk_bez_mp3 = QPushButton("&Bez MP3")
        self.przycisk_bez_mp3.setAccessibleName("Dźwięk z filmu, bez osobnego MP3")
        self.przycisk_bez_mp3.clicked.connect(self.bez_mp3)
        wiersz_mp3 = QHBoxLayout()
        wiersz_mp3.addWidget(QLabel("Dźwięk &MP3:"))
        wiersz_mp3.addWidget(self.pole_mp3, 1)
        wiersz_mp3.addWidget(self.przycisk_mp3)
        wiersz_mp3.addWidget(self.przycisk_bez_mp3)
        # skrot Alt+M przenosi do przycisku wyboru MP3
        wiersz_mp3.itemAt(0).widget().setBuddy(self.przycisk_mp3)

        uklad_zrodla = QVBoxLayout()
        uklad_zrodla.addLayout(wiersz_listy)
        uklad_zrodla.addWidget(QLabel("Nowe filmy (MP4 lub MOV, do 30 minut) wgrywasz w zakładce „Zadania”."))
        uklad_zrodla.addLayout(wiersz_mp3)
        uklad_zrodla.addWidget(QLabel("Z MP3 obraz jest z filmu, a dźwięk z pliku MP3 (przycięty do długości filmu)."))
        grupa_zrodla = QGroupBox("Film")
        grupa_zrodla.setLayout(uklad_zrodla)

        # --- co anonimizowac ---
        self.pole_twarze = QCheckBox("&Twarze")
        self.pole_tekst = QCheckBox("Te&kst i tablice")
        self.pole_glos = QCheckBox("&Głos")
        for pole in [self.pole_twarze, self.pole_tekst, self.pole_glos]:
            pole.setChecked(True)
        self.pole_poltony = QDoubleSpinBox()
        self.pole_poltony.setRange(-12, 12)
        self.pole_poltony.setValue(4)
        self.pole_poltony.setAccessibleName("Przesunięcie głosu w półtonach")
        self.pole_glos.toggled.connect(self.pole_poltony.setEnabled)

        wiersz_opcji = QHBoxLayout()
        wiersz_opcji.addWidget(self.pole_twarze)
        wiersz_opcji.addWidget(self.pole_tekst)
        wiersz_opcji.addWidget(self.pole_glos)
        wiersz_opcji.addStretch()
        uklad_opcji = QFormLayout()
        uklad_opcji.addRow(wiersz_opcji)
        uklad_opcji.addRow("&Przesunięcie głosu (półtony):", self.pole_poltony)
        uklad_opcji.addRow(QLabel("Głos zmieniamy wszystkim osobom, a dane osobowe w mowie są wyciszane."))
        grupa_opcji = QGroupBox("Co anonimizować?")
        grupa_opcji.setLayout(uklad_opcji)

        # --- reporter z listy ---
        self.pole_reporter = QComboBox()
        self.pole_reporter.setAccessibleName("Osoba z mikrofonem, której nie zamazujemy")
        uklad_reportera = QFormLayout()
        uklad_reportera.addRow("&Reporter:", self.pole_reporter)
        uklad_reportera.addRow(QLabel("Reporterów dodajesz w zakładce „Reporterzy”."))
        grupa_reportera = QGroupBox("Osoba z mikrofonem (nie zamazujemy)")
        grupa_reportera.setLayout(uklad_reportera)

        # --- wynik ---
        self.pole_format = QComboBox()
        self.pole_format.addItems(["MP4", "MOV"])
        self.pole_format.setAccessibleName("Format wyniku")
        self.pole_rozdzielczosc = QComboBox()
        for nazwa, _ in ROZDZIELCZOSCI:
            self.pole_rozdzielczosc.addItem(nazwa)
        self.pole_rozdzielczosc.setAccessibleName("Rozdzielczość wyniku")
        # tych pol nie mozna zmieniac po nacisnieciu Start (do konca przetwarzania)
        self.pola_zablokowane_w_trakcie = [
            self.pole_film, self.przycisk_mp3, self.przycisk_bez_mp3,
            self.pole_twarze, self.pole_tekst, self.pole_glos, self.pole_poltony,
            self.pole_reporter, self.pole_format, self.pole_rozdzielczosc,
        ]

        # --- przyciski i postep ---
        self.przycisk_anuluj = QPushButton("&Anuluj")
        self.przycisk_anuluj.setAccessibleDescription("Czyści formularz")
        self.przycisk_anuluj.clicked.connect(self.wyczysc)
        self.przycisk_start = QPushButton("&Start")
        self.przycisk_start.clicked.connect(self.start)
        self.pasek = QProgressBar()
        self.pasek.setRange(0, 100)
        self.pasek.setAccessibleName("Postęp przetwarzania")
        self.pasek.hide()
        self.napis_stanu = QLabel("")
        self.napis_stanu.setWordWrap(True)
        self.napis_stanu.setAccessibleName("Stan przetwarzania")
        self.ostatnio_ogloszone = -1  # procent ostatnio ogloszony czytnikowi ekranu (co 10%)

        przyciski = QHBoxLayout()
        przyciski.addWidget(self.przycisk_anuluj)
        przyciski.addWidget(self.przycisk_start)
        przyciski.addWidget(self.pasek, 1)

        # wszystko razem, & przed litera = skrot Alt+litera
        formularz = QFormLayout()
        formularz.addRow(grupa_zrodla)
        formularz.addRow(grupa_opcji)
        formularz.addRow(grupa_reportera)
        formularz.addRow("&Format wyniku:", self.pole_format)
        formularz.addRow("Ro&zdzielczość:", self.pole_rozdzielczosc)

        uklad = QVBoxLayout(self)
        uklad.addLayout(formularz)
        uklad.addLayout(przyciski)
        uklad.addWidget(self.napis_stanu)
        uklad.addStretch()

        self.pierwsze_pole = self.pole_film
        self.odswiez()

    # wczytanie na nowo listy wgranych filmow i reporterow (np. po przejsciu na zakladke)
    def odswiez(self):
        # w trakcie przetwarzania nie ruszamy formularza
        if self.trwa_przetwarzanie():
            return

        try:
            wszystkie = magazyn.wczytaj_liste()
            self.lista_reporterow = reporterzy.wczytaj_reporterow()
        except magazyn.BladMagazynu as blad:
            wszystkie = []
            self.lista_reporterow = []
            QMessageBox.warning(self, "Nie można wczytać listy", str(blad))

        # filmy: tylko te, ktore mozna jeszcze przetworzyc (i maja jeszcze oryginal, patrz retencja)
        self.filmy = [f for f in wszystkie if f.get("status", STATUS_OCZEKUJE) in STATUSY_DO_WYBORU
                      and not f.get("oryginal_usuniety")]
        self.pole_film.clear()
        for film in self.filmy:
            self.pole_film.addItem(f"{film['nazwa']} ({film['status']}, dodano {film['dodano']})")
        if not self.filmy:
            self.pole_film.addItem("brak wgranych filmów")
        self.pole_film.setEnabled(bool(self.filmy))

        # reporterzy: pierwsza pozycja = bez reportera
        wybrany = self.pole_reporter.currentText()
        self.pole_reporter.clear()
        self.pole_reporter.addItem("brak – rozmazujemy wszystkich")
        for reporter in self.lista_reporterow:
            self.pole_reporter.addItem(reporter["nazwa"])
        # zostawiamy wybor, jesli reporter dalej jest na liscie
        indeks = self.pole_reporter.findText(wybrany)
        if indeks >= 0:
            self.pole_reporter.setCurrentIndex(indeks)

    # czy trwa przetwarzanie (okno glowne pyta przy zamykaniu)
    def trwa_przetwarzanie(self):
        return self.watek is not None and self.watek.isRunning()

    def wybierz_mp3(self):
        sciezka, _ = QFileDialog.getOpenFileName(self, "Wybierz dźwięk", "", "Dźwięk MP3 (*.mp3)")
        if sciezka:
            self.pole_mp3.setText(sciezka)
            oglos(self.pole_mp3, f"Wybrano dźwięk {Path(sciezka).name}.")

    def bez_mp3(self):
        self.pole_mp3.clear()
        oglos(self.pole_mp3, "Dźwięk z filmu, bez osobnego MP3.")

    # pliki wybranego reportera, pusta lista = bez reportera
    def pliki_reportera(self):
        indeks = self.pole_reporter.currentIndex()
        if indeks <= 0:
            return []
        return reporterzy.pliki_reportera(self.lista_reporterow[indeks - 1])

    # ustawienia z formularza w postaci z kontraktow
    def ustawienia(self):
        return UstawieniaZadania(
            rozmazuj_twarze=self.pole_twarze.isChecked(),
            rozmazuj_tekst=self.pole_tekst.isChecked(),
            moduluj_glos=self.pole_glos.isChecked(),
            przesuniecie_poltonow=self.pole_poltony.value(),
            format_wyjscia=self.pole_format.currentText().lower(),
            rozdzielczosc_wyjscia=ROZDZIELCZOSCI[self.pole_rozdzielczosc.currentIndex()][1],
            zdjecia_reportera=self.pliki_reportera(),
        )

    # Anuluj = czyscimy formularz
    def wyczysc(self):
        self.pole_mp3.clear()
        self.pole_reporter.setCurrentIndex(0)
        self.napis_stanu.setText("")

    def start(self):
        # film bierzemy tylko z listy wgranych
        if not self.filmy:
            QMessageBox.warning(self, "Brak filmu", "Najpierw wgraj film w zakładce „Zadania”.")
            self.pole_film.setFocus()
            return
        film = self.filmy[self.pole_film.currentIndex()]

        ustawienia = self.ustawienia()
        bledy = ustawienia.bledy()
        if bledy:
            QMessageBox.warning(self, "Popraw ustawienia", "\n".join(bledy))
            # fokus na pierwsze pole do poprawy (jedyny mozliwy blad z formularza: nic nie zaznaczone)
            self.pole_twarze.setFocus()
            return

        # na czas przetwarzania blokujemy caly formularz: zadanie idzie z ustawieniami z chwili Startu,
        # wiec zmiana filmu, MP3, opcji, reportera, formatu albo rozdzielczosci w trakcie niczego by nie zmienila
        self.przycisk_start.setEnabled(False)
        self.przycisk_anuluj.setEnabled(False)
        for pole in self.pola_zablokowane_w_trakcie:
            pole.setEnabled(False)
        self.pasek.setValue(0)
        self.pasek.show()
        self.napis_stanu.setText("Przygotowanie filmu…")
        self.ostatnio_ogloszone = -1
        oglos(self.napis_stanu, "Przetwarzanie rozpoczęte. Postęp będzie ogłaszany co 10 procent.")
        # Start i Anuluj sa teraz wylaczone, wiec fokus na pierwsze pole, a nie "w nigdzie"
        self.pole_film.setFocus()

        self.watek = WatekZadania(film, ustawienia, self.pole_mp3.text() or None)
        self.watek.postep.connect(self.pokaz_postep)
        self.watek.blad.connect(self.blad_zadania)
        self.watek.gotowe.connect(self.zadanie_gotowe)
        self.watek.finished.connect(self.koniec_watku)
        self.watek.start()

    def pokaz_postep(self, procent):
        # 0% = film juz wgrany, zadanie widac w tabeli
        if procent == 0:
            self.zadania_zmienione.emit()
        self.pasek.setValue(procent)
        self.napis_stanu.setText(f"Przetwarzanie: {procent}%")
        if procent // 10 > self.ostatnio_ogloszone // 10 and 0 < procent < 100:
            self.ostatnio_ogloszone = procent
            oglos(self.napis_stanu, f"Przetwarzanie: {procent} procent.")

    def blad_zadania(self, tekst):
        self.napis_stanu.setText("Błąd: " + tekst)
        oglos(self.napis_stanu, "Błąd: " + tekst, pilne=True)
        QMessageBox.warning(self, "Nie udało się przetworzyć filmu", tekst)

    def zadanie_gotowe(self, film):
        # czyscimy formularz, ale napis zostawiamy
        self.wyczysc()
        self.napis_stanu.setText(
            f"Gotowe: „{film['nazwa']}” czeka w zakładce „Do akceptacji”. "
            f"Rozmazane twarze: {film.get('twarze', 0)}, wyciszenia: {film.get('wyciszenia', 0)}."
        )
        oglos(self.napis_stanu, self.napis_stanu.text())

    def koniec_watku(self):
        self.watek = None
        self.pasek.hide()
        self.przycisk_start.setEnabled(True)
        self.przycisk_anuluj.setEnabled(True)
        for pole in self.pola_zablokowane_w_trakcie:
            pole.setEnabled(True)
        # przesuniecie glosu ma sens tylko przy zaznaczonym "Glos"
        self.pole_poltony.setEnabled(self.pole_glos.isChecked())
        self.odswiez()
        self.zadania_zmienione.emit()
