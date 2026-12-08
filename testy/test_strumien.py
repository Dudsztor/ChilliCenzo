# strumien na zywo: lokalny serwer RTSP (MediaMTX), usluga uruchom_strumien (atrapy modeli), magazyn

import subprocess
import sys
import threading
import time

import pytest

from chillicenzo.dane import magazyn
from chillicenzo.kontrakty import (
    ROLA_ADMIN, ROLA_ARCHIWUM, STATUS_NA_ZYWO, STATUS_ZAKONCZONY, BrakUprawnien, UstawieniaStrumienia,
    UstawieniaZadania, Uzytkownik,
)
from chillicenzo.potoki import serwer_rtsp
from chillicenzo.potoki.broker import uruchom
from chillicenzo.uslugi import zadania
from conftest import wymaga_ffmpeg

pytestmark = [
    wymaga_ffmpeg,
    pytest.mark.skipif(not hasattr(subprocess, "CREATE_NO_WINDOW"), reason="tylko Windows"),
    pytest.mark.skipif(not serwer_rtsp.czy_zainstalowany(), reason="brak MediaMTX (skrypty/pobierz_mediamtx.py)"),
]

ADMIN = Uzytkownik("1", "admin", ROLA_ADMIN)


@pytest.fixture
def serwer():
    s = serwer_rtsp.SerwerRtsp(port=uruchom.wolny_port())
    s.uruchom()
    yield s
    s.zatrzymaj()


def odbierz(adres, limit_s=15):
    koniec = time.time() + limit_s
    while time.time() < koniec:
        wynik = subprocess.run(["ffprobe", "-v", "error", "-rtsp_transport", "tcp", "-show_entries",
                                "stream=codec_name", "-of", "csv=p=0", adres],
                               capture_output=True, text=True, timeout=20)
        if wynik.stdout.strip():
            return wynik.stdout.split()
        time.sleep(0.3)
    return []


# ---------- serwer ----------

# MoQ (w MediaMTX od v1.21 domyslnie wlaczony, staly port 8892) jest wylaczony: dwa serwery naraz
# (np. testy przy dzialajacej aplikacji) startuja bez konfliktu portow
def test_dwa_serwery_naraz():
    assert "moq: false" in serwer_rtsp.SerwerRtsp()._konfiguracja()
    assert "writeQueueSize: 4096" in serwer_rtsp.SerwerRtsp()._konfiguracja()
    pierwszy = serwer_rtsp.SerwerRtsp(port=uruchom.wolny_port())
    drugi = serwer_rtsp.SerwerRtsp(port=uruchom.wolny_port())
    try:
        pierwszy.uruchom()
        drugi.uruchom()
        assert pierwszy.dziala() and drugi.dziala()
    finally:
        drugi.zatrzymaj()
        pierwszy.zatrzymaj()


# publikowac moze tylko ChilliCenzo (haslo sesji), odbierac kazdy
def test_serwer_publikacja_i_odbior(serwer):
    nadajnik = subprocess.Popen(["ffmpeg", "-v", "error", "-re", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10",
                                 "-c:v", "libx264", "-tune", "zerolatency", "-f", "rtsp", "-rtsp_transport", "tcp",
                                 serwer.adres_publikacji("test")])
    try:
        assert odbierz(f"rtsp://127.0.0.1:{serwer.port}/chillicenzo/test") == ["h264"]
    finally:
        nadajnik.kill()
        nadajnik.wait()
    bez_hasla = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10",
                                "-t", "1", "-c:v", "libx264", "-f", "rtsp", "-rtsp_transport", "tcp",
                                f"rtsp://127.0.0.1:{serwer.port}/chillicenzo/obcy"],
                               capture_output=True, text=True, timeout=30)
    assert bez_hasla.returncode != 0
    assert serwer.haslo not in serwer.adres_dla_widzow("test")


# serwer nie przezywa aplikacji, ktora padla (Job Object)
def test_serwer_konczy_sie_z_aplikacja():
    skrypt = ("import time; from chillicenzo.potoki import serwer_rtsp, ffmpeg\n"
              "from chillicenzo.potoki.broker import uruchom\n"
              "s = serwer_rtsp.SerwerRtsp(port=uruchom.wolny_port()); s.uruchom()\n"
              "print(s.proces.pid, flush=True); time.sleep(60)\n")
    aplikacja = subprocess.Popen([sys.executable, "-c", skrypt], stdout=subprocess.PIPE, text=True,
                                 cwd=uruchom.FOLDER_PROJEKTU)
    pid = int(aplikacja.stdout.readline())
    aplikacja.kill()
    aplikacja.wait()

    def zyje(pid):
        wynik = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
        return str(pid) in wynik.stdout

    koniec = time.time() + 10
    while zyje(pid) and time.time() < koniec:
        time.sleep(0.2)
    assert not zyje(pid)


# ---------- usluga ----------

@pytest.fixture
def magazyn_z_filmem(tmp_path, monkeypatch):
    monkeypatch.setattr(uruchom, "ATRAPY", "tak")
    folder = tmp_path / "magazyn"
    plik = tmp_path / "film.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=12",
                    "-f", "lavfi", "-i", "sine=f=440:duration=12", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", str(plik)], check=True)
    film = magazyn.wgraj_film(plik, folder)
    return folder, film


# film z magazynu jako strumien: widzowie odbieraja go z serwera, wynik zaszyfrowany w magazynie,
# film nie zmienia statusu (nie trafia do akceptacji), w tymczasowe/ nic nie zostaje
def test_strumien_z_filmu(magazyn_z_filmem, serwer):
    folder, film = magazyn_z_filmem
    odebrane = {}

    def rozpoczeto(wpis):
        assert wpis["status"] == STATUS_NA_ZYWO
        adres = wpis["adres"].replace(wpis["adres"].split("/")[2], f"127.0.0.1:{serwer.port}")
        watek = threading.Thread(target=lambda: odebrane.update(kodeki=odbierz(adres, 20)), daemon=True)
        watek.start()
        odebrane["watek"] = watek

    wpis = zadania.uruchom_strumien(UstawieniaZadania(), UstawieniaStrumienia(film=film), ADMIN,
                                    rozpoczeto=rozpoczeto, folder=folder, serwer=serwer)
    odebrane["watek"].join(timeout=30)
    assert odebrane["kodeki"] == ["h264", "aac"]
    assert wpis["status"] == STATUS_ZAKONCZONY and not wpis.get("blad")
    assert wpis["uruchomil"] == "admin" and wpis["klatki"] >= 110
    # wynik w magazynie jest zaszyfrowany, po odszyfrowaniu to zwykly film
    assert (folder / wpis["wynik"]).exists()
    assert not (folder / wpis["wynik"]).read_bytes()[4:8] == b"ftyp"
    kopia = magazyn.odszyfruj_kopie(wpis["wynik"], folder)
    kodeki = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0",
                             str(kopia)], capture_output=True, text=True).stdout.split()
    magazyn.usun_kopie(kopia)
    assert kodeki == ["h264", "aac"]
    assert magazyn.wczytaj_liste(folder)[0]["status"] == film["status"]
    assert not any((folder / magazyn.FOLDER_TYMCZASOWY).iterdir())
    # sprzatanie na starcie nie usuwa wyniku strumienia (nie ma go na liscie filmow)
    magazyn.napraw_po_przerwaniu(folder)
    assert (folder / wpis["wynik"]).exists()
    magazyn.usun_strumien(wpis["id"], folder)
    assert not (folder / wpis["wynik"]).exists() and magazyn.wczytaj_strumienie(folder) == []


def film_do_strumienia(tmp_path, monkeypatch, dzwiek_s):
    monkeypatch.setattr(uruchom, "ATRAPY", "tak")
    plik = tmp_path / "film.mp4"
    polecenie = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=12"]
    if dzwiek_s:
        polecenie += ["-f", "lavfi", "-i", f"sine=f=440:duration={dzwiek_s}", "-c:a", "aac"]
    subprocess.run(polecenie + ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(plik)], check=True)
    folder = tmp_path / "magazyn"
    return folder, magazyn.wgraj_film(plik, folder)


# dzwiek konczy sie po 2 s, obraz trwa 12 s: dalej idzie cisza, wiec obraz nie czeka na dzwiek
# (bez ciszy muxer trzymal obraz do konca, a serwer RTSP po 10 s bez danych rozlaczal nadawanie)
def test_strumien_dzwiek_krotszy_niz_obraz(tmp_path, monkeypatch, serwer):
    from chillicenzo.potoki.ffmpeg import czytaj_dzwiek

    folder, film = film_do_strumienia(tmp_path, monkeypatch, dzwiek_s=2)
    wpis = zadania.uruchom_strumien(UstawieniaZadania(), UstawieniaStrumienia(film=film), ADMIN,
                                    folder=folder, serwer=serwer)
    assert wpis["status"] == STATUS_ZAKONCZONY and not wpis.get("blad")
    assert wpis["klatki"] >= 110
    kopia = magazyn.odszyfruj_kopie(wpis["wynik"], folder)
    try:
        sekundy = len(czytaj_dzwiek(kopia, 16000)) / 16000
    finally:
        magazyn.usun_kopie(kopia)
    # cisza idzie z zapasem za obrazem (i konczy sie razem ze zrodlem), wiec ostatnich sekund obrazu nie pokrywa
    assert sekundy > 4


# film bez sciezki dzwieku: strumien idzie z samym obrazem (nie ma muxera, ktory czekalby na dzwiek)
def test_strumien_filmu_bez_dzwieku(tmp_path, monkeypatch, serwer):
    folder, film = film_do_strumienia(tmp_path, monkeypatch, dzwiek_s=0)
    odebrane = {}

    def rozpoczeto(wpis):
        adres = wpis["adres"].replace(wpis["adres"].split("/")[2], f"127.0.0.1:{serwer.port}")
        watek = threading.Thread(target=lambda: odebrane.update(kodeki=odbierz(adres, 20)), daemon=True)
        watek.start()
        odebrane["watek"] = watek

    wpis = zadania.uruchom_strumien(UstawieniaZadania(), UstawieniaStrumienia(film=film), ADMIN,
                                    rozpoczeto=rozpoczeto, folder=folder, serwer=serwer)
    odebrane["watek"].join(timeout=30)
    assert odebrane["kodeki"] == ["h264"]
    assert wpis["status"] == STATUS_ZAKONCZONY and not wpis.get("blad")
    assert wpis["klatki"] >= 110


def test_strumien_tylko_admin(magazyn_z_filmem, serwer):
    folder, film = magazyn_z_filmem
    with pytest.raises(BrakUprawnien):
        zadania.uruchom_strumien(UstawieniaZadania(), UstawieniaStrumienia(film=film),
                                 Uzytkownik("2", "archiwum", ROLA_ARCHIWUM), folder=folder, serwer=serwer)
    assert magazyn.wczytaj_strumienie(folder) == []


def test_ustawienia_strumienia():
    assert UstawieniaStrumienia(zrodlo_rtsp="rtsp://kamera/1").bledy() == []
    assert UstawieniaStrumienia(zrodlo_rtsp="rtsps://u:p@kamera:322/1").bledy() == []
    assert UstawieniaStrumienia(zrodlo_rtsp="http://kamera").bledy()
    assert UstawieniaStrumienia(zrodlo_rtsp="rtsp://ka mera").bledy()
    assert UstawieniaStrumienia().bledy()
    assert UstawieniaStrumienia(zrodlo_rtsp="rtsp://k/1", film={"nazwa": "a"}).bledy()
    # film z ocenzurowana wersja (do akceptacji, zaakceptowany) nie moze byc zrodlem strumienia
    assert UstawieniaStrumienia(film={"nazwa": "a", "status": "OCZEKUJE"}).bledy() == []
    assert UstawieniaStrumienia(film={"nazwa": "a", "status": "ODRZUCONY"}).bledy() == []
    for status in ("DO_AKCEPTACJI", "ZAAKCEPTOWANY", "PRZETWARZANIE"):
        assert UstawieniaStrumienia(film={"nazwa": "a", "status": status}).bledy()


# program zamkniety w trakcie nadawania: to, co juz nadano, trafia zaszyfrowane do magazynu
def test_ratowanie_przerwanego_strumienia(tmp_path):
    folder = tmp_path / "magazyn"
    (folder / magazyn.FOLDER_TYMCZASOWY).mkdir(parents=True)
    (folder / magazyn.FOLDER_TYMCZASOWY / "abc.mp4").write_bytes(b"\x00" * 1000)
    magazyn.dodaj_strumien({"id": "s1", "status": STATUS_NA_ZYWO, "wynik": "", "wynik_tymczasowy": "abc.mp4"},
                           folder)
    magazyn.napraw_po_przerwaniu(folder)
    wpis = magazyn.wczytaj_strumienie(folder)[0]
    assert wpis["status"] == STATUS_ZAKONCZONY and "przerwany" in wpis["blad"]
    assert wpis["wynik"] == "abc.mp4" and (folder / "abc.mp4").exists()
    assert not (folder / magazyn.FOLDER_TYMCZASOWY / "abc.mp4").exists()
