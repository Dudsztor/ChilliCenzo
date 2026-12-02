# szyfrowanie plikow w magazynie: AES-256-GCM (WF-15, WN-06)
# plik dzielimy na kawalki po 1 MB, kazdy kawalek ma swoj losowy nonce i znacznik (tag),
# wiec duzego filmu nie trzeba trzymac w pamieci, a kazda zmiana w pliku wychodzi przy odszyfrowaniu
#
# budowa zaszyfrowanego pliku:
#   MAGIA (4 bajty) | [dlugosc kawalka (4 bajty) | nonce (12 bajtow) | szyfrogram + tag (16 bajtow)] ...
# do kazdego kawalka dopisujemy (jako dane uwierzytelnione) jego numer i czy jest ostatni,
# zeby nikt nie mogl zamienic kawalkow miejscami ani uciac konca pliku
#
# klucz (32 bajty = 256 bitow) jest w pliku poza folderem magazynu, w profilu uzytkownika Windows

import json
import os
import struct
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIA = b"CCZ1"
ROZMIAR_KAWALKA = 1024 * 1024
DLUGOSC_KLUCZA = 32  # AES-256
DLUGOSC_NONCE = 12

# klucz w %APPDATA%\ChilliCenzo, a jak nie ma APPDATA (np. Linux), to w folderze domowym
FOLDER_KLUCZA = Path(os.environ.get("APPDATA", Path.home())) / "ChilliCenzo"
PLIK_KLUCZA = FOLDER_KLUCZA / "klucz_magazynu.bin"

# klucz wczytany raz, zeby nie czytac pliku przy kazdym kawalku
klucz = {"bajty": None, "plik": None}


# blad szyfrowania: zly klucz, zmieniony albo uciety plik
class BladSzyfrowania(Exception):
    pass


# klucz magazynu, za pierwszym razem losujemy nowy i zapisujemy
def wez_klucz(plik_klucza=None):
    if plik_klucza is None:
        plik_klucza = PLIK_KLUCZA
    plik_klucza = Path(plik_klucza)

    if klucz["bajty"] is not None and klucz["plik"] == plik_klucza:
        return klucz["bajty"]

    if plik_klucza.exists():
        bajty = plik_klucza.read_bytes()
        if len(bajty) != DLUGOSC_KLUCZA:
            raise BladSzyfrowania(f"Plik klucza ({plik_klucza}) jest uszkodzony.")
    else:
        # os.urandom = losowanie z generatora systemowego, nadaje sie do kluczy
        bajty = os.urandom(DLUGOSC_KLUCZA)
        plik_klucza.parent.mkdir(parents=True, exist_ok=True)
        plik_klucza.write_bytes(bajty)

    klucz["bajty"] = bajty
    klucz["plik"] = plik_klucza
    return bajty


# dane uwierzytelnione kawalka: numer kawalka i czy jest ostatni
def dane_kawalka(numer, ostatni):
    return struct.pack(">QB", numer, 1 if ostatni else 0)


# czy plik jest juz zaszyfrowany (zaczyna sie od MAGIA)
def czy_zaszyfrowany(sciezka):
    try:
        with open(sciezka, "rb") as plik:
            return plik.read(len(MAGIA)) == MAGIA
    except OSError:
        return False


# szyfrowanie z otwartego pliku do otwartego pliku
def szyfruj_strumien(wejscie, wyjscie):
    aes = AESGCM(wez_klucz())
    wyjscie.write(MAGIA)
    numer = 0
    kawalek = wejscie.read(ROZMIAR_KAWALKA)
    while True:
        # czytamy jeden kawalek do przodu, zeby wiedziec, czy obecny jest ostatni
        nastepny = wejscie.read(ROZMIAR_KAWALKA)
        ostatni = len(nastepny) == 0
        nonce = os.urandom(DLUGOSC_NONCE)
        szyfrogram = aes.encrypt(nonce, kawalek, dane_kawalka(numer, ostatni))
        wyjscie.write(struct.pack(">I", len(szyfrogram)))
        wyjscie.write(nonce)
        wyjscie.write(szyfrogram)
        if ostatni:
            return
        kawalek = nastepny
        numer += 1


# odszyfrowanie z otwartego pliku do otwartego pliku
def odszyfruj_strumien(wejscie, wyjscie):
    aes = AESGCM(wez_klucz())
    if wejscie.read(len(MAGIA)) != MAGIA:
        raise BladSzyfrowania("Plik nie jest zaszyfrowanym plikiem magazynu.")
    numer = 0
    while True:
        naglowek = wejscie.read(4)
        if len(naglowek) != 4:
            # plik skonczyl sie przed ostatnim kawalkiem
            raise BladSzyfrowania("Zaszyfrowany plik jest ucięty.")
        dlugosc = struct.unpack(">I", naglowek)[0]
        nonce = wejscie.read(DLUGOSC_NONCE)
        szyfrogram = wejscie.read(dlugosc)
        if len(nonce) != DLUGOSC_NONCE or len(szyfrogram) != dlugosc:
            raise BladSzyfrowania("Zaszyfrowany plik jest ucięty.")

        # nie wiemy z gory, czy to ostatni kawalek, wiec probujemy jedno i drugie
        try:
            dane = aes.decrypt(nonce, szyfrogram, dane_kawalka(numer, False))
            ostatni = False
        except InvalidTag:
            try:
                dane = aes.decrypt(nonce, szyfrogram, dane_kawalka(numer, True))
                ostatni = True
            except InvalidTag:
                raise BladSzyfrowania("Plik został zmieniony albo zaszyfrowano go innym kluczem.")

        wyjscie.write(dane)
        if ostatni:
            if wejscie.read(1):
                raise BladSzyfrowania("Za ostatnim kawałkiem pliku są dodatkowe dane.")
            return
        numer += 1


# szyfrowanie pliku z dysku do nowego pliku
def zaszyfruj_plik(zrodlo, cel):
    with open(zrodlo, "rb") as wejscie, open(cel, "wb") as wyjscie:
        szyfruj_strumien(wejscie, wyjscie)


# odszyfrowanie pliku z magazynu do nowego pliku
def odszyfruj_plik(zrodlo, cel):
    with open(zrodlo, "rb") as wejscie, open(cel, "wb") as wyjscie:
        odszyfruj_strumien(wejscie, wyjscie)


# zaszyfrowanie pliku w miejscu (np. starego pliku sprzed szyfrowania)
def zaszyfruj_w_miejscu(sciezka):
    sciezka = Path(sciezka)
    tymczasowy = sciezka.with_name(sciezka.name + ".szyfr")
    try:
        zaszyfruj_plik(sciezka, tymczasowy)
        os.replace(tymczasowy, sciezka)
    finally:
        tymczasowy.unlink(missing_ok=True)


# ---------- listy (json) ----------

# zapis danych jako zaszyfrowany json (najpierw plik tymczasowy, potem podmiana)
def zapisz_json(plik, dane):
    plik = Path(plik)
    tymczasowy = plik.with_name(plik.name + ".tmp")
    tekst = json.dumps(dane, ensure_ascii=False, indent=2).encode("utf-8")
    aes = AESGCM(wez_klucz())
    nonce = os.urandom(DLUGOSC_NONCE)
    tymczasowy.write_bytes(MAGIA + nonce + aes.encrypt(nonce, tekst, MAGIA))
    os.replace(tymczasowy, plik)


# odczyt zaszyfrowanego jsona, stare niezaszyfrowane listy tez czytamy (przy zapisie sie zaszyfruja)
# rzuca BladSzyfrowania albo ValueError (zly json)
def wczytaj_json(plik):
    bajty = Path(plik).read_bytes()
    if bajty.startswith(MAGIA):
        nonce = bajty[len(MAGIA):len(MAGIA) + DLUGOSC_NONCE]
        try:
            bajty = AESGCM(wez_klucz()).decrypt(nonce, bajty[len(MAGIA) + DLUGOSC_NONCE:], MAGIA)
        except InvalidTag:
            raise BladSzyfrowania("lista została zmieniona albo zaszyfrowano ją innym kluczem")
    return json.loads(bajty.decode("utf-8"))
