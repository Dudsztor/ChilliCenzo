# lokalny serwer RTSP (MediaMTX), na ktory wysylamy ocenzurowany strumien na zywo, a widzowie go z niego odbieraja
# ffmpeg -f rtsp tylko WYSYLA strumien, sam nie jest serwerem, dlatego potrzebny jest MediaMTX
#
# - binarka: narzedzia/mediamtx/mediamtx.exe, pobierana przez zapewnij_mediamtx() (przypieta wersja i SHA-256)
# - konfiguracja powstaje przy kazdym starcie w folderze tymczasowym: tylko RTSP po TCP,
#   publikowac moze tylko ChilliCenzo (losowy login i haslo na sesje, tylko z 127.0.0.1),
#   odbierac moze kazdy z sieci (sciezki chillicenzo/...)
# - proces jest w Job Object Windows: jak aplikacja sie zamknie albo padnie, system zamyka tez serwer

import ctypes
import hashlib
import io
import logging
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from chillicenzo.logi import ukryj_haslo

log = logging.getLogger(__name__)

WERSJA = "v1.21.4"
ADRES_PACZKI = (f"https://github.com/bluenviron/mediamtx/releases/download/{WERSJA}/"
                f"mediamtx_{WERSJA}_windows_amd64.zip")
# suma z wydania na GitHubie (sprawdzona przy przypinaniu wersji)
SHA256_PACZKI = "835645b2700ffce4d2b6cb04bfa0aadce95335da6dfc0d7c2114e6da585734f8"

FOLDER_PROJEKTU = Path(__file__).resolve().parents[2]
FOLDER = FOLDER_PROJEKTU / "narzedzia" / "mediamtx"
PROGRAM = FOLDER / "mediamtx.exe"
PLIK_WERSJI = FOLDER / "wersja.txt"

DOMYSLNY_PORT = 8554
# ile sekund czekamy, az serwer zacznie przyjmowac polaczenia
LIMIT_STARTU_S = 10
# sciezki strumieni na serwerze: chillicenzo/<id zadania>
PRZEDROSTEK_SCIEZKI = "chillicenzo"

BEZ_OKNA = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class BladSerweraRtsp(Exception):
    pass


# ---------- instalacja ----------

def czy_zainstalowany():
    return PROGRAM.exists() and PLIK_WERSJI.exists() and PLIK_WERSJI.read_text(encoding="utf-8").strip() == WERSJA


# pobranie MediaMTX, jesli go nie ma albo jest w innej wersji
def zapewnij_mediamtx(postep=None):
    if czy_zainstalowany():
        return PROGRAM
    if postep:
        postep(f"Pobieranie MediaMTX {WERSJA}...")
    try:
        with urllib.request.urlopen(ADRES_PACZKI, timeout=120) as odpowiedz:
            dane = odpowiedz.read()
    except OSError as blad:
        raise BladSerweraRtsp(f"Nie udało się pobrać MediaMTX: {blad}")
    suma = hashlib.sha256(dane).hexdigest()
    if suma != SHA256_PACZKI:
        raise BladSerweraRtsp(f"Pobrany MediaMTX ma złą sumę kontrolną ({suma}), nie instaluję go.")
    FOLDER.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(dane)) as paczka:
        for nazwa in ("mediamtx.exe", "LICENSE"):
            (FOLDER / nazwa).write_bytes(paczka.read(nazwa))
    PLIK_WERSJI.write_text(WERSJA, encoding="utf-8")
    if postep:
        postep(f"MediaMTX {WERSJA} gotowy: {PROGRAM}")
    return PROGRAM


# ---------- Job Object: serwer konczy sie razem z aplikacja ----------

class _InfoLimitow(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32), ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t), ("PriorityClass", ctypes.c_uint32), ("SchedulingClass", ctypes.c_uint32),
    ]


class _InfoLimitowRozszerzone(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _InfoLimitow), ("IoInfo", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _job_zamykajacy(proces):
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    kernel32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = _InfoLimitowRozszerzone()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))  # 9 = rozszerzone limity
    kernel32.AssignProcessToJobObject(job, int(proces._handle))
    return job


# ---------- siec ----------

def _port_wolny(port):
    with socket.socket() as s:
        try:
            s.bind(("0.0.0.0", port))
            return True
        except OSError:
            return False


def _wolny_port():
    with socket.socket() as s:
        s.bind(("0.0.0.0", 0))
        return s.getsockname()[1]


# adres IP tego komputera w sieci lokalnej (do adresu dla widzow)
# polaczenie UDP niczego nie wysyla, system tylko wybiera interfejs, ktorym poszedlby ruch
def adres_w_sieci():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


# ---------- serwer ----------

class SerwerRtsp:
    # z_sieci = czy widzowie z innych komputerow moga odbierac (False = tylko ten komputer)
    def __init__(self, port=DOMYSLNY_PORT, z_sieci=True):
        self.port_preferowany = port
        self.z_sieci = z_sieci
        self.port = None
        self.proces = None
        self.job = None
        self.folder = None
        self.login = "chillicenzo_" + secrets.token_hex(4)
        self.haslo = secrets.token_hex(16)
        self.blokada = threading.Lock()

    def dziala(self):
        return self.proces is not None and self.proces.poll() is None

    def _konfiguracja(self):
        adres = f"{'' if self.z_sieci else '127.0.0.1'}:{self.port}"
        return f"""\
logLevel: info
logDestinations: [stdout]
readTimeout: 10s
writeTimeout: 10s
# kolejka pakietow do kazdego widza (domyslnie 512, potega dwojki): klatka kluczowa 4K to kilkaset pakietow
# RTP, a przy chwilowym przyspieszeniu nadawania pelna kolejka gubi pakiety ("reader is too slow")
# i widz dostaje uszkodzone klatki
writeQueueSize: 4096
authMethod: internal
authInternalUsers:
  - user: {self.login}
    pass: {self.haslo}
    ips: ["127.0.0.1", "::1"]
    permissions:
      - action: publish
        path: ~^{PRZEDROSTEK_SCIEZKI}/
  - user: any
    pass:
    ips: []
    permissions:
      - action: read
        path: ~^{PRZEDROSTEK_SCIEZKI}/
api: false
metrics: false
pprof: false
playback: false
rtsp: true
rtspTransports: [tcp]
rtspEncryption: "no"
rtspAddress: {adres}
rtmp: false
hls: false
webrtc: false
srt: false
# MoQ (od v1.21 domyslnie wlaczony) slucha na stalym porcie 8892: drugi MediaMTX na tym komputerze
# (np. testy przy dzialajacej aplikacji) albo inny program na tym porcie nie pozwolilby wystartowac
moq: false
paths:
  ~^{PRZEDROSTEK_SCIEZKI}/[0-9a-zA-Z_-]+$:
"""

    def uruchom(self):
        with self.blokada:
            if self.dziala():
                return
            if not PROGRAM.exists():
                raise BladSerweraRtsp("Brak MediaMTX. Uruchom instaluj.ps1 albo skrypty/pobierz_mediamtx.py.")
            self.port = self.port_preferowany if _port_wolny(self.port_preferowany) else _wolny_port()
            if self.port != self.port_preferowany:
                log.warning("Serwer RTSP: port %d zajety, uzywam %d", self.port_preferowany, self.port)
            self.folder = Path(tempfile.mkdtemp(prefix="chillicenzo_rtsp_"))
            konfiguracja = self.folder / "mediamtx.yml"
            konfiguracja.write_text(self._konfiguracja(), encoding="utf-8")
            self.plik_logu = open(self.folder / "mediamtx.log", "wb")
            self.proces = subprocess.Popen([str(PROGRAM), str(konfiguracja)], cwd=self.folder,
                                           stdout=self.plik_logu, stderr=subprocess.STDOUT, creationflags=BEZ_OKNA)
            self.job = _job_zamykajacy(self.proces)
            koniec = time.time() + LIMIT_STARTU_S
            while time.time() < koniec:
                if self.proces.poll() is not None:
                    opis = self._koniec_logu()
                    self._sprzatnij()
                    raise BladSerweraRtsp(f"MediaMTX nie wystartował: {opis}")
                try:
                    with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                        log.info("Serwer RTSP: MediaMTX %s na porcie %d (%s)", WERSJA, self.port,
                                 "z sieci" if self.z_sieci else "tylko lokalnie")
                        return
                except OSError:
                    time.sleep(0.1)
            self._zatrzymaj_proces()
            raise BladSerweraRtsp(f"MediaMTX nie przyjmuje połączeń po {LIMIT_STARTU_S} s.")

    def _koniec_logu(self):
        try:
            self.plik_logu.flush()
            tekst = (self.folder / "mediamtx.log").read_text(encoding="utf-8", errors="replace")
            return ukryj_haslo(tekst.strip()[-500:]).replace(self.haslo, "***")
        except OSError:
            return "brak logu"

    def _zatrzymaj_proces(self):
        if self.proces is not None and self.proces.poll() is None:
            self.proces.terminate()
            try:
                self.proces.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proces.kill()
        self._sprzatnij()

    def _sprzatnij(self):
        if self.job:
            ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(self.job))
            self.job = None
        if getattr(self, "plik_logu", None):
            self.plik_logu.close()
            self.plik_logu = None
        if self.folder is not None:
            shutil.rmtree(self.folder, ignore_errors=True)
            self.folder = None
        self.proces = None

    def zatrzymaj(self):
        with self.blokada:
            if self.proces is not None:
                log.info("Serwer RTSP: zatrzymanie")
                self._zatrzymaj_proces()

    # adres, na ktory ChilliCenzo wysyla strumien (z haslem sesji, tylko z tego komputera)
    def adres_publikacji(self, nazwa):
        return f"rtsp://{self.login}:{self.haslo}@127.0.0.1:{self.port}/{PRZEDROSTEK_SCIEZKI}/{nazwa}"

    # adres do pokazania widzom (bez hasla)
    def adres_dla_widzow(self, nazwa):
        host = adres_w_sieci() if self.z_sieci else "127.0.0.1"
        return f"rtsp://{host}:{self.port}/{PRZEDROSTEK_SCIEZKI}/{nazwa}"


# jeden serwer na cala aplikacje: startuje przy pierwszym strumieniu, konczy sie z aplikacja
_serwer = None
_blokada_serwera = threading.Lock()


def serwer():
    global _serwer
    with _blokada_serwera:
        if _serwer is None:
            _serwer = SerwerRtsp()
        _serwer.uruchom()
        return _serwer


def zatrzymaj_serwer():
    with _blokada_serwera:
        if _serwer is not None:
            _serwer.zatrzymaj()
