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
