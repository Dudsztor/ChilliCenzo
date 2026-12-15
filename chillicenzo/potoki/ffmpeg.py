# obsluga ffmpeg i ffprobe: odczyt informacji o filmie, dekodowanie klatek i kodowanie wyniku

import json
import logging
import os
import queue
import subprocess
import tempfile
import threading
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger(__name__)

# po tylu sekundach uznajemy ze ffprobe sie zawiesil
LIMIT_CZASU = 60
# ile sekund strumien RTSP moze milczec (polaczenie albo brak danych), zanim ffprobe sie podda
LIMIT_RTSP_S = 10


# czy to adres strumienia RTSP (a nie plik)
def czy_rtsp(sciezka):
    return str(sciezka).lower().startswith(("rtsp://", "rtsps://"))


# opcje wejscia dla strumienia RTSP: TCP (bez gubienia pakietow) i limit czasu zamiast czekania bez konca
def opcje_rtsp(sciezka):
    if not czy_rtsp(sciezka):
        return []
    return ["-rtsp_transport", "tcp", "-timeout", str(LIMIT_RTSP_S * 1_000_000)]

# najwieksza szerokosc/wysokosc filmu, ktora koduje karta graficzna (NVENC), wieksze koduje procesor
MAKS_BOK_KARTY = 4096

# bufor rury, przez ktora ffmpeg oddaje klatki (bajty)
# zwykla rura z subprocess ma na Windows malutki bufor, ffmpeg i nasz program przekazuja sobie
# po 32 KB i czekaja na siebie 380 razy na klatke 4K, z buforem 1 MB czytanie 4K jest 47 -> 64 kl/s
ROZMIAR_RURY = 1 << 20


# rura z wiekszym buforem na Windows (subprocess nie pozwala podac rozmiaru), zwraca (odczyt, zapis)
def nowa_rura():
    import _winapi
    import msvcrt

    odczyt, zapis = _winapi.CreatePipe(None, ROZMIAR_RURY)
    return msvcrt.open_osfhandle(odczyt, os.O_RDONLY), msvcrt.open_osfhandle(zapis, 0)


# uruchomienie ffmpeg, ktory pisze klatki na wyjscie, zwraca (proces, plik do czytania)
def uruchom_z_rura(polecenie):
    if os.name != "nt":
        # na Linuksie zwykla rura wystarcza
        proces = subprocess.Popen(polecenie, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        return proces, proces.stdout

    plik_odczytu, plik_zapisu = nowa_rura()
    try:
        proces = subprocess.Popen(polecenie, stdout=plik_zapisu, stderr=subprocess.DEVNULL)
    except BaseException:
        os.close(plik_odczytu)
        raise
    finally:
        # koniec do pisania ma juz ffmpeg, u nas musi byc zamkniety, inaczej nie zobaczymy konca filmu
        os.close(plik_zapisu)
    # buffering=0 = czytamy prosto z rury do naszego bufora, bez posrednich kopii
    return proces, open(plik_odczytu, "rb", buffering=0)


# to samo w druga strone: ffmpeg czyta klatki z wejscia, zwraca (proces, plik do pisania)
def uruchom_z_rura_wejscia(polecenie, bledy):
    if os.name != "nt":
        proces = subprocess.Popen(polecenie, stdin=subprocess.PIPE, stderr=bledy)
        return proces, proces.stdin

    plik_odczytu, plik_zapisu = nowa_rura()
    try:
        proces = subprocess.Popen(polecenie, stdin=plik_odczytu, stderr=bledy)
    except BaseException:
        os.close(plik_zapisu)
        raise
    finally:
        os.close(plik_odczytu)
    return proces, open(plik_zapisu, "wb")


# wlasny blad, jak film sie nie nadaje
class BladFilmu(Exception):
    pass


# zamiana tekstu na liczbe, bo ffprobe czasem zwraca "N/A" albo nic
def na_liczbe(tekst):
    try:
        return float(tekst)
    except (TypeError, ValueError):
        return None


# odczytanie informacji o filmie (lub strumieniu RTSP przy wymagaj_dlugosci=False)
def odczytaj_film(sciezka, wymagaj_dlugosci=True):
    # pytamy ffprobe o kodek, rozdzielczosc i dlugosc
    polecenie = ["ffprobe", "-v", "error"]
    polecenie += opcje_rtsp(sciezka)
    polecenie += [
        "-select_streams", "v:0",
        "-show_entries", "stream=codec_name,width,height,duration,r_frame_rate,avg_frame_rate:stream_side_data=rotation"
        ":format=duration",
        "-of", "json", str(sciezka),
    ]
    try:
        wynik = subprocess.run(polecenie, capture_output=True, text=True, timeout=LIMIT_CZASU)
    except FileNotFoundError:
        # nie ma ffprobe na komputerze albo nie ma go w PATH
        raise BladFilmu("Nie znaleziono programu ffprobe. Zainstaluj FFmpeg i dodaj go do PATH.")
    except subprocess.TimeoutExpired:
        # ffprobe sie zawiesil, pewnie przez uszkodzony plik
        raise BladFilmu("Odczyt pliku trwał zbyt długo. Plik może być uszkodzony.")

    # ffprobe sie wywalil = plik to nie film albo jest uszkodzony (albo strumien nie odpowiada)
    if wynik.returncode != 0:
        if czy_rtsp(sciezka):
            raise BladFilmu("Nie udało się połączyć ze strumieniem RTSP. Sprawdź adres, login i hasło "
                            "oraz czy źródło nadaje.")
        raise BladFilmu("Nie udało się odczytać pliku. Może to nie jest film?")

    # ffprobe zwraca jsona, zamieniamy go na slownik
    try:
        dane = json.loads(wynik.stdout)
    except json.JSONDecodeError:
        raise BladFilmu("Nie udało się odczytać informacji o filmie.")

    # brak sciezki wideo = np. sam dzwiek
    if not dane.get("streams"):
        raise BladFilmu("Plik nie zawiera obrazu.")

    obraz = dane["streams"][0]

    # dlugosc bierzemy z kontenera, a jak jej tam nie ma to ze sciezki wideo
    dlugosc = na_liczbe(dane.get("format", {}).get("duration"))
    if dlugosc is None:
        dlugosc = na_liczbe(obraz.get("duration"))
    if dlugosc is None and wymagaj_dlugosci:
        raise BladFilmu("Nie udało się ustalić długości filmu. Plik może być uszkodzony.")

    # bez rozdzielczosci tez nic nie zrobimy
    if not obraz.get("width") or not obraz.get("height"):
        raise BladFilmu("Nie udało się ustalić rozdzielczości filmu.")

    # filmy z telefonu maja obraz zapisany "bokiem" albo do gory nogami i tylko znacznik obrotu,
    # ffmpeg przy dekodowaniu sam go obraca, wiec podajemy rozmiar juz po obrocie
    obrot = odczytaj_obrot(obraz)
    szerokosc = int(obraz["width"])
    wysokosc = int(obraz["height"])
    if obrot in (90, 270):
        szerokosc, wysokosc = wysokosc, szerokosc

    # bierzemy tylko to co nas interesuje
    return {
        "kodek": obraz.get("codec_name", ""),
        "szerokosc": szerokosc,
        "wysokosc": wysokosc,
        # o ile stopni (zgodnie z zegarem) trzeba obrocic zapisany obraz: 0, 90, 180 albo 270
        "obrot": obrot,
        "dlugosc": dlugosc,
        # avg_frame_rate = prawdziwa srednia liczba klatek
        # r_frame_rate w filmach z telefonu bywa zawyzone (np. 120 przy nagraniu 30 kl/s),
        # wtedy przetwarzalismy kazda klatke 4 razy, wiec bierzemy je tylko jak sredniej nie ma
        "fps": odczytaj_fps(obraz.get("avg_frame_rate"), odczytaj_fps(obraz.get("r_frame_rate"))),
    }


# obrot ze znacznika filmu (display matrix), tak samo jak liczy go ffmpeg przy automatycznym obracaniu
# ffprobe podaje np. -90 dla filmu nagranego pionowo telefonem, to znaczy obrot o 90 zgodnie z zegarem
def odczytaj_obrot(obraz):
    for dane in obraz.get("side_data_list", []):
        kat = na_liczbe(dane.get("rotation"))
        if kat is not None:
            return int(round(-kat / 90)) % 4 * 90
    return 0


# ffprobe podaje klatki na sekunde jako ulamek, np. "30000/1001"
# jak sie nie da odczytac (np. "0/0"), zwracamy domyslna wartosc, standardowo typowe 25
def odczytaj_fps(tekst, domyslna=25.0):
    try:
        licznik, mianownik = tekst.split("/")
        fps = float(licznik) / float(mianownik)
    except (AttributeError, ValueError, ZeroDivisionError):
        return domyslna
    if fps <= 0:
        return domyslna
    return fps


# czy przez rure mozna wysylac klatki w formacie yuv420p (wymaga parzystej szerokosci i wysokosci)
# yuv420p to polowa danych bgr24, a zamiana kolorow w OpenCV dziala na wielu rdzeniach,
# ffmpeg robi ja na jednym i przy 4K to bylo najwolniejsze miejsce (19 kl/s zamiast 50)
# dekodowanie na karcie graficznej (-hwaccel d3d11va) sprawdzalismy tutaj (1080p): na RTX spowalnia modele
# twarzy i tekstu liczone na tej samej karcie, a na Radeonie nie dawalo pewnego zysku, wiec tu dekoduje procesor
# (potok brokera dekoduje inaczej, patrz DEKODOWANIE w broker/uruchom.py: 4K H.265 procesor nie nadazal)
def czy_yuv(szerokosc, wysokosc):
    return szerokosc % 2 == 0 and wysokosc % 2 == 0


# czytanie filmu klatka po klatce
# zwraca kolejne klatki jako tablice numpy (wysokosc, szerokosc, 3) w kolorach BGR jak w OpenCV
# fps = do ilu klatek na sekunde zmniejszyc (np. 30 dla filmu 60 kl/s), None = wszystkie klatki
def czytaj_klatki(sciezka, szerokosc, wysokosc, fps=None):
    yuv = czy_yuv(szerokosc, wysokosc)
    polecenie = ["ffmpeg", "-v", "error", "-i", str(sciezka), "-map", "0:v:0"]
    if fps is not None:
        # filtr fps wyrzuca nadmiarowe klatki
        polecenie += ["-vf", f"fps={fps}"]
    polecenie += [
        "-f", "rawvideo", "-pix_fmt", "yuv420p" if yuv else "bgr24",
        # passthrough = kazda klatka raz, bez dokladania kopii przy zmiennej liczbie klatek (filmy z telefonu)
        "-fps_mode", "passthrough", "pipe:1",
    ]
    try:
        proces, wyjscie = uruchom_z_rura(polecenie)
    except FileNotFoundError:
        raise BladFilmu("Nie znaleziono programu ffmpeg. Zainstaluj FFmpeg i dodaj go do PATH.")

    if yuv:
        rozmiar_klatki = szerokosc * wysokosc * 3 // 2
    else:
        rozmiar_klatki = szerokosc * wysokosc * 3
    # jeden bufor na wszystkie klatki: przy 4K nowa tablica 12 MB co klatke to duzo pracy dla pamieci
    # (czytanie 4K przyspieszylo z ok. 36 do 46 kl/s)
    bufor = np.empty(rozmiar_klatki, np.uint8)
    widok = memoryview(bufor)
    try:
        while True:
            # rura oddaje dane po kawalku, wiec czytamy, az bufor bedzie pelny
            wczytane = 0
            while wczytane < rozmiar_klatki:
                ile = wyjscie.readinto(widok[wczytane:])
                if not ile:
                    break
                wczytane += ile
            # koniec filmu (albo urwana ostatnia klatka)
            if wczytane < rozmiar_klatki:
                break
            if yuv:
                # yuv420p: najpierw jasnosc (wys wierszy), potem dwie polowki kolorow (wys/2 wierszy)
                # cvtColor zwraca nowa tablice, wiec bufor mozna od razu uzyc dla nastepnej klatki
                surowa = bufor.reshape(wysokosc * 3 // 2, szerokosc)
                yield cv2.cvtColor(surowa, cv2.COLOR_YUV2BGR_I420)
            else:
                # copy() bo bufor zaraz nadpiszemy nastepna klatka
                yield bufor.reshape(wysokosc, szerokosc, 3).copy()
    finally:
        # jak ktos przerwal czytanie w polowie, to zamykamy ffmpeg
        wyjscie.close()
        proces.kill()
        proces.wait()


# ile klatek najwyzej czeka w kolejce przy czytaniu i zapisie w tle
KOLEJKA_KLATEK = 8


# dowolny generator (np. czytanie klatek) w osobnym watku: watek liczy kilka elementow do przodu,
# a my w tym czasie robimy cos innego; kolejnosc zostaje, a blad z watku wychodzi tutaj
def w_tle(zrodlo, nazwa, rozmiar_kolejki=KOLEJKA_KLATEK):
    kolejka = queue.Queue(maxsize=rozmiar_kolejki)
    koniec = threading.Event()  # ustawiany, jak ktos przestal czytac w polowie
    stan = {"blad": None}
    KONIEC = object()  # znak konca (None moze byc zwyklym elementem)

    def licz():
        try:
            for element in zrodlo:
                # czekamy na miejsce w kolejce, ale co chwile sprawdzamy, czy jeszcze ktos czyta
                while not koniec.is_set():
                    try:
                        kolejka.put(element, timeout=0.2)
                        break
                    except queue.Full:
                        pass
                if koniec.is_set():
                    return
        except Exception as blad:
            stan["blad"] = blad
        finally:
            # zamykamy zrodlo w tym samym watku (np. zamkniecie ffmpeg)
            zrodlo.close()
            kolejka.put(KONIEC)

    watek = threading.Thread(target=licz, name=nazwa, daemon=True)
    watek.start()
    try:
        while True:
            element = kolejka.get()
            if element is KONIEC:
                break
            yield element
        if stan["blad"] is not None:
            raise stan["blad"]
    finally:
        koniec.set()
        # oprozniamy kolejke, zeby watek mogl wlozyc znak konca i sie zakonczyc
        while watek.is_alive():
            try:
                kolejka.get(timeout=0.2)
            except queue.Empty:
                pass
        watek.join()


# to samo co czytaj_klatki, ale ffmpeg czyta w osobnym watku kilka klatek do przodu,
# wiec glowny watek nie czeka na odczyt z rury
def czytaj_klatki_w_tle(sciezka, szerokosc, wysokosc, fps=None):
    return w_tle(czytaj_klatki(sciezka, szerokosc, wysokosc, fps), "czytanie-klatek")


# czy film ma sciezke dzwiekowa
def ma_dzwiek(sciezka):
    polecenie = ["ffprobe", "-v", "error"]
    polecenie += opcje_rtsp(sciezka)
    polecenie += ["-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", str(sciezka)]
    try:
        wynik = subprocess.run(polecenie, capture_output=True, text=True, timeout=LIMIT_CZASU)
    except FileNotFoundError:
        raise BladFilmu("Nie znaleziono programu ffprobe. Zainstaluj FFmpeg i dodaj go do PATH.")
    except subprocess.TimeoutExpired:
        raise BladFilmu("Odczyt pliku trwał zbyt długo. Plik może być uszkodzony.")
    return wynik.stdout.strip() != ""


# odczytanie dzwieku z filmu jako liczby od -1 do 1 (mono, podana czestotliwosc)
# zwraca None, jak film nie ma dzwieku
def czytaj_dzwiek(sciezka, czestotliwosc):
    if not ma_dzwiek(sciezka):
        return None
    try:
        wynik = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(sciezka), "-map", "0:a:0?", "-vn",
             "-ac", "1", "-ar", str(czestotliwosc), "-f", "f32le", "pipe:1"],
            capture_output=True,
        )
    except FileNotFoundError:
        raise BladFilmu("Nie znaleziono programu ffmpeg. Zainstaluj FFmpeg i dodaj go do PATH.")
    if wynik.returncode != 0:
        raise BladFilmu("Nie udało się odczytać dźwięku z filmu.")
    if not wynik.stdout:
        return None
    return np.frombuffer(wynik.stdout, np.float32).copy()


# sprawdzone raz koder: None = jeszcze nie sprawdzalismy
KODER = {"karta": None, "typ": None}


def _sprawdz_koder(kodek):
    try:
        wynik = subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:s=256x256:d=0.2",
             "-c:v", kodek, "-f", "null", "-"],
            capture_output=True, timeout=LIMIT_CZASU,
        )
        return wynik.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


# czy ffmpeg umie kodowac na karcie graficznej (NVENC lub AMD AMF)
# sprawdzamy raz, kodujac kilka czarnych klatek, bo samo "jest na liscie" nie znaczy, ze dziala
def wykryj_koder_karty():
    if KODER["typ"] is None:
        if _sprawdz_koder("h264_nvenc"):
            KODER["typ"] = "nvenc"
            KODER["karta"] = True
            opis = "karta graficzna (NVENC)"
        elif _sprawdz_koder("h264_amf"):
            KODER["typ"] = "amf"
            KODER["karta"] = False
            opis = "karta graficzna (AMD AMF)"
        else:
            KODER["typ"] = ""
            KODER["karta"] = False
            opis = "procesor (x264)"
        log.info("Kodowanie filmu: %s", opis)
    return KODER["typ"]


def czy_nvenc():
    if KODER["karta"] is None:
        wykryj_koder_karty()
    return KODER["karta"]


# ustawienia kodera obrazu
# kodek audio w wynikowych plikach MP4/MOV
KODEK_AUDIO = ["-c:a", "libmp3lame", "-b:a", "192k"]
# dzwiek w trybie na zywo: RTSP/RTP slabo obsluguje MP3 (odtwarzacze i serwery), a jedno kodowanie idzie
# naraz do strumienia i do pliku w magazynie, wiec AAC tez w pliku
KODEK_AUDIO_NA_ZYWO = ["-c:a", "aac", "-b:a", "128k"]


# karta graficzna koduje 4K kilka razy szybciej i nie zabiera procesora (Whisper liczy w tym czasie)
def opcje_kodera(szerokosc, wysokosc):
    if 128 <= min(szerokosc, wysokosc) and max(szerokosc, wysokosc) <= MAKS_BOK_KARTY:
        typ = wykryj_koder_karty()
        if typ == "nvenc":
            # cq 23 = taka jakosc i wielkosc pliku jak crf 20 w x264 (sprawdzone na filmie 4K)
            return ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "23", "-b:v", "0"]
        if typ == "amf":
            return ["-c:v", "h264_amf", "-quality", "speed", "-rc", "cqp", "-qp_i", "22", "-qp_p", "22"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]


# dodatkowe opcje kodera w trybie na zywo: klatka kluczowa co 2 s (nowy widz szybko dostaje obraz),
# bez klatek B (nie czekamy na klatki z przyszlosci) i tryb niskiego opoznienia kodera
# opcje = wynik opcje_kodera (z niego bierzemy koder)
# zmierzone (640x384, 30 kl/s, koder -> RTSP -> dekoder): x264 veryfast bez zerolatency ok. 835 ms
# (czeka na ok. 25 klatek "lookahead"), z zerolatency ok. 70 ms; NVENC p4 ok. 135 ms, z -tune ll -delay 0
# ok. 70 ms; sam MediaMTX dokladal ponizej 1 ms
def opcje_na_zywo(fps, opcje=()):
    opcje = list(opcje)
    kodek = opcje[opcje.index("-c:v") + 1] if "-c:v" in opcje[:-1] else "libx264"
    wynik = ["-g", str(max(1, round(2 * fps))), "-bf", "0"]
    if kodek == "h264_nvenc":
        wynik += ["-tune", "ll", "-delay", "0", "-zerolatency", "1"]
    elif kodek == "h264_amf":
        wynik += ["-usage", "lowlatency"]
    elif kodek == "libx264":
        wynik += ["-tune", "zerolatency"]
    return wynik


# wyjscie muxera: plik albo (w trybie na zywo) naraz strumien RTSP i plik przez muxer tee
# plik w trybie na zywo jest fragmentowanym MP4 (czytelny tez po przerwaniu strumienia)
# awaria serwera RTSP nie przerywa zapisu pliku (onfail=ignore)
def opcje_wyjscia(plik=None, rtsp=None):
    if rtsp is None:
        return [str(plik)]
    if plik is None:
        return ["-f", "rtsp", "-rtsp_transport", "tcp", str(rtsp)]
    # w tee odwrotny ukosnik jest znakiem specjalnym, wiec sciezka z ukosnikami "/"
    sciezka = Path(plik).as_posix()
    return ["-flags", "+global_header", "-f", "tee",
            f"[f=rtsp:rtsp_transport=tcp:onfail=ignore]{rtsp}|"
            f"[f=mp4:movflags=+frag_keyframe+empty_moov+default_base_moof]{sciezka}"]


# zapis wyniku: klatki wysylamy do ffmpeg, a dzwiek bierze z oryginalu
class ZapisFilmu:
    # sciezka_dzwieku = oryginal, z ktorego bierzemy dzwiek, None = sam obraz (dzwiek dolaczamy pozniej)
    # rozdzielczosc = (szer, wys) wyniku albo None = taka jak klatki
    # filtr_dzwieku = filtr ffmpeg dla dzwieku (wyciszenia, zmiana glosu) albo None = dzwiek bez zmian
    # dlugosc = sekundy, do ktorych przycinamy wynik (osobny MP3 moze byc dluzszy albo krotszy od obrazu),
    # None = wynik konczy sie z krotszym z obrazu i dzwieku
    def __init__(self, sciezka_wyniku, szerokosc, wysokosc, fps, sciezka_dzwieku, rozdzielczosc=None,
                 filtr_dzwieku=None, dlugosc=None):
        # klatki zamieniamy na yuv420p sami (patrz czy_yuv)
        self.yuv = czy_yuv(szerokosc, wysokosc)
        self.bufor_yuv = None  # jeden bufor na wszystkie klatki (nowa tablica co klatke jest wolniejsza)
        polecenie = [
            "ffmpeg", "-y", "-v", "error",
            # wejscie 0: surowe klatki z naszego programu
            "-f", "rawvideo", "-pix_fmt", "yuv420p" if self.yuv else "bgr24", "-s", f"{szerokosc}x{wysokosc}",
            "-r", str(fps), "-i", "pipe:0",
        ]
        if sciezka_dzwieku is not None:
            # wejscie 1: oryginal, bierzemy z niego tylko dzwiek
            # znak zapytania = dzwiek jest opcjonalny, film bez dzwieku tez przejdzie
            polecenie += ["-i", str(sciezka_dzwieku), "-map", "0:v:0", "-map", "1:a:0?"]
        else:
            polecenie += ["-map", "0:v:0"]
        if rozdzielczosc is not None:
            polecenie += ["-vf", f"scale={rozdzielczosc[0]}:{rozdzielczosc[1]}"]
        if filtr_dzwieku is not None:
            polecenie += ["-af", filtr_dzwieku]
        # koder dobieramy do rozmiaru wyniku
        if rozdzielczosc is not None:
            polecenie += opcje_kodera(rozdzielczosc[0], rozdzielczosc[1])
        else:
            polecenie += opcje_kodera(szerokosc, wysokosc)
        polecenie += ["-pix_fmt", "yuv420p", *KODEK_AUDIO]
        if dlugosc is not None:
            polecenie += ["-t", f"{dlugosc:.3f}"]
        else:
            polecenie += ["-shortest"]
        polecenie.append(str(sciezka_wyniku))

        # bledy ffmpeg do pliku tymczasowego, bo jak zapchamy rure to ffmpeg stanie
        self.bledy = tempfile.TemporaryFile()
        try:
            self.proces, self.wejscie = uruchom_z_rura_wejscia(polecenie, self.bledy)
        except FileNotFoundError:
            self.bledy.close()
            raise BladFilmu("Nie znaleziono programu ffmpeg. Zainstaluj FFmpeg i dodaj go do PATH.")

        # klatki do ffmpeg wysyla osobny watek, zeby glowny nie czekal na rure (kolejnosc zostaje)
        self.kolejka = queue.Queue(maxsize=KOLEJKA_KLATEK)
        self.watek = threading.Thread(target=self.wysylaj, name="zapis-klatek", daemon=True)
        self.watek.start()

    # watek: wysyla klatki z kolejki do ffmpeg, None = koniec
    def wysylaj(self):
        while True:
            klatka = self.kolejka.get()
            if klatka is None:
                return
            try:
                if self.yuv:
                    # zapis do rury konczy sie, zanim wezmiemy nastepna klatke, wiec bufor mozna nadpisac
                    self.bufor_yuv = cv2.cvtColor(klatka, cv2.COLOR_BGR2YUV_I420, dst=self.bufor_yuv)
                    klatka = self.bufor_yuv
                self.wejscie.write(klatka.data)
            except (BrokenPipeError, OSError, ValueError):
                # ffmpeg sie wywalil albo zapis przerwano, powod bedzie w zakoncz()
                pass

    # dopisanie jednej klatki (klatki nie wolno juz potem zmieniac, bo moze jeszcze czekac w kolejce)
    def zapisz(self, klatka):
        self.kolejka.put(klatka)

    # zamkniecie pliku, rzuca BladFilmu jak ffmpeg sie nie udal
    def zakoncz(self):
        self.kolejka.put(None)
        self.watek.join()
        try:
            self.wejscie.close()
        except OSError:
            pass
        self.proces.wait()
        self.bledy.seek(0)
        tekst = self.bledy.read().decode("utf-8", errors="replace").strip()
        self.bledy.close()
        if self.proces.returncode != 0:
            raise BladFilmu("Nie udało się zapisać wyniku: " + tekst[-300:])

    # przerwanie zapisu (np. po bledzie detektora)
    def przerwij(self):
        self.proces.kill()
        # watek zapisu konczymy znakiem konca (zapis do zabitego ffmpeg od razu sie wywala)
        while True:
            try:
                self.kolejka.put_nowait(None)
                break
            except queue.Full:
                try:
                    self.kolejka.get_nowait()
                except queue.Empty:
                    pass
        self.watek.join()
        self.proces.wait()
        self.bledy.close()


# dolaczenie dzwieku z oryginalu do gotowego obrazu (obraz kopiujemy bez ponownego kodowania, wiec to szybkie)
# uzywane, kiedy mowa byla rozpoznawana rownolegle z klatkami i filtr dzwieku byl znany dopiero na koncu
# kopiuj = dzwiek jest juz gotowy (przygotuj_dzwiek), wiec tylko go przepisujemy bez kodowania
# dlugosc = sekundy, do ktorych przycinamy wynik (dla osobnego MP3 dluzszego od obrazu)
def dolacz_dzwiek(sciezka_obrazu, sciezka_dzwieku, sciezka_wyniku, filtr_dzwieku=None, kopiuj=False,
                  dlugosc=None):
    polecenie = [
        "ffmpeg", "-y", "-v", "error",
        "-i", str(sciezka_obrazu), "-i", str(sciezka_dzwieku),
        "-map", "0:v:0", "-map", "1:a:0?", "-c:v", "copy",
    ]
    if filtr_dzwieku is not None:
        polecenie += ["-af", filtr_dzwieku]
    # bez -shortest: dzwiek po zmianie glosu bywa ulamek sekundy krotszy i ucinaloby to koncowke obrazu
    if dlugosc is not None:
        polecenie += ["-t", f"{dlugosc:.3f}"]
    if kopiuj:
        polecenie += ["-c:a", "copy", str(sciezka_wyniku)]
    else:
        polecenie += [*KODEK_AUDIO, str(sciezka_wyniku)]
    uruchom_ffmpeg(polecenie, "Nie udało się dołączyć dźwięku: ")


# sam dzwiek z filmu po filtrze (zmiana glosu, wyciszenia) do osobnego pliku (MP3)
# robimy to zaraz po rozpoznaniu mowy, rownolegle z klatkami, a na koncu zostaje tylko dolaczenie (ok. 0,1 s)
# zwraca False, jak film nie ma dzwieku (wtedy pliku nie ma)
def przygotuj_dzwiek(sciezka_filmu, sciezka_dzwieku, filtr_dzwieku=None):
    if not ma_dzwiek(sciezka_filmu):
        return False
    polecenie = ["ffmpeg", "-y", "-v", "error", "-i", str(sciezka_filmu), "-map", "0:a:0", "-vn"]
    if filtr_dzwieku is not None:
        polecenie += ["-af", filtr_dzwieku]
    polecenie += [*KODEK_AUDIO, str(sciezka_dzwieku)]
    uruchom_ffmpeg(polecenie, "Nie udało się przygotować dźwięku: ")
    return True


# polecenie ffmpeg zamieniajace film na H.264 tylko do podgladu w odtwarzaczu Qt (Qt nie umie H.265)
# dzwiek do AAC, zeby na pewno dalo sie go odtworzyc
# -hwaccel auto = dekodowanie na karcie, jak sie da (film 1080p H.265: 5 s zamiast 9 s na 41 s filmu)
# na procesorze "ultrafast", bo to tylko podglad (plik wiekszy, ale ok. 2 razy szybciej niz "veryfast")
# sciezka_podgladu=None = podglad idzie na wyjscie ffmpeg (fragmentowany MP4, bo rury nie da sie przewijac),
# zeby program mogl go zaszyfrowac od razu, bez jawnego pliku na dysku
def polecenie_podgladu(sciezka_filmu, sciezka_podgladu, szerokosc, wysokosc):
    if max(szerokosc, wysokosc) <= MAKS_BOK_KARTY and czy_nvenc():
        koder = opcje_kodera(szerokosc, wysokosc)
    else:
        koder = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "23"]
    return (["ffmpeg", "-y", "-v", "error", "-hwaccel", "auto", "-i", str(sciezka_filmu),
             "-map", "0:v:0", "-map", "0:a:0?"]
            + koder
            + ["-pix_fmt", "yuv420p", "-c:a", "aac"]
            + ([str(sciezka_podgladu)] if sciezka_podgladu is not None else
               ["-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", "pipe:1"]))


# uruchomienie ffmpeg i czekanie na koniec, blad z opisem z ffmpeg
def uruchom_ffmpeg(polecenie, opis_bledu):
    try:
        wynik = subprocess.run(polecenie, capture_output=True, text=True, errors="replace")
    except FileNotFoundError:
        raise BladFilmu("Nie znaleziono programu ffmpeg. Zainstaluj FFmpeg i dodaj go do PATH.")
    if wynik.returncode != 0:
        raise BladFilmu(opis_bledu + wynik.stderr.strip()[-300:])
