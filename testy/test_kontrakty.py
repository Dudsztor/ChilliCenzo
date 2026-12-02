# testy wspolnych klas i atrap

import pytest

from chillicenzo import atrapy
from chillicenzo.kontrakty import (
    KLASA_TWARZ, ROLA_ADMIN, BladLogowania, Ramka, Slowo, UstawieniaZadania, Wykrycie,
)


# domyslne ustawienia sa poprawne
def test_domyslne_ustawienia():
    assert UstawieniaZadania().bledy() == []


# wszystko wylaczone = blad
def test_co_najmniej_jedna_opcja():
    ustawienia = UstawieniaZadania(rozmazuj_twarze=False, rozmazuj_tekst=False, moduluj_glos=False)
    assert len(ustawienia.bledy()) == 1


# rozdzielczosc od 720p do 4K
def test_rozdzielczosc():
    assert UstawieniaZadania(rozdzielczosc_wyjscia=(1280, 720)).bledy() == []
    assert UstawieniaZadania(rozdzielczosc_wyjscia=(3840, 2160)).bledy() == []
    assert UstawieniaZadania(rozdzielczosc_wyjscia=(640, 480)).bledy() != []
    assert UstawieniaZadania(rozdzielczosc_wyjscia=(7680, 4320)).bledy() != []


# 6 zdjec reportera to za duzo
def test_za_duzo_zdjec():
    ustawienia = UstawieniaZadania(zdjecia_reportera=["1.jpg", "2.jpg", "3.jpg", "4.jpg", "5.jpg", "6.jpg"] * 3)
    assert ustawienia.bledy() != []


# atrapy zwracaja to co obiecuja kontrakty
def test_atrapy(tmp_path):
    wykrycie = Wykrycie(Ramka(0, 0, 10, 10), KLASA_TWARZ, 0.9)
    assert atrapy.AtrapaDetektora().wykryj(None) == []
    assert atrapy.AtrapaTrackera().aktualizuj([wykrycie], 0)[0].ramka == wykrycie.ramka

    slowa = atrapy.AtrapaTranskrypcji().transkrybuj("nagranie.wav")
    for slowo in slowa:
        assert isinstance(slowo, Slowo)
    assert len(atrapy.AtrapaWykrywaczaDanychOsobowych().znajdz(slowa)) == 1

    # zapis i odczyt z atrapy magazynu
    zrodlo = tmp_path / "plik.bin"
    zrodlo.write_bytes(b"abc")
    magazyn = atrapy.AtrapaMagazynu(tmp_path / "magazyn")
    id_pliku = magazyn.zapisz(zrodlo)
    with magazyn.otworz(id_pliku) as plik:
        assert plik.read() == b"abc"
    magazyn.usun(id_pliku)

    # logowanie: dobry i zly kod 2FA
    logowanie = atrapy.AtrapaUwierzytelniania()
    assert logowanie.zaloguj("admin", "haslo", "000000").rola == ROLA_ADMIN
    with pytest.raises(BladLogowania):
        logowanie.zaloguj("admin", "haslo", "123456")
