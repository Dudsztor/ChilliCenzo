# okna konfiguracji konta: parowanie aplikacji 2FA (kod QR + sekret do przepisania), kody zapasowe,
# pierwsze konto administratora i dokonczenie konfiguracji nowego konta (zmiana hasla tymczasowego, 2FA)
# wszystko da sie przejsc sama klawiatura: Alt+litera przy polach, Enter = przycisk domyslny, Esc = anuluj

from PySide6.QtCore import QRegularExpression, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPixmap, QRegularExpressionValidator
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from chillicenzo.gui.dostepnosc import oglos, ustaw_domyslny
from chillicenzo.uslugi import totp
from chillicenzo.uslugi.logowanie import MIN_DLUGOSC_HASLA, BladKonta

try:
    import qrcode
except ImportError:  # bez paczki dalej mozna sparowac aplikacje, przepisujac sekret
    qrcode = None

# pole na kod: 6 cyfr albo kod zapasowy XXXX-XXXX
WZOR_POLA_KODU = "[0-9A-Za-z-]{0,9}"
ROZMIAR_MODULU = 6  # piksele na jeden "kwadracik" kodu QR


# kod QR jako obrazek (rysujemy sami z macierzy, bez Pillow); None = brak paczki qrcode
def obraz_qr(tekst, modul=ROZMIAR_MODULU):
    if qrcode is None:
        return None
    kod = qrcode.QRCode(border=4, error_correction=qrcode.constants.ERROR_CORRECT_M)
    kod.add_data(tekst)
    kod.make(fit=True)
    macierz = kod.get_matrix()
    obraz = QPixmap(len(macierz) * modul, len(macierz) * modul)
    obraz.fill(QColor("white"))  # QR zawsze czarny na bialym (skanery tego wymagaja, tez w ciemnym motywie)
    malarz = QPainter(obraz)
    for y, wiersz in enumerate(macierz):
        for x, czarny in enumerate(wiersz):
            if czarny:
                malarz.fillRect(x * modul, y * modul, modul, modul, QColor("black"))
    malarz.end()
    return obraz


def pole_kodu(nazwa_dostepna):
    pole = QLineEdit()
    pole.setValidator(QRegularExpressionValidator(QRegularExpression(WZOR_POLA_KODU)))
    pole.setAccessibleName(nazwa_dostepna)
    pole.setPlaceholderText("6 cyfr")
    return pole


def pole_hasla(nazwa_dostepna):
    pole = QLineEdit()
    pole.setEchoMode(QLineEdit.Password)
    pole.setAccessibleName(nazwa_dostepna)
    return pole


# napis z bledem: pogrubiony i ze slowem "Błąd:" (nie tylko kolor), ogloszony czytnikowi ekranu
class NapisBledu(QLabel):
    def __init__(self):
        super().__init__("")
        self.setStyleSheet("font-weight: bold;")
        self.setWordWrap(True)
        self.setAccessibleName("Komunikat")

    def pokaz(self, tekst):
        self.setText("Błąd: " + tekst if tekst else "")
        if tekst:
            oglos(self, "Błąd: " + tekst, pilne=True)


# parowanie aplikacji uwierzytelniajacej: QR, obok zawsze sekret tekstem (osoba niewidoma albo bez aparatu
# przepisze go recznie, WCAG 1.1.1), i pole na kod z aplikacji, ktory potwierdza parowanie
class PanelParowania(QGroupBox):
    def __init__(self, login, tytul="Aplikacja uwierzytelniająca (2FA)"):
        super().__init__(tytul)
        self.sekret = totp.nowy_sekret()

        instrukcja = QLabel(
            "1. Zainstaluj w telefonie aplikację uwierzytelniającą (np. Google Authenticator, Microsoft "
            "Authenticator, Aegis).\n2. Zeskanuj kod QR albo dodaj konto ręcznie, przepisując sekret.\n"
            "3. Wpisz 6-cyfrowy kod, który pokaże aplikacja.")
        instrukcja.setWordWrap(True)

        self.obraz = QLabel()
        obraz = obraz_qr(totp.adres_qr(self.sekret, login))
        if obraz is not None:
            self.obraz.setPixmap(obraz)
            self.obraz.setAccessibleName("Kod QR do zeskanowania aplikacją. Sekret do przepisania jest obok.")
        else:
            self.obraz.setText("(kod QR niedostępny – przepisz sekret)")
        self.obraz.setAlignment(Qt.AlignCenter)

        self.pole_sekretu = QLineEdit(totp.sekret_do_przepisania(self.sekret))
        self.pole_sekretu.setReadOnly(True)
        self.pole_sekretu.setAccessibleName("Sekret do przepisania w aplikacji (typ: oparty na czasie)")
        self.pole_sekretu.setMinimumWidth(300)
        przycisk_kopiuj = QPushButton("Ko&piuj sekret")
        przycisk_kopiuj.clicked.connect(self.kopiuj)
        self.pole_kodu = pole_kodu("Kod z aplikacji uwierzytelniającej")

        wiersz_sekretu = QHBoxLayout()
        wiersz_sekretu.addWidget(self.pole_sekretu, 1)
        wiersz_sekretu.addWidget(przycisk_kopiuj)
        formularz = QFormLayout()
        etykieta_sekretu = QLabel("&Sekret:")
        etykieta_sekretu.setBuddy(self.pole_sekretu)
        formularz.addRow(etykieta_sekretu, wiersz_sekretu)
        formularz.addRow(QLabel("Konto: ChilliCenzo, typ: oparty na czasie, 6 cyfr, co 30 s."))
        etykieta_kodu = QLabel("&Kod z aplikacji:")
        etykieta_kodu.setBuddy(self.pole_kodu)
        formularz.addRow(etykieta_kodu, self.pole_kodu)

        prawa = QVBoxLayout()
        prawa.addWidget(instrukcja)
        prawa.addLayout(formularz)
        prawa.addStretch()
        uklad = QHBoxLayout(self)
        uklad.addWidget(self.obraz)
        uklad.addLayout(prawa, 1)

    def kopiuj(self):
        QGuiApplication.clipboard().setText(self.sekret)
        oglos(self, "Sekret skopiowany do schowka.")

    def kod(self):
        return self.pole_kodu.text().strip()


# kody zapasowe pokazujemy tylko raz: zapis do pliku albo kopia, i potwierdzenie, ze sa zapisane
class OknoKodowZapasowych(QDialog):
    def __init__(self, kody, rodzic=None):
        super().__init__(rodzic)
        self.kody = kody
        self.setWindowTitle("Kody zapasowe")

        opis = QLabel("Każdy kod działa jeden raz, zamiast kodu z aplikacji (np. gdy zgubisz telefon). "
                      "Zapisz je w bezpiecznym miejscu – nie pokażemy ich drugi raz.")
        opis.setWordWrap(True)
        self.pole_kodow = QPlainTextEdit("\n".join(kody))
        self.pole_kodow.setReadOnly(True)
        self.pole_kodow.setAccessibleName("Kody zapasowe, jeden w wierszu")
        self.pole_kodow.setTabChangesFocus(True)  # Tab wychodzi z pola, a nie wpisuje tabulatora
        przycisk_zapisz = QPushButton("&Zapisz do pliku…")
        przycisk_zapisz.clicked.connect(self.zapisz_do_pliku)
        przycisk_kopiuj = QPushButton("Ko&piuj")
        przycisk_kopiuj.clicked.connect(self.kopiuj)
        self.pole_zapisane = QCheckBox("Zapisałem kody w &bezpiecznym miejscu")
        self.przyciski = QDialogButtonBox(QDialogButtonBox.Ok)
        self.przyciski.button(QDialogButtonBox.Ok).setText("&Dalej")
        self.przyciski.button(QDialogButtonBox.Ok).setEnabled(False)
        self.pole_zapisane.toggled.connect(self.przyciski.button(QDialogButtonBox.Ok).setEnabled)
        self.przyciski.accepted.connect(self.accept)

        wiersz = QHBoxLayout()
        wiersz.addWidget(przycisk_zapisz)
        wiersz.addWidget(przycisk_kopiuj)
        wiersz.addStretch()
        uklad = QVBoxLayout(self)
        uklad.addWidget(opis)
        uklad.addWidget(self.pole_kodow)
        uklad.addLayout(wiersz)
        uklad.addWidget(self.pole_zapisane)
        uklad.addWidget(self.przyciski)
        ustaw_domyslny(self, self.przyciski.button(QDialogButtonBox.Ok))
        self.pole_kodow.setFocus()

    # bez potwierdzenia nie zamykamy (Esc tez nie), bo kodow nie da sie potem obejrzec
    def reject(self):
        if self.pole_zapisane.isChecked():
            self.accept()
        else:
            oglos(self, "Najpierw zapisz kody i zaznacz, że są zapisane.", pilne=True)

    def tekst_pliku(self):
        return "ChilliCenzo – kody zapasowe 2FA (każdy działa jeden raz)\n\n" + "\n".join(self.kody) + "\n"

    def zapisz_do_pliku(self):
        sciezka, _ = QFileDialog.getSaveFileName(self, "Zapisz kody zapasowe", "chillicenzo_kody_zapasowe.txt",
                                                 "Plik tekstowy (*.txt)")
        if not sciezka:
            return
        try:
            with open(sciezka, "w", encoding="utf-8") as plik:
                plik.write(self.tekst_pliku())
        except OSError as blad:
            QMessageBox.warning(self, "Nie można zapisać pliku", str(blad))
            return
        oglos(self, "Kody zapisane do pliku.")

    def kopiuj(self):
        QGuiApplication.clipboard().setText(self.tekst_pliku())
        oglos(self, "Kody skopiowane do schowka.")


# formularz konfiguracji konta w jednym oknie (bez krokow "dalej/wstecz", latwiej z klawiatury)
# tryb "pierwszy admin": login + haslo x2 + 2FA; tryb "dokonczenie": haslo x2 (jesli trzeba) + 2FA (jesli trzeba)
class OknoKonfiguracjiKonta(QDialog):
    # uwierzytelnianie = chillicenzo.uslugi.logowanie.Uwierzytelnianie
    # wymagana = WymaganaKonfiguracja (dokonczenie) albo None (pierwsze konto administratora)
    def __init__(self, uwierzytelnianie, wymagana=None, rodzic=None):
        super().__init__(rodzic)
        self.uwierzytelnianie = uwierzytelnianie
        self.wymagana = wymagana
        self.uzytkownik = None
        self.kody = None
        pierwszy = wymagana is None
        zmiana_hasla = pierwszy or wymagana.zmiana_hasla
        ustaw_2fa = pierwszy or wymagana.ustaw_2fa

        if pierwszy:
            self.setWindowTitle("ChilliCenzo – utwórz konto administratora")
            wstep = ("Nie ma jeszcze żadnego konta. Utwórz konto administratora. Logowanie wymaga hasła "
                     "i kodu z aplikacji uwierzytelniającej w telefonie (2FA).")
        else:
            self.setWindowTitle("ChilliCenzo – dokończ konfigurację konta")
            co = []
            if zmiana_hasla:
                co.append("ustaw własne hasło w miejsce tymczasowego")
            if ustaw_2fa:
                co.append("sparuj aplikację uwierzytelniającą (2FA)")
            wstep = f"Konto „{wymagana.login}”: zanim wejdziesz do programu, " + " i ".join(co) + "."
        napis_wstepu = QLabel(wstep)
        napis_wstepu.setWordWrap(True)

        uklad = QVBoxLayout(self)
        uklad.addWidget(napis_wstepu)

        self.pole_login = None
        self.pole_haslo = self.pole_haslo2 = None
        if zmiana_hasla:
            formularz = QFormLayout()
            if pierwszy:
                self.pole_login = QLineEdit("admin")
                self.pole_login.setAccessibleName("Login administratora")
                etykieta = QLabel("&Login:")
                etykieta.setBuddy(self.pole_login)
                formularz.addRow(etykieta, self.pole_login)
            self.pole_haslo = pole_hasla("Nowe hasło")
            self.pole_haslo2 = pole_hasla("Powtórz nowe hasło")
            for tekst, pole in [("&Hasło:", self.pole_haslo), ("Po&wtórz hasło:", self.pole_haslo2)]:
                etykieta = QLabel(tekst)
                etykieta.setBuddy(pole)
                formularz.addRow(etykieta, pole)
            formularz.addRow(QLabel(f"Co najmniej {MIN_DLUGOSC_HASLA} znaków, bez loginu. "
                                    "Najłatwiej: kilka przypadkowych słów."))
            grupa = QGroupBox("Hasło")
            grupa.setLayout(formularz)
            uklad.addWidget(grupa)

        self.panel = None
        if ustaw_2fa:
            login = wymagana.login if wymagana else "admin"
            self.panel = PanelParowania(login)
            uklad.addWidget(self.panel)

        self.napis_bledu = NapisBledu()
        uklad.addWidget(self.napis_bledu)
        przyciski = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        przyciski.button(QDialogButtonBox.Ok).setText("&Zapisz i wejdź" if not pierwszy else "&Utwórz konto")
        przyciski.button(QDialogButtonBox.Cancel).setText("Anuluj")
        przyciski.accepted.connect(self.zatwierdz)
        przyciski.rejected.connect(self.reject)
        uklad.addWidget(przyciski)
        ustaw_domyslny(self, przyciski.button(QDialogButtonBox.Ok))

        pierwsze_pole = self.pole_login or self.pole_haslo or self.panel.pole_kodu
        pierwsze_pole.setFocus()

    def _blad(self, tekst, pole):
        self.napis_bledu.pokaz(tekst)
        if pole is not None:
            pole.setFocus()
            pole.selectAll()

    def zatwierdz(self):
        haslo = None
        if self.pole_haslo is not None:
            haslo = self.pole_haslo.text()
            if haslo != self.pole_haslo2.text():
                self._blad("Hasła się różnią.", self.pole_haslo2)
                return
        kod = self.panel.kod() if self.panel is not None else None
        if self.panel is not None and (len(kod) != 6 or not kod.isdigit()):
            self._blad("Wpisz 6-cyfrowy kod z aplikacji.", self.panel.pole_kodu)
            return
        try:
            if self.wymagana is None:
                self.uzytkownik, self.kody = self.uwierzytelnianie.utworz_pierwszego_admina(
                    self.pole_login.text(), haslo, self.panel.sekret, kod)
            else:
                self.uzytkownik, self.kody = self.uwierzytelnianie.dokoncz_konfiguracje(
                    self.wymagana.bilet, haslo, self.panel.sekret if self.panel else None, kod)
        except BladKonta as blad:
            tekst = str(blad)
            if "Kod" in tekst and self.panel is not None:
                pole = self.panel.pole_kodu
            elif "Login" in tekst and self.pole_login is not None:
                pole = self.pole_login
            else:
                pole = self.pole_haslo
            self._blad(tekst, pole)
            return

        if self.kody:
            OknoKodowZapasowych(self.kody, self).exec()
        self.accept()
