# testy potoku: wektor reportera, filtr dzwieku, tekst, caly przebieg na atrapach modeli i menedzer zadan

import importlib.util
import subprocess

import cv2
import numpy as np
import pytest

from chillicenzo.dane import magazyn
from chillicenzo.kontrakty import STATUS_DO_AKCEPTACJI, STATUS_OCZEKUJE, UstawieniaZadania
from chillicenzo.potoki.audio import glos, reguly
from chillicenzo.potoki.audio.pii_detector import PIISpan, WordToken
from chillicenzo.potoki import ffmpeg
from chillicenzo.potoki.broker import uruchom
from chillicenzo.potoki.ffmpeg import czytaj_dzwiek, czytaj_klatki, czytaj_klatki_w_tle, odczytaj_film
from chillicenzo.potoki.wideo import tekst, twarze
from chillicenzo.potoki.wideo.przebieg import przetworz_film
from chillicenzo.uslugi import zadania
from conftest import wymaga_ffmpeg, zrob_film

# czy jest InsightFace (prawdziwy model)
jest_insightface = importlib.util.find_spec("insightface") is not None


# atrapa modelu: zawsze widzi jedna twarz i zamalowuje ja na czarno
class AtrapaSilnika:
    def __init__(self):
        self.zresetowane = []

    def process_frame(self, frame, target_embedding, stream_id="default", fps=30.0, apply_blur=False):
        if apply_blur:
            frame[80:140, 100:160] = 0
        return [{"track_id": 1, "bbox": [100, 80, 160, 140], "censor": True}]

    def reset_stream(self, stream_id="default"):
        self.zresetowane.append(stream_id)

    def compute_embedding(self, obrazy):
        return np.ones(twarze.DLUGOSC_WEKTORA, dtype=np.float32)


# atrapa RapidOCR: zawsze widzi jeden napis w lewym gornym rogu
class AtrapaTekstu:
    def __init__(self, odczyt=("KR 4X921", 0.99)):
        self.odczyt = odczyt  # co "odczytuje" z wykrytej ramki

    def znajdz(self, klatka):
        return [[[10, 10], [60, 10], [60, 30], [10, 30]]]

    def odczytaj(self, klatka, lista_rogow, obroc=False):
        return [self.odczyt for _ in lista_rogow]


# atrapa detektora z modelu: zawsze znajduje telefon miedzy 0.2 a 0.5 s
class AtrapaPII:
    def detect(self, slowa):
        return [PIISpan("PHONE", "600 123 456", 0.2, 0.5)]


# atrapa modelu mowy: zawsze "slyszy" ten sam tekst
class AtrapaAudio:
    def __init__(self):
        self._pii = AtrapaPII()

    def _transcribe_pcm(self, probki, przesuniecie):
        return slowa("mój 0.0 numer 0.1 600 0.2 123 0.3 456 0.4")


# "slowo czas slowo czas ..." -> lista slow z Whispera (kazde trwa 0.1 s)
def slowa(tekst):
    kawalki = tekst.split()
    wynik = []
    for i in range(0, len(kawalki), 2):
        start = float(kawalki[i + 1])
        wynik.append(WordToken(kawalki[i], start, start + 0.1))
    return wynik


# atrapy modeli w procesach brokera (te same co wyzej, patrz pracownik.py)
def podmien_modele(monkeypatch, tryb="tak"):
    monkeypatch.setattr(uruchom, "ATRAPY", tryb)


# glosnosc fragmentu dzwieku (pierwiastek ze sredniego kwadratu)
def glosnosc(probki, od, do, czestotliwosc=16000):
    fragment = probki[int(od * czestotliwosc):int(do * czestotliwosc)]
    return float(np.sqrt(np.mean(fragment ** 2)))


# dominujaca czestotliwosc fragmentu w Hz
def czestotliwosc_dzwieku(probki, od, do, czestotliwosc=16000):
    fragment = probki[int(od * czestotliwosc):int(do * czestotliwosc)]
    widmo = np.abs(np.fft.rfft(fragment))
    return np.argmax(widmo) * czestotliwosc / len(fragment)


# ---------- filtr dzwieku ----------

def test_filtr_dzwieku():
    przedzialy = [{"start_sec": 1.0, "end_sec": 2.5}, {"start_sec": 4, "end_sec": 5}]
    filtr = glos.filtr_dzwieku(przedzialy, 4)
    assert "between(t,1.000,2.500)+between(t,4.000,5.000)" in filtr
    assert "rubberband=pitch=1.25992" in filtr  # 4 poltony = 2^(4/12)
    assert "aeval=" in filtr
    assert "1000" in filtr
    # cenzura na koncu, po zmianie glosu
    assert filtr.index("rubberband") < filtr.index("aeval")

    filtr_cisza = glos.filtr_dzwieku(przedzialy, 4, tryb="silence")
    assert "between(t,1.000,2.500)+between(t,4.000,5.000)" in filtr_cisza
    assert filtr_cisza.index("rubberband") < filtr_cisza.index("volume")

    with pytest.raises(ValueError):
        glos.filtr_dzwieku(przedzialy, 0, tryb="nieznany")


# bez danych osobowych i bez przesuniecia nie ma czego zmieniac
def test_filtr_dzwieku_pusty():
    assert glos.filtr_dzwieku([], 0) is None
    assert glos.filtr_dzwieku([], 2).startswith("rubberband")


# ---------- tekst ----------

# napis z 4 rogow zamieniamy na prostokat
def test_wykryj_tekst():
    klatka = np.zeros((100, 100, 3), np.uint8)
    assert tekst.wykryj_tekst(AtrapaTekstu(), klatka) == [[10, 10, 60, 30]]


# ramka, w ktorej nie da sie odczytac napisu (np. toster), nie jest rozmazywana
def test_wykryj_tekst_bez_napisu():
    klatka = np.zeros((100, 100, 3), np.uint8)
    assert tekst.wykryj_tekst(AtrapaTekstu(("國", 0.4)), klatka) == []  # znak chinski
    assert tekst.wykryj_tekst(AtrapaTekstu(("C", 0.9)), klatka) == []  # jeden znak
    assert tekst.wykryj_tekst(AtrapaTekstu(("Columbia", 0.3)), klatka) == []  # niepewny odczyt


# tekst wykrywany co kilka klatek w osobnym watku; ramka jest rozmazywana troche przed wykryciem
# (napis, ktory dopiero sie pojawia) i jeszcze chwile po zniknieciu napisu
def test_tekst_w_tle():
    co_ile = tekst.CO_ILE_KLATEK
    napis = 2 * co_ile  # napis "widac" tylko na tej klatce (trzecie wykrycie)

    # numer klatki zapisany w jej pikselach
    class NapisNaJednej(AtrapaTekstu):
        def znajdz(self, klatka):
            if klatka[0, 0, 0] == napis:
                return [[[10, 10], [60, 10], [60, 30], [10, 30]]]
            return []

    w_tle = tekst.TekstWTle(NapisNaJednej())
    ile = napis + co_ile + tekst.PAMIEC_KLATEK + 10
    gotowe = []
    for nr in range(ile):
        klatka = np.full((40, 80, 3), nr, np.uint8)
        gotowe += w_tle.dodaj(nr, klatka, klatka)
    gotowe += w_tle.zakoncz()

    assert [nr for nr, _, _ in gotowe] == list(range(ile))  # wszystkie klatki, po kolei
    z_ramka = [nr for nr, _, ramki in gotowe if ramki]
    # od klatki 0 (jej dwa nastepne wykrycia to co_ile i napis) do napis + CO_ILE_KLATEK + PAMIEC_KLATEK
    assert z_ramka == list(range(0, napis + co_ile + tekst.PAMIEC_KLATEK + 1))


# duza klatka (np. 4K) idzie do wykrywania tekstu zmniejszona, a ramki wracaja w wymiarach pelnej klatki
def test_kopia_do_tekstu():
    duza = np.zeros((2160, 3840, 3), np.uint8)
    mala, skala = tekst.kopia_do_tekstu(duza)
    assert mala.shape == (1080, 1920, 3)
    assert skala == 2.0
    # mala klatka to zwykla kopia
    kopia, skala = tekst.kopia_do_tekstu(np.zeros((40, 80, 3), np.uint8))
    assert kopia.shape == (40, 80, 3) and skala == 1.0

    class StalyNapis(AtrapaTekstu):
        def znajdz(self, klatka):
            return [[[10, 10], [60, 10], [60, 30], [10, 30]]]

    w_tle = tekst.TekstWTle(StalyNapis())
    gotowe = w_tle.dodaj(0, duza, mala, 2.0) + w_tle.zakoncz()
    assert gotowe[0][2] == [[20, 20, 120, 60]]


# tryb na zywo: wykrywanie nie nadaza (tu stoi, az wszystkie klatki wejda), wiec kolejne wykrycia
# pomijamy i bierzemy ramki z poprzedniego; zadna klatka nie zostaje bez ramki napisu
# zwykly tryb (plik) czeka na kazde wykrywanie
@pytest.mark.parametrize("na_zywo", [True, False])
def test_tekst_w_tle_na_zywo_nie_czeka(na_zywo):
    import threading
    puszczone = threading.Event()
    wykrycia = []

    class Wolny(AtrapaTekstu):
        def znajdz(self, klatka):
            puszczone.wait(10)
            wykrycia.append(1)
            return [[[10, 10], [60, 10], [60, 30], [10, 30]]]

    w_tle = tekst.TekstWTle(Wolny(), na_zywo=na_zywo)
    ile = tekst.MAKS_KOLEJKA - 1  # mniej niz kolejka, wiec dodaj() nie blokuje
    klatka = np.zeros((40, 80, 3), np.uint8)
    gotowe = []
    for nr in range(ile):
        gotowe += w_tle.dodaj(nr, klatka, klatka)
    puszczone.set()
    gotowe += w_tle.zakoncz()
    wszystkie = len(range(0, ile, tekst.CO_ILE_KLATEK))
    if na_zywo:
        assert w_tle.pominiete_wykrycia == wszystkie - tekst.MAKS_ZALEGLYCH_WYKRYC
        assert len(wykrycia) == tekst.MAKS_ZALEGLYCH_WYKRYC
    else:
        assert w_tle.pominiete_wykrycia == 0 and len(wykrycia) == wszystkie
    assert [nr for nr, _, _ in gotowe] == list(range(ile))
    assert all(ramki == [[10, 10, 60, 30]] for _, _, ramki in gotowe)


# blad w watku tekstu nie ginie, tylko wychodzi przy oddawaniu klatek
def test_tekst_w_tle_blad():
    class Zepsuty(AtrapaTekstu):
        def znajdz(self, klatka):
            raise RuntimeError("zepsute")

    w_tle = tekst.TekstWTle(Zepsuty())
    klatka = np.zeros((40, 80, 3), np.uint8)
    with pytest.raises(RuntimeError):
        for nr in range(20):
            w_tle.dodaj(nr, klatka, klatka)
        w_tle.zakoncz()
    w_tle.zamknij()


# ruch kamery przesuwa wszystkie tory twarzy, a ich predkosc zostaje (to wlasny ruch osoby)
def test_tracker_twarzy_ruch_kamery():
    from chillicenzo.potoki.wideo.face_censor_engine import FaceTracker

    tracker = FaceTracker()
    tracker.update(np.array([[100, 100, 200, 220]], np.float32), [None])
    tracker.przesun(-40, 5)
    tor = next(iter(tracker.tracks.values()))
    assert tor["box"].tolist() == [60, 105, 160, 225]
    assert tor["vel"].tolist() == [0, 0, 0, 0]
    # nastepne wykrycie w nowym miejscu laczy sie z tym samym torem
    wynik = tracker.update(np.array([[62, 104, 162, 226]], np.float32), [None])
    assert [tid for tid, _, _ in wynik] == [tor_id for tor_id in tracker.tracks]


# ruch kamery: tresc przesunieta w lewo daje ujemne dx (w pikselach pelnej klatki)
def test_ruch_kamery():
    rng = np.random.default_rng(0)
    duza = cv2.GaussianBlur(rng.integers(0, 255, (1200, 2100), dtype=np.uint8), (0, 0), 4)
    ruch = tekst.RuchKamery()
    assert ruch.zmierz(duza[50:1130, 50:1970]) == (0.0, 0.0, True)  # pierwsza klatka
    dx, dy, pewny = ruch.zmierz(duza[50:1130, 50 + 24:1970 + 24])  # kamera w prawo o 24 px
    assert pewny
    assert abs(dx + 24) <= 2 and abs(dy) <= 2


# kamera jedzie: ramka z wykrycia idzie za napisem w klatkach pomiedzy wykryciami
def test_tekst_w_tle_ruch_kamery():
    co_ile = tekst.CO_ILE_KLATEK
    krok = 30  # tresc przesuwa sie o 30 px w prawo co klatke

    # napis w miejscu zaleznym od numeru klatki (zapisanego w pikselach), widoczny tylko w pierwszym wykryciu
    class JedzieNapis(AtrapaTekstu):
        def znajdz(self, klatka):
            if klatka[0, 0, 0] == 0:
                return [[[100, 100], [200, 100], [200, 130], [100, 130]]]
            return []

    w_tle = tekst.TekstWTle(JedzieNapis(), rozmiar=(4000, 1000))
    gotowe = []
    for nr in range(3 * co_ile):
        klatka = np.full((40, 80, 3), nr, np.uint8)
        gotowe += w_tle.dodaj(nr, klatka, klatka, przesuniecie=(krok if nr else 0, 0))
    gotowe += w_tle.zakoncz()

    ramki = {nr: r for nr, _, r in gotowe}
    assert ramki[0] == [[100, 100, 200, 130]]
    # w klatce 5 napis jest 150 px dalej; ramka musi go zakryc w calosci
    x1, y1, x2, y2 = ramki[5][0]
    assert x1 <= 100 + 5 * krok and x2 >= 200 + 5 * krok and y1 <= 100 and y2 >= 130


# napis jedzie sam (kamera stoi): miedzy wykryciem przed i po rozmazujemy cala droge
def test_tekst_w_tle_droga_napisu():
    co_ile = tekst.CO_ILE_KLATEK

    class Auto(AtrapaTekstu):
        def znajdz(self, klatka):
            x = 100 + 10 * int(klatka[0, 0, 0])  # 10 px na klatke
            return [[[x, 100], [x + 100, 100], [x + 100, 130], [x, 130]]]

    w_tle = tekst.TekstWTle(Auto())
    gotowe = []
    for nr in range(3 * co_ile):
        klatka = np.full((40, 80, 3), nr, np.uint8)
        gotowe += w_tle.dodaj(nr, klatka, klatka)
    gotowe += w_tle.zakoncz()
    ramki = {nr: r for nr, _, r in gotowe}
    # w klatce 4 napis jest na x 140-240: miedzy wykryciem 0 (100-200) i 8 (180-280)
    assert any(r[0] <= 140 and r[2] >= 240 for r in ramki[4])


# ramka przesunieta poza kadr jest przycinana albo wyrzucana, a powtorki i ramki w innych znikaja
def test_przytnij_i_uprosc_ramki():
    w_tle = tekst.TekstWTle(AtrapaTekstu(), rozmiar=(100, 50))
    assert w_tle.przytnij([[-10, 5, 20, 60], [120, 0, 150, 10]]) == [[0, 5, 20, 50]]
    w_tle.zamknij()
    assert tekst.uprosc_ramki([[0, 0, 10, 10], [0, 0, 10, 10], [2, 2, 5, 5], [20, 0, 30, 10]]) == [
        [0, 0, 10, 10], [20, 0, 30, 10]]


# napis stojacy w miejscu czytamy raz (i co jakis czas od nowa), a przesuniety od razu
def test_pamiec_odczytow():
    class Liczacy(AtrapaTekstu):
        def __init__(self):
            super().__init__()
            self.odczytane = 0
            self.przesuniecie = 0

        def znajdz(self, klatka):
            x = 10 + self.przesuniecie
            return [[[x, 10], [x + 50, 10], [x + 50, 30], [x, 30]]]

        def odczytaj(self, klatka, lista_rogow, obroc=False):
            self.odczytane += len(lista_rogow)
            return super().odczytaj(klatka, lista_rogow, obroc)

    detektor = Liczacy()
    pamiec = tekst.PamiecOdczytow()
    klatka = np.zeros((100, 200, 3), np.uint8)
    for _ in range(tekst.ODSWIEZANIE_ODCZYTU):
        assert tekst.wykryj_tekst(detektor, klatka, pamiec) == [[10, 10, 60, 30]]
    assert detektor.odczytane == 1  # tylko pierwszy raz
    tekst.wykryj_tekst(detektor, klatka, pamiec)
    assert detektor.odczytane == 2  # po ODSWIEZANIE_ODCZYTU wykryciach czytamy jeszcze raz
    detektor.przesuniecie = 100  # napis gdzie indziej
    tekst.wykryj_tekst(detektor, klatka, pamiec)
    assert detektor.odczytane == 3


# falszywa ramka (np. toster) zapamietana jako "nie napis" tez nie jest czytana co chwile
def test_pamiec_odczytow_nie_napis():
    detektor = AtrapaTekstu(("國", 0.4))
    pamiec = tekst.PamiecOdczytow()
    klatka = np.zeros((100, 100, 3), np.uint8)
    for _ in range(5):
        assert tekst.wykryj_tekst(detektor, klatka, pamiec) == []


# atrapa z podanymi ramkami (prostokaty [x1, y1, x2, y2]) i odczytem, ktory sie nie udaje
class StaleRamki(AtrapaTekstu):
    def __init__(self, prostokaty, odczyt=("國", 0.4)):
        super().__init__(odczyt)
        self.prostokaty = prostokaty

    def znajdz(self, klatka):
        return [[[x1, y1], [x2, y1], [x2, y2], [x1, y2]] for x1, y1, x2, y2 in self.prostokaty]


# kilka linijek jedna pod druga (kartka) rozmazujemy nawet bez udanego odczytu, razem z obrysem calosci
def test_blok_linijek():
    linijki = [[100, 100, 300, 120], [100, 130, 260, 150], [100, 160, 320, 180]]
    klatka = np.zeros((400, 400, 3), np.uint8)
    wynik = tekst.wykryj_tekst(StaleRamki(linijki), klatka)
    assert wynik == linijki + [[100, 100, 320, 180]]
    # dwie linijki to jeszcze nie kartka (np. dwa napisy na koszulce), a niepewny odczyt je odrzuca
    assert tekst.wykryj_tekst(StaleRamki(linijki[:2]), klatka) == []


# ktore ramki tworza blok: linijki blisko siebie, podobnej wysokosci, szerokie
def test_znajdz_bloki():
    # kartka: 3 linijki, w tym ostatnia podzielona na dwa kawalki obok siebie
    kartka = [[0, 0, 200, 20], [0, 30, 150, 50], [0, 60, 90, 80], [100, 60, 200, 80]]
    assert tekst.znajdz_bloki(kartka) == [[0, 1, 2, 3]]
    # za duze odstepy miedzy linijkami
    assert tekst.znajdz_bloki([[0, 0, 200, 20], [0, 100, 200, 120], [0, 200, 200, 220]]) == []
    # bardzo rozne wielkosci liter
    assert tekst.znajdz_bloki([[0, 0, 200, 20], [0, 25, 400, 105], [0, 110, 200, 130]]) == []
    # waskie, wysokie ramki (np. wlosy, garnek) to nie linijki
    assert tekst.znajdz_bloki([[0, 0, 30, 60], [0, 70, 30, 130], [0, 140, 30, 200]]) == []


# kartka trzymana do gory nogami: odczyt sie nie udaje, ale po obroceniu o 180 stopni tak
def test_odczyt_do_gory_nogami():
    class DoGoryNogami(StaleRamki):
        def odczytaj(self, klatka, lista_rogow, obroc=False):
            if obroc:
                return [("Columbia", 0.9) for _ in lista_rogow]
            return [("uᴉqɯnloƆ", 0.2) for _ in lista_rogow]

    klatka = np.zeros((200, 400, 3), np.uint8)
    assert tekst.wykryj_tekst(DoGoryNogami([[10, 10, 200, 30]]), klatka) == [[10, 10, 200, 30]]
    # obracamy tylko linijki: kwadratowej ramki (np. toster) nie
    assert tekst.wykryj_tekst(DoGoryNogami([[10, 10, 60, 60]]), klatka) == []


# ramka lekko przesunieta (kamera z reki) to ta sama ramka, dalej albo innej wielkosci juz nie
def test_ta_sama_ramka():
    ramka = [100, 100, 140, 115]  # mala: IoU po przesunieciu o kilka pikseli szybko spada
    assert tekst.ta_sama(ramka, [110, 106, 150, 121])
    assert tekst.pokrycie(ramka, [110, 106, 150, 121]) < tekst.PROG_TEJ_SAMEJ
    assert not tekst.ta_sama(ramka, [150, 100, 190, 115])  # przesunieta o wiecej niz wysokosc
    assert not tekst.ta_sama(ramka, [100, 100, 200, 115])  # duzo szersza


# ramka uznana za "nie napis" jest czytana jeszcze raz szybciej niz napis
def test_pamiec_odswiezanie_nie_napisu():
    class Liczacy(StaleRamki):
        odczytane = 0

        def odczytaj(self, klatka, lista_rogow, obroc=False):
            if not obroc:
                self.odczytane += len(lista_rogow)
            return super().odczytaj(klatka, lista_rogow, obroc)

    detektor = Liczacy([[10, 10, 60, 60]])
    pamiec = tekst.PamiecOdczytow()
    klatka = np.zeros((100, 100, 3), np.uint8)
    for _ in range(tekst.ODSWIEZANIE_NIE_NAPISU + 1):
        tekst.wykryj_tekst(detektor, klatka, pamiec)
    assert tekst.ODSWIEZANIE_NIE_NAPISU < tekst.ODSWIEZANIE_ODCZYTU
    assert detektor.odczytane == 2


# z dlugiej linijki do odczytu idzie tylko poczatek (czas odczytu rosnie z dlugoscia)
def test_odczyt_poczatku_linijki():
    class Ocr:
        def get_crop_img_list(self, klatka, rogi):
            return [np.zeros((20, 500, 3), np.uint8), np.zeros((20, 60, 3), np.uint8)]

        def text_rec(self, wycinki):
            self.szerokosci = [w.shape[1] for w in wycinki]
            return [("ab", 0.9) for _ in wycinki], 0

    ocr = Ocr()
    detektor = tekst.DetektorTekstu(lambda: ocr)
    detektor.odczytaj(np.zeros((100, 600, 3), np.uint8), [[[0, 0], [1, 0], [1, 1], [0, 1]]] * 2)
    assert ocr.szerokosci == [20 * tekst.MAKS_DLUGOSC_ODCZYTU, 60]


# model wykrywania z wejsciem w bajtach daje to samo co oryginalny z przeliczaniem w numpy
def test_model_z_bajtami():
    rapidocr = pytest.importorskip("rapidocr_onnxruntime")
    import onnxruntime as ort
    from pathlib import Path

    modele = Path(rapidocr.__file__).parent / "models"
    sciezka_v4 = modele / "ch_PP-OCRv4_det_infer.onnx"
    obraz = np.random.default_rng(0).integers(0, 256, (64, 96, 3), dtype=np.uint8)
    obraz[20:30, 10:80] = 0  # cos w rodzaju linijki
    if sciezka_v4.exists():
        sciezka = sciezka_v4
        wejscie = cv2.dnn.blobFromImage(obraz, 1 / 127.5, (96, 64), (127.5, 127.5, 127.5))
    else:
        sciezka = modele / "ch_PP-OCRv3_det_infer.onnx"
        mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
        std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
        wejscie = ((obraz.astype(np.float32) / 255.0 - mean) / std).transpose(2, 0, 1)[np.newaxis]
    oryginalny = ort.InferenceSession(str(sciezka), providers=["CPUExecutionProvider"])
    oczekiwana = oryginalny.run(None, {oryginalny.get_inputs()[0].name: wejscie})[0]
    nowy = ort.InferenceSession(tekst.model_z_bajtami(), providers=["CPUExecutionProvider"])
    mapa = nowy.run(None, {"obraz": obraz[np.newaxis]})[0]
    assert mapa.shape == oczekiwana.shape
    assert np.abs(mapa - oczekiwana).max() < 1e-4


# prawdziwy RapidOCR znajduje i odczytuje napis na klatce (zgodnosc 1.2.x i 1.4.x)
def test_prawdziwy_rapidocr_wykrywa_i_czyta():
    pytest.importorskip("rapidocr_onnxruntime")
    detektor = tekst.zrob_detektor_tekstu()
    klatka = np.full((128, 320, 3), 255, dtype=np.uint8)
    assert detektor.znajdz(klatka) == []
    cv2.putText(klatka, "Jan Kowalski", (15, 75), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 0), 2)
    ramki = detektor.znajdz(klatka)
    assert len(ramki) >= 1
    wyniki = detektor.odczytaj(klatka, ramki)
    assert any("Jan" in napis or "Kowalski" in napis for napis, _ in wyniki)


# rozmycie zmienia napis, a reszta klatki zostaje
def test_rozmaz_tekst():
    klatka = np.random.randint(0, 255, (200, 200, 3), dtype=np.uint8)
    oryginal = klatka.copy()
    tekst.rozmaz_tekst(klatka, [50, 50, 150, 80])
    assert not np.array_equal(klatka[50:80, 50:150], oryginal[50:80, 50:150])
    assert np.array_equal(klatka[150:, :], oryginal[150:, :])


# ---------- wektor reportera ----------

# bez reportera = same zera, nikt nie pasuje
def test_brak_reportera():
    wektor = twarze.wektor_reportera(None, [])
    assert wektor.shape == (512,)
    assert not wektor.any()


# ---------- caly przebieg ----------

# film przechodzi przez potok, ma tyle samo klatek, rozmyta twarz i dzwiek
@wymaga_ffmpeg
def test_przebieg_z_dzwiekiem(tmp_path):
    wejscie = zrob_film(tmp_path / "wej.mp4", dzwiek=True)
    wyjscie = tmp_path / "wyj.mp4"
    silnik = AtrapaSilnika()
    procenty = []

    wynik = przetworz_film(wejscie, wyjscie, UstawieniaZadania(), silnik, None, procenty.append,
                           AtrapaTekstu(), AtrapaAudio())

    assert wynik["klatki"] == 10
    assert wynik["zamaskowane_twarze"] == 1
    assert wynik["klatki_z_tekstem"] == 10
    # model i nasze reguly znalazly to samo, wiec jeden przedzial (z marginesem), bez samego numeru
    assert len(wynik["wyciszone"]) == 1
    assert wynik["wyciszone"][0].startswith("PHONE+NUMER ")
    # wyciszenie z marginesem obejmuje wszystkie 5 slow ("mój numer 600 123 456")
    assert wynik["usuniete_slowa"] == 5
    assert procenty[-1] == 100
    assert len(silnik.zresetowane) == 1  # model zapomnial tory po filmie
    assert odczytaj_film(wyjscie)["szerokosc"] == 320
    dzwiek = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                             "stream=codec_name", "-of", "csv=p=0", str(wyjscie)],
                            capture_output=True, text=True).stdout.strip()
    assert dzwiek == "mp3"

    # w czasie "telefonu" ton beep 1 kHz, poza nim pisk 440 Hz przesuniety o 4 poltony (ok. 554 Hz)
    probki = czytaj_dzwiek(wyjscie, 16000)
    assert glosnosc(probki, 0.25, 0.45) > 0.1
    assert abs(czestotliwosc_dzwieku(probki, 0.25, 0.45) - 1000) < 30
    assert glosnosc(probki, 0.85, 0.98) > 0.05
    assert abs(czestotliwosc_dzwieku(probki, 0.85, 0.98) - 554) < 20
    # dzwiek przygotowany w trakcie i sam obraz to pliki tymczasowe, po filmie ich nie ma
    assert sorted(p.name for p in tmp_path.iterdir()) == ["wej.mp4", "wyj.mp4"]


# film bez dzwieku: model mowy nie jest wolany i nic sie nie wywraca
@wymaga_ffmpeg
def test_przebieg_bez_dzwieku(tmp_path):
    wejscie = zrob_film(tmp_path / "wej.mp4")
    wynik = przetworz_film(wejscie, tmp_path / "wyj.mp4", UstawieniaZadania(rozmazuj_twarze=False),
                           None, None, None, AtrapaTekstu(), None)
    assert wynik["wyciszenia"] == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == ["wej.mp4", "wyj.mp4"]


# dzwiek z filtrem do osobnego pliku (zaraz po rozpoznaniu mowy), film bez dzwieku = brak pliku
@wymaga_ffmpeg
def test_przygotuj_dzwiek(tmp_path):
    z_dzwiekiem = zrob_film(tmp_path / "a.mp4", dzwiek=True)
    assert ffmpeg.przygotuj_dzwiek(z_dzwiekiem, tmp_path / "a.mp3", "volume=0")
    assert glosnosc(czytaj_dzwiek(tmp_path / "a.mp3", 16000), 0.1, 0.9) < 0.01
    bez_dzwieku = zrob_film(tmp_path / "b.mp4")
    assert not ffmpeg.przygotuj_dzwiek(bez_dzwieku, tmp_path / "b.mp3")
    assert not (tmp_path / "b.mp3").exists()


# bez zaznaczonych twarzy model nie jest w ogole potrzebny, film skalujemy do 720p
@wymaga_ffmpeg
def test_przebieg_bez_twarzy_skalowanie(tmp_path):
    wejscie = zrob_film(tmp_path / "wej.mp4")
    wyjscie = tmp_path / "wyj.mov"
    ustawienia = UstawieniaZadania(rozmazuj_twarze=False, rozmazuj_tekst=False, moduluj_glos=False,
                                   rozdzielczosc_wyjscia=(1280, 720))
    przetworz_film(wejscie, wyjscie, ustawienia, None, None)
    info = odczytaj_film(wyjscie)
    assert (info["szerokosc"], info["wysokosc"]) == (1280, 720)


# prawdziwy model na planszy testowej bez twarzy: nic nie rozmazuje i sie nie wywraca
@wymaga_ffmpeg
@pytest.mark.skipif(not jest_insightface, reason="brak InsightFace")
def test_prawdziwy_model(tmp_path):
    silnik = twarze.zrob_silnik()
    wejscie = zrob_film(tmp_path / "wej.mp4")
    ustawienia = UstawieniaZadania(rozmazuj_tekst=False, moduluj_glos=False)
    wynik = przetworz_film(wejscie, tmp_path / "wyj.mp4", ustawienia, silnik,
                           twarze.wektor_reportera(silnik, []))
    assert wynik["klatki"] == 10
    assert wynik["zamaskowane_twarze"] == 0


# ---------- menedzer zadan ----------

# zadanie przechodzi do DO_AKCEPTACJI i ma plik wynikowy
@wymaga_ffmpeg
def test_zadanie_do_akceptacji(tmp_path, monkeypatch):
    podmien_modele(monkeypatch)
    folder = tmp_path / "magazyn"
    wejscie = zrob_film(tmp_path / "wej.mp4", dzwiek=True)

    film = zadania.utworz_zadanie(wejscie, UstawieniaZadania(), folder)
    assert film["status"] == STATUS_OCZEKUJE
    film = zadania.przetworz_zadanie(film, UstawieniaZadania(), folder=folder)

    assert film["status"] == STATUS_DO_AKCEPTACJI
    assert film["twarze"] == 1
    assert film["wyciszenia"] == 1
    assert film["usuniete_slowa"] == 5
    assert film["klatki"] == 10
    assert (folder / film["wynik"]).exists()

    # usuniecie zadania usuwa tez wynik
    magazyn.usun_film(film["plik"], folder)
    assert not (folder / film["wynik"]).exists()


# blad w potoku (model twarzy sie nie wczytal w procesie brokera) = zadanie wraca do OCZEKUJE z opisem bledu
@wymaga_ffmpeg
def test_zadanie_z_bledem(tmp_path, monkeypatch):
    podmien_modele(monkeypatch, "blad")
    folder = tmp_path / "magazyn"
    film = zadania.utworz_zadanie(zrob_film(tmp_path / "wej.mp4"), UstawieniaZadania(), folder)

    with pytest.raises(uruchom.BladBrokera):
        zadania.przetworz_zadanie(film, UstawieniaZadania(), folder=folder)

    film = magazyn.wczytaj_liste(folder)[0]
    assert film["status"] == STATUS_OCZEKUJE
    assert film["blad"] == "brak modelu"
    # po bledzie nie zostaje zaden jawny plik
    assert list((folder / magazyn.FOLDER_TYMCZASOWY).iterdir()) == []


# liczby zapisane przez Whispera po swojemu tez sa wyciszane
def test_reguly_liczby():
    # telefon w kawalkach
    znalezione = reguly.znajdz_liczby(slowa("ja 0 mówię 1 5 2 .01 3 .99 4 .78 5 dzięki 6"))
    assert [(p["start_sec"], p["end_sec"]) for p in znalezione] == [(2, 5.1)]
    # krotka liczba po "pestel" (pomylka Whispera) tez
    znalezione = reguly.znajdz_liczby(slowa("mój 0 pestel 1 zaczyna 2 się 3 od 4 98 5"))
    assert len(znalezione) == 1
    # kod pocztowy razem z miastem
    znalezione = reguly.znajdz_liczby(slowa("z 0 kodu 1 posztowego 2 3300 3 Tarnów 4 i 5"))
    assert znalezione[0]["end_sec"] == 4.1
    # zwykla krotka liczba zostaje
    assert reguly.znajdz_liczby(slowa("mam 0 3 1 koty 2 i 3 2024 4 rok 5")) == []


# mniejszy wynik o tych samych proporcjach zmniejsza juz producent, inny zostaje dla kodera
def test_zmniejszanie_w_producencie():
    assert uruchom.czy_zmniejszyc_w_producencie(3840, 2160, (1920, 1080))
    assert not uruchom.czy_zmniejszyc_w_producencie(1920, 1080, (3840, 2160))  # powiekszanie
    assert not uruchom.czy_zmniejszyc_w_producencie(1080, 1920, (1280, 720))  # film pionowy
    assert not uruchom.czy_zmniejszyc_w_producencie(1920, 1080, (1920, 1080))  # ten sam rozmiar


# numer mowiony slowami (tak go Whisper czasem zapisuje, tez z bledami) i dyktowany po jednej cyfrze
def test_reguly_liczby_slowami():
    znalezione = reguly.znajdz_liczby(slowa("tak 0 Sześć 1 siedem, 2 dwadześć. 3 Nie 4"))
    assert [(p["start_sec"], p["end_sec"]) for p in znalezione] == [(1, 3.1)]
    znalezione = reguly.znajdz_liczby(slowa("to 0 jest 1 2 2 7 3 1 4 dobrze 5"))
    assert [(p["start_sec"], p["end_sec"]) for p in znalezione] == [(2, 4.1)]
    # "osiedle" to nie "osiem", a dwie liczby slowami w zwyklym zdaniu zostaja
    assert reguly.cyfry_slowne("osiedle") == 0
    assert reguly.znajdz_liczby(slowa("mam 0 dwa 1 albo 2 trzy 3 koty 4")) == []


def test_reguly_mail_i_imie():
    maile = reguly.znajdz_maile(slowa("mój 0 mail 1 to 2 ziemniak 3 małpa 4 gmail 5 .com 6 i 7 tyle 8"))
    assert maile and min(p["start_sec"] for p in maile) == 2
    imiona = reguly.znajdz_imiona(slowa("Nazywam 0 się 1 Jan 2 Kowalski. 3 Dzień 4"))
    assert [(p["start_sec"], p["end_sec"]) for p in imiona] == [(1, 3.1)]  # razem z ostatnim slowem zwrotu


# mowa po angielsku: podpowiedzi, zwroty i maile dzialaja zawsze, liczby slowami tylko dla jezyka "en"
def test_reguly_po_angielsku():
    znalezione = reguly.znajdz_liczby(slowa("my 0 phone 1 number 2 is 3 five 4 five 5 five, 6 twenty-one 7 ok 8"), "en")
    assert [(p["start_sec"], p["end_sec"]) for p in znalezione] == [(2.1, 7.1)]  # od konca slowa "number"
    # krotka liczba po podpowiedzi ("zip code") i slowo zaraz za nia
    znalezione = reguly.znajdz_liczby(slowa("the 0 zip 1 code 2 is 3 902 4 Boston 5 and 6"), "en")
    assert [(p["start_sec"], p["end_sec"]) for p in znalezione] == [(4, 5.1)]
    # zwykle zdanie z jedna liczba zostaje
    assert reguly.znajdz_liczby(slowa("I 0 have 1 two 2 cats 3 and 4 one 5 dog 6"), "en") == []
    # po polsku "one" i "ten" to zwykle slowa, nawet zaraz po podpowiedzi
    assert reguly.cyfry_slowne("ten") == 0 and reguly.cyfry_slowne("ten", "en") == 2
    assert reguly.cyfry_slowne("one-way", "en") == 0
    assert reguly.znajdz_liczby(slowa("ten 0 numer 1 one 2 mają 3 ten 4 sam 5")) == []
    # polskie liczby slowami lapiemy tez wtedy, gdy Whisper zle rozpoznal jezyk
    assert reguly.znajdz_liczby(slowa("tak 0 sześć 1 siedem 2 osiem 3 nie 4"), "en") != []

    imiona = reguly.znajdz_imiona(slowa("Hello, 0 my 1 name 2 is 3 John 4 Smith. 5 Nice 6"))
    assert [(p["start_sec"], p["end_sec"]) for p in imiona] == [(3, 5.1)]
    maile = reguly.znajdz_maile(slowa("write 0 to 1 john 2 at 3 outlook 4 please 5"))
    assert maile and min(p["start_sec"] for p in maile) == 2


# wzorce adresow obu jezykow ida zawsze, a jezyk ostatniej transkrypcji wybiera tylko model spaCy
def test_pii_po_angielsku_i_wybor_jezyka():
    import types

    from chillicenzo.potoki.audio.audio_censor_engine import AudioCensorEngine, wybierz_jezyk
    from chillicenzo.potoki.audio.pii_detector import PIIDetector

    detektor = PIIDetector()
    uzyte = []
    detektor._nlp = {jezyk: (lambda tekst, jezyk=jezyk: uzyte.append(jezyk) or types.SimpleNamespace(ents=[]))
                     for jezyk in ("pl", "en")}
    znalezione = detektor.detect(slowa("I 0 live 1 at 2 12 3 Baker 4 Street 5 in 6 town 7 SW1A 8 1AA 9 ok 10"))
    assert [(p.entity_type, round(p.start_sec, 2), round(p.end_sec, 2)) for p in znalezione] == [("ADDRESS", 2.95, 5.15), ("ADDRESS", 7.95, 9.15)]
    assert detektor.detect(slowa("mieszkam 0 przy 1 ulicy 2 Długiej 3 5 4 w 5 mieście 6"))[0].entity_type == "ADDRESS"
    assert uzyte == ["pl", "pl"]
    detektor.language = "en"
    detektor.detect(slowa("hello 0 there 1"))
    assert uzyte[-1] == "en"

    # lepszy z naszych dwoch jezykow, nawet gdy Whisper "uslyszal" inny; remis i cisza = poprzedni
    assert wybierz_jezyk([("ru", 0.5), ("en", 0.3), ("pl", 0.2)]) == "en"
    assert wybierz_jezyk([("en", 0.2), ("pl", 0.7)], "en") == "pl"
    assert wybierz_jezyk(None, "en") == "en" and wybierz_jezyk([]) == "pl"

    # silnik: jezyk zgadniety przez Whispera trafia do detektora, a przy innym jezyku liczy jeszcze raz
    class AtrapaWhispera:
        def __init__(self):
            self.wywolania = []
            self.szanse = [("de", 0.5), ("en", 0.4), ("pl", 0.1)]
            self.slowa = [types.SimpleNamespace(word=" hello", start=0.0, end=0.5)]

        def transcribe(self, pcm, language=None, **opcje):
            self.wywolania.append(language)
            info = types.SimpleNamespace(language=language or self.szanse[0][0], all_language_probs=self.szanse)
            return [types.SimpleNamespace(words=self.slowa)], info

    silnik = AudioCensorEngine()
    silnik._whisper = whisper = AtrapaWhispera()
    assert silnik.jezyk == "pl"
    silnik._transcribe_pcm(np.zeros(1600, np.float32), 0.0)
    assert (whisper.wywolania, silnik.jezyk, silnik._pii.language) == ([None, "en"], "en", "en")
    whisper.szanse = [("pl", 0.9), ("en", 0.1)]
    silnik._transcribe_pcm(np.zeros(1600, np.float32), 0.0)
    assert (whisper.wywolania[2:], silnik.jezyk, silnik._pii.language) == ([None], "pl", "pl")
    # cisza (brak slow): zostaje jezyk poprzedniego kawalka
    whisper.szanse, whisper.slowa = [("en", 1.0)], []
    silnik._transcribe_pcm(np.zeros(1600, np.float32), 0.0)
    assert silnik.jezyk == "pl"


def test_polacz_przedzialy():
    przedzialy = [
        {"entity_type": "PHONE", "start_sec": 1, "end_sec": 3},
        {"entity_type": "NUMER", "start_sec": 2, "end_sec": 4},
        {"entity_type": "PERSON", "start_sec": 5, "end_sec": 6},
    ]
    polaczone = glos.polacz_przedzialy(przedzialy)
    assert [(p["entity_type"], p["start_sec"], p["end_sec"]) for p in polaczone] == [
        ("PHONE+NUMER", 1, 4), ("PERSON", 5, 6)]


# film ze zmienna liczba klatek (jak z telefonu): r_frame_rate = 120, a naprawde ok. 30 kl/s
# kazda klatke czytamy tylko raz, bez kopii dokladanych przez ffmpeg
@wymaga_ffmpeg
def test_film_ze_zmienna_liczba_klatek(tmp_path):
    sciezka = tmp_path / "telefon.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=120:duration=1",
                    "-vf", "select='not(mod(n,4))+eq(n,5)'", "-fps_mode", "vfr",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(sciezka)], check=True)

    info = odczytaj_film(sciezka)
    assert 25 < info["fps"] < 40  # a nie 120
    klatki = list(czytaj_klatki(sciezka, info["szerokosc"], info["wysokosc"]))
    assert len(klatki) == 31  # a nie ok. 120


# film 60 kl/s przetwarzamy i zapisujemy w 30 kl/s (polowa pracy), dlugosc i dzwiek bez zmian
@wymaga_ffmpeg
def test_film_60_kl_s(tmp_path):
    wejscie = tmp_path / "60.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=60:duration=1",
                    "-f", "lavfi", "-i", "sine=f=440:d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(wejscie)], check=True)
    wyjscie = tmp_path / "wyj.mp4"

    wynik = przetworz_film(wejscie, wyjscie, UstawieniaZadania(), AtrapaSilnika(), None, None,
                           AtrapaTekstu(), AtrapaAudio())

    assert wynik["klatki"] == 30
    klatki_wyniku = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v",
                                    "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(wyjscie)],
                                   capture_output=True, text=True).stdout.strip()
    assert klatki_wyniku == "30"  # zadna klatka nie zostala ucieta przy dolaczaniu dzwieku
    info = odczytaj_film(wyjscie)
    assert abs(info["fps"] - 30) < 0.5
    assert abs(info["dlugosc"] - 1.0) < 0.1
    assert not list(tmp_path.glob("*_obraz*"))  # plik tymczasowy z samym obrazem zostal usuniety


# rozmiar wykrywania twarzy dopasowany do proporcji filmu (bez czarnych pol), dluzszy bok 800
def test_rozmiar_wykrywania_twarzy():
    class Model:
        input_size = (800, 800)
        input_sizes = [(800, 800)]

    class Silnik:
        det_model = Model()

    silnik = Silnik()
    twarze.ustaw_rozmiar_wykrywania(silnik, 1024, 576)
    assert silnik.det_model.input_sizes == [(800, 448)]
    twarze.ustaw_rozmiar_wykrywania(silnik, 1080, 1920)  # film pionowy z telefonu
    assert silnik.det_model.input_sizes == [(448, 800)]


# zdjecie reportera dostaje ten z dwoch rozmiarow filmowych, w ktorym twarz wychodzi wieksza
def test_rozmiar_dla_zdjecia():
    assert twarze.rozmiar_dla_zdjecia(1536, 2048) == (448, 800)  # pionowe z telefonu
    assert twarze.rozmiar_dla_zdjecia(4000, 3000) == (800, 448)  # poziome
    assert twarze.rozmiar_dla_zdjecia(281, 231) == (800, 448)  # maly poziomy wycinek
    assert twarze.rozmiar_dla_zdjecia(500, 500) in [(800, 448), (448, 800)]


# wektor reportera: kazde zdjecie w swoim rozmiarze wykrywania, zdjecie bez twarzy pomijamy,
# a po wszystkim model wraca do rozmiaru filmu
def test_wektor_reportera_rozmiar_na_zdjecie(tmp_path):
    import cv2

    class Model:
        input_size = (800, 448)
        input_sizes = [(800, 448)]

    class Silnik:
        def __init__(self):
            self.det_model = Model()
            self.rozmiary = []

        def compute_embedding(self, obrazy):
            self.rozmiary.append(self.det_model.input_size)
            if obrazy[0].mean() == 0:
                raise ValueError("brak twarzy")
            wektor = np.zeros(512, np.float32)
            wektor[0 if obrazy[0].shape[0] > obrazy[0].shape[1] else 1] = 1
            return wektor

    sciezki = []
    for nr, (wys, szer, kolor) in enumerate([(2048, 1536, 100), (300, 400, 100), (300, 400, 0)]):
        sciezka = tmp_path / f"zdjecie{nr}.png"
        cv2.imencode(".png", np.full((wys, szer, 3), kolor, np.uint8))[1].tofile(str(sciezka))
        sciezki.append(sciezka)

    silnik = Silnik()
    wektor = twarze.wektor_reportera(silnik, sciezki)
    assert silnik.rozmiary == [(448, 800), (800, 448), (800, 448)]
    # srednia z dwoch zdjec z twarza, znowu dlugosci 1
    assert np.allclose(wektor[:2], [1 / np.sqrt(2), 1 / np.sqrt(2)])
    assert silnik.det_model.input_size == (800, 448)

    # zadne zdjecie nie ma twarzy
    with pytest.raises(twarze.BrakDetektora):
        twarze.wektor_reportera(silnik, sciezki[2:])
    assert silnik.det_model.input_size == (800, 448)
    twarze.ustaw_rozmiar_wykrywania(AtrapaSilnika(), 1024, 576)  # atrapa bez modelu nie przeszkadza


# czytanie w tle daje te same klatki co zwykle, mozna przerwac w polowie, a blad watku nie ginie
@wymaga_ffmpeg
def test_czytanie_w_tle(tmp_path, monkeypatch):
    sciezka = zrob_film(tmp_path / "f.mp4")
    info = odczytaj_film(sciezka)
    zwykle = list(czytaj_klatki(sciezka, info["szerokosc"], info["wysokosc"]))
    w_tle = list(czytaj_klatki_w_tle(sciezka, info["szerokosc"], info["wysokosc"]))
    assert len(w_tle) == len(zwykle)
    assert all((a == b).all() for a, b in zip(zwykle, w_tle))

    # przerwanie po 2 klatkach nie zawiesza programu
    for nr, _ in enumerate(czytaj_klatki_w_tle(sciezka, info["szerokosc"], info["wysokosc"])):
        if nr == 1:
            break

    def zepsute(*args):
        yield np.zeros((2, 2, 3), np.uint8)
        raise ffmpeg.BladFilmu("zepsuty plik")

    monkeypatch.setattr(ffmpeg, "czytaj_klatki", zepsute)
    with pytest.raises(ffmpeg.BladFilmu):
        list(czytaj_klatki_w_tle(sciezka, 2, 2))


# pikselizacja twarzy: tyle samo kratek dla malej i duzej twarzy (duza blisko kamery tez nieczytelna)
def test_rozmaz_twarz():
    for bok in [80, 1000]:
        klatka = np.random.randint(0, 255, (bok + 20, bok + 20, 3), np.uint8)
        twarze.rozmaz_twarz(klatka, 10, 10, 10 + bok, 10 + bok)
        wycinek = klatka[10:10 + bok, 10:10 + bok]
        # rozne kolory w jednym wierszu = liczba kratek w poprzek
        kratki = len({tuple(piksel) for piksel in wycinek[0]})
        assert kratki <= twarze.KRATKI_TWARZY
    # pusty wycinek nic nie psuje
    twarze.rozmaz_twarz(np.zeros((10, 10, 3), np.uint8), 5, 5, 5, 5)


# ---------- wykrywanie twarzy (RetinaFace) ----------

# kotwice: po dwie na kazde pole siatki 8, 16 i 32 px, w ulamkach obrazu
@pytest.mark.skipif(not jest_insightface, reason="brak InsightFace")
def test_retinaface_kotwice():
    from chillicenzo.potoki.wideo import retinaface

    kotwice = retinaface.zrob_kotwice(800, 448)
    assert kotwice.shape == ((100 * 56 + 50 * 28 + 25 * 14) * 2, 4)
    # pierwsze pole: srodek 4 px od rogu, boki 16 i 32 px
    assert np.allclose(kotwice[0], [4 / 800, 4 / 448, 16 / 800, 16 / 448])
    assert np.allclose(kotwice[1], [4 / 800, 4 / 448, 32 / 800, 32 / 448])
    # drugie pole jest w tym samym wierszu (kolejnosc: wiersz, kolumna, bok)
    assert np.allclose(kotwice[2, :2], [12 / 800, 4 / 448])
    assert np.allclose(kotwice[-1], [784 / 800, 432 / 448, 512 / 800, 512 / 448])


# NMS zostawia najpewniejsza z nakladajacych sie ramek
@pytest.mark.skipif(not jest_insightface, reason="brak InsightFace")
def test_retinaface_nms():
    from chillicenzo.potoki.wideo import retinaface

    ramki = np.array([[0, 0, 100, 100], [5, 5, 105, 105], [200, 200, 300, 300]], np.float32)
    zostaja = retinaface.nms(ramki, np.array([0.6, 0.9, 0.7], np.float32), 0.4)
    assert list(zostaja) == [1, 2]


# dekodowanie wyjscia sieci: udawana siec oddaje jedna twarz na wybranej kotwicy,
# a ramka i punkty wracaja w pikselach klatki (tu 2x wiekszej od obrazu sieci)
@pytest.mark.skipif(not jest_insightface, reason="brak InsightFace")
def test_retinaface_dekodowanie():
    from chillicenzo.potoki.wideo import retinaface

    kotwice = retinaface.zrob_kotwice(800, 448)
    # kotwica 64 px ze srodkiem w (408, 232)
    nr = int(np.flatnonzero(np.isclose(kotwice[:, 2], 64 / 800)
                            & np.isclose(kotwice[:, 0], 408 / 800) & np.isclose(kotwice[:, 1], 232 / 448))[0])
    wejscia = []

    class Sesja:
        def get_inputs(self):
            return [type("Wejscie", (), {"name": "input"})()]

        def run(self, wyjscia, dane):
            wejscia.append(dane["input"])
            przesuniecia = np.zeros((1, len(kotwice), 4), np.float32)
            pewnosci = np.zeros((1, len(kotwice), 2), np.float32)
            punkty = np.zeros((1, len(kotwice), 10), np.float32)
            # srodek o 6,4 px w prawo, szerokosc 2x wieksza, pierwszy punkt 6,4 px nizej
            przesuniecia[0, nr] = [1, 0, np.log(2) / 0.2, 0]
            pewnosci[0, nr, 1] = 0.9
            pewnosci[0, nr + 1, 1] = 0.2  # ponizej progu
            punkty[0, nr, 1] = 1
            return przesuniecia, pewnosci, punkty

    model = retinaface.RetinaFace.__new__(retinaface.RetinaFace)
    model.input_size = (800, 448)
    model.det_thresh = 0.3
    model.nms_thresh = 0.4
    model.session = Sesja()
    model._kotwice = {}

    klatka = np.full((896, 1600, 3), 50, np.uint8)
    ramki, punkty = model.detect(klatka, max_num=0, metric="default")
    assert wejscia[0].shape == (1, 3, 448, 800)
    assert np.allclose(wejscia[0][0, :, 0, 0], [50 - 104, 50 - 117, 50 - 123])
    assert ramki.shape == (1, 5) and punkty.shape == (1, 5, 2)
    srodek = np.array([408 + 6.4, 232])
    assert np.allclose(ramki[0], [2 * (srodek[0] - 64), 2 * (srodek[1] - 32),
                                  2 * (srodek[0] + 64), 2 * (srodek[1] + 32), 0.9], atol=0.01)
    assert np.allclose(punkty[0, 0], [2 * 408, 2 * (232 + 6.4)], atol=0.01)
    assert np.allclose(punkty[0, 1], [2 * 408, 2 * 232], atol=0.01)

    # nic powyzej progu: puste tablice o wlasciwym ksztalcie
    model.det_thresh = 0.95
    ramki, punkty = model.detect(klatka)
    assert ramki.shape == (0, 5) and punkty.shape == (0, 5, 2)


# prawdziwy RetinaFace na zdjeciu szesciu osob dolaczonym do InsightFace
@pytest.mark.skipif(not jest_insightface, reason="brak InsightFace")
def test_retinaface_prawdziwy_model():
    from insightface.data import get_image

    silnik = twarze.zrob_silnik()
    twarze.ustaw_rozmiar(silnik, (800, 448))
    zdjecie = get_image("t1")
    ramki, punkty = silnik.det_model.detect(zdjecie, max_num=0, metric="default")
    assert ramki.shape == (6, 5) and punkty.shape == (6, 5, 2)
    for ramka, punkty_twarzy in zip(ramki, punkty):
        # punkty twarzy leza w ramce, lewe oko na lewo od prawego, oczy nad ustami
        assert (punkty_twarzy[:, 0] > ramka[0]).all() and (punkty_twarzy[:, 0] < ramka[2]).all()
        assert (punkty_twarzy[:, 1] > ramka[1]).all() and (punkty_twarzy[:, 1] < ramka[3]).all()
        assert punkty_twarzy[0, 0] < punkty_twarzy[1, 0]
        assert punkty_twarzy[:2, 1].max() < punkty_twarzy[3:, 1].min()
    # max_num=1 zostawia jedna twarz
    assert silnik.det_model.detect(zdjecie, max_num=1, metric="default")[0].shape == (1, 5)
    # wektor cech tej samej osoby z dwoch wykryc jest taki sam
    wektor = silnik.compute_embedding([zdjecie])
    assert wektor.shape == (512,) and abs(np.linalg.norm(wektor) - 1) < 1e-4


# ---------- sledzenie twarzy ----------

# twarz zgubiona w jednym wykryciu (profil, ruch) dalej jest oddawana do rozmycia w przewidzianym
# miejscu, ale tylko przez max_lost_blur wykryc i tylko jak byla wykryta wiecej niz raz
@pytest.mark.skipif(not jest_insightface, reason="brak InsightFace")
def test_tracker_zgubiona_twarz():
    from chillicenzo.potoki.wideo.face_censor_engine import FaceTracker

    tracker = FaceTracker(max_lost=10, max_lost_blur=2)
    ramka = np.array([100, 100, 200, 220], np.float32)
    nic = np.empty((0, 4), np.float32)
    # wykryta tylko raz (np. falszywe wykrycie na nadruku): po zgubieniu od razu znika
    tracker.update(np.array([ramka]), [np.zeros((5, 2))])
    assert tracker.update(nic, []) == []
    assert tracker.predict_step() == []

    # wykryta dwa razy z rzedu: to juz prawdziwa twarz
    tracker = FaceTracker(max_lost=10, max_lost_blur=2)
    tracker.update(np.array([ramka]), [np.zeros((5, 2))])
    wynik = tracker.update(np.array([ramka]), [np.zeros((5, 2))])
    nr_toru = wynik[0][0]

    # pierwsze i drugie nieudane wykrycie: tor dalej jest (bez punktow twarzy)
    for _ in range(2):
        wynik = tracker.update(nic, [])
        assert [(tid, kps) for tid, _, kps in wynik] == [(nr_toru, None)]
        assert [tid for tid, _, _ in tracker.predict_step()] == [nr_toru]
    # trzecie: juz nie rozmazujemy, ale tracker jeszcze pamieta tor (moze go odnalezc)
    assert tracker.update(nic, []) == []
    assert tracker.predict_step() == []
    wynik = tracker.update(np.array([ramka]), [np.zeros((5, 2))])
    assert wynik[0][0] == nr_toru


# caly model twarzy z udawanym wykrywaniem: twarz wykryta na klatkach 0 i 2, na klatce 4 wykrywanie
# jej nie znajduje, a i tak jest rozmazana na klatkach 4-5
@pytest.mark.skipif(not jest_insightface, reason="brak InsightFace")
def test_zgubiona_twarz_rozmazana():
    from chillicenzo.potoki.wideo.face_censor_engine import FaceCensorEngine

    class UdawaneWykrywanie:
        def __init__(self):
            self.ile = 0

        def detect(self, klatka, max_num=0, metric="default"):
            self.ile += 1
            if self.ile <= 2:
                punkty = np.array([[[130, 140], [170, 140], [150, 160], [135, 185], [165, 185]]], np.float32)
                return np.array([[100, 100, 200, 220, 0.9]], np.float32), punkty
            return np.empty((0, 5), np.float32), None

    class UdawaneRozpoznawanie:
        def get_feat(self, twarze):
            return np.ones((len(twarze), 512), np.float32)

    # bez __init__, zeby nie wczytywac prawdziwych modeli
    silnik = FaceCensorEngine.__new__(FaceCensorEngine)
    silnik.detect_interval = 2
    silnik.similarity_threshold = 0.38
    silnik.reverify_interval = 30
    silnik.bob_lost_tolerance = 3
    silnik.bbox_padding = 0.25
    silnik.censor_policy = "except_bob"
    silnik.det_model = UdawaneWykrywanie()
    silnik.rec_model = UdawaneRozpoznawanie()
    silnik._streams = {}

    reporter = np.zeros(512, np.float32)  # nikt nie jest reporterem
    for nr in range(6):
        klatka = np.full((400, 400, 3), 200, np.uint8)
        klatka[100:220, 100:200] = np.random.randint(0, 255, (120, 100, 3))
        twarze_na_klatce = silnik.process_frame(klatka, reporter, stream_id="test", fps=30, apply_blur=True)
        assert len(twarze_na_klatce) == 1, nr
        assert twarze_na_klatce[0]["censor"]


# konfiguracja GPU (DirectML device_id) i liczby watkow CPU dla Whispera
def test_konfiguracja_gpu_i_watkow(monkeypatch):
    import sys
    import types

    # --- twarze: pobierz_id_karty i zrob_silnik ---
    monkeypatch.delenv("CHILLICENZO_GPU_ID", raising=False)
    monkeypatch.setattr(twarze, "KARTA_GRAFICZNA", 0)
    assert twarze.pobierz_id_karty() == 0
    monkeypatch.setenv("CHILLICENZO_GPU_ID", "1")
    assert twarze.pobierz_id_karty() == 1
    assert twarze.pobierz_id_karty(2) == 2

    wywolania_ort = []
    opcje_ort = []

    class UdaneOrt:
        class ExecutionMode:
            ORT_SEQUENTIAL = 0

        class SessionOptions:
            log_severity_level = 0
            enable_mem_pattern = True
            execution_mode = None

        @staticmethod
        def InferenceSession(model, sess_options=None, providers=None):
            wywolania_ort.append(providers)
            opcje_ort.append(sess_options)
            return types.SimpleNamespace(
                run=lambda *a, **k: None,
                get_providers=lambda: ["DmlExecutionProvider"],
            )

    monkeypatch.setitem(sys.modules, "onnxruntime", UdaneOrt)

    class UdanyModel:
        model_file = "dummy.onnx"
        input_size = (800, 448)

        def detect(self, klatka, *a, **kw):
            return np.empty((0, 5), np.float32), None

        def get_feat(self, imgs):
            return np.zeros((1, 512), np.float32)

    zapisane_gpu = []

    class UdanyFaceEngine:
        def __init__(self, gpu_device_id=0, detect_interval=2):
            zapisane_gpu.append(gpu_device_id)
            self.det_model = UdanyModel()
            self.rec_model = UdanyModel()

    monkeypatch.setitem(
        sys.modules,
        "chillicenzo.potoki.wideo.face_censor_engine",
        types.SimpleNamespace(FaceCensorEngine=UdanyFaceEngine),
    )

    twarze.zrob_silnik()
    twarze.zrob_silnik(gpu_id=2)
    assert zapisane_gpu == [1, 2]
    assert wywolania_ort[0][0] == ("DmlExecutionProvider", {"device_id": 1})
    assert wywolania_ort[1][0] == ("DmlExecutionProvider", {"device_id": 2})

    # --- tekst: DetektorTekstu.sesja_dla respektuje gpu_id oraz env ---
    wywolania_ort.clear()
    monkeypatch.setattr(tekst, "model_z_bajtami", lambda: b"onnx-bytes")
    det_env = tekst.DetektorTekstu(lambda: object())
    det_env.sesja_dla((640, 384))
    det_jawne = tekst.DetektorTekstu(lambda: object(), gpu_id=3)
    det_jawne.sesja_dla((640, 384))
    assert wywolania_ort[0][0] == ("DmlExecutionProvider", {"device_id": 1})
    assert wywolania_ort[1][0] == ("DmlExecutionProvider", {"device_id": 3})
    assert opcje_ort[0].enable_mem_pattern is False
    assert opcje_ort[0].execution_mode == UdaneOrt.ExecutionMode.ORT_SEQUENTIAL

    # --- automatyczny wybor dyskretnego GPU przez DXGI gdy brak env i KARTA_GRAFICZNA=None ---
    monkeypatch.delenv("CHILLICENZO_GPU_ID", raising=False)
    monkeypatch.setattr(twarze, "KARTA_GRAFICZNA", None)
    monkeypatch.setattr(twarze, "_WYKRYTE_GPU_DML", None)
    monkeypatch.setattr(twarze, "wykryj_najlepsze_gpu_dml", lambda: 1)
    assert twarze.pobierz_id_karty() == 1

    # --- glos: pobierz_watki_audio i zrob_silnik_audio ---
    monkeypatch.delenv("CHILLICENZO_WATKI_AUDIO", raising=False)
    monkeypatch.setattr(glos, "WATKI_WHISPERA", 4)
    assert glos.pobierz_watki_audio() == 4
    monkeypatch.setenv("CHILLICENZO_WATKI_AUDIO", "2")
    assert glos.pobierz_watki_audio() == 2
    assert glos.pobierz_watki_audio(6) == 6

    zapisane_watki = []

    class UdanyAudioEngine:
        def __init__(self, model_size="small", beam_size=5, temperature=0.0, cpu_threads=4):
            zapisane_watki.append(cpu_threads)
            self.whisper = object()
            self._pii = types.SimpleNamespace(nlp=object())

    monkeypatch.setattr(glos, "silnik_na_karcie", lambda cls: None)
    monkeypatch.setattr(glos, "silnik_vulkan", lambda *a, **k: None)
    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace())
    monkeypatch.setitem(
        sys.modules,
        "spacy",
        types.SimpleNamespace(util=types.SimpleNamespace(is_package=lambda name: True)),
    )
    monkeypatch.setitem(
        sys.modules,
        "chillicenzo.potoki.audio.audio_censor_engine",
        types.SimpleNamespace(AudioCensorEngine=UdanyAudioEngine),
    )

    glos.zrob_silnik_audio()
    glos.zrob_silnik_audio(watki=6)
    assert zapisane_watki == [2, 6]


# strumieniowe wykrywanie PII w chunkach z zakladka: encja na granicy 3.0 s oraz izolacja strumieni
def test_wykryj_w_kawalku_granica_i_izolacja():
    from chillicenzo.potoki.audio.audio_censor_engine import _StreamState

    class PustePII:
        def detect(self, words):
            return []

    class UdawanySilnik:
        def __init__(self):
            self._pii = PustePII()
            self._streams = {}
            self.wywolania = []

        def _get_state(self, stream_id):
            if stream_id not in self._streams:
                self._streams[stream_id] = _StreamState()
            return self._streams[stream_id]

        def reset_stream(self, stream_id):
            self._streams.pop(stream_id, None)

        def _transcribe_pcm(self, pcm, offset):
            koniec = offset + len(pcm) / glos.CZESTOTLIWOSC
            self.wywolania.append((round(offset, 2), round(koniec, 2)))
            # slowa rozlozone na granicy 3.0 s ("600" przed 3.0, "123 456" po 3.0)
            wszystkie = slowa("to 1.0 jest 1.2 numer 2.3 600 2.6 123 3.1 456 3.4 koniec 4.0")
            return [w for w in wszystkie if w.end > offset and w.start < koniec]

    silnik = UdawanySilnik()
    chunk = np.zeros(3 * glos.CZESTOTLIWOSC, dtype=np.float32)

    p0 = glos.wykryj_w_kawalku(silnik, chunk, 0.0, stream_id="s1", overlap_sec=0.75)
    p1 = glos.wykryj_w_kawalku(silnik, chunk, 3.0, stream_id="s1", overlap_sec=0.75)

    # drugi chunk dostal 0.75 s zakladki z pierwszego: [2.25, 6.0]
    assert silnik.wywolania == [(0.0, 3.0), (2.25, 6.0)]
    polaczone = glos.polacz_przedzialy(p0 + p1)
    assert len(polaczone) == 1
    assert polaczone[0]["start_sec"] == pytest.approx(2.3 - glos.MARGINES, abs=1e-4)  # razem ze slowem "numer"
    # w pierwszym kawalku numer konczy okno (reszta moze byc ucieta), wiec dostaje zapas na brzegu
    assert polaczone[0]["end_sec"] == pytest.approx(2.7 + reguly.ZAPAS_NA_BRZEGU + glos.MARGINES, abs=1e-4)
    # scalanie z obu chunkow nie podwaja licznika slow (slowo "numer" i 3 kawalki: 600, 123, 456)
    assert polaczone[0]["slowa"] == 4

    # drugi niezalezny stream_id zaczyna od 0.0 bez wplywu stanu "s1"
    p_s2 = glos.wykryj_w_kawalku(silnik, chunk, 0.0, stream_id="s2", overlap_sec=0.75)
    assert silnik.wywolania[-1] == (0.0, 3.0)
    assert len(p_s2) == 1
    silnik.reset_stream("s1")
    assert "s1" not in silnik._streams and "s2" in silnik._streams


# wynik mniejszy niz 1920: z tekstem potok liczy na 1920, zeby drobne napisy dalo sie wykryc
def test_rozmiar_potoku_przy_mniejszym_wyniku():
    from chillicenzo.potoki.wideo import tekst

    assert uruchom.BOK_TEKSTU == tekst.MAKS_BOK
    # bez tekstu: od razu rozmiar wyniku, koder juz nie skaluje
    assert uruchom.rozmiar_potoku(3840, 2160, (1280, 720), False) == (1280, 720, False)
    # z tekstem: 4K -> 1920x1080 w potoku, do 720p skaluje koder
    assert uruchom.rozmiar_potoku(3840, 2160, (1280, 720), True) == (1920, 1080, True)
    # wynik 1080p ma juz 1920 na dluzszym boku, wiec nic nie tracimy
    assert uruchom.rozmiar_potoku(3840, 2160, (1920, 1080), True) == (1920, 1080, False)
    # film 1080p -> 720p z tekstem: potok liczy oryginal
    assert uruchom.rozmiar_potoku(1920, 1080, (1280, 720), True) == (1920, 1080, True)
    # powiekszanie albo inne proporcje: jak dawniej, skaluje koder
    assert uruchom.rozmiar_potoku(1920, 1080, (3840, 2160), True) == (1920, 1080, True)
    assert uruchom.rozmiar_potoku(1080, 1920, (1280, 720), False) == (1080, 1920, True)


# data urodzenia: liczba obok nazwy miesiaca, razem z rokiem
def test_reguly_daty():
    znalezione = reguly.znajdz_daty(slowa("Urodziłem 0 się 1 14 2 maja 3 1984 4 roku 5 w 6 Bydgoszczy 7"))
    assert [(z["entity_type"], z["start_sec"], round(z["end_sec"], 1)) for z in znalezione] == [("DATA", 1.1, 5.1)]  # od konca poprzedniego slowa
    znalezione = reguly.znajdz_daty(slowa("born 0 on 1 May 2 14th, 3 1984 4 in 5"), "en")
    assert [(z["start_sec"], round(z["end_sec"], 1)) for z in znalezione] == [(1.1, 4.1)]
    # sama nazwa miesiaca to nie data
    assert reguly.znajdz_daty(slowa("w 0 maju 1 i 2 w 3 marca 4 było 5 ciepło 6")) == []
    assert reguly.znajdz_daty(slowa("you 0 may 1 go 2 now 3"), "en") == []


# podpowiedz za liczba, seria dokumentu i poczatek dyktowania
def test_reguly_numer_z_otoczeniem():
    # "kod pocztowy" dopiero za liczba (Whisper: "katpocztowa"): wyciszamy az do tego slowa
    znalezione = reguly.znajdz_liczby(slowa("w 0 Ice. 1 33-sta 2 ta 3 moja 4 katpocztowa. 5 dobra 6"))
    assert [(z["start_sec"], round(z["end_sec"], 1)) for z in znalezione] == [(2, 4.1)]
    # seria dokumentu (wielkie litery) idzie razem z numerem, od konca slowa "dowodu"
    znalezione = reguly.znajdz_liczby(slowa("numer 0 dowodu 1 ABC 2 255255. 3 Dokument 4"))
    assert [(z["start_sec"], round(z["end_sec"], 1)) for z in znalezione] == [(1.1, 3.1)]
    # po slowie "numer" ktos dyktuje, a Whisper lapie tylko koniec: wyciszamy od tego slowa
    znalezione = reguly.znajdz_liczby(slowa("mój 0 numer. 1 Ale 2 czekaj 3 00667. 3.4 no 5"))
    assert [(round(z["start_sec"], 1), round(z["end_sec"], 1)) for z in znalezione] == [(1.1, 3.5)]
    # podpowiedz za daleko (ponad 2,5 s): tylko sama liczba
    znalezione = reguly.znajdz_liczby(slowa("numer 0 telefonu 1 jeżeli 2 chcesz 3 zapłatę 4 222522862 5 Dziękuję 6"))
    assert [(z["start_sec"], round(z["end_sec"], 1)) for z in znalezione] == [(5, 5.1)]
    # imie po zwrocie wyciszamy razem z ostatnim slowem zwrotu
    imiona = reguly.znajdz_imiona(slowa("Mam 0 na 1 imię 2 Karol. 3 Dobra 4"))
    assert imiona[0]["start_sec"] == 2


# nowa twarz jest rozmazywana takze na klatkach sprzed pierwszego wykrycia (wjezdza w kadr)
def test_ramki_wstecz():
    from chillicenzo.potoki.wideo.twarze import RamkiWstecz

    wstecz = RamkiWstecz(fps=10, szerokosc=1000, wysokosc=600, sekundy=0.3)  # czekaja 3 klatki
    # obraz jedzie w dol o 30 px na klatke, w klatkach 0-2 nic nie wykryto
    for nr in range(3):
        assert wstecz.dodaj(nr, "m%d" % nr, [], (0.0, 30.0)) == []
    # klatka 3: twarz przy gornej krawedzi; klatka 0 wychodzi juz z ramka cofnieta o ruch kamery
    gotowe = wstecz.dodaj(3, "m3", [(7, (400, 0, 600, 200))], (0.0, 30.0))
    assert [(nr, dane) for nr, dane, _ in gotowe] == [(0, "m0")]
    (x1, y1, x2, y2), = gotowe[0][2]
    assert y1 == 0 and 110 <= y2 <= 140 and x1 <= 400 and x2 >= 600  # 200 - 3 * 30, z zapasem
    # ta sama twarz w nastepnej klatce nie jest juz nowa: klatka 1 ma tylko ramke dopisana wczesniej
    gotowe = wstecz.dodaj(4, "m4", [(7, (400, 30, 600, 230))], (0.0, 30.0))
    assert gotowe[0][0] == 1 and len(gotowe[0][2]) == 1
    # koniec filmu oddaje reszte po kolei; klatki z wykryciem maja swoja ramke bez zmian
    reszta = wstecz.zakoncz()
    assert [nr for nr, _, _ in reszta] == [2, 3, 4]
    assert reszta[1][2] == [(400, 0, 600, 200)] and reszta[2][2] == [(400, 30, 600, 230)]
    assert wstecz.zakoncz() == []
    # twarz, ktora przed wykryciem byla calkiem poza kadrem, nie dodaje pustych ramek
    wstecz = RamkiWstecz(fps=10, szerokosc=1000, wysokosc=600, sekundy=0.3)
    wstecz.dodaj(0, "m0", [], (0.0, 0.0))
    gotowe = wstecz.dodaj(1, "m1", [(1, (900, 300, 1000, 400))], (-400.0, 0.0)) + wstecz.zakoncz()
    assert gotowe[0][2] == []


# reporter rozpoznany dopiero przy kolejnym wykryciu: jego ramki znikaja z klatek, ktore jeszcze czekaja
# (takze te dopisane wstecz), ramki innych osob zostaja, a klatek juz oddanych nie ruszamy
def test_ramki_wstecz_odkrycie_reportera():
    from chillicenzo.potoki.wideo.twarze import RamkiWstecz

    wstecz = RamkiWstecz(fps=10, szerokosc=1000, wysokosc=600, sekundy=0.3)  # czekaja 3 klatki
    obcy = (5, (100, 100, 200, 200))
    assert wstecz.dodaj(0, "m0", [obcy], (0.0, 0.0)) == []
    # klatki 1-3: reporter (tor 7) jeszcze nierozpoznany, wiec zamazany; klatka 0 wychodzi z ramka wstecz
    gotowe = []
    for nr in (1, 2, 3):
        gotowe += wstecz.dodaj(nr, "m%d" % nr, [obcy, (7, (500, 100, 600, 200))], (0.0, 0.0))
    assert [nr for nr, _, _ in gotowe] == [0] and len(gotowe[0][2]) == 2
    assert wstecz.oddane_tory == {5, 7}
    # klatka 4: rozpoznany, zdejmujemy mu ramki z trzech czekajacych klatek
    assert wstecz.odkryj(7) == 3
    assert wstecz.odkryj(7) == 0
    gotowe = wstecz.dodaj(4, "m4", [obcy], (0.0, 0.0)) + wstecz.zakoncz()
    assert [nr for nr, _, _ in gotowe] == [1, 2, 3, 4]
    assert all(ramki == [(100, 100, 200, 200)] for _, _, ramki in gotowe)

    # reporter rozpoznany, zanim wyszla jakakolwiek klatka z jego ramka: nie liczy sie do rozmazanych twarzy
    wstecz = RamkiWstecz(fps=10, szerokosc=1000, wysokosc=600, sekundy=0.3)
    wstecz.dodaj(0, "m0", [], (0.0, 0.0))
    wstecz.dodaj(1, "m1", [(7, (500, 100, 600, 200))], (0.0, 0.0))
    assert wstecz.odkryj(7) == 2  # klatka 1 i ramka dopisana wstecz w klatce 0
    assert all(ramki == [] for _, _, ramki in wstecz.zakoncz())
    assert wstecz.oddane_tory == set()


# proces twarzy w brokerze: twarz zamazana w dwoch klatkach, w trzeciej rozpoznana jako reporter
# -> wszystkie trzy klatki wychodza bez ramek
def test_pracownik_odkrywa_reportera_wstecz():
    import types
    from chillicenzo.potoki.broker import pracownik, wspolne

    class Silnik:
        def __init__(self):
            self.nr = 0

        def process_frame(self, klatka, wektor, **opcje):
            self.nr += 1
            rozpoznany = self.nr >= 3
            return [{"track_id": 7, "bbox": [100, 80, 160, 140], "censor": not rozpoznany, "is_target": rozpoznany},
                    {"track_id": 8, "bbox": [10, 10, 40, 40], "censor": True, "is_target": False}]

        def reset_stream(self, strumien):
            pass

    class Polaczenie:
        def klatka_yuv(self, miejsce):
            return np.zeros((240 * 3 // 2, 320), np.uint8)

    proces = pracownik.Twarze(types.SimpleNamespace(fps=10.0, atrapy="tak", gpu_id=None, zdjecie=None), 320, 240)
    proces.silnik = Silnik()
    wyniki = []
    for nr in range(3):
        wyniki += proces.przetworz(Polaczenie(), nr, nr)
    reszta, rozmazane = proces.dokoncz()
    wyniki += reszta
    assert [w.nr for w in wyniki] == [0, 1, 2]
    for wynik in wyniki:
        assert wynik.rodzaj == wspolne.WIAD_WYNIK and wynik.ile_ramek == 1
        assert (wynik.ramki[0].x, wynik.ramki[0].y) == (10, 10)  # zostala tylko obca osoba
    assert rozmazane == 1 and proces.odkryte_klatki == 2


# krotka przerwa miedzy dwoma wyciszeniami tez jest wyciszana (seria danych osobowych)
def test_polacz_serie():
    a = {"entity_type": "ADDRESS", "start_sec": 60.0, "end_sec": 64.4, "slowa": 3}
    b = {"entity_type": "ADDRESS", "start_sec": 66.6, "end_sec": 70.0, "slowa": 2}
    c = {"entity_type": "PERSON", "start_sec": 80.0, "end_sec": 81.0, "slowa": 1}
    # zwykle laczenie zostawia przerwe
    assert len(glos.polacz_przedzialy([a, b, c])) == 3
    serie = glos.polacz_serie([c, b, a])
    assert [(p["start_sec"], p["end_sec"], p["slowa"]) for p in serie] == [(60.0, 70.0, 5), (80.0, 81.0, 1)]
    # ten sam przedzial z dwoch kawalkow (zakladka) nie podwaja slow
    assert glos.polacz_serie([a, dict(a)])[0]["slowa"] == 3
    # dane wejsciowe zostaja bez zmian
    assert a["end_sec"] == 64.4


# reporter, ktorego pierwsze porownanie sie nie udalo, jest sprawdzany przy kazdym wykryciu (a nie po 30 klatkach)
def test_reporter_sprawdzany_ponownie_od_razu():
    from chillicenzo.potoki.wideo.face_censor_engine import FaceCensorEngine

    punkty = np.array([[[130, 140], [170, 140], [150, 160], [135, 185], [165, 185]]], np.float32)
    reporter = np.zeros(512, np.float32)
    reporter[0] = 1.0
    obcy = np.zeros(512, np.float32)
    obcy[1] = 1.0

    class Wykrywanie:
        def detect(self, klatka, max_num=0, metric="default"):
            return np.array([[100, 100, 200, 220, 0.9]], np.float32), punkty

    class Rozpoznawanie:
        def __init__(self, wektory):
            self.wektory = list(wektory)  # co zwracaja kolejne porownania (ostatni juz zawsze)
            self.ile = 0

        def get_feat(self, twarze):
            self.ile += 1
            wektor = self.wektory.pop(0) if len(self.wektory) > 1 else self.wektory[0]
            return np.tile(wektor, (len(twarze), 1))

    def silnik_z(wektory):
        silnik = FaceCensorEngine.__new__(FaceCensorEngine)
        silnik.detect_interval = 2
        silnik.similarity_threshold = 0.38
        silnik.reverify_interval = 30
        silnik.bob_lost_tolerance = 3
        silnik.bbox_padding = 0.25
        silnik.censor_policy = "except_bob"
        silnik.det_model = Wykrywanie()
        silnik.rec_model = Rozpoznawanie(wektory)
        silnik._streams = {}
        return silnik

    def przebieg(silnik, wektor, klatek):
        klatka = np.full((400, 400, 3), 200, np.uint8)
        return [silnik.process_frame(klatka, wektor, stream_id="t", fps=30)[0]["censor"] for _ in range(klatek)]

    # pierwsze porownanie nieudane (np. twarz w ruchu), drugie udane: zakryte tylko klatki 0-1
    silnik = silnik_z([obcy, reporter])
    assert przebieg(silnik, reporter, 12) == [True, True] + [False] * 10
    # rozpoznany reporter jest juz sprawdzany rzadko (co 30 klatek), a nie przy kazdym wykryciu
    assert silnik.rec_model.ile == 2
    # obca osoba: sprawdzana przy kazdym wykryciu (co 2 klatki) i caly czas zakryta
    silnik = silnik_z([obcy])
    assert przebieg(silnik, reporter, 12) == [True] * 12
    assert silnik.rec_model.ile == 6
    # bez zdjec reportera nie sprawdzamy czesciej niz dawniej
    silnik = silnik_z([obcy])
    assert przebieg(silnik, np.zeros(512, np.float32), 12) == [True] * 12
    assert silnik.rec_model.ile == 1
