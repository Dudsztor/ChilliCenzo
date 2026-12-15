# prawdziwe logowanie z 2FA (WF-01, WN-07): haslo (scrypt) + kod z aplikacji (TOTP) albo kod zapasowy
# do tego zarzadzanie kontami (zakladka "Uzytkownicy", tylko admin) i "Moje konto" (kazdy dla siebie)
#
# zasady:
# - zly login, haslo i kod daja ten sam komunikat (nie zdradzamy, ktore konto istnieje)
# - 5 nieudanych prob -> konto zablokowane na 15 min (licznik jest w pliku, przezywa restart programu)
# - kod TOTP dziala w oknie +-30 s i tylko raz; kod zapasowy tylko raz
# - w logach login i wynik, nigdy haslo ani kod

import logging
import re
import secrets
import time
import uuid

from chillicenzo.dane import uzytkownicy
from chillicenzo.dane.magazyn import FOLDER_MAGAZYNU
from chillicenzo.kontrakty import (
    ROLA_ADMIN, ROLA_ARCHIWUM, BladLogowania, BrakUprawnien, Uwierzytelnianie as Interfejs, Uzytkownik,
    WymaganaKonfiguracja,
)
from chillicenzo.uslugi import totp

MAKS_PROB = 5
CZAS_BLOKADY_S = 15 * 60
MIN_DLUGOSC_HASLA = 12
ILE_KODOW_ZAPASOWYCH = 10
# ile czasu jest na dokonczenie konfiguracji konta po zalogowaniu haslem
CZAS_BILETU_S = 10 * 60
# role, dla ktorych program ma zakladki (patrz okno_glowne.ZAKLADKI_DLA_ROLI)
ROLE = [ROLA_ADMIN, ROLA_ARCHIWUM]

ZLE_DANE = "Nieprawidłowy login, hasło lub kod."
WZOR_LOGINU = re.compile(r"[a-z0-9._-]{3,32}")
# kody zapasowe i hasla tymczasowe: bez liter i cyfr, ktore latwo pomylic (0/O, 1/I/L)
ZNAKI_KODOW = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
ZNAKI_HASEL = "abcdefghjkmnpqrstuvwxyz23456789"

log = logging.getLogger(__name__)


# blad przy zmianie konta (np. za krotkie haslo, proba usuniecia ostatniego admina)
class BladKonta(Exception):
    pass


# ---------- pomocnicze ----------

def nowy_kod_zapasowy():
    znaki = "".join(secrets.choice(ZNAKI_KODOW) for _ in range(8))
    return znaki[:4] + "-" + znaki[4:]


def nowe_haslo_tymczasowe():
    return "-".join("".join(secrets.choice(ZNAKI_HASEL) for _ in range(4)) for _ in range(4))


# kod zapasowy w postaci do porownania: wielkie litery, bez kreski i spacji
def _postac_kodu(tekst):
    return re.sub(r"[\s-]", "", tekst or "").upper()


def czy_kod_zapasowy(tekst):
    postac = _postac_kodu(tekst)
    return len(postac) == 8 and postac.isalnum() and not postac.isdigit()


def sprawdz_nowe_haslo(haslo, login=""):
    if len(haslo) < MIN_DLUGOSC_HASLA:
        raise BladKonta(f"Hasło musi mieć co najmniej {MIN_DLUGOSC_HASLA} znaków.")
    if login and login.lower() in haslo.lower():
        raise BladKonta("Hasło nie może zawierać loginu.")


def sprawdz_login(login):
    if not WZOR_LOGINU.fullmatch(login):
        raise BladKonta("Login: od 3 do 32 znaków, małe litery bez polskich znaków, cyfry, kropka, _ albo -.")


def _uzytkownik(konto):
    return Uzytkownik(id=konto["id"], login=konto["login"], rola=konto["rola"])


def _znajdz(konta, login):
    login = (login or "").strip().lower()
    return next((k for k in konta if k["login"] == login), None)


def _nowe_konto(login, rola, haslo, teraz):
    return {
        "id": uuid.uuid4().hex, "login": login, "rola": rola,
        "haslo": uzytkownicy.skrot_hasla(haslo),
        "totp_sekret": None, "totp_ostatni_krok": -1, "kody_zapasowe": [],
        "nieudane_proby": 0, "zablokowane_do": 0,
        "wymaga_zmiany_hasla": True, "aktywne": True, "utworzono": teraz, "ostatnie_logowanie": None,
    }


# nowe kody zapasowe: jawne dla uzytkownika (pokazujemy raz), skroty do zapisania
def _kody_zapasowe():
    jawne = [nowy_kod_zapasowy() for _ in range(ILE_KODOW_ZAPASOWYCH)]
    skroty = [uzytkownicy.skrot_hasla(_postac_kodu(k), uzytkownicy.PARAMETRY_KODOW) for k in jawne]
    return jawne, skroty


# ilu jest aktywnych adminow (ostatniego nie mozna usunac ani wylaczyc)
def _aktywni_admini(konta):
    return [k for k in konta if k["rola"] == ROLA_ADMIN and k.get("aktywne", True)]


def opis_blokady(sekundy):
    minuty = max(1, round(sekundy / 60))
    return f"Konto jest czasowo zablokowane po zbyt wielu nieudanych próbach. Spróbuj za {minuty} min."


class Uwierzytelnianie(Interfejs):
    # zegar podmieniamy w testach (blokada, kody TOTP)
    def __init__(self, folder=FOLDER_MAGAZYNU, zegar=time.time):
        self.folder = folder
        self.zegar = zegar
        self.bilety = {}  # bilet -> (login, wygasa, zmiana_hasla, ustaw_2fa)
        self._atrapa_skrotu = None

    # ---------- logowanie ----------

    def czy_sa_konta(self):
        return uzytkownicy.czy_sa_konta(self.folder)

    # zwraca Uzytkownik, rzuca BladLogowania albo WymaganaKonfiguracja
    def zaloguj(self, login, haslo, kod_2fa):
        teraz = self.zegar()
        with uzytkownicy.blokada:
            konta = uzytkownicy.wczytaj(self.folder)
            konto = _znajdz(konta, login)
            if konto is None:
                # liczymy skrot i tak, zeby po czasie odpowiedzi nie dalo sie poznac, ze konta nie ma
                if self._atrapa_skrotu is None:
                    self._atrapa_skrotu = uzytkownicy.skrot_hasla("atrapa")
                uzytkownicy.sprawdz_haslo(haslo, self._atrapa_skrotu)
                log.warning("Logowanie: nieudane (nieznany login)")
                raise BladLogowania(ZLE_DANE)

            if konto.get("zablokowane_do", 0) > teraz:
                log.warning("Logowanie: konto %s zablokowane", konto["login"])
                raise BladLogowania(opis_blokady(konto["zablokowane_do"] - teraz))

            dobre = uzytkownicy.sprawdz_haslo(haslo, konto["haslo"])
            if dobre and konto.get("totp_sekret"):
                dobre = self._sprawdz_drugi_skladnik(konto, kod_2fa, teraz)
            if not dobre:
                self._nieudana_proba(konto, teraz)
                uzytkownicy.zapisz(konta, self.folder)
                if konto["zablokowane_do"] > teraz:
                    raise BladLogowania(opis_blokady(CZAS_BLOKADY_S))
                raise BladLogowania(ZLE_DANE)

            if not konto.get("aktywne", True):
                uzytkownicy.zapisz(konta, self.folder)  # zuzyty kod zostaje zuzyty
                log.warning("Logowanie: konto %s wylaczone", konto["login"])
                raise BladLogowania("Konto jest wyłączone. Skontaktuj się z administratorem.")

            konto["nieudane_proby"] = 0
            zmiana_hasla = bool(konto.get("wymaga_zmiany_hasla"))
            ustaw_2fa = not konto.get("totp_sekret")
            if not zmiana_hasla and not ustaw_2fa:
                konto["ostatnie_logowanie"] = teraz
            uzytkownicy.zapisz(konta, self.folder)

        if zmiana_hasla or ustaw_2fa:
            bilet = secrets.token_hex(16)
            self.bilety[bilet] = (konto["login"], teraz + CZAS_BILETU_S, zmiana_hasla, ustaw_2fa)
            log.info("Logowanie: konto %s musi dokonczyc konfiguracje", konto["login"])
            raise WymaganaKonfiguracja(bilet, konto["login"], zmiana_hasla, ustaw_2fa)
        log.info("Logowanie: zalogowano %s", konto["login"])
        return _uzytkownik(konto)

    # kod z aplikacji albo kod zapasowy (zuzyty kod od razu znika z konta)
    def _sprawdz_drugi_skladnik(self, konto, kod, teraz):
        krok = totp.sprawdz(konto["totp_sekret"], kod, teraz, konto.get("totp_ostatni_krok", -1))
        if krok is not None:
            konto["totp_ostatni_krok"] = krok
            return True
        if czy_kod_zapasowy(kod):
            postac = _postac_kodu(kod)
            for zapis in konto.get("kody_zapasowe", []):
                if uzytkownicy.sprawdz_haslo(postac, zapis):
                    konto["kody_zapasowe"].remove(zapis)
                    log.info("Logowanie: %s uzyl kodu zapasowego (zostalo %d)", konto["login"],
                             len(konto["kody_zapasowe"]))
                    return True
        return False

    def _nieudana_proba(self, konto, teraz):
        konto["nieudane_proby"] = konto.get("nieudane_proby", 0) + 1
        log.warning("Logowanie: nieudane dla %s (%d z %d)", konto["login"], konto["nieudane_proby"], MAKS_PROB)
        if konto["nieudane_proby"] >= MAKS_PROB:
            konto["zablokowane_do"] = teraz + CZAS_BLOKADY_S
            konto["nieudane_proby"] = 0
            log.warning("Logowanie: konto %s zablokowane na %d min", konto["login"], CZAS_BLOKADY_S // 60)

    # parowanie aplikacji: kod z aplikacji dla nowego sekretu potwierdza, ze aplikacja liczy dobrze
    def _sparuj(self, konto, sekret, kod, teraz):
        try:
            krok = totp.sprawdz(sekret, kod, teraz)
        except ValueError:
            krok = None
        if krok is None:
            raise BladKonta("Kod z aplikacji się nie zgadza. Sprawdź, czy dodałeś właściwy sekret "
                            "i czy zegar w telefonie jest ustawiony automatycznie.")
        konto["totp_sekret"] = sekret
        konto["totp_ostatni_krok"] = krok
        jawne, skroty = _kody_zapasowe()
        konto["kody_zapasowe"] = skroty
        return jawne

    # dokonczenie konfiguracji po WymaganaKonfiguracja: nowe haslo i/albo sparowanie aplikacji 2FA
    # zwraca (Uzytkownik, kody zapasowe albo None)
    def dokoncz_konfiguracje(self, bilet, nowe_haslo=None, sekret=None, kod=None):
        teraz = self.zegar()
        dane = self.bilety.get(bilet)
        if dane is None or dane[1] < teraz:
            self.bilety.pop(bilet, None)
            raise BladKonta("Minął czas na dokończenie konfiguracji. Zaloguj się jeszcze raz.")
        login, _, zmiana_hasla, ustaw_2fa = dane
        kody = None
        with uzytkownicy.blokada:
            konta = uzytkownicy.wczytaj(self.folder)
            konto = _znajdz(konta, login)
            if konto is None or not konto.get("aktywne", True):
                raise BladKonta("Tego konta już nie ma albo zostało wyłączone.")
            if zmiana_hasla:
                sprawdz_nowe_haslo(nowe_haslo or "", login)
                if uzytkownicy.sprawdz_haslo(nowe_haslo, konto["haslo"]):
                    raise BladKonta("Nowe hasło musi być inne niż hasło tymczasowe.")
            if ustaw_2fa:
                kody = self._sparuj(konto, sekret or "", kod, teraz)
            if zmiana_hasla:
                konto["haslo"] = uzytkownicy.skrot_hasla(nowe_haslo)
                konto["wymaga_zmiany_hasla"] = False
            konto["ostatnie_logowanie"] = teraz
            uzytkownicy.zapisz(konta, self.folder)
        del self.bilety[bilet]
        log.info("Konto %s: konfiguracja dokonczona", login)
        return _uzytkownik(konto), kody

    # pierwsze uruchomienie (nie ma zadnego konta): administrator z haslem i od razu sparowanym 2FA
    # zwraca (Uzytkownik, kody zapasowe)
    def utworz_pierwszego_admina(self, login, haslo, sekret, kod):
        teraz = self.zegar()
        login = (login or "").strip().lower()
        sprawdz_login(login)
        sprawdz_nowe_haslo(haslo, login)
        with uzytkownicy.blokada:
            if uzytkownicy.czy_sa_konta(self.folder):
                raise BladKonta("Konto administratora już istnieje. Zaloguj się.")
            konto = _nowe_konto(login, ROLA_ADMIN, haslo, teraz)
            kody = self._sparuj(konto, sekret, kod, teraz)
            konto["wymaga_zmiany_hasla"] = False
            konto["ostatnie_logowanie"] = teraz
            uzytkownicy.zapisz([konto], self.folder)
        log.info("Utworzono pierwsze konto administratora %s", login)
        return _uzytkownik(konto), kody

    # ---------- moje konto ----------

    # konto zalogowanego uzytkownika do zmiany; sprawdzenie aktualnego kodu z aplikacji (albo zapasowego)
    def _moje_konto(self, konta, uzytkownik, kod, teraz):
        konto = _znajdz(konta, uzytkownik.login)
        if konto is None:
            raise BladKonta("Tego konta już nie ma.")
        if kod is not None and not self._sprawdz_drugi_skladnik(konto, kod, teraz):
            raise BladKonta("Nieprawidłowy kod z aplikacji.")
        return konto

    def zmien_haslo(self, uzytkownik, stare, nowe):
        teraz = self.zegar()
        with uzytkownicy.blokada:
            konta = uzytkownicy.wczytaj(self.folder)
            konto = self._moje_konto(konta, uzytkownik, None, teraz)
            if not uzytkownicy.sprawdz_haslo(stare, konto["haslo"]):
                raise BladKonta("Obecne hasło jest nieprawidłowe.")
            sprawdz_nowe_haslo(nowe, konto["login"])
            if stare == nowe:
                raise BladKonta("Nowe hasło musi być inne niż obecne.")
            konto["haslo"] = uzytkownicy.skrot_hasla(nowe)
            uzytkownicy.zapisz(konta, self.folder)
        log.info("Konto %s: zmiana hasla", uzytkownik.login)

    # nowe kody zapasowe (stare przestaja dzialac); wymaga aktualnego kodu z aplikacji
    def nowe_kody_zapasowe(self, uzytkownik, kod):
        teraz = self.zegar()
        with uzytkownicy.blokada:
            konta = uzytkownicy.wczytaj(self.folder)
            konto = self._moje_konto(konta, uzytkownik, kod, teraz)
            jawne, skroty = _kody_zapasowe()
            konto["kody_zapasowe"] = skroty
            uzytkownicy.zapisz(konta, self.folder)
        log.info("Konto %s: nowe kody zapasowe", uzytkownik.login)
        return jawne

    # ponowne sparowanie (np. nowy telefon): aktualny kod ze starej aplikacji albo zapasowy + kod z nowej
    def sparuj_ponownie(self, uzytkownik, obecny_kod, sekret, nowy_kod):
        teraz = self.zegar()
        with uzytkownicy.blokada:
            konta = uzytkownicy.wczytaj(self.folder)
            konto = self._moje_konto(konta, uzytkownik, obecny_kod, teraz)
            # nowy sekret ma swoje kroki, licznik starego nie ma znaczenia
            konto["totp_ostatni_krok"] = -1
            kody = self._sparuj(konto, sekret, nowy_kod, teraz)
            uzytkownicy.zapisz(konta, self.folder)
        log.info("Konto %s: ponowne sparowanie 2FA", uzytkownik.login)
        return kody

    # ---------- zarzadzanie kontami (tylko admin) ----------

    def lista_kont(self):
        konta = uzytkownicy.wczytaj(self.folder)
        teraz = self.zegar()
        return [{
            "login": k["login"], "rola": k["rola"], "aktywne": k.get("aktywne", True),
            "2fa": bool(k.get("totp_sekret")), "zablokowane": k.get("zablokowane_do", 0) > teraz,
            "kody_zapasowe": len(k.get("kody_zapasowe", [])),
            "wymaga_zmiany_hasla": bool(k.get("wymaga_zmiany_hasla")),
            "ostatnie_logowanie": k.get("ostatnie_logowanie"),
        } for k in konta]

    # zmiana cudzego konta: wykonujacy musi byc aktywnym adminem, a swoje konto zmienia w "Moje konto"
    def _zmien_konto(self, wykonujacy, login, zmiana):
        with uzytkownicy.blokada:
            konta = uzytkownicy.wczytaj(self.folder)
            admin = _znajdz(konta, wykonujacy.login)
            if admin is None or admin["rola"] != ROLA_ADMIN or not admin.get("aktywne", True):
                raise BrakUprawnien("Kontami zarządza tylko administrator.")
            konto = _znajdz(konta, login)
            if konto is None:
                raise BladKonta("Nie ma takiego konta.")
            if konto is admin:
                raise BladKonta("Swoje konto zmieniasz w oknie „Moje konto” (Ctrl+Shift+K).")
            wynik = zmiana(konta, konto)
            uzytkownicy.zapisz(konta, self.folder)
        return wynik

    # nowe konto z haslem tymczasowym; przy pierwszym logowaniu zmiana hasla i sparowanie 2FA
    # zwraca haslo tymczasowe (do przekazania tej osobie)
    def dodaj_konto(self, wykonujacy, login, rola):
        login = (login or "").strip().lower()
        sprawdz_login(login)
        if rola not in ROLE:
            raise BladKonta("Nieznana rola.")
        haslo = nowe_haslo_tymczasowe()
        with uzytkownicy.blokada:
            konta = uzytkownicy.wczytaj(self.folder)
            admin = _znajdz(konta, wykonujacy.login)
            if admin is None or admin["rola"] != ROLA_ADMIN or not admin.get("aktywne", True):
                raise BrakUprawnien("Kontami zarządza tylko administrator.")
            if _znajdz(konta, login) is not None:
                raise BladKonta("Konto o takim loginie już istnieje.")
            konta.append(_nowe_konto(login, rola, haslo, self.zegar()))
            uzytkownicy.zapisz(konta, self.folder)
        log.info("Konta: %s dodal konto %s (%s)", wykonujacy.login, login, rola)
        return haslo

    def resetuj_2fa(self, wykonujacy, login):
        def zmiana(konta, konto):
            konto["totp_sekret"] = None
            konto["totp_ostatni_krok"] = -1
            konto["kody_zapasowe"] = []
        self._zmien_konto(wykonujacy, login, zmiana)
        log.info("Konta: %s zresetowal 2FA konta %s", wykonujacy.login, login)

    # zwraca nowe haslo tymczasowe
    def resetuj_haslo(self, wykonujacy, login):
        haslo = nowe_haslo_tymczasowe()

        def zmiana(konta, konto):
            konto["haslo"] = uzytkownicy.skrot_hasla(haslo)
            konto["wymaga_zmiany_hasla"] = True
        self._zmien_konto(wykonujacy, login, zmiana)
        log.info("Konta: %s zresetowal haslo konta %s", wykonujacy.login, login)
        return haslo

    def odblokuj(self, wykonujacy, login):
        def zmiana(konta, konto):
            konto["zablokowane_do"] = 0
            konto["nieudane_proby"] = 0
        self._zmien_konto(wykonujacy, login, zmiana)
        log.info("Konta: %s odblokowal konto %s", wykonujacy.login, login)

    def ustaw_aktywne(self, wykonujacy, login, aktywne):
        def zmiana(konta, konto):
            if not aktywne and konto["rola"] == ROLA_ADMIN and len(_aktywni_admini(konta)) <= 1:
                raise BladKonta("Nie można wyłączyć ostatniego aktywnego administratora.")
            konto["aktywne"] = bool(aktywne)
        self._zmien_konto(wykonujacy, login, zmiana)
        log.info("Konta: %s %s konto %s", wykonujacy.login, "wlaczyl" if aktywne else "wylaczyl", login)

    def usun_konto(self, wykonujacy, login):
        def zmiana(konta, konto):
            if konto["rola"] == ROLA_ADMIN and konto.get("aktywne", True) and len(_aktywni_admini(konta)) <= 1:
                raise BladKonta("Nie można usunąć ostatniego aktywnego administratora.")
            konta.remove(konto)
        self._zmien_konto(wykonujacy, login, zmiana)
        log.info("Konta: %s usunal konto %s", wykonujacy.login, login)
