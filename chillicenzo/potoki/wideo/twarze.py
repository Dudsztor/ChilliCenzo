# twarze: nasz model z face_censor_engine.py (wykrywanie, sledzenie, rozpoznawanie reportera, rozmycie)
# tutaj tylko jego tworzenie i wektor cech reportera

import os
import threading
from pathlib import Path

import cv2
import numpy as np

# ktora karta graficzna (DirectML), u nas 0 to RTX 3060 (albo zmienna CHILLICENZO_GPU_ID)
KARTA_GRAFICZNA = int(os.environ.get("CHILLICENZO_GPU_ID") or "0")


def pobierz_id_karty(gpu_id=None):
    """Zwraca identyfikator GPU DirectML z argumentu, env CHILLICENZO_GPU_ID lub KARTA_GRAFICZNA."""
    if gpu_id is not None:
        return int(gpu_id)
    env = os.environ.get("CHILLICENZO_GPU_ID")
    if env:
        return int(env)
    return int(KARTA_GRAFICZNA)
# DirectML wywraca caly program (access violation), jak dwa modele licza na karcie w tym samym momencie
# z roznych watkow (twarze w glownym, tekst w osobnym), wiec na karte wchodzi naraz tylko jeden model
BLOKADA_KARTY = threading.Lock()
# dlugosc wektora cech twarzy w modelu buffalo_l
DLUGOSC_WEKTORA = 512


# brak bibliotek albo modelu do wykrywania twarzy
class BrakDetektora(Exception):
    pass


# dluzszy bok obrazu do wykrywania twarzy, tak jak w modelu (det_size 800x800)
BOK_WYKRYWANIA = 800
# na ile kratek dzielimy krotszy bok ramki twarzy przy pikselizacji
# model mial kratke stala 12 px, wiec twarz blisko kamery (np. 1000 px w 4K) miala ok. 80 kratek i byla
# calkiem rozpoznawalna; teraz kratka rosnie razem z twarza, a sama twarz (ramka ma zapas 25%) ma ok. 5 kratek
KRATKI_TWARZY = 8


# pikselizacja twarzy: wycinek zmniejszamy do kilku kratek i powiekszamy z powrotem
# INTER_AREA = kratka ma srednia kolorow z calego swojego pola (bez ostrych pojedynczych pikseli)
def rozmaz_twarz(klatka, x1, y1, x2, y2):
    wycinek = klatka[y1:y2, x1:x2]
    if wycinek.size == 0:
        return
    wys, szer = wycinek.shape[:2]
    # bok kratki w pikselach, kratki sa kwadratowe
    kratka = max(1, min(wys, szer) // KRATKI_TWARZY)
    male = cv2.resize(wycinek, (max(1, szer // kratka), max(1, wys // kratka)), interpolation=cv2.INTER_AREA)
    klatka[y1:y2, x1:x2] = cv2.resize(male, (szer, wys), interpolation=cv2.INTER_NEAREST)


# rozmiar obrazu do wykrywania twarzy dopasowany do proporcji filmu
# model domyslnie wpisuje klatke w kwadrat 800x800, wiec przy filmie 16:9 prawie polowa to czarne pole,
# ktore i tak trzeba przeliczyc; 800x448 daje ta sama skale twarzy, a wykrywanie trwa ok. 8 zamiast 14 ms
def ustaw_rozmiar_wykrywania(silnik, szerokosc, wysokosc):
    ustaw_rozmiar(silnik, rozmiar_wykrywania(szerokosc, wysokosc))


# (szer, wys) obrazu do wykrywania twarzy dla filmu o podanym rozmiarze
def rozmiar_wykrywania(szerokosc, wysokosc):
    skala = BOK_WYKRYWANIA / max(szerokosc, wysokosc)
    # model wymaga wymiarow podzielnych przez 32
    szer = max(32, round(szerokosc * skala / 32) * 32)
    wys = max(32, round(wysokosc * skala / 32) * 32)
    return szer, wys


# ustawienie rozmiaru wykrywania w modelu
def ustaw_rozmiar(silnik, rozmiar):
    # atrapa w testach nie ma modelu wykrywania
    if not hasattr(silnik, "det_model"):
        return
    silnik.det_model.input_size = rozmiar
    silnik.det_model.input_sizes = [rozmiar]


# rozmiar wykrywania dla zdjecia reportera: jeden z dwoch, ktorych uzywamy przy filmach
# (poziomy 800x448 albo pionowy 448x800), ten, w ktorym twarz ze zdjecia wychodzi wieksza
# innych rozmiarow nie dajemy, bo model na DirectML zwalnia na stale, jak dostaje rozne rozmiary wejscia
def rozmiar_dla_zdjecia(szerokosc, wysokosc):
    poziomy = rozmiar_wykrywania(16, 9)
    pionowy = (poziomy[1], poziomy[0])
    skala_poziomy = min(poziomy[0] / szerokosc, poziomy[1] / wysokosc)
    skala_pionowy = min(pionowy[0] / szerokosc, pionowy[1] / wysokosc)
    if skala_poziomy >= skala_pionowy:
        return poziomy
    return pionowy


# rozpoznawanie twarzy (czy to reporter) na karcie, z blokada
# model liczyl to na procesorze, ok. 50 ms na twarz (przy 4K zatrzymywalo to glowny watek),
# na karcie ok. 11 ms, a wektor wychodzi ten sam
# twarze liczymy po jednej, bo DirectML zwalnia na stale, jak dostaje rozne rozmiary wejscia
# (rozna liczba twarzy naraz = rozny rozmiar)
def rozpoznawanie_na_karcie(model, gpu_id=None):
    import onnxruntime as ort

    device_id = pobierz_id_karty(gpu_id)
    model.session = ort.InferenceSession(
        model.model_file, providers=[("DmlExecutionProvider", {"device_id": device_id}), "CPUExecutionProvider"]
    )
    licz = model.get_feat

    def opakowane(twarze):
        if not isinstance(twarze, list):
            twarze = [twarze]
        wektory = []
        for twarz in twarze:
            with BLOKADA_KARTY:
                wektory.append(licz([twarz]))
        return np.vstack(wektory)
    return opakowane


# wykrywanie twarzy z blokada karty
# duza klatke (np. 4K) zmniejszamy do rozmiaru wykrywania jeszcze przed blokada: model i tak by ja zmniejszyl,
# ale robilby to juz z blokada, wiec karta czekalaby, az procesor przeskaluje 25 MB obrazu
# ramki i punkty twarzy przeliczamy potem z powrotem na pelna klatke
def wykrywanie_z_blokada(model):
    wykryj = model.detect

    def opakowane(klatka, *args, **kwargs):
        wys, szer = klatka.shape[:2]
        skala = 1.0
        if model.input_size is not None:
            szer_wykrywania, wys_wykrywania = model.input_size
            skala = min(1.0, szer_wykrywania / szer, wys_wykrywania / wys)
        if skala < 1.0:
            klatka = cv2.resize(klatka, (max(1, int(szer * skala)), max(1, int(wys * skala))))
        with BLOKADA_KARTY:
            ramki, punkty = wykryj(klatka, *args, **kwargs)
        if skala < 1.0:
            ramki = ramki.copy()
            ramki[:, :4] /= skala
            if punkty is not None:
                punkty = punkty / skala
        return ramki, punkty
    return opakowane


# wczytanie modelu (pierwszy raz pobiera buffalo_l, ok. 280 MB)
def zrob_silnik(gpu_id=None):
    try:
        from chillicenzo.potoki.wideo.face_censor_engine import FaceCensorEngine
    except ImportError:
        raise BrakDetektora(
            "Brak biblioteki InsightFace. Zainstaluj ją według README (sekcja Instalacja)."
        )
    device_id = pobierz_id_karty(gpu_id)
    try:
        silnik = FaceCensorEngine(gpu_device_id=device_id)
    except Exception as blad:
        # np. brak internetu przy pierwszym pobieraniu modelu
        raise BrakDetektora(f"Nie udało się wczytać modelu twarzy: {blad}")
    # wykrywanie i rozpoznawanie twarzy licza na karcie, wiec dostaja blokade
    silnik.det_model.detect = wykrywanie_z_blokada(silnik.det_model)
    silnik.rec_model.get_feat = rozpoznawanie_na_karcie(silnik.rec_model, gpu_id=device_id)
    # nasza pikselizacja zamiast tej z modelu (patrz KRATKI_TWARZY)
    silnik.apply_pixel_blur = rozmaz_twarz
    return silnik


# wektor cech reportera ze zdjec jego twarzy
# bez reportera zwraca same zera, wtedy nikt do niego nie pasuje i rozmazujemy wszystkich
def wektor_reportera(silnik, sciezki):
    if not sciezki:
        return np.zeros(DLUGOSC_WEKTORA, dtype=np.float32)

    import cv2

    zdjecia = []
    for sciezka in sciezki:
        # imdecode zamiast imread, bo imread nie radzi sobie z polskimi znakami w sciezce
        zdjecie = cv2.imdecode(np.fromfile(str(sciezka), np.uint8), cv2.IMREAD_COLOR)
        if zdjecie is None:
            raise BrakDetektora(f"Nie udało się otworzyć zdjęcia {Path(sciezka).name}.")
        zdjecia.append(zdjecie)

    # wektor liczy model, kazde zdjecie osobno, bo kazde dostaje swoj rozmiar wykrywania
    # (wczesniej bylo wykrywanie w rozmiarze zostawionym przez ostatni film albo rozgrzewanie, np. pionowym
    # 448x800, wiec twarz na poziomym zdjeciu wychodzila mniejsza)
    stary_rozmiar = getattr(getattr(silnik, "det_model", None), "input_size", None)
    wektory = []
    try:
        for zdjecie in zdjecia:
            wys, szer = zdjecie.shape[:2]
            ustaw_rozmiar(silnik, rozmiar_dla_zdjecia(szer, wys))
            try:
                wektory.append(silnik.compute_embedding([zdjecie]))
            except ValueError:
                pass  # na tym zdjeciu nie ma twarzy, bierzemy pozostale
    finally:
        if stary_rozmiar is not None:
            ustaw_rozmiar(silnik, stary_rozmiar)
    if not wektory:
        raise BrakDetektora("Nie wykryto żadnej twarzy na przekazanych zdjęciach referencyjnych.")

    # srednia ze wszystkich zdjec (jak w modelu: srednia wektorow o dlugosci 1, potem znowu dlugosc 1)
    srednia = np.mean(wektory, axis=0)
    return (srednia / max(np.linalg.norm(srednia), 1e-6)).astype(np.float32)
