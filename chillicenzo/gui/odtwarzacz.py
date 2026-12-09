# odtwarzacz filmow z magazynu (wspolny dla zakladek "Do akceptacji", "Zaakceptowane" i "Archiwum")
# pliki w magazynie sa zaszyfrowane, wiec na czas ogladania odszyfrowujemy kopie do folderu tymczasowego
# i usuwamy ja zaraz po zatrzymaniu (zmiana filmu, wyjscie z zakladki)
#
# odtwarzacz Qt nie umie H.265 (Qt ma FFmpeg bez tego kodeka), a wiekszosc oryginalow jest w H.265,
# wiec takie filmy przed ogladaniem zamieniamy na H.264 systemowym ffmpeg (tylko kopia do podgladu)
# wszystko to robi osobny watek, zeby okno nie zamarzalo
#
# klawiatura (fokus w odtwarzaczu): K albo Spacja na suwaku = odtworz/pauza, strzalki = 5 s,
# PageUp/PageDown = 30 s, Home/End = poczatek/koniec, M = wycisz, Alt+O = odtworz/pauza, Alt+W = wycisz

import subprocess
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaDevices, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget

from chillicenzo.dane import magazyn
from chillicenzo.gui.dostepnosc import oglos
from chillicenzo.potoki.ffmpeg import BladFilmu, odczytaj_film, polecenie_podgladu

# kodeki, ktore odtwarzacz Qt umie pokazac bez zamiany
KODEKI_QT = ["h264"]

# przewijanie z klawiatury
KROK_MS = 5000  # strzalki
DUZY_KROK_MS = 30000  # PageUp / PageDown
KROK_GLOSNOSCI = 5  # procent
POMOC_SUWAKA = "Strzałki: 5 s, PageUp/PageDown: 30 s, Home/End: początek/koniec, Spacja: odtwórz albo pauza."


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
        self.ekran.setFocusPolicy(Qt.NoFocus)  # sam obraz nie ma czego obslugiwac z klawiatury
        self.dzwiek = QAudioOutput()
        # Qt wybiera glosniki raz, przy starcie, i nie przechodzi sam na nowe domyslne
        # (np. po podlaczeniu albo odlaczeniu sluchawek film gral bez dzwieku), wiec pilnujemy tego sami
        self.urzadzenia = QMediaDevices()
        self.urzadzenia.audioOutputsChanged.connect(self.ustaw_glosniki)
        self.odtwarzacz = QMediaPlayer()
        self.odtwarzacz.setVideoOutput(self.ekran)
        self.odtwarzacz.setAudioOutput(self.dzwiek)

        self.przycisk_odtworz = QPushButton("&Odtwórz")
        self.przycisk_odtworz.clicked.connect(self.odtworz_pauza)
        self.przycisk_odtworz.setEnabled(False)
        self.przycisk_odtworz.setAccessibleDescription("Skrót: K albo Spacja na suwaku")
        self.suwak = QSlider(Qt.Horizontal)
        self.suwak.setAccessibleName("Pozycja w filmie")
        self.suwak.setAccessibleDescription(POMOC_SUWAKA)
        self.suwak.setFocusPolicy(Qt.StrongFocus)
        self.suwak.setSingleStep(KROK_MS)
        self.suwak.setPageStep(DUZY_KROK_MS)
        self.suwak.setEnabled(False)
        # mysz: przeciaganie (sliderMoved); klawiatura i klikniecie w pasek: actionTriggered
        self.suwak.sliderMoved.connect(self.odtwarzacz.setPosition)
        self.suwak.actionTriggered.connect(self.akcja_suwaka)
        self.suwak.installEventFilter(self)
        self.napis_czasu = QLabel("0:00 / 0:00")
        self.napis_czasu.setAccessibleName("Czas filmu")

        # glosnosc (oprocz systemowej): suwak 0-100 i wyciszenie
        self.glosnosc = QSlider(Qt.Horizontal)
        self.glosnosc.setRange(0, 100)
        self.glosnosc.setValue(100)
        self.glosnosc.setSingleStep(KROK_GLOSNOSCI)
        self.glosnosc.setPageStep(20)
        self.glosnosc.setMaximumWidth(110)
        self.glosnosc.setFocusPolicy(Qt.StrongFocus)
        self.glosnosc.setAccessibleName("Głośność")
        self.glosnosc.valueChanged.connect(self.zmiana_glosnosci)
        self.przycisk_wycisz = QPushButton("&Wycisz")
        self.przycisk_wycisz.setCheckable(True)  # czytnik ekranu czyta "wcisniety" = wyciszone
        self.przycisk_wycisz.setAccessibleDescription("Skrót: M")
        self.przycisk_wycisz.toggled.connect(self.dzwiek.setMuted)
        self.dzwiek.setVolume(1.0)
        self.ostatnia_sekunda = None
        self.graj_po_wczytaniu = False  # Enter na liscie: film jeszcze sie odszyfrowuje, a ma ruszyc sam

        # skroty, gdy fokus jest gdzies w odtwarzaczu
        for klawisz, akcja in [("K", self.odtworz_pauza), ("M", self.przycisk_wycisz.toggle)]:
            skrot = QShortcut(QKeySequence(klawisz), self, akcja)
            skrot.setContext(Qt.WidgetWithChildrenShortcut)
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
        sterowanie.addWidget(self.przycisk_wycisz)
        sterowanie.addWidget(self.glosnosc)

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
        self.suwak.setEnabled(True)
        if self.graj_po_wczytaniu:
            self.graj_po_wczytaniu = False
            self.odtworz_pauza()
            self.suwak.setFocus()
        else:
            oglos(self.napis_stanu, "Film gotowy do odtworzenia.")

    # Enter na liscie filmow: odtworz od razu albo zaraz po przygotowaniu, fokus na suwak (przewijanie strzalkami)
    def odtworz_z_listy(self):
        if self.przycisk_odtworz.isEnabled():
            if self.odtwarzacz.playbackState() != QMediaPlayer.PlayingState:
                self.odtworz_pauza()
            self.suwak.setFocus()
        elif self.plik is not None:
            self.graj_po_wczytaniu = True
            oglos(self.napis_stanu, "Przygotowanie filmu, ruszy za chwilę.")

    def blad_przygotowania(self, nr, tekst):
        if nr == self.nr:
            self.napis_stanu.setText("Błąd: nie można otworzyć filmu. " + tekst)
            oglos(self.napis_stanu, self.napis_stanu.text(), pilne=True)

    def blad_odtwarzacza(self, blad, tekst):
        if blad != QMediaPlayer.NoError:
            self.napis_stanu.setText("Błąd odtwarzania: " + tekst)
            oglos(self.napis_stanu, self.napis_stanu.text(), pilne=True)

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
        self.suwak.setEnabled(False)
        self.ostatnia_sekunda = None
        self.graj_po_wczytaniu = False
        if self.kopia is not None:
            magazyn.usun_kopie(self.kopia)
            self.kopia = None
        self.plik = None

    def odtworz_pauza(self):
        if not self.przycisk_odtworz.isEnabled():
            return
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
        # ta sama litera (Alt+O) w obu stanach
        if stan == QMediaPlayer.PlayingState:
            self.przycisk_odtworz.setText("Pauza (Alt+&O)")
        else:
            self.przycisk_odtworz.setText("&Odtwórz")

    # strzalki, PageUp/PageDown, Home/End albo klikniecie w pasek suwaka: przewijamy film
    # (przeciaganie mysza obsluguje sliderMoved)
    def akcja_suwaka(self, akcja):
        if akcja != QSlider.SliderMove:
            self.odtwarzacz.setPosition(self.suwak.sliderPosition())

    # Spacja na suwaku = odtworz/pauza (na przyciskach Spacja zostaje "kliknieciem" przycisku)
    def eventFilter(self, obiekt, zdarzenie):
        if obiekt is self.suwak and zdarzenie.type() == QEvent.KeyPress and zdarzenie.key() == Qt.Key_Space:
            self.odtworz_pauza()
            return True
        return super().eventFilter(obiekt, zdarzenie)

    def zmiana_glosnosci(self, procent):
        self.dzwiek.setVolume(procent / 100)
        self.glosnosc.setAccessibleDescription(f"{procent}%")

    def zmiana_pozycji(self, ms):
        # nie przesuwamy suwaka, jak uzytkownik go wlasnie trzyma
        if not self.suwak.isSliderDown():
            self.suwak.blockSignals(True)  # zmiana z odtwarzacza to nie akcja uzytkownika
            self.suwak.setValue(ms)
            self.suwak.blockSignals(False)
        czas = f"{na_czas(ms)} / {na_czas(self.odtwarzacz.duration())}"
        self.napis_czasu.setText(czas)
        # opis dla czytnika ekranu ("1:05 z 4:30") zmieniamy raz na sekunde, a nie przy kazdej klatce
        if ms // 1000 != self.ostatnia_sekunda:
            self.ostatnia_sekunda = ms // 1000
            self.suwak.setAccessibleDescription(czas.replace(" / ", " z ") + ". " + POMOC_SUWAKA)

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
