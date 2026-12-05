# konta uzytkownikow: zaszyfrowana lista w magazyn/uzytkownicy.json (jak inne listy, AES-256-GCM)
# hasla i kody zapasowe trzymamy tylko jako skroty scrypt z losowa sola, nigdy jawnie
#
# wpis konta:
#   id, login (male litery), rola (ADMIN albo ARCHIWUM)
#   haslo: {"sol", "skrot", "parametry"}
#   totp_sekret (base32) albo None = 2FA jeszcze nie sparowane
#   totp_ostatni_krok: krok ostatnio uzytego kodu (ten sam kod nie przejdzie drugi raz)
#   kody_zapasowe: lista skrotow (jak haslo) jednorazowych kodow XXXX-XXXX
#   nieudane_proby, zablokowane_do (czas unix)
#   wymaga_zmiany_hasla, aktywne, utworzono, ostatnie_logowanie

import hashlib
import hmac
import logging
import os
import threading
from pathlib import Path

from chillicenzo.dane import szyfrowanie
from chillicenzo.dane.magazyn import FOLDER_MAGAZYNU, BladMagazynu

NAZWA_PLIKU = "uzytkownicy.json"

# scrypt: n=2^15, r=8 -> ok. 32 MB pamieci i ~0,1 s na sprawdzenie hasla (zgadywanie jest drogie)
PARAMETRY_HASLA = {"n": 2 ** 15, "r": 8, "p": 1}
# kody zapasowe sa losowe (40 bitow), a przy logowaniu sprawdzamy do 10 skrotow, wiec lzejsze parametry
PARAMETRY_KODOW = {"n": 2 ** 14, "r": 8, "p": 1}
DLUGOSC_SOLI = 16
DLUGOSC_SKROTU = 32

# zapis i odczyt listy kont z kilku miejsc naraz (logowanie, zakladka "Uzytkownicy")
blokada = threading.RLock()

log = logging.getLogger(__name__)


# ---------- skroty hasel ----------

def _scrypt(tekst, sol, parametry):
    n, r, p = parametry["n"], parametry["r"], parametry["p"]
    # maxmem: domyslny limit OpenSSL (32 MB) jest za maly dla n=2^15, r=8
    return hashlib.scrypt(tekst.encode("utf-8"), salt=sol, n=n, r=r, p=p,
                          maxmem=2 * 128 * r * n + 1024 * 1024, dklen=DLUGOSC_SKROTU)


# skrot do zapisania (parametry zapisujemy razem ze skrotem, zeby kiedys mozna je bylo zmienic)
def skrot_hasla(tekst, parametry=None):
    parametry = dict(parametry or PARAMETRY_HASLA)
    sol = os.urandom(DLUGOSC_SOLI)
    return {"sol": sol.hex(), "skrot": _scrypt(tekst, sol, parametry).hex(), "parametry": parametry}


def sprawdz_haslo(tekst, zapis):
    if not zapis:
        return False
    wyliczony = _scrypt(tekst, bytes.fromhex(zapis["sol"]), zapis["parametry"])
    return hmac.compare_digest(wyliczony, bytes.fromhex(zapis["skrot"]))


# ---------- lista kont ----------

def sciezka(folder=FOLDER_MAGAZYNU):
    return Path(folder) / NAZWA_PLIKU


def wczytaj(folder=FOLDER_MAGAZYNU):
    plik = sciezka(folder)
    if not plik.exists():
        return []
    try:
        return szyfrowanie.wczytaj_json(plik)
    except (OSError, ValueError, szyfrowanie.BladSzyfrowania) as blad:
        raise BladMagazynu(f"Nie można odczytać listy kont: {blad}")


def zapisz(konta, folder=FOLDER_MAGAZYNU):
    Path(folder).mkdir(parents=True, exist_ok=True)
    try:
        szyfrowanie.zapisz_json(sciezka(folder), konta)
    except OSError as blad:
        raise BladMagazynu(f"Nie można zapisać listy kont: {blad}")


# czy jest juz jakiekolwiek konto (jak nie, program zaczyna od utworzenia administratora)
def czy_sa_konta(folder=FOLDER_MAGAZYNU):
    return bool(wczytaj(folder))
