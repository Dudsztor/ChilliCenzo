# ChilliCenzo – podsumowanie projektu

Stan na 2026-12-02 (gałąź `merging`). Opis powstał na podstawie kodu w repozytorium. Szczegóły samego przetwarzania filmu (liczby, wątki, pomiary) są też w [JAK_TO_DZIALA.md](JAK_TO_DZIALA.md).

## 1. Co to jest

ChilliCenzo to aplikacja desktopowa (Python 3.11, PySide6) do anonimizacji nagrań wideo. Z wgranego filmu robi ocenzurowaną kopię, w której:

- **twarze** są zamienione na pikselozę (oprócz wybranego reportera, czyli osoby z mikrofonem),
- **tekst w kadrze** (kartki, napisy, tablice) jest zamieniony na pikselozę,
- **głos** wszystkich osób jest przesunięty o kilka półtonów,
- **dane osobowe w mowie** (imiona i nazwiska, telefony, PESEL, NIP, REGON, adresy, e-maile) są wyciszone.

Gotowy film czeka na akceptację. Dopiero zaakceptowany wynik można zapisać poza magazynem.

Wszystko liczy się lokalnie, na komputerze użytkownika. Nic nie jest wysyłane do internetu, poza jednorazowym pobraniem modeli przy pierwszym użyciu.

## 2. Wymagania i instalacja

- **System:** Windows 10/11 (kod korzysta z DirectML i z rur Windows).
- **Python:** 3.11 (`py -3.11`).
- **FFmpeg:** `ffmpeg` i `ffprobe` w PATH, pełny build z filtrem `rubberband` (np. gyan.dev).
- **Karta graficzna:**
  - dowolna karta z DirectML wystarcza do twarzy i tekstu,
  - NVIDIA dodatkowo przyspiesza rozpoznawanie mowy (CUDA) i kodowanie wyniku (NVENC),
  - bez karty wszystko liczy procesor, tylko wolniej.
- **Paczki:** `requirements.txt` ma tylko PySide6 i numpy. Modele instaluje się osobno według README:
  - `opencv-python`, `insightface`, `faster-whisper`, `spacy`,
  - `rapidocr_onnxruntime` (bez zależności) z `pyclipper`, `shapely`, `PyYAML`, `six`,
  - `onnxruntime-directml` zamiast zwykłego `onnxruntime` (po każdej instalacji InsightFace lub faster-whisper trzeba go podmienić jeszcze raz),
  - modele spaCy, polski i angielski: `python -m spacy download pl_core_news_lg` oraz `en_core_web_md`,
  - opcjonalnie biblioteki CUDA dla Whispera: `nvidia-cublas-cu12`, `nvidia-cudnn-cu12==9.*`.
- **Modele pobierane same przy pierwszym użyciu:**
  - RetinaFace (ok. 12,5 MB) i InsightFace `buffalo_l` (ok. 280 MB) do `~/.insightface`,
  - Whisper `small` (ok. 480 MB) do `~/.cache/huggingface`.
  - RapidOCR ma modele w paczce.

**Uruchomienie:** `py -3.11 app.py`
**Testy:** `py -3.11 -m pytest` (75 testów; te, które potrzebują FFmpeg, są pomijane, gdy go nie ma).

## 3. Struktura repozytorium

```
app.py                          start programu: logi, naprawa magazynu, logowanie, okno główne
chillicenzo/
  kontrakty.py                  wspólne stałe (role, statusy), klasy danych i interfejsy modułów
  atrapy.py                     atrapy modułów (m.in. logowanie admina), bez modeli
  logi.py                       logi do pliku logi/chillicenzo.log
  gui/
    okno_logowania.py           login, hasło, kod 2FA
    okno_glowne.py              zakładki
    zakladka_zadania.py         lista filmów, wgrywanie, usuwanie, zapis wyniku
    zakladka_nowe_zadanie.py    wybór filmu i opcji, start przetwarzania
    zakladka_do_akceptacji.py   podgląd wyniku, Akceptuj / Odrzuć
    zakladka_archiwum.py        spis oryginałów
    zakladka_reporterzy.py      lista reporterów i ich zdjęć
  dane/
    magazyn.py                  filmy: lista w JSON, pliki w folderze magazyn/
    reporterzy.py               reporterzy: lista w JSON, zdjęcia w magazyn/reporterzy/
  uslugi/
    zadania.py                  menedżer zadań: statusy, przetworzenie przez brokera, decyzja
  potoki/
    ffmpeg.py                   ffprobe, dekodowanie, kodowanie, dźwięk
    broker/
      broker.c, protokol.h      broker (C): klatki naraz do twarzy i tekstu, kolejność, statystyki
      producent.c               film -> strumień RTSP -> klatki i dźwięk w pamięci wspólnej
      cenzor.c, wyjscie.c       pikselizacja ramek, klatki po kolei do kodera ffmpeg
      pracownik.py, wspolne.py  procesy z modelami (twarze, tekst, mowa) i protokół w Pythonie
      uruchom.py                uruchomienie całego zadania przez brokera (używa go zadania.py)
    wideo/
      przebieg.py               stare przetwarzanie w jednym procesie (konsola i testy)
      face_censor_engine.py     model twarzy zespołu (wykrywanie, tracker, reporter, rozmycie)
      twarze.py                 nakładki na model twarzy (karta, rozmiary, wektor reportera)
      tekst.py                  tekst w kadrze (RapidOCR): wykrywanie, odczyt, bloki, rozmycie
      __main__.py               uruchomienie potoku wideo z konsoli
    audio/
      audio_censor_engine.py    model mowy zespołu (Whisper + wykrywanie danych osobowych)
      pii_detector.py           wykrywanie danych osobowych: spaCy + wzorce regex
      reguly.py                 nasze dodatkowe reguły (liczby, e-maile, „nazywam się”)
      glos.py                   wczytanie modelu mowy, przedziały do wyciszenia, filtr ffmpeg
  pomiary/                      (puste) miejsce na skrypty skuteczności
testy/                          testy pytest
tests/, tests_win/              prototypy zespołu (broker w C, RTSP, workery); aplikacja używa
                                własnej wersji w chillicenzo/potoki/broker/
voice/                          wcześniejsza kopia modułu mowy (wersja w chillicenzo/potoki/audio jest nowsza)
magazyn/, logi/                 dane użytkownika i logi, w .gitignore
```

**Zasada zespołu:** moduły rozmawiają ze sobą przez typy z `kontrakty.py`. Każdy może pracować na atrapach z `atrapy.py`, a zmiana kontraktów wymaga zgody pozostałych osób.

## 4. Start programu (`app.py`)

1. **Logi:** `ustaw_logi()` zapisuje logi do `logi/chillicenzo.log`:
   - plik po 1 MB, trzymamy 5 starych,
   - nieobsłużone błędy też trafiają do pliku,
   - biblioteki piszą tylko ostrzeżenia.
2. **Naprawa magazynu:** `magazyn.napraw_po_przerwaniu()` naprawia magazyn po przerwanym przetwarzaniu:
   - film ze statusem `PRZETWARZANIE` (program zamknięty w trakcie) wraca do `OCZEKUJE` z opisem błędu,
   - pliki wideo w magazynie, których nie ma na liście (niedokończone wyniki), są usuwane.
3. **Logowanie:** okno logowania. Kto je zamknie, kończy program.
4. **Modele w tle:** po zalogowaniu osobny wątek wczytuje modele (twarze, tekst, mowa) i je rozgrzewa, żeby pierwsze zadanie nie czekało.
5. **Okno główne** z zakładkami.

## 5. Logowanie i konta

- **Okno logowania:**
  - pola: login, hasło i 6-cyfrowy kod 2FA (w pole kodu da się wpisać tylko cyfry),
  - Enter = „Zaloguj”,
  - błąd jest pokazany pogrubionym tekstem „Błąd: …” (nie samym kolorem, ze względu na kontrast i WCAG),
  - po błędnym kodzie pole kodu się czyści.
- **Obecnie działa atrapa** (`AtrapaUwierzytelniania`):
  - są dwa konta z dowolnym hasłem i kodem `000000`: `admin` (wszystkie zakładki) i `archiwum` (tylko „Archiwum”, jako jedyne może odtwarzać oryginały),
  - użytkownik dostaje rolę `ADMIN` i widzi wszystkie zakładki.
- **Prawdziwe logowanie** (hasła, prawdziwe 2FA, blokady kont) ma zastąpić atrapę jedną linijką w `app.py`. Kontrakt `Uwierzytelnianie.zaloguj()` jest już gotowy.
- **Role:** w kontraktach są jeszcze `OPERATOR` i `ZATWIERDZAJĄCY`, ale używane są tylko `ADMIN` i `ARCHIWUM`.

## 6. Okno główne i zakładki

U góry widać, kto jest zalogowany. `Ctrl+Tab` przełącza zakładki, a po wejściu na zakładkę jej dane są wczytywane na nowo. Okna nie da się zamknąć w trakcie wgrywania ani przetwarzania (pojawia się komunikat), żeby nie urwać wątku w połowie.

### 6.1 Zadania

- **Tabela filmów:** nazwa, status, długość (m:ss), rozdzielczość, kodek, data dodania.
- **Wgraj film:**
  - wybór pliku `.mp4` lub `.mov`,
  - kopiowanie do magazynu w osobnym wątku (okno nie zamarza, widać pasek „w ruchu”),
  - błędy (zły kodek, za długi film, brak miejsca) pokazują się w okienku.
- **Usuń zaznaczony:**
  - usuwa oryginał i wynik, po pytaniu „Czy na pewno”,
  - filmu w trakcie przetwarzania nie da się usunąć,
  - jeśli plik jest otwarty w innym programie, pojawia się czytelny komunikat.
- **Zapisz wynik…:**
  - działa tylko dla filmu `ZAAKCEPTOWANY`,
  - kopiuje wynik w wybrane miejsce z proponowaną nazwą `<oryginał>_ocenzurowany.mp4/.mov`.

### 6.2 Nowe zadanie

- **Film:** jeden z wgranych (status `OCZEKUJE` albo `ODRZUCONY`, czyli do ponownego przetworzenia). Nowe filmy wgrywa się w zakładce „Zadania”.
- **Co anonimizować:**
  - pola wyboru Twarze, Tekst i tablice, Głos,
  - przesunięcie głosu od −12 do +12 półtonów (domyślnie +4).
- **Reporter:**
  - lista z zakładki „Reporterzy”,
  - „brak” = rozmazujemy wszystkie twarze.
- **Wynik:**
  - format MP4 albo MOV,
  - rozdzielczość: jak w oryginale, 720p, 1080p, 1440p albo 4K.
- **Sprawdzenie ustawień** (`UstawieniaZadania.bledy()`):
  - musi być wybrana co najmniej jedna opcja,
  - reporter może mieć najwyżej 15 zdjęć,
  - format tylko mp4/mov,
  - rozdzielczość od 1280×720 do 3840×2160.
- **Start:**
  - przetwarzanie idzie w osobnym wątku `QThread`,
  - pasek pokazuje procent, a tabela w „Zadaniach” odświeża się od razu,
  - błąd pokazuje się w okienku, a film wraca do `OCZEKUJE` z opisem błędu.
- **Osobny dźwięk MP3:** w „Nowe zadanie” można dodać plik MP3 – obraz jest wtedy z filmu MP4/MOV, a dźwięk z MP3 (przycięty do długości filmu).
- **Transmisja na żywo:** w oknie jest dopisek „Etap 6”. Na razie przetwarzamy tylko pliki.

### 6.3 Do akceptacji

- **Lista:** filmy ze statusem `DO_AKCEPTACJI`.
- **Odtwarzacz** (QMediaPlayer) z przyciskiem Odtwórz/Pauza, suwakiem i czasem:
  - pokazuje tylko wynik, oryginałów tu nie ma,
  - dźwięk idzie zawsze na obecne domyślne wyjście Windows (po zmianie urządzenia lub podłączeniu słuchawek odtwarzacz sam się przełącza).
- **Informacje o filmie:** rozdzielczość, liczba rozmazanych twarzy, liczba klatek z tekstem, czas przetwarzania i lista wyciszeń, np. „PHONE 38.4–39.8 s”. Same słowa nie są pokazywane, bo to dane osobowe.
- **Akceptuj** → `ZAAKCEPTOWANY` (wynik można zapisać w „Zadaniach”).
- **Odrzuć** (z potwierdzeniem) → `ODRZUCONY` (film wraca do wyboru w „Nowym zadaniu”).
- **Zapis decyzji:** login osoby, która podjęła decyzję, trafia do pola `decyzja`.
- **Zwalnianie pliku:** przy decyzji i przy wyjściu z zakładki odtwarzacz zwalnia plik, żeby dało się go potem usunąć.

### 6.4 Archiwum

Tylko spis oryginalnych (nieocenzurowanych) filmów z magazynu: nazwa, data, długość, rozdzielczość, kodek, status. Bez odtwarzania i bez pobierania oryginałów.

### 6.5 Reporterzy

- **Lista reporterów:** nazwa i liczba zdjęć.
- **Dodawanie:**
  - nazwa i od 1 do 15 zdjęć twarzy (JPG/JPEG/JPE/JFIF, PNG, BMP, WEBP),
  - nazwy nie mogą się powtarzać.
- **Usuwanie:** po potwierdzeniu, razem ze zdjęciami.
- **Użycie:** twarz reportera wybranego w nowym zadaniu nie jest rozmazywana.

### 6.6 Statystyki, Ustawienia i retencja

Są tylko napisami „powstanie w Etapie 5”.

## 7. Magazyn i dane (`dane/`)

- **Miejsce:** folder `magazyn/` w katalogu projektu.
- **Lista filmów:** `magazyn/filmy.json`.
  - Każdy wpis to słownik z polami: `nazwa` (oryginalna nazwa pliku), `plik` (losowa nazwa w magazynie), `dlugosc`, `rozdzielczosc`, `kodek`, `status`, `dodano`.
  - Po przetworzeniu dochodzą: `wynik`, `ustawienia`, `twarze`, `klatki_z_tekstem`, `wyciszenia`, `wyciszone`, `czas_przetwarzania`, `blad`, `decyzja`.
- **Sprawdzenie przy wgrywaniu** (wymagania DIW): rozszerzenie `.mp4`/`.mov`, kodek H.264 lub H.265 (z ffprobe), długość najwyżej 30 minut.
- **Nazwy plików:** pliki dostają losowe nazwy (uuid), więc dwa filmy o tej samej nazwie się nie nadpiszą.
- **Bezpieczny zapis listy:**
  - lista jest zapisywana najpierw do pliku `.tmp`, a potem podmieniana, więc awaria w trakcie zapisu nie psuje listy,
  - uszkodzona lista daje błąd `BladMagazynu` i nie jest nadpisywana.
- **Reporterzy:** `magazyn/reporterzy.json`, a zdjęcia w `magazyn/reporterzy/<id>/` (też pod losowymi nazwami).
- **Szyfrowanie:** magazyn jest zaszyfrowany AES-256-GCM (kawałki po 1 MB, każdy z własnym nonce i tagiem). Baza SQLite jest jeszcze zaplanowana – lista filmów to zaszyfrowany plik JSON.
- **Prywatność w logach:** w logach są tylko wewnętrzne nazwy plików, czasy i liczby. Nie ma tam nazw plików użytkownika, odczytanego tekstu ani słów z mowy.

## 8. Menedżer zadań (`uslugi/zadania.py`)

- **Modele:**
  - wczytywane raz, z blokadą, więc wątek w tle i zadanie nie wczytają tego samego dwa razy,
  - błąd wczytania trafia tylko do logów, a użytkownik zobaczy go przy zadaniu, które potrzebuje danego modelu.
- **Rozgrzewanie:**
  - wykrywanie twarzy i tekstu na pustych klatkach w 5 rozmiarach (4K, 1080p, 720p, 576p, pionowy 1080×1920) oraz rozpoznawanie twarzy,
  - DirectML przy pierwszej klatce nowego rozmiaru kompiluje model (ok. 2 s), więc dzieje się to przed filmem, a nie w trakcie.
- **`utworz_zadanie` / `ustaw_zadanie`:** wgranie filmu (lub wybór wgranego) i zapisanie ustawień przy filmie.
- **`przetworz_zadanie`:**
  1. usuwa stary wynik (przy ponownym przetwarzaniu),
  2. ustawia status `PRZETWARZANIE`,
  3. liczy wektor reportera ze zdjęć,
  4. wywołuje `przetworz_film`,
  5. przy sukcesie ustawia `DO_AKCEPTACJI` i statystyki,
  6. przy błędzie usuwa niedokończony wynik i wraca do `OCZEKUJE` z opisem błędu.
- **`zdecyduj`:** decyzja zatwierdzającego, możliwa tylko dla filmu `DO_AKCEPTACJI`.

**Statusy:**

```
OCZEKUJE ──Start──> PRZETWARZANIE ──sukces──> DO_AKCEPTACJI ──Akceptuj──> ZAAKCEPTOWANY
   ^                     │                          │
   └──────błąd───────────┘                          └──Odrzuć──> ODRZUCONY ──Start──> PRZETWARZANIE
```

## 9. Przetwarzanie filmu (`potoki/wideo/przebieg.py`)

> Od 2026-12-02 aplikacja przetwarza filmy przez brokera (`potoki/broker/`, opis w JAK_TO_DZIALA.md, rozdział „Broker”). Ten rozdział opisuje stare przetwarzanie w jednym procesie, które zostało dla konsoli i testów.

### 9.1 Przegląd

1. `ffprobe` czyta rozmiar, liczbę klatek na sekundę i długość. Filmy powyżej 30 kl/s są przetwarzane i zapisywane w 30 kl/s.
2. Jeśli zmieniamy głos, od razu rusza wątek mowy. Obraz jest wtedy zapisywany najpierw bez dźwięku, do pliku tymczasowego `_obraz`.
3. Klatki przechodzą przez kolejne wątki:
   - odczyt (ffmpeg),
   - twarze (wykrywanie, śledzenie i rozmycie, plus kopia klatki do szukania tekstu),
   - tekst (wykrywanie na karcie i odczyt na procesorze, w dwóch osobnych wątkach),
   - główny (rozmazanie tekstu i kolejność klatek),
   - zapis (ffmpeg).
4. Na końcu dołączamy dźwięk: przygotowany z filtrem (zmiana głosu i wyciszenia) albo oryginalny.
5. Funkcja zwraca statystyki: liczbę klatek, rozmazanych twarzy (torów), klatek z tekstem i wyciszeń oraz listę wyciszeń (rodzaj i czas).

| Wątek | Co robi | Gdzie liczy |
|---|---|---|
| odczyt | ffmpeg → klatki (do 8 klatek do przodu) | procesor |
| twarze | wykrywanie, śledzenie, reporter, rozmycie; kopia klatki do tekstu | karta (DirectML) i procesor |
| tekst: wykrywanie | DBNet: gdzie jest coś, co wygląda na tekst | karta (DirectML) |
| tekst: odczyt | odczyt ramek i decyzja, czy to napis | procesor |
| główny | czeka na ramki tekstu, rozmazuje tekst, oddaje klatki do zapisu | procesor |
| zapis | BGR → yuv420p → ffmpeg (NVENC albo x264) | procesor i koder na karcie |
| mowa | Whisper, dane osobowe, przygotowanie dźwięku | karta (CUDA) albo procesor |

- **Blokada karty:** wykrywanie twarzy, rozpoznawanie twarzy i wykrywanie tekstu biorą jedną blokadę `BLOKADA_KARTY`, bo dwa modele DirectML liczone naraz z różnych wątków wywracały program. Whisper liczy przez CUDA i tej blokady nie potrzebuje.
- **Po błędzie** w dowolnym miejscu ffmpeg zapisu jest zabijany, pliki tymczasowe są usuwane, wątki zamykane, a stan toru twarzy w modelu czyszczony.
- **Postęp** jest zgłaszany do okna co 1% (do 98%, a 100% dopiero po dołączeniu dźwięku). Do logów co 10% trafia szybkość, pozostały czas i czas każdego etapu na klatkę.

### 9.2 Odczyt i zapis (`potoki/ffmpeg.py`)

- **Odczyt:**
  - ffmpeg dekoduje na procesorze do surowego `yuv420p`,
  - rura Windows ma powiększony bufor 1 MB (przy 4K z 47 do 64 kl/s),
  - `cv2.cvtColor` zamienia obraz na BGR, a jeden bufor jest używany dla wszystkich klatek,
  - `-fps_mode passthrough` sprawia, że każda klatka pojawia się raz (filmy z telefonu mają zmienną liczbę klatek).
- **Zapis:**
  - osobny wątek zamienia klatki na `yuv420p` i wysyła je rurą do ffmpeg,
  - koder: NVENC H.264 (preset p4, cq 23) do 4096 px, jeśli działa (sprawdzane raz na czarnych klatkach), a w przeciwnym razie x264 veryfast crf 20,
  - opcjonalne skalowanie do wybranej rozdzielczości, dźwięk AAC,
  - błędy ffmpeg trafiają do pliku tymczasowego, żeby rura się nie zapchała.
- **Dźwięk:**
  - `ma_dzwiek`/`czytaj_dzwiek` dają mono f32 16 kHz dla Whispera,
  - `przygotuj_dzwiek` koduje dźwięk z filtrem do AAC,
  - `dolacz_dzwiek` łączy go z obrazem bez ponownego kodowania (`-c copy`), co trwa ok. 0,1 s.

### 9.3 Twarze (`twarze.py` + `face_censor_engine.py`)

- **Rozmiar wykrywania:** dłuższy bok jest zmniejszany do 800 px, a wymiary zaokrąglane do wielokrotności 32: 1080p i 4K → 800×448, film pionowy → 448×800. Model nie liczy więc pustego czarnego pasa kwadratu 800×800 (8 ms zamiast 14 ms). Zmniejszanie dzieje się jeszcze przed blokadą karty.
- **Wykrywanie:** RetinaFace (MobileNetV2), próg 0,30, co 2. klatkę. Pomiędzy wykryciami tracker przesuwa ramki o przewidywaną prędkość.
- **Tracker (IoU ≥ 0,15):**
  - tor bez wykrycia jest pamiętany ok. 1 s,
  - twarz chwilowo zgubiona jest **dalej rozmazywana przez 1 s** w przewidzianym miejscu, z prędkością malejącą o połowę co krok,
  - dotyczy to tylko twarzy wykrytych co najmniej 2 razy, żeby pojedyncze fałszywe wykrycie (np. nadruk) nie wisiało rozmyte.
- **Reporter:**
  - ArcFace na karcie liczy wektor cech z twarzy wyciętej z pełnej klatki (112×112, wyrównanej według oczu, nosa i ust),
  - podobieństwo ≥ 0,38 oznacza reportera,
  - sprawdzamy nową twarz, a potem co 30 klatek,
  - po 3 nieudanych sprawdzeniach z rzędu twarz przestaje być reporterem.
- **Wektor reportera:**
  - średnia z jego zdjęć, każde zdjęcie wykrywane w rozmiarze 800×448 albo 448×800 (tym, w którym twarz wychodzi większa),
  - zdjęcie bez twarzy jest pomijane, a błąd pojawia się dopiero wtedy, gdy żadne zdjęcie nie ma twarzy,
  - bez reportera wektor to same zera, więc rozmazujemy wszystkich.
- **Rozmycie:** ramka twarzy powiększona o 25% z każdej strony, pikseloza z 8 kratkami na krótszym boku (średni kolor każdej kratki).

### 9.4 Tekst w kadrze (`tekst.py`)

1. **Kiedy:** wykrywanie co 8. klatkę na kopii klatki sprzed rozmycia twarzy (rozmyta twarz mogłaby wyglądać jak napis).
2. **Rozmiar:** dłuższy bok najwyżej 1920 px, czyli 1080p w pełnej rozdzielczości, a 4K zmniejszone do 1920×1080. Mniejszych filmów nie powiększamy.
3. **Wykrywanie na karcie:**
   - DBNet (PP-OCRv4) z progiem pewności 0,3,
   - model dostaje klatkę w bajtach, a zamiana na liczby, normalizacja i przestawienie osi dzieją się na karcie (wynik ten sam, mniej pracy procesora),
   - osobna sesja modelu dla każdego rozmiaru obrazu (DirectML zwalnia na stałe po zmianie rozmiaru wejścia).
4. **Bloki:**
   - co najmniej 3 linijki leżące obok siebie (kartka, ekran) rozmazujemy w całości bez odczytu, razem z obrysem bloku,
   - linijka to ramka co najmniej 2 razy szersza niż wysoka,
   - sąsiednie linijki mają podobną wysokość i przerwę najwyżej 1,5 wysokości.
5. **Pozostałe ramki:** decydujemy, czy to napis (detektor bierze za tekst np. toster, garnek albo włosy):
   - najpierw pamięć z poprzedniego wykrycia („ta sama ramka”: IoU ≥ 0,5 albo podobny rozmiar i małe przesunięcie),
   - jeśli w pamięci jej nie ma, odczyt na procesorze; napis to co najmniej 2 litery łacińskie lub polskie albo cyfry przy pewności ≥ 0,5,
   - z długiej linijki czytamy tylko początek,
   - odrzuconą linijkę czytamy jeszcze raz obróconą o 180° (kartka do góry nogami).
6. **Czas:**
   - klatka czeka na wyniki dwóch następnych wykryć,
   - ramki z jednego wykrycia rozmazują tekst od 16 klatek przed nim do 20 klatek po nim, więc napis, który dopiero się pojawia, też jest rozmyty, a rozmycie nie mruga,
   - opóźnienie wynosi ok. 0,5–0,7 s.
7. **Rozmycie:** ramka powiększona o 0,3 wysokości, pikseloza z kratką 1/3 wysokości ramki.
8. **Tablice rejestracyjne** nie mają osobnego detektora. Są traktowane jak zwykły tekst.

### 9.5 Głos i dane osobowe (`potoki/audio/`)

1. **Rozpoznawanie mowy:** Whisper `small` (faster-whisper), język polski albo angielski (wybierany dla każdego kawałka dźwięku), beam 5, czas każdego słowa:
   - na karcie NVIDIA przez CUDA (`int8_float16`), sprawdzane próbą na sekundzie ciszy,
   - bez CUDA na procesorze (4 wątki, żeby nie spowalniać obrazu),
   - 41 s dźwięku zajmuje ok. 5–6 s na karcie.
2. **Dane osobowe** (`pii_detector.py`):
   - spaCy `pl_core_news_lg` (polski) albo `en_core_web_md` (angielski): osoby (PERSON) i miejsca (ADDRESS),
   - wzorce regex: telefon (z +48), PESEL, NIP, REGON, kod pocztowy, ulica/aleja/plac z numerem.
3. **Nasze reguły** (`reguly.py`), bo Whisper zapisuje liczby i słowa po swojemu:
   - kawałki liczby obok siebie („627 800 27 35”) są sklejane; od 5 cyfr wyciszamy zawsze,
   - krótsze liczby wyciszamy po podpowiedziach typu „telefon”, „pesel”, „kod pocztowy” (także z pomyłkami: „pestel”, „posztowego”), a po adresie jeszcze jedno słowo (miasto, ulica),
   - imię i nazwisko po „nazywam się”, „mam na imię”,
   - adresy e-mail („małpa”, „gmail”, „.pl”…) razem z sąsiednimi słowami.
4. **Przedziały:** margines ±0,25 s, a nachodzące na siebie przedziały są łączone.
5. **Filtr ffmpeg:** najpierw `rubberband` (wysokość × 2^(półtony/12), tempo bez zmian), potem `volume=0` w przedziałach. Kolejność jest ważna: wyciszenie przed zmianą głosu zostawiało słyszalne resztki słów na brzegach.
6. **Dźwięk z filtrem** jest kodowany zaraz po rozpoznaniu mowy, jeszcze w trakcie liczenia klatek. Na końcu zostaje tylko szybkie połączenie z obrazem.
7. **Bez zmiany głosu** dźwięk jest kopiowany z oryginału bez zmian (wtedy nic nie jest też wyciszane).

## 10. Szybkość (laptop: Ryzen 5 5600H, RTX 3060 Laptop 6 GB)

| Film | Czas | Uwagi |
|---|---|---|
| 1080p, 30 kl/s, 41 s, wszystkie opcje | ok. 33,5 s (37 kl/s) | ok. 22% szybciej niż film |
| 4K, 25 kl/s, 41 s | ok. 52 s (20 kl/s) | pomiar sprzed ostatnich zmian tekstu; wąskie gardło: twarze i zapis |

**Na klatkę 1080p:**
- twarze ok. 19 ms,
- wykrywanie tekstu ok. 88 ms co 8 klatek,
- odczyt tekstu ok. 130 ms co 8 klatek.

**Transmisja na żywo** (Etap 6) ma dopuszczać do 15 s opóźnienia. Obecny potok ma ok. 0,5–0,7 s opóźnienia na tekście, a przy 1080p liczy szybciej niż czas rzeczywisty.

## 11. Wymagana skuteczność i stan pomiarów

| Co | Wymagane | Stan |
|---|---|---|
| wykrywanie twarzy | 97% | nie mierzone na oznaczonych danych |
| tablice rejestracyjne | 95% | nie mierzone (brak filmu z tablicami) |
| tekst w kadrze | 95% | ok. 96,5% powierzchni tekstu na kartkach (15 klatek, 1 film, ręcznie zaznaczone obszary); ekrany i małe karteczki nie mierzone |
| mowa | „WER 90%” | nie mierzone; do ustalenia, czy chodzi o 90% poprawnych słów |

Folder `chillicenzo/pomiary/` jest pusty. Nie ma jeszcze zbioru testowego ani skryptów skuteczności w repozytorium. Zbiór testowy ma leżeć w `chillicenzo/pomiary/dane/`, które jest w `.gitignore`.

## 12. Testy (`testy/`, 75 testów)

| Plik | Testów | Co sprawdza |
|---|---|---|
| `test_ffmpeg.py` | 7 | odczyt informacji, klatki, dźwięk, zapis |
| `test_gui.py` | 12 | logowanie, zakładki, archiwum, wyjście dźwięku w odtwarzaczu |
| `test_kontrakty.py` | 5 | sprawdzanie ustawień, atrapy |
| `test_magazyn.py` | 6 | wgrywanie, usuwanie, uszkodzona lista, naprawa po przerwaniu |
| `test_reporterzy.py` | 8 | dodawanie i usuwanie reporterów |
| `test_broker.py` | 5 | cały film przez brokera na atrapach: pikselizacja, dźwięk, MP3, skalowanie, błąd modelu |
| `test_potok_wideo.py` | 37 | tekst (bloki, pamięć, obrót, okno czasowe, model z bajtami), tracker twarzy, reporter, dźwięk, cały przebieg na małych filmach z atrapami |

Testy na filmach tworzą małe filmy ffmpegiem i są pomijane, gdy nie ma FFmpeg.

## 13. Czego jeszcze nie ma i znane słabe miejsca

- **Prawdziwe logowanie i role:** jest tylko atrapa z kontami `admin` i `archiwum` (dowolne hasło).
- **Szyfrowanie magazynu i baza SQLite:** pliki leżą jawnie w `magazyn/`.
- **Retencja, statystyki, ustawienia:** zakładki są „w budowie” (Etap 5).
- **Transmisja na żywo:** Etap 6. Broker przetwarza już filmy jako strumień RTSP, ale źródłem jest plik (producent sam go nadaje); brak wejścia z kamery i wyjścia na żywo. Whisper liczy dopiero po końcu strumienia.
- **Głos reportera:** głos jest zmieniany wszystkim, także reporterowi.
- **Tablice rejestracyjne:** brak osobnego detektora, są łapane tylko jako tekst.
- **Tekst:**
  - kartka podniesiona i przesuwana w ręce (zwłaszcza dwie naraz) bywa nierozmyta w części klatek,
  - tekst na ekranach monitorów zwykle nie jest rozmazywany,
  - logo i nadruki (np. JBL, napis na koszulce) są rozmazywane, bo to prawdziwy tekst.
- **Twarze:** detektor czasem bierze za twarz rysunek (np. buźkę z nadruku). Po 2 wykryciach taki fałsz jest rozmazywany na stałe.
- **`python -m chillicenzo.potoki.wideo`:** uruchamia potok z domyślnymi ustawieniami (tekst i głos włączone), ale nie przekazuje detektora tekstu ani modelu mowy, więc w obecnej postaci się wywróci. Przed użyciem trzeba go poprawić (włączyć tylko twarze albo wczytać pozostałe modele).
- **`requirements.txt`:** nie zawiera paczek modeli. Instalacja jest ręczna według README.
- **Odtwarzacz w „Do akceptacji”:** dźwięk idzie na domyślne urządzenie Windows. Poprawka z przełączaniem urządzenia jest świeża i czeka na sprawdzenie w aplikacji.
