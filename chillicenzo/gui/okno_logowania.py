# okno logowania: login, haslo i kod 2FA
# kod = 6 cyfr z aplikacji uwierzytelniajacej albo jednorazowy kod zapasowy XXXX-XXXX
# nowe konto (albo po resecie przez admina) loguje sie bez kodu i od razu konczy konfiguracje

from PySide6.QtCore import QRegularExpression
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (
    QDialog, QFormLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout,
)

from chillicenzo.gui.dostepnosc import oglos
from chillicenzo.kontrakty import BladLogowania, WymaganaKonfiguracja

# w pole kodu: cyfry albo kod zapasowy (litery, cyfry i kreska)
WZOR_POLA_KODU = "[0-9A-Za-z-]{0,9}"


# czy wpisany kod ma dobra postac: 6 cyfr albo 8 znakow kodu zapasowego (z kreska albo bez)
def poprawna_postac_kodu(kod):
    bez_kreski = kod.replace("-", "")
    return (len(kod) == 6 and kod.isdigit()) or (len(bez_kreski) == 8 and bez_kreski.isalnum())


class OknoLogowania(QDialog):
    # uwierzytelnianie = chillicenzo.uslugi.logowanie.Uwierzytelnianie; okno dostaje gotowy obiekt
    # (zamiast tworzyc go samo), bo ten sam obiekt idzie potem do okna glownego i "Mojego konta"
    def __init__(self, uwierzytelnianie):
        super().__init__()
        self.uwierzytelnianie = uwierzytelnianie
        self.uzytkownik = None  # tu trafi zalogowany uzytkownik

        self.setWindowTitle("ChilliCenzo – logowanie")
        self.setMinimumWidth(380)  # zeby dluzszy komunikat bledu sie miescil

        # pola do wpisania
        self.pole_login = QLineEdit()
        self.pole_haslo = QLineEdit()
        self.pole_haslo.setEchoMode(QLineEdit.Password)  # kropki zamiast hasla
        self.pole_kod = QLineEdit()
        self.pole_kod.setValidator(QRegularExpressionValidator(QRegularExpression(WZOR_POLA_KODU)))
        self.pole_kod.setPlaceholderText("6 cyfr albo kod zapasowy")

        # opisy dla czytnikow ekranu (WCAG)
        self.pole_login.setAccessibleName("Login")
        self.pole_haslo.setAccessibleName("Hasło")
        self.pole_kod.setAccessibleName("Kod z aplikacji uwierzytelniającej albo kod zapasowy")
        podpowiedz = QLabel("Kod: 6 cyfr z aplikacji uwierzytelniającej albo kod zapasowy (XXXX-XXXX).\n"
                            "Pierwsze logowanie nowego konta: zostaw kod pusty.")
        podpowiedz.setWordWrap(True)
        self.pole_kod.setAccessibleDescription(podpowiedz.text())

        # tu pokazujemy blad logowania
        self.etykieta_bledu = QLabel("")
        # bez wlasnego koloru, bo czerwony slabo widac na ciemnym motywie Windows (WCAG: kontrast)
        # blad poznac po pogrubieniu i slowie "Błąd:", a nie tylko po kolorze
        self.etykieta_bledu.setStyleSheet("font-weight: bold;")
        self.etykieta_bledu.setWordWrap(True)
        self.etykieta_bledu.setAccessibleName("Komunikat logowania")

        przycisk_zaloguj = QPushButton("&Zaloguj")
        przycisk_zaloguj.setDefault(True)  # Enter = klikniecie Zaloguj
        przycisk_zaloguj.clicked.connect(self.zaloguj)

        # formularz: etykieta po lewej, pole po prawej
        # & przed litera = skrot Alt+litera, ktory przenosi do pola
        formularz = QFormLayout()
        formularz.addRow("&Login:", self.pole_login)
        formularz.addRow("&Hasło:", self.pole_haslo)
        formularz.addRow("&Kod 2FA:", self.pole_kod)

        uklad = QVBoxLayout(self)
        uklad.addLayout(formularz)
        uklad.addWidget(podpowiedz)
        uklad.addWidget(self.etykieta_bledu)
        uklad.addWidget(przycisk_zaloguj)
        self.pole_login.setFocus()

    # klikniecie Zaloguj
    def zaloguj(self):
        login = self.pole_login.text().strip()
        haslo = self.pole_haslo.text()
        kod = self.pole_kod.text().strip()

        # najpierw sprawdzamy czy wszystko jest wpisane (fokus na pierwsze zle pole)
        if not login or not haslo:
            self.pokaz_blad("Wpisz login, hasło i 6-cyfrowy kod 2FA (albo kod zapasowy).",
                            self.pole_login if not login else self.pole_haslo)
            return
        if kod and not poprawna_postac_kodu(kod):
            self.pokaz_blad("Kod to 6-cyfrowy kod z aplikacji albo kod zapasowy w postaci XXXX-XXXX.",
                            self.pole_kod)
            return

        try:
            self.uzytkownik = self.uwierzytelnianie.zaloguj(login, haslo, kod)
        except WymaganaKonfiguracja as wymagana:
            self.dokoncz_konfiguracje(wymagana)
            return
        except BladLogowania as blad:
            # nie wiadomo, czy zle bylo haslo czy kod (celowo), wiec wracamy do hasla; kod i tak sie zmieni
            self.pole_kod.clear()
            self.pole_haslo.clear()
            self.pokaz_blad(str(blad), self.pole_haslo)
            return

        self.accept()  # zamyka okno z wynikiem "OK"

    # nowe konto albo reset: zmiana hasla tymczasowego i/albo sparowanie 2FA, potem od razu do programu
    def dokoncz_konfiguracje(self, wymagana):
        from chillicenzo.gui.konfiguracja_konta import OknoKonfiguracjiKonta
        okno = OknoKonfiguracjiKonta(self.uwierzytelnianie, wymagana, self)
        if okno.exec() == QDialog.Accepted and okno.uzytkownik is not None:
            self.uzytkownik = okno.uzytkownik
            self.accept()
            return
        self.pole_haslo.clear()
        self.pole_kod.clear()
        self.pokaz_blad("Konfiguracja konta nie została dokończona. Zaloguj się jeszcze raz.", self.pole_haslo)

    # pokazanie bledu pod formularzem, ogloszenie go czytnikowi ekranu i fokus do pola do poprawy
    def pokaz_blad(self, tekst, pole=None):
        self.etykieta_bledu.setText("Błąd: " + tekst)
        oglos(self.etykieta_bledu, "Błąd: " + tekst, pilne=True)
        if pole is not None:
            pole.setFocus()
