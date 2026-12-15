# zakladka "Do akceptacji": podglad przetworzonego filmu, Akceptuj / Odrzuc
# czlowiek oglada wynik przed wydaniem, bo modele moga cos przeoczyc (twarz z profilu, niewyrazne slowo)
# oryginalow tu nie pokazujemy, ogladac je moze tylko konto "archiwum" w zakladce "Archiwum"

from PySide6.QtWidgets import QHBoxLayout, QLabel, QListWidget, QMessageBox, QPushButton, QVBoxLayout, QWidget

from chillicenzo.dane import magazyn
from chillicenzo.gui.dostepnosc import oglos, potwierdz, ustaw_liste
from chillicenzo.gui.odtwarzacz import Odtwarzacz
from chillicenzo.kontrakty import STATUS_DO_AKCEPTACJI
from chillicenzo.uslugi import zadania


# opis wyniku przetwarzania (wspolny z zakladka "Zaakceptowane")
def opis_filmu(film):
    # co zostalo wyciszone w mowie, zeby osoba akceptujaca mogla to sprawdzic
    wyciszone = ", ".join(film.get("wyciszone", [])) or "nic"
    dzwiek = ""
    if film.get("nazwa_dzwieku"):
        dzwiek = f", dźwięk z pliku „{film['nazwa_dzwieku']}”"
    return (
        f"„{film['nazwa']}”, {film['rozdzielczosc']}{dzwiek}, rozmazane twarze: {film.get('twarze', 0)}, "
        f"klatki z tekstem: {film.get('klatki_z_tekstem', 0)}, "
        f"czas przetwarzania: {film.get('czas_przetwarzania', 0)} s\n"
        f"Wyciszone w mowie: {wyciszone} (słów: {film.get('usuniete_slowa', 0)})"
    )


class ZakladkaDoAkceptacji(QWidget):
    def __init__(self, uzytkownik):
        super().__init__()
        self.uzytkownik = uzytkownik
        self.filmy = []

        # --- lista filmow czekajacych na akceptacje ---
        self.lista = QListWidget()
        self.lista.setAccessibleName("Filmy do akceptacji")
        self.lista.currentRowChanged.connect(self.wybierz_film)
        self.lista.setAccessibleDescription("Enter: odtwórz wybrany film")
        self.napis_pusto = QLabel("Brak filmów do akceptacji.")

        lewa = QVBoxLayout()
        napis_listy = QLabel("&Filmy do akceptacji:")
        napis_listy.setBuddy(self.lista)
        lewa.addWidget(napis_listy)
        lewa.addWidget(self.lista)
        lewa.addWidget(self.napis_pusto)

        # --- odtwarzacz ---
        self.odtwarzacz = Odtwarzacz()

        # --- informacje i decyzja ---
        self.napis_info = QLabel("")
        self.napis_info.setWordWrap(True)
        self.przycisk_akceptuj = QPushButton("&Akceptuj")
        self.przycisk_akceptuj.clicked.connect(self.akceptuj)
        self.przycisk_odrzuc = QPushButton("O&drzuć")
        self.przycisk_odrzuc.clicked.connect(self.odrzuc)
        decyzja = QHBoxLayout()
        decyzja.addWidget(self.napis_info, 1)
        decyzja.addWidget(self.przycisk_odrzuc)
        decyzja.addWidget(self.przycisk_akceptuj)

        prawa = QVBoxLayout()
        prawa.addWidget(self.odtwarzacz, 1)
        prawa.addLayout(decyzja)

        uklad = QHBoxLayout(self)
        uklad.addLayout(lewa, 1)
        uklad.addLayout(prawa, 3)

        # lista -> odtwarzacz -> Odrzuc / Akceptuj; Enter na liscie = odtworz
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

        self.filmy = [f for f in wszystkie if f.get("status") == STATUS_DO_AKCEPTACJI]

        # blockSignals, zeby czyszczenie listy nie odpalalo wybierz_film dla kazdego wiersza
        self.lista.blockSignals(True)
        self.lista.clear()
        for film in self.filmy:
            self.lista.addItem(f"{film['nazwa']} ({film['dodano']})")
        self.lista.blockSignals(False)

        jest_cos = bool(self.filmy)
        self.napis_pusto.setVisible(not jest_cos)
        if jest_cos:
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
        for przycisk in [self.przycisk_akceptuj, self.przycisk_odrzuc]:
            przycisk.setEnabled(film is not None)

        if film is None:
            self.odtwarzacz.pokaz(None)
            self.napis_info.setText("")
            return

        self.napis_info.setText(opis_filmu(film))
        # do odtwarzacza tylko wynik (ocenzurowany film), ale dopiero jak zakladka jest widoczna,
        # zeby nie odszyfrowywac filmu, ktorego nikt nie oglada
        if self.isVisible():
            self.odtwarzacz.pokaz(film["wynik"])

    # po wejsciu na zakladke wczytujemy wybrany film do odtwarzacza
    def showEvent(self, event):
        super().showEvent(event)
        film = self.wybrany_film()
        if film is not None:
            self.odtwarzacz.pokaz(film["wynik"])

    # zapis decyzji i odswiezenie listy
    def zdecyduj(self, zaakceptowany):
        film = self.wybrany_film()
        if film is None:
            return
        # zatrzymujemy, zeby plik nie byl zablokowany (np. przy pozniejszym usuwaniu)
        self.odtwarzacz.zatrzymaj()
        try:
            zadania.zdecyduj(film, zaakceptowany, self.uzytkownik.login)
        except magazyn.BladMagazynu as blad:
            QMessageBox.warning(self, "Nie można zapisać decyzji", str(blad))
        else:
            oglos(self.lista, f"„{film['nazwa']}” {'zaakceptowany' if zaakceptowany else 'odrzucony'}.")
        self.odswiez()
        # fokus wraca na liste (nastepny film), a jak lista pusta, nie zostaje na wylaczonym przycisku
        self.lista.setFocus()

    def akceptuj(self):
        self.zdecyduj(True)

    def odrzuc(self):
        if potwierdz(self, "Odrzucić film?",
                     "Film wróci do listy w „Nowe zadanie”, żeby przetworzyć go jeszcze raz."):
            self.zdecyduj(False)
