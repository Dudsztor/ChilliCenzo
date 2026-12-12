# lokalny serwer odszyfrowanych plikow: ffmpeg i odtwarzacz czytaja film z magazynu przez
# http://127.0.0.1:<port>/<losowy token>.mp4, a program odszyfrowuje im w locie te kawalki, o ktore prosza
# dzieki temu jawna kopia oryginalu w ogole nie trafia na dysk
#
# serwer slucha tylko na 127.0.0.1 (nie widac go z sieci), nie ma listy plikow, a adres pliku zawiera
# losowy token (256 bitow) i dziala tylko do wywolania cofnij(), czyli do konca przetwarzania albo ogladania

import contextlib
import logging
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from chillicenzo.dane import szyfrowanie

log = logging.getLogger(__name__)

TYPY = {".mp4": "video/mp4", ".mov": "video/quicktime", ".mkv": "video/x-matroska", ".webm": "video/webm",
        ".avi": "video/x-msvideo", ".mp3": "audio/mpeg", ".m4a": "audio/mp4"}
WZOR_ZAKRESU = re.compile(r"bytes=(\d*)-(\d*)$")

blokada = threading.Lock()
pliki = {}  # token -> sciezka zaszyfrowanego pliku
stan = {"serwer": None}


class Obsluga(BaseHTTPRequestHandler):
    # HTTP/1.1, zeby ffmpeg mogl przewijac (kilka zapytan o zakres) na jednym polaczeniu
    protocol_version = "HTTP/1.1"

    # adresy zawieraja token, wiec zapytan nie logujemy
    def log_message(self, *argumenty):
        pass

    def do_GET(self):
        self.odpowiedz(True)

    def do_HEAD(self):
        self.odpowiedz(False)

    def pusta(self, kod, naglowki=()):
        self.send_response(kod)
        for nazwa, wartosc in naglowki:
            self.send_header(nazwa, wartosc)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def odpowiedz(self, z_trescia):
        nazwa = urlsplit(self.path).path.lstrip("/")
        with blokada:
            sciezka = pliki.get(nazwa.split(".")[0])
        if sciezka is None:
            self.pusta(404)
            return
        try:
            czytnik = szyfrowanie.CzytnikZaszyfrowanego(sciezka)
        except (OSError, szyfrowanie.BladSzyfrowania):
            self.pusta(404)
            return
        rozmiar = czytnik.rozmiar
        poczatek, koniec, kod = 0, rozmiar, 200
        zakres = WZOR_ZAKRESU.match(self.headers.get("Range", "").strip())
        if zakres and (zakres.group(1) or zakres.group(2)):
            kod = 206
            if zakres.group(1):
                poczatek = int(zakres.group(1))
                if zakres.group(2):
                    koniec = min(int(zakres.group(2)) + 1, rozmiar)
            else:
                # bytes=-N = ostatnie N bajtow
                poczatek = max(0, rozmiar - int(zakres.group(2)))
            if poczatek >= koniec:
                self.pusta(416, [("Content-Range", f"bytes */{rozmiar}")])
                return

        self.send_response(kod)
        self.send_header("Content-Type", TYPY.get(Path(nazwa).suffix.lower(), "application/octet-stream"))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(koniec - poczatek))
        if kod == 206:
            self.send_header("Content-Range", f"bytes {poczatek}-{koniec - 1}/{rozmiar}")
        self.end_headers()
        if not z_trescia:
            return
        try:
            while poczatek < koniec:
                # po jednym kawalku, zeby w pamieci nie bylo wiecej niz 1 MB filmu naraz
                ile = min(koniec - poczatek, szyfrowanie.ROZMIAR_KAWALKA - poczatek % szyfrowanie.ROZMIAR_KAWALKA)
                self.wfile.write(czytnik.czytaj(poczatek, ile))
                poczatek += ile
        except szyfrowanie.BladSzyfrowania as blad:
            # naglowki juz poszly, wiec zostaje zerwac polaczenie (czytajacy dostanie blad odczytu)
            log.error("Serwer plikow: nie udalo sie odszyfrowac pliku %s: %s", Path(sciezka).name, blad)
            self.close_connection = True
        except OSError:
            # czytajacy sam sie rozlaczyl (ffmpeg przewinal film albo skonczyl) albo plik zniknal (retencja)
            self.close_connection = True


class Serwer(ThreadingHTTPServer):
    daemon_threads = True

    # zerwane polaczenie to nie blad wart sladu na konsoli
    def handle_error(self, request, client_address):
        pass


def _uruchom():
    if stan["serwer"] is None:
        # port 0 = system sam wybiera wolny port
        serwer = Serwer(("127.0.0.1", 0), Obsluga)
        threading.Thread(target=serwer.serve_forever, name="serwer-plikow", daemon=True).start()
        stan["serwer"] = serwer
    return stan["serwer"]


# wystawienie zaszyfrowanego pliku, zwraca adres, pod ktorym widac jego jawna tresc (do wywolania cofnij)
def wystaw(sciezka):
    token = secrets.token_hex(32)
    with blokada:
        port = _uruchom().server_address[1]
        pliki[token] = Path(sciezka)
    return f"http://127.0.0.1:{port}/{token}{Path(sciezka).suffix.lower()}"


def cofnij(adres):
    if not adres:
        return
    with blokada:
        pliki.pop(urlsplit(str(adres)).path.lstrip("/").split(".")[0], None)


# czy to adres naszego serwera (a nie sciezka pliku)
def czy_adres(tekst):
    return str(tekst).startswith("http://127.0.0.1:")


@contextlib.contextmanager
def wystawiony(sciezka):
    adres = wystaw(sciezka)
    try:
        yield adres
    finally:
        cofnij(adres)


# koniec programu: zadne adresy juz nie dzialaja
def zatrzymaj():
    with blokada:
        pliki.clear()
        serwer, stan["serwer"] = stan["serwer"], None
    if serwer is not None:
        serwer.shutdown()
        serwer.server_close()
