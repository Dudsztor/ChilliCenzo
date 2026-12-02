# menedzer zadan: tworzenie zadania i przeprowadzenie go przez statusy
# OCZEKUJE -> PRZETWARZANIE -> DO_AKCEPTACJI (diagram sekwencji w DIW, kroki 2-18)

import logging
import threading
import time
import uuid
from dataclasses import asdict
from pathlib import Path

import numpy as np

from chillicenzo.dane import magazyn
from chillicenzo.kontrakty import (
    STATUS_DO_AKCEPTACJI, STATUS_OCZEKUJE, STATUS_ODRZUCONY, STATUS_PRZETWARZANIE, STATUS_ZAAKCEPTOWANY,
)
from chillicenzo.potoki.audio import glos
from chillicenzo.potoki.wideo import tekst, twarze
from chillicenzo.potoki.wideo.przebieg import przetworz_film

log = logging.getLogger(__name__)

# modele wczytujemy tylko raz, bo trwa to kilka sekund
# blokada, zeby wczytywanie w tle po zalogowaniu i zadanie nie wczytywaly tego samego modelu dwa razy
blokada_modeli = threading.Lock()
silnik = None
detektor_tekstu = None
silnik_audio = None


# zwraca model twarzy, w testach podmieniamy na atrape
def wez_silnik():
    global silnik
    with blokada_modeli:
        if silnik is None:
            log.info("Wczytywanie: model twarzy...")
            start = time.time()
            silnik = twarze.zrob_silnik()
            log.info("Wczytano: model twarzy w %.1f s", time.time() - start)
    return silnik


# zwraca detektor tekstu (RapidOCR)
def wez_detektor_tekstu():
    global detektor_tekstu
    with blokada_modeli:
        if detektor_tekstu is None:
            log.info("Wczytywanie: detektor tekstu...")
            start = time.time()
            detektor_tekstu = tekst.zrob_detektor_tekstu()
            log.info("Wczytano: detektor tekstu w %.1f s", time.time() - start)
    return detektor_tekstu


# zwraca model mowy (Whisper + dane osobowe)
def wez_silnik_audio():
    global silnik_audio
    with blokada_modeli:
        if silnik_audio is None:
            log.info("Wczytywanie: model mowy...")
            start = time.time()
            silnik_audio = glos.zrob_silnik_audio()
            log.info("Wczytano: model mowy w %.1f s", time.time() - start)
    return silnik_audio


# wczytanie wszystkich modeli z gory (w tle zaraz po zalogowaniu), zeby pierwsze zadanie nie czekalo
# bledy tylko zapisujemy w logach, uzytkownik zobaczy je dopiero przy zadaniu, ktore uzywa danego modelu
def wczytaj_modele():
    log.info("Wczytywanie modeli w tle...")
    start = time.time()
    for funkcja in [wez_silnik, wez_detektor_tekstu, wez_silnik_audio]:
        try:
            funkcja()
        except Exception:
            log.exception("Nie udalo sie wczytac modelu z gory")
    log.info("Modele w tle wczytane w %.1f s", time.time() - start)
    rozgrzej_modele()


# typowe rozmiary filmow, dla ktorych rozgrzewamy modele (poziome 4K, 1080p, 720p, 576p i pionowy z telefonu)
ROZMIARY_DO_ROZGRZANIA = [(3840, 2160), (1920, 1080), (1280, 720), (1024, 576), (1080, 1920)]


# DirectML przy pierwszym uzyciu modelu z nowym rozmiarem obrazu kompiluje go od nowa (ok. 2 s),
# wiec robimy to w tle po zalogowaniu na pustych klatkach typowych rozmiarow, a nie w trakcie filmu
def rozgrzej_modele():
    start = time.time()
    for szer, wys in ROZMIARY_DO_ROZGRZANIA:
        pusta = np.zeros((wys, szer, 3), np.uint8)
        try:
            if silnik is not None:
                twarze.ustaw_rozmiar_wykrywania(silnik, szer, wys)
                silnik.det_model.detect(pusta, max_num=0, metric="default")
            if detektor_tekstu is not None:
                detektor_tekstu.znajdz(pusta)
        except Exception:
            log.exception("Nie udalo sie rozgrzac modeli dla %dx%d", szer, wys)
    # rozpoznawanie twarzy (zawsze jedna twarz 112x112)
    try:
        if silnik is not None:
            silnik.rec_model.get_feat([np.zeros((112, 112, 3), np.uint8)])
    except Exception:
        log.exception("Nie udalo sie rozgrzac rozpoznawania twarzy")
    log.info("Modele rozgrzane w %.1f s", time.time() - start)


# nowe zadanie: sprawdza i wgrywa film, zapisuje ustawienia (krok 2-7)
# sciezka_mp3 = osobny dzwiek (obraz z filmu, dzwiek z MP3), None = dzwiek z filmu
def utworz_zadanie(sciezka, ustawienia, folder=magazyn.FOLDER_MAGAZYNU, sciezka_mp3=None):
    # MP3 sprawdzamy przed wgraniem filmu, zeby przy zlym pliku nie zostal sam film
    if sciezka_mp3:
        magazyn.sprawdz_dzwiek(sciezka_mp3)
    film = magazyn.wgraj_film(sciezka, folder)
    return ustaw_zadanie(film, ustawienia, folder, sciezka_mp3)


# zadanie z filmu, ktory juz jest w magazynie: zapisujemy nowe ustawienia i osobny dzwiek
def ustaw_zadanie(film, ustawienia, folder=magazyn.FOLDER_MAGAZYNU, sciezka_mp3=None):
    if film.get("oryginal_usuniety"):
        raise magazyn.BladMagazynu("Oryginał tego filmu został już usunięty (retencja).")
    magazyn.ustaw_dzwiek(film["plik"], sciezka_mp3, folder)
    return magazyn.zmien_film(film["plik"], folder, ustawienia=asdict(ustawienia))


# przetworzenie zadania (krok 8-17), postep = funkcja z procentem
def przetworz_zadanie(film, ustawienia, postep=None, folder=magazyn.FOLDER_MAGAZYNU):
    folder = Path(folder)
    plik = film["plik"]

    # przy ponownym przetwarzaniu (np. po odrzuceniu) stary wynik juz nie jest potrzebny
    if film.get("wynik"):
        (folder / film["wynik"]).unlink(missing_ok=True)
    magazyn.zmien_film(plik, folder, status=STATUS_PRZETWARZANIE, blad="", wynik="")
    start = time.time()
    nazwa_wyniku = uuid.uuid4().hex + "." + ustawienia.format_wyjscia
    # wynik powstaje najpierw jawnie w folderze tymczasowym, potem go szyfrujemy do magazynu
    jawny_wynik = folder / magazyn.FOLDER_TYMCZASOWY / nazwa_wyniku
    # jawne kopie oryginalu, MP3 i zdjec reportera (usuwamy je na koncu, tez po bledzie)
    kopie = []
    # w logach tylko wewnetrzna nazwa pliku i parametry, bez nazwy z dysku uzytkownika
    log.info("Zadanie %s: start (%s s, %s), twarze=%s, tekst=%s, glos=%s (%+.1f poltonu), reporter: %d zdjec",
             plik, film.get("dlugosc"), film.get("rozdzielczosc"), ustawienia.rozmazuj_twarze,
             ustawienia.rozmazuj_tekst, ustawienia.moduluj_glos, ustawienia.przesuniecie_poltonow,
             len(ustawienia.zdjecia_reportera))

    try:
        # ffmpeg i modele potrzebuja zwyklych plikow, wiec odszyfrowujemy kopie
        kopia_filmu = magazyn.odszyfruj_kopie(plik, folder)
        kopie.append(kopia_filmu)
        kopia_dzwieku = None
        if film.get("dzwiek"):
            kopia_dzwieku = magazyn.odszyfruj_kopie(film["dzwiek"], folder)
            kopie.append(kopia_dzwieku)

        model = None
        wektor = None
        if ustawienia.rozmazuj_twarze:
            model = wez_silnik()
            czas = time.time()
            zdjecia = []
            for zdjecie in ustawienia.zdjecia_reportera:
                kopia, czy_kopia = magazyn.odszyfruj_sciezke(zdjecie, folder)
                zdjecia.append(kopia)
                if czy_kopia:
                    kopie.append(kopia)
            wektor = twarze.wektor_reportera(model, zdjecia)
            log.info("Wektor reportera policzony w %.1f s", time.time() - czas)

        detektor = None
        if ustawienia.rozmazuj_tekst:
            detektor = wez_detektor_tekstu()
        audio = None
        if ustawienia.moduluj_glos:
            audio = wez_silnik_audio()

        statystyki = przetworz_film(kopia_filmu, jawny_wynik, ustawienia, model, wektor, postep,
                                    detektor, audio, kopia_dzwieku)
        magazyn.zaszyfruj_wynik(jawny_wynik, nazwa_wyniku, folder)
    except Exception as blad:
        log.exception("Zadanie %s: blad po %.0f s", plik, time.time() - start)
        # zadanie wraca do kolejki z opisem bledu, zeby mozna bylo sprobowac jeszcze raz
        # niedokonczony wynik usuwamy
        magazyn.usun_kopie(jawny_wynik)
        (folder / nazwa_wyniku).unlink(missing_ok=True)
        magazyn.zmien_film(plik, folder, status=STATUS_OCZEKUJE, blad=str(blad))
        raise
    finally:
        for kopia in kopie:
            magazyn.usun_kopie(kopia)

    czas_przetwarzania = time.time() - start
    log.info("Zadanie %s: gotowe w %.0f s, twarze: %d, klatki z tekstem: %d, wyciszenia: %d, slowa: %d",
             plik, czas_przetwarzania, statystyki["zamaskowane_twarze"], statystyki["klatki_z_tekstem"],
             statystyki["wyciszenia"], statystyki["usuniete_slowa"])
    return magazyn.zmien_film(
        plik, folder,
        status=STATUS_DO_AKCEPTACJI,
        wynik=nazwa_wyniku,
        twarze=statystyki["zamaskowane_twarze"],
        klatki_z_tekstem=statystyki["klatki_z_tekstem"],
        wyciszenia=statystyki["wyciszenia"],
        wyciszone=statystyki["wyciszone"],
        usuniete_slowa=statystyki["usuniete_slowa"],
        klatki=statystyki["klatki"],
        czas_przetwarzania=round(czas_przetwarzania),
        # dokladny czas do statystyk wydajnosci (zaokraglony bylby 0 s dla krotkich filmow)
        czas_przetwarzania_dokladny=round(czas_przetwarzania, 2),
        rozmiar_wyniku=(folder / nazwa_wyniku).stat().st_size,
        przetworzono=time.time(),
    )


# ---------- statystyki ----------

# podsumowanie wszystkich filmow (dla zakladki "Statystyki")
# przetworzony = ma wynik (czeka na akceptacje albo jest zaakceptowany)
def statystyki(filmy):
    wynik = {
        "filmy": len(filmy),
        "przetworzone": 0,
        "zaakceptowane": 0,
        "odrzucone": 0,
        "usuniete_slowa": 0,
        "wyciszenia": 0,
        "twarze": 0,
        "klatki_z_tekstem": 0,
        "klatki": 0,
        "sekundy_filmu": 0,
        "sekundy_przetwarzania": 0.0,
        "bajty_wejscia": 0,
        "bajty_wyniku": 0,
    }
    for film in filmy:
        if film.get("status") == STATUS_ZAAKCEPTOWANY:
            wynik["zaakceptowane"] += 1
        if film.get("status") == STATUS_ODRZUCONY:
            wynik["odrzucone"] += 1
        if not film.get("wynik"):
            continue
        wynik["przetworzone"] += 1
        wynik["usuniete_slowa"] += film.get("usuniete_slowa", 0)
        wynik["wyciszenia"] += film.get("wyciszenia", 0)
        wynik["twarze"] += film.get("twarze", 0)
        wynik["klatki_z_tekstem"] += film.get("klatki_z_tekstem", 0)
        wynik["klatki"] += film.get("klatki", 0)
        wynik["sekundy_filmu"] += film.get("dlugosc", 0)
        wynik["sekundy_przetwarzania"] += film.get("czas_przetwarzania_dokladny", film.get("czas_przetwarzania", 0))
        wynik["bajty_wejscia"] += film.get("rozmiar", 0)
        wynik["bajty_wyniku"] += film.get("rozmiar_wyniku", 0)

    # wydajnosc: ile sekund filmu na sekunde pracy, ile klatek i ile MB oryginalu na sekunde
    czas = wynik["sekundy_przetwarzania"]
    if czas > 0:
        wynik["szybkosc"] = wynik["sekundy_filmu"] / czas
        wynik["klatki_na_sekunde"] = wynik["klatki"] / czas
        wynik["mb_na_sekunde"] = wynik["bajty_wejscia"] / 1024 / 1024 / czas
    else:
        wynik["szybkosc"] = 0.0
        wynik["klatki_na_sekunde"] = 0.0
        wynik["mb_na_sekunde"] = 0.0
    return wynik


# decyzja zatwierdzajacego (krok 20 i 24): zaakceptowany = mozna pobrac, odrzucony = mozna przetworzyc jeszcze raz
def zdecyduj(film, zaakceptowany, kto, folder=magazyn.FOLDER_MAGAZYNU):
    if film.get("status") != STATUS_DO_AKCEPTACJI:
        raise magazyn.BladMagazynu("Ten film nie czeka na akceptację.")
    if zaakceptowany:
        status = STATUS_ZAAKCEPTOWANY
    else:
        status = STATUS_ODRZUCONY
    return magazyn.zmien_film(film["plik"], folder, status=status, decyzja=kto)
