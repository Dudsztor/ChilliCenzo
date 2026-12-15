# wspolne definicje dla calego programu: role, statusy, limity, ustawienia zadania i wlasne bledy
# sa w jednym pliku, zeby okna (gui), uslugi i potok mowily tym samym jezykiem: status zapisany przez
# usluge to dokladnie ten sam napis, ktorego szuka okno, a limit sprawdzany przy wgrywaniu jest tym samym,
# ktory pilnuje potok
# ten plik nie importuje niczego z programu, wiec kazdy modul moze go bezpiecznie importowac

from dataclasses import dataclass, field

# role uzytkownikow (napisy trafiaja do pliku z kontami, wiec nie wolno ich zmieniac)
ROLA_ADMIN = "ADMIN"        # pelna obsluga: zadania, akceptacja, reporterzy, konta, ustawienia
ROLA_ARCHIWUM = "ARCHIWUM"  # tylko ogladanie oryginalow w archiwum

# typ wpisu na liscie magazynu; zwykly film nie ma pola "typ", strumien na zywo ma ten
TYP_STRUMIEN = "STREAM"

# statusy zadan (film idzie po kolei: oczekuje -> przetwarzanie -> do akceptacji -> zaakceptowany/odrzucony)
STATUS_OCZEKUJE = "OCZEKUJE"
STATUS_PRZETWARZANIE = "PRZETWARZANIE"
STATUS_DO_AKCEPTACJI = "DO_AKCEPTACJI"
STATUS_ZAAKCEPTOWANY = "ZAAKCEPTOWANY"
STATUS_ODRZUCONY = "ODRZUCONY"
# strumienie na zywo (bez akceptacji redaktora): trwa / skonczony (tez po bledzie, z opisem)
STATUS_NA_ZYWO = "NA_ZYWO"
STATUS_ZAKONCZONY = "ZAKONCZONY"

# ile najwyzej zdjec (albo wektorow cech) moze miec reporter
MAKS_ZDJEC_REPORTERA = 15

# najdluzszy film, jaki mozna wgrac (sekundy); strumieni na zywo to nie dotyczy
MAKS_DLUGOSC_FILMU_S = 30 * 60
# kontenery zaokraglaja dlugosc, wiec film nagrany "na rowne 30:00" bywa o ulamek sekundy dluzszy
TOLERANCJA_DLUGOSCI_S = 0.5
# opis limitu dla uzytkownika (przy wgrywaniu i w komunikacie bledu)
OPIS_LIMITU_DLUGOSCI = f"maks. {MAKS_DLUGOSC_FILMU_S // 60} minut"


# to, co uzytkownik wybiera na ekranie "Nowe zadanie"
@dataclass
class UstawieniaZadania:
    rozmazuj_twarze: bool = True
    rozmazuj_tekst: bool = True
    moduluj_glos: bool = True
    przesuniecie_poltonow: float = 4.0
    format_wyjscia: str = "mp4"  # "mp4" albo "mov"
    rozdzielczosc_wyjscia: tuple = None  # np. (1920, 1080), None = taka jak na wejsciu
    zdjecia_reportera: list = field(default_factory=list)  # od 0 do MAKS_ZDJEC_REPORTERA sciezek do zdjec

    # sprawdzenie ustawien przed startem zadania, zwraca liste bledow (pusta lista = wszystko ok)
    # lista zamiast wyjatku, zeby okno moglo pokazac uzytkownikowi wszystkie bledy naraz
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


# filmy, ktore mozna nadac na zywo: jeszcze bez ocenzurowanej wersji (jak w "Nowym zadaniu")
STATUSY_FILMU_DO_STRUMIENIA = [STATUS_OCZEKUJE, STATUS_ODRZUCONY]


# skad bierzemy strumien na zywo: adres RTSP albo film z magazynu (nadawany w tempie odtwarzania)
@dataclass
class UstawieniaStrumienia:
    zrodlo_rtsp: str = None  # rtsp://... albo rtsps://...
    film: dict = None  # wpis filmu z listy magazynu

    def bledy(self):
        bledy = []
        if (self.zrodlo_rtsp is None) == (self.film is None):
            bledy.append("Wybierz jedno źródło: adres RTSP albo film z magazynu.")
        elif self.zrodlo_rtsp is not None:
            adres = self.zrodlo_rtsp.strip()
            if not adres.lower().startswith(("rtsp://", "rtsps://")) or len(adres) <= len("rtsp://"):
                bledy.append("Adres źródła musi zaczynać się od rtsp:// albo rtsps://.")
            elif any(znak.isspace() for znak in adres):
                bledy.append("Adres źródła nie może zawierać spacji.")
        elif self.film.get("oryginal_usuniety"):
            bledy.append("Oryginał tego filmu został już usunięty (retencja).")
        elif self.film.get("status", STATUS_OCZEKUJE) not in STATUSY_FILMU_DO_STRUMIENIA:
            bledy.append("Jako strumień można nadać tylko film, który nie ma jeszcze ocenzurowanej wersji "
                         "(czeka na przetworzenie albo został odrzucony).")
        return bledy


# zalogowany uzytkownik
@dataclass
class Uzytkownik:
    id: str
    login: str
    rola: str  # ROLA_ADMIN albo ROLA_ARCHIWUM


# zly login, haslo, kod 2FA albo wylaczone konto
class BladLogowania(Exception):
    pass


# uzytkownik nie ma prawa czegos zrobic (np. obejrzec oryginalu)
class BrakUprawnien(Exception):
    pass


# login i haslo (i kod, jesli 2FA jest juz ustawione) sa dobre, ale zanim konto wejdzie do programu,
# trzeba zmienic haslo tymczasowe albo sparowac aplikacje 2FA (nowe konto, reset przez admina)
# to wyjatek, a nie zwykly wynik, bo logowanie sie NIE udalo: okno logowania lapie go i otwiera kreator
# bilet = jednorazowy numer do dokonczenia konfiguracji (uslugi/logowanie.py, dokoncz_konfiguracje)
class WymaganaKonfiguracja(Exception):
    def __init__(self, bilet, login, zmiana_hasla, ustaw_2fa):
        super().__init__("Dokończ konfigurację konta.")
        self.bilet = bilet
        self.login = login
        self.zmiana_hasla = zmiana_hasla
        self.ustaw_2fa = ustaw_2fa
