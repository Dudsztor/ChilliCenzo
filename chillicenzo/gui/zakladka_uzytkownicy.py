# zakladka "Uzytkownicy" (tylko admin): konta, role, stan 2FA i blokady; dodawanie i reset kont
# kazda zmiana jest w logach (kto, komu, co), hasla tymczasowe pokazujemy tylko raz

import datetime

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from chillicenzo.dane.magazyn import BladMagazynu
from chillicenzo.gui.dostepnosc import oglos, potwierdz, ustaw_domyslny
from chillicenzo.kontrakty import ROLA_ADMIN, ROLA_ARCHIWUM, BrakUprawnien
from chillicenzo.uslugi.logowanie import BladKonta

KOLUMNY = ["Login", "Rola", "2FA", "Stan", "Kody zapasowe", "Ostatnie logowanie"]
# nazwy rol dla ludzi
OPISY_ROL = {ROLA_ADMIN: "administrator", ROLA_ARCHIWUM: "archiwum (tylko oglądanie oryginałów)"}


def czas_tekstem(czas):
    if not czas:
        return "nigdy"
    return datetime.datetime.fromtimestamp(czas).strftime("%Y-%m-%d %H:%M")


def stan_tekstem(konto):
    stany = []
    if not konto["aktywne"]:
        stany.append("wyłączone")
    if konto["zablokowane"]:
        stany.append("zablokowane")
    if konto["wymaga_zmiany_hasla"]:
        stany.append("hasło tymczasowe")
    return ", ".join(stany) or "aktywne"


# haslo tymczasowe pokazujemy raz, w polu do skopiowania (zeby dalo sie je przeczytac i skopiowac klawiatura)
class OknoHaslaTymczasowego(QDialog):
    def __init__(self, login, haslo, rodzic=None):
        super().__init__(rodzic)
        self.setWindowTitle("Hasło tymczasowe")
        opis = QLabel(f"Hasło tymczasowe dla „{login}”. Przekaż je tej osobie bezpiecznie (nie mailem). "
                      "Przy pierwszym logowaniu (bez kodu) ustawi własne hasło i sparuje aplikację 2FA.\n"
                      "Nie pokażemy go drugi raz.")
        opis.setWordWrap(True)
        self.pole = QLineEdit(haslo)
        self.pole.setReadOnly(True)
        self.pole.setAccessibleName(f"Hasło tymczasowe dla {login}")
        etykieta = QLabel("&Hasło:")
        etykieta.setBuddy(self.pole)
        przycisk_kopiuj = QPushButton("Ko&piuj")
        przycisk_kopiuj.clicked.connect(lambda: (QGuiApplication.clipboard().setText(haslo),
                                                 oglos(self, "Hasło skopiowane do schowka.")))
        wiersz = QHBoxLayout()
        wiersz.addWidget(etykieta)
        wiersz.addWidget(self.pole, 1)
        wiersz.addWidget(przycisk_kopiuj)
        przyciski = QDialogButtonBox(QDialogButtonBox.Ok)
        przyciski.accepted.connect(self.accept)
        uklad = QVBoxLayout(self)
        uklad.addWidget(opis)
        uklad.addLayout(wiersz)
        uklad.addWidget(przyciski)
        ustaw_domyslny(self, przyciski.button(QDialogButtonBox.Ok))
        self.pole.setFocus()
        self.pole.selectAll()


class OknoNowegoKonta(QDialog):
    def __init__(self, rodzic=None):
        super().__init__(rodzic)
        self.setWindowTitle("Nowe konto")
        self.pole_login = QLineEdit()
        self.pole_login.setAccessibleName("Login nowego konta")
        self.pole_rola = QComboBox()
        for rola in [ROLA_ARCHIWUM, ROLA_ADMIN]:
            self.pole_rola.addItem(OPISY_ROL[rola], rola)
        self.pole_rola.setAccessibleName("Rola nowego konta")
        formularz = QFormLayout()
        for tekst, pole in [("&Login:", self.pole_login), ("&Rola:", self.pole_rola)]:
            etykieta = QLabel(tekst)
            etykieta.setBuddy(pole)
            formularz.addRow(etykieta, pole)
        formularz.addRow(QLabel("Małe litery bez polskich znaków, cyfry, kropka, _ albo -.\n"
                                "Hasło tymczasowe wygenerujemy i pokażemy po utworzeniu konta."))
        przyciski = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        przyciski.button(QDialogButtonBox.Ok).setText("&Utwórz")
        przyciski.button(QDialogButtonBox.Cancel).setText("Anuluj")
        przyciski.accepted.connect(self.accept)
        przyciski.rejected.connect(self.reject)
        uklad = QVBoxLayout(self)
        uklad.addLayout(formularz)
        uklad.addWidget(przyciski)
        ustaw_domyslny(self, przyciski.button(QDialogButtonBox.Ok))
        self.pole_login.setFocus()

    def login(self):
        return self.pole_login.text().strip()

    def rola(self):
        return self.pole_rola.currentData()


class ZakladkaUzytkownicy(QWidget):
    # uwierzytelnianie = chillicenzo.uslugi.logowanie.Uwierzytelnianie, uzytkownik = zalogowany admin
    def __init__(self, uwierzytelnianie, uzytkownik):
        super().__init__()
        self.uwierzytelnianie = uwierzytelnianie
        self.uzytkownik = uzytkownik
        self.konta = []
        self.wczytano = False

        self.tabela = QTableWidget(0, len(KOLUMNY))
        self.tabela.setHorizontalHeaderLabels(KOLUMNY)
        self.tabela.setAccessibleName("Konta użytkowników")
        self.tabela.setSelectionBehavior(QTableWidget.SelectRows)
        self.tabela.setSelectionMode(QTableWidget.SingleSelection)
        self.tabela.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tabela.setTabKeyNavigation(False)  # Tab wychodzi z tabeli, strzalki chodza po wierszach
        self.tabela.horizontalHeader().setStretchLastSection(True)
        self.tabela.itemSelectionChanged.connect(self.zmiana_zaznaczenia)
        # Delete na tabeli = usun konto
        QShortcut(QKeySequence.Delete, self.tabela, self.usun, context=Qt.WidgetShortcut)

        self.przycisk_dodaj = QPushButton("&Dodaj konto…")
        self.przycisk_dodaj.clicked.connect(self.dodaj)
        self.przycisk_haslo = QPushButton("Resetuj &hasło")
        self.przycisk_haslo.clicked.connect(self.resetuj_haslo)
        self.przycisk_2fa = QPushButton("Resetuj &2FA")
        self.przycisk_2fa.clicked.connect(self.resetuj_2fa)
        self.przycisk_odblokuj = QPushButton("&Odblokuj")
        self.przycisk_odblokuj.clicked.connect(self.odblokuj)
        self.przycisk_aktywne = QPushButton("&Wyłącz")
        self.przycisk_aktywne.clicked.connect(self.przelacz_aktywne)
        self.przycisk_usun = QPushButton("&Usuń konto")
        self.przycisk_usun.clicked.connect(self.usun)
        self.przyciski_konta = [self.przycisk_haslo, self.przycisk_2fa, self.przycisk_odblokuj,
                                self.przycisk_aktywne, self.przycisk_usun]

        przyciski = QHBoxLayout()
        przyciski.addWidget(self.przycisk_dodaj)
        for przycisk in self.przyciski_konta:
            przyciski.addWidget(przycisk)
        przyciski.addStretch()

        self.napis_stanu = QLabel("")
        self.napis_stanu.setWordWrap(True)
        self.napis_stanu.setAccessibleName("Stan")

        uklad = QVBoxLayout(self)
        uklad.addWidget(QLabel("Logowanie wymaga hasła i kodu z aplikacji uwierzytelniającej (2FA). "
                               "Po 5 nieudanych próbach konto blokuje się na 15 minut.\n"
                               "Swoje hasło i 2FA zmieniasz w „Moje konto” (Ctrl+Shift+K)."))
        uklad.addLayout(przyciski)
        uklad.addWidget(self.tabela, 1)
        uklad.addWidget(self.napis_stanu)
        self.zmiana_zaznaczenia()

    # liste wczytujemy dopiero, jak ktos wejdzie na zakladke
    def showEvent(self, event):
        super().showEvent(event)
        if not self.wczytano:
            self.odswiez()

    def odswiez(self):
        wybrany = self.wybrane_konto()
        try:
            self.konta = sorted(self.uwierzytelnianie.lista_kont(), key=lambda k: k["login"])
        except BladMagazynu as blad:
            self.konta = []
            QMessageBox.warning(self, "Nie można wczytać kont", str(blad))
        self.wczytano = True
        self.tabela.setRowCount(len(self.konta))
        for wiersz, konto in enumerate(self.konta):
            login = konto["login"] + (" (ty)" if konto["login"] == self.uzytkownik.login else "")
            wartosci = [login, OPISY_ROL.get(konto["rola"], konto["rola"]),
                        "tak" if konto["2fa"] else "nie (do sparowania)", stan_tekstem(konto),
                        str(konto["kody_zapasowe"]), czas_tekstem(konto["ostatnie_logowanie"])]
            for kolumna, tekst in enumerate(wartosci):
                self.tabela.setItem(wiersz, kolumna, QTableWidgetItem(tekst))
        self.tabela.resizeColumnsToContents()
        if wybrany is not None:
            for wiersz, konto in enumerate(self.konta):
                if konto["login"] == wybrany["login"]:
                    self.tabela.selectRow(wiersz)
        self.zmiana_zaznaczenia()

    def wybrane_konto(self):
        zaznaczone = self.tabela.selectionModel().selectedRows()
        if not zaznaczone or zaznaczone[0].row() >= len(self.konta):
            return None
        return self.konta[zaznaczone[0].row()]

    def zmiana_zaznaczenia(self):
        konto = self.wybrane_konto()
        # swojego konta tu nie zmieniamy ("Moje konto"), wiec przyciski sa wtedy wylaczone
        cudze = konto is not None and konto["login"] != self.uzytkownik.login
        for przycisk in self.przyciski_konta:
            przycisk.setEnabled(cudze)
        if konto is not None:
            self.przycisk_odblokuj.setEnabled(cudze and konto["zablokowane"])
            self.przycisk_aktywne.setText("&Włącz" if not konto["aktywne"] else "&Wyłącz")

    # wykonanie zmiany konta, komunikat i odswiezenie listy
    def wykonaj(self, akcja, komunikat):
        try:
            wynik = akcja()
        except (BladKonta, BrakUprawnien, BladMagazynu) as blad:
            QMessageBox.warning(self, "Nie można zmienić konta", str(blad))
            return None
        self.odswiez()
        self.napis_stanu.setText(komunikat)
        oglos(self.napis_stanu, komunikat)
        return wynik

    def dodaj(self):
        okno = OknoNowegoKonta(self)
        if okno.exec() != QDialog.Accepted:
            return
        login = okno.login().lower()
        haslo = self.wykonaj(lambda: self.uwierzytelnianie.dodaj_konto(self.uzytkownik, login, okno.rola()),
                             f"Dodano konto „{login}”.")
        if haslo:
            OknoHaslaTymczasowego(login, haslo, self).exec()

    def resetuj_haslo(self):
        konto = self.wybrane_konto()
        if konto is None or not potwierdz(self, "Zresetować hasło?",
                                          f"Obecne hasło „{konto['login']}” przestanie działać. "
                                          "Dostanie hasło tymczasowe do zmiany przy logowaniu."):
            return
        haslo = self.wykonaj(lambda: self.uwierzytelnianie.resetuj_haslo(self.uzytkownik, konto["login"]),
                             f"Zresetowano hasło konta „{konto['login']}”.")
        if haslo:
            OknoHaslaTymczasowego(konto["login"], haslo, self).exec()

    def resetuj_2fa(self):
        konto = self.wybrane_konto()
        if konto is None or not potwierdz(self, "Zresetować 2FA?",
                                          f"Aplikacja i kody zapasowe „{konto['login']}” przestaną działać. "
                                          "Przy następnym logowaniu (hasłem, bez kodu) sparuje aplikację od nowa."):
            return
        self.wykonaj(lambda: self.uwierzytelnianie.resetuj_2fa(self.uzytkownik, konto["login"]),
                     f"Zresetowano 2FA konta „{konto['login']}”.")

    def odblokuj(self):
        konto = self.wybrane_konto()
        if konto is not None:
            self.wykonaj(lambda: self.uwierzytelnianie.odblokuj(self.uzytkownik, konto["login"]),
                         f"Odblokowano konto „{konto['login']}”.")

    def przelacz_aktywne(self):
        konto = self.wybrane_konto()
        if konto is None:
            return
        wlacz = not konto["aktywne"]
        if not wlacz and not potwierdz(self, "Wyłączyć konto?",
                                       f"„{konto['login']}” nie będzie mógł się zalogować, dopóki go nie włączysz."):
            return
        self.wykonaj(lambda: self.uwierzytelnianie.ustaw_aktywne(self.uzytkownik, konto["login"], wlacz),
                     f"{'Włączono' if wlacz else 'Wyłączono'} konto „{konto['login']}”.")

    def usun(self):
        konto = self.wybrane_konto()
        if konto is None or konto["login"] == self.uzytkownik.login:
            return
        if not potwierdz(self, "Usunąć konto?", f"Czy na pewno usunąć konto „{konto['login']}”?"):
            return
        self.wykonaj(lambda: self.uwierzytelnianie.usun_konto(self.uzytkownik, konto["login"]),
                     f"Usunięto konto „{konto['login']}”.")
