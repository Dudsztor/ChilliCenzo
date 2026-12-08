# wykrywanie twarzy modelem RetinaFace (ONNX), zamiast SCRFD z paczki buffalo_l
# model: RetinaFace z siecia MobileNetV2 z github.com/yakhyo/retinaface-pytorch (licencja MIT)
# klasa ma te same pola i metode detect co model wykrywania z InsightFace, wiec reszta programu
# (blokada karty, rozmiar wykrywania, tracker) dziala bez zmian

import hashlib
import logging
import os
import urllib.request
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

log = logging.getLogger(__name__)

ADRES_MODELU = "https://github.com/yakhyo/retinaface-pytorch/releases/download/v0.0.1/retinaface_mv2.onnx"
SKROT_MODELU = "3ca44c045651cabeed1193a1fae8946ad1f3a55da8fa74b341feab5a8319f757"
KATALOG_MODELU = Path("~/.insightface/models/retinaface").expanduser()

# kotwice RetinaFace: na kazdym z trzech poziomow (krok 8, 16, 32 px) dwa kwadraty o podanych bokach
KROKI = (8, 16, 32)
BOKI_KOTWIC = ((16, 32), (64, 128), (256, 512))
# wagi, przez ktore siec dzieli przesuniecia srodka i logarytm rozmiaru
WARIANCJE = (0.1, 0.2)
# srednia kolorow BGR odejmowana od obrazu (bez dzielenia, bez zamiany na RGB)
SREDNIA_BGR = (104.0, 117.0, 123.0)
# przed NMS zostawiamy najwyzej tyle najpewniejszych ramek
NAJWYZEJ_PRZED_NMS = 5000


# sciezka do pliku modelu: zmienna CHILLICENZO_RETINAFACE_MODEL (wlasny plik ONNX w tym samym formacie:
# wyjscia loc, conf, landmarks) albo domyslny model, pobierany przy pierwszym uzyciu (ok. 12,5 MB)
def sciezka_modelu():
    wlasny = os.environ.get("CHILLICENZO_RETINAFACE_MODEL")
    if wlasny:
        if not Path(wlasny).is_file():
            raise FileNotFoundError(f"Brak pliku modelu RetinaFace: {wlasny}")
        return str(wlasny)
    plik = KATALOG_MODELU / "retinaface_mv2.onnx"
    if not plik.is_file():
        pobierz_model(plik)
    return str(plik)


# pobranie do pliku tymczasowego i sprawdzenie skrotu, zeby przerwane pobieranie nie zostawilo zepsutego modelu
def pobierz_model(plik):
    plik.parent.mkdir(parents=True, exist_ok=True)
    log.info("Pobieram model RetinaFace: %s", ADRES_MODELU)
    tymczasowy = plik.with_suffix(".pobieranie")
    try:
        with urllib.request.urlopen(ADRES_MODELU, timeout=60) as odpowiedz:
            dane = odpowiedz.read()
        if hashlib.sha256(dane).hexdigest() != SKROT_MODELU:
            raise OSError("pobrany model RetinaFace ma inny skrót SHA-256 niż oczekiwany")
        tymczasowy.write_bytes(dane)
        tymczasowy.replace(plik)
    finally:
        tymczasowy.unlink(missing_ok=True)


# kotwice dla obrazu o podanym rozmiarze: wiersze [srodek x, srodek y, szerokosc, wysokosc] w ulamkach obrazu,
# w tej samej kolejnosci, w jakiej siec oddaje wyniki (poziom, wiersz, kolumna, bok)
def zrob_kotwice(szerokosc, wysokosc):
    poziomy = []
    for krok, boki in zip(KROKI, BOKI_KOTWIC):
        wiersze, kolumny = -(-wysokosc // krok), -(-szerokosc // krok)
        srodek_x = (np.arange(kolumny, dtype=np.float32) + 0.5) * krok / szerokosc
        srodek_y = (np.arange(wiersze, dtype=np.float32) + 0.5) * krok / wysokosc
        siatka_y, siatka_x = np.meshgrid(srodek_y, srodek_x, indexing="ij")
        kotwice = np.empty((wiersze, kolumny, len(boki), 4), np.float32)
        kotwice[..., 0] = siatka_x[..., None]
        kotwice[..., 1] = siatka_y[..., None]
        kotwice[..., 2] = np.array(boki, np.float32) / szerokosc
        kotwice[..., 3] = np.array(boki, np.float32) / wysokosc
        poziomy.append(kotwice.reshape(-1, 4))
    return np.concatenate(poziomy)


# NMS: z nakladajacych sie ramek zostaje najpewniejsza; ramki [x1, y1, x2, y2], zwraca numery zostawionych
def nms(ramki, pewnosci, prog):
    x1, y1, x2, y2 = ramki.T
    pola = (x2 - x1) * (y2 - y1)
    kolejnosc = pewnosci.argsort()[::-1]
    zostaja = []
    while kolejnosc.size > 0:
        nr = kolejnosc[0]
        zostaja.append(nr)
        reszta = kolejnosc[1:]
        szer = np.maximum(0.0, np.minimum(x2[nr], x2[reszta]) - np.maximum(x1[nr], x1[reszta]))
        wys = np.maximum(0.0, np.minimum(y2[nr], y2[reszta]) - np.maximum(y1[nr], y1[reszta]))
        wspolne = szer * wys
        iou = wspolne / (pola[nr] + pola[reszta] - wspolne + 1e-6)
        kolejnosc = reszta[iou <= prog]
    return np.array(zostaja, dtype=np.int64)


class RetinaFace:
    def __init__(self, model_file, providers=None, input_size=(800, 800), det_thresh=0.5, nms_thresh=0.4):
        self.model_file = model_file
        self.taskname = "detection"
        # (szer, wys) obrazu podawanego sieci; klatka jest wpisywana w ten rozmiar z zachowaniem proporcji
        self.input_size = input_size
        self.input_sizes = [input_size]
        self.det_thresh = det_thresh
        self.nms_thresh = nms_thresh
        opcje = ort.SessionOptions()
        opcje.enable_mem_pattern = False
        opcje.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self.session = ort.InferenceSession(
            model_file, sess_options=opcje, providers=providers or ["CPUExecutionProvider"])
        self._kotwice = {}

    def kotwice(self, szerokosc, wysokosc):
        if (szerokosc, wysokosc) not in self._kotwice:
            self._kotwice[(szerokosc, wysokosc)] = zrob_kotwice(szerokosc, wysokosc)
        return self._kotwice[(szerokosc, wysokosc)]

    # obraz BGR -> ramki (N, 5) [x1, y1, x2, y2, pewnosc] i punkty twarzy (N, 5, 2)
    # (oczy, nos, kaciki ust), w pikselach podanego obrazu, od najpewniejszej twarzy
    # max_num > 0 zostawia tyle twarzy: najwiekszych, a przy metric="default" tez najblizszych srodka
    def detect(self, img, input_size=None, max_num=0, metric="default"):
        wys, szer = img.shape[:2]
        szer_sieci, wys_sieci = input_size or self.input_size or (szer, wys)
        # klatka w lewym gornym rogu, reszta czarna: siec zawsze dostaje ten sam rozmiar wejscia
        # (DirectML zwalnia na stale, jak dostaje rozne rozmiary)
        skala = min(szer_sieci / szer, wys_sieci / wys)
        nowy_szer, nowy_wys = max(1, int(round(szer * skala))), max(1, int(round(wys * skala)))
        if (nowy_szer, nowy_wys) != (szer, wys):
            img = cv2.resize(img, (nowy_szer, nowy_wys))
        # pole poza klatka jest czarne (0 minus srednia), tak jak w InsightFace
        wejscie = np.empty((1, 3, wys_sieci, szer_sieci), np.float32)
        for kanal, srednia in enumerate(SREDNIA_BGR):
            wejscie[0, kanal] = -srednia
            wejscie[0, kanal, :nowy_wys, :nowy_szer] = img[:, :, kanal].astype(np.float32) - srednia
        przesuniecia, pewnosci, punkty = self.session.run(
            None, {self.session.get_inputs()[0].name: wejscie})
        pewnosci = pewnosci[0, :, 1]

        dobre = np.flatnonzero(pewnosci >= self.det_thresh)
        if dobre.size == 0:
            return np.empty((0, 5), np.float32), np.empty((0, 5, 2), np.float32)
        if dobre.size > NAJWYZEJ_PRZED_NMS:
            dobre = dobre[np.argsort(pewnosci[dobre])[::-1][:NAJWYZEJ_PRZED_NMS]]
        kotwice = self.kotwice(szer_sieci, wys_sieci)[dobre]
        przesuniecia, pewnosci, punkty = przesuniecia[0, dobre], pewnosci[dobre], punkty[0, dobre]

        # ramka: srodek przesuniety o ulamek kotwicy, rozmiar = kotwica * exp(...)
        srodki = kotwice[:, :2] + przesuniecia[:, :2] * WARIANCJE[0] * kotwice[:, 2:]
        rozmiary = kotwice[:, 2:] * np.exp(przesuniecia[:, 2:] * WARIANCJE[1])
        na_piksele = np.array([szer_sieci, wys_sieci], np.float32) / skala
        ramki = np.hstack([(srodki - rozmiary / 2) * na_piksele, (srodki + rozmiary / 2) * na_piksele])
        punkty = punkty.reshape(-1, 5, 2) * WARIANCJE[0] * kotwice[:, None, 2:] + kotwice[:, None, :2]
        punkty = punkty * na_piksele

        zostaja = nms(ramki, pewnosci, self.nms_thresh)
        ramki = np.hstack([ramki[zostaja], pewnosci[zostaja, None]]).astype(np.float32)
        punkty = punkty[zostaja].astype(np.float32)

        if 0 < max_num < ramki.shape[0]:
            wartosci = (ramki[:, 2] - ramki[:, 0]) * (ramki[:, 3] - ramki[:, 1])
            if metric != "max":
                # tak jak w InsightFace: duze twarze blisko srodka obrazu maja pierwszenstwo
                od_srodka_x = (ramki[:, 0] + ramki[:, 2]) / 2 - szer / 2
                od_srodka_y = (ramki[:, 1] + ramki[:, 3]) / 2 - wys / 2
                wartosci = wartosci - 2.0 * (od_srodka_x ** 2 + od_srodka_y ** 2)
            wybrane = np.argsort(wartosci)[::-1][:max_num]
            ramki, punkty = ramki[wybrane], punkty[wybrane]
        return ramki, punkty
