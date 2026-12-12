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
# mowa moze byc po polsku albo po angielsku: Whisper sam wybiera jezyk kazdego kawalka (audio_censor_engine.py)
# modele spaCy do rozpoznawania imion, nazwisk i miejsc, po jednym na jezyk
MODEL_SPACY = "pl_core_news_lg"
MODEL_SPACY_EN = "en_core_web_md"
# dokladniejsze dekodowanie na GPU (beam=5); na CPU w trybie strumieniowym beam=1 jest 2-3x szybsze
DOKLADNOSC_WHISPERA = 5
DOKLADNOSC_WHISPERA_CPU = int(os.environ.get("CHILLICENZO_BEAM_CPU") or "1")
MODEL_WHISPERA = os.environ.get("CHILLICENZO_MODEL_WHISPER") or "small"
# auto = CUDA -> Vulkan (whisper.cpp) -> CPU; mozna wymusic: cuda | vulkan | cpu
BACKEND_AUDIO = os.environ.get("CHILLICENZO_BACKEND_AUDIO", "auto").strip().lower()
# ile watkow procesora dostaje Whisper (domyslnie polowa watkow CPU w przedziale 4..8; nadpisanie: CHILLICENZO_WATKI_AUDIO)
WATKI_WHISPERA = int(os.environ.get("CHILLICENZO_WATKI_AUDIO") or str(max(4, min(8, (os.cpu_count() or 8) // 2))))


def pobierz_watki_audio(watki=None):
    """Zwraca liczbe watkow CPU dla Whispera z argumentu, env CHILLICENZO_WATKI_AUDIO lub WATKI_WHISPERA."""
    if watki is not None:
        return max(1, int(watki))
    env = os.environ.get("CHILLICENZO_WATKI_AUDIO")
    if env:
        return max(1, int(env))
    return max(1, int(WATKI_WHISPERA))
# margines wyciszenia z kazdej strony (sekundy), bo czasy slow z Whispera sa przyblizone
MARGINES = 0.35
# domyslna zakladka miedzy chunkami w trybie strumieniowym (sekundy)
# 2 s zamiast 0,75: Whisper potrafi pominac mowe na samym koncu kawalka (dyktowany numer na granicy
# kawalkow zniknal w calosci), a z dluzsza zakladka nastepny kawalek slyszy ja jeszcze raz w calosci;
# Whisper liczy kawalek 5 s w ok. 0,3 s, wiec dluzsze okno (7 s) kosztuje niewiele
DOMYSLNA_ZAKLADKA = 2.0
# domyslny tryb maskowania danych osobowych w dzwieku ("beep" = ton 1 kHz, "silence" = cisza)
DOMYSLNY_TRYB_CENZURY = "beep"
CZESTOTLIWOSC_BEEPA = 1000
AMPLITUDA_BEEPA = 0.4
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
        model_name = os.environ.get("CHILLICENZO_MODEL_WHISPER") or MODEL_WHISPERA
        silnik = AudioCensorEngine(
            model_size=model_name, beam_size=DOKLADNOSC_WHISPERA, device="cuda", compute_type=TYP_NA_KARCIE
        )
        silnik._transcribe_pcm(np.zeros(CZESTOTLIWOSC, np.float32), 0.0)
        return silnik
    except Exception:
        log.warning("Whisper nie dziala na karcie graficznej, liczymy na procesorze", exc_info=True)
        return None


def silnik_vulkan(AudioCensorEngine, model_name=None, gpu_id=None):
    """Whisper przez whisper.cpp + Vulkan (AMD / Intel / NVIDIA bez CUDA), zwraca silnik albo None."""
    from chillicenzo.potoki.audio.whisper_vulkan import (
        WhisperVulkanClient,
        znajdz_model_ggml,
        znajdz_serwer_vulkan,
    )

    serwer = znajdz_serwer_vulkan()
    if serwer is None:
        return None
    nazwa = model_name or os.environ.get("CHILLICENZO_MODEL_WHISPER") or MODEL_WHISPERA
    model = znajdz_model_ggml(nazwa)
    if model is None:
        log.info("Znaleziono whisper-server.exe, ale brak pliku ggml-%s.bin — pomijam Vulkan", nazwa)
        return None

    klient = None
    try:
        beam = max(1, int(os.environ.get("CHILLICENZO_BEAM_CPU") or DOKLADNOSC_WHISPERA_CPU))
        klient = WhisperVulkanClient(serwer, model, beam_size=beam, temperature=0.0, gpu_id=gpu_id)
        # krotka proba rozgrzewa shadery Vulkan i od razu wyklucza zepsute sterowniki
        start = time.time()
        klient.transcribe_pcm(np.zeros(CZESTOTLIWOSC // 2, np.float32), 0.0)
        log.info("whisper-server: rozgrzewka %.1f s", time.time() - start)
        return AudioCensorEngine(model_size=nazwa, beam_size=beam, temperature=0.0, transcriber=klient)
    except Exception:
        log.warning("Whisper Vulkan niedostepny, probuje procesora", exc_info=True)
        if klient is not None:
            klient.zamknij()
        return None


# wczytanie modelu (Whisper pobiera sie sam przy pierwszym uzyciu)
def zrob_silnik_audio(watki=None):
    try:
        import spacy
        from chillicenzo.potoki.audio.audio_censor_engine import AudioCensorEngine
    except ImportError:
        raise BrakModeluMowy("Brak biblioteki spaCy albo modułu AudioCensorEngine. Zainstaluj je według README (sekcja Instalacja).")
    # bez modelu spaCy detektor po cichu pomija imiona i nazwiska, wiec lepiej od razu zglosic blad
    if not spacy.util.is_package(MODEL_SPACY):
        raise BrakModeluMowy(f"Brak polskiego modelu spaCy. Uruchom: python -m spacy download {MODEL_SPACY}")
    if not spacy.util.is_package(MODEL_SPACY_EN):
        raise BrakModeluMowy(f"Brak angielskiego modelu spaCy. Uruchom: python -m spacy download {MODEL_SPACY_EN}")

    backend = os.environ.get("CHILLICENZO_BACKEND_AUDIO", BACKEND_AUDIO).strip().lower()
    model_name = os.environ.get("CHILLICENZO_MODEL_WHISPER") or MODEL_WHISPERA
    liczba_watkow = pobierz_watki_audio(watki)
    start = time.time()

    silnik = None
    uzyty_backend = None
    if backend in ("auto", "cuda"):
        try:
            import faster_whisper  # noqa: F401
        except ImportError:
            faster_whisper = None
        if faster_whisper is not None:
            silnik = silnik_na_karcie(AudioCensorEngine)
            if silnik is not None:
                uzyty_backend = "cuda"

    if silnik is None and backend in ("auto", "vulkan"):
        silnik = silnik_vulkan(AudioCensorEngine, model_name=model_name)
        if silnik is not None:
            uzyty_backend = "vulkan"

    if silnik is None:
        try:
            import faster_whisper  # noqa: F401
        except ImportError:
            raise BrakModeluMowy("Brak biblioteki faster-whisper albo whisper-server Vulkan. Zainstaluj je według README (sekcja Instalacja).")
        beam_cpu = max(1, int(os.environ.get("CHILLICENZO_BEAM_CPU") or DOKLADNOSC_WHISPERA_CPU))
        silnik = AudioCensorEngine(
            model_size=model_name, beam_size=beam_cpu, temperature=0.0, cpu_threads=liczba_watkow
        )
        try:
            silnik.whisper
        except RuntimeError as blad:
            raise BrakModeluMowy(str(blad))
        log.info(
            "Whisper wczytany w %.1f s (procesor, %d watki, beam=%d, temp=0.0, model=%s)",
            time.time() - start, liczba_watkow, beam_cpu, model_name,
        )
    elif uzyty_backend == "vulkan":
        log.info(
            "Whisper wczytany w %.1f s (karta graficzna Vulkan, dev=%d, model=%s)",
            time.time() - start, silnik._transcriber.device_id, model_name,
        )
    else:
        log.info("Whisper wczytany w %.1f s (karta graficzna CUDA)", time.time() - start)
    start = time.time()
    silnik._pii.nlp
    log.info("spaCy wczytany w %.1f s", time.time() - start)
    return silnik


# dane osobowe zwykle padaja seriami (miasto, kod pocztowy, ulica), a Whisper srodek takiej serii potrafi
# zapisac jako belkot bez zadnej podpowiedzi (kod pocztowy miedzy miastem a ulica zostawal slyszalny),
# wiec przerwe miedzy dwoma wyciszeniami krotsza niz tyle sekund tez wyciszamy
MAKS_PRZERWA_DANYCH = 2.5


# laczy nachodzace na siebie przedzialy w jeden (zeby na liscie nie bylo powtorzen)
# przerwa = laczymy tez przedzialy oddalone od siebie najwyzej o tyle sekund (razem z ta przerwa)
def polacz_przedzialy(przedzialy, przerwa=0.0):
    wynik = []
    for p in sorted(przedzialy, key=lambda p: p["start_sec"]):
        if wynik and p["start_sec"] <= wynik[-1]["end_sec"] + przerwa:
            ostatni = wynik[-1]
            # nachodzace = to samo miejsce znalezione dwa razy (zakladka kawalkow), wiec slow nie dodajemy;
            # polaczone przez przerwe to rozne dane, wiec slowa sie sumuja
            nachodza = p["start_sec"] <= ostatni["end_sec"]
            ostatni["end_sec"] = max(ostatni["end_sec"], p["end_sec"])
            if p["entity_type"] not in ostatni["entity_type"]:
                ostatni["entity_type"] += "+" + p["entity_type"]
            if "slowa" in ostatni or "slowa" in p:
                if nachodza:
                    ostatni["slowa"] = max(ostatni.get("slowa", 0), p.get("slowa", 0))
                else:
                    ostatni["slowa"] = ostatni.get("slowa", 0) + p.get("slowa", 0)
        else:
            wynik.append(dict(p))
    return wynik


# przedzialy do wyciszenia: polaczone razem z krotkimi przerwami miedzy nimi (MAKS_PRZERWA_DANYCH)
def polacz_serie(przedzialy):
    return polacz_przedzialy([p for p in przedzialy if p.get("censor", True)], MAKS_PRZERWA_DANYCH)


# ile slow wypada w przedziale (srodek slowa w srodku przedzialu), do statystyk
def ile_slow_w_przedziale(slowa, przedzial):
    ile = 0
    for slowo in slowa:
        srodek = (slowo.start + slowo.end) / 2
        if przedzial["start_sec"] <= srodek <= przedzial["end_sec"]:
            ile += 1
    return ile


# wspolna detekcja PII (spaCy + wzorce + reguly.py) na liscie slow z czasami
# kawalek = slowa z jednego kawalka strumienia (liczba na brzegu kawalka dostaje zapas, patrz reguly.py)
def _wykryj_pii_w_slowach(silnik, slowa, kawalek=False):
    start = time.time()
    # jezyk tych slow ustawil silnik przy transkrypcji (ten sam dostaje jego detektor spaCy)
    jezyk = getattr(silnik, "jezyk", "pl")
    przedzialy = [s.to_dict() for s in silnik._pii.detect(slowa)]
    przedzialy += dodatkowe_dane_osobowe(slowa, jezyk, kawalek)
    przedzialy = [p for p in przedzialy if p.get("censor", True)]

    for p in przedzialy:
        p["start_sec"] = max(0.0, p["start_sec"] - MARGINES)
        p["end_sec"] = p["end_sec"] + MARGINES
    przedzialy = polacz_przedzialy(przedzialy)
    for p in przedzialy:
        p["slowa"] = ile_slow_w_przedziale(slowa, p)
    # tylko rodzaje, bez samych slow (to sa dane osobowe)
    log.info("Dane osobowe w mowie (%s): %d przedzialow (%s), szukanie %.1f s", jezyk, len(przedzialy),
             ", ".join(p["entity_type"] for p in przedzialy), time.time() - start)
    return przedzialy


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
    return _wykryj_pii_w_slowach(silnik, slowa)


# strumieniowe wykrywanie PII na kolejnym chunku PCM (float32, 16 kHz mono) z zachowaniem zakladki per stream_id
def wykryj_w_kawalku(silnik, probki, start_sec, stream_id="default", overlap_sec=DOMYSLNA_ZAKLADKA):
    if probki is None or len(probki) == 0:
        return []
    probki = np.asarray(probki, dtype=np.float32)
    state = silnik._get_state(stream_id)

    if state.overlap_pcm.size > 0:
        combined_pcm = np.concatenate([state.overlap_pcm, probki])
        combined_offset = state.overlap_start_sec
    else:
        combined_pcm = probki
        combined_offset = float(start_sec)

    overlap_samples = max(0, int(round(overlap_sec * CZESTOTLIWOSC)))
    chunk_end_sec = float(start_sec) + len(probki) / CZESTOTLIWOSC
    if overlap_samples > 0:
        if len(combined_pcm) > overlap_samples:
            state.overlap_pcm = combined_pcm[-overlap_samples:].copy()
        else:
            state.overlap_pcm = combined_pcm.copy()
        state.overlap_start_sec = chunk_end_sec - len(state.overlap_pcm) / CZESTOTLIWOSC
    else:
        state.overlap_pcm = np.empty(0, dtype=np.float32)
        state.overlap_start_sec = chunk_end_sec

    start = time.time()
    try:
        slowa = silnik._transcribe_pcm(combined_pcm, combined_offset)
    except RuntimeError as blad:
        raise BrakModeluMowy(str(blad))

    # dane osobowe szukamy we wszystkich slowach okna, tez z zakladki: slowa przed liczba
    # ("numer", "telefon") sa podpowiedzia, a przedzialy znalezione dwa razy i tak sie polacza
    state.processed_up_to_sec = max(state.processed_up_to_sec, chunk_end_sec - overlap_sec)
    log.debug("Chunk %.2f-%.2f s: slow=%d, transkrypcja %.2f s",
              start_sec, chunk_end_sec, len(slowa), time.time() - start)
    if not slowa:
        return []
    return _wykryj_pii_w_slowach(silnik, slowa, kawalek=True)


# filtr ffmpeg dla dzwieku: najpierw zmiana wysokosci glosu, potem maskowanie przedzialow
# kolejnosc jest wazna: rubberband lekko rozmywa dzwiek w czasie, wiec cenzurujemy dopiero po nim,
# inaczej na brzegach slychac resztki slow albo ton beep zostaje znieksztalcony
# tryb="beep" naklada ton 1 kHz, tryb="silence" calkowicie wycisza
# zwraca tekst do opcji -af albo None, jak nie ma nic do zrobienia
def filtr_dzwieku(przedzialy, poltony, tryb=DOMYSLNY_TRYB_CENZURY):
    if tryb not in ("beep", "silence"):
        raise ValueError(f"Nieznany tryb cenzury dzwieku: {tryb}")
    filtry = []

    # zmiana wysokosci bez zmiany tempa, 12 poltonow = dwa razy wyzej
    if poltony != 0:
        filtry.append(f"rubberband=pitch={2 ** (poltony / 12):.5f}")

    # cenzura w przedzialach PII
    warunki = []
    for przedzial in przedzialy:
        if przedzial.get("censor", True):
            warunki.append(f"between(t,{przedzial['start_sec']:.3f},{przedzial['end_sec']:.3f})")
    if warunki:
        wyrazenie = "+".join(warunki)
        # apostrofy, bo przecinki w srodku wyrazenia oddzielalyby filtry
        if tryb == "silence":
            filtry.append(f"volume=enable='{wyrazenie}':volume=0")
        else:
            filtry.append(
                f"aeval='if({wyrazenie},{AMPLITUDA_BEEPA}*sin(2*PI*{CZESTOTLIWOSC_BEEPA}*t),val(ch))':c=same"
            )

    if not filtry:
        return None
    return ",".join(filtry)
