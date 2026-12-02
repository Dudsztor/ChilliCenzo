# przebieg filmu: klatki (twarze, tekst) -> kodowanie, a rownolegle rozpoznawanie mowy -> dolaczenie dzwieku
# twarze: nasz model z face_censor_engine.py (sam wykrywa, sledzi, rozpoznaje reportera i rozmazuje)
# tekst: RapidOCR (tekst.py), glos: nasz model z audio_censor_engine.py + filtr ffmpeg (glos.py)

import logging
import threading
import time
import uuid
from pathlib import Path

from chillicenzo.potoki.audio import glos
from chillicenzo.potoki.ffmpeg import (
    ZapisFilmu, czytaj_klatki_w_tle, dolacz_dzwiek, odczytaj_film, przygotuj_dzwiek, w_tle,
)
from chillicenzo.potoki.wideo.tekst import (
    CO_ILE_KLATEK, MAKS_BOK, TekstWTle, kopia_do_tekstu, rozmaz_tekst,
)
from chillicenzo.potoki.wideo.twarze import ustaw_rozmiar_wykrywania

log = logging.getLogger(__name__)

# filmy z wieksza liczba klatek (np. 60 kl/s z telefonu) przetwarzamy i zapisujemy w 30 kl/s
# do cenzury to w zupelnosci wystarcza, a pracy jest o polowe mniej
MAKS_FPS = 30


# ile czasu zajmuje kazdy etap na klatke (do logow), etap -> sekundy razem
def opis_czasow(czasy, klatki):
    klatki = max(1, klatki)
    return ", ".join(f"{etap} {sekundy * 1000 / klatki:.0f} ms" for etap, sekundy in czasy.items())


# rozpoznawanie mowy w osobnym watku: Whisper liczy na procesorze, a w tym czasie
# karta graficzna zajmuje sie klatkami, wiec nie czekamy na jedno i drugie po kolei
# zaraz po rozpoznaniu w tym samym watku przygotowujemy dzwiek z filtrem (plik_dzwieku),
# zeby na koncu zostalo tylko dolaczenie gotowego dzwieku (bylo ok. 1,5 s po klatkach, teraz ok. 0,1 s)
class RozpoznawanieMowy(threading.Thread):
    def __init__(self, silnik_audio, sciezka_filmu, plik_dzwieku=None, poltony=0):
        super().__init__(name="rozpoznawanie-mowy", daemon=True)
        self.silnik_audio = silnik_audio
        self.sciezka_filmu = sciezka_filmu
        self.plik_dzwieku = plik_dzwieku
        self.poltony = poltony
        self.przedzialy = []
        self.dzwiek_gotowy = False  # czy plik_dzwieku jest gotowy (False tez, jak film nie ma dzwieku)
        self.blad = None

    def run(self):
        try:
            self.przedzialy = glos.znajdz_dane_osobowe(self.silnik_audio, self.sciezka_filmu)
            if self.plik_dzwieku is not None:
                filtr = glos.filtr_dzwieku(self.przedzialy, self.poltony)
                self.dzwiek_gotowy = przygotuj_dzwiek(self.sciezka_filmu, self.plik_dzwieku, filtr)
        except Exception as blad:
            # blad przekazujemy dalej dopiero w glownym watku (po klatkach)
            self.blad = blad


# cale przetwarzanie filmu
# silnik = model twarzy (FaceCensorEngine albo atrapa z process_frame i reset_stream)
# wektor_reportera = wektor cech osoby, ktorej nie rozmazujemy (zera = rozmazujemy wszystkich)
# detektor_tekstu = RapidOCR albo atrapa, silnik_audio = AudioCensorEngine albo atrapa
# postep = funkcja wywolywana z procentem (0-100), np. do paska w oknie
# sciezka_dzwieku = osobny plik MP3: obraz bierzemy z filmu, a dzwiek z MP3 (None = dzwiek z filmu)
# zwraca slownik ze statystykami
def przetworz_film(wejscie, wyjscie, ustawienia, silnik, wektor_reportera, postep=None,
                   detektor_tekstu=None, silnik_audio=None, sciezka_dzwieku=None):
    info = odczytaj_film(wejscie)
    # skad bierzemy dzwiek; przy osobnym MP3 przycinamy wynik do dlugosci obrazu
    zrodlo_dzwieku = wejscie
    dlugosc = None
    if sciezka_dzwieku is not None:
        zrodlo_dzwieku = sciezka_dzwieku
        dlugosc = info["dlugosc"]
    szer = info["szerokosc"]
    wys = info["wysokosc"]
    wyjscie = Path(wyjscie)

    # wiecej niz 30 kl/s -> ffmpeg wyrzuca nadmiarowe klatki juz przy czytaniu
    fps = info["fps"]
    zmniejsz_fps = None
    if fps > MAKS_FPS + 0.5:
        zmniejsz_fps = MAKS_FPS
        fps = MAKS_FPS
    wszystkie_klatki = max(1, int(info["dlugosc"] * fps))
    log.info("Film %dx%d, %.2f kl/s (przetwarzamy %.2f), ok. %d klatek, dzwiek: %s%s", szer, wys, info["fps"], fps,
             wszystkie_klatki, "tak" if ustawienia.moduluj_glos else "bez zmian",
             " (z osobnego MP3)" if sciezka_dzwieku is not None else "")

    # --- dzwiek: rozpoznawanie mowy rusza od razu, rownolegle z klatkami ---
    mowa = None
    plik_dzwieku = None
    if ustawienia.moduluj_glos:
        plik_dzwieku = wyjscie.with_name(wyjscie.stem + "_dzwiek.mp3")
        mowa = RozpoznawanieMowy(silnik_audio, zrodlo_dzwieku, plik_dzwieku, ustawienia.przesuniecie_poltonow)
        mowa.start()
        # obraz zapisujemy najpierw bez dzwieku, bo filtr (wyciszenia) bedzie znany dopiero po rozpoznaniu mowy
        plik_obrazu = wyjscie.with_name(wyjscie.stem + "_obraz" + wyjscie.suffix)
        zapis = ZapisFilmu(plik_obrazu, szer, wys, fps, None, ustawienia.rozdzielczosc_wyjscia)
    else:
        plik_obrazu = None
        zapis = ZapisFilmu(wyjscie, szer, wys, fps, zrodlo_dzwieku, ustawienia.rozdzielczosc_wyjscia,
                           dlugosc=dlugosc)

    # --- obraz ---
    # kazdy film to osobny strumien w modelu twarzy, zeby tory z roznych filmow sie nie mieszaly
    strumien = uuid.uuid4().hex
    if ustawienia.rozmazuj_twarze:
        ustaw_rozmiar_wykrywania(silnik, szer, wys)
    tekst = None
    if ustawienia.rozmazuj_tekst:
        tekst = TekstWTle(detektor_tekstu)

    # czas kazdego etapu, zeby w logach bylo widac, co spowalnia
    # odczyt i twarze licza sie w watku twarzy, reszta w glownym:
    # czekanie = ile glowny watek czekal na klatki z watku twarzy,
    # tekst = ile czekal na wykrywanie tekstu (samo wykrywanie idzie w jeszcze innym watku)
    czasy = {"odczyt": 0.0, "twarze": 0.0, "czekanie": 0.0, "tekst": 0.0, "zapis": 0.0}
    start = time.perf_counter()
    stan = {"zapisane": 0, "klatki_z_tekstem": 0, "ostatni_log": -1, "ostatni_procent": -1}
    rozmazane_tory = set()
    nr_klatki = 0

    # rozmycie tekstu i zapis klatek, ktore sa juz gotowe (zawsze w kolejnosci)
    def zapisz_gotowe(gotowe):
        for _, gotowa, ramki in gotowe:
            for ramka in ramki:
                rozmaz_tekst(gotowa, ramka)
            if ramki:
                stan["klatki_z_tekstem"] += 1
            zapis.zapisz(gotowa)
            stan["zapisane"] += 1
            zapisane = stan["zapisane"]

            # co 10% wpis do logow: szybkosc, ile zostalo i co ile trwa
            dziesiatka = zapisane * 10 // wszystkie_klatki
            if dziesiatka != stan["ostatni_log"]:
                stan["ostatni_log"] = dziesiatka
                szybkosc = zapisane / max(time.perf_counter() - start, 0.001)
                zostalo = max(0, wszystkie_klatki - zapisane) / max(szybkosc, 0.001)
                log.info("Klatki %d/%d (%d%%), %.1f kl/s, zostalo ok. %.0f s | %s", zapisane, wszystkie_klatki,
                         dziesiatka * 10, szybkosc, zostalo, opis_czasow(czasy, zapisane))

            # postep zglaszamy tylko jak zmieni sie procent, zeby nie zasypac okna
            procent = min(98, zapisane * 100 // wszystkie_klatki)
            if postep is not None and procent != stan["ostatni_procent"]:
                postep(procent)
                stan["ostatni_procent"] = procent

    # twarze liczymy w osobnym watku: kiedy watek twarzy liczy klatke, glowny w tym samym czasie
    # rozmazuje tekst i oddaje do zapisu poprzednie (przy 4K to bylo ok. 10 ms na klatke po kolei)
    # zwraca (klatka z rozmytymi twarzami, klatka do szukania tekstu, skala)
    def klatki_z_twarzami():
        klatki = czytaj_klatki_w_tle(wejscie, szer, wys, zmniejsz_fps)
        try:
            chwila = time.perf_counter()
            for nr, klatka in enumerate(klatki):
                teraz = time.perf_counter()
                czasy["odczyt"] += teraz - chwila
                chwila = teraz

                # tekst szukamy na klatce bez rozmytych twarzy (rozmycie mogloby wygladac jak napis),
                # a twarze rozmazujemy w miejscu, wiec do wykrywania tekstu idzie kopia
                # (przy duzych filmach, np. 4K, od razu zmniejszona)
                oryginal = klatka
                skala = 1.0
                if tekst is not None and nr % CO_ILE_KLATEK == 0:
                    if ustawienia.rozmazuj_twarze or max(szer, wys) > MAKS_BOK:
                        oryginal, skala = kopia_do_tekstu(klatka)

                if ustawienia.rozmazuj_twarze:
                    # apply_blur=True = model rozmazuje twarze od razu na tej klatce
                    # (blokade karty bierze sam model w srodku, patrz wykrywanie_z_blokada w twarze.py)
                    twarze = silnik.process_frame(
                        klatka, wektor_reportera, stream_id=strumien, fps=fps, apply_blur=True,
                    )
                    for twarz in twarze:
                        if twarz["censor"]:
                            rozmazane_tory.add(twarz["track_id"])
                czasy["twarze"] += time.perf_counter() - chwila

                yield klatka, oryginal, skala
                chwila = time.perf_counter()
        finally:
            klatki.close()

    # mala kolejka, bo klatka 4K to 25 MB, a klatki czekaja juz w kolejkach odczytu, tekstu i zapisu
    klatki = w_tle(klatki_z_twarzami(), "twarze", rozmiar_kolejki=4)
    try:
        chwila = time.perf_counter()
        for klatka, oryginal, skala in klatki:
            teraz = time.perf_counter()
            czasy["czekanie"] += teraz - chwila
            chwila = teraz

            # klatka idzie do kolejki tekstu, a wraca, jak znane sa ramki (kilka klatek pozniej)
            if tekst is not None:
                gotowe = tekst.dodaj(nr_klatki, klatka, oryginal, skala)
            else:
                gotowe = [(nr_klatki, klatka, [])]
            teraz = time.perf_counter()
            czasy["tekst"] += teraz - chwila
            chwila = teraz

            zapisz_gotowe(gotowe)
            nr_klatki += 1
            teraz = time.perf_counter()
            czasy["zapis"] += teraz - chwila
            chwila = teraz

        # ostatnie klatki czekajace na tekst
        if tekst is not None:
            zapisz_gotowe(tekst.zakoncz())
    except BaseException:
        # cokolwiek sie stalo, nie zostawiamy dzialajacego ffmpeg ani polowy obrazu
        zapis.przerwij()
        if plik_obrazu is not None:
            plik_obrazu.unlink(missing_ok=True)
        # watek mowy moze jeszcze zapisywac dzwiek, czekamy na niego i usuwamy plik
        if mowa is not None:
            mowa.join()
            plik_dzwieku.unlink(missing_ok=True)
        raise
    finally:
        # najpierw konczymy watek twarzy, potem model moze zapomniec tory tego filmu
        klatki.close()
        if tekst is not None:
            tekst.zamknij()
        if silnik is not None:
            silnik.reset_stream(strumien)

    chwila = time.perf_counter()
    zapis.zakoncz()
    czasy["zapis"] += time.perf_counter() - chwila
    if tekst is not None and tekst.ile_wykryc:
        log.info("Tekst: %d wykryc, srednio wykrywanie %.0f ms, odczyt %.0f ms (w dwoch osobnych watkach)",
                 tekst.ile_wykryc, tekst.czas_wykrywania * 1000 / tekst.ile_wykryc,
                 tekst.czas_odczytu * 1000 / tekst.ile_wykryc)
    log.info("Obraz gotowy: %d klatek w %.0f s | srednio na klatke: %s", nr_klatki, time.perf_counter() - start,
             opis_czasow(czasy, nr_klatki))

    # --- dzwiek: czekamy na rozpoznanie mowy i dzwiek z filtrem (zwykle juz gotowe) i dolaczamy go ---
    przedzialy = []
    if mowa is not None:
        try:
            if mowa.is_alive():
                log.info("Czekam na koniec rozpoznawania mowy...")
            chwila = time.perf_counter()
            mowa.join()
            if mowa.blad is not None:
                raise mowa.blad
            przedzialy = mowa.przedzialy
            if mowa.dzwiek_gotowy:
                dolacz_dzwiek(plik_obrazu, plik_dzwieku, wyjscie, kopiuj=True, dlugosc=dlugosc)
            else:
                # film bez dzwieku: sam obraz
                dolacz_dzwiek(plik_obrazu, zrodlo_dzwieku, wyjscie)
            log.info("Dzwiek dolaczony po %.1f s czekania i laczenia", time.perf_counter() - chwila)
        finally:
            plik_obrazu.unlink(missing_ok=True)
            plik_dzwieku.unlink(missing_ok=True)

    if postep is not None:
        postep(100)

    return {
        "klatki": nr_klatki,
        "zamaskowane_twarze": len(rozmazane_tory),
        "klatki_z_tekstem": stan["klatki_z_tekstem"],
        "wyciszenia": len(przedzialy),
        # ile slow zostalo wyciszonych (do statystyk)
        "usuniete_slowa": sum(p.get("slowa", 0) for p in przedzialy),
        # co i kiedy zostalo wyciszone, np. "PHONE 12.3-14.1 s" (do podgladu w zakladce akceptacji)
        # samego tekstu nie zapisujemy, bo to sa wlasnie dane osobowe
        "wyciszone": [f"{p['entity_type']} {p['start_sec']:.1f}-{p['end_sec']:.1f} s" for p in przedzialy],
    }
