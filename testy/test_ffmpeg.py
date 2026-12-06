# testy odczytu filmu przez ffprobe

import json
import subprocess

import pytest

from chillicenzo.potoki import ffmpeg
from chillicenzo.potoki.ffmpeg import BladFilmu, odczytaj_film
from conftest import wymaga_ffmpeg, zrob_film


# udawany wynik ffprobe, zeby nie potrzebowac prawdziwego pliku
class UdawanyWynik:
    def __init__(self, dane):
        self.returncode = 0
        self.stdout = json.dumps(dane)


# podmienia subprocess.run na funkcje ktora rzuca blad albo zwraca podane dane
def podmien_ffprobe(monkeypatch, dane=None, blad=None):
    def udawany_run(*args, **kwargs):
        if blad is not None:
            raise blad
        return UdawanyWynik(dane)
    monkeypatch.setattr(ffmpeg.subprocess, "run", udawany_run)


# brak ffprobe na komputerze
def test_brak_ffprobe(monkeypatch):
    podmien_ffprobe(monkeypatch, blad=FileNotFoundError())
    with pytest.raises(BladFilmu, match="ffprobe"):
        odczytaj_film("film.mp4")


# ffprobe sie zawiesil
def test_zawieszony_ffprobe(monkeypatch):
    podmien_ffprobe(monkeypatch, blad=subprocess.TimeoutExpired("ffprobe", 60))
    with pytest.raises(BladFilmu, match="zbyt długo"):
        odczytaj_film("film.mp4")


# w kontenerze jest "N/A", wiec dlugosc ma byc wzieta ze sciezki wideo
def test_dlugosc_ze_sciezki_wideo(monkeypatch):
    podmien_ffprobe(monkeypatch, {
        "streams": [{"codec_name": "h264", "width": 1920, "height": 1080, "duration": "12.5"}],
        "format": {"duration": "N/A"},
    })
    assert odczytaj_film("film.mp4")["dlugosc"] == 12.5


# nigdzie nie ma dlugosci, ma byc nasz blad a nie KeyError
def test_brak_dlugosci(monkeypatch):
    podmien_ffprobe(monkeypatch, {
        "streams": [{"codec_name": "h264", "width": 1920, "height": 1080}],
        "format": {},
    })
    with pytest.raises(BladFilmu, match="długości"):
        odczytaj_film("film.mp4")


# prawdziwy film z ffmpeg
@wymaga_ffmpeg
def test_prawdziwy_film(film_h264):
    info = odczytaj_film(film_h264)
    assert info["kodek"] == "h264"
    assert info["szerokosc"] == 320
    assert info["wysokosc"] == 240
    assert 0.8 < info["dlugosc"] < 1.2


# plik z samym dzwiekiem
@wymaga_ffmpeg
def test_sam_dzwiek(tmp_path):
    plik = zrob_film(tmp_path / "dzwiek.mp4", obraz=False, dzwiek=True)
    with pytest.raises(BladFilmu, match="obrazu"):
        odczytaj_film(plik)


# plik ktory tylko udaje mp4
@wymaga_ffmpeg
def test_to_nie_film(tmp_path):
    plik = tmp_path / "smieci.mp4"
    plik.write_bytes(b"to nie jest film")
    with pytest.raises(BladFilmu):
        odczytaj_film(plik)


# wybor kodera: NVENC -> AMD AMF -> x264
def test_opcje_kodera_amf_i_x264(monkeypatch):
    monkeypatch.setitem(ffmpeg.KODER, "typ", None)
    monkeypatch.setitem(ffmpeg.KODER, "karta", None)
    monkeypatch.setattr(ffmpeg, "_sprawdz_koder", lambda kodek: kodek == "h264_amf")
    opcje = ffmpeg.opcje_kodera(1920, 1080)
    assert "h264_amf" in opcje
    assert ffmpeg.czy_nvenc() is False

    # zbyt mala klatka -> fallback na libx264
    assert "libx264" in ffmpeg.opcje_kodera(64, 64)

    monkeypatch.setitem(ffmpeg.KODER, "typ", None)
    monkeypatch.setitem(ffmpeg.KODER, "karta", None)
    monkeypatch.setattr(ffmpeg, "_sprawdz_koder", lambda kodek: False)
    assert "libx264" in ffmpeg.opcje_kodera(1920, 1080)


# tryb na zywo: koder bez czekania na kolejne klatki (x264 bez zerolatency dokladal ok. 0,8 s)
def test_opcje_na_zywo():
    assert ffmpeg.opcje_na_zywo(30, ["-c:v", "libx264", "-preset", "veryfast"]) == [
        "-g", "60", "-bf", "0", "-tune", "zerolatency"]
    assert ffmpeg.opcje_na_zywo(25, ["-c:v", "h264_nvenc"])[4:] == ["-tune", "ll", "-delay", "0", "-zerolatency", "1"]
    assert ffmpeg.opcje_na_zywo(25, ["-c:v", "h264_amf"])[4:] == ["-usage", "lowlatency"]
    assert ffmpeg.opcje_na_zywo(10) == ["-g", "20", "-bf", "0", "-tune", "zerolatency"]
