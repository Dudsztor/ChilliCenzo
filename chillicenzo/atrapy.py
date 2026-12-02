# atrapy modulow, zeby mozna bylo pracowac zanim beda gotowe prawdziwe
# kazda robi najprostsza mozliwa rzecz i nie potrzebuje zadnych modeli

import shutil
import tempfile
import uuid
from pathlib import Path

from chillicenzo.kontrakty import (
    ROLA_ADMIN, ROLA_ARCHIWUM,
    BladLogowania, Detektor, Magazyn, Przedzial, SledzonyObiekt, Slowo, Tracker,
    Transkrypcja, Uwierzytelnianie, Uzytkownik, WykrywaczDanychOsobowych,
)


# niczego nie wykrywa
class AtrapaDetektora(Detektor):
    def wykryj(self, klatka):
        return []


# kazde wykrycie dostaje nowy numer, nic nie pamieta miedzy klatkami
class AtrapaTrackera(Tracker):
    def __init__(self):
        self.nastepny_id = 0

    def aktualizuj(self, wykrycia, nr_klatki):
        wynik = []
        for wykrycie in wykrycia:
            wynik.append(SledzonyObiekt(self.nastepny_id, wykrycie.ramka, wykrycie.klasa))
            self.nastepny_id += 1
        return wynik


# zawsze zwraca to samo zdanie z numerem telefonu
class AtrapaTranskrypcji(Transkrypcja):
    def transkrybuj(self, sciezka_wav, jezyk=None):
        return [
            Slowo("mój", 0.0, 0.3),
            Slowo("numer", 0.3, 0.7),
            Slowo("to", 0.7, 0.9),
            Slowo("600123456", 0.9, 2.0),
        ]


# za dane osobowe uznaje kazde slowo z samych cyfr
class AtrapaWykrywaczaDanychOsobowych(WykrywaczDanychOsobowych):
    def znajdz(self, slowa):
        wynik = []
        for slowo in slowa:
            if slowo.tekst.isdigit():
                wynik.append(Przedzial(slowo.start, slowo.koniec))
        return wynik


# BEZ SZYFROWANIA, tylko do testow! trzyma pliki w folderze tymczasowym
class AtrapaMagazynu(Magazyn):
    def __init__(self, folder=None):
        # jak nie podamy folderu, to tworzymy tymczasowy
        if folder is None:
            folder = tempfile.mkdtemp(prefix="chillicenzo-atrapa-")
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)

    def zapisz(self, zrodlo):
        id_pliku = uuid.uuid4().hex
        shutil.copy(zrodlo, self.folder / id_pliku)
        return id_pliku

    def otworz(self, id_pliku):
        return open(self.folder / id_pliku, "rb")

    def usun(self, id_pliku):
        (self.folder / id_pliku).unlink(missing_ok=True)


# sa dwa konta, oba z dowolnym haslem i kodem 2FA "000000":
# "admin" konfiguruje wszystko, "archiwum" moze tylko ogladac oryginaly w archiwum
KONTA = {"admin": ROLA_ADMIN, "archiwum": ROLA_ARCHIWUM}


class AtrapaUwierzytelniania(Uwierzytelnianie):
    def zaloguj(self, login, haslo, kod_2fa):
        if login not in KONTA:
            raise BladLogowania("Nie ma takiego konta.")

        if kod_2fa != "000000":
            raise BladLogowania("Niepoprawny kod 2FA.")

        return Uzytkownik(id=login, login=login, rola=KONTA[login])
