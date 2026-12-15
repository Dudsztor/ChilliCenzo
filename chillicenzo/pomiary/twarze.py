# pomiar skutecznosci wykrywania twarzy (wymagane 97%)
#
# skutecznosc = ile z twarzy zaznaczonych przez czlowieka zostalo zakrytych rozmyciem
# program sam siebie nie oceni, wiec potrzebny jest wzorzec: twarze zaznaczone recznie na wybranych klatkach
#
#   python -m chillicenzo.pomiary.twarze przygotuj film.mp4   wybiera klatki i podpowiada na nich twarze
#   python -m chillicenzo.pomiary.twarze zaznacz film.mp4     okno do poprawienia podpowiedzi (czlowiek)
#   python -m chillicenzo.pomiary.twarze ocen film.mp4        liczy skutecznosc na zaznaczonych klatkach
#
# podpowiedzi robi inny model niz ten w programie (SCRFD na duzym obrazie, kazda klatka osobno),
# zeby oceniany model nie wystawial oceny sam sobie; dopoki czlowiek ich nie sprawdzi, wynik jest tylko wstepny
# klatki i oznaczenia leza w chillicenzo/pomiary/dane/<nazwa filmu>/ (poza repozytorium, bo to wizerunki osob)

import argparse
import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

from chillicenzo.potoki.ffmpeg import odczytaj_film

# wymagana skutecznosc wykrywania twarzy
PROG_SKUTECZNOSCI = 0.97
# twarz liczymy jako zakryta, jak rozmycie zakrywa co najmniej taka czesc zaznaczonej ramki
PROG_ZAKRYCIA = 0.7
# ile klatek z filmu wybieramy do zaznaczenia (rowno rozlozone)
ILE_KLATEK = 60
FOLDER_DANYCH = Path(__file__).parent / "dane"
# tak jak w programie: wiecej niz 30 kl/s zmniejszamy do 30
MAKS_FPS = 30
# szerokosc okna do zaznaczania
SZEROKOSC_OKNA = 1280


def folder_filmu(film):
    return FOLDER_DANYCH / Path(film).stem


def wczytaj_oznaczenia(film):
    plik = folder_filmu(film) / "oznaczenia.json"
    if not plik.is_file():
        raise SystemExit(f"Brak oznaczeń dla {Path(film).name}. Najpierw: python -m chillicenzo.pomiary.twarze "
                         f"przygotuj \"{film}\"")
    return json.loads(plik.read_text(encoding="utf-8"))


def zapisz_oznaczenia(film, oznaczenia):
    folder = folder_filmu(film)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "oznaczenia.json").write_text(json.dumps(oznaczenia, indent=1), encoding="utf-8")


# rozmiar, liczba klatek na sekunde (po ograniczeniu do 30), przyblizona liczba klatek
# i czy trzeba wyrzucac nadmiarowe klatki
def opis_filmu(film):
    info = odczytaj_film(film)
    szer, wys = info["szerokosc"] // 2 * 2, info["wysokosc"] // 2 * 2
    fps = min(info["fps"], MAKS_FPS)
    return szer, wys, fps, max(1, int(info["dlugosc"] * fps)), info["fps"] > MAKS_FPS + 0.5


# kolejne klatki filmu jako yuv420p (tablica wys * 3/2 na szer), tak jak dostaje je proces twarzy w brokerze
def czytaj_yuv(film, szer, wys, zmniejsz_fps=False):
    filtr = f"scale={szer}:{wys}"
    if zmniejsz_fps:
        filtr = f"fps={MAKS_FPS}," + filtr
    polecenie = ["ffmpeg", "-v", "error", "-i", str(film), "-map", "0:v:0", "-vf", filtr,
                 "-f", "rawvideo", "-pix_fmt", "yuv420p", "-fps_mode", "passthrough", "pipe:1"]
    proces = subprocess.Popen(polecenie, stdout=subprocess.PIPE)
    rozmiar = szer * wys * 3 // 2
    try:
        while True:
            dane = proces.stdout.read(rozmiar)
            if len(dane) < rozmiar:
                break
            yield np.frombuffer(dane, np.uint8).reshape(wys * 3 // 2, szer)
    finally:
        proces.kill()
        proces.wait()


# numery klatek do zaznaczenia: rowno rozlozone po calym filmie
def wybierz_klatki(wszystkie, ile):
    ile = max(1, min(ile, wszystkie))
    return sorted({int((i + 0.5) * wszystkie / ile) for i in range(ile)})


# ---------- przygotuj: klatki i podpowiedzi ----------

# model do podpowiedzi: SCRFD na obrazie 1280 px (w programie jest RetinaFace na 800 px)
def model_podpowiedzi():
    import os

    from insightface import model_zoo
    from insightface.utils import ensure_available

    from chillicenzo.potoki.wideo import twarze

    karta = twarze.pobierz_id_karty()
    model = model_zoo.get_model(
        os.path.join(ensure_available("models", "buffalo_l"), "det_10g.onnx"),
        providers=[("DmlExecutionProvider", {"device_id": karta}), "CPUExecutionProvider"])
    model.prepare(karta, input_size=(1280, 1280), det_thresh=0.5)
    return model


def przygotuj(film, ile=ILE_KLATEK):
    szer, wys, fps, wszystkie, zmniejsz_fps = opis_filmu(film)
    wybrane = set(wybierz_klatki(wszystkie, ile))
    model = model_podpowiedzi()
    folder = folder_filmu(film)
    folder.mkdir(parents=True, exist_ok=True)
    klatki = {}
    for nr, yuv in enumerate(czytaj_yuv(film, szer, wys, zmniejsz_fps)):
        if nr not in wybrane:
            continue
        obraz = cv2.cvtColor(yuv, cv2.COLOR_YUV2BGR_I420)
        cv2.imencode(".jpg", obraz, [cv2.IMWRITE_JPEG_QUALITY, 92])[1].tofile(str(folder / f"klatka_{nr:06d}.jpg"))
        ramki, _ = model.detect(obraz, max_num=0, metric="default")
        klatki[str(nr)] = {"twarze": [przytnij([int(round(w)) for w in ramka[:4]], szer, wys) for ramka in ramki],
                           "sprawdzone": False}
    zapisz_oznaczenia(film, {"film": Path(film).name, "rozmiar": [szer, wys], "fps": fps, "klatki": klatki})
    ile_twarzy = sum(len(k["twarze"]) for k in klatki.values())
    print(f"{Path(film).name}: {len(klatki)} klatek, {ile_twarzy} podpowiedzianych twarzy -> {folder}")
    print(f"Teraz sprawdź je: python -m chillicenzo.pomiary.twarze zaznacz \"{film}\"")


# ---------- zaznacz: okno do poprawiania ----------

# stan okna: ktora klatka, ramki, rysowana wlasnie ramka; mysz i klawisze zmieniaja oznaczenia
class Zaznaczanie:
    def __init__(self, oznaczenia):
        self.oznaczenia = oznaczenia
        self.numery = sorted(oznaczenia["klatki"], key=int)
        # zaczynamy od pierwszej niesprawdzonej klatki
        niesprawdzone = [i for i, nr in enumerate(self.numery) if not oznaczenia["klatki"][nr]["sprawdzone"]]
        self.ktora = niesprawdzone[0] if niesprawdzone else 0
        self.poczatek = None  # rog rysowanej ramki (w pikselach klatki)
        self.koniec = None
        self.skala = 1.0  # piksele okna -> piksele klatki

    def klatka(self):
        return self.oznaczenia["klatki"][self.numery[self.ktora]]

    # lewy przycisk: przeciagniecie = nowa ramka; prawy przycisk na ramce = usuniecie
    def mysz(self, zdarzenie, x, y, *_):
        x, y = int(x * self.skala), int(y * self.skala)
        if zdarzenie == cv2.EVENT_LBUTTONDOWN:
            self.poczatek = self.koniec = (x, y)
        elif zdarzenie == cv2.EVENT_MOUSEMOVE and self.poczatek is not None:
            self.koniec = (x, y)
        elif zdarzenie == cv2.EVENT_LBUTTONUP and self.poczatek is not None:
            x1, x2 = sorted([self.poczatek[0], x])
            y1, y2 = sorted([self.poczatek[1], y])
            # samo klikniecie (bez przeciagniecia) nic nie dodaje
            if x2 - x1 >= 4 and y2 - y1 >= 4:
                self.klatka()["twarze"].append([x1, y1, x2, y2])
            self.poczatek = self.koniec = None
        elif zdarzenie == cv2.EVENT_RBUTTONDOWN:
            twarze = self.klatka()["twarze"]
            trafione = [r for r in twarze if r[0] <= x <= r[2] and r[1] <= y <= r[3]]
            if trafione:
                # przy ramkach jedna w drugiej usuwamy najmniejsza
                twarze.remove(min(trafione, key=lambda r: (r[2] - r[0]) * (r[3] - r[1])))

    # zwraca False, jak trzeba zamknac okno
    def klawisz(self, klawisz):
        if klawisz in (ord("q"), 27):
            return False
        if klawisz in (ord(" "), ord("d"), 13):
            # dalej = ta klatka jest sprawdzona
            self.klatka()["sprawdzone"] = True
            if self.ktora == len(self.numery) - 1:
                return False
            self.ktora += 1
        elif klawisz == ord("a"):
            self.ktora = max(0, self.ktora - 1)
        return True

    def rysuj(self, obraz):
        obraz = obraz.copy()
        grubosc = max(2, round(self.skala * 2))
        for x1, y1, x2, y2 in self.klatka()["twarze"]:
            cv2.rectangle(obraz, (x1, y1), (x2, y2), (0, 220, 0), grubosc)
        if self.poczatek is not None:
            cv2.rectangle(obraz, self.poczatek, self.koniec, (0, 200, 255), grubosc)
        return obraz


def zaznacz(film):
    oznaczenia = wczytaj_oznaczenia(film)
    stan = Zaznaczanie(oznaczenia)
    folder = folder_filmu(film)
    okno = "Twarze: przeciagnij = dodaj, prawy przycisk = usun, spacja = dalej, a = wstecz, q = zapisz i wyjdz"
    cv2.namedWindow(okno)
    cv2.setMouseCallback(okno, stan.mysz)
    wczytana, obraz = None, None
    try:
        while True:
            nr = stan.numery[stan.ktora]
            if nr != wczytana:
                obraz = cv2.imdecode(np.fromfile(str(folder / f"klatka_{int(nr):06d}.jpg"), np.uint8), cv2.IMREAD_COLOR)
                stan.skala = max(1.0, obraz.shape[1] / SZEROKOSC_OKNA)
                wczytana = nr
            widok = stan.rysuj(obraz)
            if stan.skala > 1.0:
                widok = cv2.resize(widok, (int(obraz.shape[1] / stan.skala), int(obraz.shape[0] / stan.skala)),
                                   interpolation=cv2.INTER_AREA)
            opis = f"klatka {stan.ktora + 1}/{len(stan.numery)}  twarze: {len(stan.klatka()['twarze'])}"
            if stan.klatka()["sprawdzone"]:
                opis += "  (sprawdzona)"
            cv2.putText(widok, opis, (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 4)
            cv2.putText(widok, opis, (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
            cv2.imshow(okno, widok)
            klawisz = cv2.waitKey(30) & 0xFF
            if klawisz != 255 and not stan.klawisz(klawisz):
                break
            # zamkniecie okna krzyzykiem
            if cv2.getWindowProperty(okno, cv2.WND_PROP_VISIBLE) < 1:
                break
    finally:
        # zapisujemy tez po bledzie, zeby zaznaczona praca nie przepadla
        zapisz_oznaczenia(film, oznaczenia)
        cv2.destroyAllWindows()
    sprawdzone = sum(1 for k in oznaczenia["klatki"].values() if k["sprawdzone"])
    print(f"Zapisane: sprawdzone klatki {sprawdzone}/{len(oznaczenia['klatki'])}")


# ---------- ocen: skutecznosc na zaznaczonych klatkach ----------

# ramka przycieta do klatki (twarz ucieta krawedzia kadru ma ramke z modelu wychodzaca poza obraz,
# a rozmycie konczy sie na krawedzi, wiec bez przyciecia wygladalaby na niezakryta)
def przytnij(ramka, szer, wys):
    x1, y1, x2, y2 = ramka
    return [max(0, min(szer, x1)), max(0, min(wys, y1)), max(0, min(szer, x2)), max(0, min(wys, y2))]


# jaka czesc ramki twarzy zakrywaja ramki rozmycia (razem, bez liczenia dwa razy tego samego pola)
def zakrycie(twarz, rozmycia):
    x1, y1, x2, y2 = twarz
    szer, wys = max(1, x2 - x1), max(1, y2 - y1)
    maska = np.zeros((wys, szer), bool)
    for a1, b1, a2, b2 in rozmycia:
        maska[max(0, b1 - y1):max(0, b2 - y1), max(0, a1 - x1):max(0, a2 - x1)] = True
    return float(maska.mean())


# zakryte i wszystkie twarze na jednej klatce oraz rozmycia, ktore nie dotykaja zadnej twarzy
def porownaj_klatke(twarze, rozmycia, prog=PROG_ZAKRYCIA):
    pominiete = [twarz for twarz in twarze if zakrycie(twarz, rozmycia) < prog]
    zbedne = [r for r in rozmycia
              if not any(min(r[2], t[2]) > max(r[0], t[0]) and min(r[3], t[3]) > max(r[1], t[1]) for t in twarze)]
    return pominiete, zbedne


# ramki rozmycia dla kazdej klatki filmu, liczone tak samo jak w procesie twarzy brokera:
# wykrywanie co kilka klatek na zmniejszonej kopii, miedzy wykryciami tracker i ruch kamery, bez reportera
def rozmycia_w_filmie(film, silnik=None):
    from chillicenzo.potoki.broker.pracownik import rozmiar_kopii, wycinek_bgr, yuv_do_bgr
    from chillicenzo.potoki.wideo import tekst, twarze

    szer, wys, fps, _, zmniejsz_fps = opis_filmu(film)
    silnik = silnik or twarze.zrob_silnik()
    wektor = twarze.wektor_reportera(silnik, [])
    twarze.ustaw_rozmiar_wykrywania(silnik, szer, wys)
    kopia, skala = rozmiar_kopii(szer, wys, *twarze.rozmiar_wykrywania(szer, wys))
    ruch = tekst.RuchKamery()
    strumien = "pomiar-" + Path(film).stem
    try:
        for nr, yuv in enumerate(czytaj_yuv(film, szer, wys, zmniejsz_fps)):
            dx, dy, _ = ruch.zmierz(yuv[:wys])
            klatka = yuv_do_bgr(yuv, szer, wys, *kopia) if silnik.czy_wykrywanie(strumien) else None
            wynik = silnik.process_frame(
                klatka, wektor, stream_id=strumien, fps=fps, apply_blur=False, przesuniecie=(dx, dy),
                rozmiar=(szer, wys), skala=skala if kopia != (szer, wys) else None,
                wycinek=lambda x1, y1, x2, y2, yuv=yuv: wycinek_bgr(yuv, szer, wys, x1, y1, x2, y2))
            yield nr, yuv, [twarz["bbox"] for twarz in wynik if twarz["censor"]]
    finally:
        silnik.reset_stream(strumien)


# zwraca slownik z wynikiem; podglad=True zapisuje klatki z pominietymi twarzami (czerwone) i rozmyciami (zielone)
def ocen(film, silnik=None, podglad=True):
    oznaczenia = wczytaj_oznaczenia(film)
    klatki = oznaczenia["klatki"]
    sprawdzone = {nr for nr, k in klatki.items() if k["sprawdzone"]}
    # bez sprawdzonych klatek liczymy na samych podpowiedziach, ale to tylko wstepny wynik
    wstepny = not sprawdzone
    do_oceny = set(klatki) if wstepny else sprawdzone
    folder_podgladu = folder_filmu(film) / "pominiete"
    if podglad:
        folder_podgladu.mkdir(parents=True, exist_ok=True)
        for stary in folder_podgladu.glob("*.jpg"):
            stary.unlink()

    wszystkie = zakryte = zbedne = 0
    klatki_z_pominieciem = []
    for nr, yuv, rozmycia in rozmycia_w_filmie(film, silnik):
        if str(nr) not in do_oceny:
            continue
        twarze = [przytnij(twarz, yuv.shape[1], yuv.shape[0] * 2 // 3) for twarz in klatki[str(nr)]["twarze"]]
        pominiete, niepotrzebne = porownaj_klatke(twarze, rozmycia)
        wszystkie += len(twarze)
        zakryte += len(twarze) - len(pominiete)
        zbedne += len(niepotrzebne)
        if pominiete:
            klatki_z_pominieciem.append(nr)
            if podglad:
                obraz = cv2.cvtColor(yuv, cv2.COLOR_YUV2BGR_I420)
                for x1, y1, x2, y2 in rozmycia:
                    cv2.rectangle(obraz, (x1, y1), (x2, y2), (0, 220, 0), 3)
                for x1, y1, x2, y2 in pominiete:
                    cv2.rectangle(obraz, (x1, y1), (x2, y2), (0, 0, 255), 3)
                cv2.imencode(".jpg", obraz)[1].tofile(str(folder_podgladu / f"klatka_{nr:06d}.jpg"))
    return {
        "film": Path(film).name, "wstepny": wstepny, "klatki": len(do_oceny), "twarze": wszystkie,
        "zakryte": zakryte, "skutecznosc": zakryte / wszystkie if wszystkie else None,
        "zbedne_rozmycia": zbedne, "klatki_z_pominieciem": klatki_z_pominieciem,
    }


def wypisz_wynik(wynik):
    if wynik["skutecznosc"] is None:
        print(f"{wynik['film']}: na {wynik['klatki']} klatkach nie ma zaznaczonych twarzy, nie ma czego liczyć")
        return
    ocena = "SPEŁNIONY" if wynik["skutecznosc"] >= PROG_SKUTECZNOSCI else "NIESPEŁNIONY"
    rodzaj = "WSTĘPNIE (podpowiedzi niesprawdzone przez człowieka)" if wynik["wstepny"] else "na sprawdzonych klatkach"
    print(f"{wynik['film']}: {rodzaj}: zakryte {wynik['zakryte']}/{wynik['twarze']} twarzy na {wynik['klatki']} "
          f"klatkach = {wynik['skutecznosc'] * 100:.1f}% (próg {PROG_SKUTECZNOSCI * 100:.0f}%: {ocena})")
    print(f"  rozmycia poza zaznaczonymi twarzami: {wynik['zbedne_rozmycia']}")
    if wynik["klatki_z_pominieciem"]:
        print(f"  klatki z pominiętą twarzą: {wynik['klatki_z_pominieciem']}")


def main(argumenty=None):
    parser = argparse.ArgumentParser(description="Pomiar skuteczności wykrywania twarzy (próg 97%).")
    parser.add_argument("polecenie", choices=["przygotuj", "zaznacz", "ocen"])
    parser.add_argument("filmy", nargs="+")
    parser.add_argument("--ile", type=int, default=ILE_KLATEK, help="ile klatek wybrać z filmu (przygotuj)")
    opcje = parser.parse_args(argumenty)
    silnik = None
    for film in opcje.filmy:
        if opcje.polecenie == "przygotuj":
            przygotuj(film, opcje.ile)
        elif opcje.polecenie == "zaznacz":
            zaznacz(film)
        else:
            if silnik is None:
                from chillicenzo.potoki.wideo import twarze
                silnik = twarze.zrob_silnik()
            wypisz_wynik(ocen(film, silnik))
    return 0


if __name__ == "__main__":
    sys.exit(main())
