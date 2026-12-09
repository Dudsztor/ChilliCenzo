# kody jednorazowe z aplikacji uwierzytelniajacej (TOTP, RFC 6238): 6 cyfr, nowy co 30 s, HMAC-SHA1
# dziala z Google Authenticator, Microsoft Authenticator, Aegis, 1Password itd.

import base64
import hashlib
import hmac
import secrets
import struct
from urllib.parse import quote

KROK_S = 30
CYFRY = 6
# akceptujemy kod z poprzedniego i nastepnego kroku (zegar telefonu moze sie spieszyc albo spozniac o ~30 s)
TOLERANCJA_KROKOW = 1
WYDAWCA = "ChilliCenzo"


# nowy losowy sekret (160 bitow, jak zaleca RFC 4226) w base32 bez "=" na koncu
def nowy_sekret():
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


# sekret wpisany przez czlowieka: bez spacji, wielkie litery, z dopelnieniem "="
def _bajty_sekretu(sekret):
    tekst = sekret.replace(" ", "").upper()
    return base64.b32decode(tekst + "=" * (-len(tekst) % 8))


# sekret w grupach po 4 znaki (latwiej przepisac do aplikacji recznie)
def sekret_do_przepisania(sekret):
    return " ".join(sekret[i:i + 4] for i in range(0, len(sekret), 4))


def krok_czasu(teraz):
    return int(teraz // KROK_S)


# kod dla danego kroku czasu (HOTP z RFC 4226 na liczniku = krok)
def kod(sekret, krok, cyfry=CYFRY, algorytm=hashlib.sha1):
    skrot = hmac.new(_bajty_sekretu(sekret) if isinstance(sekret, str) else sekret,
                     struct.pack(">Q", krok), algorytm).digest()
    przesuniecie = skrot[-1] & 0x0F
    liczba = struct.unpack(">I", skrot[przesuniecie:przesuniecie + 4])[0] & 0x7FFFFFFF
    return str(liczba % 10 ** cyfry).zfill(cyfry)


# sprawdzenie kodu: zwraca krok, dla ktorego kod pasuje, albo None
# ostatni_krok = krok ostatnio uzytego kodu: ten sam kod (i starsze) nie przejdzie drugi raz
def sprawdz(sekret, wpisany, teraz, ostatni_krok=-1):
    wpisany = (wpisany or "").replace(" ", "")
    if len(wpisany) != CYFRY or not wpisany.isdigit():
        return None
    teraz_krok = krok_czasu(teraz)
    for krok in range(teraz_krok - TOLERANCJA_KROKOW, teraz_krok + TOLERANCJA_KROKOW + 1):
        if krok > ostatni_krok and hmac.compare_digest(kod(sekret, krok), wpisany):
            return krok
    return None


# adres do kodu QR (aplikacja po zeskanowaniu sama dodaje konto)
def adres_qr(sekret, login, wydawca=WYDAWCA):
    etykieta = quote(f"{wydawca}:{login}")
    return f"otpauth://totp/{etykieta}?secret={sekret}&issuer={quote(wydawca)}&digits={CYFRY}&period={KROK_S}"
