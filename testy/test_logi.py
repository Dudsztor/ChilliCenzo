# hasla z adresow strumieni nie moga trafic do logow

import logging

from chillicenzo.logi import FiltrHasel, ukryj_haslo


def test_ukryj_haslo():
    assert ukryj_haslo("rtsp://jan:tajne123@10.0.0.5:554/kamera") == "rtsp://jan:***@10.0.0.5:554/kamera"
    assert ukryj_haslo("RTSPS://a:b@host/x i http://u:p@h") == "RTSPS://a:***@host/x i http://u:***@h"
    # bez hasla i zwykly tekst bez zmian
    assert ukryj_haslo("rtsp://10.0.0.5/kamera") == "rtsp://10.0.0.5/kamera"
    assert ukryj_haslo("rtsp://jan@10.0.0.5/kamera") == "rtsp://jan@10.0.0.5/kamera"
    assert ukryj_haslo("czas 12:30 @ studio") == "czas 12:30 @ studio"


def test_filtr_hasel_w_logu(tmp_path):
    plik = tmp_path / "log.txt"
    handler = logging.FileHandler(plik, encoding="utf-8")
    handler.addFilter(FiltrHasel())
    log = logging.getLogger("test_filtr_hasel")
    log.addHandler(handler)
    log.propagate = False
    try:
        log.warning("zrodlo %s", "rtsp://jan:tajne123@kamera/1")
        try:
            raise RuntimeError("nie da sie polaczyc z rtsp://jan:tajne123@kamera/1")
        except RuntimeError:
            log.exception("blad")
    finally:
        log.removeHandler(handler)
        handler.close()
    tekst = plik.read_text(encoding="utf-8")
    assert "tajne123" not in tekst
    # wiadomosc, tresc wyjatku i linia z raise w sladzie stosu
    assert tekst.count("rtsp://jan:***@kamera/1") == 3


# tokeny i klucze w parametrach adresu (np. ?token=...) tez nie trafiaja do logow
def test_ukryj_token():
    assert ukryj_haslo("RTSP rtsp://serwer.pl/live/x?token=11f587abc, dalej") == "RTSP rtsp://serwer.pl/live/x?token=***, dalej"
    assert ukryj_haslo("srt://h:9000?streamid=abc&passphrase=tajne") == "srt://h:9000?streamid=***&passphrase=***"
    assert ukryj_haslo('blad "rtsp://a:b@h/x?klucz=k1&y=2"') == 'blad "rtsp://a:***@h/x?klucz=***&y=***"'
    # znak zapytania poza adresem bez zmian
    assert ukryj_haslo("czy a=1? tak&b=2") == "czy a=1? tak&b=2"
