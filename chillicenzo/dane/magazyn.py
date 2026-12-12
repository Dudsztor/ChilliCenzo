# obsluga magazynu z filmami
# filmy, dzwiek i lista filmow sa zaszyfrowane AES-256 (szyfrowanie.py), nic nie lezy na dysku jawnie
# jawne kopie robimy tylko na czas przetwarzania albo ogladania, w folderze "tymczasowe",
# i usuwamy je zaraz potem (a na starcie programu czyscimy caly folder)
# UWAGA: lista jest na razie w pliku json, w Etapie 1 zamieniamy ja na baze SQLite

import contextlib
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from chillicenzo.dane import serwer_plikow, szyfrowanie
from chillicenzo.kontrakty import (
    MAKS_DLUGOSC_FILMU_S, OPIS_LIMITU_DLUGOSCI, STATUS_NA_ZYWO, STATUS_OCZEKUJE, STATUS_PRZETWARZANIE,
    STATUS_ZAKONCZONY, TOLERANCJA_DLUGOSCI_S,
)
from chillicenzo.potoki.ffmpeg import BladFilmu, ma_dzwiek, odczytaj_film

# wymagania z DIW
DOZWOLONE_ROZSZERZENIA = [".mp4", ".mov"]
DOZWOLONE_KODEKI = {"h264": "H.264", "hevc": "H.265"}  # nazwa z ffprobe -> ladna nazwa
MAKS_DLUGOSC_SEKUNDY = MAKS_DLUGOSC_FILMU_S  # 30 minut (stala w kontrakty.py)

# osobny dzwiek do filmu
ROZSZERZENIA_DZWIEKU = [".mp3"]

# retencja oryginalow w archiwum: od 5 sekund do 7 dni
MIN_RETENCJA = 5
MAKS_RETENCJA = 7 * 24 * 3600
DOMYSLNA_RETENCJA = MAKS_RETENCJA

# folder magazyn w glownym folderze projektu (dwa poziomy wyzej niz ten plik)
FOLDER_MAGAZYNU = Path(__file__).parent.parent.parent / "magazyn"
NAZWA_LISTY = "filmy.json"
# strumienie na zywo maja osobna liste: nie maja oryginalu, dlugosci ani kodeka jak wgrane filmy
NAZWA_LISTY_STRUMIENI = "strumienie.json"
NAZWA_USTAWIEN = "ustawienia.json"
FOLDER_TYMCZASOWY = "tymczasowe"
# jawne pliki tymczasowe (powstajacy wynik) programu trzymamy poza magazynem, w prywatnym folderze
# uzytkownika Windows (inni uzytkownicy komputera nie maja do niego dostepu)
FOLDER_TYMCZASOWY_UZYTKOWNIKA = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "ChilliCenzo" / "tymczasowe"

# pliki filmow i dzwieku w magazynie (po tym poznajemy niedokonczone pliki przy naprawie)
ROZSZERZENIA_PLIKOW = [".mp4", ".mkv", ".mov", ".avi", ".webm", ".mp3", ".m4a"]

# jedna blokada na liste: zmieniaja ja watek przetwarzania, wgrywania i retencja w oknie
# RLock, bo jedna funkcja z blokada wola druga (np. wgraj_film -> zapisz_liste)
blokada = threading.RLock()

# pliki oryginalow uzywane teraz poza zwyklym przetwarzaniem (np. film nadawany jako strumien na zywo, ktory
# nie zmienia statusu filmu): retencja ich nie usuwa, dopoki ktos ich uzywa (nazwa pliku -> ile razy)
w_uzyciu = {}
# pliki, ktorych retencja nie mogla usunac (np. otwarte w innym watku): zglaszamy w logu tylko raz
zgloszone_bledy_retencji = set()

log = logging.getLogger(__name__)


# wlasny blad, jak cos jest nie tak z magazynem (np. zepsuta lista albo brak miejsca)
class BladMagazynu(Exception):
    pass


# sprawdzenie czy film spelnia wymagania
def sprawdz_film(sciezka):
    sciezka = Path(sciezka)

    # sprawdzamy rozszerzenie
    if sciezka.suffix.lower() not in DOZWOLONE_ROZSZERZENIA:
        raise BladFilmu("Dozwolone są tylko pliki MP4 i MOV.")

    info = odczytaj_film(sciezka)

    # sprawdzamy kodek
    if info["kodek"] not in DOZWOLONE_KODEKI:
        raise BladFilmu("Dozwolone są tylko kodeki H.264 i H.265.")

    # sprawdzamy dlugosc (z tolerancja na zaokraglenie w kontenerze)
    # spreparowane metadane (krotszy film "na papierze") nic nie dadza: potok i tak przycina wynik do limitu
    if info["dlugosc"] > MAKS_DLUGOSC_SEKUNDY + TOLERANCJA_DLUGOSCI_S:
        minuty, sekundy = divmod(round(info["dlugosc"]), 60)
        raise BladFilmu(f"Film jest dłuższy niż 30 minut ({minuty}:{sekundy:02d}). "
                        f"Można wgrać film o długości {OPIS_LIMITU_DLUGOSCI}.")

    return info


# sprawdzenie pliku MP3
def sprawdz_dzwiek(sciezka):
    sciezka = Path(sciezka)
    if sciezka.suffix.lower() not in ROZSZERZENIA_DZWIEKU:
        raise BladFilmu("Dźwięk musi być w pliku MP3.")
    if not sciezka.exists():
        raise BladFilmu("Nie ma takiego pliku dźwięku.")
    if not ma_dzwiek(sciezka):
        raise BladFilmu("W pliku MP3 nie ma dźwięku.")


# wczytanie listy filmow z pliku
def wczytaj_liste(folder=FOLDER_MAGAZYNU):
    plik = Path(folder) / NAZWA_LISTY

    # jak nie ma pliku to nie ma jeszcze filmow
    if not plik.exists():
        return []

    # jak plik jest zepsuty to zglaszamy blad, zeby go potem nie nadpisac i nie stracic listy
    try:
        filmy = szyfrowanie.wczytaj_json(plik)
    except (OSError, ValueError, szyfrowanie.BladSzyfrowania) as blad:
        raise BladMagazynu(f"Lista filmów ({plik}) jest uszkodzona: {blad}")

    # w pliku musi byc lista
    if not isinstance(filmy, list):
        raise BladMagazynu(f"Lista filmów ({plik}) ma zły format.")
    return filmy


# zapisanie listy filmow do pliku (zaszyfrowanej)
def zapisz_liste(filmy, folder=FOLDER_MAGAZYNU):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    with blokada:
        szyfrowanie.zapisz_json(folder / NAZWA_LISTY, filmy)


# skopiowanie pliku do magazynu od razu w postaci zaszyfrowanej, zwraca nowa nazwe
def zaszyfruj_do_magazynu(sciezka, folder):
    folder = Path(folder)
    # losowa nazwa, zeby dwa pliki o tej samej nazwie sie nie nadpisaly
    nowa_nazwa = uuid.uuid4().hex + Path(sciezka).suffix.lower()
    try:
        folder.mkdir(parents=True, exist_ok=True)  # tworzymy folder jak go nie ma
        szyfrowanie.zaszyfruj_plik(sciezka, folder / nowa_nazwa)
    except (OSError, szyfrowanie.BladSzyfrowania) as blad:
        # np. brak miejsca na dysku, usuwamy niedokonczona kopie
        (folder / nowa_nazwa).unlink(missing_ok=True)
        raise BladMagazynu(f"Nie udało się zapisać pliku w magazynie: {blad}")
    return nowa_nazwa


# wgrywanie filmu
def wgraj_film(sciezka, folder=FOLDER_MAGAZYNU):
    sciezka = Path(sciezka)
    folder = Path(folder)

    # najpierw sprawdzamy czy film jest ok
    info = sprawdz_film(sciezka)

    # i czy lista nie jest zepsuta, zanim cokolwiek skopiujemy
    wczytaj_liste(folder)

    # szyfrujemy film do magazynu (oryginal zostaje tam gdzie byl)
    nowa_nazwa = zaszyfruj_do_magazynu(sciezka, folder)

    # dane filmu ktore zapisujemy na liscie
    film = {
        "nazwa": sciezka.name,
        "plik": nowa_nazwa,
        "dlugosc": round(info["dlugosc"]),
        "rozdzielczosc": f"{info['szerokosc']}x{info['wysokosc']}",
        "kodek": DOZWOLONE_KODEKI[info["kodek"]],
        "status": STATUS_OCZEKUJE,  # nowy film czeka na przetworzenie
        "dodano": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "dodano_czas": time.time(),  # dokladny czas do retencji (co do sekundy)
        "rozmiar": sciezka.stat().st_size,  # w bajtach, do statystyk
    }

    # dopisujemy film do listy i zapisujemy (liste czytamy jeszcze raz, bo w tym czasie mogla sie zmienic)
    with blokada:
        filmy = wczytaj_liste(folder)
        filmy.append(film)
        zapisz_liste(filmy, folder)
    return film


# dolaczenie dzwieku z pliku MP3 do filmu, ktory juz jest w magazynie
# obraz bedzie z filmu, a dzwiek z MP3; None = bez osobnego dzwieku (z filmu)
def ustaw_dzwiek(nazwa_pliku, sciezka_mp3, folder=FOLDER_MAGAZYNU):
    folder = Path(folder)
    nowy = ""
    nazwa_mp3 = ""
    if sciezka_mp3:
        sprawdz_dzwiek(sciezka_mp3)
        nowy = zaszyfruj_do_magazynu(sciezka_mp3, folder)
        nazwa_mp3 = Path(sciezka_mp3).name

    with blokada:
        filmy = wczytaj_liste(folder)
        for film in filmy:
            if film["plik"] == nazwa_pliku:
                # stary dzwiek nie jest juz potrzebny
                if film.get("dzwiek"):
                    (folder / film["dzwiek"]).unlink(missing_ok=True)
                film["dzwiek"] = nowy
                film["nazwa_dzwieku"] = nazwa_mp3
                zapisz_liste(filmy, folder)
                return film

    if nowy:
        (folder / nowy).unlink(missing_ok=True)
    raise BladMagazynu("Nie ma takiego filmu na liście.")


# usuwanie filmu
def usun_film(nazwa_pliku, folder=FOLDER_MAGAZYNU):
    folder = Path(folder)

    with blokada:
        # najpierw wczytujemy liste, jak jest zepsuta to nic nie usuwamy
        wszystkie = wczytaj_liste(folder)
        # zostawiamy na liscie wszystkie filmy oprocz usunietego
        filmy = [f for f in wszystkie if f["plik"] != nazwa_pliku]

        # usuwamy z dysku film, wynik przetwarzania i osobny dzwiek (jak sa)
        try:
            (folder / nazwa_pliku).unlink(missing_ok=True)
            for film in wszystkie:
                if film["plik"] == nazwa_pliku:
                    for pole in ["wynik", "dzwiek"]:
                        if film.get(pole):
                            (folder / film[pole]).unlink(missing_ok=True)
        except PermissionError:
            # na Windows nie da sie usunac pliku otwartego w innym programie
            raise BladMagazynu("Plik filmu jest otwarty w innym programie (np. w odtwarzaczu). "
                               "Zamknij ten program i spróbuj jeszcze raz.")
        except OSError as blad:
            raise BladMagazynu(f"Nie udało się usunąć pliku: {blad}")

        zapisz_liste(filmy, folder)


# aktualny wpis filmu z listy (slownik, ktory trzyma okno, mogl sie w miedzyczasie zmienic, np. przez retencje)
def wez_film(nazwa_pliku, folder=FOLDER_MAGAZYNU):
    for film in wczytaj_liste(folder):
        if film["plik"] == nazwa_pliku:
            return film
    raise BladMagazynu("Nie ma takiego filmu na liście (mógł zostać usunięty).")


# blad, kiedy oryginalu juz nie ma (retencja)
def sprawdz_oryginal(film, folder=FOLDER_MAGAZYNU):
    if film.get("oryginal_usuniety") or not (Path(folder) / film["plik"]).exists():
        raise BladMagazynu("Oryginał tego filmu został już usunięty (retencja). Nie można go przetworzyć.")


# poczatek przetwarzania: sprawdzenie oryginalu i zmiana statusu w jednym kroku pod blokada,
# zeby retencja nie usunela oryginalu miedzy sprawdzeniem a ustawieniem PRZETWARZANIE
# (filmu w PRZETWARZANIE retencja nie rusza); stary wynik (po odrzuceniu) usuwamy dopiero tutaj
# zwraca aktualny wpis filmu
def rozpocznij_przetwarzanie(nazwa_pliku, folder=FOLDER_MAGAZYNU):
    folder = Path(folder)
    with blokada:
        film = wez_film(nazwa_pliku, folder)
        sprawdz_oryginal(film, folder)
        if film.get("wynik"):
            (folder / film["wynik"]).unlink(missing_ok=True)
        return zmien_film(nazwa_pliku, folder, status=STATUS_PRZETWARZANIE, blad="", wynik="")


# ochrona oryginalu przed retencja na czas uzycia, ktore nie zmienia statusu filmu (strumien na zywo z filmu)
# with chron_przed_retencja(plik) as film: ... (film = aktualny wpis; jak oryginalu juz nie ma - BladMagazynu)
@contextlib.contextmanager
def chron_przed_retencja(nazwa_pliku, folder=FOLDER_MAGAZYNU):
    with blokada:
        film = wez_film(nazwa_pliku, folder)
        sprawdz_oryginal(film, folder)
        pliki = [film["plik"]] + ([film["dzwiek"]] if film.get("dzwiek") else [])
        for plik in pliki:
            w_uzyciu[plik] = w_uzyciu.get(plik, 0) + 1
    try:
        yield film
    finally:
        with blokada:
            for plik in pliki:
                w_uzyciu[plik] -= 1
                if w_uzyciu[plik] <= 0:
                    del w_uzyciu[plik]


# zmiana danych filmu na liscie, np. statusu: zmien_film(plik, status="PRZETWARZANIE")
def zmien_film(nazwa_pliku, folder=FOLDER_MAGAZYNU, **zmiany):
    with blokada:
        filmy = wczytaj_liste(folder)
        for film in filmy:
            if film["plik"] == nazwa_pliku:
                film.update(zmiany)
                zapisz_liste(filmy, folder)
                return film
    raise BladMagazynu("Nie ma takiego filmu na liście.")


# ---------- strumienie na zywo ----------
# wpis: id, nazwa, zrodlo (adres bez hasla), status (NA_ZYWO / ZAKONCZONY), uruchomil, start, koniec,
# wynik (zaszyfrowany plik w magazynie), wynik_tymczasowy (jawny plik w tymczasowe/ w trakcie nadawania),
# statystyki i ewentualny blad

def wczytaj_strumienie(folder=FOLDER_MAGAZYNU):
    plik = Path(folder) / NAZWA_LISTY_STRUMIENI
    if not plik.exists():
        return []
    try:
        strumienie = szyfrowanie.wczytaj_json(plik)
    except (OSError, ValueError, szyfrowanie.BladSzyfrowania) as blad:
        raise BladMagazynu(f"Lista strumieni ({plik}) jest uszkodzona: {blad}")
    if not isinstance(strumienie, list):
        raise BladMagazynu(f"Lista strumieni ({plik}) ma zły format.")
    return strumienie


def zapisz_strumienie(strumienie, folder=FOLDER_MAGAZYNU):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    with blokada:
        szyfrowanie.zapisz_json(folder / NAZWA_LISTY_STRUMIENI, strumienie)


def dodaj_strumien(wpis, folder=FOLDER_MAGAZYNU):
    with blokada:
        strumienie = wczytaj_strumienie(folder)
        strumienie.append(wpis)
        zapisz_strumienie(strumienie, folder)
    return wpis


def zmien_strumien(id_strumienia, folder=FOLDER_MAGAZYNU, **zmiany):
    with blokada:
        strumienie = wczytaj_strumienie(folder)
        for wpis in strumienie:
            if wpis["id"] == id_strumienia:
                wpis.update(zmiany)
                zapisz_strumienie(strumienie, folder)
                return wpis
    raise BladMagazynu("Nie ma takiego strumienia na liście.")


# czy ocenzurowany wynik strumienia dalej jest w magazynie
# (retencja go nie usuwa: dotyczy tylko oryginalow wgranych filmow, a strumien oryginalu nie ma;
# wyniku moze nie byc, bo strumien skonczyl sie bledem przed pierwsza klatka albo plik zniknal z dysku)
def czy_wynik_strumienia(wpis, folder=FOLDER_MAGAZYNU):
    return bool(wpis.get("wynik")) and (Path(folder) / wpis["wynik"]).exists()


# usuniecie wpisu strumienia razem z zapisanym wynikiem
def usun_strumien(id_strumienia, folder=FOLDER_MAGAZYNU):
    folder = Path(folder)
    with blokada:
        strumienie = wczytaj_strumienie(folder)
        for wpis in strumienie:
            if wpis["id"] != id_strumienia:
                continue
            if wpis.get("status") == STATUS_NA_ZYWO:
                raise BladMagazynu("Ten strumień jeszcze trwa. Najpierw go zatrzymaj.")
            try:
                if wpis.get("wynik"):
                    (folder / wpis["wynik"]).unlink(missing_ok=True)
            except PermissionError:
                raise BladMagazynu("Plik wyniku jest otwarty w innym programie. Zamknij go i spróbuj jeszcze raz.")
            except OSError as blad:
                raise BladMagazynu(f"Nie udało się usunąć pliku: {blad}")
        zapisz_strumienie([w for w in strumienie if w["id"] != id_strumienia], folder)


# ---------- jawna tresc plikow na czas przetwarzania i ogladania ----------

# folder na jawne pliki tymczasowe: dla magazynu programu folder uzytkownika, dla innego (testy) podfolder
def folder_tymczasowy(folder=FOLDER_MAGAZYNU):
    folder = Path(folder)
    if folder != FOLDER_MAGAZYNU:
        return folder / FOLDER_TYMCZASOWY
    # Python ze sklepu Microsoft przekierowuje AppData do swojego folderu (Packages\...\LocalCache),
    # a ffmpeg i programy brokera tego przekierowania nie widza ("No such file or directory"),
    # wiec tworzymy folder i oddajemy jego prawdziwe polozenie na dysku
    try:
        FOLDER_TYMCZASOWY_UZYTKOWNIKA.mkdir(parents=True, exist_ok=True)
    except OSError as blad:
        raise BladMagazynu(f"Nie udało się utworzyć folderu na pliki tymczasowe: {blad}")
    return Path(os.path.realpath(FOLDER_TYMCZASOWY_UZYTKOWNIKA))


# jawna tresc pliku z magazynu bez kopii na dysku: zwraca adres http://127.0.0.1:..., spod ktorego ffmpeg
# i odtwarzacz czytaja film odszyfrowywany w locie (patrz serwer_plikow), po uzyciu trzeba wywolac cofnij
def wystaw(nazwa_pliku, folder=FOLDER_MAGAZYNU):
    zrodlo = Path(folder) / nazwa_pliku
    if not zrodlo.exists():
        raise BladMagazynu("Pliku nie ma już w magazynie (mógł zostać usunięty przez retencję).")
    try:
        # pierwszy kawalek na probe, zeby zly klucz albo zepsuty plik wyszedl od razu, z czytelnym bledem
        szyfrowanie.CzytnikZaszyfrowanego(zrodlo).czytaj(0, 1)
    except (OSError, szyfrowanie.BladSzyfrowania) as blad:
        raise BladMagazynu(f"Nie udało się odszyfrować pliku: {blad}")
    return serwer_plikow.wystaw(zrodlo)


def cofnij(adres):
    serwer_plikow.cofnij(adres)


# odszyfrowanie pliku z magazynu do folderu tymczasowego, zwraca sciezke kopii
# (program sam tego nie uzywa, film czyta przez wystaw; zostaje do sprawdzania wynikow w testach)
# kopie trzeba potem usunac (usun_kopie)
def odszyfruj_kopie(nazwa_pliku, folder=FOLDER_MAGAZYNU):
    folder = Path(folder)
    zrodlo = folder / nazwa_pliku
    if not zrodlo.exists():
        raise BladMagazynu("Pliku nie ma już w magazynie (mógł zostać usunięty przez retencję).")
    tymczasowe = folder_tymczasowy(folder)
    tymczasowe.mkdir(parents=True, exist_ok=True)
    kopia = tymczasowe / (uuid.uuid4().hex + Path(nazwa_pliku).suffix)
    try:
        szyfrowanie.odszyfruj_plik(zrodlo, kopia)
    except (OSError, szyfrowanie.BladSzyfrowania) as blad:
        kopia.unlink(missing_ok=True)
        raise BladMagazynu(f"Nie udało się odszyfrować pliku: {blad}")
    return kopia


# zapisanie odszyfrowanego pliku w miejscu wybranym przez uzytkownika (np. zaakceptowany wynik)
def eksportuj(nazwa_pliku, cel, folder=FOLDER_MAGAZYNU):
    try:
        szyfrowanie.odszyfruj_plik(Path(folder) / nazwa_pliku, cel)
    except (OSError, szyfrowanie.BladSzyfrowania) as blad:
        Path(cel).unlink(missing_ok=True)
        raise BladMagazynu(f"Nie udało się zapisać pliku: {blad}")


# usuniecie jawnej kopii (bledy tylko do logow, i tak usunie ja czyszczenie na starcie)
def usun_kopie(sciezka):
    if sciezka is None:
        return
    try:
        Path(sciezka).unlink(missing_ok=True)
    except OSError:
        log.warning("Nie udalo sie usunac kopii %s", Path(sciezka).name)


# foldery, w ktorych moga lezec pliki tymczasowe: obecny i dawny (podfolder magazynu)
def foldery_tymczasowe(folder=FOLDER_MAGAZYNU):
    foldery = [folder_tymczasowy(folder)]
    if Path(folder) / FOLDER_TYMCZASOWY not in foldery:
        foldery.append(Path(folder) / FOLDER_TYMCZASOWY)
    return foldery


# usuniecie wszystkich plikow tymczasowych (na starcie i przy zamykaniu programu)
def wyczysc_tymczasowe(folder=FOLDER_MAGAZYNU):
    for tymczasowe in foldery_tymczasowe(folder):
        if not tymczasowe.exists():
            continue
        for plik in tymczasowe.iterdir():
            if plik.is_file():
                usun_kopie(plik)


# zamykanie programu: nic sie juz nie przetwarza ani nie gra, wiec adresy jawnych plikow przestaja dzialac,
# a z dysku znikaja pliki tymczasowe
def sprzatnij_na_koniec(folder=FOLDER_MAGAZYNU):
    serwer_plikow.zatrzymaj()
    wyczysc_tymczasowe(folder)


# zaszyfrowanie gotowego wyniku: jawny plik z folderu tymczasowego -> magazyn, jawny plik usuwamy
def zaszyfruj_wynik(jawny, nazwa_wyniku, folder=FOLDER_MAGAZYNU):
    folder = Path(folder)
    try:
        szyfrowanie.zaszyfruj_plik(jawny, folder / nazwa_wyniku)
    except (OSError, szyfrowanie.BladSzyfrowania) as blad:
        (folder / nazwa_wyniku).unlink(missing_ok=True)
        raise BladMagazynu(f"Nie udało się zaszyfrować wyniku: {blad}")
    finally:
        usun_kopie(jawny)


# ---------- retencja ----------

# wczytanie ustawien (jak nie ma pliku albo jest zepsuty, to domyslne)
def wczytaj_ustawienia(folder=FOLDER_MAGAZYNU):
    plik = Path(folder) / NAZWA_USTAWIEN
    ustawienia = {"retencja": DOMYSLNA_RETENCJA}
    if plik.exists():
        try:
            ustawienia.update(json.loads(plik.read_text(encoding="utf-8")))
        except (OSError, TypeError, ValueError):
            log.warning("Plik ustawien jest uszkodzony, uzywam domyslnych")
    return ustawienia


# czas retencji w sekundach (zawsze w dozwolonych granicach)
def wczytaj_retencje(folder=FOLDER_MAGAZYNU):
    try:
        sekundy = int(wczytaj_ustawienia(folder)["retencja"])
    except (TypeError, ValueError):
        sekundy = DOMYSLNA_RETENCJA
    return min(MAKS_RETENCJA, max(MIN_RETENCJA, sekundy))


# zapis czasu retencji (w ustawieniach nie ma danych osobowych, wiec bez szyfrowania)
def zapisz_retencje(sekundy, folder=FOLDER_MAGAZYNU):
    if sekundy < MIN_RETENCJA or sekundy > MAKS_RETENCJA:
        raise BladMagazynu("Czas przechowywania musi wynosić od 5 sekund do 7 dni.")
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    ustawienia = wczytaj_ustawienia(folder)
    ustawienia["retencja"] = int(sekundy)
    tymczasowy = folder / (NAZWA_USTAWIEN + ".tmp")
    tymczasowy.write_text(json.dumps(ustawienia, indent=2), encoding="utf-8")
    os.replace(tymczasowy, folder / NAZWA_USTAWIEN)


# kiedy film zostal dodany (sekundy od 1970), starsze wpisy maja tylko date co do minuty
def czas_dodania(film):
    if film.get("dodano_czas"):
        return film["dodano_czas"]
    try:
        return datetime.strptime(film["dodano"], "%Y-%m-%d %H:%M").timestamp()
    except (KeyError, ValueError):
        return time.time()


# usuniecie jednego pliku przez retencje; False = nie dalo sie (sprobujemy przy nastepnym sprawdzeniu)
# na Windows plik otwarty w innym watku (np. wlasnie odszyfrowywany do podgladu) nie da sie usunac:
# to normalne i przejsciowe, wiec w logu tylko jedno ostrzezenie na plik, a nie blad co 5 s
def _usun_plik_retencji(sciezka):
    try:
        sciezka.unlink(missing_ok=True)
    except PermissionError:
        if sciezka.name not in zgloszone_bledy_retencji:
            zgloszone_bledy_retencji.add(sciezka.name)
            log.warning("Retencja: plik %s jest teraz otwarty, usuniemy go przy nastepnym sprawdzeniu", sciezka.name)
        return False
    except OSError:
        if sciezka.name not in zgloszone_bledy_retencji:
            zgloszone_bledy_retencji.add(sciezka.name)
            log.exception("Retencja: nie udalo sie usunac %s, sprobujemy jeszcze raz", sciezka.name)
        return False
    zgloszone_bledy_retencji.discard(sciezka.name)
    return True


# usuniecie oryginalow (i osobnego dzwieku) starszych niz czas retencji
# wynik przetwarzania zostaje, a film dostaje znacznik "oryginal_usuniety"
# filmu, ktory sie wlasnie przetwarza albo jest nadawany na zywo (w_uzyciu), nie ruszamy
# (usuniemy go przy nastepnym sprawdzeniu po zakonczeniu)
# zwraca ile oryginalow usunieto
def usun_stare(folder=FOLDER_MAGAZYNU, teraz=None):
    folder = Path(folder)
    if not (folder / NAZWA_LISTY).exists():
        return 0
    if teraz is None:
        teraz = time.time()
    retencja = wczytaj_retencje(folder)
    usuniete = 0

    with blokada:
        filmy = wczytaj_liste(folder)
        zmienione = False
        for film in filmy:
            if film.get("status") == STATUS_PRZETWARZANIE or film["plik"] in w_uzyciu:
                continue
            if film.get("oryginal_usuniety"):
                # osobny MP3 dodany juz po usunieciu oryginalu (ustawienie zadania w trakcie retencji)
                if film.get("dzwiek") and film["dzwiek"] not in w_uzyciu                         and _usun_plik_retencji(folder / film["dzwiek"]):
                    film["dzwiek"] = ""
                    zmienione = True
                continue
            if teraz - czas_dodania(film) < retencja:
                continue
            if not _usun_plik_retencji(folder / film["plik"]):
                continue
            # oryginalu juz nie ma, wiec film jest "usuniety" nawet jak MP3 trzeba jeszcze dokasowac
            film["oryginal_usuniety"] = True
            if film.get("dzwiek") and _usun_plik_retencji(folder / film["dzwiek"]):
                film["dzwiek"] = ""
            usuniete += 1
            zmienione = True
            log.info("Retencja: usunieto oryginal %s", film["plik"])
        if zmienione:
            zapisz_liste(filmy, folder)
    return usuniete


# ---------- start programu ----------

# zaszyfrowanie plikow sprzed szyfrowania (filmy, wyniki i lista w starej, jawnej postaci)
def zaszyfruj_stare_pliki(folder=FOLDER_MAGAZYNU):
    folder = Path(folder)
    if not folder.exists():
        return
    for plik in list(folder.iterdir()):
        if not plik.is_file() or plik.suffix.lower() not in ROZSZERZENIA_PLIKOW:
            continue
        if szyfrowanie.czy_zaszyfrowany(plik):
            continue
        log.info("Szyfrowanie starego pliku %s", plik.name)
        try:
            szyfrowanie.zaszyfruj_w_miejscu(plik)
        except (OSError, szyfrowanie.BladSzyfrowania):
            log.exception("Nie udalo sie zaszyfrowac %s", plik.name)
    # lista: odczyt rozumie stara postac, a zapis zawsze szyfruje
    lista = folder / NAZWA_LISTY
    if lista.exists() and not szyfrowanie.czy_zaszyfrowany(lista):
        zapisz_liste(wczytaj_liste(folder), folder)


# naprawa po przerwanym przetwarzaniu (np. program zamkniety przez konsole albo menedzer zadan)
# wywolujemy na starcie programu, kiedy na pewno nic sie nie przetwarza
# film wraca do kolejki, a niedokonczone wyniki (pliki, ktorych nie ma na liscie) usuwamy
def napraw_po_przerwaniu(folder=FOLDER_MAGAZYNU):
    folder = Path(folder)
    # strumien przerwany w trakcie: to, co juz zostalo nadane (fragmentowany MP4), szyfrujemy do magazynu,
    # zanim wyczyscimy folder tymczasowy
    strumienie = wczytaj_strumienie(folder) if (folder / NAZWA_LISTY_STRUMIENI).exists() else []
    for wpis in strumienie:
        if wpis.get("status") != STATUS_NA_ZYWO:
            continue
        log.warning("Strumien %s zostal przerwany (program zamkniety w trakcie nadawania)", wpis["id"])
        wpis["status"] = STATUS_ZAKONCZONY
        wpis["blad"] = "Strumień został przerwany (program został zamknięty w trakcie nadawania)."
        jawne = [f / wpis.get("wynik_tymczasowy", "") for f in foldery_tymczasowe(folder)]
        jawne = [jawny for jawny in jawne if jawny.is_file() and jawny.stat().st_size > 0]
        if wpis.get("wynik_tymczasowy") and jawne:
            jawny = jawne[0]
            try:
                zaszyfruj_wynik(jawny, wpis["wynik_tymczasowy"], folder)
                wpis["wynik"] = wpis["wynik_tymczasowy"]
            except BladMagazynu:
                log.exception("Nie udalo sie zachowac wyniku przerwanego strumienia %s", wpis["id"])
        wpis["wynik_tymczasowy"] = ""
    if strumienie:
        zapisz_strumienie(strumienie, folder)

    # jawne kopie z poprzedniego uruchomienia nie moga zostac na dysku
    wyczysc_tymczasowe(folder)
    if not (folder / NAZWA_LISTY).exists():
        return
    filmy = wczytaj_liste(folder)

    for film in filmy:
        if film.get("status") == STATUS_PRZETWARZANIE:
            log.warning("Film %s zostal w trakcie przetwarzania, wraca do kolejki", film["plik"])
            film["status"] = STATUS_OCZEKUJE
            film["blad"] = "Przetwarzanie zostało przerwane (program został zamknięty). Uruchom je jeszcze raz."
            film["wynik"] = ""
    zapisz_liste(filmy, folder)

    # pliki uzywane przez liste: oryginaly, wyniki i osobny dzwiek (i wyniki strumieni na zywo)
    uzywane = {wpis["wynik"] for wpis in strumienie if wpis.get("wynik")}
    for film in filmy:
        uzywane.add(film["plik"])
        for pole in ["wynik", "dzwiek"]:
            if film.get(pole):
                uzywane.add(film[pole])
    for plik in folder.iterdir():
        if not plik.is_file() or plik.name in uzywane:
            continue
        if plik.suffix.lower() not in ROZSZERZENIA_PLIKOW:
            continue
        log.warning("Usuwam niedokonczony plik %s", plik.name)
        try:
            plik.unlink()
        except OSError:
            log.exception("Nie udalo sie usunac %s", plik.name)
