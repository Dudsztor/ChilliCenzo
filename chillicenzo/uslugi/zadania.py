# menedzer zadan: tworzenie zadania i przeprowadzenie go przez statusy
# OCZEKUJE -> PRZETWARZANIE -> DO_AKCEPTACJI (diagram sekwencji w DIW, kroki 2-18)

import contextlib
import logging
import threading
import time
import uuid
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from chillicenzo.dane import magazyn
from chillicenzo.kontrakty import (
    ROLA_ADMIN, STATUS_DO_AKCEPTACJI, STATUS_NA_ZYWO, STATUS_OCZEKUJE, STATUS_ODRZUCONY,
    STATUS_ZAAKCEPTOWANY, STATUS_ZAKONCZONY, TYP_STRUMIEN, BrakUprawnien,
)
from chillicenzo.logi import ukryj_haslo
from chillicenzo.potoki import serwer_rtsp
from chillicenzo.potoki.broker.uruchom import Zatrzymano, przetworz_film

log = logging.getLogger(__name__)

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
    # slownik z okna mogl sie zestarzec (retencja w miedzyczasie), wiec sprawdzamy aktualny wpis
    if film.get("oryginal_usuniety") or magazyn.wez_film(film["plik"], folder).get("oryginal_usuniety"):
        raise magazyn.BladMagazynu("Oryginał tego filmu został już usunięty (retencja).")
    magazyn.ustaw_dzwiek(film["plik"], sciezka_mp3, folder)
    return magazyn.zmien_film(film["plik"], folder, ustawienia=asdict(ustawienia))


# zdjecia reportera jako jawne kopie (wektor cech liczy z nich proces twarzy), dopisuje je do listy kopie
def kopie_zdjec_reportera(ustawienia, folder, kopie):
    zdjecia = []
    if ustawienia.rozmazuj_twarze:
        for zdjecie in ustawienia.zdjecia_reportera:
            kopia, czy_kopia = magazyn.odszyfruj_sciezke(zdjecie, folder)
            zdjecia.append(kopia)
            if czy_kopia:
                kopie.append(kopia)
    return zdjecia


# przetworzenie zadania (krok 8-17) przez brokera (patrz potoki/broker/uruchom.py), postep = funkcja z procentem
def przetworz_zadanie(film, ustawienia, postep=None, folder=magazyn.FOLDER_MAGAZYNU):
    folder = Path(folder)
    plik = film["plik"]

    # sprawdzenie oryginalu i status PRZETWARZANIE w jednym kroku (retencja nie rusza przetwarzanych filmow);
    # jak oryginal zdazyla usunac retencja, czytelny blad, a status filmu sie nie zmienia
    # przy ponownym przetwarzaniu (np. po odrzuceniu) usuwa tez stary wynik
    film = magazyn.rozpocznij_przetwarzanie(plik, folder)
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

        zdjecia = kopie_zdjec_reportera(ustawienia, folder, kopie)

        # cale przetwarzanie robi broker: film jako strumien RTSP, modele w osobnych procesach naraz
        statystyki = przetworz_film(kopia_filmu, jawny_wynik, ustawienia, zdjecia, postep, kopia_dzwieku)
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


# ---------- strumien na zywo ----------
# bez akceptacji redaktora: ocenzurowany obraz i dzwiek ida od razu na lokalny serwer RTSP (MediaMTX),
# a ta sama wersja zapisuje sie (zaszyfrowana) w magazynie; uruchomic moze tylko admin

# jeden strumien naraz (karta graficzna i modele)
_blokada_strumienia = threading.Lock()


def trwa_strumien():
    return _blokada_strumienia.locked()


# uzytkownik = zalogowany Uzytkownik, zrodlo = UstawieniaStrumienia
# rozpoczeto(wpis) = wolane, jak wpis jest na liscie i znany jest adres dla widzow (zanim wczytaja sie modele)
# stan(dict) = co sekunde opoznienie (patrz przetworz_film), zatrzymaj = threading.Event
# serwer = SerwerRtsp (domyslnie wspolny serwer aplikacji)
# zwraca wpis strumienia po zakonczeniu (status ZAKONCZONY, z bledem albo bez)
def uruchom_strumien(ustawienia, zrodlo, uzytkownik, rozpoczeto=None, stan=None, zatrzymaj=None,
                     folder=magazyn.FOLDER_MAGAZYNU, serwer=None):
    if uzytkownik is None or uzytkownik.rola != ROLA_ADMIN:
        raise BrakUprawnien("Strumień na żywo może uruchomić tylko administrator.")
    bledy = ustawienia.bledy() + zrodlo.bledy()
    if bledy:
        raise ValueError("\n".join(bledy))
    if not _blokada_strumienia.acquire(blocking=False):
        raise magazyn.BladMagazynu("Strumień na żywo już trwa. Zatrzymaj go, zanim uruchomisz następny.")
    try:
        return _nadawaj(ustawienia, zrodlo, uzytkownik, rozpoczeto, stan, zatrzymaj, Path(folder), serwer)
    finally:
        _blokada_strumienia.release()


def _nadawaj(ustawienia, zrodlo, uzytkownik, rozpoczeto, stan, zatrzymaj, folder, serwer):
    # wynik zawsze MP4 (fragmentowany, czytelny tez po przerwaniu)
    ustawienia = replace(ustawienia, format_wyjscia="mp4")
    if serwer is None:
        serwer = serwer_rtsp.serwer()
    else:
        serwer.uruchom()
    id_strumienia = uuid.uuid4().hex[:12]
    nazwa_wyniku = uuid.uuid4().hex + ".mp4"
    jawny_wynik = folder / magazyn.FOLDER_TYMCZASOWY / nazwa_wyniku
    jawny_wynik.parent.mkdir(parents=True, exist_ok=True)
    if zrodlo.zrodlo_rtsp is not None:
        adres = zrodlo.zrodlo_rtsp.strip()
        nazwa = f"RTSP {urlsplit(adres).hostname or ''}".strip()
        opis_zrodla = ukryj_haslo(adres)
    else:
        nazwa = zrodlo.film["nazwa"]
        opis_zrodla = f"film z magazynu: {zrodlo.film['nazwa']}"
    start = time.time()
    wpis = magazyn.dodaj_strumien({
        "id": id_strumienia,
        "typ": TYP_STRUMIEN,
        "nazwa": nazwa,
        "zrodlo": opis_zrodla,
        "status": STATUS_NA_ZYWO,
        "uruchomil": uzytkownik.login,
        "start": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "start_czas": start,
        "adres": serwer.adres_dla_widzow(id_strumienia),
        "wynik": "",
        "wynik_tymczasowy": nazwa_wyniku,
        "ustawienia": asdict(ustawienia),
    }, folder)
    log.info("Strumien %s: start (%s), uruchomil %s, twarze=%s, tekst=%s, glos=%s", id_strumienia, opis_zrodla,
             uzytkownik.login, ustawienia.rozmazuj_twarze, ustawienia.rozmazuj_tekst, ustawienia.moduluj_glos)
    if rozpoczeto is not None:
        rozpoczeto(wpis)

    kopie = []
    zmiany = {}
    try:
        kopia_filmu = kopia_dzwieku = None
        with contextlib.ExitStack() as ochrona:
            if zrodlo.film is not None:
                # strumien nie zmienia statusu filmu, wiec oryginal (i MP3) chronimy przed retencja osobno,
                # az strumien sie skonczy; tu tez wychodzi, jesli retencja zdazyla go juz usunac
                film = ochrona.enter_context(magazyn.chron_przed_retencja(zrodlo.film["plik"], folder))
                kopia_filmu = magazyn.odszyfruj_kopie(film["plik"], folder)
                kopie.append(kopia_filmu)
                if film.get("dzwiek"):
                    kopia_dzwieku = magazyn.odszyfruj_kopie(film["dzwiek"], folder)
                    kopie.append(kopia_dzwieku)
            zdjecia = kopie_zdjec_reportera(ustawienia, folder, kopie)
            statystyki = przetworz_film(
                kopia_filmu, jawny_wynik, ustawienia, zdjecia, None, kopia_dzwieku,
                rtsp_url=zrodlo.zrodlo_rtsp.strip() if zrodlo.zrodlo_rtsp else None,
                wyjscie_rtsp=serwer.adres_publikacji(id_strumienia), stan=stan, zatrzymaj=zatrzymaj,
            )
        magazyn.zaszyfruj_wynik(jawny_wynik, nazwa_wyniku, folder)
        zmiany = {
            "wynik": nazwa_wyniku,
            "klatki": statystyki["klatki"],
            "twarze": statystyki["zamaskowane_twarze"],
            "klatki_z_tekstem": statystyki["klatki_z_tekstem"],
            "wyciszenia": statystyki["wyciszenia"],
            "opoznienie_maks_s": round(statystyki["opoznienie_maks_s"], 2),
            "opoznienie_srednie_s": round(statystyki["opoznienie_srednie_s"], 2),
            "zatrzymano": statystyki["zatrzymano"],
            "zrodlo_przerwane": statystyki["zrodlo_przerwane"],
            "rozmiar_wyniku": (folder / nazwa_wyniku).stat().st_size,
        }
    except Zatrzymano as blad:
        log.info("Strumien %s: zatrzymany przed rozpoczeciem", id_strumienia)
        zmiany = {"zatrzymano": True, "blad": ukryj_haslo(str(blad))}
    except Exception as blad:
        log.exception("Strumien %s: blad po %.0f s", id_strumienia, time.time() - start)
        zmiany = {"blad": ukryj_haslo(str(blad))}
    finally:
        magazyn.usun_kopie(jawny_wynik)
        for kopia in kopie:
            magazyn.usun_kopie(kopia)
        czas = time.time() - start
        wpis = magazyn.zmien_strumien(
            id_strumienia, folder, status=STATUS_ZAKONCZONY, wynik_tymczasowy="",
            koniec=datetime.now().strftime("%Y-%m-%d %H:%M:%S"), czas_trwania=round(czas), **zmiany)
    log.info("Strumien %s: koniec po %.0f s, %s", id_strumienia, time.time() - start,
             "blad" if wpis.get("blad") else "wynik zapisany")
    return wpis
