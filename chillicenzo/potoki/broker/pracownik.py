# proces z modelem dla brokera: twarze, tekst albo mowa (kazdy w osobnym procesie, wiec licza naraz)
# klatki czyta prosto z pamieci wspolnej, a brokerowi odsyla tylko ramki do zamazania
# sam niczego nie zamazuje (robi to cenzor w C, dopiero jak twarze i tekst oddadza ramki tej samej klatki)
#
# python -m chillicenzo.potoki.broker.pracownik --rola twarze|tekst|mowa --id ID [--fps F]
#        [--zdjecie plik ...] [--wynik plik.json] [--atrapy tak|blad]
# --atrapy = proste atrapy modeli zamiast prawdziwych (do testow, tak jak w testy/test_potok_wideo.py)

import _winapi
import argparse
from collections import deque
import json
import logging
import msvcrt
import os
import queue
import subprocess
import sys
import threading
import time
import uuid

import cv2
import numpy as np

from chillicenzo.potoki.audio.audio_censor_engine import AudioCensorEngine, _StreamState
from chillicenzo.potoki.broker import wspolne as w

log = logging.getLogger("pracownik")

# na zywo dzwiek wychodzi do muxera kawalkami po tyle sekund (patrz TempoWyjscia)
KAWALEK_WYJSCIA_S = 0.05
# na zywo muxer trzyma obraz, az dostanie dzwiek z tej samej chwili, wiec brak dzwieku zatrzymywal caly strumien
# (serwer RTSP po 10 s bez danych rozlaczal nadawanie); gdy obraz czeka na dzwiek dluzej niz tyle sekund,
# w to miejsce idzie cisza, a spozniony dzwiek z tej chwili przepada
# - zrodlo nie przyslalo jeszcze dzwieku z tej chwili (dzwiek przychodzi kawalkami po 1 s, stad zapas)
CISZA_BEZ_DZWIEKU_S = 3.0
# - dzwiek przyszedl, ale analiza mowy jeszcze go nie oddala (musi byc ponizej readTimeout serwera RTSP)
CISZA_BEZ_ANALIZY_S = 7.0
# gotowy dzwiek tez nie trzyma obrazu dluzej niz tyle (opoznienie dzwieku roslo po kazdym spoznieniu
# i samo potrafilo zatrzymac strumien); mniej niz CISZA_BEZ_ANALIZY_S, zeby gotowy dzwiek zdazyl przed cisza
MAKS_CZEKANIE_OBRAZU_S = 6.0

# na ile kratek dzielimy krotszy bok twarzy (tak jak twarze.KRATKI_TWARZY)
KRATKI_TWARZY = 8


# ---------- klatka yuv420p z pamieci -> BGR ----------

# plaszczyzny Y, U, V klatki yuv420p (tak jak w pamieci: wys * 3/2 wierszy po szer bajtow)
def plaszczyzny(yuv, szer, wys):
    plaski = yuv.reshape(-1)
    p, q = szer * wys, szer * wys // 4
    return (plaski[:p].reshape(wys, szer),
            plaski[p:p + q].reshape(wys // 2, szer // 2),
            plaski[p + q:p + 2 * q].reshape(wys // 2, szer // 2))


# yuv420p z trzech plaszczyzn -> BGR (te same kolory co cv2.COLOR_YUV2BGR_I420 na calej klatce)
def zloz_bgr(y, u, v):
    wys, szer = y.shape
    i420 = np.empty((wys * 3 // 2, szer), np.uint8)
    plaski = i420.reshape(-1)
    p, q = szer * wys, szer * wys // 4
    plaski[:p] = y.reshape(-1)
    plaski[p:p + q] = np.ascontiguousarray(u).reshape(-1)
    plaski[p + q:] = np.ascontiguousarray(v).reshape(-1)
    return cv2.cvtColor(i420, cv2.COLOR_YUV2BGR_I420)


# klatka zmniejszona do (nowa_szer, nowa_wys) jako BGR (wymiary parzyste)
# najpierw zmniejszamy plaszczyzny Y, U, V, a dopiero potem zamieniamy na BGR: przy 4K zamiana calej
# klatki (25 MB BGR) tylko po to, zeby ja zaraz zmniejszyc, kosztowala kilka razy wiecej
def yuv_do_bgr(yuv, szer, wys, nowa_szer, nowa_wys):
    if (nowa_szer, nowa_wys) == (szer, wys):
        return cv2.cvtColor(yuv, cv2.COLOR_YUV2BGR_I420)
    y, u, v = plaszczyzny(yuv, szer, wys)
    rozmiar_uv = (nowa_szer // 2, nowa_wys // 2)
    return zloz_bgr(cv2.resize(y, (nowa_szer, nowa_wys), interpolation=cv2.INTER_LINEAR),
                    cv2.resize(u, rozmiar_uv, interpolation=cv2.INTER_LINEAR),
                    cv2.resize(v, rozmiar_uv, interpolation=cv2.INTER_LINEAR))


# wycinek pelnej klatki (x1, y1, x2, y2) jako BGR, przyciety do klatki i wyrownany do parzystych pikseli
# zwraca (obraz, (x0, y0)) = obraz i polozenie jego lewego gornego rogu w klatce
def wycinek_bgr(yuv, szer, wys, x1, y1, x2, y2):
    x1, y1 = max(0, x1) // 2 * 2, max(0, y1) // 2 * 2
    x2, y2 = min(szer, (x2 + 1) // 2 * 2), min(wys, (y2 + 1) // 2 * 2)
    if x2 <= x1 or y2 <= y1:
        return np.zeros((2, 2, 3), np.uint8), (x1, y1)
    y, u, v = plaszczyzny(yuv, szer, wys)
    obraz = zloz_bgr(y[y1:y2, x1:x2], u[y1 // 2:y2 // 2, x1 // 2:x2 // 2], v[y1 // 2:y2 // 2, x1 // 2:x2 // 2])
    return obraz, (x1, y1)


# wymiary zmniejszonej kopii: skala tak, zeby kopia miescila sie w (maks_szer, maks_wys), wymiary parzyste
# zwraca ((szer, wys) kopii, (sx, sy) = ile razy pomnozyc wspolrzedne z kopii, zeby pasowaly do klatki)
def rozmiar_kopii(szer, wys, maks_szer, maks_wys):
    skala = min(1.0, maks_szer / szer, maks_wys / wys)
    if skala >= 1.0:
        return (szer, wys), (1.0, 1.0)
    nowa_szer = max(2, int(szer * skala) // 2 * 2)
    nowa_wys = max(2, int(wys * skala) // 2 * 2)
    return (nowa_szer, nowa_wys), (szer / nowa_szer, wys / nowa_wys)


# ---------- atrapy (do testow) ----------

# zawsze widzi jedna twarz
class AtrapaTwarzy:
    def process_frame(self, frame, target_embedding, stream_id="default", fps=30.0, apply_blur=False,
                      przesuniecie=None, rozmiar=None, skala=None, wycinek=None):
        return [{"track_id": 1, "bbox": [100, 80, 160, 140], "censor": True}]

    def reset_stream(self, stream_id="default"):
        pass


# zawsze widzi jeden napis w lewym gornym rogu
class AtrapaTekstu:
    def znajdz(self, klatka):
        return [[[10, 10], [60, 10], [60, 30], [10, 30]]]

    def odczytaj(self, klatka, lista_rogow, obroc=False):
        return [("KR 4X921", 0.99) for _ in lista_rogow]


# zawsze "slyszy" ten sam tekst z numerem telefonu (kompatybilna z wykryj_w_kawalku)
class AtrapaMowy:
    def __init__(self):
        from chillicenzo.potoki.audio.pii_detector import PIISpan

        class AtrapaPII:
            def detect(self, slowa):
                if any(s.word == "600" for s in slowa):
                    return [PIISpan("PHONE", "600 123 456", 0.2, 0.5)]
                return []

        self._pii = AtrapaPII()
        self._streams = {}

    def _get_state(self, stream_id="default"):
        if stream_id not in self._streams:
            self._streams[stream_id] = _StreamState()
        return self._streams[stream_id]

    def reset_stream(self, stream_id="default"):
        self._streams.pop(stream_id, None)

    def _transcribe_pcm(self, probki, przesuniecie):
        from chillicenzo.potoki.audio.pii_detector import WordToken

        koniec = przesuniecie + len(probki) / 16000.0
        tekst = "mój 0.0 numer 0.1 600 0.2 123 0.3 456 0.4".split()
        wszystkie = [
            WordToken(tekst[i], float(tekst[i + 1]), float(tekst[i + 1]) + 0.1)
            for i in range(0, len(tekst), 2)
        ]
        return [s for s in wszystkie if s.end > przesuniecie and s.start < koniec]


# ---------- twarze ----------

class Twarze:
    rola = w.ROLA_TWARZE

    def __init__(self, argumenty, szerokosc, wysokosc):
        from chillicenzo.potoki.wideo import twarze

        from chillicenzo.potoki.wideo import tekst

        self.fps = argumenty.fps
        self.strumien = uuid.uuid4().hex
        self.odkryte_klatki = 0  # z ilu czekajacych klatek zdjeto ramki rozpoznanego reportera
        self.rozmiar = (szerokosc, wysokosc)
        # ruch kamery, zeby ramki twarzy szly za obrazem miedzy wykryciami
        self.ruch = tekst.RuchKamery()
        # klatki oddajemy z malym opoznieniem, zeby nowa twarz rozmazac tez na klatkach sprzed wykrycia
        self.wstecz = twarze.RamkiWstecz(self.fps, szerokosc, wysokosc)
        # wykrywanie idzie na kopii zmniejszonej do rozmiaru wykrywania modelu (np. 4K -> 796x448),
        # ramki wracaja w pikselach pelnej klatki, a twarz do rozpoznawania wycinamy z pelnej klatki
        self.kopia, self.skala = (szerokosc, wysokosc), (1.0, 1.0)
        if argumenty.atrapy == "blad":
            raise twarze.BrakDetektora("brak modelu")
        if argumenty.atrapy:
            self.silnik = AtrapaTwarzy()
            self.wektor = None
            return
        start = time.time()
        self.silnik = twarze.zrob_silnik(gpu_id=argumenty.gpu_id)
        self.wektor = twarze.wektor_reportera(self.silnik, argumenty.zdjecie or [])
        twarze.ustaw_rozmiar_wykrywania(self.silnik, szerokosc, wysokosc)
        self.kopia, self.skala = rozmiar_kopii(szerokosc, wysokosc, *twarze.rozmiar_wykrywania(szerokosc, wysokosc))
        # pierwsze wykrywanie w nowym rozmiarze kompiluje model na karcie (ok. 2 s), robimy to przed startem
        pusta = np.zeros((self.kopia[1], self.kopia[0], 3), np.uint8)
        self.silnik.det_model.detect(pusta, max_num=0, metric="default")
        self.silnik.rec_model.get_feat([np.zeros((112, 112, 3), np.uint8)])
        log.info("Model twarzy gotowy w %.1f s", time.time() - start)

    # klatka -> lista wiadomosci WYNIK; klatki wracaja z opoznieniem kilku klatek (patrz RamkiWstecz),
    # wiec jedna klatka moze dac jeden wynik albo zaden
    def przetworz(self, polaczenie, miejsce, nr):
        start = time.perf_counter()
        yuv = polaczenie.klatka_yuv(miejsce)
        dx, dy, _ = self.ruch.zmierz(yuv[:self.rozmiar[1]])
        # obraz BGR tylko w klatkach z wykrywaniem (w pozostalych tracker tylko przesuwa ramki)
        szer, wys = self.rozmiar
        klatka = None
        if not hasattr(self.silnik, "czy_wykrywanie") or self.silnik.czy_wykrywanie(self.strumien):
            klatka = yuv_do_bgr(yuv, szer, wys, *self.kopia)
        skala = self.skala if self.kopia != self.rozmiar else None

        def wycinek(x1, y1, x2, y2):
            return wycinek_bgr(yuv, szer, wys, x1, y1, x2, y2)

        ramki = []
        for twarz in self.silnik.process_frame(klatka, self.wektor, stream_id=self.strumien, fps=self.fps,
                                               apply_blur=False, przesuniecie=(dx, dy), rozmiar=self.rozmiar,
                                               skala=skala, wycinek=wycinek):
            if not twarz["censor"]:
                # reporter rozpoznany dopiero teraz: odslaniamy go tez na klatkach, ktore jeszcze czekaja
                if twarz.get("is_target"):
                    self.odkryte_klatki += self.wstecz.odkryj(twarz["track_id"])
                continue
            ramki.append((twarz["track_id"], tuple(twarz["bbox"])))
        czas = int((time.perf_counter() - start) * 1e6)
        return self.wyniki(self.wstecz.dodaj(nr, miejsce, ramki, (dx, dy)), czas)

    def wyniki(self, gotowe, czas=0):
        odpowiedzi = []
        for nr, miejsce, ramki in gotowe:
            lista = []
            for x1, y1, x2, y2 in ramki:
                kratka = max(1, min(x2 - x1, y2 - y1) // KRATKI_TWARZY)
                lista.append((x1, y1, x2, y2, kratka, 0))
            wynik = w.wiadomosc(w.WIAD_WYNIK, self.rola, miejsce, nr, czas)
            w.dodaj_ramki(wynik, lista)
            odpowiedzi.append(wynik)
        return odpowiedzi

    def dokoncz(self):
        self.silnik.reset_stream(self.strumien)
        reszta = self.wstecz.zakoncz()
        if self.odkryte_klatki:
            log.info("Twarze: reporter odsloniety wstecz na %d klatkach (rozpoznany po pierwszym wykryciu)",
                     self.odkryte_klatki)
        # liczymy tylko twarze, ktorych ramki naprawde poszly do rozmycia (bez reportera odslonietego wstecz)
        return self.wyniki(reszta), len(self.wstecz.oddane_tory)


# ---------- tekst ----------

class Tekst:
    rola = w.ROLA_TEKST

    def __init__(self, argumenty, szerokosc, wysokosc):
        from chillicenzo.potoki.wideo import tekst

        self.tekst = tekst
        self.rozmiar = (szerokosc, wysokosc)
        # tekst szukamy na kopii z dluzszym bokiem MAKS_BOK (np. 4K -> 1920x1080), jak w kopia_do_tekstu
        self.kopia, skale = rozmiar_kopii(szerokosc, wysokosc, tekst.MAKS_BOK, tekst.MAKS_BOK)
        self.skala = max(skale)
        start = time.time()
        if argumenty.atrapy:
            detektor = AtrapaTekstu()
        else:
            detektor = tekst.zrob_detektor_tekstu(gpu_id=argumenty.gpu_id)
            # rozgrzanie modelu w rozmiarze tego filmu (patrz Twarze)
            detektor.znajdz(np.zeros((self.kopia[1], self.kopia[0], 3), np.uint8))
            log.info("Detektor tekstu gotowy w %.1f s", time.time() - start)
        self.w_tle = tekst.TekstWTle(detektor, rozmiar=(szerokosc, wysokosc), na_zywo=getattr(argumenty, "na_zywo", False))
        self.ruch = tekst.RuchKamery()
        self.wysokosc = wysokosc
        self.miejsca = {}  # nr klatki -> miejsce w pamieci (klatka czeka na ramki z nastepnych wykryc)

    # klatki wracaja z opoznieniem (kilka klatek), wiec jedna klatka moze dac kilka wynikow albo zaden
    def przetworz(self, polaczenie, miejsce, nr):
        start = time.perf_counter()
        self.miejsca[nr] = miejsce
        yuv = polaczenie.klatka_yuv(miejsce)
        # ruch obrazu mierzymy na kazdej klatce (sama jasnosc Y, bez zamiany na BGR), zeby ramki z wykryc
        # szly za napisem przy szybkim ruchu kamery
        dx, dy, _ = self.ruch.zmierz(yuv[:self.wysokosc])
        oryginal = None
        skala = 1.0
        # tekst szukamy co kilka klatek, tylko te zamieniamy na BGR
        # (od razu zmniejszone, patrz yuv_do_bgr)
        if nr % self.tekst.CO_ILE_KLATEK == 0:
            oryginal = yuv_do_bgr(yuv, *self.rozmiar, *self.kopia)
            skala = self.skala
        gotowe = self.w_tle.dodaj(nr, None, oryginal, skala, przesuniecie=(dx, dy))
        czas = int((time.perf_counter() - start) * 1e6)
        return self.wyniki(gotowe, czas)

    def wyniki(self, gotowe, czas=0):
        wynik = []
        for nr, _, ramki in gotowe:
            lista = []
            for x1, y1, x2, y2 in ramki:
                # tak jak rozmaz_tekst: zapas dookola i kratka ok. polowy wysokosci litery
                zapas = int((y2 - y1) * self.tekst.ZAPAS)
                kratka = max(4, (y2 - y1 + 2 * zapas) // 3)
                lista.append((x1, y1, x2, y2, kratka, zapas))
            odp = w.wiadomosc(w.WIAD_WYNIK, self.rola, self.miejsca.pop(nr), nr, czas)
            w.dodaj_ramki(odp, lista)
            wynik.append(odp)
        return wynik

    def dokoncz(self):
        gotowe = self.w_tle.zakoncz()
        if self.w_tle.ile_wykryc:
            log.info("Tekst: %d wykryc, srednio wykrywanie %.0f ms, odczyt %.0f ms", self.w_tle.ile_wykryc,
                     self.w_tle.czas_wykrywania * 1000 / self.w_tle.ile_wykryc,
                     self.w_tle.czas_odczytu * 1000 / self.w_tle.ile_wykryc)
        if self.w_tle.pominiete_wykrycia:
            log.warning("Tekst: wykrywanie nie nadazalo, %d wykryc zastapionych ramkami z poprzedniego",
                        self.w_tle.pominiete_wykrycia)
        return self.wyniki(gotowe), 0


# ---------- mowa ----------

# otwiera serwer named pipe do wysylania ocenzurowanego strumienia audio f32le do kodera ffmpeg
def _utworz_rure_wyjsciowa(sciezka):
    PIPE_ACCESS_OUTBOUND = 0x00000002
    PIPE_TYPE_BYTE = 0x00000000
    PIPE_WAIT = 0x00000000
    return _winapi.CreateNamedPipe(
        sciezka, PIPE_ACCESS_OUTBOUND, PIPE_TYPE_BYTE | PIPE_WAIT, 1, 65536, 65536, 0, 0
    )


# tryb na zywo: dzwiek wychodzi z Mowy w stalym tempie, a nie calymi kawalkami Whispera naraz
# muxer laczy obraz z dzwiekiem, wiec trzyma obraz, az przyjdzie dzwiek z tej samej chwili: dzwiek oddawany
# kawalkami po 3 s wypuszczal obraz paczkami (3 s obrazu w ok. 0,5 s, potem 2,5 s ciszy), widz widzial
# zacinanie, a MediaMTX gubil czesc paczki 4K ("reader is too slow")
# probka z chwili t strumienia wychodzi o kotwica + t + opoznienie_s (kotwica = kiedy przyszla chwila 0)
class TempoWyjscia:
    # o ile wiecej niz spoznienie podnosimy opoznienie, jak blok byl gotowy za pozno
    MARGINES_S = 0.5
    # jak dlugo pamietamy, kiedy obraz doszedl do danej chwili (dluzej niz najdluzsze czekanie na dzwiek)
    PAMIEC_OBRAZU_S = 60.0

    def __init__(self, opoznienie_s, zegar=time.perf_counter, spij=time.sleep):
        self.opoznienie_s = opoznienie_s
        self.zegar = zegar
        self.spij = spij
        self.kotwica = None
        self.zwiekszenia = 0
        # (chwila strumienia, kiedy obraz do niej doszedl); pisze watek wiadomosci, czyta watek wyjscia
        self.historia_obrazu = deque()
        self.blokada_obrazu = threading.Lock()

    # probki do chwili t strumienia wlasnie przyszly od producenta (w czasie rzeczywistym)
    def przyszlo(self, t):
        if self.kotwica is None:
            self.kotwica = self.zegar() - t

    # blok od chwili t jest gotowy (przeanalizowany); za pozno = podnosimy opoznienie, zeby dalej bylo rowno
    # (jednorazowa przerwa w dzwieku i obrazie zamiast paczek przy kazdym kawalku)
    def gotowy(self, t):
        if self.kotwica is None:
            return
        spoznienie = self.zegar() - (self.kotwica + t + self.opoznienie_s)
        if spoznienie > 0:
            self.opoznienie_s += spoznienie + self.MARGINES_S
            self.zwiekszenia += 1
            log.warning("Mowa: analiza nie zdazyla, opoznienie dzwieku na zywo podniesione do %.1f s",
                        self.opoznienie_s)

    # czeka, az przyjdzie pora na probke z chwili t
    # maks_czekanie_obrazu_s = obraz z tej chwili nie czeka na dzwiek dluzej niz tyle: jak opoznienie uroslo
    # ponad to, skracamy je (dzwiek jest juz gotowy, wiec nie ma na co czekac)
    def czekaj(self, t, maks_czekanie_obrazu_s=None):
        if self.kotwica is None:
            return
        pora = self.kotwica + t + self.opoznienie_s
        if maks_czekanie_obrazu_s is not None:
            kiedy = self.kiedy_obraz(t)
            if kiedy is not None and kiedy + maks_czekanie_obrazu_s < pora:
                self.opoznienie_s -= pora - (kiedy + maks_czekanie_obrazu_s)
                pora = kiedy + maks_czekanie_obrazu_s
        reszta = pora - self.zegar()
        if reszta > 0:
            self.spij(reszta)

    # obraz do chwili t strumienia poszedl juz do kodera
    def obraz(self, t):
        teraz = self.zegar()
        with self.blokada_obrazu:
            if not self.historia_obrazu or t > self.historia_obrazu[-1][0]:
                self.historia_obrazu.append((t, teraz))
            while len(self.historia_obrazu) > 2 and self.historia_obrazu[1][1] <= teraz - self.PAMIEC_OBRAZU_S:
                self.historia_obrazu.popleft()

    # kiedy obraz doszedl do chwili t strumienia (None = jeszcze nie doszedl)
    def kiedy_obraz(self, t):
        with self.blokada_obrazu:
            for chwila, kiedy in self.historia_obrazu:
                if chwila >= t:
                    return kiedy
        return None

    # do ktorej chwili strumienia obraz czeka na dzwiek juz co najmniej czekanie_s
    # (0 = nigdzie; jak obraz stoi razem ze zrodlem, ta chwila tez stoi, wiec ciszy nie przybywa)
    def obraz_czeka_do(self, czekanie_s):
        granica = self.zegar() - czekanie_s
        wynik = 0.0
        with self.blokada_obrazu:
            for t, kiedy in self.historia_obrazu:
                if kiedy > granica:
                    break
                wynik = t
        return wynik


class Mowa:
    rola = w.ROLA_AUDIO

    def __init__(self, argumenty, szerokosc, wysokosc):
        from chillicenzo.potoki.audio import glos

        self.glos = glos
        self.plik_wyniku = argumenty.wynik
        self.strumien = uuid.uuid4().hex
        self.chunk_s = max(1.0, float(argumenty.chunk_s))
        self.chunk_probek = int(round(self.chunk_s * glos.CZESTOTLIWOSC))
        self.poltony = float(argumenty.poltony)
        self.opoznienie_s = max(0.0, float(argumenty.opoznienie_s))
        self.rura_wyj_sciezka = argumenty.rura_audio_wyj
        self.lacznie_probek = 0
        self.fps = float(getattr(argumenty, "fps", 0) or 0)
        # ile ciszy poszlo zamiast dzwieku i ile spoznionego dzwieku przez to przepadlo (tylko na zywo)
        self.cisza_s = 0.0
        self.pominiete_s = 0.0
        # na zywo: rowne tempo wyjscia (TempoWyjscia); poczatkowe opoznienie = najdluzsze czekanie na analize:
        # blok 1 s + kawalek + zakladka (analiza konczy sie zakladke przed koncem kawalka) + czas liczenia
        self.tempo = None
        if getattr(argumenty, "na_zywo", False) and self.rura_wyj_sciezka:
            self.tempo = TempoWyjscia(self.chunk_s + glos.DOMYSLNA_ZAKLADKA + 1.0)

        self.lock = threading.Lock()
        self.cond_wyj = threading.Condition(self.lock)
        self.surowe_przedzialy = []
        self.przeanalizowane_do_s = 0.0
        self.ai_zakonczone = False
        self.wyjscie_koniec = False
        self.anulowano = False
        self.blad = None

        # rura wyjsciowa musi istniec przed wyslaniem WIAD_REJESTRACJA do brokera
        self._uchwyt_rury = None
        self._klient_polaczony = False
        self.bufor_wyj = deque()
        self._kolejka_rb = None
        self._proc_rb = None
        self._watek_rb_pisz = None
        self._watek_rb_czytaj = None
        self._watek_wyj = None
        self._nastepny_czas_wyj = 0.0

        if self.rura_wyj_sciezka:
            self._uchwyt_rury = _utworz_rure_wyjsciowa(self.rura_wyj_sciezka)

        try:
            if argumenty.atrapy:
                self.silnik = AtrapaMowy()
            else:
                self.silnik = glos.zrob_silnik_audio(watki=argumenty.watki_audio)
        except BaseException:
            if self._uchwyt_rury is not None:
                _winapi.CloseHandle(self._uchwyt_rury)
                self._uchwyt_rury = None
            raise

        self.kolejka_ai = queue.Queue()
        self._watek_ai = threading.Thread(target=self._petla_ai, name="mowa-ai", daemon=True)
        self._watek_ai.start()

        if self.rura_wyj_sciezka:
            if self.poltony != 0.0:
                self._uruchom_rubberband()
            self._watek_wyj = threading.Thread(target=self._petla_wyjscia, name="mowa-wyj", daemon=True)
            self._watek_wyj.start()

    def _uruchom_rubberband(self):
        polecenie = [
            "ffmpeg", "-y", "-v", "error",
            "-analyzeduration", "0", "-probesize", "32",
            "-f", "f32le", "-ar", str(self.glos.CZESTOTLIWOSC), "-ac", "1", "-i", "pipe:0",
            "-af", f"rubberband=pitch={2 ** (self.poltony / 12):.5f}",
            "-f", "f32le", "-ar", str(self.glos.CZESTOTLIWOSC), "-ac", "1",
            "-flush_packets", "1", "pipe:1",
        ]
        bez_okna = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc_rb = subprocess.Popen(
            polecenie, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=bez_okna,
        )
        self._kolejka_rb = queue.Queue()
        self._watek_rb_pisz = threading.Thread(target=self._petla_rb_pisz, name="mowa-rb-pisz", daemon=True)
        self._watek_rb_czytaj = threading.Thread(target=self._petla_rb_czytaj, name="mowa-rb-czytaj", daemon=True)
        self._watek_rb_pisz.start()
        self._watek_rb_czytaj.start()

    def _ustaw_blad(self, blad):
        with self.cond_wyj:
            if self.blad is None:
                self.blad = blad
            self.cond_wyj.notify_all()

    # kawalek dzwieku ze strumienia: kopiujemy do kolejek i natychmiast zwalniamy miejsce w SHM
    def przetworz(self, polaczenie, miejsce, nr):
        with self.lock:
            if self.blad is not None:
                raise self.blad
        probki = polaczenie.dzwiek(miejsce).astype(np.float32) / 32768.0
        t0 = self.lacznie_probek / self.glos.CZESTOTLIWOSC
        self.lacznie_probek += len(probki)
        t1 = self.lacznie_probek / self.glos.CZESTOTLIWOSC
        if self.tempo is not None:
            self.tempo.przyszlo(t1)

        self.kolejka_ai.put(probki)
        if self.rura_wyj_sciezka:
            if self._kolejka_rb is not None:
                self._kolejka_rb.put(probki)
            else:
                with self.cond_wyj:
                    self.bufor_wyj.append((t0, t1, probki))
                    self.cond_wyj.notify_all()
        return [w.wiadomosc(w.WIAD_ZROBIONE, self.rola, miejsce, nr)]

    # broker podaje, ile klatek poszlo juz do kodera (na zywo: dokad obraz czeka na dzwiek)
    def obraz(self, klatki):
        if self.tempo is None or self.fps <= 0:
            return
        with self.cond_wyj:
            self.tempo.obraz(klatki / self.fps)
            self.cond_wyj.notify_all()

    # ile probek ciszy trzeba teraz wyslac, zeby obraz nie czekal na dzwiek (poz = ile probek juz poszlo)
    # wolane z blokada
    def _ile_ciszy(self, poz):
        do_s = self.tempo.obraz_czeka_do(CISZA_BEZ_ANALIZY_S)
        if poz >= self.lacznie_probek:
            do_s = max(do_s, self.tempo.obraz_czeka_do(CISZA_BEZ_DZWIEKU_S))
        return max(0, min(int(do_s * self.glos.CZESTOTLIWOSC) - poz, self.glos.CZESTOTLIWOSC))

    # watek AI: sklada kawalki po chunk_s (domyslnie 3 s) i analizuje rownolegle z wideo
    def _petla_ai(self):
        bufor = np.empty(0, dtype=np.float32)
        start_sec = 0.0
        try:
            while True:
                kawalek = self.kolejka_ai.get()
                if kawalek is None:
                    break
                bufor = kawalek if bufor.size == 0 else np.concatenate([bufor, kawalek])
                while len(bufor) >= self.chunk_probek:
                    do_analizy = bufor[:self.chunk_probek]
                    bufor = bufor[self.chunk_probek:]
                    przedzialy = self.glos.wykryj_w_kawalku(
                        self.silnik, do_analizy, start_sec, stream_id=self.strumien
                    )
                    start_sec += len(do_analizy) / self.glos.CZESTOTLIWOSC
                    przetworzono = self.silnik._get_state(self.strumien).processed_up_to_sec
                    with self.cond_wyj:
                        self.surowe_przedzialy.extend(przedzialy)
                        self.przeanalizowane_do_s = max(self.przeanalizowane_do_s, przetworzono)
                        self.cond_wyj.notify_all()

            if not self.anulowano and len(bufor) > 0:
                przedzialy = self.glos.wykryj_w_kawalku(
                    self.silnik, bufor, start_sec, stream_id=self.strumien
                )
                with self.cond_wyj:
                    self.surowe_przedzialy.extend(przedzialy)
        except Exception as blad:
            self._ustaw_blad(blad)
        finally:
            self.silnik.reset_stream(self.strumien)
            with self.cond_wyj:
                self.ai_zakonczone = True
                self.przeanalizowane_do_s = float("inf")
                self.cond_wyj.notify_all()

    def _petla_rb_pisz(self):
        try:
            while True:
                probki = self._kolejka_rb.get()
                if probki is None or self.anulowano:
                    break
                self._proc_rb.stdin.write(probki.tobytes())
                self._proc_rb.stdin.flush()
            if self._proc_rb.stdin:
                self._proc_rb.stdin.close()
        except OSError as blad:
            if not self.anulowano:
                self._ustaw_blad(blad)

    def _petla_rb_czytaj(self):
        rozmiar_bloku = self.glos.CZESTOTLIWOSC * 4  # 1 s float32 mono
        try:
            while not self.anulowano:
                dane = self._proc_rb.stdout.read(rozmiar_bloku)
                if not dane:
                    break
                pelne = len(dane) - (len(dane) % 4)
                if pelne <= 0:
                    continue
                blok = np.frombuffer(dane[:pelne], dtype=np.float32).copy()
                t0 = self._nastepny_czas_wyj
                t1 = t0 + len(blok) / self.glos.CZESTOTLIWOSC
                self._nastepny_czas_wyj = t1
                with self.cond_wyj:
                    self.bufor_wyj.append((t0, t1, blok))
                    self.cond_wyj.notify_all()
            kod = self._proc_rb.wait()
            if kod != 0 and not self.anulowano:
                err = self._proc_rb.stderr.read().decode("utf-8", errors="replace").strip()
                self._ustaw_blad(RuntimeError(f"Filtr rubberband zakończył się błędem: {err[-200:]}"))
        except Exception as blad:
            if not self.anulowano:
                self._ustaw_blad(blad)

    # watek wyjscia live: trzyma bloki az AI przeanalizuje je z zakladka, naklada ton beep i wysyla do rury
    def _petla_wyjscia(self):
        plik = None
        try:
            _winapi.ConnectNamedPipe(self._uchwyt_rury, 0)
            self._klient_polaczony = True
            fd = msvcrt.open_osfhandle(self._uchwyt_rury, 0)
            self._uchwyt_rury = None
            plik = os.fdopen(fd, "wb")
            czestotliwosc = self.glos.CZESTOTLIWOSC
            # ile probek poszlo juz do rury (dzwiek i cisza razem) = chwila strumienia, do ktorej doszlismy
            poz = 0
            w_ciszy = False

            while True:
                cisza = 0
                with self.cond_wyj:
                    while not self.anulowano and self.blad is None:
                        # dzwiek z chwil, w ktore poszla juz cisza, przepada
                        while self.bufor_wyj and round(self.bufor_wyj[0][1] * czestotliwosc) <= poz:
                            t0, t1, _ = self.bufor_wyj.popleft()
                            self.pominiete_s += t1 - t0
                        if self.bufor_wyj:
                            t0, t1, _ = self.bufor_wyj[0]
                            if t1 <= self.przeanalizowane_do_s or self.ai_zakonczone:
                                break
                        elif self.wyjscie_koniec:
                            return
                        if self.tempo is not None and not self.ai_zakonczone:
                            cisza = self._ile_ciszy(poz)
                            if cisza > 0:
                                break
                        self.cond_wyj.wait(timeout=0.05)

                    if self.anulowano or self.blad is not None:
                        return
                    if cisza > 0:
                        t0 = t1 = blok = None
                    else:
                        t0, t1, blok = self.bufor_wyj.popleft()

                if cisza > 0:
                    if not w_ciszy:
                        w_ciszy = True
                        log.warning("Mowa: dzwiek nie nadaza za obrazem (od %.1f s strumienia), wysylamy cisze",
                                    poz / czestotliwosc)
                    plik.write(np.zeros(cisza, dtype=np.float32).tobytes())
                    plik.flush()
                    poz += cisza
                    self.cisza_s += cisza / czestotliwosc
                    continue
                if w_ciszy:
                    w_ciszy = False
                    log.info("Mowa: dzwiek wrocil (od %.1f s strumienia)", poz / czestotliwosc)

                with self.cond_wyj:
                    # po koncu analizy (koniec strumienia albo Stop) reszte oddajemy od razu
                    tempo = self.tempo if not self.ai_zakonczone else None
                    lokalne = [
                        {
                            "start_sec": p["start_sec"] - t0,
                            "end_sec": p["end_sec"] - t0,
                            "censor": p.get("censor", True),
                        }
                        # razem z krotkimi przerwami miedzy wyciszeniami (seria danych osobowych)
                        for p in self.glos.polacz_serie(self.surowe_przedzialy)
                        if p["end_sec"] > t0 and p["start_sec"] < t1
                    ]

                ocenzurowany = AudioCensorEngine.mute_pcm(
                    blok, lokalne, sample_rate=self.glos.CZESTOTLIWOSC, mode="beep"
                )
                # poczatek bloku, w ktory poszla juz cisza, pomijamy (reszta zostaje na swoim miejscu)
                za_duzo = poz - round(t0 * czestotliwosc)
                if za_duzo > 0:
                    ocenzurowany = ocenzurowany[za_duzo:]
                    t0 += za_duzo / czestotliwosc
                    self.pominiete_s += za_duzo / czestotliwosc
                if tempo is None:
                    plik.write(ocenzurowany.tobytes())
                    plik.flush()
                    poz += len(ocenzurowany)
                    continue
                # na zywo: po KAWALEK_WYJSCIA_S, kazdy o swojej porze
                tempo.gotowy(t0)
                krok = max(1, int(KAWALEK_WYJSCIA_S * self.glos.CZESTOTLIWOSC))
                for poczatek in range(0, len(ocenzurowany), krok):
                    if self.anulowano:
                        return
                    tempo.czekaj(t0 + poczatek / self.glos.CZESTOTLIWOSC, MAKS_CZEKANIE_OBRAZU_S)
                    kawalek = ocenzurowany[poczatek:poczatek + krok]
                    plik.write(kawalek.tobytes())
                    plik.flush()
                    poz += len(kawalek)
        except Exception as blad:
            if not self.anulowano:
                self._ustaw_blad(blad)
        finally:
            if plik is not None:
                try:
                    plik.close()
                except OSError:
                    pass
            elif self._uchwyt_rury is not None:
                try:
                    _winapi.CloseHandle(self._uchwyt_rury)
                except OSError:
                    pass
                self._uchwyt_rury = None

    def dokoncz(self):
        self.kolejka_ai.put(None)
        self._watek_ai.join()

        if self._kolejka_rb is not None:
            self._kolejka_rb.put(None)
            self._watek_rb_pisz.join()
            self._watek_rb_czytaj.join()

        if self._watek_wyj is not None:
            with self.cond_wyj:
                self.wyjscie_koniec = True
                self.cond_wyj.notify_all()
            self._watek_wyj.join()

        with self.lock:
            if self.blad is not None:
                raise self.blad
            przedzialy = self.glos.polacz_serie(self.surowe_przedzialy)
        if self.tempo is not None:
            log.info("Mowa: dzwiek na zywo z opoznieniem %.1f s (podnoszone %d razy)",
                     self.tempo.opoznienie_s, self.tempo.zwiekszenia)
            if self.cisza_s > 0:
                log.warning("Mowa: %.1f s ciszy zamiast dzwieku, ktory nie nadazyl za obrazem "
                            "(przepadlo %.1f s spoznionego dzwieku)", self.cisza_s, self.pominiete_s)

        if self.plik_wyniku:
            with open(self.plik_wyniku, "w", encoding="utf-8") as plik:
                json.dump({"przedzialy": przedzialy, "sekundy": self.lacznie_probek / self.glos.CZESTOTLIWOSC}, plik)
        if hasattr(self.silnik, "close"):
            self.silnik.close()
        return [], len(przedzialy)

    def zamknij(self):
        self.anulowano = True
        self.kolejka_ai.put(None)
        if self._kolejka_rb is not None:
            self._kolejka_rb.put(None)
        if self._proc_rb is not None and self._proc_rb.poll() is None:
            self._proc_rb.kill()
        if self._uchwyt_rury is not None and not self._klient_polaczony and self.rura_wyj_sciezka:
            try:
                with open(self.rura_wyj_sciezka, "rb"):
                    pass
            except OSError:
                pass
        with self.cond_wyj:
            self.wyjscie_koniec = True
            self.cond_wyj.notify_all()
        for watek in (self._watek_ai, self._watek_rb_pisz, self._watek_rb_czytaj, self._watek_wyj):
            if watek is not None and watek.is_alive():
                watek.join(timeout=2.0)
        if hasattr(self.silnik, "close"):
            self.silnik.close()


ROLE = {"twarze": Twarze, "tekst": Tekst, "mowa": Mowa}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rola", required=True, choices=list(ROLE))
    parser.add_argument("--id", required=True)
    parser.add_argument("--fps", type=float, default=30.0)
    parser.add_argument("--szerokosc", type=int, default=1920)
    parser.add_argument("--wysokosc", type=int, default=1080)
    parser.add_argument("--zdjecie", action="append")
    parser.add_argument("--wynik")
    parser.add_argument("--atrapy", default="")
    parser.add_argument("--gpu-id", type=int, default=None)
    parser.add_argument("--chunk-s", type=float, default=5.0)
    parser.add_argument("--watki-audio", type=int, default=None)
    parser.add_argument("--poltony", type=float, default=0.0)
    parser.add_argument("--opoznienie-s", type=float, default=6.0)
    parser.add_argument("--rura-audio-wyj", default=None)
    parser.add_argument("--na-zywo", action="store_true")
    argumenty = parser.parse_args()
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format=f"%(asctime)s [{argumenty.rola}] %(levelname)s %(message)s")

    polaczenie = w.Polaczenie(argumenty.id)
    klasa = ROLE[argumenty.rola]
    proces = None
    try:
        # najpierw model, dopiero potem zglaszamy sie brokerowi (strumien rusza, jak wszyscy sa gotowi)
        proces = klasa(argumenty, argumenty.szerokosc, argumenty.wysokosc)
        polaczenie.wyslij(w.wiadomosc(w.WIAD_REJESTRACJA, klasa.rola))
        while True:
            wiad = polaczenie.odbierz()
            if wiad is None or wiad.rodzaj == w.WIAD_ZAMKNIJ:
                break
            if wiad.rodzaj == w.WIAD_PRZETWORZ:
                for odp in proces.przetworz(polaczenie, wiad.miejsce, wiad.nr):
                    polaczenie.wyslij(odp)
            elif wiad.rodzaj == w.WIAD_OBRAZ:
                if hasattr(proces, "obraz"):
                    proces.obraz(wiad.nr)
            elif wiad.rodzaj == w.WIAD_DOKONCZ:
                odpowiedzi, statystyka = proces.dokoncz()
                for odp in odpowiedzi:
                    polaczenie.wyslij(odp)
                polaczenie.wyslij(w.wiadomosc(w.WIAD_DOKONCZONE, klasa.rola, dodatkowe1=statystyka))
    except Exception as blad:
        log.exception("Blad procesu")
        # te linijke czyta aplikacja i pokazuje jako opis bledu zadania
        print(f"BLAD: {blad}", file=sys.stderr, flush=True)
        try:
            polaczenie.wyslij(w.wiadomosc(w.WIAD_BLAD, klasa.rola))
        except OSError:
            pass
        sys.exit(1)
    finally:
        if proces is not None and hasattr(proces, "zamknij"):
            proces.zamknij()
        polaczenie.zamknij()


if __name__ == "__main__":
    main()
