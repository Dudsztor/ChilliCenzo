# proces z modelem dla brokera: twarze, tekst albo mowa (kazdy w osobnym procesie, wiec licza naraz)
# klatki czyta prosto z pamieci wspolnej, a brokerowi odsyla tylko ramki do zamazania
# sam niczego nie zamazuje (robi to cenzor w C, dopiero jak twarze i tekst oddadza ramki tej samej klatki)
#
# python -m chillicenzo.potoki.broker.pracownik --rola twarze|tekst|mowa --id ID [--fps F]
#        [--zdjecie plik ...] [--wynik plik.json] [--atrapy tak|blad]
# --atrapy = proste atrapy modeli zamiast prawdziwych (do testow, tak jak w testy/test_potok_wideo.py)

import argparse
import json
import logging
import sys
import time
import uuid

import cv2
import numpy as np

from chillicenzo.potoki.broker import wspolne as w

log = logging.getLogger("pracownik")

# na ile kratek dzielimy krotszy bok twarzy (tak jak twarze.KRATKI_TWARZY)
KRATKI_TWARZY = 8


# ---------- atrapy (do testow) ----------

# zawsze widzi jedna twarz
class AtrapaTwarzy:
    def process_frame(self, frame, target_embedding, stream_id="default", fps=30.0, apply_blur=False):
        return [{"track_id": 1, "bbox": [100, 80, 160, 140], "censor": True}]

    def reset_stream(self, stream_id="default"):
        pass


# zawsze widzi jeden napis w lewym gornym rogu
class AtrapaTekstu:
    def znajdz(self, klatka):
        return [[[10, 10], [60, 10], [60, 30], [10, 30]]]

    def odczytaj(self, klatka, lista_rogow, obroc=False):
        return [("KR 4X921", 0.99) for _ in lista_rogow]


# zawsze "slyszy" ten sam tekst z numerem telefonu
class AtrapaMowy:
    def __init__(self):
        from chillicenzo.potoki.audio.pii_detector import PIISpan

        class AtrapaPII:
            def detect(self, slowa):
                return [PIISpan("PHONE", "600 123 456", 0.2, 0.5)]

        self._pii = AtrapaPII()

    def _transcribe_pcm(self, probki, przesuniecie):
        from chillicenzo.potoki.audio.pii_detector import WordToken

        tekst = "mój 0.0 numer 0.1 600 0.2 123 0.3 456 0.4".split()
        return [WordToken(tekst[i], float(tekst[i + 1]), float(tekst[i + 1]) + 0.1) for i in range(0, len(tekst), 2)]


# ---------- twarze ----------

class Twarze:
    rola = w.ROLA_TWARZE

    def __init__(self, argumenty, szerokosc, wysokosc):
        from chillicenzo.potoki.wideo import twarze

        self.fps = argumenty.fps
        self.strumien = uuid.uuid4().hex
        self.rozmazane_tory = set()
        if argumenty.atrapy == "blad":
            raise twarze.BrakDetektora("brak modelu")
        if argumenty.atrapy:
            self.silnik = AtrapaTwarzy()
            self.wektor = None
            return
        start = time.time()
        self.silnik = twarze.zrob_silnik()
        self.wektor = twarze.wektor_reportera(self.silnik, argumenty.zdjecie or [])
        twarze.ustaw_rozmiar_wykrywania(self.silnik, szerokosc, wysokosc)
        # pierwsze wykrywanie w nowym rozmiarze kompiluje model na karcie (ok. 2 s), robimy to przed startem
        pusta = np.zeros((wysokosc, szerokosc, 3), np.uint8)
        self.silnik.det_model.detect(pusta, max_num=0, metric="default")
        self.silnik.rec_model.get_feat([np.zeros((112, 112, 3), np.uint8)])
        log.info("Model twarzy gotowy w %.1f s", time.time() - start)

    # klatka -> lista wiadomosci WYNIK (dla twarzy zawsze jedna, od razu)
    def przetworz(self, polaczenie, miejsce, nr):
        start = time.perf_counter()
        klatka = cv2.cvtColor(polaczenie.klatka_yuv(miejsce), cv2.COLOR_YUV2BGR_I420)
        ramki = []
        for twarz in self.silnik.process_frame(klatka, self.wektor, stream_id=self.strumien, fps=self.fps,
                                               apply_blur=False):
            if not twarz["censor"]:
                continue
            self.rozmazane_tory.add(twarz["track_id"])
            x1, y1, x2, y2 = twarz["bbox"]
            kratka = max(1, min(x2 - x1, y2 - y1) // KRATKI_TWARZY)
            ramki.append((x1, y1, x2, y2, kratka, 0))
        wynik = w.wiadomosc(w.WIAD_WYNIK, self.rola, miejsce, nr, int((time.perf_counter() - start) * 1e6))
        w.dodaj_ramki(wynik, ramki)
        return [wynik]

    def dokoncz(self):
        self.silnik.reset_stream(self.strumien)
        return [], len(self.rozmazane_tory)


# ---------- tekst ----------

class Tekst:
    rola = w.ROLA_TEKST

    def __init__(self, argumenty, szerokosc, wysokosc):
        from chillicenzo.potoki.wideo import tekst

        self.tekst = tekst
        start = time.time()
        if argumenty.atrapy:
            detektor = AtrapaTekstu()
        else:
            detektor = tekst.zrob_detektor_tekstu()
            # rozgrzanie modelu w rozmiarze tego filmu (patrz Twarze)
            pusta = np.zeros((wysokosc, szerokosc, 3), np.uint8)
            if max(szerokosc, wysokosc) > tekst.MAKS_BOK:
                pusta, _ = tekst.kopia_do_tekstu(pusta)
            detektor.znajdz(pusta)
            log.info("Detektor tekstu gotowy w %.1f s", time.time() - start)
        self.w_tle = tekst.TekstWTle(detektor)
        self.miejsca = {}  # nr klatki -> miejsce w pamieci (klatka czeka na ramki z nastepnych wykryc)

    # klatki wracaja z opoznieniem (kilka klatek), wiec jedna klatka moze dac kilka wynikow albo zaden
    def przetworz(self, polaczenie, miejsce, nr):
        start = time.perf_counter()
        self.miejsca[nr] = miejsce
        oryginal = None
        skala = 1.0
        # tekst szukamy co kilka klatek, tylko te zamieniamy na BGR
        if nr % self.tekst.CO_ILE_KLATEK == 0:
            oryginal = cv2.cvtColor(polaczenie.klatka_yuv(miejsce), cv2.COLOR_YUV2BGR_I420)
            if max(oryginal.shape[:2]) > self.tekst.MAKS_BOK:
                oryginal, skala = self.tekst.kopia_do_tekstu(oryginal)
        gotowe = self.w_tle.dodaj(nr, None, oryginal, skala)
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
        return self.wyniki(gotowe), 0


# ---------- mowa ----------

class Mowa:
    rola = w.ROLA_AUDIO

    def __init__(self, argumenty, szerokosc, wysokosc):
        from chillicenzo.potoki.audio import glos

        self.glos = glos
        self.plik_wyniku = argumenty.wynik
        self.kawalki = {}
        if argumenty.atrapy:
            self.silnik = AtrapaMowy()
        else:
            self.silnik = glos.zrob_silnik_audio()

    # kawalek dzwieku ze strumienia: tylko kopiujemy, Whisper liczy na koncu (na calym nagraniu jest dokladniejszy)
    def przetworz(self, polaczenie, miejsce, nr):
        self.kawalki[nr] = polaczenie.dzwiek(miejsce)
        return [w.wiadomosc(w.WIAD_ZROBIONE, self.rola, miejsce, nr)]

    def dokoncz(self):
        probki = np.zeros(0, np.float32)
        if self.kawalki:
            probki = np.concatenate([self.kawalki[nr] for nr in sorted(self.kawalki)]).astype(np.float32) / 32768
        przedzialy = self.glos.znajdz_w_probkach(self.silnik, probki)
        with open(self.plik_wyniku, "w", encoding="utf-8") as plik:
            json.dump({"przedzialy": przedzialy, "sekundy": len(probki) / self.glos.CZESTOTLIWOSC}, plik)
        return [], len(przedzialy)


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
    argumenty = parser.parse_args()
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format=f"%(asctime)s [{argumenty.rola}] %(levelname)s %(message)s")

    polaczenie = w.Polaczenie(argumenty.id)
    klasa = ROLE[argumenty.rola]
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
        polaczenie.zamknij()


if __name__ == "__main__":
    main()
