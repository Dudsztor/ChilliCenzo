# rzeczy wspolne dla testow: robienie malych filmow przez ffmpeg

import shutil
import subprocess

import pytest

# czy ffmpeg i ffprobe sa na komputerze
jest_ffmpeg = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None

# testy z tym oznaczeniem sa pomijane jak nie ma ffmpeg
wymaga_ffmpeg = pytest.mark.skipif(not jest_ffmpeg, reason="brak FFmpeg w PATH")


# robi krotki film testowy (kolorowa plansza z ffmpeg, opcjonalnie z piskiem)
def zrob_film(sciezka, kodek="libx264", obraz=True, dzwiek=False):
    polecenie = ["ffmpeg", "-y", "-v", "error"]
    if obraz:
        polecenie += ["-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=1"]
    if dzwiek:
        polecenie += ["-f", "lavfi", "-i", "sine=duration=1"]
    if obraz:
        polecenie += ["-c:v", kodek, "-pix_fmt", "yuv420p"]
    polecenie.append(str(sciezka))
    subprocess.run(polecenie, check=True)
    return sciezka


# gotowy film H.264, tmp_path to folder tymczasowy od pytesta
@pytest.fixture
def film_h264(tmp_path):
    return zrob_film(tmp_path / "film.mp4")


# testy szyfruja osobnym kluczem w folderze tymczasowym, a nie prawdziwym kluczem z APPDATA
@pytest.fixture(autouse=True)
def klucz_testowy(tmp_path_factory, monkeypatch):
    from chillicenzo.dane import szyfrowanie
    monkeypatch.setattr(szyfrowanie, "PLIK_KLUCZA", tmp_path_factory.getbasetemp() / "klucz_testowy.bin")


# zdjecia reportera w testach to male obrazki bez twarzy, wiec sprawdzanie twarzy jest wylaczone
# (test z oznaczeniem prawdziwe_twarze uzywa prawdziwego modelu)
@pytest.fixture(autouse=True)
def bez_wykrywania_twarzy(request, monkeypatch):
    if "prawdziwe_twarze" in request.keywords:
        return
    from chillicenzo.dane import reporterzy
    monkeypatch.setattr(reporterzy, "czy_twarz", lambda plik: True)
