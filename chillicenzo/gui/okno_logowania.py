# okno logowania: login, haslo i kod 2FA (WF-01)

from PySide6.QtCore import QRegularExpression
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (
    QDialog, QFormLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout,
)

from chillicenzo.kontrakty import BladLogowania


class OknoLogowania(QDialog):
    # uwierzytelnianie to obiekt z metoda zaloguj() (na razie atrapa, potem prawdziwe od Kacpra)
    def __init__(self, uwierzytelnianie):
        super().__init__()
        self.uwierzytelnianie = uwierzytelnianie
        self.uzytkownik = None  # tu trafi zalogowany uzytkownik

        self.setWindowTitle("ChilliCenzo – logowanie")
        self.setMinimumWidth(340)  # zeby dluzszy komunikat bledu sie miescil

        # pola do wpisania
        self.pole_login = QLineEdit()
        self.pole_haslo = QLineEdit()
        self.pole_haslo.setEchoMode(QLineEdit.Password)  # kropki zamiast hasla
        self.pole_kod = QLineEdit()
        # kod 2FA to 6 cyfr, innych znakow nie da sie wpisac
        self.pole_kod.setValidator(QRegularExpressionValidator(QRegularExpression("[0-9]{0,6}")))

        # opisy dla czytnikow ekranu (WCAG)
        self.pole_login.setAccessibleName("Login")
        self.pole_haslo.setAccessibleName("Hasło")
        self.pole_kod.setAccessibleName("Kod z aplikacji uwierzytelniającej")

        # tu pokazujemy blad logowania
        self.etykieta_bledu = QLabel("")
        # bez wlasnego koloru, bo czerwony slabo widac na ciemnym motywie Windows (WCAG: kontrast)
        # blad poznac po pogrubieniu i slowie "Błąd:", a nie tylko po kolorze
        self.etykieta_bledu.setStyleSheet("font-weight: bold;")
        self.etykieta_bledu.setWordWrap(True)

        przycisk_zaloguj = QPushButton("Zaloguj")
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
        uklad.addWidget(self.etykieta_bledu)
        uklad.addWidget(przycisk_zaloguj)

    # klikniecie Zaloguj
    def zaloguj(self):
        login = self.pole_login.text().strip()
        haslo = self.pole_haslo.text()
        kod = self.pole_kod.text()

        # najpierw sprawdzamy czy wszystko jest wpisane
        if not login or not haslo or len(kod) != 6:
            self.pokaz_blad("Wpisz login, hasło i 6-cyfrowy kod 2FA.")
            return

        try:
            self.uzytkownik = self.uwierzytelnianie.zaloguj(login, haslo, kod)
        except BladLogowania as blad:
            self.pokaz_blad(str(blad))
            self.pole_kod.clear()  # kod i tak sie zaraz zmieni, wiec czyscimy
            return

        self.accept()  # zamyka okno z wynikiem "OK"

    # pokazanie bledu pod formularzem
    def pokaz_blad(self, tekst):
        self.etykieta_bledu.setText("Błąd: " + tekst)
