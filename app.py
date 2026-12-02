# start programu
# uruchamianie: python app.py (albo przycisk Run w VS Code na tym pliku)

import logging
import sys
import threading

from PySide6.QtWidgets import QApplication, QDialog

from chillicenzo.atrapy import AtrapaUwierzytelniania
from chillicenzo.dane import magazyn, reporterzy
from chillicenzo.logi import ustaw_logi
from chillicenzo.gui.okno_glowne import OknoGlowne
from chillicenzo.gui.okno_logowania import OknoLogowania
from chillicenzo.potoki.broker.uruchom import zbuduj_programy

# logi do pliku logi/chillicenzo.log
ustaw_logi()

# jak program zostal zamkniety w trakcie przetwarzania, film wraca do kolejki, a niedokonczony wynik znika
# do tego: usuwamy jawne kopie z poprzedniego uruchomienia, szyfrujemy pliki sprzed szyfrowania
# i usuwamy oryginaly starsze niz czas retencji
try:
    magazyn.napraw_po_przerwaniu()
    magazyn.zaszyfruj_stare_pliki()
    reporterzy.zaszyfruj_stare_pliki()
    magazyn.usun_stare()
except magazyn.BladMagazynu:
    logging.getLogger("chillicenzo").exception("Nie udalo sie sprawdzic magazynu na starcie")

app = QApplication(sys.argv)

# na razie atrapa: konta "admin" i "archiwum", dowolne haslo, kod 2FA 000000
# jak bedzie prawdziwe logowanie, to podmieniamy tylko te linijke
uwierzytelnianie = AtrapaUwierzytelniania()

# najpierw logowanie, jak ktos zamknie okno to konczymy program
logowanie = OknoLogowania(uwierzytelnianie)
if logowanie.exec() != QDialog.Accepted:
    sys.exit(0)

# modele wczytuja juz procesy brokera przy kazdym zadaniu, tu tylko budujemy programy brokera (C) w tle,
# zeby pierwsze zadanie nie czekalo na kompilacje; daemon = nie blokuje zamkniecia programu
def zbuduj_programy_w_tle():
    try:
        zbuduj_programy()
    except Exception:
        # blad zobaczymy tez przy zadaniu, tu tylko w logach
        logging.getLogger("chillicenzo").exception("Nie udalo sie zbudowac programow brokera")


threading.Thread(target=zbuduj_programy_w_tle, name="budowanie-brokera", daemon=True).start()

okno = OknoGlowne(logowanie.uzytkownik)
okno.show()
sys.exit(app.exec())  # program dziala dopoki nie zamkniemy okna
