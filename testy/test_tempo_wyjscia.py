# dzwiek na zywo wychodzi z Mowy w stalym tempie (inaczej muxer wypuszczal obraz paczkami co kawalek Whispera)

from chillicenzo.potoki.broker.pracownik import TempoWyjscia


class Zegar:
    def __init__(self):
        self.teraz = 100.0

    def __call__(self):
        return self.teraz

    def spij(self, s):
        assert s > 0
        self.teraz += s


def test_rowne_tempo():
    zegar = Zegar()
    tempo = TempoWyjscia(5.0, zegar=zegar, spij=zegar.spij)
    tempo.czekaj(0.0)  # przed pierwszym dzwiekiem nie czeka
    assert zegar.teraz == 100.0
    tempo.przyszlo(1.0)  # chwila 1 s strumienia przyszla o 100 -> chwila 0 o 99
    zegar.teraz = 103.0  # analiza gotowa (w czasie)
    tempo.gotowy(0.0)
    assert tempo.opoznienie_s == 5.0 and tempo.zwiekszenia == 0
    # kawalki wychodza dokladnie o 99 + t + 5, niezaleznie od tego, kiedy byly gotowe
    for t in (0.0, 0.05, 0.10, 1.0):
        tempo.czekaj(t)
        assert abs(zegar.teraz - (104.0 + t)) < 1e-9


def test_spozniona_analiza_podnosi_opoznienie():
    zegar = Zegar()
    tempo = TempoWyjscia(5.0, zegar=zegar, spij=zegar.spij)
    tempo.przyszlo(0.0)  # chwila 0 o 100
    zegar.teraz = 110.0  # blok z chwili 3 s gotowy dopiero o 110 (termin 108)
    tempo.gotowy(3.0)
    assert tempo.zwiekszenia == 1
    assert abs(tempo.opoznienie_s - (5.0 + 2.0 + TempoWyjscia.MARGINES_S)) < 1e-9
    # dalej rowno, z nowym opoznieniem
    tempo.czekaj(3.0)
    assert abs(zegar.teraz - (110.0 + TempoWyjscia.MARGINES_S)) < 1e-9
    tempo.czekaj(3.5)
    assert abs(zegar.teraz - (110.5 + TempoWyjscia.MARGINES_S)) < 1e-9


# obraz, ktory czeka na dzwiek: do tej chwili strumienia w miejsce dzwieku idzie cisza
def test_obraz_czeka_do():
    zegar = Zegar()
    tempo = TempoWyjscia(5.0, zegar=zegar, spij=zegar.spij)
    assert tempo.obraz_czeka_do(3.0) == 0.0  # obrazu jeszcze nie bylo
    for sekunda in range(1, 6):  # obraz do chwili 1, 2, ... 5 s o 101, 102, ... 105
        zegar.teraz = 100.0 + sekunda
        tempo.obraz(float(sekunda))
    assert tempo.obraz_czeka_do(3.0) == 2.0  # o 105 trzy sekundy czeka obraz do chwili 2 s
    assert tempo.obraz_czeka_do(8.0) == 0.0
    # zrodlo stoi (obrazu nie przybywa): granica dochodzi do ostatniej klatki i dalej nie rosnie
    zegar.teraz = 200.0
    assert tempo.obraz_czeka_do(3.0) == 5.0
    assert tempo.kiedy_obraz(2.5) == 103.0
    assert tempo.kiedy_obraz(5.5) is None


# opoznienie dzwieku, ktore uroslo po spoznieniach, nie trzyma obrazu dluzej niz limit
def test_gotowy_dzwiek_nie_trzyma_obrazu():
    zegar = Zegar()
    tempo = TempoWyjscia(5.0, zegar=zegar, spij=zegar.spij)
    tempo.przyszlo(0.0)  # chwila 0 o 100
    tempo.opoznienie_s = 20.0  # po kilku spoznieniach
    zegar.teraz = 101.0
    tempo.obraz(1.0)  # obraz z chwili 1 s czeka od 101
    tempo.czekaj(1.0, 6.0)  # bez limitu wyszloby o 121
    assert abs(zegar.teraz - 107.0) < 1e-9
    assert abs(tempo.opoznienie_s - 6.0) < 1e-9
    # obraz jeszcze nie doszedl do tej chwili: zwykle tempo
    tempo.czekaj(2.0, 6.0)
    assert abs(zegar.teraz - 108.0) < 1e-9
