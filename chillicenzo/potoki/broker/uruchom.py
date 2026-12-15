# przetwarzanie filmu przez brokera: ten modul uruchamia wszystkie procesy potoku i pilnuje ich do konca
# film nie jest liczony w procesie aplikacji, tylko w kilku osobnych procesach, ktore pracuja naraz:
#
#   producent.exe:  film (+ MP3) albo kamera -> strumien RTSP -> klatki i dzwiek w pamieci wspolnej
#   broker.exe:     kazda klatka naraz do procesu twarzy i procesu tekstu, dzwiek do procesu mowy
#   pracownik.py:   modele (twarze, tekst, mowa), kazdy w osobnym procesie, odsylaja tylko ramki
#   cenzor.exe x2:  pikselizacja ramek w klatce (dopiero jak twarze i tekst oddadza ramki tej klatki)
#   wyjscie.exe:    klatki po kolei -> ffmpeg (koder) -> plik wyniku albo strumien RTSP
#
# dzwiek idzie jedna z dwoch drog:
# - z opcja "Glos" (i gdy film ma dzwiek): proces mowy oddaje ocenzurowany dzwiek rura, a drugi ffmpeg
#   (muxer) laczy go na biezaco z zakodowanym obrazem,
# - bez niej: koder zapisuje sam obraz, a na koncu dolaczamy do niego dzwiek z oryginalu bez zmian
#   (na zywo nie ma "na koncu", wiec proces mowy dziala wtedy bez analizy: oryginalny dzwiek idzie
#   ta sama rura do muxera, zgrany z obrazem)
# jak cokolwiek sie nie uda, zabijamy wszystkie procesy i zadanie konczy sie bledem (bez wyniku):
# lepiej nie oddac nic niz film ocenzurowany tylko czesciowo

import _winapi
import ctypes
import hashlib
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

from chillicenzo.dane import szyfrowanie
from chillicenzo.kontrakty import MAKS_DLUGOSC_FILMU_S, TOLERANCJA_DLUGOSCI_S
from chillicenzo.logi import ukryj_haslo
from chillicenzo.potoki import ffmpeg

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
# dlugosc kawalka mowy dla Whispera (s): w trybie na zywo krotszy, bo widz czeka na caly kawalek,
# zanim uslyszy dzwiek (Whisper liczy ok. 10x szybciej niz czas rzeczywisty, wiec ma zapas)
CHUNK_S = 5.0
CHUNK_S_NA_ZYWO = 3.0
# gcc z MSYS2, jak nie ma go w PATH
GCC_MSYS = Path("C:/msys64/ucrt64/bin/gcc.exe")
# bez okienek konsoli dla procesow
BEZ_OKNA = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# jak producent dekoduje strumien: "cpu" albo nazwa -hwaccel ffmpeg (d3d11va, cuda)
# zmienna CHILLICENZO_DEKODOWANIE nadpisuje (np. "cpu", jak karta sprawia klopoty)
DEKODOWANIE = os.environ.get("CHILLICENZO_DEKODOWANIE", "d3d11va")

# po zatrzymaniu strumienia tyle sekund czekamy, az potok dokonczy kolejke i zapisze wynik
LIMIT_DOKONCZENIA_S = 30


# blad potoku z opisem dla uzytkownika (aplikacja pokazuje go jako przyczyne nieudanego zadania)
class BladBrokera(Exception):
    pass


# uzytkownik zatrzymal zadanie, zanim cokolwiek powstalo (np. jeszcze w trakcie wczytywania modeli)
class Zatrzymano(BladBrokera):
    pass


# nazwane zdarzenie Windows do zatrzymania producenta (patrz --stop w producent.c)
# po co zdarzenie, a nie zabicie procesu: producent ma skonczyc nadawanie normalnie, zeby reszta potoku
# dokonczyla klatki, ktore juz ma, i wynik byl poprawnym, kompletnym plikiem
class ZdarzenieStopu:
    def __init__(self, id_zadania):
        self.nazwa = f"Local\\chillicenzo_stop_{id_zadania}"
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel32.CreateEventW.restype = ctypes.c_void_p
        self.kernel32.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p]
        self.kernel32.SetEvent.argtypes = [ctypes.c_void_p]
        self.kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        # reczne (zostaje zapalone), na poczatku zgaszone
        self.uchwyt = self.kernel32.CreateEventW(None, True, False, self.nazwa)
        if not self.uchwyt:
            raise BladBrokera("Nie udało się utworzyć zdarzenia zatrzymania.")

    def zapal(self):
        self.kernel32.SetEvent(self.uchwyt)

    def zamknij(self):
        if self.uchwyt:
            self.kernel32.CloseHandle(self.uchwyt)
            self.uchwyt = None


# ---------- kompilacja programow w C ----------

# sciezka kompilatora gcc: z PATH albo ze zwyklego miejsca instalacji MSYS2
def gcc():
    znaleziony = shutil.which("gcc")
    if znaleziony:
        return znaleziony
    if GCC_MSYS.exists():
        return str(GCC_MSYS)
    raise BladBrokera("Brak kompilatora gcc (MSYS2) do zbudowania brokera. Zainstaluj go według README.")


# suma zrodel programu (plik .c + wspolny naglowek); konce linii pomijamy, bo git moze je zamienic
def suma_zrodel(nazwa):
    suma = hashlib.sha256()
    for plik in (FOLDER / f"{nazwa}.c", FOLDER / "protokol.h"):
        suma.update(plik.read_bytes().replace(b"\r\n", b"\n"))
    return suma.hexdigest()


# programy brokera budujemy sami przy pierwszym uzyciu (i po kazdej zmianie zrodel)
# obok kazdego programu lezy plik .sha256 z suma zrodel, z ktorych powstal: gotowe programy dolaczone
# do paczki dzialaja wiec bez gcc (daty plikow po rozpakowaniu albo pobraniu z gita nic nie mowia)
def zbuduj_programy():
    FOLDER_PROGRAMOW.mkdir(exist_ok=True)
    for nazwa in PROGRAMY:
        zrodlo = FOLDER / f"{nazwa}.c"
        program = FOLDER_PROGRAMOW / f"{nazwa}.exe"
        plik_sumy = FOLDER_PROGRAMOW / f"{nazwa}.sha256"
        suma = suma_zrodel(nazwa)
        if program.exists() and plik_sumy.exists() and plik_sumy.read_text(encoding="ascii").strip() == suma:
            continue
        log.info("Kompilacja %s...", program.name)
        # -static: program nie potrzebuje bibliotek MSYS2 w PATH
        wynik = subprocess.run([gcc(), "-O2", "-static", "-o", str(program), str(zrodlo)],
                               capture_output=True, text=True, errors="replace", creationflags=BEZ_OKNA)
        if wynik.returncode != 0:
            raise BladBrokera(f"Nie udało się zbudować {program.name}: {wynik.stderr[-300:]}")
        plik_sumy.write_text(suma, encoding="ascii")


# pelna sciezka zbudowanego programu brokera
def program(nazwa):
    return str(FOLDER_PROGRAMOW / f"{nazwa}.exe")


# wolny port na serwer RTSP producenta (system sam wybiera wolny, gdy prosimy o port 0)
def wolny_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------- procesy ----------

# wszystkie procesy jednego zadania w jednym miejscu, zeby dalo sie je razem sprawdzic, zabic i zebrac logi
# kazdy proces pisze swoje bledy (stderr) do osobnego pliku w folderze roboczym zadania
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

    # po bledzie: konczymy wszystko od razu (potok bez jednego procesu i tak by nie ruszyl dalej)
    def zabij(self):
        for _, proces, _ in self.lista:
            if proces.poll() is None:
                proces.kill()
        for _, proces, _ in self.lista:
            try:
                proces.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass

    # po udanym przetwarzaniu: procesy koncza sie same, czekamy na nie najwyzej limit sekund lacznie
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
            # ffmpeg w bledach podaje adres zrodla, a ten moze miec haslo
            tekst = ukryj_haslo(tekst)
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


# czekamy, az proces mowy otworzy serwer rury wyjsciowej audio (przed uruchomieniem kodera ffmpeg)
def czekaj_na_rure(sciezka, procesy, limit_s=30.0):
    koniec = time.time() + limit_s
    while time.time() < koniec:
        padniety = procesy.padniety(pomijane=("broker",))
        if padniety is not None:
            raise BladBrokera(f"Proces {padniety} zakończył się błędem.")
        try:
            _winapi.WaitNamedPipe(sciezka, 50)
            return
        except FileNotFoundError:
            time.sleep(0.05)
        except OSError:
            return
    raise BladBrokera("Nie udało się otworzyć rury wyjściowej audio na czas.")


# czy wynik o rozmiarze docelowa (szer, wys) mozna zrobic od razu w producencie: tylko zmniejszanie
# i te same proporcje (inaczej zostaje jak bylo: potok liczy oryginal, a skaluje koder)
def czy_zmniejszyc_w_producencie(szer, wys, docelowa):
    szer_doc, wys_doc = docelowa
    if szer_doc % 2 or wys_doc % 2 or szer_doc >= szer or wys_doc >= wys:
        return False
    return abs(szer_doc / wys_doc - szer / wys) < 0.01


# najdluzszy bok obrazu, na ktorym szukamy tekstu: to samo co MAKS_BOK w potoki/wideo/tekst.py
# (tamten modul wczytuje OpenCV, wiec tutaj go nie importujemy; przy zmianie trzeba poprawic obie liczby)
BOK_TEKSTU = 1920


# rozmiar klatek, na ktorych liczy caly potok, gdy wynik ma byc mniejszy niz oryginal
# zwraca (szer, wys, czy koder ma jeszcze skalowac do rozmiaru docelowego)
# bez tekstu zmniejszamy od razu do rozmiaru wyniku; z tekstem nie schodzimy ponizej MAKS_BOK (1920),
# bo drobne napisy (grzbiety ksiazek, tabliczki) po zmniejszeniu do 720p sa nie do wykrycia i zostawaly
# nierozmazane, choc w wyniku dalo sie je przeczytac - ten sam film zapisany w 4K mial je rozmazane
def rozmiar_potoku(szer, wys, docelowa, z_tekstem):
    if not czy_zmniejszyc_w_producencie(szer, wys, docelowa):
        return szer, wys, True
    if not z_tekstem or max(docelowa) >= BOK_TEKSTU:
        return docelowa[0], docelowa[1], False
    if max(szer, wys) <= BOK_TEKSTU:
        return szer, wys, True
    skala = BOK_TEKSTU / max(szer, wys)
    return round(szer * skala / 2) * 2, round(wys * skala / 2) * 2, True


# do ilu sekund przycinamy wynik (None = bez przycinania)
# film z pliku: nigdy dluzej niz limit wgrywania (30 min), nawet jak metadane pliku podaja krotszy czas,
#   a plik ma naprawde wiecej (spreparowany albo uszkodzony kontener) - przycina juz nadajnik w producencie
# z osobnym MP3: dodatkowo do dlugosci obrazu (MP3 bywa dluzsze od filmu)
# strumien RTSP: bez limitu (to nie jest wgrywany film)
def dlugosc_wyniku(dlugosc_filmu, z_pliku, sciezka_dzwieku=None):
    if not z_pliku:
        return dlugosc_filmu if (sciezka_dzwieku is not None and dlugosc_filmu is not None) else None
    limit = MAKS_DLUGOSC_FILMU_S + TOLERANCJA_DLUGOSCI_S
    if sciezka_dzwieku is not None and dlugosc_filmu is not None:
        return min(dlugosc_filmu, limit)
    return limit


# ---------- caly film ----------

# przetworzenie jednego filmu albo strumienia od poczatku do konca (wola to uslugi/zadania.py)
# wejscie i sciezka_dzwieku (osobny MP3 albo None) to zwykle pliki albo adresy http://127.0.0.1:... jawnej tresci
# (patrz dane/serwer_plikow.py), zdjecia_reportera to pliki zwykle albo zaszyfrowane (proces twarzy
# odszyfrowuje je w pamieci)
# rtsp_url = opcjonalny bezposredni strumien RTSP zamiast pliku wejscie
# wyjscie_rtsp = cel strumieniowy RTSP (tryb na zywo): z plikiem wyjscie wynik idzie naraz na serwer i do pliku
#                (fragmentowany MP4, dzwiek AAC), a plik z dysku (wejscie) nadajemy w tempie rzeczywistym
# postep = funkcja z procentem (0-100)
# stan = funkcja ze slownikiem, wolana co sekunde w trakcie pracy: {"opoznienie_s", "opoznienie_maks_s"}
#        (ile sekund klatki spedzaja w potoku: od odebrania ze zrodla do oddania koderowi)
# zatrzymaj = threading.Event: po zapaleniu zrodlo sie konczy, a potok dokancza to, co juz ma (wynik jest
#             kompletny); przed startem strumienia (wczytywanie modeli) konczymy od razu wyjatkiem Zatrzymano
# zwraca slownik ze statystykami
def przetworz_film(wejscie, wyjscie, ustawienia, zdjecia_reportera=(), postep=None, sciezka_dzwieku=None,
                   rtsp_url=None, wyjscie_rtsp=None, stan=None, zatrzymaj=None):
    zbuduj_programy()
    if wejscie is None and rtsp_url is None:
        raise BladBrokera("Podaj plik wejściowy albo adres RTSP.")
    wyjscie = Path(wyjscie) if wyjscie is not None else None
    zrodlo_info = rtsp_url if rtsp_url is not None else wejscie
    info = ffmpeg.odczytaj_film(zrodlo_info, wymagaj_dlugosci=(rtsp_url is None))
    szer_raw, wys_raw, fps_raw, dlugosc_filmu = info["szerokosc"], info["wysokosc"], info["fps"], info["dlugosc"]
    # film z telefonu ma zapisany obrot; przez wewnetrzny RTSP idzie obraz bez tego znacznika,
    # wiec obraca go producent (obcy strumien RTSP przychodzi juz ustawiony jak trzeba)
    obrot = info["obrot"] if rtsp_url is None else 0
    # yuv420p wymaga parzystych wymiarow
    szer = szer_raw // 2 * 2
    wys = wys_raw // 2 * 2
    # mniejszy wynik niz oryginal: zmniejsza juz producent, wiec caly potok liczy mniejsze klatki
    # (film 4K zapisywany w 1080p to 4 razy mniej danych na kazdym etapie, a ramki i tak trafiaja w wynik)
    skaluj_w_koderze = ustawienia.rozdzielczosc_wyjscia is not None
    if skaluj_w_koderze:
        szer, wys, skaluj_w_koderze = rozmiar_potoku(szer, wys, ustawienia.rozdzielczosc_wyjscia,
                                                     ustawienia.rozmazuj_tekst)
    fps = min(fps_raw, MAKS_FPS)
    dlugosc = dlugosc_wyniku(dlugosc_filmu, rtsp_url is None, sciezka_dzwieku)
    zrodlo_dzwieku = sciezka_dzwieku if sciezka_dzwieku is not None else zrodlo_info
    if dlugosc_filmu is not None and dlugosc is not None:
        dlugosc_filmu = min(dlugosc_filmu, dlugosc)
    wszystkie_klatki = max(1, int(dlugosc_filmu * fps)) if dlugosc_filmu is not None else None
    na_zywo = wyjscie_rtsp is not None
    ma_dzwiek = ffmpeg.ma_dzwiek(zrodlo_dzwieku)
    # mowa tylko, jak jest co rozpoznawac
    z_mowa = ustawienia.moduluj_glos and ma_dzwiek
    # na zywo bez opcji "Glos": oryginalny dzwiek przez proces mowy bez analizy (patrz opis na gorze)
    przepusc_dzwiek = na_zywo and not ustawienia.moduluj_glos and ma_dzwiek
    # dzwiek idzie na biezaco rura z procesu mowy do muxera
    dzwiek_rura = z_mowa or przepusc_dzwiek

    id_zadania = uuid.uuid4().hex[:12]
    port = wolny_port()
    folder_roboczy = Path(tempfile.mkdtemp(prefix="chillicenzo_broker_"))
    plik_statystyk = folder_roboczy / "statystyki.json"
    plik_mowy = folder_roboczy / "mowa.json"
    rura_audio = rf"\\.\pipe\chillicenzo_audio_out_{id_zadania}"
    # plik_obrazu = tymczasowy plik z samym obrazem, do ktorego na koncu dolaczymy dzwiek z oryginalu
    # nie jest potrzebny, gdy dzwiek idzie na biezaco z procesu mowy albo gdy nadajemy na zywo
    bez_dolaczania = dzwiek_rura or na_zywo
    plik_obrazu = (wyjscie.with_name(wyjscie.stem + "_obraz" + wyjscie.suffix)
                   if (not bez_dolaczania and wyjscie is not None) else None)
    chunk_s = CHUNK_S_NA_ZYWO if na_zywo else CHUNK_S
    opcje_wyjscia = ffmpeg.opcje_wyjscia(wyjscie, wyjscie_rtsp)
    kodek_audio = ffmpeg.KODEK_AUDIO_NA_ZYWO if na_zywo else ffmpeg.KODEK_AUDIO
    log.info("Broker: film %dx%d, %.2f kl/s, klatek ~%s, RTSP %s, wyjscie RTSP %s, twarze=%s, tekst=%s, mowa=%s, "
             "oryginalny dzwiek na zywo=%s",
             szer, wys, fps, wszystkie_klatki if wszystkie_klatki is not None else "live",
             ukryj_haslo(rtsp_url) if rtsp_url else f"port {port}",
             ukryj_haslo(wyjscie_rtsp) if wyjscie_rtsp else "-",
             ustawienia.rozmazuj_twarze, ustawienia.rozmazuj_tekst, z_mowa, przepusc_dzwiek)

    procesy = Procesy(folder_roboczy)
    start = time.time()
    stop = ZdarzenieStopu(id_zadania)
    wystartowal = False   # broker wyslal START (modele gotowe, zrodlo nadaje)
    czas_stopu = None     # kiedy zapalilismy zdarzenie zatrzymania
    try:
        # 1. broker (tworzy pamiec wspolna i rure, wiec startuje pierwszy)
        broker = procesy.uruchom("broker", [
            program("broker"), "--id", id_zadania,
            "--twarze", "1" if ustawienia.rozmazuj_twarze else "0",
            "--tekst", "1" if ustawienia.rozmazuj_tekst else "0",
            "--audio", "1" if dzwiek_rura else "0",
            "--cenzorzy", str(CENZORZY), "--statystyki", str(plik_statystyk),
        ], stdout=subprocess.PIPE)
        linijki = queue.Queue()
        threading.Thread(target=czytaj_linijki, args=(broker.stdout, linijki), daemon=True).start()
        pierwsza = linijki.get(timeout=30)
        if pierwsza is None or not pierwsza.startswith("BROKER gotowy"):
            raise BladBrokera(f"Broker nie wystartował: {pierwsza}")

        # 2. cenzorzy
        for i in range(CENZORZY):
            procesy.uruchom(f"cenzor{i + 1}", [program("cenzor"), "--id", id_zadania])

        # 3. procesy z modelami (Python) - mowa startuje przed koderem, zeby otworzyc rure audio
        wspolne = [sys.executable, "-m", "chillicenzo.potoki.broker.pracownik", "--id", id_zadania,
                   "--fps", f"{fps:.3f}", "--szerokosc", str(szer), "--wysokosc", str(wys)]
        if na_zywo:
            wspolne += ["--na-zywo"]
        # procesy z modelami czytaja zaszyfrowane zdjecia reportera tym samym kluczem (sciezka, nie sam klucz)
        srodowisko = dict(os.environ, PYTHONIOENCODING="utf-8")
        srodowisko[szyfrowanie.ZMIENNA_KLUCZA] = str(szyfrowanie.PLIK_KLUCZA)
        if ustawienia.rozmazuj_twarze:
            polecenie = wspolne + ["--rola", "twarze"]
            for zdjecie in zdjecia_reportera:
                polecenie += ["--zdjecie", str(zdjecie)]
            procesy.uruchom("twarze", polecenie, cwd=FOLDER_PROJEKTU, env=srodowisko)
        if ustawienia.rozmazuj_tekst:
            procesy.uruchom("tekst", wspolne + ["--rola", "tekst"], cwd=FOLDER_PROJEKTU, env=srodowisko)
        if dzwiek_rura:
            polecenie_mowy = wspolne + [
                "--rola", "mowa", "--wynik", str(plik_mowy),
                "--chunk-s", str(chunk_s),
                "--poltony", str(ustawienia.przesuniecie_poltonow),
                "--rura-audio-wyj", rura_audio,
            ]
            if przepusc_dzwiek:
                polecenie_mowy += ["--bez-analizy"]
            procesy.uruchom("mowa", polecenie_mowy, cwd=FOLDER_PROJEKTU, env=srodowisko)
            czekaj_na_rure(rura_audio, procesy)

        # 4. koder: surowe klatki z wyjscia; przy dzwieku z rury koder koduje obraz do Matroski, a osobny
        #    muxer laczy go bez przekodowania (-c:v copy) z live audio z rury mowy — dzieki temu
        #    wyjscie nigdy nie blokuje sie w oczekiwaniu na pierwszy kawalek z Whispera
        koder = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "yuv420p",
                 "-s", f"{szer}x{wys}", "-r", f"{fps:.3f}", "-i", "pipe:0", "-map", "0:v:0"]
        if skaluj_w_koderze:
            koder += ["-vf", f"scale={ustawienia.rozdzielczosc_wyjscia[0]}:{ustawienia.rozdzielczosc_wyjscia[1]}"]
            opcje_kodera = ffmpeg.opcje_kodera(*ustawienia.rozdzielczosc_wyjscia)
        else:
            opcje_kodera = ffmpeg.opcje_kodera(szer, wys)
        koder += opcje_kodera
        if na_zywo:
            koder += ffmpeg.opcje_na_zywo(fps, opcje_kodera)
        koder += ["-pix_fmt", "yuv420p"]
        if dzwiek_rura:
            koder += ["-f", "matroska", "pipe:1"]
            proces_kodera = procesy.uruchom("koder", koder, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            muxer = [
                "ffmpeg", "-y", "-v", "error",
                "-thread_queue_size", "1024",
                "-f", "matroska", "-i", "pipe:0",
                "-analyzeduration", "0", "-probesize", "32",
                "-thread_queue_size", "1024",
                "-f", "f32le", "-ar", "16000", "-ac", "1", "-i", rura_audio,
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "copy",
                *kodek_audio,
            ]
            if dlugosc is not None:
                muxer += ["-t", f"{dlugosc:.3f}"]
            muxer += opcje_wyjscia
            proces_muxera = procesy.uruchom("muxer", muxer, stdin=subprocess.PIPE)

            # obraz z kodera do muxera przepisujemy sami, dwoma watkami z kolejka pomiedzy:
            # gdyby polaczyc je rura wprost, muxer czekajacy na dzwiek wstrzymywalby koder,
            # a przez niego caly potok (kolejka przyjmuje obraz, nawet gdy muxer chwilowo nie czyta)
            kolejka_wideo = queue.Queue()

            def czytaj_wideo():
                try:
                    while True:
                        dane = proces_kodera.stdout.read(65536)
                        if not dane:
                            break
                        kolejka_wideo.put(dane)
                except OSError:
                    pass
                finally:
                    kolejka_wideo.put(None)
                    try:
                        proces_kodera.stdout.close()
                    except OSError:
                        pass

            def pisz_wideo():
                try:
                    while True:
                        dane = kolejka_wideo.get()
                        if dane is None:
                            break
                        proces_muxera.stdin.write(dane)
                except OSError:
                    pass
                finally:
                    try:
                        proces_muxera.stdin.close()
                    except OSError:
                        pass

            threading.Thread(target=czytaj_wideo, name="broker-wideo-czytaj", daemon=True).start()
            threading.Thread(target=pisz_wideo, name="broker-wideo-pisz", daemon=True).start()
        else:
            if plik_obrazu is not None:
                koder += [str(plik_obrazu)]
            else:
                koder += opcje_wyjscia
            proces_kodera = procesy.uruchom("koder", koder, stdin=subprocess.PIPE)

        # 5. wyjscie pisze prosto do kodera
        procesy.uruchom("wyjscie", [program("wyjscie"), "--id", id_zadania], stdout=proces_kodera.stdin)
        proces_kodera.stdin.close()

        # 6. producent: zaczyna strumien RTSP, jak broker powie, ze wszyscy sa gotowi
        producent = [program("producent"), "--id", id_zadania,
                     "--szerokosc", str(szer), "--wysokosc", str(wys), "--fps", f"{fps:.3f}",
                     "--audio", "1" if dzwiek_rura else "0", "--port", str(port), "--dekodowanie", DEKODOWANIE,
                     "--stop", stop.nazwa]
        if rtsp_url is not None:
            producent += ["--rtsp-url", str(rtsp_url)]
        else:
            producent += ["--film", str(wejscie), "--obrot", str(obrot), "--dlugosc", f"{dlugosc:.3f}"]
            if na_zywo:
                producent += ["--tempo-rzeczywiste", "1"]
            if sciezka_dzwieku is not None:
                producent += ["--dzwiek", str(sciezka_dzwieku)]
        procesy.uruchom("producent", producent)

        # --- czekamy na koniec, pokazujac postep ---
        # broker wypisuje na stdout linijki: START (modele gotowe, zrodlo nadaje), POSTEP <nr klatki>,
        # OPOZNIENIE <srednie ms> <najwieksze ms>, BLAD <opis>; koniec linijek = broker skonczyl prace
        ostatni_procent = -1
        while True:
            try:
                linijka = linijki.get(timeout=0.5)
            except queue.Empty:
                linijka = ""
            if linijka is None:
                break  # broker skonczyl
            # zatrzymanie: przed startem od razu konczymy, po starcie zrodlo konczy sie normalnie
            if zatrzymaj is not None and zatrzymaj.is_set() and czas_stopu is None:
                if not wystartowal:
                    raise Zatrzymano("Zatrzymano przed rozpoczęciem strumienia.")
                log.info("Broker: zatrzymanie, dokanczamy to, co jest w potoku")
                stop.zapal()
                czas_stopu = time.time()
            if czas_stopu is not None and time.time() - czas_stopu > LIMIT_DOKONCZENIA_S:
                raise BladBrokera(f"Potok nie zakończył pracy w ciągu {LIMIT_DOKONCZENIA_S} s od zatrzymania.")
            if linijka.startswith("START"):
                wystartowal = True
                log.info("Broker: %s", linijka)
            elif linijka.startswith("OPOZNIENIE "):
                czesci = linijka.split()
                if stan is not None and len(czesci) == 3:
                    stan({"opoznienie_s": int(czesci[1]) / 1000, "opoznienie_maks_s": int(czesci[2]) / 1000})
            elif linijka.startswith("POSTEP "):
                if wszystkie_klatki is not None and postep is not None:
                    procent = min(98, int(linijka.split()[1]) * 100 // wszystkie_klatki)
                    if procent != ostatni_procent:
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
        log.info("Broker: gotowe w %.1f s, %s", time.time() - start, statystyki)

        # --- dzwiek ---
        przedzialy = []
        if z_mowa:
            # dzwiek jest juz w wyniku (muxer), z pliku procesu mowy bierzemy tylko liste wyciszen do statystyk
            przedzialy = json.loads(plik_mowy.read_text(encoding="utf-8"))["przedzialy"]
        elif plik_obrazu is not None:
            # bez modulacji glosu albo bez mowy: przepisujemy oryginalny dzwiek (albo sam obraz)
            ffmpeg.dolacz_dzwiek(plik_obrazu, zrodlo_dzwieku, wyjscie, dlugosc=dlugosc)
    # BaseException, a nie Exception: sprzatamy procesy takze przy przerwaniu programu (np. Ctrl+C)
    except BaseException as blad:
        procesy.zabij()
        opis = procesy.zbierz_logi()
        if wyjscie is not None:
            wyjscie.unlink(missing_ok=True)
        if isinstance(blad, Zatrzymano):
            raise
        # blad po prosbie o zatrzymanie (np. zatrzymano przed pierwsza klatka) to tez zatrzymanie
        if zatrzymaj is not None and zatrzymaj.is_set() and isinstance(blad, BladBrokera):
            raise Zatrzymano(ukryj_haslo(opis or str(blad))) from blad
        if isinstance(blad, BladBrokera) and opis:
            # opis bledu z procesu z modelem jest bardziej zrozumialy niz "proces zglosil blad"
            raise BladBrokera(opis) from blad
        raise
    else:
        procesy.zbierz_logi()
    finally:
        stop.zamknij()
        procesy.zamknij_logi()
        if plik_obrazu is not None:
            plik_obrazu.unlink(missing_ok=True)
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
        "opoznienie_srednie_s": statystyki.get("opoznienie_ms", {}).get("srednio", 0) / 1000,
        "opoznienie_maks_s": statystyki.get("opoznienie_ms", {}).get("maks", 0) / 1000,
        "zatrzymano": bool(statystyki.get("zatrzymano")),
        "zrodlo_przerwane": bool(statystyki.get("zrodlo_przerwane")),
    }
