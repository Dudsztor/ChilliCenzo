# przetwarzanie filmu przez brokera (zamiast wszystkiego w jednym procesie aplikacji)
#
#   producent.exe:  film (+ MP3) -> strumien RTSP -> klatki i dzwiek w pamieci wspolnej
#   broker.exe:     kazda klatka naraz do procesu twarzy i procesu tekstu, dzwiek do procesu mowy
#   pracownik.py:   modele (twarze, tekst, mowa), kazdy w osobnym procesie, odsylaja tylko ramki
#   cenzor.exe x2:  pikselizacja ramek w klatce (dopiero jak twarze i tekst oddadza ramki tej klatki)
#   wyjscie.exe:    klatki po kolei -> ffmpeg (koder) -> plik obrazu
# na koniec dolaczamy dzwiek z oryginalu (albo MP3) z wyciszeniami z procesu mowy i zmiana glosu
# jak cokolwiek sie nie uda, zabijamy wszystkie procesy i zadanie konczy sie bledem (bez wyniku)

import json
import logging
import os
import queue
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

from chillicenzo.potoki import ffmpeg
from chillicenzo.potoki.audio import glos

log = logging.getLogger(__name__)

FOLDER = Path(__file__).parent
FOLDER_PROGRAMOW = FOLDER / "bin"
PROGRAMY = ["broker", "producent", "cenzor", "wyjscie"]
# glowny folder projektu (tam musi byc uruchomiony Python, zeby znalazl pakiet chillicenzo)
FOLDER_PROJEKTU = FOLDER.parents[2]

# filmy z wieksza liczba klatek (np. 60 kl/s z telefonu) przetwarzamy i zapisujemy w 30 kl/s
MAKS_FPS = 30
# ile procesow pikselizuje klatki (to szybkie, dwa w zupelnosci wystarczaja)
CENZORZY = 2
# gcc z MSYS2, jak nie ma go w PATH
GCC_MSYS = Path("C:/msys64/ucrt64/bin/gcc.exe")
# bez okienek konsoli dla procesow
BEZ_OKNA = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# atrapy modeli w procesach (tylko testy): "" = prawdziwe modele, "tak" = atrapy, "blad" = model sie nie wczytuje
ATRAPY = ""


class BladBrokera(Exception):
    pass


# ---------- kompilacja programow w C ----------

def gcc():
    znaleziony = shutil.which("gcc")
    if znaleziony:
        return znaleziony
    if GCC_MSYS.exists():
        return str(GCC_MSYS)
    raise BladBrokera("Brak kompilatora gcc (MSYS2) do zbudowania brokera. Zainstaluj go według README.")


# programy brokera budujemy sami przy pierwszym uzyciu (i po kazdej zmianie zrodel)
def zbuduj_programy():
    FOLDER_PROGRAMOW.mkdir(exist_ok=True)
    naglowek = FOLDER / "protokol.h"
    for nazwa in PROGRAMY:
        zrodlo = FOLDER / f"{nazwa}.c"
        program = FOLDER_PROGRAMOW / f"{nazwa}.exe"
        if program.exists() and program.stat().st_mtime >= max(zrodlo.stat().st_mtime, naglowek.stat().st_mtime):
            continue
        log.info("Kompilacja %s...", program.name)
        # -static: program nie potrzebuje bibliotek MSYS2 w PATH
        wynik = subprocess.run([gcc(), "-O2", "-static", "-o", str(program), str(zrodlo)],
                               capture_output=True, text=True, errors="replace", creationflags=BEZ_OKNA)
        if wynik.returncode != 0:
            raise BladBrokera(f"Nie udało się zbudować {program.name}: {wynik.stderr[-300:]}")


def program(nazwa):
    return str(FOLDER_PROGRAMOW / f"{nazwa}.exe")


# wolny port na serwer RTSP
def wolny_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------- procesy ----------

class Procesy:
    def __init__(self, folder_logow):
        self.folder_logow = folder_logow
        self.lista = []  # (nazwa, Popen, plik logu)

    def uruchom(self, nazwa, polecenie, **opcje):
        plik_logu = open(self.folder_logow / f"{nazwa}.log", "wb")
        proces = subprocess.Popen(polecenie, stderr=plik_logu, creationflags=BEZ_OKNA, **opcje)
        self.lista.append((nazwa, proces, plik_logu))
        return proces

    # pierwszy proces, ktory skonczyl sie z bledem (nazwa) albo None
    def padniety(self, pomijane=()):
        for nazwa, proces, _ in self.lista:
            if nazwa in pomijane:
                continue
            if proces.poll() is not None and proces.returncode != 0:
                return nazwa
        return None

    def zabij(self):
        for _, proces, _ in self.lista:
            if proces.poll() is None:
                proces.kill()
        for _, proces, _ in self.lista:
            try:
                proces.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass

    def czekaj(self, limit=60):
        koniec = time.time() + limit
        for nazwa, proces, _ in self.lista:
            try:
                proces.wait(timeout=max(0.1, koniec - time.time()))
            except subprocess.TimeoutExpired:
                raise BladBrokera(f"Proces {nazwa} nie zakończył się po przetwarzaniu.")

    def zamknij_logi(self):
        for _, _, plik in self.lista:
            plik.close()

    # logi wszystkich procesow (do logu aplikacji) i opis bledu zgloszonego przez proces z modelem
    def zbierz_logi(self):
        opis_bledu = None
        for nazwa, _, plik in self.lista:
            plik.flush()
            tekst = (self.folder_logow / f"{nazwa}.log").read_text(encoding="utf-8", errors="replace").strip()
            if not tekst:
                continue
            log.info("Log procesu %s:\n%s", nazwa, tekst[-4000:])
            for linijka in tekst.splitlines():
                if linijka.startswith("BLAD: "):
                    opis_bledu = linijka[len("BLAD: "):]
        return opis_bledu


# linijki ze stdout brokera czytamy w osobnym watku, zeby glowny mogl w tym czasie pilnowac procesow
def czytaj_linijki(strumien, kolejka):
    for linijka in iter(strumien.readline, b""):
        kolejka.put(linijka.decode("utf-8", errors="replace").strip())
    kolejka.put(None)


# ---------- caly film ----------

# to samo co dawniej przetworz_film, tylko przez brokera
# wejscie, sciezka_dzwieku (osobny MP3 albo None) i zdjecia_reportera to zwykle (odszyfrowane) pliki
# postep = funkcja z procentem (0-100)
# zwraca slownik ze statystykami
def przetworz_film(wejscie, wyjscie, ustawienia, zdjecia_reportera=(), postep=None, sciezka_dzwieku=None):
    zbuduj_programy()
    wyjscie = Path(wyjscie)
    info = ffmpeg.odczytaj_film(wejscie)
    # yuv420p wymaga parzystych wymiarow
    szer = info["szerokosc"] // 2 * 2
    wys = info["wysokosc"] // 2 * 2
    fps = min(info["fps"], MAKS_FPS)
    dlugosc = info["dlugosc"] if sciezka_dzwieku is not None else None
    zrodlo_dzwieku = sciezka_dzwieku if sciezka_dzwieku is not None else wejscie
    wszystkie_klatki = max(1, int(info["dlugosc"] * fps))
    # mowa tylko, jak jest co rozpoznawac
    z_mowa = ustawienia.moduluj_glos and ffmpeg.ma_dzwiek(zrodlo_dzwieku)

    id_zadania = uuid.uuid4().hex[:12]
    port = wolny_port()
    folder_roboczy = Path(tempfile.mkdtemp(prefix="chillicenzo_broker_"))
    plik_statystyk = folder_roboczy / "statystyki.json"
    plik_mowy = folder_roboczy / "mowa.json"
    plik_obrazu = wyjscie.with_name(wyjscie.stem + "_obraz" + wyjscie.suffix)
    plik_dzwieku = wyjscie.with_name(wyjscie.stem + "_dzwiek.m4a")
    log.info("Broker: film %dx%d, %.2f kl/s, ok. %d klatek, RTSP na porcie %d, twarze=%s, tekst=%s, mowa=%s",
             szer, wys, fps, wszystkie_klatki, port, ustawienia.rozmazuj_twarze, ustawienia.rozmazuj_tekst, z_mowa)

    procesy = Procesy(folder_roboczy)
    start = time.time()
    try:
        # 1. broker (tworzy pamiec wspolna i rure, wiec startuje pierwszy)
        broker = procesy.uruchom("broker", [
            program("broker"), "--id", id_zadania,
            "--twarze", "1" if ustawienia.rozmazuj_twarze else "0",
            "--tekst", "1" if ustawienia.rozmazuj_tekst else "0",
            "--audio", "1" if z_mowa else "0",
            "--cenzorzy", str(CENZORZY), "--statystyki", str(plik_statystyk),
        ], stdout=subprocess.PIPE)
        linijki = queue.Queue()
        threading.Thread(target=czytaj_linijki, args=(broker.stdout, linijki), daemon=True).start()
        pierwsza = linijki.get(timeout=30)
        if pierwsza is None or not pierwsza.startswith("BROKER gotowy"):
            raise BladBrokera(f"Broker nie wystartował: {pierwsza}")

        # 2. koder: surowe klatki z wyjscia -> plik obrazu (dzwiek dolaczamy na koncu)
        koder = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{szer}x{wys}",
                 "-r", f"{fps:.3f}", "-i", "pipe:0"]
        if ustawienia.rozdzielczosc_wyjscia is not None:
            koder += ["-vf", f"scale={ustawienia.rozdzielczosc_wyjscia[0]}:{ustawienia.rozdzielczosc_wyjscia[1]}"]
            koder += ffmpeg.opcje_kodera(*ustawienia.rozdzielczosc_wyjscia)
        else:
            koder += ffmpeg.opcje_kodera(szer, wys)
        koder += ["-pix_fmt", "yuv420p", str(plik_obrazu)]
        proces_kodera = procesy.uruchom("koder", koder, stdin=subprocess.PIPE)

        # 3. wyjscie pisze prosto do kodera
        procesy.uruchom("wyjscie", [program("wyjscie"), "--id", id_zadania], stdout=proces_kodera.stdin)
        proces_kodera.stdin.close()

        # 4. cenzorzy
        for i in range(CENZORZY):
            procesy.uruchom(f"cenzor{i + 1}", [program("cenzor"), "--id", id_zadania])

        # 5. procesy z modelami (Python)
        wspolne = [sys.executable, "-m", "chillicenzo.potoki.broker.pracownik", "--id", id_zadania,
                   "--fps", f"{fps:.3f}", "--szerokosc", str(szer), "--wysokosc", str(wys)]
        if ATRAPY:
            wspolne += ["--atrapy", ATRAPY]
        srodowisko = dict(os.environ, PYTHONIOENCODING="utf-8")
        if ustawienia.rozmazuj_twarze:
            polecenie = wspolne + ["--rola", "twarze"]
            for zdjecie in zdjecia_reportera:
                polecenie += ["--zdjecie", str(zdjecie)]
            procesy.uruchom("twarze", polecenie, cwd=FOLDER_PROJEKTU, env=srodowisko)
        if ustawienia.rozmazuj_tekst:
            procesy.uruchom("tekst", wspolne + ["--rola", "tekst"], cwd=FOLDER_PROJEKTU, env=srodowisko)
        if z_mowa:
            procesy.uruchom("mowa", wspolne + ["--rola", "mowa", "--wynik", str(plik_mowy)],
                            cwd=FOLDER_PROJEKTU, env=srodowisko)

        # 6. producent: zaczyna strumien RTSP, jak broker powie, ze wszyscy sa gotowi
        producent = [program("producent"), "--id", id_zadania, "--film", str(wejscie),
                     "--szerokosc", str(szer), "--wysokosc", str(wys), "--fps", f"{fps:.3f}",
                     "--audio", "1" if z_mowa else "0", "--port", str(port)]
        if sciezka_dzwieku is not None:
            producent += ["--dzwiek", str(sciezka_dzwieku), "--dlugosc", f"{dlugosc:.3f}"]
        procesy.uruchom("producent", producent)

        # --- czekamy na koniec, pokazujac postep ---
        ostatni_procent = -1
        while True:
            try:
                linijka = linijki.get(timeout=0.5)
            except queue.Empty:
                linijka = ""
            if linijka is None:
                break  # broker skonczyl
            if linijka.startswith("POSTEP "):
                procent = min(98, int(linijka.split()[1]) * 100 // wszystkie_klatki)
                if postep is not None and procent != ostatni_procent:
                    postep(procent)
                    ostatni_procent = procent
            elif linijka.startswith("BLAD"):
                raise BladBrokera(linijka[5:])
            elif linijka:
                log.info("Broker: %s", linijka)
            # proces, ktory padl jeszcze przed polaczeniem z brokerem (broker czekalby na niego do limitu)
            padniety = procesy.padniety(pomijane=("broker",))
            if padniety is not None:
                raise BladBrokera(f"Proces {padniety} zakończył się błędem.")

        broker.wait()
        if broker.returncode != 0:
            raise BladBrokera("Broker zakończył się błędem.")
        procesy.czekaj()
        padniety = procesy.padniety()
        if padniety is not None:
            raise BladBrokera(f"Proces {padniety} zakończył się błędem.")
        statystyki = json.loads(plik_statystyk.read_text(encoding="utf-8"))
        log.info("Broker: obraz gotowy w %.1f s, %s", time.time() - start, statystyki)

        # --- dzwiek ---
        przedzialy = []
        if z_mowa:
            przedzialy = json.loads(plik_mowy.read_text(encoding="utf-8"))["przedzialy"]
        filtr = None
        if ustawienia.moduluj_glos:
            filtr = glos.filtr_dzwieku(przedzialy, ustawienia.przesuniecie_poltonow)
        if filtr is not None and ffmpeg.przygotuj_dzwiek(zrodlo_dzwieku, plik_dzwieku, filtr):
            ffmpeg.dolacz_dzwiek(plik_obrazu, plik_dzwieku, wyjscie, kopiuj=True, dlugosc=dlugosc)
        else:
            # dzwiek bez zmian (albo film bez dzwieku)
            ffmpeg.dolacz_dzwiek(plik_obrazu, zrodlo_dzwieku, wyjscie, dlugosc=dlugosc)
    except BaseException as blad:
        procesy.zabij()
        opis = procesy.zbierz_logi()
        wyjscie.unlink(missing_ok=True)
        if isinstance(blad, BladBrokera) and opis:
            # opis bledu z procesu z modelem jest bardziej zrozumialy niz "proces zglosil blad"
            raise BladBrokera(opis) from blad
        raise
    else:
        procesy.zbierz_logi()
    finally:
        procesy.zamknij_logi()
        plik_obrazu.unlink(missing_ok=True)
        plik_dzwieku.unlink(missing_ok=True)
        shutil.rmtree(folder_roboczy, ignore_errors=True)

    if postep is not None:
        postep(100)
    return {
        "klatki": statystyki["klatki"],
        "zamaskowane_twarze": statystyki["twarze"],
        "klatki_z_tekstem": statystyki["klatki_z_tekstem"],
        "wyciszenia": len(przedzialy),
        "usuniete_slowa": sum(p.get("slowa", 0) for p in przedzialy),
        "wyciszone": [f"{p['entity_type']} {p['start_sec']:.1f}-{p['end_sec']:.1f} s" for p in przedzialy],
        "czasy_ms": statystyki.get("czasy_ms", {}),
    }
