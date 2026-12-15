# ChilliCenzo — aktualny stan projektu

Stan na **2026-12-05**, gałąź `upgrade` (ostatni commit `ea26586 wykrywanie twarzy` + niezacommitowane zmiany: tryb na żywo / RTSP, MediaMTX, zakładka „Na żywo”, filtr haseł w logach).
Dokument opisuje **to, co faktycznie jest w kodzie**. Starsze opisy (`ARCHITEKTURA.md`, `JAK_TO_DZIALA.md`, `PODSUMOWANIE_PROJEKTU.md`) są miejscami nieaktualne — rozbieżności zebrane są w rozdziale 13.

---

## Spis treści

1. [Czym jest aplikacja](#1-czym-jest-aplikacja)
2. [Mapa plików](#2-mapa-plików)
3. [Architektura w skrócie (diagram)](#3-architektura-w-skrócie)
4. [Warstwa aplikacji: start, logowanie, GUI](#4-warstwa-aplikacji-start-logowanie-gui)
5. [Magazyn, szyfrowanie, retencja](#5-magazyn-szyfrowanie-retencja)
6. [Zadania i strumienie (warstwa usług)](#6-zadania-i-strumienie-warstwa-usług)
7. [Potok brokera (C + pamięć współdzielona)](#7-potok-brokera-c--pamięć-współdzielona)
8. [Twarze — jak dokładnie działa (z rozdzielczościami)](#8-twarze--jak-dokładnie-działa)
9. [Tekst i tablice rejestracyjne](#9-tekst-i-tablice-rejestracyjne)
10. [Mowa: Whisper, dane osobowe, zmiana głosu](#10-mowa-whisper-dane-osobowe-zmiana-głosu)
11. [Kodowanie, muxowanie, tryb na żywo i MediaMTX](#11-kodowanie-muxowanie-tryb-na-żywo-i-mediamtx)
12. [Konfiguracja, instalacja, testy](#12-konfiguracja-instalacja-testy)
13. [Znane ograniczenia, długi techniczne, rozbieżności z dokumentacją](#13-znane-ograniczenia-długi-techniczne-rozbieżności)
14. [Ściąga: najważniejsze liczby](#14-ściąga-najważniejsze-liczby)

---

## 1. Czym jest aplikacja

Desktopowa aplikacja (Windows, PySide6) do **anonimizacji nagrań wideo**:

- **twarze** — pikselizacja wszystkich twarzy oprócz reportera (rozpoznawanie po zdjęciach referencyjnych),
- **tekst w kadrze i tablice rejestracyjne** — wykrywanie (RapidOCR) + pikselizacja,
- **mowa** — rozpoznanie (Whisper) i zastąpienie danych osobowych tonem 1 kHz („beep”), plus zmiana wysokości głosu (rubberband).

Dwa tryby pracy:

| Tryb | Źródło | Wynik | Akceptacja |
|---|---|---|---|
| **Zadanie plikowe** | plik MP4/MOV z magazynu (+ opcjonalny osobny MP3) | zaszyfrowany plik MP4/MOV w magazynie | tak: `DO_AKCEPTACJI` → `ZAAKCEPTOWANY` / `ODRZUCONY` |
| **Na żywo** (tylko ADMIN) | zewnętrzny RTSP **albo** film z magazynu nadawany w tempie rzeczywistym | strumień RTSP na lokalnym MediaMTX **i jednocześnie** zaszyfrowany fragmentowany MP4 w magazynie | **nie** — ocenzurowana wersja idzie od razu do widzów |

Cała ciężka praca dzieje się w **osobnych procesach** spinanych przez brokera napisanego w C (pamięć współdzielona + named pipe), a nie w procesie GUI.

---

## 2. Mapa plików

```
app.py                              start programu (logi, naprawa magazynu, logowanie, okno, budowa brokera w tle)
chillicenzo/
  kontrakty.py                      role, statusy, dataclassy (UstawieniaZadania, UstawieniaStrumienia, Ramka...), interfejsy
  atrapy.py                         atrapy modułów (m.in. AtrapaUwierzytelniania — obecnie PRODUKCYJNE logowanie!)
  logi.py                           logi do logi/chillicenzo.log (rotacja 1 MB x 5), filtr haseł/tokenów w adresach
  dane/
    magazyn.py                      lista filmów/strumieni, wgrywanie, odszyfrowane kopie, retencja, naprawa po awarii
    szyfrowanie.py                  AES-256-GCM w kawałkach 1 MB, klucz w %APPDATA%\ChilliCenzo
    reporterzy.py                   reporterzy i ich zdjęcia (zaszyfrowane)
  uslugi/
    zadania.py                      przetworz_zadanie(), uruchom_strumien(), statystyki, decyzja akceptacji
  gui/
    okno_logowania.py, okno_glowne.py, zakladka_*.py, odtwarzacz.py
    zakladka_na_zywo.py             NOWA (niezacommitowana): tryb na żywo
  potoki/
    ffmpeg.py                       ffprobe, wybór kodera (NVENC/AMF/x264), opcje na żywo, tee, podgląd H.264
    serwer_rtsp.py                  NOWY: lokalny MediaMTX (pobieranie, konfiguracja, Job Object)
    broker/
      protokol.h / wspolne.py       wspólny protokół C ↔ Python (rozmiary, wiadomości, flagi)
      broker.c                      orkiestrator (IOCP, kolejność klatek, statystyki)
      producent.c                   ffmpeg RTSP → klatki yuv420p + dźwięk do pamięci współdzielonej
      cenzor.c                      pikselizacja ramek w YUV, w miejscu
      wyjscie.c                     klatki po kolei → stdout → koder ffmpeg
      pracownik.py                  procesy z modelami: --rola twarze | tekst | mowa
      uruchom.py                    przetworz_film(): kompilacja C, start procesów, koder/muxer, zbieranie wyników
      bin/                          skompilowane .exe (budowane automatycznie gcc z MSYS2)
    wideo/
      twarze.py                     tworzenie silnika twarzy, DirectML, blokada karty, wektor reportera
      face_censor_engine.py         FaceCensorEngine (RetinaFace + ArcFace z buffalo_l) + FaceTracker
      retinaface.py                 detektor RetinaFace (ONNX, MobileNetV2)
      tekst.py                      RapidOCR na DirectML, RuchKamery, TekstWTle, reguły napis/nie-napis
      przebieg.py, __main__.py      STARY jednoprocesowy potok (używany już tylko przez testy i CLI)
    audio/
      glos.py                       wybór backendu Whispera, strumieniowe PII, filtr ffmpeg
      audio_censor_engine.py        AudioCensorEngine (faster-whisper / zewnętrzny transkryber), mute_pcm
      pii_detector.py               spaCy pl_core_news_lg / en_core_web_md + regexy (PESEL, telefon, NIP, REGON, kod, adres)
      reguly.py                     reguły pod błędy Whispera (liczby po kawałku, e-maile, „nazywam się”)
      whisper_vulkan.py             whisper.cpp (whisper-server.exe) przez Vulkan, pobieranie, wybór GPU
skrypty/pobierz_whisper_vulkan.py, skrypty/pobierz_mediamtx.py (NOWY)
narzedzia/whisper-vulkan/, narzedzia/mediamtx/   pobierane binarki (poza repo)
magazyn/                            zaszyfrowane pliki + filmy.json / strumienie.json / reporterzy.json / ustawienia.json
logi/                               logi aplikacji
testy/                              AKTUALNE testy pytest (pytest.ini → testpaths = testy)
tests/, tests_win/, voice/          STARE prototypy (angielskie nazwy, osobny broker) — nieużywane przez aplikację
instaluj.ps1, uruchom.bat, uruchom.sh
```

---

## 3. Architektura w skrócie

```mermaid
flowchart TB
    GUI["GUI PySide6 (app.py)\nzakładki → uslugi/zadania.py"] -->|odszyfrowane kopie w magazyn/tymczasowe\nalbo adres RTSP| UR["uruchom.przetworz_film()"]

    UR --> BRK["broker.exe\nIOCP, named pipe \\\\.\\pipe\\chillicenzo_ID"]
    UR --> PROD["producent.exe"]
    UR --> TW["pracownik.py --rola twarze"]
    UR --> TX["pracownik.py --rola tekst"]
    UR --> MOW["pracownik.py --rola mowa"]
    UR --> CEN["cenzor.exe ×2"]
    UR --> WYJ["wyjscie.exe"]

    SHM[("Pamięć współdzielona\nLocal\\chillicenzo_pamiec_ID\n32 sloty × (klatka ≤4K + 1 s audio)")]

    PROD -->|"yuv420p ≤30 kl/s\n+ PCM 16 kHz co 1 s"| SHM
    SHM --> TW & TX & MOW
    TW -->|ramki twarzy| BRK
    TX -->|ramki tekstu| BRK
    BRK -->|WIAD_CENZURUJ| CEN
    CEN -->|pikselizacja w miejscu| SHM
    SHM -->|po kolei wg nr klatki| WYJ
    WYJ -->|rawvideo stdout| KOD["ffmpeg koder\nNVENC → AMF → x264"]
    MOW -->|"f32le, beep na PII\n\\\\.\\pipe\\chillicenzo_audio_out_ID"| MUX
    KOD -->|Matroska przez bufor RAM| MUX["ffmpeg muxer\n-c:v copy + MP3/AAC"]
    MUX --> OUT["MP4/MOV (→ szyfrowanie do magazynu)\nlub tee: RTSP MediaMTX + fMP4"]
```

Zasada nadrzędna potoku: **klatka trafia do wyjścia dopiero, gdy obie detekcje (twarze i tekst) ją obejrzały i ewentualnie została zamazana; do wyjścia idą zawsze po kolei; każdy błąd któregokolwiek procesu kończy całe zadanie** (lepiej brak wyniku niż niezamazana klatka).

---

## 4. Warstwa aplikacji: start, logowanie, GUI

### 4.1 Start (`app.py`)
1. `ustaw_logi()` — plik `logi/chillicenzo.log` (rotacja 1 MB, 5 plików) + konsola; filtr `FiltrHasel` wycina hasła i wartości parametrów z adresów `rtsp://`, `rtsps://`, `rtmp`, `srt`, `http(s)` (też w tracebackach). Biblioteki (faster_whisper, httpx, …) wyciszone do WARNING.
2. Porządki w magazynie: `napraw_po_przerwaniu()` → `zaszyfruj_stare_pliki()` (magazyn i reporterzy) → `usun_stare()` (retencja).
3. `aboutToQuit` → `zatrzymaj_serwer()` (MediaMTX).
4. Logowanie — **`AtrapaUwierzytelniania`**: konta `admin` (ADMIN) i `archiwum` (ARCHIWUM), **dowolne hasło**, kod 2FA `000000`.
5. Wątek w tle (`daemon`): `zbuduj_programy()` (kompilacja C, jeśli źródła nowsze niż .exe) + `przygotuj_vulkan_jesli_potrzeba()` (pobranie whisper.cpp Vulkan, gdy nie ma CUDA).
6. `OknoGlowne`.

### 4.2 Role i zakładki
| Rola | Zakładki |
|---|---|
| `ADMIN` | Zadania, Nowe zadanie, **Na żywo**, Do akceptacji, Zaakceptowane, Archiwum (tylko lista), Reporterzy, Statystyki, Ustawienia i retencja |
| `ARCHIWUM` | Archiwum — **jedyne konto, które może odtwarzać nieocenzurowane oryginały** |

Role `OPERATOR` i `ZATWIERDZAJĄCY` są zdefiniowane w `kontrakty.py`, ale nieużywane.

- Okno nie pozwala się zamknąć w trakcie wgrywania, przetwarzania lub strumienia.
- `QTimer` co 5 s uruchamia retencję.
- **Odtwarzacz** (`odtwarzacz.py`) odszyfrowuje kopię do folderu tymczasowego na czas oglądania; H.265 najpierw konwertuje do H.264 (Qt nie ma HEVC) — `-hwaccel auto`, NVENC albo x264 `ultrafast`.
- **Na żywo**: wybór źródła (RTSP / film), przycisk „Sprawdź źródło” (ffprobe), Start/Stop, adres dla widzów z „Kopiuj”, opóźnienie na bieżąco z opisem: `< 10 s` „w normie”, `≤ 15 s` „blisko limitu”, więcej „przekroczone”; historia strumieni, zapis wyniku, usuwanie. Ogłoszenia dla czytników ekranu (`QAccessibleAnnouncementEvent`), skróty Alt+litera.

---

## 5. Magazyn, szyfrowanie, retencja

### 5.1 Szyfrowanie (`dane/szyfrowanie.py`)
- **AES-256-GCM**, plik dzielony na kawałki **1 MB**, każdy z losowym nonce (12 B) i tagiem.
- Format: `CCZ1` | [długość (4 B) | nonce | szyfrogram+tag] …
- Do każdego kawałka jako AAD dopisany jest **numer kawałka i flaga „ostatni”** → nie da się przestawić kawałków ani uciąć końca pliku.
- Klucz 32 B losowany przy pierwszym użyciu, w `%APPDATA%\ChilliCenzo\klucz_magazynu.bin` (poza folderem magazynu).
- Szyfrowane są: oryginały, osobne MP3, wyniki, zdjęcia reporterów, listy JSON.

### 5.2 Wgrywanie i walidacja
- Tylko `.mp4` / `.mov`, kodek **H.264 lub H.265**, maks. **30 min** (`MAKS_DLUGOSC_SEKUNDY = 1800`).
- Osobny dźwięk: tylko `.mp3`.
- Wynik: MP4 lub MOV, rozdzielczość „jak oryginał” albo 1280×720 … 3840×2160.

### 5.3 Jawne kopie robocze
Modele i ffmpeg potrzebują zwykłych plików, więc na czas przetwarzania powstają odszyfrowane kopie w `magazyn/tymczasowe/`. Są usuwane w `finally` (także po błędzie), a na starcie programu `wyczysc_tymczasowe()` usuwa pozostałości po awarii.

### 5.4 Retencja
- Czas od **5 s do 7 dni** (domyślnie 7 dni), ustawiany w zakładce „Ustawienia i retencja”.
- Po upływie: usuwany oryginał (i MP3), wpis dostaje `oryginal_usuniety = True`; **wynik zostaje**. Film w trakcie przetwarzania jest pomijany.

### 5.5 Naprawa po przerwaniu (`napraw_po_przerwaniu`)
- Strumień w stanie `NA_ZYWO` → `ZAKONCZONY` z opisem; jeśli został jawny fMP4 — jest szyfrowany do magazynu (to, co zostało nadane, nie ginie).
- Film w stanie `PRZETWARZANIE` → `OCZEKUJE` z opisem błędu.
- Pliki filmowe nieobecne na żadnej liście są usuwane (niedokończone wyniki).

---

## 6. Zadania i strumienie (warstwa usług)

### 6.1 Zadanie plikowe — `zadania.przetworz_zadanie()`
```
OCZEKUJE → PRZETWARZANIE → DO_AKCEPTACJI → ZAAKCEPTOWANY / ODRZUCONY
                 │ błąd                              │ odrzucony → można przetworzyć ponownie
                 └──────────→ OCZEKUJE (+ opis błędu)
```
1. Usuwa stary wynik (przy ponownym przetwarzaniu), status `PRZETWARZANIE`.
2. Odszyfrowuje kopie: film, MP3, zdjęcia reportera (tylko gdy rozmazujemy twarze).
3. `przetworz_film()` (broker) zapisuje jawny wynik w `magazyn/tymczasowe/<uuid>.<mp4|mov>`.
4. `zaszyfruj_wynik()`; zapis statystyk: twarze, klatki z tekstem, wyciszenia, usunięte słowa, czas, rozmiary.
5. Uruchamiane w `QThread` (`WatekZadania`), postęp 0–100% z linii `POSTEP n` brokera.

### 6.2 Strumień na żywo — `zadania.uruchom_strumien()`
- **Sprawdzenie roli w warstwie usług** (nie tylko w GUI): inna niż ADMIN → `BrakUprawnien`.
- **Jeden strumień naraz** (`_blokada_strumienia`).
- Wynik zawsze MP4. Wpis w `strumienie.json`: kto uruchomił, źródło (**adres z ukrytym hasłem**), adres dla widzów, ustawienia.
- Źródło-film musi mieć status `OCZEKUJE` lub `ODRZUCONY` i nieusunięty oryginał; strumień **nie zmienia statusu filmu**.
- `przetworz_film(..., rtsp_url=..., wyjscie_rtsp=serwer.adres_publikacji(id), stan=, zatrzymaj=)`.
- Na końcu zawsze `ZAKONCZONY` (z `blad`, `zatrzymano`, `zrodlo_przerwane`, opóźnienie średnie/maks).

---

## 7. Potok brokera (C + pamięć współdzielona)

### 7.1 Pamięć współdzielona i protokół (`protokol.h` = `wspolne.py`)
| Stała | Wartość | Znaczenie |
|---|---|---|
| `LICZBA_MIEJSC` | **32** | slotów naraz w potoku (~1 s filmu przy 30 kl/s) |
| `ROZMIAR_OBRAZU` | 12 441 600 B | klatka 4K yuv420p (3840×2160×1,5) |
| `ROZMIAR_DZWIEKU` | 32 000 B | 1 s, 16 kHz, mono, s16le |
| `NAGLOWEK` | 64 B | nagłówek slotu (stan, flagi, nr, wymiary, długości, `czas_wejscia_us`) |
| Pamięć razem | ~399 MB | `64 + 32 × (64 + 12 441 600 + 32 000)` |
| `MAKS_RAMEK` | 64 | ramek w jednej wiadomości |
| `sizeof(Wiadomosc)` | 808 B | stały rozmiar komunikatu (sprawdzany `assert` w Pythonie) |

Przez rurę lecą **tylko krótkie komunikaty** („klatka 17 jest w slocie 5”), piksele nigdy. Stan slotu (`WOLNE / ZAPIS / GOTOWE`) zmieniany atomowo (`InterlockedCompareExchange`).

Wiadomości: `REJESTRACJA, KLATKA, PRZETWORZ, WYNIK, CENZURUJ, ZROBIONE, KONIEC_ZRODLA, ZAMKNIJ, START, DOKONCZ, DOKONCZONE, ZAPISZ, BLAD`.
Flagi: `DZWIEK`, `CALA_KLATKA`, `ZRODLO_PRZERWANE`, `ZATRZYMANO`.

### 7.2 Kolejność startu (`uruchom.przetworz_film`)
1. `ffprobe` źródła → wymiary (zaokrąglone do parzystych), fps (**maks. 30**), długość, obrót, czy jest dźwięk.
2. **Ewentualne zmniejszenie już w producencie** (`czy_zmniejszyc_w_producencie`): jeśli wybrana rozdzielczość wyniku jest **mniejsza i ma te same proporcje** (różnica < 0,01), cały potok liczy od razu mniejsze klatki (np. 4K → 1080p = 4× mniej danych na każdym etapie). W przeciwnym razie potok liczy oryginał, a skaluje dopiero koder (`-vf scale`). **Wyjątek (`rozmiar_potoku`):** gdy włączony jest Tekst, a wynik ma dłuższy bok poniżej 1920, potok liczy na 1920 (np. 4K → 1920×1080), a do rozmiaru wyniku skaluje dopiero koder — drobne napisy po zmniejszeniu do 720p nie dawały się wykryć i zostawały nierozmazane.
3. `broker.exe` (tworzy SHM i rurę) → czeka na „BROKER gotowy”.
4. 2× `cenzor.exe`.
5. Procesy Pythona: `twarze`, `tekst`, `mowa` (każdy wczytuje model i rozgrzewa go **przed** rejestracją u brokera). Mowa tworzy rurę wyjściową audio przed koderem.
6. Koder ffmpeg (+ muxer przy mowie lub na żywo).
7. `wyjscie.exe` z stdout podpiętym do stdin kodera.
8. `producent.exe` — czeka na `WIAD_START`, który broker wysyła **dopiero, gdy zarejestrują się wszystkie procesy** (limit 300 s).

### 7.3 Producent (`producent.c`)
- **Tryb plikowy**: dwa procesy ffmpeg na loopbacku: *odbiornik* (`-rtsp_flags listen` na `127.0.0.1:<wolny port>`) i *nadajnik* (plik → RTSP, `-c:v copy`, audio AAC). Odbiornik startuje pierwszy, więc nic z początku nie ginie. Osobny MP3 jest mapowany jako ścieżka audio.
- **Tryb `--rtsp-url`**: odbiornik łączy się bezpośrednio, `-rtsp_transport tcp`, `-timeout 5 s` (zerwany strumień kończy zadanie szybko, nie po 120 s ciszy brokera).
- Dekodowanie: domyślnie **`-hwaccel d3d11va`** (`CHILLICENZO_DEKODOWANIE`; przy braku wsparcia ffmpeg sam wraca do CPU). Powód: 4K H.265 z telefonu na CPU dekodowało się ~26 kl/s i było wąskim gardłem.
- Filtr: `[transpose|hflip,vflip] → scale=W:H`, `-r fps`, `-pix_fmt yuv420p`, `rawvideo` do pipe. **Obrót z metadanych telefonu** robimy sami, bo RTSP z `-c:v copy` gubi znacznik obrotu.
- Dźwięk: ten sam odbiornik pisze `-ac 1 -ar 16000 s16le` do `\\.\pipe\chillicenzo_dzwiek_<id>`; osobny wątek zbiera 32 000 B (1 s) i wysyła slot z `FLAGA_DZWIEK`.
- **Brak gubienia klatek**: `wez_miejsce()` czeka na wolny slot (`Sleep(1)`), TCP wstrzymuje nadajnik → backpressure.
- `--tempo-rzeczywiste 1` (film z magazynu na żywo): `-re` w **odbiorniku**, nie nadajniku (filmy z telefonu mają przeplot ~1 s audio/wideo i `-re` w nadajniku dawało tylko ~0,6 tempa).
- `--stop NAZWA` — nazwane zdarzenie Windows; wątek po jego zapaleniu zabija ffmpegi, a dalej idzie normalne zakończenie z `FLAGA_ZATRZYMANO` → wynik jest kompletny.
- Zewnętrzny strumień, który przestał nadawać po ≥1 klatce → zwykły koniec z `FLAGA_ZRODLO_PRZERWANE`, nie błąd.
- Każda klatka dostaje `czas_wejscia_us` (QueryPerformanceCounter) do pomiaru opóźnienia.

### 7.4 Broker (`broker.c`)
- Jeden wątek, **IOCP** na overlapped named pipes (instancja rury na każdy proces).
- Klatka obrazu → **równocześnie** `WIAD_PRZETWORZ` do `twarze` i `tekst`; `czeka_na = 2`.
- Kawałek audio → tylko do `mowa`.
- Gdy obie detekcje oddadzą `WIAD_WYNIK`: ramki łączone; jeśli razem > 64 → `polacz_ramki()` (zachłanne łączenie pary o najmniejszym przyroście pola, z zachowaniem zapasu i większej kratki). **Zamiast zamazywać całą klatkę** — klatki zamazywane w całości migałyby widzowi (WCAG 2.3.1). `FLAGA_CALA_KLATKA` zostaje tylko jako bezpiecznik (>128 ramek).
- 0 ramek → od razu `GOTOWA`; inaczej `WIAD_CENZURUJ` do cenzora (round-robin po 2).
- `wysylaj_do_wyjscia()` — wysyła wyłącznie slot o numerze `g_nastepna_do_wyjscia` → **ścisła kolejność**.
- stdout: `PROCES x gotowy`, `START po N s`, `POSTEP n` (co 0,5 s), `OPOZNIENIE śr_ms maks_ms` (co 1 s), `KONIEC` / `BLAD opis`.
- Zakończenie: `KONIEC_ZRODLA` → `DOKONCZ` do twarzy i tekstu (tekst trzyma kilka klatek w kolejce) → po odebraniu wszystkich kawałków audio od razu `DOKONCZ` do mowy (nie czeka na koniec wideo) → po zapisaniu wszystkich klatek `DOKONCZ` do wyjścia → `statystyki.json` → `ZAMKNIJ`.
- Limity: start 300 s, cisza w trakcie pracy 120 s (`przetwarzanie stoi`). Rozłączenie procesu przed końcem = błąd.

### 7.5 Cenzor (`cenzor.c`)
- Pikselizacja **bezpośrednio w yuv420p w pamięci współdzielonej**: płaszczyzna Y kratką `k`, U i V kratką `k/2` na współrzędnych /2.
- Każda kratka = **średnia** wartości swojego pola (odpowiednik `INTER_AREA`), więc bez ostrych pikseli.
- Ramka z zapasem (`zapas`) liczona jak w brokerze. `FLAGA_CALA_KLATKA` → cała klatka kratką `wys/12`.

### 7.6 Wyjście (`wyjscie.c`)
- Pisze surowe klatki do stdout (koder), zwalnia slot przez `WIAD_ZROBIONE` z wiekiem klatki w ms (`dodatkowe1`) → broker liczy opóźnienie.
- `DOKONCZ` → zamyka stdout (koder kończy plik).

### 7.7 Obsługa błędów w `uruchom.py`
- Pętla główna czyta linie brokera i co 0,5 s sprawdza `procesy.padniety()`.
- Dowolny wyjątek → `zabij()` wszystkie procesy, usuń wynik, zbierz logi procesów (z ukrytymi hasłami); linia `BLAD: …` z procesu Pythona staje się opisem błędu zadania.
- Stop przed `START` → wyjątek `Zatrzymano`; po `START` → zapalenie zdarzenia i dokończenie w ≤ 30 s (`LIMIT_DOKONCZENIA_S`), inaczej błąd.

---

## 8. Twarze — jak dokładnie działa

Pliki: `pracownik.py` (klasa `Twarze`), `wideo/twarze.py`, `wideo/face_censor_engine.py`.

### 8.1 Model
- **RetinaFace MobileNetV2** (`retinaface_mv2.onnx`, ~12,5 MB, pobierany przy pierwszym użyciu z wydania `yakhyo/retinaface-pytorch`, własny plik przez `CHILLICENZO_RETINAFACE_MODEL`): detektor twarzy (`det_model`).
- **InsightFace `buffalo_l`** (~280 MB, pobierany przy pierwszym użyciu): ArcFace (`rec_model`, wektor 512D).
- **ONNX Runtime + DirectML** (`DmlExecutionProvider`), GPU wybierane automatycznie: adapter DXGI z **największą dedykowaną VRAM** (pomija renderery programowe) albo `CHILLICENZO_GPU_ID`.
- Rozpoznawanie w `FaceCensorEngine` startuje na CPU, ale `twarze.zrob_silnik()` podmienia je na **DirectML** (ok. 11 ms zamiast ~50 ms na twarz), liczone **po jednej twarzy** (DirectML zwalnia na stałe, gdy dostaje różne rozmiary wejścia).
- `BLOKADA_KARTY` — globalny lock: na karcie liczy naraz tylko jeden model (DirectML wywracał proces przy równoległym użyciu z dwóch wątków). Uwaga: to lock **wewnątrz procesu**; twarze i tekst są w osobnych procesach, więc między nimi blokady nie ma.
- Parametry: `det_thresh = 0.30`, `similarity_threshold = 0.38`, `reverify_interval = 30` klatek, `bob_lost_tolerance = 3`, `bbox_padding = 0.25`, polityka `except_bob` (rozmazujemy wszystkich poza reporterem).

### 8.2 Czy obraz jest zmniejszany? — **TAK, w kilku miejscach**

| Etap | Rozdzielczość | Szczegóły |
|---|---|---|
| 0. Producent (opcjonalnie) | rozdzielczość **wyniku** | tylko gdy wynik jest mniejszy i ma te same proporcje (patrz 7.2) |
| 1. Pomiar ruchu kamery | **~480 px** dłuższy bok | `RuchKamery.zmierz()` na samej płaszczyźnie **Y**, bierze co `k`-ty piksel (`k = round(maks_bok/480)`, np. 4K → 480×270, 1080p → 480×270), `cv2.phaseCorrelate` z oknem Hanninga. Na **każdej** klatce. ~0,3 ms |
| 2. Detekcja twarzy | **≈ 800×448** (poziomo 16:9) / **448×800** (pion) | `rozmiar_wykrywania()`: dłuższy bok 800, wymiary zaokrąglone do wielokrotności 32. Kopia liczona przez `rozmiar_kopii()` mieści się w tym prostokącie z zachowaniem proporcji → dla 16:9 wychodzi **796×448** (zarówno z 1080p, jak i z 4K). Model dopełnia do 800×448 |
| 3. Rozpoznawanie reportera | **pełna rozdzielczość** | wycinek wokół 5 punktów twarzy (zapas 3× rozpiętość punktów + 8 px) z **pełnej klatki**, potem `norm_crop` → 112×112 ArcFace |
| 4. Pikselizacja | **pełna rozdzielczość** | w C, na YUV, w pamięci współdzielonej |

Jak powstaje kopia do detekcji (`yuv_do_bgr`) — optymalizacja: najpierw zmniejszane są **osobno płaszczyzny Y, U, V** (`cv2.resize`, `INTER_LINEAR`), a dopiero potem mała klatka jest zamieniana na BGR. Konwersja całej klatki 4K do BGR (25 MB) tylko po to, żeby ją zmniejszyć, była kilka razy droższa.

Dodatkowo `wykrywanie_z_blokada()` zmniejsza obraz jeszcze **przed** wzięciem blokady karty, jeśli ktoś poda większy (np. w starym potoku) — żeby karta nie czekała na skalowanie na CPU. W potoku brokera kopia ma już właściwy rozmiar, więc ten krok nic nie robi.

Dlaczego 800×448, a nie 800×800: model domyślnie wpisuje klatkę w kwadrat — przy 16:9 prawie połowa to czarne pole. 800×448 daje tę samą skalę twarzy, a detekcja trwa ~8 ms zamiast ~14 ms.

Konsekwencja: twarz w 4K, żeby została wykryta, musi mieć na kopii co najmniej kilka–kilkanaście pikseli, tzn. w oryginale 4K mniej więcej ~4,8× więcej. Bardzo małe twarze w tle 4K mogą zostać pominięte — to świadomy kompromis szybkości.

Rozgrzewanie: przed rejestracją u brokera wykonywana jest detekcja na pustej klatce w docelowym rozmiarze i rozpoznanie pustego 112×112 (pierwsza kompilacja na DirectML ~2 s nie trafia w strumień).

### 8.3 Co ile klatek
- Detekcja co **2 klatki** (`CO_ILE_KLATEK`, `CHILLICENZO_TWARZE_CO_ILE`). Pomiar: co 3 klatki film 63 s zamiast 65,5 s, ale odkrytych twarzy 1,9% zamiast 0,7% → zostało 2.
- Klatki bez detekcji **nie są konwertowane do BGR** wcale (`czy_wykrywanie()`), tracker tylko przesuwa ramki.

### 8.4 Śledzenie (`FaceTracker`)
- Tracker IoU (próg 0,15) z predykcją prędkości: `vel = 0,5·(nowa−stara) + 0,5·vel`.
- **Kompensacja ruchu kamery**: przed każdą klatką wszystkie tory przesuwane o `(dx, dy)` z `RuchKamery`, więc prędkość toru to już tylko ruch własny osoby.
- Dodatkowy zapas ramki: `1,5 × |przesunięcie kamery w tej klatce|` (rozmycie ruchem). Pomiar na filmie 1080p: odkryte twarze 1,38% → 0,53% (rozmazane pole 11,2% → 12,6%).
- Zgubiona twarz: rozmazywana dalej w przewidywanym miejscu przez **1 s** (`SEKUNDY_ZGUBIONEJ`), prędkość tłumiona ×0,5 na krok, ale tylko jeśli była wykryta ≥ 2 razy (`MIN_WYKRYC`) — pojedyncze fałszywe wykrycie (np. nadruk na koszulce) nie wisi sekundę.
- Tor usuwany po `fps` wykryciach bez trafienia.

### 8.5 Reporter
- Wektor = średnia znormalizowanych wektorów ze wszystkich zdjęć (maks. 15), znowu znormalizowana. Każde zdjęcie dostaje własny rozmiar detekcji (800×448 lub 448×800 — tylko te dwa, bo DirectML zwalnia przy nowych rozmiarach). Zdjęcie bez twarzy jest pomijane; brak twarzy na wszystkich → błąd.
- Bez zdjęć wektor = zera → nikt nie pasuje → rozmazujemy wszystkich.
- Tor jest weryfikowany przy pierwszym wykryciu i co 30 klatek; utrata statusu reportera dopiero po 3 kolejnych nieudanych weryfikacjach. Zgubiona (przewidywana) twarz nie ma punktów, więc nie jest ponownie weryfikowana — zachowuje poprzedni status.

### 8.6 Pikselizacja twarzy
`kratka = max(1, min(szer, wys) // 8)` → kratka rośnie z twarzą (wcześniej stałe 12 px dawało ~80 kratek na dużej twarzy w 4K, czyli twarz była rozpoznawalna). Ramka ma 25% zapasu, więc sama twarz ma ok. 5 kratek.

---

## 9. Tekst i tablice rejestracyjne

Pliki: `pracownik.py` (klasa `Tekst`), `wideo/tekst.py`.

### 9.1 Model i karta
- **RapidOCR** (PP-OCRv4; fallback PP-OCRv3 dla rapidocr 1.2.x), modele w paczce (nic się nie pobiera).
- **Detekcja na DirectML** we własnych sesjach ONNX — **osobna sesja na każdy rozmiar wejścia** (DirectML po zmianie rozmiaru zostawał ~2,5× wolniejszy).
- Model detekcji jest **przerabiany w locie** (`model_z_bajtami`): wejście `uint8 NHWC`, a rzutowanie na float, transpozycja i normalizacja są węzłami grafu na karcie (oszczędność ~14–28 ms CPU na klatkę 1080p i 4× mniej danych do przesłania).
- **Odczyt** (rozpoznawanie znaków) domyślnie też na karcie (`OdczytNaKarcie`, `CHILLICENZO_ODCZYT_TEKSTU=karta`): stały rozmiar wejścia 48 × 384, jeden wycinek naraz (porcja 1 ≈ 8,5 ms, porcja 2 ≈ 55 ms na RTX 3060); nietypowe rozmiary idą na CPU.

### 9.2 Rozdzielczości
| Etap | Rozdzielczość |
|---|---|
| Ruch kamery | ~480 px (jak w twarzach), każda klatka |
| Detekcja tekstu | dłuższy bok **maks. 1920** (`MAKS_BOK`), wymiary do wielokrotności 32 → 1080p liczone w pełnej rozdzielczości (1920×1088), 4K zmniejszane do 1920×1080/1088. Mniejszych filmów **nie powiększamy** (powiększanie 576p dawało 5× więcej fałszywych ramek) |
| Odczyt | wycinki z tej samej kopii, przycięte do 8× wysokości linijki (~10 znaków) |
| Ramki | przeliczane ×skala na pełną klatkę |

1920 zamiast 1280: drobny druk na kartkach po zmniejszeniu znikał (rozmazany czytelny tekst ~90% → ~98% powierzchni).

### 9.3 Logika napis / nie-napis
1. Detekcja (próg `0.3` — świadomie nisko, prywatność ważniejsza).
2. **Bloki** ≥ 3 linijek jedna pod drugą (kartka, ekran) → rozmazywane **bez odczytu** + obrys całego bloku (zakrywa też niewykryte linijki).
3. Pozostałe: najpierw **pamięć odczytów** (ta sama ramka z poprzedniej detekcji: IoU ≥ 0,5 albo podobny rozmiar i przesunięcie < wysokość), odświeżane co 10 detekcji dla „napis” i co 4 dla „nie napis”.
4. Odczyt: napis = **≥ 2 litery łacińskie/polskie lub cyfry** i pewność ≥ 0,5 (detektor bierze za tekst tostery, włosy itd.).
5. Odrzucone linijki czytane jeszcze raz **obrócone o 180°** (kartka do góry nogami).

### 9.4 Czas — `TekstWTle`
- Detekcja co **8 klatek** (`CO_ILE_KLATEK`); do BGR konwertowane są tylko te klatki.
- Dwa wątki: detekcja (karta) i odczyt (CPU/karta) → potok ~75 ms zamiast ~130 ms na detekcję.
- Klatka czeka w kolejce (maks. `3·8+2 = 26` klatek), aż będą znane wyniki **dwóch następnych** detekcji → rozmazujemy też tekst, który się dopiero pojawia. Ramki z detekcji w zakresie `[nr − 8 − 12, następna+8]` (`PAMIEC_KLATEK = 12`).
- Każda ramka **przesuwana za ruchem kamery** do bieżącej klatki, z zapasem `0,15 × przesunięcie` (maks. 4 wysokości napisu) + `0,5 × prędkość`.
- `drogi()`: ten sam napis przed i po klatce w innym miejscu (jadące auto) → rozmazujemy całą drogę między nimi.
- Ramki przycinane do kadru, deduplikowane, zawierające się usuwane.
- Kratka: `max(4, (wys + 2·zapas) // 3)`, zapas `0,3 × wysokość napisu`.
- **Tryb na żywo**: jeśli ≥ 2 detekcje czekają na wynik, kolejna jest pomijana i używane są ramki z poprzedniej przesunięte za kamerą (`pominiete_wykrycia` w logu) → opóźnienie nie rośnie.

Uwaga: proces „tekst” sam zwraca wyniki z opóźnieniem kilkunastu klatek — dlatego broker wysyła mu `DOKONCZ` po końcu źródła, żeby oddał ostatnie.

---

## 10. Mowa: Whisper, dane osobowe, zmiana głosu

Pliki: `pracownik.py` (klasy `Mowa`, `TempoWyjscia`), `audio/glos.py`, `audio_censor_engine.py`, `pii_detector.py`, `reguly.py`, `whisper_vulkan.py`.

### 10.1 Wybór backendu (`glos.zrob_silnik_audio`, `CHILLICENZO_BACKEND_AUDIO=auto|cuda|vulkan|cpu`)
| Kolejność | Backend | Ustawienia |
|---|---|---|
| 1 | **CUDA** — faster-whisper | `int8_float16`, `beam=5`; biblioteki cuBLAS/cuDNN z paczek pip `nvidia-*` dodawane do ścieżki DLL; test na 1 s ciszy |
| 2 | **Vulkan** — `whisper-server.exe` (whisper.cpp) | lokalny HTTP `POST /inference` (WAV w pamięci, `verbose_json`), wybór pierwszej karty z `uma=0` (dedykowanej), `beam = CHILLICENZO_BEAM_CPU` (domyślnie 1), rozgrzewka 0,5 s |
| 3 | **CPU** — faster-whisper | `int8`, `beam=1`, `temperature=0`, wątki `max(4, min(8, rdzenie/2))` |

Model: `small` (`CHILLICENZO_MODEL_WHISPER`), język `pl` albo `en` (Whisper wybiera lepszy z tych dwóch dla każdego kawałka), `word_timestamps=True`, VAD (`min_silence 300 ms`). Do tego spaCy `pl_core_news_lg` i `en_core_web_md` (brak modelu = błąd od razu, żeby nie pomijać po cichu nazwisk).

### 10.2 Przepływ w procesie `mowa`
1. `przetworz()` — kopiuje 1 s PCM ze slotu (int16 → float32) do kolejek i **natychmiast** oddaje slot (`WIAD_ZROBIONE`). Analiza mowy nigdy nie blokuje slotów wideo.
2. Wątek `_petla_ai` — składa kawałki po **`chunk_s` = 5 s (plik) / 3 s (na żywo)**, dokleja **zakładkę 2 s** z poprzedniego okna (`DOMYSLNA_ZAKLADKA`), transkrybuje, szuka PII we wszystkich słowach okna. `przeanalizowane_do_s = koniec_kawałka − zakładka`.
3. (Jeśli półtony ≠ 0) wątki `rubberband`: surowy dźwięk na bieżąco przez `ffmpeg -af rubberband=pitch=2^(półtony/12)` (domyślnie **+4 półtony**).
4. Wątek `_petla_wyjscia` — trzyma bloki, aż `t1 ≤ przeanalizowane_do_s`, nakłada **ton 1 kHz, amplituda 0,4** (`mute_pcm(mode="beep")`) w przedziałach PII i pisze `f32le` do `\\.\pipe\chillicenzo_audio_out_<id>` (muxer). Kolejność jak w trybie plikowym: najpierw zmiana głosu, potem beep (rubberband rozmywa w czasie, więc beep po nim jest czysty).
5. `dokoncz()` — zapisuje `mowa.json` (scalone przedziały, liczba sekund).

Zakładka 2 s zamiast 0,75 s: Whisper potrafił pominąć mowę na samym końcu kawałka (dyktowany numer na granicy zniknął w całości).

### 10.3 Wykrywanie danych osobowych
- **spaCy NER**: `persName/PER` → PERSON, `placeName/GPE/LOC` → ADDRESS.
- **Regexy** (`pii_detector.py`): telefon (9 cyfr, +48/0048, 3-3-3 lub 2-3-2-2), PESEL, NIP, REGON (14 cyfr lub 9 z kontekstem „regon”), kod pocztowy, adres (ulica/aleja/plac/osiedle + nazwa + numer).
- **Reguły pod błędy Whispera** (`reguly.py`):
  - liczby sklejane z kawałków (przerwa ≤ 1,5 s): ≥ 5 cyfr **albo** ≥ 3 kawałki liczbowe **albo** podpowiedź w 6 słowach wcześniej (`pesel/pestel/pezel, telefon, numer, nr, kod, pocztow/posztow, nip, regon, kont, dowód, legitymac, mieszkam, ulic…`); po „kod/mieszkam/ulic” wyciszane jest jeszcze 1 słowo (miasto/ulica);
  - liczebniki słowami („sześćset dwadzieścia…”);
  - e-mail (`@`, „małpa/maupa”, gmail, onet, interia, wp.pl, .com, .pl) ± 2 słowa;
  - 2 słowa po „nazywam się / mam na imię / nazywa się”.
- Margines **±0,35 s**, nakładające się przedziały scalane. W logach tylko typy encji, nigdy słowa.

### 10.4 Tryb na żywo — równe tempo dźwięku (`TempoWyjscia`)
Muxer trzyma obraz, aż dostanie dźwięk z tej samej chwili, więc dźwięk oddawany paczkami po 3 s dawał zacinający się obraz (3 s obrazu w 0,5 s, potem cisza; MediaMTX gubił pakiety 4K). Dlatego na żywo próbka z chwili `t` wychodzi dokładnie o `kotwica + t + opóźnienie`, kawałkami po **50 ms**.
- Opóźnienie początkowe = `chunk_s + zakładka + 1 s` = **3 + 2 + 1 = 6 s**.
- Jeśli blok jest gotowy za późno → opóźnienie podnoszone o spóźnienie + 0,5 s (jednorazowa przerwa zamiast ciągłych paczek), log ostrzeżenia i licznik `zwiekszenia`.

---

## 11. Kodowanie, muxowanie, tryb na żywo i MediaMTX

### 11.1 Koder H.264 (`ffmpeg.opcje_kodera`)
Wykrywany raz przez próbne zakodowanie 0,2 s czarnego obrazu:
1. **NVENC**: `-preset p4 -rc vbr -cq 23 -b:v 0` (≈ jakość x264 crf 20),
2. **AMD AMF**: `-quality speed -rc cqp -qp_i 22 -qp_p 22`,
3. **x264**: `-preset veryfast -crf 20` — też gdy krótszy bok < 128 px lub dłuższy > 4096.

Na żywo dodatkowo (`opcje_na_zywo`): GOP 2 s, `-bf 0`; NVENC `-tune ll -delay 0 -zerolatency 1`, AMF `-usage lowlatency`, x264 `-tune zerolatency` (zmierzone: x264 bez zerolatency ~835 ms, z ~70 ms).

### 11.2 Trzy warianty ścieżki wyjściowej
| Przypadek | Co się dzieje |
|---|---|
| **Z mową** (plik lub na żywo) | `koder` → **Matroska na stdout** → 2 wątki w `uruchom.py` buforują w `queue.Queue` (skompresowane ~0,3 MB/s zamiast ~78 MB/s surowego 1080p) → `muxer` (`-c:v copy` + audio z rury Mowy). Dzięki buforowi wyjście i 32 sloty nigdy nie stoją w oczekiwaniu na pierwszy kawałek Whispera |
| **Bez mowy, plik** | koder zapisuje `<wynik>_obraz.mp4`, potem `dolacz_dzwiek()` dopina oryginalną ścieżkę (lub MP3) |
| **Bez mowy, na żywo** | koder pisze od razu na wyjście (`tee`) — **bez dźwięku** (patrz rozdział 13) |

Audio: pliki **MP3 192 kb/s** (`libmp3lame`), na żywo **AAC 128 kb/s** (jedno kodowanie dla RTSP i pliku).

### 11.3 Wyjście na żywo
`-f tee "[f=rtsp:rtsp_transport=tcp:onfail=ignore]rtsp://…|[f=mp4:movflags=+frag_keyframe+empty_moov+default_base_moof]plik.mp4"`
- fragmentowany MP4 → plik czytelny także po przerwaniu,
- `onfail=ignore` → awaria serwera RTSP nie przerywa zapisu do magazynu.

### 11.4 MediaMTX (`potoki/serwer_rtsp.py`)
- Wersja przypięta **v1.21.4**, pobierana z GitHub Releases, **weryfikacja SHA-256**, rozpakowanie do `narzedzia/mediamtx/` (+ LICENSE).
- Konfiguracja generowana przy każdym starcie w folderze tymczasowym: tylko RTSP/TCP, wyłączone RTMP/HLS/WebRTC/SRT/MoQ/API/metrics; `writeQueueSize 4096` (klatki kluczowe 4K gubiły pakiety przy 512).
- **Publikować** może tylko ChilliCenzo: losowy login i hasło na sesję, tylko z `127.0.0.1/::1`, ścieżki `chillicenzo/…`.
- **Odbiór**: każdy z sieci, bez hasła, ścieżki `chillicenzo/<id>`.
- Port 8554, a gdy zajęty — losowy wolny (ostrzeżenie w logu).
- Proces w **Job Object** z `KILL_ON_JOB_CLOSE` → system zamyka serwer, gdy aplikacja padnie.
- Jeden serwer na aplikację, startowany przy pierwszym strumieniu. Adres dla widzów: `rtsp://<IP w LAN>:<port>/chillicenzo/<id>`.

### 11.5 Pomiar opóźnienia
`wyjscie.c` liczy wiek klatki od odebrania przez producenta do oddania koderowi → broker co sekundę `OPOZNIENIE śr maks` → `stan()` → GUI. **Mierzone jest tylko opóźnienie obrazu w potoku** — bez bufora dźwięku (≥ 6 s na żywo, muxer czeka na wolniejszy), kodera, sieci i odtwarzacza. Realne opóźnienie u widza jest więc większe niż pokazywane.

---

## 12. Konfiguracja, instalacja, testy

### 12.1 Zmienne środowiskowe
| Zmienna | Domyślnie | Działanie |
|---|---|---|
| `CHILLICENZO_BACKEND_AUDIO` | `auto` | `cuda` / `vulkan` / `cpu` |
| `CHILLICENZO_MODEL_WHISPER` | `small` | rozmiar Whispera |
| `CHILLICENZO_BEAM_CPU` | `1` | beam dla CPU i Vulkan |
| `CHILLICENZO_WATKI_AUDIO` | `max(4, min(8, rdzenie/2))` | wątki CPU Whispera |
| `CHILLICENZO_GPU_ID` | auto (największa VRAM w DXGI / pierwsze `uma=0` w Vulkan) | karta dla DirectML i whisper-server |
| `CHILLICENZO_DEKODOWANIE` | `d3d11va` | dekodowanie w producencie (`cpu`, `cuda`, …) |
| `CHILLICENZO_TWARZE_CO_ILE` | `2` | co ile klatek detekcja twarzy |
| `CHILLICENZO_ODCZYT_TEKSTU` | `karta` | `cpu` / `karta` dla odczytu OCR |

### 12.2 Instalacja (`instaluj.ps1`, 6 kroków)
1. Narzędzia: natywny Python Windows **3.11–3.14** (nie MSYS2/Cygwin), FFmpeg (winget `Gyan.FFmpeg`), gcc z MSYS2 UCRT64 (ostrzeżenie, gdy brak).
2. `.venv`.
3. `requirements-dev.txt`, `opencv-python insightface faster-whisper spacy`, `rapidocr_onnxruntime --no-deps` (+ pyclipper, shapely, PyYAML, six), `pl_core_news_lg`, `en_core_web_md`.
4. Odinstalowanie `onnxruntime`, instalacja **`onnxruntime-directml`** + asercja `DmlExecutionProvider`.
5. whisper.cpp Vulkan (jeśli nie ma CUDA).
6. MediaMTX (`skrypty/pobierz_mediamtx.py`).

`requirements.txt` zawiera tylko PySide6, numpy, cryptography — reszta paczek AI jest instalowana wyłącznie przez skrypt.

### 12.3 Testy (`testy/`, pytest)
| Plik | Testów | Zakres |
|---|---|---|
| `test_potok_wideo.py` | 48 | tekst, twarze, filtr dźwięku, stary przebieg na atrapach, zadania |
| `test_gui.py` | 19 | zakładki, role, dostępność |
| `test_broker.py` | 17 | pełny potok brokera na atrapach (`--atrapy tak/blad`), RTSP, zatrzymanie |
| `test_szyfrowanie.py` | 14 | AES-GCM, uszkodzenia, przestawianie kawałków |
| `test_ffmpeg.py` | 9 | ffprobe, kodery, opcje na żywo, tee |
| `test_whisper_vulkan.py` | 8 | parsowanie verbose_json, wybór urządzenia |
| `test_reporterzy.py` | 8 | |
| `test_strumien.py` | 7 | NOWE: uprawnienia, blokada jednego strumienia, wpisy |
| `test_magazyn.py` | 6 | |
| `test_kontrakty.py` | 5 | walidacja ustawień |
| `test_logi.py` | 3 | NOWE: ukrywanie haseł |
| `test_tempo_wyjscia.py` | 2 | NOWE: `TempoWyjscia` |

Razem ~146 testów. Testy brokera wymagają Windows, gcc i ffmpeg; modele są zastępowane atrapami (`uruchom.ATRAPY`).

---

## 13. Znane ograniczenia, długi techniczne, rozbieżności

### 13.1 Bezpieczeństwo / produkcja
- **Logowanie jest atrapą** — dowolne hasło, 2FA zawsze `000000`. To największa luka przed jakimkolwiek wdrożeniem.
- Odbiór z MediaMTX jest **bez hasła dla całej sieci** (plan przewidywał opcjonalny login do odbioru — nie zrobione). Brak `rtsps` po stronie serwera (`rtspEncryption: "no"`).
- Klucz magazynu leży jawnie w `%APPDATA%` (bez DPAPI) — kto ma dostęp do profilu użytkownika, odszyfruje magazyn.
- Jawne kopie robocze istnieją na dysku w trakcie przetwarzania (usuwane w `finally` i przy starcie).

### 13.2 Tryb na żywo — co z planu (`PLAN_RTSP_NA_ZYWO.md`) jeszcze nie jest zrobione
- **Brak twardego limitu 15 s.** Producent w trybie na żywo nadal **czeka** na wolny slot (`wez_miejsce`), nie ma `WIAD_POMINIETA`, pomijania klatek ani powtarzania ostatniej ocenzurowanej klatki. Gdy potok nie nadąża (np. 4K na słabszej karcie), opóźnienie rośnie bez ograniczenia. Jedyny mechanizm ograniczający to pomijanie detekcji tekstu (`MAKS_ZALEGLYCH_WYKRYC`).
- **Dźwięk**: zamiast zasady „spóźniony blok → cały beep” (D5) jest `TempoWyjscia`, które **podnosi opóźnienie**. Bezpieczne (nic nieprzeanalizowanego nie wychodzi), ale opóźnienie może tylko rosnąć.
- Argument `--opoznienie-s` jest przekazywany do Mowy, ale **nieużywany** (`self.opoznienie_s` nigdzie nie jest czytany; tempo liczy własne opóźnienie).
- **Na żywo bez modulacji głosu → wynik bez dźwięku** (decyzja D6 nie wdrożona: brak osobnej rury z oryginalnym dźwiękiem do muxera).
- Pokazywane opóźnienie dotyczy tylko obrazu w potoku (rozdział 11.5).
- Brak ponownego łączenia po zerwaniu źródła (zgodnie z planem v1).

### 13.3 Wydajność / jakość
- Twarze wykrywane na kopii ~800×448 niezależnie od rozdzielczości źródła — bardzo małe twarze w 4K mogą być pominięte.
- `BLOKADA_KARTY` działa tylko w obrębie procesu; twarze i tekst (osobne procesy) dzielą tę samą kartę DirectML bez wzajemnej blokady. Obecnie działa, ale komentarz w kodzie o „access violation” dotyczył starego wariantu jednoprocesowego.
- Jeden strumień na żywo naraz; zadania plikowe i strumień mogą teoretycznie konkurować o kartę (nie ma globalnej kolejki zadań).
- Tylko Windows (named pipes, `_winapi`, `mmap(tagname=…)`, `CreateFileMapping`, Job Object, d3d11va, DirectML).

### 13.4 Martwy / zdublowany kod
- `chillicenzo/potoki/wideo/przebieg.py` + `__main__.py` — stary jednoprocesowy potok; aplikacja go nie używa, używają go tylko testy i CLI.
- `tests/`, `tests_win/`, `voice/` — stare prototypy (osobny broker w C po angielsku, kopie `audio_censor_engine.py`/`pii_detector.py`). Nie są uruchamiane przez pytest.
- `AudioCensorEngine.process_chunk()` ma własną logikę zakładki (0,5 s) — potok używa `glos.wykryj_w_kawalku()` (2 s); `process_chunk` jest nieużywany.
- `FaceCensorEngine.apply_pixel_blur` (kratka 12 px) jest podmieniany na `rozmaz_twarz`, a w brokerze i tak pikselizuje `cenzor.c`.
- `chillicenzo/pomiary/` — pusty pakiet.

### 13.5 Rozbieżności ze starszą dokumentacją
| Dokument mówi | Kod robi |
|---|---|
| Zakładka Whispera **0,75 s** | **2,0 s** (`DOMYSLNA_ZAKLADKA`) |
| Chunk mowy zawsze 5 s | **5 s plik / 3 s na żywo** |
| Wyjście RTSP przez `-f rtsp` | na żywo zawsze **`tee`: RTSP + fragmentowany MP4**, audio **AAC** |
| Brak zatrzymania / pomiaru opóźnienia / MediaMTX | **są** (zdarzenie `--stop`, `OPOZNIENIE`, `serwer_rtsp.py`) |
| Producent dekoduje na CPU | domyślnie **d3d11va** |
| Ramki > 64 → cała klatka zamazana | **łączenie sąsiednich ramek** (`polacz_ramki`), cała klatka tylko jako bezpiecznik |
| Rozpoznawanie twarzy na CPU | **DirectML**, z wycinka pełnej rozdzielczości |

---

## 14. Ściąga: najważniejsze liczby

| Parametr | Wartość |
|---|---|
| Maks. fps przetwarzania | 30 |
| Sloty w pamięci współdzielonej | 32 (~399 MB) |
| Maks. klatka | 4K (3840×2160) yuv420p |
| Cenzorzy (C) | 2 |
| Detekcja twarzy | co 2 klatki, wejście ≈ 800×448 (dłuższy bok 800, /32) |
| Rozpoznawanie reportera | 112×112 z pełnej rozdzielczości, próg 0,38, co 30 klatek |
| Pikselizacja twarzy | kratka = krótszy bok / 8, zapas ramki 25% |
| Pamięć zgubionej twarzy | 1 s (min. 2 wykrycia) |
| Ruch kamery | phaseCorrelate na Y ~480 px, każda klatka |
| Detekcja tekstu | co 8 klatek, dłuższy bok ≤ 1920, próg 0,3 |
| Pamięć ramek tekstu | 12 klatek po detekcji, 2 detekcje „w przód” |
| Napis | ≥ 2 znaki alfanumeryczne, pewność odczytu ≥ 0,5 |
| Kartka/ekran | ≥ 3 linijki → bez odczytu |
| Whisper | `small`, PL; CUDA beam 5 / Vulkan i CPU beam 1 |
| Chunk / zakładka mowy | 5 s (plik), 3 s (na żywo) / 2 s |
| Margines PII | ±0,35 s |
| Beep | 1000 Hz, amplituda 0,4 |
| Zmiana głosu | domyślnie +4 półtony (rubberband) |
| Opóźnienie dźwięku na żywo | start 6 s, rośnie przy spóźnieniach (+0,5 s zapasu) |
| Koder | NVENC cq 23 → AMF qp 22 → x264 crf 20 |
| Audio wyniku | MP3 192 kb/s (plik), AAC 128 kb/s (na żywo) |
| Limity brokera | start 300 s, cisza 120 s, dokończenie po Stop 30 s, źródło RTSP 5 s |
| Wejście | MP4/MOV, H.264/H.265, ≤ 30 min, opcjonalnie MP3 |
| Retencja oryginałów | 5 s – 7 dni (domyślnie 7 dni) |
| Szyfrowanie | AES-256-GCM, kawałki 1 MB |
| MediaMTX | v1.21.4, port 8554, tylko RTSP/TCP |
