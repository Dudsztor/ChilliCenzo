# "Moje konto" (Ctrl+Shift+K, kazda rola): zmiana hasla, nowe kody zapasowe, ponowne sparowanie 2FA

from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QGroupBox, QLabel, QPushButton, QVBoxLayout,
)

from chillicenzo.dane.magazyn import BladMagazynu
from chillicenzo.gui.dostepnosc import oglos, ustaw_domyslny
from chillicenzo.gui.konfiguracja_konta import (
    NapisBledu, OknoKodowZapasowych, PanelParowania, pole_hasla, pole_kodu,
)
from chillicenzo.uslugi.logowanie import MIN_DLUGOSC_HASLA, BladKonta


def wiersz(formularz, tekst, pole):
    etykieta = QLabel(tekst)
    etykieta.setBuddy(pole)
    formularz.addRow(etykieta, pole)


# ponowne sparowanie: aktualny kod (ze starej aplikacji albo zapasowy) + nowy sekret i kod z nowej aplikacji
class OknoParowania(QDialog):
    def __init__(self, uwierzytelnianie, uzytkownik, rodzic=None):
        super().__init__(rodzic)
        self.uwierzytelnianie = uwierzytelnianie
        self.uzytkownik = uzytkownik
        self.setWindowTitle("Sparuj aplikację 2FA od nowa")
        self.pole_obecny = pole_kodu("Aktualny kod ze starej aplikacji albo kod zapasowy")
        self.pole_obecny.setPlaceholderText("6 cyfr albo XXXX-XXXX")
        formularz = QFormLayout()
        wiersz(formularz, "&Obecny kod:", self.pole_obecny)
        formularz.addRow(QLabel("Kod ze starej aplikacji albo kod zapasowy (np. przy zgubionym telefonie)."))
        self.panel = PanelParowania(uzytkownik.login, "Nowa aplikacja")
        self.napis_bledu = NapisBledu()
        przyciski = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        przyciski.button(QDialogButtonBox.Ok).setText("&Zapisz")
        przyciski.button(QDialogButtonBox.Cancel).setText("Anuluj")
        przyciski.accepted.connect(self.zatwierdz)
        przyciski.rejected.connect(self.reject)
        uklad = QVBoxLayout(self)
        uklad.addLayout(formularz)
        uklad.addWidget(self.panel)
        uklad.addWidget(self.napis_bledu)
        uklad.addWidget(przyciski)
        ustaw_domyslny(self, przyciski.button(QDialogButtonBox.Ok))
        self.pole_obecny.setFocus()

    def zatwierdz(self):
        try:
            kody = self.uwierzytelnianie.sparuj_ponownie(self.uzytkownik, self.pole_obecny.text().strip(),
                                                         self.panel.sekret, self.panel.kod())
        except (BladKonta, BladMagazynu) as blad:
            tekst = str(blad)
            self.napis_bledu.pokaz(tekst)
            pole = self.pole_obecny if tekst.startswith("Nieprawidłowy") else self.panel.pole_kodu
            pole.setFocus()
            pole.selectAll()
            return
        OknoKodowZapasowych(kody, self).exec()
        self.accept()


class OknoMojeKonto(QDialog):
    def __init__(self, uwierzytelnianie, uzytkownik, rodzic=None):
        super().__init__(rodzic)
        self.uwierzytelnianie = uwierzytelnianie
        self.uzytkownik = uzytkownik
        self.setWindowTitle(f"Moje konto – {uzytkownik.login}")

        # --- haslo ---
        self.pole_stare = pole_hasla("Obecne hasło")
        self.pole_nowe = pole_hasla("Nowe hasło")
        self.pole_nowe2 = pole_hasla("Powtórz nowe hasło")
        przycisk_haslo = QPushButton("&Zmień hasło")
        przycisk_haslo.clicked.connect(self.zmien_haslo)
        formularz = QFormLayout()
        wiersz(formularz, "O&becne hasło:", self.pole_stare)
        wiersz(formularz, "&Nowe hasło:", self.pole_nowe)
        wiersz(formularz, "Po&wtórz nowe:", self.pole_nowe2)
        formularz.addRow(QLabel(f"Co najmniej {MIN_DLUGOSC_HASLA} znaków, bez loginu."))
        formularz.addRow(przycisk_haslo)
        grupa_hasla = QGroupBox("Hasło")
        grupa_hasla.setLayout(formularz)

        # --- 2FA ---
        self.pole_kodu = pole_kodu("Aktualny kod z aplikacji")
        przycisk_kody = QPushButton("Nowe &kody zapasowe")
        przycisk_kody.clicked.connect(self.nowe_kody)
        przycisk_paruj = QPushButton("&Sparuj nową aplikację…")
        przycisk_paruj.clicked.connect(self.paruj)
        formularz_2fa = QFormLayout()
        wiersz(formularz_2fa, "&Aktualny kod:", self.pole_kodu)
        formularz_2fa.addRow(QLabel("Nowe kody zapasowe zastępują stare (wymagają aktualnego kodu z aplikacji)."))
        formularz_2fa.addRow(przycisk_kody)
        formularz_2fa.addRow(przycisk_paruj)
        grupa_2fa = QGroupBox("Aplikacja uwierzytelniająca (2FA)")
        grupa_2fa.setLayout(formularz_2fa)

        self.napis_stanu = NapisBledu()
        zamknij = QDialogButtonBox(QDialogButtonBox.Close)
        zamknij.button(QDialogButtonBox.Close).setText("Zamknij")  # Esc tez zamyka
        zamknij.rejected.connect(self.reject)

        uklad = QVBoxLayout(self)
        uklad.addWidget(grupa_hasla)
        uklad.addWidget(grupa_2fa)
        uklad.addWidget(self.napis_stanu)
        uklad.addWidget(zamknij)
        # kilka niezaleznych czesci, wiec Enter niczego nie wykonuje (kazda ma swoj przycisk z Alt+litera)
        ustaw_domyslny(self, None)
        self.pole_stare.setFocus()

    def _sukces(self, tekst):
        self.napis_stanu.setText(tekst)
        oglos(self.napis_stanu, tekst)

    def _blad(self, tekst, pole):
        self.napis_stanu.pokaz(tekst)
        pole.setFocus()
        pole.selectAll()

    def zmien_haslo(self):
        if self.pole_nowe.text() != self.pole_nowe2.text():
            self._blad("Nowe hasła się różnią.", self.pole_nowe2)
            return
        try:
            self.uwierzytelnianie.zmien_haslo(self.uzytkownik, self.pole_stare.text(), self.pole_nowe.text())
        except (BladKonta, BladMagazynu) as blad:
            tekst = str(blad)
            self._blad(tekst, self.pole_stare if tekst.startswith("Obecne") else self.pole_nowe)
            return
        for pole in [self.pole_stare, self.pole_nowe, self.pole_nowe2]:
            pole.clear()
        self._sukces("Hasło zmienione.")

    def nowe_kody(self):
        try:
            kody = self.uwierzytelnianie.nowe_kody_zapasowe(self.uzytkownik, self.pole_kodu.text().strip())
        except (BladKonta, BladMagazynu) as blad:
            self._blad(str(blad), self.pole_kodu)
            return
        self.pole_kodu.clear()
        OknoKodowZapasowych(kody, self).exec()
        self._sukces("Nowe kody zapasowe zapisane, stare przestały działać.")

    def paruj(self):
        if OknoParowania(self.uwierzytelnianie, self.uzytkownik, self).exec() == QDialog.Accepted:
            self._sukces("Nowa aplikacja sparowana, stara przestała działać.")
