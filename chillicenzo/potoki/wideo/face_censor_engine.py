# silnik twarzy: wykrywanie (RetinaFace), sledzenie miedzy klatkami (FaceTracker)
# i rozpoznawanie, czy dana twarz to osoba chroniona, czyli reporter (ArcFace)
# silnik niczego nie zamazuje: dla kazdej klatki oddaje liste twarzy z ramka i flaga "censor",
# a zamazaniem zajmuje sie cenzor (broker/cenzor.c)
# po co sledzenie: wykrywanie jest drogie, wiec robimy je co kilka klatek, a pomiedzy nimi tracker
# przesuwa ramki; dzieki numerowi toru (track_id) wiemy tez, ze to ta sama osoba co klatke wczesniej,
# wiec reportera nie trzeba rozpoznawac od nowa na kazdej klatce
# w nazwach "bob" i "target" = osoba chroniona (reporter), ktorej twarzy NIE zamazujemy
# silnik tworzy i dostraja twarze.py (zrob_silnik): tam model dostaje karte graficzna i blokade

import os

import numpy as np
from insightface import model_zoo
from insightface.utils import ensure_available, face_align

from chillicenzo.potoki.wideo.retinaface import RetinaFace, sciezka_modelu

# o tyle mnozymy predkosc zgubionej twarzy przy kazdym kroku (0.5 = szybko staje w miejscu)
TLUMIENIE_ZGUBIONEJ = 0.5
# przez ile sekund po zgubieniu dalej rozmazujemy twarz w przewidzianym miejscu
SEKUNDY_ZGUBIONEJ = 1.0
# zgubiona twarz trzymamy tylko, jesli byla wykryta co najmniej tyle razy
MIN_WYKRYC = 2
# dodatkowy zapas ramki twarzy: czesc przesuniecia obrazu w tej klatce (rozmycie ruchem, niedokladny pomiar)
# film 1080p (wzorzec = wykrycie na kazdej klatce): odkryte twarze bez przesuwania za kamera 1,38%,
# z przesuwaniem i zapasem 0,5 - 0,69%, z zapasem 1,5 - 0,53% (rozmazane pole 11,2% -> 12,6%)
ZAPAS_RUCHU = 1.5
# co ile klatek porownujemy ze zdjeciami reportera twarz, ktora (jeszcze) nie zostala w nim rozpoznana
# 1 = przy kazdym wykryciu; rozpoznany reporter jest sprawdzany rzadziej (reverify_interval, 30 klatek)
# wczesniej obie co 30 klatek: nieudane pierwsze porownanie (twarz wjezdza w kadr, ruch, telefon przy twarzy)
# zostawialo reportera zakrytego na cala sekunde, a po trzech nieudanych pod rzad na kolejne
# pomiar (film 4K 71 s, 7 zdjec reportera): reporter zakryty w 294 z 1652 klatek, po zmianie w 32
PONOWNE_SPRAWDZENIE_OBCEGO = 1


class FaceTracker:
    """
    Lekki tracker IoU z predykcją przesunięcia w czystym NumPy.

    Tor (track) = jedna śledzona twarz: ramka `box`, prędkość `vel` (o ile ramka przesuwa się na krok),
    `lost` (ile wykryć z rzędu twarzy nie było) i `hits` (w ilu wykryciach była).
    Nowe wykrycie dopasowujemy do toru, którego przewidziana ramka najbardziej się z nim pokrywa (IoU).
    """
    # max_lost_blur = przez tyle wykryc oddajemy tez zgubiona twarz (w przewidzianym miejscu),
    # zeby jedno nieudane wykrycie (profil, ruch, zasloniecie) nie zostawialo twarzy bez rozmycia
    def __init__(self, iou_thresh=0.15, max_lost=30, max_lost_blur=15):
        self.iou_thresh = iou_thresh
        self.max_lost = max_lost
        self.max_lost_blur = max_lost_blur
        self.next_id = 1
        self.tracks = {}

    @staticmethod
    def _iou(a, b):
        x1, y1 = max(a[0], b[0]), max(a[1], b[1])
        x2, y2 = min(a[2], b[2]), min(a[3], b[3])
        inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
        area_a = (a[2] - a[0]) * (a[3] - a[1])
        area_b = (b[2] - b[0]) * (b[3] - b[1])
        return inter / (area_a + area_b - inter + 1e-6)

    # ruch kamery: wszystkie twarze w kadrze przesuwaja sie o tyle samo (dx, dy w pikselach),
    # wiec predkosc toru opisuje juz tylko wlasny ruch osoby
    def przesun(self, dx, dy):
        przesuniecie = np.array([dx, dy, dx, dy], dtype=np.float32)
        for t in self.tracks.values():
            t["box"] = t["box"] + przesuniecie

    # klatka z wykrywaniem: dopasowanie wykrytych twarzy do torow
    # zwraca liste (numer toru, ramka, punkty twarzy albo None dla twarzy zgubionej)
    def update(self, boxes, kpss):
        predicted = {tid: t["box"] + t["vel"] for tid, t in self.tracks.items()}
        results = []
        used_tids = set()

        for box, kps in zip(boxes, kpss):
            best_iou, best_tid = 0.0, None
            for tid, pred_box in predicted.items():
                if tid in used_tids:
                    continue
                score = self._iou(box, pred_box)
                if score > best_iou:
                    best_iou, best_tid = score, tid

            if best_iou >= self.iou_thresh and best_tid is not None:
                prev_box = self.tracks[best_tid]["box"]
                vel = 0.5 * (box - prev_box) + 0.5 * self.tracks[best_tid]["vel"]
                hits = self.tracks[best_tid].get("hits", 1) + 1
                self.tracks[best_tid] = {"box": box.copy(), "vel": vel, "lost": 0, "hits": hits}
                used_tids.add(best_tid)
                results.append((best_tid, box, kps))
            else:
                tid = self.next_id
                self.next_id += 1
                self.tracks[tid] = {
                    "box": box.copy(),
                    "vel": np.zeros(4, dtype=np.float32),
                    "lost": 0,
                    "hits": 1,  # w ilu wykryciach byla ta twarz
                }
                used_tids.add(tid)
                results.append((tid, box, kps))

        for tid in list(self.tracks):
            if tid not in used_tids:
                self.tracks[tid]["lost"] += 1
                self.tracks[tid]["box"] += self.tracks[tid]["vel"]
                # zgubiona twarz zwalnia, zeby ramka nie odjechala daleko od miejsca, gdzie byla
                self.tracks[tid]["vel"] = self.tracks[tid]["vel"] * TLUMIENIE_ZGUBIONEJ
                if self.tracks[tid]["lost"] > self.max_lost:
                    del self.tracks[tid]
                elif self.trzymaj_zgubiona(self.tracks[tid]):
                    # dalej rozmazujemy (bez punktow twarzy, wiec bez sprawdzania reportera)
                    results.append((tid, self.tracks[tid]["box"].copy(), None))

        return results

    # czy zgubiona twarz dalej rozmazujemy: tylko niedawno zgubiona i taka, ktora byla wykryta
    # co najmniej MIN_WYKRYC razy (pojedyncze falszywe wykrycie, np. buzia z nadruku na koszulce,
    # wisialoby inaczej rozmyte przez cala sekunde)
    def trzymaj_zgubiona(self, t):
        return t["lost"] <= self.max_lost_blur and t.get("hits", 1) >= MIN_WYKRYC

    # klatka bez wykrywania: przesuwamy ramki o predkosc torow (punktow twarzy nie ma, wiec None)
    def predict_step(self):
        results = []
        for tid, t in self.tracks.items():
            if t["lost"] == 0:
                t["box"] = t["box"] + t["vel"]
                results.append((tid, t["box"], None))
            elif self.trzymaj_zgubiona(t):
                # zgubiona niedawno: tez przesuwamy i oddajemy do rozmycia
                t["box"] = t["box"] + t["vel"]
                t["vel"] = t["vel"] * TLUMIENIE_ZGUBIONEJ
                results.append((tid, t["box"], None))
        return results


class FaceCensorEngine:
    """
    Wykrywanie twarzy i decyzja, które zamazać (wszystkie oprócz osoby chronionej).
    Obsługuje wiele niezależnych strumieni (stream_id): każdy ma własny tracker i pamięć rozpoznań.

    Najważniejsze parametry:
        gpu_device_id:        numer karty graficznej dla DirectML (wykrywanie).
        det_thresh:           od jakiej pewności uznajemy wykrycie za twarz; nisko (0.30), bo lepiej
                              zamazać coś, co twarzą nie jest, niż zostawić twarz odkrytą.
        detect_interval:      co ile klatek wykrywamy (pomiędzy nimi tracker przesuwa ramki).
        similarity_threshold: od jakiego podobieństwa do zdjęć uznajemy twarz za osobę chronioną.
        reverify_interval:    co ile klatek sprawdzamy jeszcze raz już rozpoznaną osobę chronioną.
        bob_lost_tolerance:   po tylu nieudanych sprawdzeniach z rzędu przestajemy ją odsłaniać.
        bbox_padding:         o jaką część boku powiększamy ramkę twarzy (włosy, uszy, broda).
        censor_policy:        "except_bob" = zamazujemy wszystkich oprócz osoby chronionej.
    """
    def __init__(
        self,
        model_pack: str = "buffalo_l",
        gpu_device_id: int = 0,
        det_size: tuple[int, int] = (800, 800),
        det_thresh: float = 0.30,
        detect_interval: int = 2,
        similarity_threshold: float = 0.38,
        reverify_interval: int = 30,
        bob_lost_tolerance: int = 3,
        bbox_padding: float = 0.25,
        censor_policy: str = "except_bob",
    ):
        self.detect_interval = detect_interval
        self.similarity_threshold = similarity_threshold
        self.reverify_interval = reverify_interval
        self.bob_lost_tolerance = bob_lost_tolerance
        self.bbox_padding = bbox_padding
        self.censor_policy = censor_policy

        det_providers = [("DmlExecutionProvider", {"device_id": gpu_device_id}), "CPUExecutionProvider"]
        # wykrywanie: RetinaFace (wczesniej SCRFD det_10g z paczki modeli)
        self.det_model = RetinaFace(
            sciezka_modelu(), providers=det_providers, input_size=det_size, det_thresh=det_thresh)

        # rozpoznawanie: ArcFace z paczki modeli (pobierana przy pierwszym uzyciu)
        # tutaj na procesorze; twarze.zrob_silnik zaraz podmienia sesje na karte graficzna
        katalog = ensure_available("models", model_pack)
        self.rec_model = model_zoo.get_model(
            os.path.join(katalog, "w600k_r50.onnx"), providers=["CPUExecutionProvider"])
        self.rec_model.prepare(-1)

        self._streams = {}

    def _get_stream_state(self, stream_id: str, fps: float = 30.0) -> dict:
        if stream_id not in self._streams:
            self._streams[stream_id] = {
                "frame_idx": 0,
                # max_lost_blur liczy wykrycia, a wykrywamy co detect_interval klatek
                "tracker": FaceTracker(
                    iou_thresh=0.15, max_lost=int(fps),
                    max_lost_blur=max(1, int(fps * SEKUNDY_ZGUBIONEJ / self.detect_interval)),
                ),
                "memory": {},
            }
        return self._streams[stream_id]

    # czy w nastepnej klatce tego strumienia bedzie wykrywanie (tylko wtedy potrzebny jest obraz)
    def czy_wykrywanie(self, stream_id: str = "default") -> bool:
        stan = self._streams.get(stream_id)
        return stan is None or stan["frame_idx"] % self.detect_interval == 0

    def reset_stream(self, stream_id: str = "default") -> None:
        """Zwalnia stan trackera dla zakończonego pliku lub rozłączonego RTSP."""
        self._streams.pop(stream_id, None)

    def compute_embedding(self, bgr_images: list[np.ndarray]) -> np.ndarray:
        """Generuje uśredniony, znormalizowany wektor 512D ze zdjęć osoby chronionej."""
        embeddings = []
        for img in bgr_images:
            bboxes, kpss = self.det_model.detect(img, max_num=1, metric="default")
            if bboxes.shape[0] == 0:
                continue
            aligned = face_align.norm_crop(img, landmark=kpss[0])
            emb = self.rec_model.get_feat(aligned).flatten()
            emb = emb / np.maximum(np.linalg.norm(emb), 1e-6)
            embeddings.append(emb)

        if not embeddings:
            raise ValueError("Nie wykryto żadnej twarzy na przekazanych zdjęciach referencyjnych.")

        mean_emb = np.mean(embeddings, axis=0)
        return (mean_emb / np.maximum(np.linalg.norm(mean_emb), 1e-6)).astype(np.float32)

    @staticmethod
    def _pad_and_clip(box, img_w: int, img_h: int, pad: float) -> tuple[int, int, int, int]:
        x1, y1, x2, y2 = box
        w, h = x2 - x1, y2 - y1
        px, py = w * pad, h * pad
        return (
            max(0, int(x1 - px)),
            max(0, int(y1 - py)),
            min(img_w, int(x2 + px)),
            min(img_h, int(y2 + py)),
        )

    # twarz 112x112 do rozpoznawania z wycinka pelnej klatki (zamiast z calej klatki BGR)
    # norm_crop ustawia 5 punktow twarzy we wzorcu 112x112, w ktorym punkty zajmuja ok. 1/3 boku,
    # wiec zapas 3 x rozpietosc punktow z kazdej strony z nadwyzka miesci caly obraz wyjsciowy
    # (poza klatka i tak jest czarne, tak jak przy calej klatce)
    @staticmethod
    def _wyrownaj_z_wycinka(wycinek, kps):
        kps = np.asarray(kps, dtype=np.float32)
        lo, hi = kps.min(axis=0), kps.max(axis=0)
        zapas = 3.0 * float(max(hi - lo)) + 8.0
        obraz, (x0, y0) = wycinek(int(np.floor(lo[0] - zapas)), int(np.floor(lo[1] - zapas)),
                                  int(np.ceil(hi[0] + zapas)), int(np.ceil(hi[1] + zapas)))
        return face_align.norm_crop(obraz, landmark=kps - np.array([x0, y0], dtype=np.float32))

    def process_frame(
        self,
        frame: np.ndarray,
        target_embedding: np.ndarray,
        stream_id: str = "default",
        fps: float = 30.0,
        przesuniecie=None,
        rozmiar=None,
        skala=None,
        wycinek=None,
    ) -> list[dict]:
        """
        Przetwarza pojedynczą klatkę BGR (klatki jednego strumienia trzeba podawać po kolei).
        Zwraca listę wykrytych twarzy ze współrzędnymi (piksele i znormalizowane 0..1)
        oraz flagą `censor` (True = zamazać). Samej klatki nie zmienia.
        target_embedding = wektor cech osoby chronionej (same zera = nikogo nie chronimy).
        przesuniecie = (dx, dy) obrazu względem poprzedniej klatki (ruch kamery) albo None.
        frame może być None w klatce bez wykrywania (patrz czy_wykrywanie), wtedy rozmiar = (szer, wys).
        skala = (sx, sy): frame to zmniejszona kopia klatki o rozmiarze `rozmiar` (tylko do wykrywania),
        ramki i punkty z wykrycia mnożymy przez skalę, żeby pasowały do pełnej klatki.
        wycinek = funkcja (x1, y1, x2, y2) -> (obraz BGR, (x0, y0)) z pełnej klatki: twarz do rozpoznawania
        wycinamy z pełnej rozdzielczości, a nie ze zmniejszonej kopii.
        """
        if skala is not None:
            w, h = rozmiar
        elif frame is not None:
            h, w = frame.shape[:2]
        else:
            w, h = rozmiar
        state_obj = self._get_stream_state(stream_id, fps=fps)
        frame_idx = state_obj["frame_idx"]
        tracker = state_obj["tracker"]
        memory = state_obj["memory"]

        zapas_ruchu = 0.0
        if przesuniecie is not None:
            tracker.przesun(*przesuniecie)
            zapas_ruchu = ZAPAS_RUCHU * float(np.hypot(*przesuniecie))

        if frame_idx % self.detect_interval == 0:
            if frame is None:
                raise ValueError("Klatka z wykrywaniem twarzy wymaga obrazu (patrz czy_wykrywanie).")
            bboxes, kpss = self.det_model.detect(frame, max_num=0, metric="default")
            if skala is not None and bboxes.shape[0] > 0:
                sx, sy = skala
                bboxes = bboxes.copy()
                bboxes[:, [0, 2]] *= sx
                bboxes[:, [1, 3]] *= sy
                if kpss is not None:
                    kpss = kpss * np.array([sx, sy], dtype=np.float32)
            boxes = bboxes[:, :4] if bboxes.shape[0] > 0 else np.empty((0, 4), dtype=np.float32)
            landmarks = kpss if bboxes.shape[0] > 0 else []
            tracked_faces = tracker.update(boxes, landmarks)
        else:
            tracked_faces = tracker.predict_step()

        # bez zdjec reportera (wektor z samych zer) nikt nie zostanie rozpoznany, wiec nie ma po co sprawdzac czesciej
        jest_reporter = target_embedding is not None and bool(np.any(target_embedding))
        verify_jobs = []
        for tid, box, kps in tracked_faces:
            t_state = memory.get(tid)
            odstep = self.reverify_interval
            if jest_reporter and t_state is not None and not t_state["is_bob"]:
                odstep = min(odstep, PONOWNE_SPRAWDZENIE_OBCEGO)
            needs_verify = t_state is None or (frame_idx - t_state["last_verified"]) >= odstep
            if needs_verify and kps is not None:
                try:
                    if wycinek is not None:
                        aligned = self._wyrownaj_z_wycinka(wycinek, kps)
                    elif skala is not None:
                        aligned = face_align.norm_crop(
                            frame, landmark=np.asarray(kps, np.float32) / np.array(skala, np.float32))
                    else:
                        aligned = face_align.norm_crop(frame, landmark=kps)
                    verify_jobs.append((tid, aligned))
                except Exception:
                    # nie udalo sie wyciac twarzy (np. punkty poza kadrem): nie przerywamy filmu,
                    # twarz zostaje nierozpoznana, czyli zamazana (bezpieczniejsza strona)
                    pass
            elif t_state is None:
                memory[tid] = {"is_bob": False, "score": 0.0, "last_verified": -999, "fail_streak": 1}

        # wszystkie twarze do sprawdzenia porownujemy ze zdjeciami osoby chronionej:
        # wektory maja dlugosc 1, wiec iloczyn skalarny to podobienstwo cosinusowe (1 = ta sama twarz)
        if verify_jobs:
            crops = [job[1] for job in verify_jobs]
            embs = self.rec_model.get_feat(crops)
            norms = np.linalg.norm(embs, axis=1, keepdims=True)
            embs = embs / np.maximum(norms, 1e-6)
            scores = np.dot(embs, target_embedding)

            for (tid, _), score in zip(verify_jobs, scores):
                score = float(score)
                matched = score >= self.similarity_threshold
                t_state = memory.get(tid)
                if t_state is None:
                    memory[tid] = {
                        "is_bob": matched,
                        "score": score,
                        "last_verified": frame_idx,
                        "fail_streak": 0 if matched else 1,
                    }
                else:
                    if matched:
                        t_state["is_bob"] = True
                        t_state["score"] = score
                        t_state["fail_streak"] = 0
                    else:
                        t_state["fail_streak"] += 1
                        t_state["score"] = score
                        if t_state["fail_streak"] >= self.bob_lost_tolerance:
                            t_state["is_bob"] = False
                    t_state["last_verified"] = frame_idx

        # wynik: kazda sledzona twarz z ramka powiekszona o zapas i przycieta do klatki
        results = []
        for tid, box, _ in tracked_faces:
            current = memory[tid]
            should_censor = (not current["is_bob"]) if self.censor_policy == "except_bob" else current["is_bob"]
            if zapas_ruchu:
                box = np.asarray(box, dtype=np.float32) + np.array(
                    [-zapas_ruchu, -zapas_ruchu, zapas_ruchu, zapas_ruchu], dtype=np.float32)
            x1, y1, x2, y2 = self._pad_and_clip(box, w, h, self.bbox_padding)

            results.append({
                "track_id": int(tid),
                "bbox": [x1, y1, x2, y2],
                "bbox_norm": [round(x1 / w, 5), round(y1 / h, 5), round(x2 / w, 5), round(y2 / h, 5)],
                "is_target": bool(current["is_bob"]),
                "censor": bool(should_censor),
                "score": round(float(current["score"]), 4),
            })

        state_obj["frame_idx"] += 1
        return results
