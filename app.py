# start programu
# uruchamianie: python app.py (albo przycisk Run w VS Code na tym pliku)

import sys

from PySide6.QtWidgets import QApplication

from chillicenzo.gui.okno_glowne import OknoGlowne

app = QApplication(sys.argv)
okno = OknoGlowne()
okno.show()
sys.exit(app.exec())  # program dziala dopoki nie zamkniemy okna
