# wszystko, co wiemy o programach ffmpeg i ffprobe, w jednym miejscu:
# - odczyt informacji o filmie albo strumieniu (ffprobe),
# - opcje kodera obrazu i dzwieku (karta graficzna albo procesor, plik albo strumien na zywo),
# - dolaczenie dzwieku do gotowego obrazu i polecenie podgladu dla odtwarzacza
# samych klatek tu nie czytamy ani nie zapisujemy: robia to programy brokera (patrz broker/uruchom.py),
# a ten modul tylko podpowiada im, z jakimi opcjami uruchomic ffmpeg

import json
import logging
import subprocess
from pathlib import Path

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

# wlasny blad: film sie nie nadaje albo ffmpeg/ffprobe nie dal rady
# osobna klasa, zeby okno moglo pokazac uzytkownikowi czytelny komunikat zamiast sladu bledu Pythona
class BladFilmu(Exception):
    pass


# zamiana tekstu na liczbe, bo ffprobe czasem zwraca "N/A" albo nic
def na_liczbe(tekst):
    try:
        return float(tekst)
    except (TypeError, ValueError):
        return None


# odczytanie informacji o filmie: kodek, rozmiar po obrocie, obrot, dlugosc i liczba klatek na sekunde
# sciezka = plik, adres http://127.0.0.1:... (jawna tresc z magazynu) albo adres RTSP
# wymagaj_dlugosci=False dla strumienia na zywo, ktory z natury nie ma dlugosci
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


# wynik sprawdzenia kodera zapamietujemy na caly czas pracy programu (proba trwa ok. sekundy)
# "typ": None = jeszcze nie sprawdzalismy, "nvenc" / "amf" = karta, "" = procesor
# "karta": czy to NVENC (tylko nim kodujemy podglad dla odtwarzacza, patrz polecenie_podgladu)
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


# kodek dzwieku w wynikowych plikach MP4/MOV
KODEK_AUDIO = ["-c:a", "libmp3lame", "-b:a", "192k"]
# dzwiek w trybie na zywo: RTSP/RTP slabo obsluguje MP3 (odtwarzacze i serwery), a jedno kodowanie idzie
# naraz do strumienia i do pliku w magazynie, wiec AAC tez w pliku
KODEK_AUDIO_NA_ZYWO = ["-c:a", "aac", "-b:a", "128k"]


# opcje kodera obrazu dla wyniku o podanym rozmiarze
# karta graficzna koduje 4K kilka razy szybciej i nie zabiera procesora (Whisper liczy w tym czasie),
# ale ma ograniczenia rozmiaru, wiec bardzo male i bardzo duze obrazy koduje procesor (x264)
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


# dolaczenie dzwieku z oryginalu (albo z osobnego MP3) do gotowego, ocenzurowanego obrazu
# uzywane, gdy dzwieku nie zmieniamy (opcja "Glos" wylaczona albo film bez mowy): broker oddaje wtedy
# sam obraz, a dzwiek dokladamy na koncu; obraz kopiujemy bez ponownego kodowania, wiec to szybkie
# "1:a:0?" = dzwiek jest opcjonalny, film bez sciezki dzwiekowej tez przejdzie
# dlugosc = sekundy, do ktorych przycinamy wynik (np. osobny MP3 dluzszy od obrazu), None = bez przycinania
def dolacz_dzwiek(sciezka_obrazu, sciezka_dzwieku, sciezka_wyniku, dlugosc=None):
    polecenie = [
        "ffmpeg", "-y", "-v", "error",
        "-i", str(sciezka_obrazu), "-i", str(sciezka_dzwieku),
        "-map", "0:v:0", "-map", "1:a:0?", "-c:v", "copy",
    ]
    # celowo bez -shortest: gdyby dzwiek byl ulamek sekundy krotszy, ucieloby to koncowke obrazu
    if dlugosc is not None:
        polecenie += ["-t", f"{dlugosc:.3f}"]
    polecenie += [*KODEK_AUDIO, str(sciezka_wyniku)]
    uruchom_ffmpeg(polecenie, "Nie udało się dołączyć dźwięku: ")


# polecenie ffmpeg zamieniajace film na H.264 tylko do podgladu w odtwarzaczu Qt (Qt nie umie H.265)
# dzwiek do AAC, zeby na pewno dalo sie go odtworzyc
# -hwaccel auto = dekodowanie na karcie, jak sie da (film 1080p H.265: 5 s zamiast 9 s na 41 s filmu)
# na procesorze "ultrafast", bo to tylko podglad (plik wiekszy, ale ok. 2 razy szybciej niz "veryfast")
# podglad idzie na wyjscie ffmpeg (pipe:1), a nie do pliku, zeby program mogl go zaszyfrowac od razu,
# bez jawnej kopii na dysku; dlatego MP4 jest fragmentowany: zwykly MP4 wymaga cofania sie w pliku,
# a rury nie da sie przewijac
def polecenie_podgladu(sciezka_filmu, szerokosc, wysokosc):
    if max(szerokosc, wysokosc) <= MAKS_BOK_KARTY and czy_nvenc():
        koder = opcje_kodera(szerokosc, wysokosc)
    else:
        koder = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "23"]
    return (["ffmpeg", "-y", "-v", "error", "-hwaccel", "auto", "-i", str(sciezka_filmu),
             "-map", "0:v:0", "-map", "0:a:0?"]
            + koder
            + ["-pix_fmt", "yuv420p", "-c:a", "aac",
               "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", "pipe:1"])


# uruchomienie ffmpeg i czekanie na koniec; przy bledzie rzuca BladFilmu z koncowka komunikatu ffmpeg
# (koncowka, bo na poczatku ffmpeg wypisuje dlugie informacje o pliku, a przyczyna jest na koncu)
def uruchom_ffmpeg(polecenie, opis_bledu):
    try:
        wynik = subprocess.run(polecenie, capture_output=True, text=True, errors="replace")
    except FileNotFoundError:
        raise BladFilmu("Nie znaleziono programu ffmpeg. Zainstaluj FFmpeg i dodaj go do PATH.")
    if wynik.returncode != 0:
        raise BladFilmu(opis_bledu + wynik.stderr.strip()[-300:])
