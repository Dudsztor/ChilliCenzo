# logowanie z 2FA: TOTP (wektory z RFC 6238), hasla scrypt, blokada po 5 probach, kody zapasowe,
# zarzadzanie kontami i okna przechodzone sama klawiatura

import hashlib
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit

from chillicenzo.dane import uzytkownicy
from chillicenzo.kontrakty import ROLA_ADMIN, ROLA_ARCHIWUM, BladLogowania, BrakUprawnien, WymaganaKonfiguracja
from chillicenzo.uslugi import logowanie, totp
from chillicenzo.uslugi.logowanie import BladKonta, Uwierzytelnianie

HASLO = "kwiat lato rower 7"
START = 1_800_000_000.0


class Zegar:
    def __init__(self):
        self.czas = START

    def __call__(self):
        return self.czas

    # nastepny krok TOTP (kod z tego samego kroku nie przejdzie drugi raz)
    def dalej(self, sekundy=totp.KROK_S):
        self.czas += sekundy


# lekki scrypt w testach (prawdziwe parametry licza ~0,1 s na haslo)
@pytest.fixture(autouse=True)
def szybki_scrypt(monkeypatch):
    monkeypatch.setattr(uzytkownicy, "PARAMETRY_HASLA", {"n": 2 ** 4, "r": 8, "p": 1})
    monkeypatch.setattr(uzytkownicy, "PARAMETRY_KODOW", {"n": 2 ** 4, "r": 8, "p": 1})


@pytest.fixture
def zegar():
    return Zegar()


@pytest.fixture
def uw(tmp_path, zegar):
    return Uwierzytelnianie(tmp_path, zegar)


def kod_teraz(sekret, zegar):
    return totp.kod(sekret, totp.krok_czasu(zegar()))


# admin z 2FA; zwraca (sekret, kody zapasowe)
def zrob_admina(uw, zegar, login="admin"):
    sekret = totp.nowy_sekret()
    _, kody = uw.utworz_pierwszego_admina(login, HASLO, sekret, kod_teraz(sekret, zegar))
    zegar.dalej()
    return sekret, kody


# ---------- TOTP ----------

# wektory testowe z RFC 6238 (SHA1, 8 cyfr, sekret "12345678901234567890")
@pytest.mark.parametrize("czas, oczekiwany", [
    (59, "94287082"), (1111111109, "07081804"), (1111111111, "14050471"),
    (1234567890, "89005924"), (2000000000, "69279037"), (20000000000, "65353130"),
])
def test_totp_rfc6238(czas, oczekiwany):
    assert totp.kod(b"12345678901234567890", totp.krok_czasu(czas), cyfry=8, algorytm=hashlib.sha1) == oczekiwany


def test_totp_okno_i_jednorazowosc():
    sekret = totp.nowy_sekret()
    krok = totp.krok_czasu(START)
    # zegar telefonu o krok do tylu albo do przodu: przechodzi, o dwa: nie
    assert totp.sprawdz(sekret, totp.kod(sekret, krok - 1), START) == krok - 1
    assert totp.sprawdz(sekret, totp.kod(sekret, krok + 1), START) == krok + 1
    assert totp.sprawdz(sekret, totp.kod(sekret, krok + 2), START) is None
    # ten sam kod drugi raz (ostatni_krok = krok) nie przejdzie
    assert totp.sprawdz(sekret, totp.kod(sekret, krok), START, ostatni_krok=krok) is None
    assert totp.sprawdz(sekret, "12ab56", START) is None


def test_sekret_i_adres_qr():
    sekret = totp.nowy_sekret()
    assert len(sekret) == 32 and sekret.isalnum()
    # sekret przepisany z odstepami i malymi literami dalej dziala
    reczny = totp.sekret_do_przepisania(sekret).lower()
    assert totp.kod(reczny, 5) == totp.kod(sekret, 5)
    adres = totp.adres_qr(sekret, "jan")
    assert adres.startswith("otpauth://totp/ChilliCenzo%3Ajan?secret=" + sekret)


# ---------- hasla i plik ----------

def test_skroty_hasel_z_sola():
    a, b = uzytkownicy.skrot_hasla("to samo haslo"), uzytkownicy.skrot_hasla("to samo haslo")
    assert a["skrot"] != b["skrot"]
    assert uzytkownicy.sprawdz_haslo("to samo haslo", a) and uzytkownicy.sprawdz_haslo("to samo haslo", b)
    assert not uzytkownicy.sprawdz_haslo("inne haslo", a)


def test_plik_kont_zaszyfrowany(uw, zegar, tmp_path):
    sekret, kody = zrob_admina(uw, zegar)
    bajty = (tmp_path / uzytkownicy.NAZWA_PLIKU).read_bytes()
    assert bajty.startswith(b"CCZ1")
    for jawne in [HASLO, sekret, kody[0], "admin"]:
        assert jawne.encode() not in bajty


# ---------- logowanie ----------

def test_dobre_logowanie(uw, zegar):
    sekret, _ = zrob_admina(uw, zegar)
    uzytkownik = uw.zaloguj("Admin", HASLO, kod_teraz(sekret, zegar))
    assert (uzytkownik.login, uzytkownik.rola) == ("admin", ROLA_ADMIN)


# zly login, haslo i kod: ten sam komunikat
def test_jeden_komunikat_dla_zlych_danych(uw, zegar):
    sekret, _ = zrob_admina(uw, zegar)
    kod = kod_teraz(sekret, zegar)
    for login, haslo, wpisany in [("nikt", HASLO, kod), ("admin", "zle haslo", kod), ("admin", HASLO, "000000"),
                                  ("admin", HASLO, "")]:
        with pytest.raises(BladLogowania) as blad:
            uw.zaloguj(login, haslo, wpisany)
        assert str(blad.value) == logowanie.ZLE_DANE


def test_kod_tylko_raz(uw, zegar):
    sekret, _ = zrob_admina(uw, zegar)
    kod = kod_teraz(sekret, zegar)
    uw.zaloguj("admin", HASLO, kod)
    with pytest.raises(BladLogowania):
        uw.zaloguj("admin", HASLO, kod)
    zegar.dalej()
    uw.zaloguj("admin", HASLO, kod_teraz(sekret, zegar))


def test_kod_zapasowy_dziala_raz(uw, zegar):
    _, kody = zrob_admina(uw, zegar)
    assert len(kody) == logowanie.ILE_KODOW_ZAPASOWYCH and len(set(kody)) == len(kody)
    # wielkosc liter i kreska nie maja znaczenia
    uw.zaloguj("admin", HASLO, kody[0].lower().replace("-", ""))
    with pytest.raises(BladLogowania):
        uw.zaloguj("admin", HASLO, kody[0])
    uw.zaloguj("admin", HASLO, kody[1])
    assert uw.lista_kont()[0]["kody_zapasowe"] == logowanie.ILE_KODOW_ZAPASOWYCH - 2


# 5 nieudanych prob = blokada 15 min, tez po ponownym uruchomieniu programu (nowy obiekt)
def test_blokada(uw, zegar, tmp_path):
    sekret, _ = zrob_admina(uw, zegar)
    for _ in range(logowanie.MAKS_PROB - 1):
        with pytest.raises(BladLogowania, match="Nieprawidłowy"):
            uw.zaloguj("admin", "zle haslo", "123456")
    with pytest.raises(BladLogowania, match="zablokowane"):
        uw.zaloguj("admin", "zle haslo", "123456")

    po_restarcie = Uwierzytelnianie(tmp_path, zegar)
    zegar.dalej(14 * 60)
    with pytest.raises(BladLogowania, match="zablokowane"):
        po_restarcie.zaloguj("admin", HASLO, kod_teraz(sekret, zegar))
    zegar.dalej(61)
    assert po_restarcie.zaloguj("admin", HASLO, kod_teraz(sekret, zegar)).login == "admin"


# udane logowanie zeruje licznik
def test_licznik_zerowany(uw, zegar):
    sekret, _ = zrob_admina(uw, zegar)
    for _ in range(logowanie.MAKS_PROB - 1):
        with pytest.raises(BladLogowania):
            uw.zaloguj("admin", "zle", "")
    uw.zaloguj("admin", HASLO, kod_teraz(sekret, zegar))
    with pytest.raises(BladLogowania, match="Nieprawidłowy"):
        uw.zaloguj("admin", "zle", "")


def test_pierwszy_admin(uw, zegar):
    assert not uw.czy_sa_konta()
    sekret = totp.nowy_sekret()
    with pytest.raises(BladKonta, match="12 znaków"):
        uw.utworz_pierwszego_admina("admin", "krotkie", sekret, kod_teraz(sekret, zegar))
    with pytest.raises(BladKonta, match="Kod"):
        uw.utworz_pierwszego_admina("admin", HASLO, sekret, "000000")
    assert not uw.czy_sa_konta()
    zrob_admina(uw, zegar)
    # drugi raz sie nie da (np. ktos skasowal okno logowania)
    with pytest.raises(BladKonta, match="już istnieje"):
        zrob_admina(uw, zegar, "inny")


# ---------- nowe konto i resety ----------

def test_nowe_konto_konczy_konfiguracje(uw, zegar):
    zrob_admina(uw, zegar)
    admin = logowanie._uzytkownik(uzytkownicy.wczytaj(uw.folder)[0])
    tymczasowe = uw.dodaj_konto(admin, "Archiwista", ROLA_ARCHIWUM)

    with pytest.raises(WymaganaKonfiguracja) as wymagana:
        uw.zaloguj("archiwista", tymczasowe, "")
    assert wymagana.value.zmiana_hasla and wymagana.value.ustaw_2fa

    sekret = totp.nowy_sekret()
    bilet = wymagana.value.bilet
    with pytest.raises(BladKonta, match="inne niż"):
        uw.dokoncz_konfiguracje(bilet, tymczasowe, sekret, kod_teraz(sekret, zegar))
    uzytkownik, kody = uw.dokoncz_konfiguracje(bilet, "nowe haslo archiwisty", sekret, kod_teraz(sekret, zegar))
    assert uzytkownik.rola == ROLA_ARCHIWUM and len(kody) == logowanie.ILE_KODOW_ZAPASOWYCH
    # bilet jest jednorazowy
    with pytest.raises(BladKonta):
        uw.dokoncz_konfiguracje(bilet, "nowe haslo archiwisty", sekret, kod_teraz(sekret, zegar))

    zegar.dalej()
    with pytest.raises(BladLogowania):
        uw.zaloguj("archiwista", tymczasowe, kod_teraz(sekret, zegar))
    assert uw.zaloguj("archiwista", "nowe haslo archiwisty", kod_teraz(sekret, zegar)).login == "archiwista"


def test_bilet_wygasa(uw, zegar):
    zrob_admina(uw, zegar)
    admin = logowanie._uzytkownik(uzytkownicy.wczytaj(uw.folder)[0])
    tymczasowe = uw.dodaj_konto(admin, "jan", ROLA_ARCHIWUM)
    with pytest.raises(WymaganaKonfiguracja) as wymagana:
        uw.zaloguj("jan", tymczasowe, "")
    zegar.dalej(logowanie.CZAS_BILETU_S + 1)
    sekret = totp.nowy_sekret()
    with pytest.raises(BladKonta, match="Minął czas"):
        uw.dokoncz_konfiguracje(wymagana.value.bilet, "wiosna morze 4521", sekret, kod_teraz(sekret, zegar))


# reset 2FA: haslo zostaje, przy logowaniu (bez kodu) tylko nowe parowanie
def test_reset_2fa_i_hasla(uw, zegar):
    zrob_admina(uw, zegar)
    admin = logowanie._uzytkownik(uzytkownicy.wczytaj(uw.folder)[0])
    tymczasowe = uw.dodaj_konto(admin, "jan", ROLA_ARCHIWUM)
    with pytest.raises(WymaganaKonfiguracja) as wymagana:
        uw.zaloguj("jan", tymczasowe, "")
    sekret = totp.nowy_sekret()
    uw.dokoncz_konfiguracje(wymagana.value.bilet, "wiosna morze 4521", sekret, kod_teraz(sekret, zegar))

    uw.resetuj_2fa(admin, "jan")
    with pytest.raises(WymaganaKonfiguracja) as wymagana:
        uw.zaloguj("jan", "wiosna morze 4521", "")
    assert not wymagana.value.zmiana_hasla and wymagana.value.ustaw_2fa

    nowe = uw.resetuj_haslo(admin, "jan")
    with pytest.raises(WymaganaKonfiguracja) as wymagana:
        uw.zaloguj("jan", nowe, "")
    assert wymagana.value.zmiana_hasla


def test_ochrona_kont(uw, zegar):
    zrob_admina(uw, zegar)
    admin = logowanie._uzytkownik(uzytkownicy.wczytaj(uw.folder)[0])
    # siebie nie zmieniamy w zakladce (tylko w "Moje konto"), wiec ostatniego admina nie da sie usunac
    # ani wylaczyc: zawsze zostaje ten, ktory wykonuje zmiane
    for zmiana in [lambda: uw.usun_konto(admin, "admin"), lambda: uw.ustaw_aktywne(admin, "admin", False)]:
        with pytest.raises(BladKonta, match="Moje konto"):
            zmiana()
    uw.dodaj_konto(admin, "admin2", ROLA_ADMIN)
    admin2 = logowanie._uzytkownik(uzytkownicy.wczytaj(uw.folder)[1])
    uw.ustaw_aktywne(admin2, "admin", False)
    # wylaczony admin nie zarzadza juz kontami
    with pytest.raises(BrakUprawnien):
        uw.usun_konto(admin, "admin2")
    # konto "archiwum" niczego nie zmienia
    uw.dodaj_konto(admin2, "arch", ROLA_ARCHIWUM)
    arch = logowanie._uzytkownik([k for k in uzytkownicy.wczytaj(uw.folder) if k["login"] == "arch"][0])
    with pytest.raises(BrakUprawnien):
        uw.usun_konto(arch, "admin2")
    with pytest.raises(BladKonta, match="już istnieje"):
        uw.dodaj_konto(admin2, "ARCH", ROLA_ARCHIWUM)


def test_wylaczone_konto(uw, zegar):
    sekret, _ = zrob_admina(uw, zegar)
    admin = logowanie._uzytkownik(uzytkownicy.wczytaj(uw.folder)[0])
    uw.dodaj_konto(admin, "admin2", ROLA_ADMIN)
    admin2 = logowanie._uzytkownik(uzytkownicy.wczytaj(uw.folder)[1])
    uw.ustaw_aktywne(admin2, "admin", False)
    with pytest.raises(BladLogowania, match="wyłączone"):
        uw.zaloguj("admin", HASLO, kod_teraz(sekret, zegar))


def test_moje_konto(uw, zegar):
    sekret, kody = zrob_admina(uw, zegar)
    admin = logowanie._uzytkownik(uzytkownicy.wczytaj(uw.folder)[0])
    with pytest.raises(BladKonta, match="Obecne"):
        uw.zmien_haslo(admin, "zle", "calkiem nowe haslo 1")
    uw.zmien_haslo(admin, HASLO, "calkiem nowe haslo 1")

    with pytest.raises(BladKonta, match="Nieprawidłowy"):
        uw.nowe_kody_zapasowe(admin, "000000")
    nowe_kody = uw.nowe_kody_zapasowe(admin, kod_teraz(sekret, zegar))
    zegar.dalej()
    with pytest.raises(BladLogowania):
        uw.zaloguj("admin", "calkiem nowe haslo 1", kody[0])  # stare kody juz nie dzialaja

    # nowy telefon: kod zapasowy zamiast starej aplikacji
    nowy = totp.nowy_sekret()
    uw.sparuj_ponownie(admin, nowe_kody[0], nowy, kod_teraz(nowy, zegar))
    zegar.dalej()
    with pytest.raises(BladLogowania):
        uw.zaloguj("admin", "calkiem nowe haslo 1", kod_teraz(sekret, zegar))
    assert uw.zaloguj("admin", "calkiem nowe haslo 1", kod_teraz(nowy, zegar)).login == "admin"


# ---------- okna, sama klawiatura ----------

@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


# pisanie w polu, ktore ma fokus, i Tab do nastepnego
def wpisz(okno, tekst):
    pole = QApplication.focusWidget()
    assert isinstance(pole, QLineEdit), f"fokus jest na {pole!r}"
    QTest.keyClicks(pole, tekst)


def pokaz(okno):
    okno.show()
    okno.activateWindow()
    QTest.qWaitForWindowActive(okno)


# pierwsze uruchomienie: login, haslo x2, sekret (do przepisania), kod i Enter, bez myszy
def test_kreator_admina_klawiatura(app, uw, zegar, monkeypatch):
    from chillicenzo.gui import konfiguracja_konta
    pokazane_kody = []
    monkeypatch.setattr(konfiguracja_konta.OknoKodowZapasowych, "exec",
                        lambda self: pokazane_kody.append(self.kody) or QDialog.Accepted)
    okno = konfiguracja_konta.OknoKonfiguracjiKonta(uw)
    pokaz(okno)

    assert QApplication.focusWidget() is okno.pole_login
    okno.pole_login.selectAll()
    wpisz(okno, "szef")
    QTest.keyClick(QApplication.focusWidget(), Qt.Key_Tab)
    wpisz(okno, HASLO)
    QTest.keyClick(QApplication.focusWidget(), Qt.Key_Tab)
    wpisz(okno, "inne haslo, literowka")
    # Enter: hasla sie roznia -> blad i fokus w polu "Powtórz"
    QTest.keyClick(QApplication.focusWidget(), Qt.Key_Return)
    assert "różnią" in okno.napis_bledu.text()
    assert QApplication.focusWidget() is okno.pole_haslo2
    wpisz(okno, HASLO)  # tekst byl zaznaczony, wiec go zastepujemy

    # Alt+K = pole kodu (sekret uzytkownik przepisuje z pola tylko do odczytu)
    QTest.keyClick(okno, Qt.Key_K, Qt.AltModifier)
    assert QApplication.focusWidget() is okno.panel.pole_kodu
    wpisz(okno, kod_teraz(okno.panel.sekret, zegar))
    QTest.keyClick(QApplication.focusWidget(), Qt.Key_Return)

    assert okno.result() == QDialog.Accepted
    assert okno.uzytkownik.login == "szef"
    assert len(pokazane_kody[0]) == logowanie.ILE_KODOW_ZAPASOWYCH
    assert okno.panel.pole_sekretu.isReadOnly() and okno.panel.pole_sekretu.text().replace(" ", "") == okno.panel.sekret


# okno logowania: zle dane -> komunikat i fokus w hasle; potem Enter loguje
def test_logowanie_klawiatura(app, uw, zegar):
    from chillicenzo.gui.okno_logowania import OknoLogowania
    sekret, _ = zrob_admina(uw, zegar)
    okno = OknoLogowania(uw)
    pokaz(okno)
    assert QApplication.focusWidget() is okno.pole_login
    wpisz(okno, "admin")
    QTest.keyClick(QApplication.focusWidget(), Qt.Key_Tab)
    wpisz(okno, "zle haslo")
    QTest.keyClick(QApplication.focusWidget(), Qt.Key_Tab)
    wpisz(okno, "123456")
    QTest.keyClick(QApplication.focusWidget(), Qt.Key_Return)
    assert logowanie.ZLE_DANE in okno.etykieta_bledu.text()
    assert QApplication.focusWidget() is okno.pole_haslo
    assert okno.pole_kod.text() == ""

    wpisz(okno, HASLO)
    QTest.keyClick(okno, Qt.Key_K, Qt.AltModifier)
    wpisz(okno, kod_teraz(sekret, zegar))
    QTest.keyClick(QApplication.focusWidget(), Qt.Key_Return)
    assert okno.result() == QDialog.Accepted
    assert okno.uzytkownik.login == "admin"


# nowe konto: logowanie bez kodu otwiera dokonczenie konfiguracji, a po nim od razu wchodzimy
def test_logowanie_nowego_konta(app, uw, zegar, monkeypatch):
    from chillicenzo.gui import konfiguracja_konta
    from chillicenzo.gui.okno_logowania import OknoLogowania
    zrob_admina(uw, zegar)
    admin = logowanie._uzytkownik(uzytkownicy.wczytaj(uw.folder)[0])
    tymczasowe = uw.dodaj_konto(admin, "jan", ROLA_ARCHIWUM)

    def konfiguruj(self):
        assert self.pole_login is None and self.pole_haslo is not None and self.panel is not None
        self.pole_haslo.setText("wiosna morze 4521")
        self.pole_haslo2.setText("wiosna morze 4521")
        self.panel.pole_kodu.setText(kod_teraz(self.panel.sekret, zegar))
        self.zatwierdz()
        return self.result()
    monkeypatch.setattr(konfiguracja_konta.OknoKonfiguracjiKonta, "exec", konfiguruj)
    monkeypatch.setattr(konfiguracja_konta.OknoKodowZapasowych, "exec", lambda self: QDialog.Accepted)

    okno = OknoLogowania(uw)
    okno.pole_login.setText("jan")
    okno.pole_haslo.setText(tymczasowe)
    okno.zaloguj()
    assert okno.result() == QDialog.Accepted
    assert okno.uzytkownik.rola == ROLA_ARCHIWUM


# kody zapasowe: bez zaznaczenia "zapisalem" nie da sie zamknac (Esc tez nie)
def test_okno_kodow_zapasowych(app):
    from chillicenzo.gui.konfiguracja_konta import OknoKodowZapasowych
    okno = OknoKodowZapasowych(["AAAA-BBBB", "CCCC-DDDD"])
    pokaz(okno)
    QTest.keyClick(okno, Qt.Key_Escape)
    assert okno.isVisible()
    QTest.keyClick(okno, Qt.Key_B, Qt.AltModifier)  # Alt+B = "Zapisałem kody w bezpiecznym miejscu"
    QTest.qWait(300)  # skrot "klika" z krotka animacja
    assert okno.pole_zapisane.isChecked()
    QTest.keyClick(okno, Qt.Key_Escape)
    assert not okno.isVisible()
    assert "AAAA-BBBB" in okno.tekst_pliku()
    # Enter w oknie nie kopiuje ani nie zapisuje, tylko "Dalej"
    from PySide6.QtWidgets import QPushButton
    assert [p.text() for p in okno.findChildren(QPushButton) if p.isDefault()] == ["&Dalej"]


# zakladka "Uzytkownicy": lista kont, przyciski przy cudzym koncie, swoje konto zablokowane
def test_zakladka_uzytkownicy(app, uw, zegar, monkeypatch):
    from chillicenzo.gui import zakladka_uzytkownicy
    zrob_admina(uw, zegar)
    admin = logowanie._uzytkownik(uzytkownicy.wczytaj(uw.folder)[0])
    uw.dodaj_konto(admin, "jan", ROLA_ARCHIWUM)
    zakladka = zakladka_uzytkownicy.ZakladkaUzytkownicy(uw, admin)
    zakladka.odswiez()
    assert zakladka.tabela.rowCount() == 2
    assert not zakladka.tabela.tabKeyNavigation()
    assert zakladka.tabela.item(0, 0).text() == "admin (ty)"
    assert zakladka.tabela.item(1, 2).text().startswith("nie")

    zakladka.tabela.selectRow(0)
    assert not zakladka.przycisk_usun.isEnabled()
    zakladka.tabela.selectRow(1)
    assert zakladka.przycisk_usun.isEnabled() and not zakladka.przycisk_odblokuj.isEnabled()

    monkeypatch.setattr(zakladka_uzytkownicy, "potwierdz", lambda *a: True)
    zakladka.usun()
    assert [k["login"] for k in uw.lista_kont()] == ["admin"]
    assert "Usunięto" in zakladka.napis_stanu.text()


# prawdziwe parametry scrypt (n=2^15) dzialaja (domyslny limit pamieci OpenSSL by je odrzucil) i nie sa za wolne
def test_prawdziwe_parametry_scrypt(monkeypatch):
    import time
    monkeypatch.undo()
    start = time.perf_counter()
    zapis = uzytkownicy.skrot_hasla("haslo")
    assert zapis["parametry"]["n"] == 2 ** 15
    assert uzytkownicy.sprawdz_haslo("haslo", zapis)
    assert time.perf_counter() - start < 3
