# wspolne rzeczy dla calego zespolu: role, statusy, klasy z danymi i interfejsy modulow
# kazdy modul ma przyjmowac i zwracac tylko to co jest tutaj,
# dzieki temu kazdy moze pisac swoja czesc na atrapach (atrapy.py)
#
# DO OBGADANIA NA SPOTKANIU, potem zmiany tylko przez PR

from dataclasses import dataclass, field

# role uzytkownikow (tak jak w bazie z DIW)
ROLA_OPERATOR = "OPERATOR"
ROLA_ZATWIERDZAJACY = "ZATWIERDZAJĄCY"
ROLA_ADMIN = "ADMIN"
ROLA_ARCHIWUM = "ARCHIWUM"  # tylko ogladanie oryginalow w archiwum

# typy zadan
TYP_PLIK = "FILE"
TYP_STRUMIEN = "STREAM"

# statusy zadan
STATUS_OCZEKUJE = "OCZEKUJE"
STATUS_PRZETWARZANIE = "PRZETWARZANIE"
STATUS_DO_AKCEPTACJI = "DO_AKCEPTACJI"
STATUS_ZAAKCEPTOWANY = "ZAAKCEPTOWANY"
STATUS_ODRZUCONY = "ODRZUCONY"

# ile najwyzej zdjec (albo wektorow cech) moze miec reporter
MAKS_ZDJEC_REPORTERA = 15

# co wykrywamy na obrazie
KLASA_TWARZ = "twarz"
KLASA_TABLICA = "tablica"
KLASA_TEKST = "tekst"


# prostokat na klatce w pikselach, x i y to lewy gorny rog
@dataclass
class Ramka:
    x: int
    y: int
    szer: int
    wys: int


# jedno wykrycie z detektora
@dataclass
class Wykrycie:
    ramka: Ramka
    klasa: str  # KLASA_TWARZ, KLASA_TABLICA albo KLASA_TEKST
    pewnosc: float  # od 0 do 1
    cechy: object = None  # np. wektor cech twarzy, zeby porownac z reporterem


# obiekt sledzony miedzy klatkami
@dataclass
class SledzonyObiekt:
    id_toru: int
    ramka: Ramka
    klasa: str
    klatki_bez_detekcji: int = 0  # ile klatek z rzedu detektor go nie widzial
    reporter: bool = False  # True = nie zamazujemy


# fragment nagrania, start i koniec w sekundach
@dataclass
class Przedzial:
    start: float
    koniec: float


# jedno slowo z transkrypcji
@dataclass
class Slowo:
    tekst: str
    start: float
    koniec: float
    mowca: str = None  # kto to powiedzial, jesli wiadomo


# to co operator wybiera na ekranie "Nowe zadanie"
@dataclass
class UstawieniaZadania:
    rozmazuj_twarze: bool = True
    rozmazuj_tekst: bool = True
    moduluj_glos: bool = True
    przesuniecie_poltonow: float = 4.0
    format_wyjscia: str = "mp4"  # "mp4" albo "mov"
    rozdzielczosc_wyjscia: tuple = None  # np. (1920, 1080), None = taka jak na wejsciu
    zdjecia_reportera: list = field(default_factory=list)  # od 0 do MAKS_ZDJEC_REPORTERA sciezek do zdjec

    # sprawdzenie warunkow z DIW, zwraca liste bledow (pusta lista = wszystko ok)
    def bledy(self):
        bledy = []

        # co najmniej jedna opcja musi byc wlaczona
        if not self.rozmazuj_twarze and not self.rozmazuj_tekst and not self.moduluj_glos:
            bledy.append("Wybierz co najmniej jedną opcję: twarze, tekst lub głos.")

        # reporter moze miec najwyzej MAKS_ZDJEC_REPORTERA zdjec
        if len(self.zdjecia_reportera) > MAKS_ZDJEC_REPORTERA:
            bledy.append(f"Można dodać najwyżej {MAKS_ZDJEC_REPORTERA} zdjęć reportera.")

        # tylko mp4 i mov
        if self.format_wyjscia not in ["mp4", "mov"]:
            bledy.append("Format wyniku musi być MP4 albo MOV.")

        # rozdzielczosc od 720p do 4K
        if self.rozdzielczosc_wyjscia is not None:
            szer, wys = self.rozdzielczosc_wyjscia
            if szer < 1280 or szer > 3840 or wys < 720 or wys > 2160:
                bledy.append("Rozdzielczość wyniku musi mieścić się od 1280x720 do 3840x2160.")

        return bledy


# zalogowany uzytkownik
@dataclass
class Uzytkownik:
    id: str
    login: str
    rola: str  # ROLA_OPERATOR, ROLA_ZATWIERDZAJACY, ROLA_ADMIN albo ROLA_ARCHIWUM


# zly login, haslo, kod 2FA albo zablokowane konto
class BladLogowania(Exception):
    pass


# uzytkownik nie ma prawa czegos zrobic (np. obejrzec oryginalu)
class BrakUprawnien(Exception):
    pass


# ---------- interfejsy ----------
# prawdziwe moduly i atrapy dziedzicza po tych klasach i nadpisuja metody


# szuka twarzy albo tablic i tekstu na klatce
class Detektor:
    # klatka to tablica numpy (wysokosc, szerokosc, 3) w kolorach BGR jak w OpenCV
    # zwraca liste obiektow Wykrycie
    def wykryj(self, klatka):
        raise NotImplementedError


# sledzi obiekty miedzy klatkami, zeby maska nie mrugala (WF-10)
class Tracker:
    # dostaje wykrycia z jednej klatki, zwraca liste obiektow SledzonyObiekt
    def aktualizuj(self, wykrycia, nr_klatki):
        raise NotImplementedError


# zamienia mowe na tekst, po polsku i angielsku (WF-12)
class Transkrypcja:
    # jezyk "pl", "en" albo None (wtedy sam rozpoznaje), zwraca liste obiektow Slowo
    def transkrybuj(self, sciezka_wav, jezyk=None):
        raise NotImplementedError


# szuka danych osobowych w transkrypcji (WF-12)
class WykrywaczDanychOsobowych:
    # dostaje liste obiektow Slowo, zwraca liste obiektow Przedzial do wyciszenia
    def znajdz(self, slowa):
        raise NotImplementedError


# zaszyfrowany magazyn plikow (WF-15, WN-06), nic nie moze trafic na dysk jawnie
class Magazyn:
    # zapisuje plik i zwraca jego id w magazynie
    def zapisz(self, zrodlo):
        raise NotImplementedError

    # zwraca otwarty plik, z ktorego czytamy juz odszyfrowane bajty
    def otworz(self, id_pliku):
        raise NotImplementedError

    def usun(self, id_pliku):
        raise NotImplementedError


# logowanie z 2FA (WF-01, WN-07)
class Uwierzytelnianie:
    # zwraca obiekt Uzytkownik albo rzuca BladLogowania
    def zaloguj(self, login, haslo, kod_2fa):
        raise NotImplementedError
