# glos: wyciszanie danych osobowych w mowie (WF-12) i zmiana wysokosci glosu wszystkich osob (WF-11)
# dane osobowe znajduje nasz model z audio_censor_engine.py (Whisper + spaCy + wzorce)
# i nasze dodatkowe reguly z reguly.py (liczby zapisane po swojemu, e-maile, "nazywam sie")
# samo wyciszenie i zmiane glosu robi ffmpeg przy zapisie wyniku

import glob
import logging
import os
import time

import numpy as np

from chillicenzo.potoki.audio.reguly import dodatkowe_dane_osobowe
from chillicenzo.potoki.ffmpeg import czytaj_dzwiek

log = logging.getLogger(__name__)

# Whisper potrzebuje dzwieku 16 kHz mono
CZESTOTLIWOSC = 16000
# polski model spaCy do rozpoznawania imion i nazwisk
MODEL_SPACY = "pl_core_news_lg"
# dokladniejsze dekodowanie (5 zamiast 1), przy calym pliku prawie nie wydluza pracy
DOKLADNOSC_WHISPERA = 5
# ile watkow procesora dostaje Whisper (domyslnie bral 8 z 12 i spowalnial obraz liczony w tym samym czasie;
# na 4 watkach i tak konczy dlugo przed obrazem)
WATKI_WHISPERA = 4
# margines wyciszenia z kazdej strony (sekundy), bo czasy slow z Whispera sa przyblizone
MARGINES = 0.25
# na karcie graficznej NVIDIA (CUDA) Whisper rozpoznaje 39 s mowy w ok. 6 s zamiast 45 s na procesorze
# i nie zabiera procesora obrazowi; int8_float16 = najszybszy typ na karcie, wynik taki sam
TYP_NA_KARCIE = "int8_float16"


# brak bibliotek albo modelu do rozpoznawania mowy
class BrakModeluMowy(Exception):
    pass


# biblioteki CUDA (cuBLAS, cuDNN) z pakietow pip nvidia-cublas-cu12 i nvidia-cudnn-cu12 (README)
# leza w site-packages/nvidia/*/bin i Windows sam ich tam nie szuka, wiec dodajemy te foldery
# zwraca True, jak biblioteki sa
def dodaj_biblioteki_cuda():
    try:
        import nvidia
    except ImportError:
        return False
    foldery = []
    for folder_nvidia in nvidia.__path__:
        foldery += glob.glob(os.path.join(folder_nvidia, "*", "bin"))
    for folder in foldery:
        if os.name == "nt":
            os.add_dll_directory(folder)
        os.environ["PATH"] = folder + os.pathsep + os.environ.get("PATH", "")
    return bool(foldery)


# czy Whisper moze liczyc na karcie graficznej NVIDIA
def czy_whisper_na_karcie():
    if not dodaj_biblioteki_cuda():
        return False
    try:
        import ctranslate2
        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


# Whisper na karcie: wczytanie i proba na sekundzie ciszy, bo brak biblioteki wychodzi dopiero przy liczeniu
# zwraca silnik albo None, jak sie nie da (wtedy liczymy na procesorze)
def silnik_na_karcie(AudioCensorEngine):
    if not czy_whisper_na_karcie():
        return None
    try:
        silnik = AudioCensorEngine(beam_size=DOKLADNOSC_WHISPERA, device="cuda", compute_type=TYP_NA_KARCIE)
        silnik._transcribe_pcm(np.zeros(CZESTOTLIWOSC, np.float32), 0.0)
        return silnik
    except Exception:
        log.warning("Whisper nie dziala na karcie graficznej, liczymy na procesorze", exc_info=True)
        return None


# wczytanie modelu (Whisper pobiera sie sam przy pierwszym uzyciu)
def zrob_silnik_audio():
    try:
        import faster_whisper  # noqa: F401 tylko sprawdzamy, czy jest
        import spacy
        from chillicenzo.potoki.audio.audio_censor_engine import AudioCensorEngine
    except ImportError:
        raise BrakModeluMowy("Brak biblioteki faster-whisper albo spaCy. Zainstaluj je według README (sekcja Instalacja).")
    # bez modelu spaCy detektor po cichu pomija imiona i nazwiska, wiec lepiej od razu zglosic blad
    if not spacy.util.is_package(MODEL_SPACY):
        raise BrakModeluMowy(f"Brak polskiego modelu spaCy. Uruchom: python -m spacy download {MODEL_SPACY}")
    # model sam wczytuje Whispera i spaCy dopiero przy pierwszym filmie, wtedy wyglada to jak zawieszenie
    # wiec wczytujemy je od razu (pierwszy raz Whisper jeszcze sie pobiera, ok. 480 MB)
    start = time.time()
    silnik = silnik_na_karcie(AudioCensorEngine)
    if silnik is None:
        silnik = AudioCensorEngine(beam_size=DOKLADNOSC_WHISPERA, cpu_threads=WATKI_WHISPERA)
        try:
            silnik.whisper
        except RuntimeError as blad:
            raise BrakModeluMowy(str(blad))
        log.info("Whisper wczytany w %.1f s (procesor)", time.time() - start)
    else:
        log.info("Whisper wczytany w %.1f s (karta graficzna)", time.time() - start)
    start = time.time()
    silnik._pii.nlp
    log.info("spaCy wczytany w %.1f s", time.time() - start)
    return silnik


# laczy nachodzace na siebie przedzialy w jeden (zeby na liscie nie bylo powtorzen)
def polacz_przedzialy(przedzialy):
    wynik = []
    for p in sorted(przedzialy, key=lambda p: p["start_sec"]):
        if wynik and p["start_sec"] <= wynik[-1]["end_sec"]:
            ostatni = wynik[-1]
            ostatni["end_sec"] = max(ostatni["end_sec"], p["end_sec"])
            if p["entity_type"] not in ostatni["entity_type"]:
                ostatni["entity_type"] += "+" + p["entity_type"]
        else:
            wynik.append(dict(p))
    return wynik


# ile slow wypada w przedziale (srodek slowa w srodku przedzialu), do statystyk
def ile_slow_w_przedziale(slowa, przedzial):
    ile = 0
    for slowo in slowa:
        srodek = (slowo.start + slowo.end) / 2
        if przedzial["start_sec"] <= srodek <= przedzial["end_sec"]:
            ile += 1
    return ile


# przedzialy z danymi osobowymi w dzwieku filmu (albo w osobnym pliku MP3)
# zwraca liste slownikow {entity_type, text, start_sec, end_sec, censor, slowa} (pusta jak nie ma dzwieku)
# slowa = ile slow zostalo wyciszonych w tym przedziale
def znajdz_dane_osobowe(silnik, sciezka_filmu):
    return znajdz_w_probkach(silnik, czytaj_dzwiek(sciezka_filmu, CZESTOTLIWOSC))


# to samo, ale na gotowych probkach (float32, 16 kHz mono), np. zebranych ze strumienia RTSP przez brokera
def znajdz_w_probkach(silnik, probki):
    if probki is None or len(probki) == 0:
        return []
    log.info("Rozpoznawanie mowy: %.0f s dzwieku...", len(probki) / CZESTOTLIWOSC)
    start = time.time()
    try:
        # osobno transkrypcja i wykrywanie, bo nasze reguly tez potrzebuja slow z czasami
        slowa = silnik._transcribe_pcm(probki, 0.0)
    except RuntimeError as blad:
        # np. nie udalo sie pobrac modelu Whisper
        raise BrakModeluMowy(str(blad))

    log.info("Mowa rozpoznana w %.1f s, slow: %d", time.time() - start, len(slowa))
    start = time.time()
    przedzialy = [s.to_dict() for s in silnik._pii.detect(slowa)]
    przedzialy += dodatkowe_dane_osobowe(slowa)
    przedzialy = [p for p in przedzialy if p.get("censor", True)]

    for p in przedzialy:
        p["start_sec"] = max(0.0, p["start_sec"] - MARGINES)
        p["end_sec"] = p["end_sec"] + MARGINES
    przedzialy = polacz_przedzialy(przedzialy)
    for p in przedzialy:
        p["slowa"] = ile_slow_w_przedziale(slowa, p)
    # tylko rodzaje, bez samych slow (to sa dane osobowe)
    log.info("Dane osobowe w mowie: %d przedzialow (%s), szukanie %.1f s", len(przedzialy),
             ", ".join(p["entity_type"] for p in przedzialy), time.time() - start)
    return przedzialy


# filtr ffmpeg dla dzwieku: najpierw zmiana wysokosci glosu, potem wyciszenie przedzialow
# kolejnosc jest wazna: rubberband lekko rozmywa dzwiek w czasie, wiec wyciszamy dopiero po nim,
# inaczej na brzegach wyciszenia slychac resztki slow
# zwraca tekst do opcji -af albo None, jak nie ma nic do zrobienia
def filtr_dzwieku(przedzialy, poltony):
    filtry = []

    # zmiana wysokosci bez zmiany tempa, 12 poltonow = dwa razy wyzej
    if poltony != 0:
        filtry.append(f"rubberband=pitch={2 ** (poltony / 12):.5f}")

    # wyciszenie: volume=0 tylko w czasie przedzialow
    warunki = []
    for przedzial in przedzialy:
        if przedzial.get("censor", True):
            warunki.append(f"between(t,{przedzial['start_sec']:.3f},{przedzial['end_sec']:.3f})")
    if warunki:
        # apostrofy, bo przecinki w srodku wyrazenia oddzielalyby filtry
        filtry.append("volume=enable='" + "+".join(warunki) + "':volume=0")

    if not filtry:
        return None
    return ",".join(filtry)
