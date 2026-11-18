# start programu
# uruchamianie: python app.py (albo przycisk Run w VS Code na tym pliku)

import sys

from PySide6.QtWidgets import QApplication, QDialog

from chillicenzo.atrapy import AtrapaUwierzytelniania
from chillicenzo.gui.okno_glowne import OknoGlowne
from chillicenzo.gui.okno_logowania import OknoLogowania

app = QApplication(sys.argv)

# na razie atrapa: kod 2FA 000000, login "admin" / "zatwierdzajacy" / cokolwiek innego = operator
# jak Kacper skonczy logowanie, to podmieniamy tylko te linijke
uwierzytelnianie = AtrapaUwierzytelniania()

# najpierw logowanie, jak ktos zamknie okno to konczymy program
logowanie = OknoLogowania(uwierzytelnianie)
if logowanie.exec() != QDialog.Accepted:
    sys.exit(0)

okno = OknoGlowne(logowanie.uzytkownik)
okno.show()
sys.exit(app.exec())  # program dziala dopoki nie zamkniemy okna
