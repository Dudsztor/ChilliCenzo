# twarze: przygotowanie silnika z face_censor_engine.py (wykrywanie, sledzenie, rozpoznawanie reportera)
# i wszystko, czego silnik sam nie robi:
# - wybor karty graficznej i pilnowanie, zeby na karcie liczyl naraz tylko jeden model (BLOKADA_KARTY),
# - rozmiar obrazu do wykrywania dopasowany do proporcji filmu,
# - wektor cech reportera ze zdjec (reportera NIE zamazujemy, wszystkich pozostalych tak),
# - "rozmycie wstecz" (RamkiWstecz): twarz zamazujemy tez na kilku klatkach sprzed jej wykrycia
# ten modul tylko ZNAJDUJE ramki twarzy; samo zamazanie robi cenzor (broker/cenzor.c),
# a modul uruchamia pracownik twarzy (broker/pracownik.py, klasa Twarze) w osobnym procesie

import ctypes
import logging
import os
import threading
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger(__name__)

# domyslna karta DirectML: None = automatyczny wybor dyskretnego GPU przez DXGI (albo zmienna CHILLICENZO_GPU_ID)
_env_gpu = os.environ.get("CHILLICENZO_GPU_ID")
KARTA_GRAFICZNA = int(_env_gpu) if _env_gpu else None
# numer karty znaleziony przez wykryj_najlepsze_gpu_dml (None = jeszcze nie szukalismy)
_WYKRYTE_GPU_DML = None


# numer karty graficznej z najwieksza wlasna pamiecia (VRAM), czyli zwykle tej "prawdziwej":
# laptop ma czesto dwie karty (slaba zintegrowana i mocna dedykowana), a DirectML domyslnie bierze pierwsza
# pytamy Windows (DXGI) przez ctypes, zeby nie dokladac osobnej biblioteki; programowe "karty" pomijamy
# jak cokolwiek sie nie uda, zwracamy 0 (pierwsza karta), bo to lepsze niz blad calego zadania
def wykryj_najlepsze_gpu_dml():
    global _WYKRYTE_GPU_DML
    if _WYKRYTE_GPU_DML is not None:
        return _WYKRYTE_GPU_DML
    if os.name != "nt":
        _WYKRYTE_GPU_DML = 0
        return 0
    try:
        import ctypes.wintypes as wt

        class _LUID(ctypes.Structure):
            _fields_ = [("LowPart", wt.DWORD), ("HighPart", wt.LONG)]

        class _DXGI_ADAPTER_DESC1(ctypes.Structure):
            _fields_ = [
                ("Description", wt.WCHAR * 128),
                ("VendorId", wt.UINT),
                ("DeviceId", wt.UINT),
                ("SubSysId", wt.UINT),
                ("Revision", wt.UINT),
                ("DedicatedVideoMemory", ctypes.c_size_t),
                ("DedicatedSystemMemory", ctypes.c_size_t),
                ("SharedSystemMemory", ctypes.c_size_t),
                ("AdapterLuid", _LUID),
                ("Flags", wt.UINT),
            ]

        dxgi = ctypes.windll.dxgi
        iid_factory1 = (ctypes.c_ubyte * 16)(
            0x78, 0xAE, 0x0A, 0x77, 0x6F, 0xF2, 0xBA, 0x4D,
            0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87,
        )
        factory = ctypes.c_void_p()
        if dxgi.CreateDXGIFactory1(iid_factory1, ctypes.byref(factory)) != 0 or not factory.value:
            _WYKRYTE_GPU_DML = 0
            return 0

        vtbl = ctypes.cast(
            ctypes.cast(factory, ctypes.POINTER(ctypes.c_void_p))[0],
            ctypes.POINTER(ctypes.c_void_p),
        )
        release = ctypes.WINFUNCTYPE(wt.ULONG, ctypes.c_void_p)
        enum_adapters1 = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p))
        get_desc1 = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_DXGI_ADAPTER_DESC1))

        najlepszy_idx = 0
        najlepszy_vram = -1
        try:
            idx = 0
            while True:
                adapter = ctypes.c_void_p()
                if enum_adapters1(vtbl[12])(factory, idx, ctypes.byref(adapter)) != 0:
                    break
                try:
                    avtbl = ctypes.cast(
                        ctypes.cast(adapter, ctypes.POINTER(ctypes.c_void_p))[0],
                        ctypes.POINTER(ctypes.c_void_p),
                    )
                    desc = _DXGI_ADAPTER_DESC1()
                    if get_desc1(avtbl[10])(adapter, ctypes.byref(desc)) == 0:
                        # flaga 2 = DXGI_ADAPTER_FLAG_SOFTWARE (np. Microsoft Basic Render Driver)
                        if (desc.Flags & 2) == 0 and int(desc.DedicatedVideoMemory) > najlepszy_vram:
                            najlepszy_vram = int(desc.DedicatedVideoMemory)
                            najlepszy_idx = idx
                finally:
                    release(avtbl[2])(adapter)
                idx += 1
        finally:
            release(vtbl[2])(factory)

        _WYKRYTE_GPU_DML = najlepszy_idx
        return najlepszy_idx
    except Exception:
        log.debug("Nie udalo sie wykryc adapterow DXGI, uzywam GPU 0", exc_info=True)
        _WYKRYTE_GPU_DML = 0
        return 0


# numer karty dla DirectML, w kolejnosci: argument, zmienna CHILLICENZO_GPU_ID (czytana na biezaco,
# a nie tylko przy imporcie), a na koncu karta wybrana automatycznie
def pobierz_id_karty(gpu_id=None):
    if gpu_id is not None:
        return int(gpu_id)
    env = os.environ.get("CHILLICENZO_GPU_ID")
    if env:
        return int(env)
    if KARTA_GRAFICZNA is not None:
        return int(KARTA_GRAFICZNA)
    return wykryj_najlepsze_gpu_dml()


# DirectML wywraca caly program (access violation), jak dwa modele licza na karcie w tym samym momencie
# z roznych watkow jednego procesu (np. wykrywanie tekstu i odczyt liter), wiec na karte wchodzi naraz
# tylko jeden model; blokada dziala w obrebie procesu, a twarze i tekst maja osobne procesy
BLOKADA_KARTY = threading.Lock()
# dlugosc wektora cech twarzy w modelu buffalo_l
DLUGOSC_WEKTORA = 512


# brak bibliotek albo modelu do wykrywania twarzy
class BrakDetektora(Exception):
    pass


# co ile klatek wykrywamy twarze (miedzy wykryciami tracker przesuwa ramki: ruch kamery + wlasny ruch osoby)
# zmienna CHILLICENZO_TWARZE_CO_ILE nadpisuje
# 3 zamiast 2 sprawdzalismy (film 1080p): caly film 63 zamiast 65,5 s, ale odkrytych twarzy 1,9% zamiast 0,7%
# (nowa osoba w kadrze czeka na wykrycie o klatke dluzej), wiec zostaje 2
CO_ILE_KLATEK = int(os.environ.get("CHILLICENZO_TWARZE_CO_ILE") or "2")
# dluzszy bok obrazu do wykrywania twarzy (RetinaFace, det_size 800x800)
BOK_WYKRYWANIA = 800
# na ile kratek dzielimy krotszy bok ramki twarzy przy pikselizacji (rozmiar kratki liczy pracownik twarzy)
# kratka stala, np. 12 px, bylaby zla: twarz blisko kamery (np. 1000 px w 4K) mialaby ok. 80 kratek i bylaby
# calkiem rozpoznawalna; dlatego kratka rosnie razem z twarza, a sama twarz (ramka ma zapas 25%) ma ok. 5 kratek
KRATKI_TWARZY = 8


# --- rozmycie wstecz ---
# twarz, ktora dopiero wjezdza w kadr (ruch kamery albo osoba wchodzi z boku), model wykrywa dopiero,
# gdy widac jej wiekszosc; przez kilka klatek przed pierwszym wykryciem byla juz czesciowo widoczna
# (np. usta, nos i okulary przy gornej krawedzi) i zostawala bez rozmycia
# dlatego ramki klatek oddajemy z opoznieniem: nowa twarz rozmazujemy tez na klatkach sprzed wykrycia,
# w miejscu cofnietym o ruch kamery; ile sekund filmu czeka (tryb na zywo ma na to zapas opoznienia)
SEKUNDY_WSTECZ = 0.4
# ramke cofnieta w czasie powiekszamy o te czesc jej boku na kazda klatke wstecz (wlasny ruch osoby)
ZAPAS_WSTECZ = 0.04
# ramka blizej krawedzi kadru niz ta czesc jej boku siega na klatkach wstecz do samej krawedzi
# (twarz wjezdzajaca w kadr byla wczesniej jeszcze blizej krawedzi)
BLISKO_KRAWEDZI = 0.5


# kolejka klatek czekajacych na oddanie; "dane" to cokolwiek, co ma wrocic razem z klatka
# (pracownik podaje tam numer miejsca klatki w pamieci wspolnej)
class RamkiWstecz:
    def __init__(self, fps, szerokosc, wysokosc, sekundy=SEKUNDY_WSTECZ):
        # najwyzej 12 klatek: broker ma 32 miejsca na klatki, a tekst trzyma ich do 26
        self.ile = max(1, min(12, round(fps * sekundy)))
        self.szerokosc = szerokosc
        self.wysokosc = wysokosc
        # [nr, dane, [(numer toru, ramka), ...], (dx, dy) obrazu wzgledem poprzedniej klatki]
        self.czekajace = []
        self.znane = set()
        # tory, ktorych ramki naprawde poszly do rozmycia (do statystyki rozmazanych twarzy)
        self.oddane_tory = set()

    # ramki = lista (numer toru, (x1, y1, x2, y2)) twarzy do rozmycia w tej klatce
    # przesuniecie = (dx, dy) obrazu wzgledem poprzedniej klatki (ruch kamery)
    # zwraca liste (nr, dane, lista ramek) klatek, ktore juz mozna oddac
    def dodaj(self, nr, dane, ramki, przesuniecie=(0.0, 0.0)):
        for tor, ramka in ramki:
            if tor in self.znane:
                continue
            self.znane.add(tor)
            self.cofnij(ramka, przesuniecie, tor)
        self.czekajace.append([nr, dane, [(tor, tuple(ramka)) for tor, ramka in ramki], przesuniecie])
        gotowe = []
        while len(self.czekajace) > self.ile:
            gotowe.append(self.oddaj(self.czekajace.pop(0)))
        return gotowe

    # klatka wychodzi z kolejki: (nr, dane, lista ramek), juz bez numerow torow
    def oddaj(self, klatka):
        self.oddane_tory.update(tor for tor, _ in klatka[2])
        return klatka[0], klatka[1], [ramka for _, ramka in klatka[2]]

    # twarz z tego toru okazala sie reporterem: zdejmujemy jej ramki z klatek, ktore jeszcze czekaja
    # (reporter bywa rozpoznany dopiero przy drugim, trzecim wykryciu: twarz wjezdza w kadr, ruch, profil;
    # bez tego zostawal zamazany na pierwszych klatkach); klatek juz oddanych nie da sie cofnac
    # zwraca, z ilu klatek zdjeto ramki
    def odkryj(self, tor):
        ile = 0
        for klatka in self.czekajace:
            zostaja = [(t, ramka) for t, ramka in klatka[2] if t != tor]
            if len(zostaja) != len(klatka[2]):
                klatka[2] = zostaja
                ile += 1
        return ile

    # dopisanie nowej twarzy do czekajacych klatek, od najnowszej do najstarszej
    def cofnij(self, ramka, przesuniecie, tor=None):
        x1, y1, x2, y2 = [float(liczba) for liczba in ramka]
        szer, wys = x2 - x1, y2 - y1
        if szer <= 0 or wys <= 0:
            return
        dx, dy = przesuniecie
        for klatka in reversed(self.czekajace):
            x1, y1, x2, y2 = x1 - dx, y1 - dy, x2 - dx, y2 - dy
            x1, y1, x2, y2 = x1 - ZAPAS_WSTECZ * szer, y1 - ZAPAS_WSTECZ * wys, x2 + ZAPAS_WSTECZ * szer, y2 + ZAPAS_WSTECZ * wys
            a, b, c, d = x1, y1, x2, y2
            if a < BLISKO_KRAWEDZI * szer:
                a = 0
            if b < BLISKO_KRAWEDZI * wys:
                b = 0
            if c > self.szerokosc - BLISKO_KRAWEDZI * szer:
                c = self.szerokosc
            if d > self.wysokosc - BLISKO_KRAWEDZI * wys:
                d = self.wysokosc
            a, b = max(0, int(a)), max(0, int(b))
            c, d = min(self.szerokosc, int(c)), min(self.wysokosc, int(d))
            if c > a and d > b:
                klatka[2].append((tor, (a, b, c, d)))
            dx, dy = klatka[3]

    # koniec filmu: reszta czekajacych klatek
    def zakoncz(self):
        gotowe = [self.oddaj(klatka) for klatka in self.czekajace]
        self.czekajace = []
        return gotowe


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


# ustawienie rozmiaru wykrywania w modelu (dwa pola, bo model trzyma rozmiar biezacy i liste dozwolonych)
def ustaw_rozmiar(silnik, rozmiar):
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
# silnik domyslnie liczy to na procesorze, ok. 50 ms na twarz (kazda twarz wstrzymywala kolejne klatki),
# na karcie ok. 11 ms, a wektor wychodzi ten sam; podmieniamy wiec sesje modelu i jego get_feat
# twarze liczymy po jednej, bo DirectML zwalnia na stale, jak dostaje rozne rozmiary wejscia
# (rozna liczba twarzy naraz = rozny rozmiar)
def rozpoznawanie_na_karcie(model, gpu_id=None):
    import onnxruntime as ort

    device_id = pobierz_id_karty(gpu_id)
    opcje = ort.SessionOptions()
    opcje.enable_mem_pattern = False
    opcje.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    model.session = ort.InferenceSession(
        model.model_file, sess_options=opcje,
        providers=[("DmlExecutionProvider", {"device_id": device_id}), "CPUExecutionProvider"],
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


# wczytanie modeli (pierwszy raz pobiera RetinaFace, ok. 12,5 MB, i buffalo_l, ok. 280 MB)
# co_ile = co ile klatek wykrywamy twarze (None = CO_ILE_KLATEK)
# rzuca BrakDetektora z opisem dla uzytkownika, jak brakuje biblioteki albo modelu
def zrob_silnik(gpu_id=None, co_ile=None):
    try:
        from chillicenzo.potoki.wideo.face_censor_engine import FaceCensorEngine
    except ImportError:
        raise BrakDetektora(
            "Brak biblioteki InsightFace. Zainstaluj ją według README (sekcja Instalacja)."
        )
    device_id = pobierz_id_karty(gpu_id)
    try:
        co_ile = co_ile or int(os.environ.get("CHILLICENZO_TWARZE_CO_ILE") or CO_ILE_KLATEK)
        silnik = FaceCensorEngine(gpu_device_id=device_id, detect_interval=max(1, co_ile))
    except Exception as blad:
        # np. brak internetu przy pierwszym pobieraniu modelu
        raise BrakDetektora(f"Nie udało się wczytać modelu twarzy: {blad}")
    # wykrywanie i rozpoznawanie twarzy licza na karcie, wiec dostaja blokade
    silnik.det_model.detect = wykrywanie_z_blokada(silnik.det_model)
    silnik.rec_model.get_feat = rozpoznawanie_na_karcie(silnik.rec_model, gpu_id=device_id)
    # w logu zapisujemy, na czym naprawde liczy model (DirectML albo procesor), bo gdy karta nie dziala,
    # ONNX Runtime po cichu przechodzi na procesor i film liczy sie kilka razy dluzej
    dostawcy = silnik.det_model.session.get_providers() if hasattr(silnik.det_model, "session") else []
    log.info("Twarze ONNX Runtime: %s (gpu=%d)", dostawcy[0] if dostawcy else "?", device_id)
    return silnik


# wektor cech reportera ze zdjec jego twarzy
# bez reportera zwraca same zera, wtedy nikt do niego nie pasuje i rozmazujemy wszystkich
def wektor_reportera(silnik, sciezki):
    if not sciezki:
        return np.zeros(DLUGOSC_WEKTORA, dtype=np.float32)

    # import tutaj, bo proces pracownika bez zdjec reportera nie potrzebuje modulu szyfrowania
    from chillicenzo.dane import szyfrowanie

    zdjecia = []
    for sciezka in sciezki:
        # zdjecia w magazynie sa zaszyfrowane: odszyfrowujemy je w pamieci, jawna kopia nie trafia na dysk
        # (imdecode zamiast imread takze dlatego, ze imread nie radzi sobie z polskimi znakami w sciezce)
        try:
            bajty = szyfrowanie.wczytaj_bajty(sciezka)
        except (OSError, szyfrowanie.BladSzyfrowania) as blad:
            raise BrakDetektora(f"Nie udało się odszyfrować zdjęcia {Path(sciezka).name}: {blad}")
        zdjecie = cv2.imdecode(np.frombuffer(bajty, np.uint8), cv2.IMREAD_COLOR) if bajty else None
        if zdjecie is None:
            raise BrakDetektora(f"Nie udało się otworzyć zdjęcia {Path(sciezka).name}.")
        zdjecia.append(zdjecie)

    # wektor liczy model, kazde zdjecie osobno, bo kazde dostaje swoj rozmiar wykrywania
    # (wczesniej bylo wykrywanie w rozmiarze zostawionym przez ostatni film albo rozgrzewanie, np. pionowym
    # 448x800, wiec twarz na poziomym zdjeciu wychodzila mniejsza)
    stary_rozmiar = silnik.det_model.input_size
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
