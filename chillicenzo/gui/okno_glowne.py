# glowne okno aplikacji: zakladki zalezne od roli zalogowanego uzytkownika

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QMessageBox, QTabWidget, QVBoxLayout, QWidget

from chillicenzo.gui.zakladka_zadania import ZakladkaZadania
from chillicenzo.kontrakty import ROLA_ADMIN, ROLA_OPERATOR, ROLA_ZATWIERDZAJACY

# ktora rola widzi ktore zakladki (DIW: zakladki widza tylko role, ktore moga z nich korzystac)
# akceptowac moze tylko zatwierdzajacy, retencje ustawia tylko admin
ZAKLADKI_DLA_ROLI = {
    ROLA_OPERATOR: ["Zadania", "Nowe zadanie", "Statystyki"],
    ROLA_ZATWIERDZAJACY: ["Zadania", "Do akceptacji", "Statystyki"],
    ROLA_ADMIN: ["Zadania", "Statystyki", "Ustawienia i retencja"],
}

# w ktorym etapie powstanie zakladka, ktorej jeszcze nie ma
ETAP_ZAKLADKI = {
    "Nowe zadanie": 2,
    "Do akceptacji": 4,
    "Statystyki": 5,
    "Ustawienia i retencja": 5,
}


# lista zakladek dla roli (pusta jak rola jest nieznana)
def zakladki_dla_roli(rola):
    return ZAKLADKI_DLA_ROLI.get(rola, [])


# zakladka, ktorej jeszcze nie zrobilismy
def zakladka_w_budowie(nazwa):
    napis = QLabel(f"Zakładka „{nazwa}” powstanie w Etapie {ETAP_ZAKLADKI[nazwa]}.")
    napis.setAlignment(Qt.AlignCenter)
    return napis


class OknoGlowne(QWidget):
    def __init__(self, uzytkownik):
        super().__init__()
        self.uzytkownik = uzytkownik
        self.setWindowTitle("ChilliCenzo")
        self.resize(900, 500)

        # kto jest zalogowany, w prawym gornym rogu
        napis_uzytkownika = QLabel(f"Zalogowano jako: {uzytkownik.login} ({uzytkownik.rola})")
        napis_uzytkownika.setAlignment(Qt.AlignRight)

        # zakladki, Ctrl+Tab przechodzi do nastepnej
        self.zakladki = QTabWidget()
        self.zakladki.setAccessibleName("Zakładki aplikacji")
        self.zakladka_zadania = None

        for nazwa in zakladki_dla_roli(uzytkownik.rola):
            if nazwa == "Zadania":
                # wgrywac filmy moze tylko operator
                self.zakladka_zadania = ZakladkaZadania(uzytkownik.rola == ROLA_OPERATOR)
                self.zakladki.addTab(self.zakladka_zadania, nazwa)
            else:
                self.zakladki.addTab(zakladka_w_budowie(nazwa), nazwa)

        uklad = QVBoxLayout(self)
        uklad.addWidget(napis_uzytkownika)
        uklad.addWidget(self.zakladki)

    # zamykanie okna: nie pozwalamy zamknac w trakcie wgrywania, bo watek by sie urwal
    def closeEvent(self, event):
        if self.zakladka_zadania is not None and self.zakladka_zadania.trwa_wgrywanie():
            QMessageBox.information(self, "Trwa wgrywanie", "Poczekaj, aż film się wgra.")
            event.ignore()
        else:
            event.accept()
