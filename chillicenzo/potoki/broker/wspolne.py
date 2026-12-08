# to samo co protokol.h, tylko dla procesow w Pythonie (twarze, tekst, mowa)
# liczby i uklad struktur musza sie zgadzac z protokol.h

import ctypes
import mmap
import time

import numpy as np

PRZEDROSTEK_PAMIECI = "Local\\chillicenzo_pamiec_"
PRZEDROSTEK_RURY = "\\\\.\\pipe\\chillicenzo_"

LICZBA_MIEJSC = 32
ROZMIAR_OBRAZU = 12441600
ROZMIAR_DZWIEKU = 32000
NAGLOWEK = 64
ROZMIAR_MIEJSCA = NAGLOWEK + ROZMIAR_OBRAZU + ROZMIAR_DZWIEKU
ROZMIAR_PAMIECI = NAGLOWEK + LICZBA_MIEJSC * ROZMIAR_MIEJSCA
MAKS_RAMEK = 64

ROLA_PRODUCENT = 1
ROLA_AUDIO = 2
ROLA_TWARZE = 3
ROLA_TEKST = 4
ROLA_CENZOR = 5
ROLA_WYJSCIE = 6

WIAD_REJESTRACJA = 1
WIAD_KLATKA = 2
WIAD_PRZETWORZ = 3
WIAD_WYNIK = 4
WIAD_CENZURUJ = 5
WIAD_ZROBIONE = 6
WIAD_KONIEC_ZRODLA = 7
WIAD_ZAMKNIJ = 8
WIAD_START = 9
WIAD_DOKONCZ = 10
WIAD_DOKONCZONE = 11
WIAD_ZAPISZ = 12
WIAD_BLAD = 13
WIAD_OBRAZ = 14

FLAGA_DZWIEK = 1
FLAGA_CALA_KLATKA = 2
FLAGA_ZRODLO_PRZERWANE = 4
FLAGA_ZATRZYMANO = 8


class Ramka(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_uint16),
        ("y", ctypes.c_uint16),
        ("szer", ctypes.c_uint16),
        ("wys", ctypes.c_uint16),
        ("kratka", ctypes.c_uint16),
        ("zapas", ctypes.c_uint16),
    ]


class Wiadomosc(ctypes.Structure):
    _fields_ = [
        ("rodzaj", ctypes.c_uint32),
        ("rola", ctypes.c_uint32),
        ("miejsce", ctypes.c_uint32),
        ("flagi", ctypes.c_uint32),
        ("nr", ctypes.c_uint64),
        ("ile_ramek", ctypes.c_uint32),
        ("czas_us", ctypes.c_uint32),
        ("dodatkowe1", ctypes.c_uint32),
        ("dodatkowe2", ctypes.c_uint32),
        ("ramki", Ramka * MAKS_RAMEK),
    ]


class NaglowekMiejsca(ctypes.Structure):
    _fields_ = [
        ("stan", ctypes.c_int32),
        ("flagi", ctypes.c_uint32),
        ("nr", ctypes.c_uint64),
        ("szerokosc", ctypes.c_uint32),
        ("wysokosc", ctypes.c_uint32),
        ("dlugosc_obrazu", ctypes.c_uint32),
        ("dlugosc_dzwieku", ctypes.c_uint32),
        ("czas_wejscia_us", ctypes.c_uint64),
    ]


# rozmiar musi byc taki sam jak w C (808 bajtow)
assert ctypes.sizeof(Wiadomosc) == 808


# polaczenie z brokerem: rura do wiadomosci i pamiec wspolna z klatkami
class Polaczenie:
    def __init__(self, id_zadania):
        self.pamiec = mmap.mmap(-1, ROZMIAR_PAMIECI, tagname=PRZEDROSTEK_PAMIECI + id_zadania)
        self.rura = None
        # broker moze jeszcze startowac
        for _ in range(200):
            try:
                self.rura = open(PRZEDROSTEK_RURY + id_zadania, "r+b", buffering=0)
                break
            except OSError:
                time.sleep(0.05)
        if self.rura is None:
            raise ConnectionError("Nie udało się połączyć z brokerem.")

    def wyslij(self, w):
        self.rura.write(bytes(w))

    # nastepna wiadomosc od brokera (None = broker zamknal rure)
    def odbierz(self):
        dane = b""
        while len(dane) < ctypes.sizeof(Wiadomosc):
            kawalek = self.rura.read(ctypes.sizeof(Wiadomosc) - len(dane))
            if not kawalek:
                return None
            dane += kawalek
        return Wiadomosc.from_buffer_copy(dane)

    def naglowek(self, miejsce):
        return NaglowekMiejsca.from_buffer_copy(self.pamiec, NAGLOWEK + miejsce * ROZMIAR_MIEJSCA)

    # klatka z miejsca jako yuv420p (tablica wys*1.5 x szer, bez kopiowania)
    def klatka_yuv(self, miejsce):
        n = self.naglowek(miejsce)
        poczatek = NAGLOWEK + miejsce * ROZMIAR_MIEJSCA + NAGLOWEK
        dane = np.frombuffer(self.pamiec, np.uint8, count=n.dlugosc_obrazu, offset=poczatek)
        return dane.reshape(n.wysokosc * 3 // 2, n.szerokosc)

    # kawalek dzwieku z miejsca (int16, 16 kHz mono), kopia
    def dzwiek(self, miejsce):
        n = self.naglowek(miejsce)
        poczatek = NAGLOWEK + miejsce * ROZMIAR_MIEJSCA + NAGLOWEK + ROZMIAR_OBRAZU
        return np.frombuffer(self.pamiec, np.int16, count=n.dlugosc_dzwieku // 2, offset=poczatek).copy()

    def zamknij(self):
        if self.rura is not None:
            self.rura.close()
        try:
            self.pamiec.close()
        except BufferError:
            pass  # jakas tablica numpy jeszcze wskazuje na pamiec, system i tak ja zwolni


# prosta wiadomosc
def wiadomosc(rodzaj, rola, miejsce=0, nr=0, czas_us=0, dodatkowe1=0):
    w = Wiadomosc()
    w.rodzaj = rodzaj
    w.rola = rola
    w.miejsce = miejsce
    w.nr = nr
    w.czas_us = min(czas_us, 0xFFFFFFFF)
    w.dodatkowe1 = dodatkowe1
    return w


# za duzo ramek (np. kartka pelna napisow): laczymy sasiednie, az zmieszcza sie w wiadomosci
# (to samo robi polacz_ramki w broker.c dla twarzy i tekstu razem)
# zamiast zamazywac cala klatke: pojedyncze klatki zamazane w calosci migaja widzowi (WCAG 2.3.1)
# zawsze laczymy pare, ktorej wspolny prostokat dodaje najmniej powierzchni (nakladajace sie najpierw),
# polaczona ramka obejmuje obie razem z zapasem i ma wieksza z kratek, wiec nic nie zostaje odsloniete
def polacz_ramki(ramki, maks=MAKS_RAMEK):
    if len(ramki) <= maks:
        return list(ramki)
    p = np.array([[max(0, int(x1) - int(z)), max(0, int(y1) - int(z)), int(x2) + int(z), int(y2) + int(z)]
                  for x1, y1, x2, y2, _, z in ramki], np.float64)
    kratki = [int(r[4]) for r in ramki]
    while len(p) > maks:
        pole = (p[:, 2] - p[:, 0]) * (p[:, 3] - p[:, 1])
        szer = np.maximum(p[:, None, 2], p[None, :, 2]) - np.minimum(p[:, None, 0], p[None, :, 0])
        wys = np.maximum(p[:, None, 3], p[None, :, 3]) - np.minimum(p[:, None, 1], p[None, :, 1])
        koszt = szer * wys - pole[:, None] - pole[None, :]
        np.fill_diagonal(koszt, np.inf)
        i, j = np.unravel_index(int(np.argmin(koszt)), koszt.shape)
        p[i] = [min(p[i, 0], p[j, 0]), min(p[i, 1], p[j, 1]), max(p[i, 2], p[j, 2]), max(p[i, 3], p[j, 3])]
        kratki[i] = max(kratki[i], kratki[j])
        p = np.delete(p, j, axis=0)
        del kratki[j]
    return [(int(x1), int(y1), int(x2), int(y2), k, 0) for (x1, y1, x2, y2), k in zip(p, kratki)]


# ramki do zamazania w wiadomosci
# ramki = lista (x1, y1, x2, y2, kratka, zapas); jak sie nie mieszcza, laczymy sasiednie (polacz_ramki)
def dodaj_ramki(w, ramki):
    ramki = polacz_ramki(ramki)
    for i, (x1, y1, x2, y2, kratka, zapas) in enumerate(ramki):
        x1 = max(0, int(x1))
        y1 = max(0, int(y1))
        r = w.ramki[i]
        r.x = min(x1, 65535)
        r.y = min(y1, 65535)
        r.szer = min(max(0, int(x2) - x1), 65535)
        r.wys = min(max(0, int(y2) - y1), 65535)
        r.kratka = min(max(1, int(kratka)), 65535)
        r.zapas = min(max(0, int(zapas)), 65535)
    w.ile_ramek = len(ramki)
