# odtwarzacz filmow z magazynu (wspolny dla zakladek "Do akceptacji", "Zaakceptowane" i "Archiwum")
# pliki w magazynie sa zaszyfrowane, wiec na czas ogladania odszyfrowujemy kopie do folderu tymczasowego
# i usuwamy ja zaraz po zatrzymaniu (zmiana filmu, wyjscie z zakladki)
#
# odtwarzacz Qt nie umie H.265 (Qt ma FFmpeg bez tego kodeka), a wiekszosc oryginalow jest w H.265,
# wiec takie filmy przed ogladaniem zamieniamy na H.264 systemowym ffmpeg (tylko kopia do podgladu)
# wszystko to robi osobny watek, zeby okno nie zamarzalo

import subprocess
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaDevices, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget

from chillicenzo.dane import magazyn
from chillicenzo.potoki.ffmpeg import BladFilmu, odczytaj_film, polecenie_podgladu

# kodeki, ktore odtwarzacz Qt umie pokazac bez zamiany
KODEKI_QT = ["h264"]


# milisekundy na tekst minuty:sekundy
def na_czas(ms):
    minuty, sekundy = divmod(ms // 1000, 60)
    return f"{minuty}:{sekundy:02d}"


# przygotowanie filmu do ogladania: odszyfrowanie i (jak trzeba) zamiana na H.264
# nr = numer prosby, zeby odtwarzacz wiedzial, czy wynik jest jeszcze aktualny
class WatekPodgladu(QThread):
    gotowe = Signal(int, str)  # nr, sciezka jawnej kopii
    blad = Signal(int, str)  # nr, opis bledu
    zamiana = Signal(int)  # nr, film trzeba zamienic na H.264 (to chwile trwa)

    def __init__(self, nr, nazwa_pliku):
        super().__init__()
        self.nr = nr
        self.nazwa_pliku = nazwa_pliku
        self.proces = None
        self.przerwany = False

    def run(self):
        kopia = None
        podglad = None
        try:
            kopia = magazyn.odszyfruj_kopie(self.nazwa_pliku)
            info = odczytaj_film(kopia)
            if info["kodek"] in KODEKI_QT:
                self.gotowe.emit(self.nr, str(kopia))
                return

            self.zamiana.emit(self.nr)
            podglad = kopia.with_name(kopia.stem + "_podglad.mp4")
            polecenie = polecenie_podgladu(kopia, podglad, info["szerokosc"], info["wysokosc"])
            self.proces = subprocess.Popen(polecenie, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            # przerwij() moglo przyjsc zanim proces ruszyl
            if self.przerwany:
                self.proces.kill()
            _, bledy = self.proces.communicate()
            magazyn.usun_kopie(kopia)
            kopia = None
            if self.przerwany:
                magazyn.usun_kopie(podglad)
                return
            if self.proces.returncode != 0:
                magazyn.usun_kopie(podglad)
                tekst = bledy.decode("utf-8", errors="replace").strip()[-300:]
                raise BladFilmu("Nie udało się przygotować podglądu: " + tekst)
            self.gotowe.emit(self.nr, str(podglad))
        except Exception as blad:
            magazyn.usun_kopie(kopia)
            self.blad.emit(self.nr, str(blad))

    # przerwanie zamiany (zmiana filmu albo wyjscie z zakladki)
    def przerwij(self):
        self.przerwany = True
        if self.proces is not None and self.proces.poll() is None:
            self.proces.kill()


class Odtwarzacz(QWidget):
    def __init__(self, opis="Podgląd filmu"):
        super().__init__()
        self.kopia = None  # jawna kopia filmu, ktory teraz gra
        self.plik = None  # nazwa tego filmu w magazynie
        self.nr = 0  # numer ostatniej prosby o film (starsze wyniki z watkow wyrzucamy)
        self.watki = []  # watki, ktore jeszcze przygotowuja film

        self.ekran = QVideoWidget()
        self.ekran.setMinimumSize(480, 270)
        self.ekran.setAccessibleName(opis)
        self.dzwiek = QAudioOutput()
        # Qt wybiera glosniki raz, przy starcie, i nie przechodzi sam na nowe domyslne
        # (np. po podlaczeniu albo odlaczeniu sluchawek film gral bez dzwieku), wiec pilnujemy tego sami
        self.urzadzenia = QMediaDevices()
        self.urzadzenia.audioOutputsChanged.connect(self.ustaw_glosniki)
        self.odtwarzacz = QMediaPlayer()
        self.odtwarzacz.setVideoOutput(self.ekran)
        self.odtwarzacz.setAudioOutput(self.dzwiek)

        self.przycisk_odtworz = QPushButton("Odtwórz")
        self.przycisk_odtworz.clicked.connect(self.odtworz_pauza)
        self.przycisk_odtworz.setEnabled(False)
        self.suwak = QSlider(Qt.Horizontal)
        self.suwak.setAccessibleName("Pozycja w filmie")
        self.suwak.sliderMoved.connect(self.odtwarzacz.setPosition)
        self.napis_czasu = QLabel("0:00 / 0:00")
        # co sie dzieje z filmem (przygotowanie, bledy), zeby nie bylo "nic sie nie dzieje"
        self.napis_stanu = QLabel("")
        self.napis_stanu.setWordWrap(True)
        self.napis_stanu.setAccessibleName("Stan odtwarzacza")

        self.odtwarzacz.positionChanged.connect(self.zmiana_pozycji)
        self.odtwarzacz.durationChanged.connect(self.zmiana_dlugosci)
        self.odtwarzacz.playbackStateChanged.connect(self.zmiana_stanu)
        self.odtwarzacz.errorOccurred.connect(self.blad_odtwarzacza)

        sterowanie = QHBoxLayout()
        sterowanie.addWidget(self.przycisk_odtworz)
        sterowanie.addWidget(self.suwak, 1)
        sterowanie.addWidget(self.napis_czasu)

        uklad = QVBoxLayout(self)
        uklad.setContentsMargins(0, 0, 0, 0)
        uklad.addWidget(self.ekran, 1)
        uklad.addLayout(sterowanie)
        uklad.addWidget(self.napis_stanu)

    # wczytanie filmu z magazynu (nazwa pliku w magazynie), None = pusty odtwarzacz
    def pokaz(self, nazwa_pliku):
        # ten sam film jest juz wczytany albo wlasnie sie przygotowuje
        if nazwa_pliku and nazwa_pliku == self.plik:
            return
        self.zatrzymaj()
        if not nazwa_pliku:
            return

        self.plik = nazwa_pliku
        self.napis_stanu.setText("Odszyfrowywanie filmu…")
        watek = WatekPodgladu(self.nr, nazwa_pliku)
        watek.gotowe.connect(self.film_gotowy)
        watek.blad.connect(self.blad_przygotowania)
        watek.zamiana.connect(self.trwa_zamiana)
        self.watki = [w for w in self.watki if w.isRunning()]
        self.watki.append(watek)
        watek.start()

    def trwa_zamiana(self, nr):
        if nr == self.nr:
            self.napis_stanu.setText("Przygotowanie podglądu (film H.265 zamieniamy na H.264)…")

    def film_gotowy(self, nr, sciezka):
        # wynik dla filmu, ktorego juz nie ogladamy: od razu usuwamy kopie
        if nr != self.nr:
            magazyn.usun_kopie(sciezka)
            return
        self.kopia = Path(sciezka)
        self.napis_stanu.setText("")
        self.odtwarzacz.setSource(QUrl.fromLocalFile(sciezka))
        self.przycisk_odtworz.setEnabled(True)

    def blad_przygotowania(self, nr, tekst):
        if nr == self.nr:
            self.napis_stanu.setText("Błąd: nie można otworzyć filmu. " + tekst)

    def blad_odtwarzacza(self, blad, tekst):
        if blad != QMediaPlayer.NoError:
            self.napis_stanu.setText("Błąd odtwarzania: " + tekst)

    # zatrzymanie i usuniecie jawnej kopii, przygotowywany film tez przerywamy
    def zatrzymaj(self):
        self.nr += 1
        for watek in self.watki:
            watek.przerwij()
        self.odtwarzacz.stop()
        # najpierw odpinamy plik od odtwarzacza, inaczej Windows nie pozwoli go usunac
        self.odtwarzacz.setSource(QUrl())
        self.suwak.setValue(0)
        self.napis_czasu.setText("0:00 / 0:00")
        self.napis_stanu.setText("")
        self.przycisk_odtworz.setEnabled(False)
        if self.kopia is not None:
            magazyn.usun_kopie(self.kopia)
            self.kopia = None
        self.plik = None

    def odtworz_pauza(self):
        if self.odtwarzacz.playbackState() == QMediaPlayer.PlayingState:
            self.odtwarzacz.pause()
        else:
            self.ustaw_glosniki()
            self.odtwarzacz.play()

    # dzwiek na obecne domyslne wyjscie z Windows
    def ustaw_glosniki(self):
        domyslne = QMediaDevices.defaultAudioOutput()
        if domyslne != self.dzwiek.device():
            self.dzwiek.setDevice(domyslne)

    def zmiana_stanu(self, stan):
        if stan == QMediaPlayer.PlayingState:
            self.przycisk_odtworz.setText("Pauza")
        else:
            self.przycisk_odtworz.setText("Odtwórz")

    def zmiana_pozycji(self, ms):
        # nie przesuwamy suwaka, jak uzytkownik go wlasnie trzyma
        if not self.suwak.isSliderDown():
            self.suwak.setValue(ms)
        self.napis_czasu.setText(f"{na_czas(ms)} / {na_czas(self.odtwarzacz.duration())}")

    def zmiana_dlugosci(self, ms):
        self.suwak.setRange(0, ms)

    # po wyjsciu z zakladki (albo zamknieciu okna) zatrzymujemy film, usuwamy kopie
    # i czekamy na watki (zamiane juz przerwalismy, wiec koncza sie od razu po odszyfrowaniu)
    def hideEvent(self, event):
        self.zatrzymaj()
        for watek in self.watki:
            watek.wait()
        self.watki = []
        super().hideEvent(event)
