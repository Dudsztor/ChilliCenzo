# tekst w kadrze i tablice rejestracyjne (WF-09)
# wykrywanie przez RapidOCR (model PP-OCRv4): najpierw szukamy miejsc, ktore wygladaja na tekst,
# potem probujemy je odczytac i zostawiamy tylko te, gdzie naprawde sa litery albo cyfry
# (sam detektor bierze za tekst np. toster, garnek albo wlosy)
# wyjatek: kilka linijek jedna pod druga (kartka, ekran) rozmazujemy w calosci bez odczytu,
# bo odczyt drobnego, pochylonego albo odwroconego druku czesto sie nie udaje (lepiej rozmazac za duzo)
# wykrywamy co kilka klatek w osobnych watkach, a ramki trzymamy chwile przed i po wykryciu,
# zeby rozmycie nie mrugalo (WF-10)

import logging
import os
import re
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

from chillicenzo.potoki.wideo.twarze import BLOKADA_KARTY, BrakDetektora, pobierz_id_karty

log = logging.getLogger(__name__)

# co ktora klatke szukamy tekstu (wykrywanie w 1080p trwa ok. 45 ms i zajmuje karte, na ktorej licza tez twarze)
# 8 zamiast 3: ramki i tak trzymamy przed i po wykryciu (patrz TekstWTle), a co 5 i co 6 klatek
# rozmazany tekst wychodzil podobny (ok. 96%); co 5 klatek caly film 1080p liczyl sie 37 s, co 8 ok. 31 s (41 s filmu)
CO_ILE_KLATEK = 8
# ile klatek po ostatnim wykryciu jeszcze rozmazujemy dane miejsce
# 12 zamiast 6: kartka w ruchu miedzy wykryciami (na filmie z kartkami 95,6% -> 96,5%, a 18 nic juz nie dawalo)
PAMIEC_KLATEK = 12
# o ile powiekszamy ramke z kazdej strony (czesc wysokosci napisu)
ZAPAS = 0.3
# od jakiej pewnosci uznajemy, ze to tekst (0-1)
# 0.3 zamiast 0.5: na filmie z kartkami 84% zamiast 79% linijek, ale wiecej ramek do odczytu
# (wybrane swiadomie: prywatnosc wazniejsza)
PROG_PEWNOSCI = 0.3
# od jakiej pewnosci odczytu uznajemy, ze w ramce naprawde jest napis (prawdziwe napisy maja ok. 0.9)
PROG_ODCZYTU = 0.5
# z linijki czytamy najwyzej tyle wysokosci w poziomie (ok. 10 znakow)
MAKS_DLUGOSC_ODCZYTU = 8
# ile liter/cyfr musi byc odczytanych (pojedynczy znak to zwykle przypadkowy ksztalt)
MIN_ZNAKOW = 2
# najdluzszy bok obrazu do wykrywania: wieksze klatki zmniejszamy, mniejszych nie powiekszamy
# (powiekszanie 576p, jak robi RapidOCR, dawalo 5 razy wiecej falszywych ramek i bylo wolniejsze)
# 1920 zamiast 1280: drobny druk na kartkach po zmniejszeniu do 1280 znikal (na filmie z kartkami
# czytelny tekst rozmazany na ok. 90% powierzchni, teraz ok. 98%); 1080p idzie w pelnej rozdzielczosci
MAKS_BOK = 1920
# najdluzszy bok obrazu podawanego samemu modelowi wykrywania (odczyt liter dalej idzie z kopii MAKS_BOK)
# mniejszy = szybsze wykrywanie, ale drobny druk moze zniknac; zmienna CHILLICENZO_TEKST_BOK nadpisuje
BOK_WYKRYWANIA = min(MAKS_BOK, int(os.environ.get("CHILLICENZO_TEKST_BOK") or MAKS_BOK))
# ile klatek najwyzej czeka w kolejce na wynik wykrywania tekstu
MAKS_KOLEJKA = 3 * CO_ILE_KLATEK + 2
# tryb na zywo: ile wykryc moze naraz czekac na wynik; jak wiecej, kolejne wykrywanie pomijamy i bierzemy
# ramki z poprzedniego (przesuniete za ruchem obrazu), zeby opoznienie nie roslo przy wolnym wykrywaniu
# (np. 4K albo duzo tekstu: w 1080p wykrywanie zajmuje ok. 177 ms z 267 ms, ktore ma na 8 klatek)
MAKS_ZALEGLYCH_WYKRYC = 2
# ramka uznana za "te sama" co w poprzednim wykrywaniu, jak pokrywa sie przynajmniej w tyle (IoU)
PROG_TEJ_SAMEJ = 0.5
# albo jak ma podobny rozmiar (najwyzej tyle razy wieksza/mniejsza) i przesunela sie o mniej niz wysokosc
PODOBNY_ROZMIAR = 1.3
# co ile wykryc czytamy jeszcze raz ramke, ktora sie nie ruszyla (ok. 1 s filmu)
ODSWIEZANIE_ODCZYTU = 10
# a ramke uznana za "nie napis" co tyle wykryc (np. kartka, ktora byla rozmazana w ruchu, a teraz stoi)
ODSWIEZANIE_NIE_NAPISU = 4
# od ilu linijek jedna pod druga uznajemy, ze to kartka/ekran z tekstem (rozmazujemy bez odczytu)
MIN_LINIJEK = 3
# linijka = ramka co najmniej tyle razy szersza niz wysoka
MIN_PROPORCJA = 2
# najwieksza przerwa miedzy linijkami w bloku (czesc wysokosci linijki)
ODSTEP_LINIJEK = 1.5

# --- sledzenie ramek miedzy wykryciami (szybki ruch kamery) ---
# tekst szukamy co CO_ILE_KLATEK klatek, a przy szybkim ruchu kamery napis (np. tablica) w tym czasie
# przejezdza przez pol kadru i wychodzil poza ramke z wykrycia; dlatego mierzymy ruch calego obrazu
# miedzy kazdymi dwiema klatkami i przesuwamy ramki z wykryc razem z nim
# dluzszy bok pomniejszonej jasnosci do mierzenia ruchu (4K -> 480x270, ok. 2 ms na klatke)
BOK_RUCHU = 480
# ponizej tej pewnosci pomiar ruchu uznajemy za zly (np. obraz rozmazany ruchem) i bierzemy poprzedni
PROG_RUCHU = 0.05
# dodatkowy zapas ramki: czesc przesuniecia od wykrycia (kamera to nie tylko przesuw: obrot, zoom, glebia)
ZAPAS_PRZESUNIECIA = 0.15
MAKS_ZAPAS_WYSOKOSCI = 4
# i czesc predkosci kamery w tej klatce (rozmycie ruchem, niedokladny pomiar)
ZAPAS_PREDKOSCI = 0.5
# napis z wykrycia przed klatka i po niej uznajemy za ten sam, jak ma podobny rozmiar i jest najwyzej
# tyle wysokosci od siebie; wtedy rozmazujemy tez cala droge miedzy nimi (napis ruszajacy sie sam, np. auto)
ODLEGLOSC_PARY = 4


# ruch obrazu miedzy kolejnymi klatkami (przesuniecie tresci w pikselach pelnej klatki)
class RuchKamery:
    def __init__(self, bok=BOK_RUCHU):
        self.bok = bok
        self.poprzednia = None
        self.okno = None
        self.ostatni = (0.0, 0.0)

    # jasnosc = obraz w odcieniach szarosci (np. plaszczyzna Y z yuv420p), zwraca (dx, dy, czy_pewny)
    def zmierz(self, jasnosc):
        wys, szer = jasnosc.shape[:2]
        krok = max(1, round(max(wys, szer) / self.bok))
        # co krok-ty piksel zamiast skalowania: ok. 0,3 ms zamiast kilku, a do mierzenia przesuwu wystarcza
        mala = np.ascontiguousarray(jasnosc[::krok, ::krok]).astype(np.float32)
        poprzednia, self.poprzednia = self.poprzednia, mala
        if poprzednia is None or poprzednia.shape != mala.shape:
            return 0.0, 0.0, True
        if self.okno is None or self.okno.shape != mala.shape:
            self.okno = cv2.createHanningWindow((mala.shape[1], mala.shape[0]), cv2.CV_32F)
        (dx, dy), pewnosc = cv2.phaseCorrelate(poprzednia, mala, self.okno)
        if pewnosc < PROG_RUCHU:
            # niepewny pomiar: kamera zwykle jedzie dalej tak samo
            return self.ostatni[0], self.ostatni[1], False
        self.ostatni = (dx * krok, dy * krok)
        return self.ostatni[0], self.ostatni[1], True


# czy ramka b lezy cala w ramce a
def zawiera(a, b):
    return a[0] <= b[0] and a[1] <= b[1] and a[2] >= b[2] and a[3] >= b[3]


# bez powtorek i bez ramek lezacych w calosci w innych (wiadomosc do cenzora miesci MAKS_RAMEK ramek,
# a jak ich jest wiecej, laczymy sasiednie, patrz polacz_ramki)
def uprosc_ramki(ramki):
    unikalne = []
    for r in ramki:
        if r not in unikalne:
            unikalne.append(r)
    return [r for i, r in enumerate(unikalne)
            if not any(j != i and zawiera(inna, r) for j, inna in enumerate(unikalne))]


# gdzie liczymy odczyt (rozpoznawanie liter w znalezionych ramkach): "cpu" albo "karta"
# zmienna CHILLICENZO_ODCZYT_TEKSTU nadpisuje
# karta: w pelnym potoku 1080p sam odczyt trwa tyle samo (czeka na karte, ktora zajmuje wykrywanie tekstu),
# ale procesor jest mniej zajety, wiec twarze licza sie ok. 20 zamiast 25 ms na klatke (caly film 64-65 s
# zamiast ok. 67 s); odczytane napisy te same co na procesorze
ODCZYT_TEKSTU = os.environ.get("CHILLICENZO_ODCZYT_TEKSTU", "karta")
# odczyt na karcie: DirectML przelicza model przy kazdym nowym rozmiarze wejscia, wiec dajemy mu tylko
# kilka stalych: szerokosc zawsze MAKS_DLUGOSC_ODCZYTU wysokosci (wycinki i tak tak przycinamy),
# i zawsze jeden wycinek naraz: na DirectML porcja 1 to ok. 8,5 ms, a porcja 2 juz ok. 55 ms (RTX 3060)
WYSOKOSC_ODCZYTU = 48


# model odczytu RapidOCR na karcie, podstawiany za jego sesje na procesorze (reszta RapidOCR bez zmian)
class OdczytNaKarcie:
    def __init__(self, sesja_cpu, gpu_id=None):
        import onnxruntime as ort
        import rapidocr_onnxruntime

        self.sesja_cpu = sesja_cpu
        self.szerokosc = WYSOKOSC_ODCZYTU * MAKS_DLUGOSC_ODCZYTU
        sciezka = Path(rapidocr_onnxruntime.__file__).parent / "models" / "ch_PP-OCRv4_rec_infer.onnx"
        opcje = ort.SessionOptions()
        opcje.log_severity_level = 3
        opcje.enable_mem_pattern = False
        opcje.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self.sesja = ort.InferenceSession(
            str(sciezka), sess_options=opcje,
            providers=[("DmlExecutionProvider", {"device_id": pobierz_id_karty(gpu_id)}), "CPUExecutionProvider"],
        )
        self.wejscie = self.sesja.get_inputs()[0].name
        # rozgrzanie (kompilacja modelu na karcie)
        self.licz(np.zeros((1, 3, WYSOKOSC_ODCZYTU, self.szerokosc), np.float32))

    def licz(self, wycinek):
        with BLOKADA_KARTY:
            return self.sesja.run(None, {self.wejscie: wycinek})[0]

    # tak jak sesja RapidOCR: porcja (n, 3, 48, szer) -> [wynik (n, ...)]
    def __call__(self, porcja):
        n, _, wys, szer = porcja.shape
        if wys != WYSOKOSC_ODCZYTU or szer > self.szerokosc:
            return self.sesja_cpu(porcja)  # nietypowy rozmiar: lepiej procesor niz nowa kompilacja na karcie
        # dopelnienie zerami: tak samo dopelnia RapidOCR (0 = szary po normalizacji)
        pelna = np.zeros((1, 3, WYSOKOSC_ODCZYTU, self.szerokosc), np.float32)
        wyniki = []
        for i in range(n):
            pelna[0, :, :, :szer] = porcja[i]
            wyniki.append(self.licz(pelna))
        return [np.concatenate(wyniki)]


# wczytanie modelu (jest w paczce rapidocr_onnxruntime, nic sie nie pobiera)
def zrob_detektor_tekstu(gpu_id=None, odczyt=None):
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        raise BrakDetektora("Brak biblioteki RapidOCR. Zainstaluj ją według README (sekcja Instalacja).")

    def utworz():
        # rapidocr 1.4+ przyjmuje det_use_dml/rec_use_dml/use_cls; starszy 1.2.x (np. na Pythonie 3.14) ma use_angle_cls
        try:
            return RapidOCR(det_use_dml=False, rec_use_dml=False, use_cls=False)
        except KeyError:
            return RapidOCR(use_angle_cls=False)

    # wykrywanie liczymy na karcie graficznej we wlasnych sesjach (DetektorTekstu.sesja_dla),
    # wiec sesja wykrywania z RapidOCR jest na procesorze i nieuzywana (bierzemy z niej tylko obrobke wyniku)
    # odczyt na procesorze: dla 1-2 malych wycinkow jest tak samo szybki, a nie zajmuje karty
    # (na karcie kazdy wycinek o innej szerokosci to nowe przeliczanie modelu przez DirectML)
    # odczyt="karta": stale rozmiary wejscia (OdczytNaKarcie), bo w pelnym potoku procesor jest zajety
    # i odczyt na nim trwal 2-4 razy dluzej niz sam
    detektor = DetektorTekstu(utworz, gpu_id=gpu_id)
    if (odczyt or os.environ.get("CHILLICENZO_ODCZYT_TEKSTU", ODCZYT_TEKSTU)) == "karta":
        odczyt_fn = getattr(detektor.ocr, "text_rec", None)
        if odczyt_fn is not None and hasattr(odczyt_fn, "session"):
            odczyt_fn.session = OdczytNaKarcie(odczyt_fn.session, gpu_id=gpu_id)
            log.info("Odczyt tekstu: karta graficzna")
    return detektor


# model wykrywania z RapidOCR, ktory przyjmuje zwykla klatke (bajty 0-255, wiersze x kolumny x BGR)
# zamiana na liczby, normalizacja i przestawienie osi dzieje sie na karcie,
# a nie w numpy/OpenCV na procesorze: dla 1920x1088 to bylo ok. 14 ms (pod obciazeniem ok. 28 ms)
# i 4 razy wiecej danych do przeslania na karte (liczby float zamiast bajtow), wynik jest ten sam
def model_z_bajtami():
    import onnx
    import rapidocr_onnxruntime
    from onnx import TensorProto, helper

    folder_modeli = Path(rapidocr_onnxruntime.__file__).parent / "models"
    sciezka = folder_modeli / "ch_PP-OCRv4_det_infer.onnx"
    jest_v4 = sciezka.exists()
    if not jest_v4:
        sciezka = folder_modeli / "ch_PP-OCRv3_det_infer.onnx"
    model = onnx.load(str(sciezka))
    graf = model.graph
    stare_wejscie = graf.input[0].name
    graf.input.remove(graf.input[0])
    graf.input.insert(0, helper.make_tensor_value_info("obraz", TensorProto.UINT8, [1, "wys", "szer", 3]))
    if jest_v4:
        skala = helper.make_tensor("skala_obrazu", TensorProto.FLOAT, [], [1 / 127.5])
        przesuniecie = helper.make_tensor("jeden", TensorProto.FLOAT, [], [1.0])
    else:
        # PP-OCRv3 (rapidocr 1.2.x): (x / 255 - mean) / std
        mean = [0.485, 0.456, 0.406]
        std = [0.229, 0.224, 0.225]
        skala = helper.make_tensor(
            "skala_obrazu", TensorProto.FLOAT, [1, 3, 1, 1], [1.0 / (255.0 * s) for s in std]
        )
        przesuniecie = helper.make_tensor(
            "jeden", TensorProto.FLOAT, [1, 3, 1, 1], [m / s for m, s in zip(mean, std)]
        )
    graf.initializer.extend([skala, przesuniecie])
    nowe = [
        helper.make_node("Cast", ["obraz"], ["obraz_liczby"], to=TensorProto.FLOAT),
        helper.make_node("Transpose", ["obraz_liczby"], ["obraz_nchw"], perm=[0, 3, 1, 2]),
        helper.make_node("Mul", ["obraz_nchw", "skala_obrazu"], ["obraz_razy"]),
        helper.make_node("Sub", ["obraz_razy", "jeden"], [stare_wejscie]),
    ]
    for i, wezel in enumerate(nowe):
        graf.node.insert(i, wezel)
    return model.SerializeToString()


# nakladka na RapidOCR: te same modele, ale wykrywanie we wlasnych sesjach na karcie
# osobna sesja wykrywania dla kazdego rozmiaru obrazu: model na DirectML, ktory dostal obrazy roznych
# rozmiarow (np. po filmie 1080p film 576p), zostawal na stale ok. 2,5 razy wolniejszy (88 -> 35 kl/s)
class DetektorTekstu:
    # zrob_ocr = funkcja tworzaca RapidOCR (odczyt i obrobka wyniku wykrywania)
    def __init__(self, zrob_ocr, gpu_id=None):
        self.ocr = zrob_ocr()
        self.gpu_id = gpu_id
        self.model = None  # model wykrywania z wejsciem w bajtach (robiony przy pierwszym uzyciu)
        self.sesje = {}  # (szer, wys) -> sesja wykrywania na karcie

    # sesja wykrywania dla danego rozmiaru obrazu
    def sesja_dla(self, rozmiar):
        if rozmiar not in self.sesje:
            import onnxruntime as ort

            if self.model is None:
                self.model = model_z_bajtami()
            opcje = ort.SessionOptions()
            opcje.log_severity_level = 3
            opcje.enable_mem_pattern = False
            opcje.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            device_id = pobierz_id_karty(self.gpu_id)
            sesja = ort.InferenceSession(
                self.model, sess_options=opcje,
                providers=[("DmlExecutionProvider", {"device_id": device_id}), "CPUExecutionProvider"],
            )
            if not self.sesje and hasattr(sesja, "get_providers"):
                dostawcy = sesja.get_providers()
                log.info("Tekst ONNX Runtime: %s (gpu=%d)", dostawcy[0] if dostawcy else "?", device_id)
            self.sesje[rozmiar] = sesja
        return self.sesje[rozmiar]

    # miejsca, ktore wygladaja na tekst: lista rogow (4 punkty, ramka moze byc pochylona)
    # klatke wieksza niz MAKS_BOK zmniejszamy (zwykle dostajemy juz gotowa kopie, patrz kopia_do_tekstu)
    def znajdz(self, klatka):
        wys, szer = klatka.shape[:2]
        # model wymaga wymiarow podzielnych przez 32
        skala = min(1.0, BOK_WYKRYWANIA / max(wys, szer))
        nowa_szer = max(32, round(szer * skala / 32) * 32)
        nowa_wys = max(32, round(wys * skala / 32) * 32)
        obraz = klatka
        if (nowa_szer, nowa_wys) != (szer, wys):
            obraz = cv2.resize(klatka, (nowa_szer, nowa_wys), interpolation=cv2.INTER_LINEAR)
        obraz = np.ascontiguousarray(obraz)[np.newaxis]

        sesja = self.sesja_dla((nowa_szer, nowa_wys))
        # na karcie tylko jeden model naraz (patrz twarze.py)
        with BLOKADA_KARTY:
            mapa = sesja.run(None, {"obraz": obraz})[0]
        wykrywanie = getattr(self.ocr, "text_det", None) or self.ocr.text_detector
        wykrywanie.postprocess_op.box_thresh = PROG_PEWNOSCI
        # wyniki od razu przeliczone na wymiary oryginalnej klatki
        if hasattr(self.ocr, "text_det"):
            ramki, _ = wykrywanie.postprocess_op(mapa, (wys, szer))
        else:
            ramki = wykrywanie.postprocess_op(
                mapa, np.array([[wys, szer, 1.0, 1.0]], dtype=np.float32)
            )[0]["points"]
        ramki = wykrywanie.filter_tag_det_res(ramki, (wys, szer))
        return list(ramki)

    # odczyt tekstu z podanych miejsc: lista (tekst, pewnosc)
    # obroc = czytamy wycinki obrocone o 180 stopni (kartka trzymana do gory nogami)
    def odczytaj(self, klatka, lista_rogow, obroc=False):
        if not lista_rogow:
            return []
        wycinki = self.ocr.get_crop_img_list(klatka, np.array(lista_rogow, dtype=np.float32))
        if obroc:
            wycinki = [cv2.rotate(wycinek, cv2.ROTATE_180) for wycinek in wycinki]
        # z dlugiej linijki czytamy tylko poczatek: do decyzji (napis / nie napis) wystarczy kilka znakow,
        # a czas odczytu rosnie z dlugoscia linijki
        wycinki = [w[:, :max(1, MAKS_DLUGOSC_ODCZYTU * w.shape[0])] for w in wycinki]
        odczyt_fn = getattr(self.ocr, "text_rec", None) or self.ocr.text_recognizer
        odczyty, _ = odczyt_fn(wycinki)
        return [(odczyt[0], odczyt[1]) for odczyt in odczyty]


# czy odczytany tekst to prawdziwy napis
def czy_napis(tekst, pewnosc):
    # liczymy tylko litery lacinskie (z polskimi) i cyfry, bo model czyta tez znaki chinskie
    znaki = re.findall(r"[0-9A-Za-ząęółśżźćńĄĘÓŁŚŻŹĆŃ]", tekst)
    return len(znaki) >= MIN_ZNAKOW and pewnosc >= PROG_ODCZYTU


# prostokat [x1, y1, x2, y2] obejmujacy 4 rogi
def na_prostokat(rogi):
    rogi = np.array(rogi)
    x1, y1 = rogi.min(axis=0)
    x2, y2 = rogi.max(axis=0)
    return [max(0, int(x1)), max(0, int(y1)), int(x2), int(y2)]


# jaka czesc dwoch prostokatow sie pokrywa (IoU, 0-1)
def pokrycie(a, b):
    szer = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    wys = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    wspolne = szer * wys
    razem = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - wspolne
    if razem <= 0:
        return 0.0
    return wspolne / razem


# czy prostokat wyglada jak linijka tekstu (szeroki i niski)
def czy_linijka(p):
    wys = p[3] - p[1]
    return wys > 0 and p[2] - p[0] >= MIN_PROPORCJA * wys


# czy dwie linijki sa obok siebie jak na kartce: jedna pod druga albo dalszy ciag tej samej linijki
def sasiednie(a, b):
    wys_a = a[3] - a[1]
    wys_b = b[3] - b[1]
    if max(wys_a, wys_b) > 2 * min(wys_a, wys_b):
        return False  # bardzo rozne wielkosci liter
    wys = max(wys_a, wys_b)
    przerwa_y = max(a[1], b[1]) - min(a[3], b[3])  # ujemna = zachodza na siebie w pionie
    przerwa_x = max(a[0], b[0]) - min(a[2], b[2])
    # jedna pod druga
    if przerwa_x < 0 and przerwa_y <= ODSTEP_LINIJEK * wys:
        return True
    # ta sama linijka podzielona na kawalki
    return przerwa_y < -wys / 2 and przerwa_x <= 2 * wys


# bloki tekstu (kartka, ekran): grupy co najmniej MIN_LINIJEK linijek lezacych obok siebie
# zwraca liste grup (numery prostokatow)
def znajdz_bloki(prostokaty):
    linijki = [i for i, p in enumerate(prostokaty) if czy_linijka(p)]
    grupa = {i: i for i in linijki}

    def szef(i):
        while grupa[i] != i:
            i = grupa[i]
        return i

    for a in linijki:
        for b in linijki:
            if a < b and sasiednie(prostokaty[a], prostokaty[b]):
                grupa[szef(a)] = szef(b)
    grupy = {}
    for i in linijki:
        grupy.setdefault(szef(i), []).append(i)
    return [g for g in grupy.values() if len(g) >= MIN_LINIJEK]


# prostokat obejmujacy caly blok (zakrywa tez linijki, ktorych detektor nie znalazl)
def obrys(prostokaty):
    return [min(p[0] for p in prostokaty), min(p[1] for p in prostokaty),
            max(p[2] for p in prostokaty), max(p[3] for p in prostokaty)]


# czy to ta sama ramka co w poprzednim wykrywaniu
# kamera z reki ciagle sie rusza, a male ramki przesuniete o kilka pikseli maja juz male IoU,
# wiec za te sama uznajemy tez ramke podobnej wielkosci przesunieta najwyzej o wysokosc napisu
def ta_sama(a, b):
    if pokrycie(a, b) >= PROG_TEJ_SAMEJ:
        return True
    szer_a, wys_a = a[2] - a[0], a[3] - a[1]
    szer_b, wys_b = b[2] - b[0], b[3] - b[1]
    if min(szer_a, szer_b) <= 0 or min(wys_a, wys_b) <= 0:
        return False
    if max(szer_a, szer_b) > PODOBNY_ROZMIAR * min(szer_a, szer_b):
        return False
    if max(wys_a, wys_b) > PODOBNY_ROZMIAR * min(wys_a, wys_b):
        return False
    dx = abs((a[0] + a[2]) - (b[0] + b[2])) / 2
    dy = abs((a[1] + a[3]) - (b[1] + b[3])) / 2
    return dx <= max(wys_a, wys_b) and dy <= max(wys_a, wys_b)


# pamiec odczytow: napis zwykle stoi w miejscu przez wiele klatek, wiec nie czytamy go za kazdym razem,
# tylko bierzemy decyzje (napis / nie napis) z poprzedniego wykrywania; ramki nowe albo przesuniete
# czytamy zawsze, a te same co jakis czas jeszcze raz (ODSWIEZANIE_ODCZYTU)
class PamiecOdczytow:
    def __init__(self):
        self.ramki = []  # [prostokat, czy napis, nr wykrycia, w ktorym ramka byla czytana]
        self.nr_wykrycia = 0

    # decyzja z pamieci albo None, jak ramke trzeba przeczytac
    def sprawdz(self, prostokat):
        for zapamietany, decyzja, nr_odczytu in self.ramki:
            # "nie napis" sprawdzamy czesciej, bo pomylka tu = tekst nierozmazany
            odswiezanie = ODSWIEZANIE_ODCZYTU if decyzja else ODSWIEZANIE_NIE_NAPISU
            if self.nr_wykrycia - nr_odczytu >= odswiezanie:
                continue
            if ta_sama(prostokat, zapamietany):
                return decyzja, nr_odczytu
        return None

    # zapamietanie ramek z tego wykrywania (stare zapominamy)
    def zapamietaj(self, ramki):
        self.ramki = ramki
        self.nr_wykrycia += 1


# ramki z tekstem na klatce jako [x1, y1, x2, y2]
# pamiec = PamiecOdczytow (przy kolejnych klatkach filmu) albo None = czytamy wszystko
def wykryj_tekst(detektor, klatka, pamiec=None):
    return wybierz_napisy(detektor, klatka, znajdz_tekst(detektor, klatka), pamiec)


# pierwszy etap (karta): miejsca, ktore wygladaja na tekst, zwraca (lista rogow, prostokaty, bloki)
def znajdz_tekst(detektor, klatka):
    lista_rogow = detektor.znajdz(klatka)
    prostokaty = [na_prostokat(rogi) for rogi in lista_rogow]
    return lista_rogow, prostokaty, znajdz_bloki(prostokaty)


# drugi etap (procesor): ktore z tych miejsc to naprawde napisy, zwraca ramki do rozmycia
def wybierz_napisy(detektor, klatka, znalezione, pamiec=None):
    lista_rogow, prostokaty, bloki = znalezione
    nr_teraz = pamiec.nr_wykrycia if pamiec is not None else 0
    decyzje = [None] * len(prostokaty)

    # kilka linijek jedna pod druga to prawie na pewno tekst (kartka, ekran): bez odczytu,
    # bo odczyt czesto zawodzi (pochylona kartka, polskie litery), a i tak lepiej rozmazac za duzo
    for blok in bloki:
        for i in blok:
            decyzje[i] = (True, nr_teraz)

    # reszta: najpierw pamiec, potem odczyt tylko tego, czego w pamieci nie bylo
    if pamiec is not None:
        decyzje = [d if d is not None else pamiec.sprawdz(p) for p, d in zip(prostokaty, decyzje)]
    do_odczytu = [i for i, decyzja in enumerate(decyzje) if decyzja is None]
    odczyty = detektor.odczytaj(klatka, [lista_rogow[i] for i in do_odczytu])
    for i, (tekst, pewnosc) in zip(do_odczytu, odczyty):
        decyzje[i] = (czy_napis(tekst, pewnosc), nr_teraz)

    # linijki, ktorych nie dalo sie odczytac, czytamy jeszcze raz do gory nogami
    # (kartka trzymana tekstem do kamery, ale odwrocona)
    odrzucone = [i for i in do_odczytu if not decyzje[i][0] and czy_linijka(prostokaty[i])]
    odczyty = detektor.odczytaj(klatka, [lista_rogow[i] for i in odrzucone], obroc=True)
    for i, (tekst, pewnosc) in zip(odrzucone, odczyty):
        decyzje[i] = (czy_napis(tekst, pewnosc), nr_teraz)

    if pamiec is not None:
        pamiec.zapamietaj([[p, d[0], d[1]] for p, d in zip(prostokaty, decyzje)])
    wynik = [p for p, d in zip(prostokaty, decyzje) if d[0]]
    # caly blok tez, zeby zakryc linijki pomiedzy, ktorych detektor nie zlapal
    for blok in bloki:
        wynik.append(obrys([prostokaty[i] for i in blok]))
    return wynik


# mniejsza kopia klatki do szukania tekstu, zwraca (kopia, skala)
# kopia 4K kosztuje glowny watek ok. 5 ms, a wykrywanie i tak by zmniejszalo obraz
# skala = ile razy pomnozyc ramki, zeby pasowaly do pelnej klatki
def kopia_do_tekstu(klatka):
    wys, szer = klatka.shape[:2]
    skala = max(wys, szer) / MAKS_BOK
    if skala <= 1:
        return klatka.copy(), 1.0
    # zwykle skalowanie (INTER_LINEAR): ok. 1 ms przy 4K, INTER_AREA bylo ok. 8 ms, a tekst wychodzil ten sam
    mala = cv2.resize(klatka, (round(szer / skala), round(wys / skala)), interpolation=cv2.INTER_LINEAR)
    return mala, skala


# ramka przesunieta z pozycji obrazu poczatek do koniec (laczne przesuniecia z RuchKamery),
# z zapasem na niedokladnosc; predkosc = ruch obrazu w klatce docelowej (piksele na klatke)
def przesun_ramke(ramka, poczatek, koniec, predkosc=0.0):
    x1, y1, x2, y2 = ramka
    dx, dy = koniec[0] - poczatek[0], koniec[1] - poczatek[1]
    if dx == 0 and dy == 0 and predkosc == 0:
        return [x1, y1, x2, y2]
    # zapas od przesuniecia najwyzej MAKS_ZAPAS_WYSOKOSCI wysokosci napisu (inaczej przy dlugim szybkim
    # przejezdzie tablica rozmazywalaby sie na pol kadru)
    zapas = min(ZAPAS_PRZESUNIECIA * float(np.hypot(dx, dy)), MAKS_ZAPAS_WYSOKOSCI * max(1, y2 - y1))
    zapas += ZAPAS_PREDKOSCI * predkosc
    return [round(x1 + dx - zapas), round(y1 + dy - zapas), round(x2 + dx + zapas), round(y2 + dy + zapas)]


# wykrywanie tekstu w osobnym watku, rownolegle z twarzami
# klatki czekaja chwile w kolejce, az beda znane wyniki dwoch nastepnych wykryc,
# wiec rozmazujemy tez tekst, ktory dopiero sie pojawia (ramki z wykryc przed i po klatce)
# dwoch, bo jedno wykrywanie moze nie zlapac tekstu (np. kartka rozmazana w ruchu)
# dwa watki: wykrywanie (karta) i odczyt (procesor), wiec karta szuka tekstu na nastepnej klatce,
# a w tym czasie procesor czyta poprzednia (po kolei ok. 130 ms na wykrycie, tak ok. 75 ms)
# ramki z wykryc przesuwamy razem z ruchem obrazu do kazdej klatki (patrz RuchKamery)
class TekstWTle:
    # rozmiar = (szer, wys) pelnej klatki: ramki przesuniete poza kadr przycinamy (None = bez przycinania)
    # na_zywo = nie czekamy na wolne wykrywanie (patrz MAKS_ZALEGLYCH_WYKRYC)
    def __init__(self, detektor, rozmiar=None, na_zywo=False):
        self.detektor = detektor
        self.na_zywo = na_zywo
        self.pominiete_wykrycia = 0
        self.rozmiar = rozmiar
        self.pozycje = {}  # nr klatki -> laczne przesuniecie tresci od poczatku filmu (x, y)
        self.predkosci = {}  # nr klatki -> przesuniecie tresci wzgledem poprzedniej klatki (piksele)
        self.pozycja = (0.0, 0.0)
        self.watek = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tekst")
        self.watek_odczytu = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tekst-odczyt")
        self.pamiec = PamiecOdczytow()
        self.wykrycia = {}  # nr klatki -> wynik wykrywania (Future z lista ramek)
        self.kolejka = deque()  # (nr, klatka) czekajace na ramki
        # do logow
        self.czas_wykrywania = 0.0
        self.czas_odczytu = 0.0
        self.ile_wykryc = 0

    # klatka = ta, ktora zapiszemy (moze miec juz rozmyte twarze)
    # oryginal = ta sama klatka przed rozmyciem twarzy (moze byc zmniejszona), na niej szukamy tekstu
    # skala = ile razy oryginal jest mniejszy od klatki (patrz kopia_do_tekstu)
    # przesuniecie = (dx, dy) tresci wzgledem poprzedniej klatki w pikselach pelnej klatki (RuchKamery),
    # None = obraz stoi
    # zwraca liste gotowych klatek (nr, klatka, ramki tekstu)
    def dodaj(self, nr, klatka, oryginal, skala=1.0, przesuniecie=None):
        dx, dy = przesuniecie if przesuniecie is not None else (0.0, 0.0)
        self.pozycja = (self.pozycja[0] + dx, self.pozycja[1] + dy)
        self.pozycje[nr] = self.pozycja
        self.predkosci[nr] = float(np.hypot(dx, dy))
        if nr % CO_ILE_KLATEK == 0:
            poprzednie = nr - CO_ILE_KLATEK
            if (self.na_zywo and poprzednie in self.wykrycia
                    and sum(not f.done() for f in self.wykrycia.values()) >= MAKS_ZALEGLYCH_WYKRYC):
                # wykrywanie nie nadaza: ramki z poprzedniego wykrycia przesuniete do tej klatki
                # (watek odczytu liczy po kolei, wiec poprzednie bedzie juz gotowe)
                self.pominiete_wykrycia += 1
                z_pozycji, do_pozycji = self.pozycje.get(poprzednie, self.pozycja), self.pozycja
                predkosc = self.predkosci[nr]
                wczesniejsze = self.wykrycia[poprzednie]
                self.wykrycia[nr] = self.watek_odczytu.submit(
                    lambda: [przesun_ramke(r, z_pozycji, do_pozycji, predkosc) for r in wczesniejsze.result()])
            else:
                znalezione = self.watek.submit(self.znajdz, oryginal)
                self.wykrycia[nr] = self.watek_odczytu.submit(self.wybierz, znalezione, oryginal, skala)
        self.kolejka.append((nr, klatka))
        return self.gotowe(False)

    # wywolywane w watku wykrywania
    def znajdz(self, klatka):
        start = time.perf_counter()
        znalezione = znajdz_tekst(self.detektor, klatka)
        self.czas_wykrywania += time.perf_counter() - start
        return znalezione

    # wywolywane w watku odczytu, po kolei dla kazdego wykrywania (pamiec odczytow)
    # znalezione = Future z watku wykrywania, result() czeka na nie (i przekazuje blad)
    def wybierz(self, znalezione, klatka, skala=1.0):
        znalezione = znalezione.result()
        start = time.perf_counter()
        ramki = wybierz_napisy(self.detektor, klatka, znalezione, self.pamiec)
        if skala != 1.0:
            # ramki z mniejszej kopii przeliczamy na pelna klatke
            ramki = [[round(liczba * skala) for liczba in ramka] for ramka in ramki]
        self.czas_odczytu += time.perf_counter() - start
        self.ile_wykryc += 1
        return ramki

    # po ostatniej klatce: oddaje wszystko, co jeszcze czeka
    def zakoncz(self):
        gotowe = self.gotowe(True)
        self.zamknij()
        return gotowe

    # zamkniecie watkow (tez po bledzie)
    # najpierw odczyt: odczyt w toku czeka na swoje wykrywanie, wiec watek wykrywania musi jeszcze dzialac
    def zamknij(self):
        self.watek_odczytu.shutdown(wait=True, cancel_futures=True)
        self.watek.shutdown(wait=True, cancel_futures=True)

    # klatki z poczatku kolejki, dla ktorych znamy juz wszystkie potrzebne wykrycia
    def gotowe(self, koniec):
        wynik = []
        while self.kolejka:
            nr, klatka = self.kolejka[0]
            # drugie nastepne wykrycie (patrz opis klasy)
            nastepne = (nr // CO_ILE_KLATEK + 2) * CO_ILE_KLATEK
            if not koniec:
                if nastepne not in self.wykrycia:
                    break  # tego wykrywania jeszcze nie bylo, czekamy na kolejne klatki
                if not self.wykrycia[nastepne].done() and len(self.kolejka) <= MAKS_KOLEJKA:
                    break  # jeszcze sie liczy, a w kolejce jest miejsce, wiec nie blokujemy

            # ramki z wykryc niedawno przed klatka i z dwoch nastepnych po niej, przesuniete do tej klatki
            # result() czeka, jak wynik jeszcze sie liczy (i przekazuje blad z watku)
            ramki = []
            przed, po = [], []  # ramki z ostatniego wykrycia przed klatka i pierwszego po niej
            for nr_wykrycia in sorted(self.wykrycia):
                if nr - CO_ILE_KLATEK - PAMIEC_KLATEK <= nr_wykrycia <= nastepne:
                    przesuniete = [self.przenies(r, nr_wykrycia, nr) for r in self.wykrycia[nr_wykrycia].result()]
                    ramki += przesuniete
                    if nr_wykrycia <= nr:
                        przed = przesuniete
                    elif not po:
                        po = przesuniete
            ramki += self.drogi(przed, po)
            self.kolejka.popleft()
            wynik.append((nr, klatka, uprosc_ramki(self.przytnij(ramki))))

            # starych wykryc i pozycji juz nikt nie bedzie potrzebowal
            granica = nr - CO_ILE_KLATEK - PAMIEC_KLATEK
            for nr_wykrycia in list(self.wykrycia):
                if nr_wykrycia < granica:
                    del self.wykrycia[nr_wykrycia]
            for nr_klatki in [n for n in self.pozycje if n < granica]:
                del self.pozycje[nr_klatki]
                del self.predkosci[nr_klatki]
        return wynik

    # ramka z wykrycia na klatce z_nr przesunieta tak jak obraz do klatki do_nr, z zapasem na niedokladnosc
    def przenies(self, ramka, z_nr, do_nr):
        return przesun_ramke(ramka, self.pozycje.get(z_nr, self.pozycja), self.pozycje.get(do_nr, self.pozycja),
                             self.predkosci.get(do_nr, 0.0))

    # napis widoczny w wykryciu przed klatka i po niej, ale w innym miejscu (rusza sie sam, np. jadace auto):
    # rozmazujemy cala droge miedzy tymi miejscami, bo w tej klatce jest gdzies pomiedzy
    @staticmethod
    def drogi(przed, po):
        wynik = []
        for a in przed:
            for b in po:
                wys = max(a[3] - a[1], b[3] - b[1], 1)
                szer_a, szer_b = max(1, a[2] - a[0]), max(1, b[2] - b[0])
                wys_a, wys_b = max(1, a[3] - a[1]), max(1, b[3] - b[1])
                if max(szer_a, szer_b) > 1.5 * min(szer_a, szer_b) or max(wys_a, wys_b) > 1.5 * min(wys_a, wys_b):
                    continue
                if (abs((a[0] + a[2]) - (b[0] + b[2])) / 2 > ODLEGLOSC_PARY * wys
                        or abs((a[1] + a[3]) - (b[1] + b[3])) / 2 > ODLEGLOSC_PARY * wys):
                    continue
                droga = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]
                if droga != a and droga != b:
                    wynik.append(droga)
        return wynik

    # ramki przesuniete poza kadr przycinamy, a te calkiem poza nim wyrzucamy
    def przytnij(self, ramki):
        if self.rozmiar is None:
            return ramki
        szer, wys = self.rozmiar
        wynik = []
        for x1, y1, x2, y2 in ramki:
            x1, y1, x2, y2 = max(0, x1), max(0, y1), min(szer, x2), min(wys, y2)
            if x2 > x1 and y2 > y1:
                wynik.append([x1, y1, x2, y2])
        return wynik


# rozmycie (pikseloza) prostokata z zapasem, zmienia klatke w miejscu
def rozmaz_tekst(klatka, ramka):
    wys_klatki, szer_klatki = klatka.shape[:2]
    x1, y1, x2, y2 = ramka
    zapas = int((y2 - y1) * ZAPAS)
    x1 = max(0, x1 - zapas)
    y1 = max(0, y1 - zapas)
    x2 = min(szer_klatki, x2 + zapas)
    y2 = min(wys_klatki, y2 + zapas)
    if x2 <= x1 or y2 <= y1:
        return

    wycinek = klatka[y1:y2, x1:x2]
    wys, szer = wycinek.shape[:2]
    # kratka mniej wiecej jak polowa wysokosci litery, zeby nie dalo sie nic odczytac
    kratka = max(4, wys // 3)
    male = cv2.resize(wycinek, (max(1, szer // kratka), max(1, wys // kratka)), interpolation=cv2.INTER_AREA)
    klatka[y1:y2, x1:x2] = cv2.resize(male, (szer, wys), interpolation=cv2.INTER_NEAREST)
