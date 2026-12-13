# zakladka "Na zywo" (tylko admin): strumien RTSP albo film z magazynu -> cenzura -> lokalny serwer RTSP
# bez akceptacji redaktora: ocenzurowana wersja idzie od razu do widzow i zapisuje sie w magazynie
#
# dostepnosc: kazde pole ma etykiete i skrot (Alt+litera), stan strumienia jest tekstem (nie tylko kolorem),
# a zmiany stanu i bledy ogloszamy czytnikom ekranu (QAccessibleAnnouncementEvent)

import threading
import time
from pathlib import Path

from PySide6.QtCore import QThread, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QPushButton, QRadioButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget,
)

from chillicenzo.dane import magazyn, reporterzy
from chillicenzo.gui.dostepnosc import oglos, potwierdz, ustaw_tabele
from chillicenzo.gui.zakladka_nowe_zadanie import ROZDZIELCZOSCI
from chillicenzo.kontrakty import (
    STATUS_NA_ZYWO, STATUS_OCZEKUJE, STATUSY_FILMU_DO_STRUMIENIA, UstawieniaStrumienia, UstawieniaZadania,
)
from chillicenzo.logi import ukryj_haslo
from chillicenzo.potoki import ffmpeg
from chillicenzo.uslugi import zadania

KOLUMNY = ["Nazwa", "Status", "Uruchomił", "Start", "Czas", "Maks. opóźnienie", "Wynik", "Uwagi"]

# progi opisu opoznienia (wymaganie: najwyzej 15 s)
OPOZNIENIE_W_NORMIE_S = 10
LIMIT_OPOZNIENIA_S = 15


def opis_opoznienia(sekundy):
    if sekundy < OPOZNIENIE_W_NORMIE_S:
        return "w normie"
    if sekundy <= LIMIT_OPOZNIENIA_S:
        return "blisko limitu"
    return "przekroczone"


def czas_tekstem(sekundy):
    minuty, sekundy = divmod(int(sekundy), 60)
    godziny, minuty = divmod(minuty, 60)
    return f"{godziny}:{minuty:02d}:{sekundy:02d}"


# wpis strumienia jako wiersz tabeli (kolumny jak w KOLUMNY); te sama liste pokazuje zakladka "Archiwum"
def wiersz_strumienia(wpis):
    uwagi = wpis.get("blad") or ""
    if not uwagi and wpis.get("zatrzymano"):
        uwagi = "zatrzymany"
    if not uwagi and wpis.get("zrodlo_przerwane"):
        uwagi = "źródło przestało nadawać"
    opoznienie = wpis.get("opoznienie_maks_s")
    if wpis.get("status") == STATUS_NA_ZYWO:
        wynik = "w trakcie zapisu"
    elif magazyn.czy_wynik_strumienia(wpis):
        wynik = "zapisany"
    else:
        wynik = "usunięty" if wpis.get("wynik") else "brak"
    return [
        wpis.get("nazwa", ""),
        "nadaje" if wpis.get("status") == STATUS_NA_ZYWO else "zakończony",
        wpis.get("uruchomil", ""),
        wpis.get("start", ""),
        czas_tekstem(wpis.get("czas_trwania", 0)) if wpis.get("czas_trwania") is not None else "",
        f"{opoznienie:.1f} s ({opis_opoznienia(opoznienie)})" if opoznienie is not None else "",
        wynik,
        uwagi,
    ]


# strumienie od najnowszego
def posortuj_strumienie(strumienie):
    return sorted(strumienie, key=lambda w: w.get("start_czas", 0), reverse=True)


# caly strumien w osobnym watku (trwa, az ktos go zatrzyma albo zrodlo przestanie nadawac)
class WatekStrumienia(QThread):
    rozpoczeto = Signal(dict)  # wpis z adresem dla widzow
    stan = Signal(dict)  # co sekunde opoznienie
    zakonczono = Signal(dict)  # wpis po zakonczeniu
    blad = Signal(str)  # strumien w ogole nie ruszyl (np. zle ustawienia, brak serwera)

    def __init__(self, ustawienia, zrodlo, uzytkownik):
        super().__init__()
        self.ustawienia = ustawienia
        self.zrodlo = zrodlo
        self.uzytkownik = uzytkownik
        self.zatrzymaj = threading.Event()

    def run(self):
        try:
            wpis = zadania.uruchom_strumien(self.ustawienia, self.zrodlo, self.uzytkownik,
                                            rozpoczeto=self.rozpoczeto.emit, stan=self.stan.emit,
                                            zatrzymaj=self.zatrzymaj)
            self.zakonczono.emit(wpis)
        except Exception as blad:
            self.blad.emit(ukryj_haslo(str(blad)))


# sprawdzenie zrodla RTSP (ffprobe) bez zamrazania okna
class WatekSprawdzenia(QThread):
    wynik = Signal(bool, str)

    def __init__(self, adres):
        super().__init__()
        self.adres = adres

    def run(self):
        try:
            info = ffmpeg.odczytaj_film(self.adres, wymagaj_dlugosci=False)
            self.wynik.emit(True, f"Źródło nadaje: {info['szerokosc']}×{info['wysokosc']}, "
                                  f"{info['fps']:.0f} kl/s.")
        except Exception as blad:
            self.wynik.emit(False, ukryj_haslo(str(blad)))


class ZakladkaNaZywo(QWidget):
    def __init__(self, uzytkownik):
        super().__init__()
        self.uzytkownik = uzytkownik
        self.watek = None
        self.watek_sprawdzenia = None
        self.filmy = []
        self.lista_reporterow = []
        self.strumienie = []
        self.start_czas = None
        self.ostatni_opis_opoznienia = None

        # --- zrodlo ---
        self.wybor_rtsp = QRadioButton("Strumi&eń RTSP")
        self.wybor_filmu = QRadioButton("&Film z magazynu (nadawany w tempie odtwarzania)")
        self.wybor_rtsp.setChecked(True)
        # Qt w zwyklej grupie pol wyboru zatrzymuje Tab tylko na zaznaczonym (drugie wybiera sie strzalkami),
        # wiec Tabem nie dalo sie dojsc do "Film z magazynu"; tu Tab staje na obu, a Spacja wybiera
        # dlatego grupa nie pilnuje sama, zeby zaznaczone bylo jedno: robi to wybierz_zrodlo
        grupa_wyboru = QButtonGroup(self)
        grupa_wyboru.setExclusive(False)
        for pole, rtsp in [(self.wybor_rtsp, True), (self.wybor_filmu, False)]:
            pole.setAutoExclusive(False)
            grupa_wyboru.addButton(pole)
            pole.clicked.connect(lambda _=False, rtsp=rtsp: self.wybierz_zrodlo(rtsp))
        self.pole_adresu = QLineEdit()
        self.pole_adresu.setPlaceholderText("rtsp://login:hasło@adres-kamery:554/ścieżka")
        self.pole_adresu.setAccessibleName("Adres źródła RTSP")
        self.przycisk_sprawdz = QPushButton("&Sprawdź źródło")
        self.przycisk_sprawdz.clicked.connect(self.sprawdz_zrodlo)
        self.pole_filmu = QComboBox()
        self.pole_filmu.setAccessibleName("Film z magazynu")
        self.napis_zrodla = QLabel("")
        self.napis_zrodla.setWordWrap(True)
        self.napis_zrodla.setAccessibleName("Wynik sprawdzenia źródła")
        self.wybor_rtsp.toggled.connect(self.zmiana_zrodla)

        wiersz_adresu = QHBoxLayout()
        wiersz_adresu.addWidget(self.pole_adresu, 1)
        wiersz_adresu.addWidget(self.przycisk_sprawdz)
        uklad_zrodla = QFormLayout()
        uklad_zrodla.addRow(self.wybor_rtsp)
        etykieta_adresu = QLabel("&Adres:")
        etykieta_adresu.setBuddy(self.pole_adresu)
        uklad_zrodla.addRow(etykieta_adresu, wiersz_adresu)
        uklad_zrodla.addRow(self.wybor_filmu)
        etykieta_filmu = QLabel("F&ilm:")
        etykieta_filmu.setBuddy(self.pole_filmu)
        uklad_zrodla.addRow(etykieta_filmu, self.pole_filmu)
        uklad_zrodla.addRow(self.napis_zrodla)
        grupa_zrodla = QGroupBox("Źródło")
        grupa_zrodla.setLayout(uklad_zrodla)

        # --- co anonimizowac (jak w "Nowym zadaniu") ---
        self.pole_twarze = QCheckBox("&Twarze")
        self.pole_tekst = QCheckBox("Te&kst i tablice")
        self.pole_glos = QCheckBox("&Głos")
        for pole in [self.pole_twarze, self.pole_tekst, self.pole_glos]:
            pole.setChecked(True)
        self.pole_poltony = QDoubleSpinBox()
        self.pole_poltony.setRange(-12, 12)
        self.pole_poltony.setValue(4)
        self.pole_poltony.setAccessibleName("Przesunięcie głosu w półtonach")
        self.pole_glos.toggled.connect(self.pole_poltony.setEnabled)
        self.pole_reporter = QComboBox()
        self.pole_reporter.setAccessibleName("Osoba z mikrofonem, której nie zamazujemy")
        self.pole_rozdzielczosc = QComboBox()
        for nazwa, _ in ROZDZIELCZOSCI:
            self.pole_rozdzielczosc.addItem(nazwa)
        self.pole_rozdzielczosc.setAccessibleName("Rozdzielczość strumienia")

        wiersz_opcji = QHBoxLayout()
        wiersz_opcji.addWidget(self.pole_twarze)
        wiersz_opcji.addWidget(self.pole_tekst)
        wiersz_opcji.addWidget(self.pole_glos)
        wiersz_opcji.addStretch()
        uklad_opcji = QFormLayout()
        uklad_opcji.addRow(wiersz_opcji)
        etykieta_poltonow = QLabel("&Przesunięcie głosu (półtony):")
        etykieta_poltonow.setBuddy(self.pole_poltony)
        uklad_opcji.addRow(etykieta_poltonow, self.pole_poltony)
        uklad_opcji.addRow(QLabel("Bez opcji „Głos” strumień idzie bez dźwięku (mowa nie jest sprawdzana)."))
        etykieta_reportera = QLabel("&Reporter:")
        etykieta_reportera.setBuddy(self.pole_reporter)
        uklad_opcji.addRow(etykieta_reportera, self.pole_reporter)
        etykieta_rozdzielczosci = QLabel("Ro&zdzielczość:")
        etykieta_rozdzielczosci.setBuddy(self.pole_rozdzielczosc)
        uklad_opcji.addRow(etykieta_rozdzielczosci, self.pole_rozdzielczosc)
        uklad_opcji.addRow(QLabel("Przy źródle 4K zalecamy 1920×1080: mniejsze opóźnienie."))
        grupa_opcji = QGroupBox("Co anonimizować?")
        grupa_opcji.setLayout(uklad_opcji)

        # --- start / stop i stan ---
        ostrzezenie = QLabel("Uwaga: wynik jest publikowany od razu, bez akceptacji redaktora. "
                             "Ocenzurowana wersja zapisuje się w magazynie.")
        ostrzezenie.setWordWrap(True)
        self.przycisk_start = QPushButton("&Uruchom strumień")
        self.przycisk_start.clicked.connect(self.start)
        self.przycisk_stop = QPushButton("Zatrzymaj stru&mień")
        self.przycisk_stop.clicked.connect(self.stop)
        self.przycisk_stop.setEnabled(False)
        przyciski = QHBoxLayout()
        przyciski.addWidget(self.przycisk_start)
        przyciski.addWidget(self.przycisk_stop)
        przyciski.addStretch()

        self.napis_stanu = QLabel("Strumień nie jest uruchomiony.")
        self.napis_stanu.setWordWrap(True)
        self.napis_stanu.setAccessibleName("Stan strumienia")
        self.pole_adres_widzow = QLineEdit()
        self.pole_adres_widzow.setReadOnly(True)
        self.pole_adres_widzow.setAccessibleName("Adres strumienia dla widzów")
        self.przycisk_kopiuj = QPushButton("K&opiuj adres")
        self.przycisk_kopiuj.clicked.connect(self.kopiuj_adres)
        self.przycisk_kopiuj.setEnabled(False)
        wiersz_widzow = QHBoxLayout()
        wiersz_widzow.addWidget(self.pole_adres_widzow, 1)
        wiersz_widzow.addWidget(self.przycisk_kopiuj)
        self.napis_czasu = QLabel("–")
        self.napis_czasu.setAccessibleName("Czas nadawania")
        self.napis_opoznienia = QLabel("–")
        self.napis_opoznienia.setAccessibleName("Opóźnienie obrazu")
        uklad_stanu = QFormLayout()
        uklad_stanu.addRow("Stan:", self.napis_stanu)
        etykieta_widzow = QLabel("A&dres dla widzów:")
        etykieta_widzow.setBuddy(self.pole_adres_widzow)
        uklad_stanu.addRow(etykieta_widzow, wiersz_widzow)
        uklad_stanu.addRow("Czas nadawania:", self.napis_czasu)
        uklad_stanu.addRow("Opóźnienie obrazu:", self.napis_opoznienia)
        grupa_stanu = QGroupBox("Strumień")
        grupa_stanu.setLayout(uklad_stanu)

        # --- historia ---
        self.tabela = QTableWidget(0, len(KOLUMNY))
        self.tabela.setHorizontalHeaderLabels(KOLUMNY)
        self.tabela.setAccessibleName("Historia strumieni na żywo")
        self.tabela.setAccessibleDescription("Enter: zapisz wynik, Delete: usuń wpis")
        self.tabela.horizontalHeader().setStretchLastSection(True)
        self.przycisk_zapisz = QPushButton("Zapisz &wynik…")
        self.przycisk_zapisz.clicked.connect(self.zapisz_wynik)
        self.przycisk_usun = QPushButton("Usuń wpis z wy&nikiem")
        self.przycisk_usun.clicked.connect(self.usun)
        ustaw_tabele(self.tabela, enter=self.zapisz_wynik, delete=self.usun)
        przyciski_historii = QHBoxLayout()
        przyciski_historii.addWidget(self.przycisk_zapisz)
        przyciski_historii.addWidget(self.przycisk_usun)
        przyciski_historii.addStretch()
        uklad_historii = QVBoxLayout()
        uklad_historii.addLayout(przyciski_historii)
        uklad_historii.addWidget(self.tabela)
        grupa_historii = QGroupBox("Historia strumieni")
        grupa_historii.setLayout(uklad_historii)

        uklad = QVBoxLayout(self)
        uklad.addWidget(grupa_zrodla)
        uklad.addWidget(grupa_opcji)
        uklad.addWidget(ostrzezenie)
        uklad.addLayout(przyciski)
        uklad.addWidget(grupa_stanu)
        uklad.addWidget(grupa_historii, 1)

        self.zegar = QTimer(self)
        self.zegar.timeout.connect(self.pokaz_czas)

        self.pierwsze_pole = self.wybor_rtsp
        self.zmiana_zrodla()
        self.odswiez()

    # ---------- pomocnicze ----------

    # komunikat dla czytnika ekranu (bledy pilne, reszta "grzecznie", po skonczeniu mowy)
    def ogloś(self, tekst, pilne=False):
        oglos(self.napis_stanu, tekst, pilne)

    def ustaw_stan(self, tekst, pilne=False):
        self.napis_stanu.setText(tekst)
        self.ogloś(tekst, pilne)

    def trwa_strumien(self):
        return self.watek is not None and self.watek.isRunning()

    # zaznaczone jest zawsze dokladnie jedno zrodlo (klikniecie zaznaczonego go nie odznacza)
    def wybierz_zrodlo(self, rtsp):
        self.wybor_rtsp.setChecked(rtsp)
        self.wybor_filmu.setChecked(not rtsp)

    def zmiana_zrodla(self):
        rtsp = self.wybor_rtsp.isChecked()
        self.pole_adresu.setEnabled(rtsp)
        self.przycisk_sprawdz.setEnabled(rtsp)
        self.pole_filmu.setEnabled(not rtsp and bool(self.filmy))

    def odswiez(self):
        try:
            wszystkie = magazyn.wczytaj_liste()
            self.lista_reporterow = reporterzy.wczytaj_reporterow()
            self.strumienie = magazyn.wczytaj_strumienie()
        except magazyn.BladMagazynu as blad:
            wszystkie, self.lista_reporterow, self.strumienie = [], [], []
            QMessageBox.warning(self, "Nie można wczytać listy", str(blad))

        if not self.trwa_strumien():
            # tylko filmy bez ocenzurowanej wersji (nie "do akceptacji" ani zaakceptowane) i z oryginalem
            self.filmy = [f for f in wszystkie if not f.get("oryginal_usuniety")
                          and f.get("status", STATUS_OCZEKUJE) in STATUSY_FILMU_DO_STRUMIENIA]
            self.pole_filmu.clear()
            for film in self.filmy:
                self.pole_filmu.addItem(f"{film['nazwa']} ({film.get('status', STATUS_OCZEKUJE)}, "
                                        f"dodano {film['dodano']})")
            if not self.filmy:
                self.pole_filmu.addItem("brak nieocenzurowanych filmów w magazynie")
            self.zmiana_zrodla()

            wybrany = self.pole_reporter.currentText()
            self.pole_reporter.clear()
            self.pole_reporter.addItem("brak – rozmazujemy wszystkich")
            for reporter in self.lista_reporterow:
                self.pole_reporter.addItem(reporter["nazwa"])
            indeks = self.pole_reporter.findText(wybrany)
            if indeks >= 0:
                self.pole_reporter.setCurrentIndex(indeks)

        self.pokaz_historie()

    def pokaz_historie(self):
        self.strumienie = posortuj_strumienie(self.strumienie)
        self.tabela.setRowCount(len(self.strumienie))
        for wiersz, wpis in enumerate(self.strumienie):
            for kolumna, tekst in enumerate(wiersz_strumienia(wpis)):
                self.tabela.setItem(wiersz, kolumna, QTableWidgetItem(tekst))
        self.tabela.resizeColumnsToContents()

    def pliki_reportera(self):
        indeks = self.pole_reporter.currentIndex()
        if indeks <= 0:
            return []
        return reporterzy.pliki_reportera(self.lista_reporterow[indeks - 1])

    def ustawienia(self):
        return UstawieniaZadania(
            rozmazuj_twarze=self.pole_twarze.isChecked(),
            rozmazuj_tekst=self.pole_tekst.isChecked(),
            moduluj_glos=self.pole_glos.isChecked(),
            przesuniecie_poltonow=self.pole_poltony.value(),
            format_wyjscia="mp4",
            rozdzielczosc_wyjscia=ROZDZIELCZOSCI[self.pole_rozdzielczosc.currentIndex()][1],
            zdjecia_reportera=self.pliki_reportera(),
        )

    def zrodlo(self):
        if self.wybor_rtsp.isChecked():
            return UstawieniaStrumienia(zrodlo_rtsp=self.pole_adresu.text().strip())
        if not self.filmy:
            return UstawieniaStrumienia()
        return UstawieniaStrumienia(film=self.filmy[self.pole_filmu.currentIndex()])

    # ---------- akcje ----------

    def sprawdz_zrodlo(self):
        zrodlo = self.zrodlo()
        bledy = zrodlo.bledy()
        if bledy:
            self.napis_zrodla.setText(" ".join(bledy))
            self.ogloś(" ".join(bledy), pilne=True)
            self.pole_adresu.setFocus()
            return
        self.przycisk_sprawdz.setEnabled(False)
        self.napis_zrodla.setText("Sprawdzanie źródła…")
        self.watek_sprawdzenia = WatekSprawdzenia(zrodlo.zrodlo_rtsp)
        self.watek_sprawdzenia.wynik.connect(self.wynik_sprawdzenia)
        self.watek_sprawdzenia.start()

    def wynik_sprawdzenia(self, ok, tekst):
        self.przycisk_sprawdz.setEnabled(self.wybor_rtsp.isChecked())
        self.napis_zrodla.setText(tekst)
        self.ogloś(tekst, pilne=not ok)

    def start(self):
        ustawienia, zrodlo = self.ustawienia(), self.zrodlo()
        bledy = ustawienia.bledy() + zrodlo.bledy()
        if bledy:
            self.napis_zrodla.setText(" ".join(bledy))
            self.ogloś(" ".join(bledy), pilne=True)
            QMessageBox.warning(self, "Popraw ustawienia", "\n".join(bledy))
            (self.pole_adresu if self.wybor_rtsp.isChecked() else self.pole_filmu).setFocus()
            return
        if not potwierdz(self, "Uruchomić strumień?",
                         "Ocenzurowany strumień zostanie opublikowany od razu, bez akceptacji redaktora.\n"
                         "Ocenzurowana wersja zapisze się w magazynie.\n\nUruchomić?"):
            return

        self.przycisk_start.setEnabled(False)
        self.przycisk_stop.setEnabled(True)
        self.pole_adres_widzow.clear()
        self.napis_czasu.setText("–")
        self.napis_opoznienia.setText("–")
        self.ostatni_opis_opoznienia = None
        self.start_czas = None
        self.ustaw_stan("Uruchamianie serwera i wczytywanie modeli…")

        self.watek = WatekStrumienia(ustawienia, zrodlo, self.uzytkownik)
        self.watek.rozpoczeto.connect(self.strumien_rozpoczety)
        self.watek.stan.connect(self.pokaz_stan)
        self.watek.zakonczono.connect(self.strumien_zakonczony)
        self.watek.blad.connect(self.blad_strumienia)
        self.watek.finished.connect(self.koniec_watku)
        self.watek.start()

    def strumien_rozpoczety(self, wpis):
        self.pole_adres_widzow.setText(wpis["adres"])
        self.przycisk_kopiuj.setEnabled(True)
        self.odswiez()

    def pokaz_stan(self, stan):
        if self.start_czas is None:
            # pierwszy pomiar = obraz idzie przez potok
            self.start_czas = time.time()
            self.zegar.start(1000)
            self.ustaw_stan("Nadaje.")
        opoznienie = stan["opoznienie_maks_s"]
        opis = opis_opoznienia(opoznienie)
        self.napis_opoznienia.setText(f"{stan['opoznienie_s']:.1f} s (maks. {opoznienie:.1f} s) – {opis}")
        # czytnik ekranu slyszy tylko zmiane oceny, a nie kazdy pomiar co sekunde
        if opis != self.ostatni_opis_opoznienia:
            if self.ostatni_opis_opoznienia is not None:
                self.ogloś(f"Opóźnienie {opis}: {opoznienie:.0f} s.", pilne=(opis == "przekroczone"))
            self.ostatni_opis_opoznienia = opis

    def pokaz_czas(self):
        if self.start_czas is not None:
            self.napis_czasu.setText(czas_tekstem(time.time() - self.start_czas))

    def kopiuj_adres(self):
        QGuiApplication.clipboard().setText(self.pole_adres_widzow.text())
        self.ogloś("Adres skopiowany do schowka.")

    def stop(self):
        if not self.trwa_strumien():
            return
        if not potwierdz(self, "Zatrzymać strumień?", "Widzowie przestaną odbierać obraz. Zatrzymać strumień?"):
            return
        self.przycisk_stop.setEnabled(False)
        self.ustaw_stan("Zatrzymywanie: dokańczamy to, co jest w drodze, i zapisujemy wynik…")
        self.watek.zatrzymaj.set()

    def strumien_zakonczony(self, wpis):
        if wpis.get("blad"):
            self.ustaw_stan("Strumień zakończony z błędem: " + wpis["blad"], pilne=True)
        elif wpis.get("zrodlo_przerwane"):
            self.ustaw_stan("Źródło przestało nadawać. Strumień zakończony, wynik zapisany w magazynie.", pilne=True)
        else:
            self.ustaw_stan("Strumień zakończony, wynik zapisany w magazynie.")

    def blad_strumienia(self, tekst):
        self.ustaw_stan("Nie udało się uruchomić strumienia: " + tekst, pilne=True)
        QMessageBox.warning(self, "Nie udało się uruchomić strumienia", tekst)

    def koniec_watku(self):
        self.watek = None
        self.zegar.stop()
        self.przycisk_start.setEnabled(True)
        self.przycisk_stop.setEnabled(False)
        self.odswiez()

    def wybrany_wpis(self):
        zaznaczone = self.tabela.selectionModel().selectedRows()
        if not zaznaczone:
            return None
        return self.strumienie[zaznaczone[0].row()]

    def zapisz_wynik(self):
        wpis = self.wybrany_wpis()
        if wpis is None:
            return
        if not wpis.get("wynik"):
            QMessageBox.information(self, "Brak wyniku", "Ten strumień nie ma zapisanego wyniku.")
            return
        propozycja = f"strumien_{wpis.get('start', '').replace(':', '-').replace(' ', '_')}.mp4"
        sciezka, _ = QFileDialog.getSaveFileName(self, "Zapisz wynik strumienia", propozycja, "Film (*.mp4)")
        if not sciezka:
            return
        try:
            magazyn.eksportuj(wpis["wynik"], sciezka)
        except magazyn.BladMagazynu as blad:
            QMessageBox.warning(self, "Nie można zapisać wyniku", str(blad))

    def usun(self):
        wpis = self.wybrany_wpis()
        if wpis is None:
            return
        if not potwierdz(self, "Usunąć wpis?",
                         f"Usunąć wpis „{wpis.get('nazwa', '')}” ({wpis.get('start', '')}) razem z zapisanym wynikiem?"):
            return
        try:
            magazyn.usun_strumien(wpis["id"])
        except magazyn.BladMagazynu as blad:
            QMessageBox.warning(self, "Nie można usunąć wpisu", str(blad))
        self.odswiez()
