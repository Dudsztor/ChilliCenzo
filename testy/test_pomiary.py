# pomiar skutecznosci twarzy: liczenie zakrycia i okno do zaznaczania (bez modeli i bez filmu)

import cv2

from chillicenzo.pomiary import twarze as pomiar


def test_wybierz_klatki():
    assert pomiar.wybierz_klatki(100, 4) == [12, 37, 62, 87]
    assert pomiar.wybierz_klatki(3, 60) == [0, 1, 2]  # krotki film: wszystkie klatki


# twarz jest zakryta, jak rozmycia (razem) zakrywaja co najmniej 70% jej ramki
def test_zakrycie_i_porownanie():
    twarz = [100, 100, 200, 200]
    assert pomiar.zakrycie(twarz, []) == 0
    assert pomiar.zakrycie(twarz, [[50, 50, 250, 250]]) == 1
    assert abs(pomiar.zakrycie(twarz, [[100, 100, 150, 200]]) - 0.5) < 1e-6
    # dwa rozmycia nakladajace sie na siebie nie licza sie podwojnie
    assert abs(pomiar.zakrycie(twarz, [[100, 100, 150, 200], [120, 100, 160, 200]]) - 0.6) < 1e-6

    pominiete, zbedne = pomiar.porownaj_klatke(
        [twarz, [300, 300, 340, 340]], [[90, 90, 210, 210], [500, 500, 550, 550]])
    assert pominiete == [[300, 300, 340, 340]]
    assert zbedne == [[500, 500, 550, 550]]


# twarz ucieta krawedzia kadru: ramka wychodzaca poza obraz jest przycinana, wiec rozmycie do krawedzi wystarcza
def test_przytnij():
    twarz = pomiar.przytnij([900, -60, 1100, 120], 1000, 500)
    assert twarz == [900, 0, 1000, 120]
    assert pomiar.zakrycie(twarz, [[850, 0, 1000, 150]]) == 1


# okno: przeciagniecie dodaje ramke, prawy przycisk usuwa, spacja zatwierdza klatke
def test_zaznaczanie():
    oznaczenia = {"klatki": {"10": {"twarze": [[10, 10, 50, 50]], "sprawdzone": True},
                             "20": {"twarze": [[100, 100, 300, 300], [150, 150, 200, 200]], "sprawdzone": False}}}
    stan = pomiar.Zaznaczanie(oznaczenia)
    assert stan.numery[stan.ktora] == "20"  # pierwsza niesprawdzona
    stan.skala = 2.0  # okno 2x mniejsze od klatki

    stan.mysz(cv2.EVENT_LBUTTONDOWN, 200, 20)
    stan.mysz(cv2.EVENT_MOUSEMOVE, 230, 40)
    assert stan.rysuj(__import__("numpy").zeros((400, 800, 3), "uint8")).any()
    stan.mysz(cv2.EVENT_LBUTTONUP, 250, 60)
    assert oznaczenia["klatki"]["20"]["twarze"][-1] == [400, 40, 500, 120]
    # samo klikniecie nic nie dodaje
    stan.mysz(cv2.EVENT_LBUTTONDOWN, 5, 5)
    stan.mysz(cv2.EVENT_LBUTTONUP, 5, 5)
    assert len(oznaczenia["klatki"]["20"]["twarze"]) == 3
    # prawy przycisk w miejscu dwoch ramek usuwa mniejsza
    stan.mysz(cv2.EVENT_RBUTTONDOWN, 85, 85)
    assert oznaczenia["klatki"]["20"]["twarze"] == [[100, 100, 300, 300], [400, 40, 500, 120]]

    assert stan.klawisz(ord("a")) and stan.numery[stan.ktora] == "10"
    assert stan.klawisz(ord(" ")) and stan.numery[stan.ktora] == "20"
    assert stan.klawisz(ord(" ")) is False  # ostatnia klatka: koniec
    assert oznaczenia["klatki"]["20"]["sprawdzone"]
    assert stan.klawisz(ord("q")) is False
