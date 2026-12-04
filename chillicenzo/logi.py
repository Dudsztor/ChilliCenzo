# zbieranie logow do pliku logi/chillicenzo.log (i na konsole), zeby bylo widac co program robi i ile to trwa
# w logach nie zapisujemy danych osobowych: zadnego odczytanego tekstu, slow z mowy ani nazw plikow uzytkownika

import logging
import re
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

FOLDER_LOGOW = Path(__file__).resolve().parent.parent / "logi"
PLIK_LOGOW = FOLDER_LOGOW / "chillicenzo.log"
# po 1 MB zaczynamy nowy plik, trzymamy 5 starych
ROZMIAR_PLIKU = 1_000_000
ILE_PLIKOW = 5
FORMAT = "%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s"

# haslo w adresie strumienia: rtsp://login:HASLO@kamera/... (tez rtsps, rtmp, srt, http)
WZOR_HASLA = re.compile(r"(?i)\b((?:rtsps?|rtmps?|srt|https?)://[^\s/@:]*):[^\s/@]*@")
# caly adres strumienia (do spacji albo cudzyslowu)
WZOR_ADRESU = re.compile(r"(?i)\b(?:rtsps?|rtmps?|srt|https?)://[^\s\"'<>]+")
# wartosc parametru w adresie: ?token=WARTOSC&... (tokeny, klucze, passphrase w srt)
# (przecinek, kropka albo nawias na samym koncu to juz tekst za adresem, np. "...?token=abc, dalej")
WZOR_PARAMETRU = re.compile(r"([?&;][^=&;#\s]+=)(?:[^&;#\s]*[^&;#\s,.)])?")


# tekst z adresami bez hasel i bez wartosci parametrow:
# rtsp://login:***@kamera/... (login zostaje, zeby bylo wiadomo, ktore konto), rtsp://host/x?token=***
# (nie wiemy, ktore parametry sa tajne, wiec ukrywamy wartosci wszystkich; nazwy zostaja)
def ukryj_haslo(tekst):
    tekst = WZOR_HASLA.sub(r"\1:***@", str(tekst))
    return WZOR_ADRESU.sub(lambda adres: WZOR_PARAMETRU.sub(r"\1***", adres.group(0)), tekst)


# filtr dla wszystkich handlerow: hasla i tokeny z adresow nie trafiaja do pliku ani na konsole,
# nawet jak ktos zaloguje adres albo blad ffmpeg z adresem (tez w tresci wyjatku)
class FiltrHasel(logging.Filter):
    def filter(self, rekord):
        wiadomosc = rekord.getMessage()
        ukryta = ukryj_haslo(wiadomosc)
        if ukryta != wiadomosc:
            rekord.msg, rekord.args = ukryta, None
        if rekord.exc_info and not rekord.exc_text:
            rekord.exc_text = ukryj_haslo(logging.Formatter().formatException(rekord.exc_info))
        return True


# wywolujemy raz na starcie programu
def ustaw_logi(poziom=logging.INFO):
    FOLDER_LOGOW.mkdir(exist_ok=True)
    glowny = logging.getLogger()
    glowny.setLevel(poziom)

    plik = RotatingFileHandler(PLIK_LOGOW, maxBytes=ROZMIAR_PLIKU, backupCount=ILE_PLIKOW, encoding="utf-8")
    plik.setFormatter(logging.Formatter(FORMAT))
    glowny.addHandler(plik)

    konsola = logging.StreamHandler(sys.stdout)
    konsola.setFormatter(logging.Formatter(FORMAT))
    glowny.addHandler(konsola)
    for handler in (plik, konsola):
        handler.addFilter(FiltrHasel())

    # biblioteki pisza duzo szczegolow, zostawiamy tylko ostrzezenia
    for nazwa in ["faster_whisper", "httpx", "huggingface_hub", "urllib3", "PIL", "matplotlib"]:
        logging.getLogger(nazwa).setLevel(logging.WARNING)

    # bledy, ktorych nikt nie zlapal, tez trafiaja do pliku
    def nieobsluzony_blad(typ, blad, slad):
        logging.getLogger("chillicenzo").critical("Nieobsłużony błąd", exc_info=(typ, blad, slad))
        sys.__excepthook__(typ, blad, slad)

    sys.excepthook = nieobsluzony_blad
    logging.getLogger("chillicenzo").info("Start programu, logi w %s", PLIK_LOGOW)
