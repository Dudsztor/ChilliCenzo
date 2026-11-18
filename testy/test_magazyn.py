# testy magazynu z filmami

import pytest

from chillicenzo.dane import magazyn
from chillicenzo.dane.magazyn import BladMagazynu
from chillicenzo.potoki.ffmpeg import BladFilmu
from conftest import wymaga_ffmpeg, zrob_film


# wgranie filmu i usuniecie go
@wymaga_ffmpeg
def test_wgraj_i_usun(film_h264, tmp_path):
    folder = tmp_path / "magazyn"

    film = magazyn.wgraj_film(film_h264, folder)
    assert (folder / film["plik"]).exists()
    assert film["kodek"] == "H.264"
    assert film["status"] == "OCZEKUJE"
    assert magazyn.wczytaj_liste(folder) == [film]

    magazyn.usun_film(film["plik"], folder)
    assert not (folder / film["plik"]).exists()
    assert magazyn.wczytaj_liste(folder) == []


# film w kodeku innym niz H.264 / H.265
@wymaga_ffmpeg
def test_zly_kodek(tmp_path):
    plik = zrob_film(tmp_path / "mpeg4.mp4", kodek="mpeg4")
    with pytest.raises(BladFilmu, match="kodeki"):
        magazyn.sprawdz_film(plik)


# plik z innym rozszerzeniem
def test_zle_rozszerzenie(tmp_path):
    with pytest.raises(BladFilmu, match="MP4 i MOV"):
        magazyn.sprawdz_film(tmp_path / "film.avi")


# film dluzszy niz 30 minut (udajemy odczyt, zeby nie robic dlugiego filmu)
def test_za_dlugi_film(monkeypatch, tmp_path):
    def udawany_odczyt(sciezka):
        return {"kodek": "h264", "szerokosc": 1920, "wysokosc": 1080, "dlugosc": 1800.5}
    monkeypatch.setattr(magazyn, "odczytaj_film", udawany_odczyt)

    with pytest.raises(BladFilmu, match="30 minut"):
        magazyn.sprawdz_film(tmp_path / "film.mp4")


# zepsuta lista ma zostac nietknieta
def test_zepsuta_lista(tmp_path):
    lista = tmp_path / magazyn.NAZWA_LISTY
    lista.write_text("{ to nie json", encoding="utf-8")

    with pytest.raises(BladMagazynu, match="uszkodzona"):
        magazyn.wczytaj_liste(tmp_path)
    with pytest.raises(BladMagazynu):
        magazyn.usun_film("cokolwiek.mp4", tmp_path)

    assert lista.read_text(encoding="utf-8") == "{ to nie json"


# jak nie ma jeszcze listy to magazyn jest pusty
def test_brak_listy(tmp_path):
    assert magazyn.wczytaj_liste(tmp_path / "nie-ma") == []
