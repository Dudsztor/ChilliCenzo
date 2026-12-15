# Architektura systemu ChilliCenzo

Dokument opisuje aktualną architekturę przetwarzania wideo i dźwięku w aplikacji **ChilliCenzo** (gałąź `vulcan`), obejmującą warstwę GUI/magazynu, wieloprocesowego brokera w C z pamięcią współdzieloną, równoległą cenzurę wideo i mowy oraz 3-stopniowy wybór akceleracji sprzętowej (**CUDA → Vulkan → CPU** oraz **NVENC → AMD AMF → x264**).

---

## 1. Diagram architektury

```mermaid
flowchart TB
    GUI["Aplikacja GUI (app.py / PySide6)\n+ zadania.py / magazyn.py (szyfrowanie AES)"]
    GUI -- "odszyfrowane kopie robocze\nlub adres --rtsp-url" --> PROD["producent.exe (C + FFmpeg RTSP)"]

    subgraph SHM["Pamięć współdzielona Windows (32 sloty) + Broker IOCP"]
        direction TB
        BRK["broker.exe (C)\nOrkiestracja, kolejność klatek, statystyki"]
        MEM[("Pamięć współdzielona\nLocal\\chillicenzo_pamiec_&lt;id&gt;\n32 miejsca (klatka do 4K + 1 s audio)")]
    end

    PROD -- "klatki yuv420p (maks. 30 kl/s)\n+ kawałki audio 1 s (s16le, 16 kHz mono)" --> MEM
    PROD <-- "WIAD_START / WIAD_KLATKA /\nWIAD_KONIEC_ZRODLA (named pipe)" --> BRK

    subgraph VID["Równoległy potok wideo"]
        direction LR
        TW["pracownik.py --rola twarze\n(InsightFace + wektor reportera + tracker)"]
        TX["pracownik.py --rola tekst\n(RapidOCR PP-OCRv3/v4 + reguły PII)"]
        CEN["cenzor.exe x2 (C)\n(Pikselizacja ramek w SHM)"]
    end

    MEM --> TW
    MEM --> TX
    TW -- "ramki (WIAD_WYNIK)" --> BRK
    TX -- "ramki (WIAD_WYNIK)" --> BRK
    BRK -- "WIAD_CENZURUJ" --> CEN
    CEN -- "maskowanie w miejscu" --> MEM

    subgraph AUD["Równoległy potok audio (pracownik.py --rola mowa)"]
        direction TB
        MOW["Mowa.przetworz()\nKopiowanie 1 s PCM do kolejek\ni natychmiastowe zwolnienie slotu SHM"]
        AI["Wątek _petla_ai\nChunki 5,0 s + zakładka 0,75 s"]
        T1{"3-stopniowy wybór\nbackendu Whisper"}
        CUDA["1. NVIDIA CUDA\nfaster-whisper (int8_float16, beam=5)"]
        VULK["2. GPU Vulkan (AMD / Intel / NVIDIA)\nwhisper-server.exe (HTTP /inference)"]
        CPU["3. Fallback CPU\nfaster-whisper (int8, beam=1, temp=0.0)"]
        PII["Detekcja PII\nspaCy (pl_core_news_lg / en_core_web_md) + reguly.py\n(margines ±0,35 s)"]
        RB["ffmpeg -af rubberband\n(Zmiana wysokości głosu live)"]
        OUTA["Wątek _petla_wyjscia\nBuforuje bloki 1 s do przeanalizowane_do_s,\nnakłada ton beep 1 kHz na PII"]
    end

    MEM -- "kawałek 1 s audio" --> MOW
    MOW --> AI
    MOW --> RB
    AI --> T1
    T1 --> CUDA
    T1 --> VULK
    T1 --> CPU
    CUDA --> PII
    VULK --> PII
    CPU --> PII
    PII -- "przedziały PII +\nprzeanalizowane_do_s" --> OUTA
    RB -- "zmodyfikowane bloki 1 s f32le" --> OUTA

    WJY["wyjscie.exe (C)\nZapis klatek ściśle po kolei"]
    MEM -- "WIAD_ZAPISZ (wg numeru klatki)" --> WJY

    subgraph ENC["Rozdzielone kodowanie i muxowanie live (uruchom.py)"]
        direction LR
        KOD["koder (FFmpeg)\nh264_nvenc -> h264_amf -> libx264\nWyjście: strumień Matroska"]
        BUF["Bufor w RAM (queue.Queue)\nSkompresowane H.264 (~0,3 MB/s)"]
        MUX["muxer (FFmpeg)\n-c:v copy + -c:a libmp3lame (192 kb/s)"]
    end

    WJY -- "pipe:0 (rawvideo yuv420p)" --> KOD
    KOD -- "pipe:1 (matroska)" --> BUF
    BUF -- "pipe:0 (matroska)" --> MUX
    OUTA -- "Named Pipe (live f32le PCM)\n\\\\.\\pipe\\chillicenzo_audio_out_&lt;id&gt;" --> MUX
    MUX --> OUT["Wynikowy plik MP4 (szyfrowany do magazynu)\nlub wyjściowy strumień RTSP"]
```

---

## 2. Warstwa aplikacji i bezpieczeństwa

- **Pliki:** `app.py`, `chillicenzo/uslugi/zadania.py`, `chillicenzo/dane/magazyn.py`, `chillicenzo/dane/szyfrowanie.py`.
- Oryginalne nagrania, osobne pliki MP3, zdjęcia reportera i wyniki są przechowywane w `magazyn/` w postaci zaszyfrowanej.
- Na czas przetwarzania `zadania.przetworz_zadanie()` tworzy tymczasowe, jawne kopie robocze w `magazyn/tymczasowe/`, uruchamia `przetworz_film()` z `chillicenzo/potoki/broker/uruchom.py`, szyfruje gotowy wynik do magazynu i w bloku `finally` usuwa wszystkie jawne kopie tymczasowe (także w razie błędu).
- Przechodzi przez stany zadania: `OCZEKUJE` → `PRZETWARZANIE` → `DO_AKCEPTACJI` (lub z powrotem `OCZEKUJE` z opisem błędu).

---

## 3. Orkiestracja i pamięć współdzielona (C)

- **Pliki:** `chillicenzo/potoki/broker/protokol.h`, `broker.c`, `producent.c`, `cenzor.c`, `wyjscie.c`, `uruchom.py`.
- **`broker.exe`** tworzy obszar pamięci współdzielonej `Local\chillicenzo_pamiec_<id>` o stałej liczbie `LICZBA_MIEJSC = 32` slotów (każdy mieści klatkę do 4K `yuv420p` — `12 441 600 B` — oraz `1 s` dźwięku `16 kHz s16le` — `32 000 B`) oraz serwer nazwanej rury `\\.\pipe\chillicenzo_<id>` oparty o Windows IOCP.
- Procesy nie przesyłają klatek przez rury — rurą lecą wyłącznie krótkie, stałej długości komunikaty sterujące `Wiadomosc` (numer slotu, numer klatki, flagi, tablica do 64 ramek `Ramka`).
- **`producent.exe`** czeka na `WIAD_START` (wysyłane dopiero gdy wszystkie procesy załadują modele AI), a następnie:
  - w trybie plikowym uruchamia lokalnego nadajnika i odbiornika RTSP (`127.0.0.1:<port>`),
  - w trybie live (`--rtsp-url`) łączy się bezpośrednio z zewnętrznym strumieniem RTSP (`-rtsp_transport tcp`),
  - dekoduje wideo do `yuv420p` (ograniczone do `MAKS_FPS = 30`) i równolegle w osobnym wątku `watek_dzwieku` czyta dźwięk (`16 kHz`, mono, `s16le`) z rury `\\.\pipe\chillicenzo_dzwiek_<id>`, wysyłając co 1 s kawałek z flagą `FLAGA_DZWIEK`.

---

## 4. Równoległy potok wideo

- **Pliki:** `chillicenzo/potoki/broker/pracownik.py`, `chillicenzo/potoki/wideo/twarze.py`, `tekst.py`, `cenzor.c`, `wyjscie.c`.
- Każda klatka z pamięci współdzielonej trafia **jednocześnie** do dwóch niezależnych procesów Pythona:
  1. **`twarze`:** wykrywanie twarzy (InsightFace), porównanie z wektorem cech reportera (twarze reportera nie są zamazywane) oraz tracker utrzymujący maskę między detekcjami.
  2. **`tekst`:** wykrywanie napisów (RapidOCR — zgodne z `1.4.x` / PP-OCRv4 oraz `1.2.x` / PP-OCRv3) i filtrowanie danych wrażliwych / tablic rejestracyjnych.
- Gdy oba procesy odeślą `WIAD_WYNIK`, broker kieruje slot do jednego z **2 procesów `cenzor.exe`** (round-robin), które pikselizują wskazane prostokąty (lub całą klatkę przy fladze `FLAGA_CALA_KLATKA`) bezpośrednio w pamięci współdzielonej.
- **`wyjscie.exe`** odbiera gotowe sloty ściśle według numeru klatki (`g_nastepna_do_wyjscia`) i strumieniuje surowe klatki `yuv420p` na `stdout` prosto do kodera FFmpeg, po czym zwalnia slot w SHM.

---

## 5. Wielowątkowy potok audio i 3-stopniowy Whisper

- **Pliki:** `chillicenzo/potoki/broker/pracownik.py` (klasa `Mowa`), `chillicenzo/potoki/audio/glos.py`, `audio_censor_engine.py`, `whisper_vulkan.py`, `reguly.py`.
- **Nieblokujący odbiór z SHM:** `Mowa.przetworz()` kopiuje 1-sekundowy kawałek PCM (`float32`) do wewnętrznych kolejek (`kolejka_ai` oraz `_kolejka_rb` / `bufor_wyj`) i **natychmiast** odsyła `WIAD_ZROBIONE`, dzięki czemu analiza mowy nigdy nie blokuje slotów wideo.
- **Wątek analizy (`_petla_ai`):** składa kawałki w okna po **`chunk_s = 5.0 s`** z zakładką **`0.75 s`** (zapobiega rozcięciu nazwisk na granicy chunka) i wywołuje `glos.wykryj_w_kawalku()`.
- **3-stopniowy wybór backendu transkrypcji (`glos.zrob_silnik_audio`):**
  1. **NVIDIA CUDA:** `faster-whisper` (`compute_type="int8_float16"`, `beam_size=5`).
  2. **Vulkan GPU (`whisper.cpp`):** lokalny serwer `whisper-server.exe` + `ggml-vulkan.dll` (`narzedzia/whisper-vulkan/`, pobierany pomocnikiem `skrypty/pobierz_whisper_vulkan.py`), komunikacja przez lokalny HTTP `POST /inference` (WAV generowany w pamięci, bez plików tymczasowych). Funkcja `wybierz_urzadzenie_vulkan()` automatycznie wybiera pierwszą dedykowaną kartę (`uma=0`, np. AMD Radeon RX 7600S zamiast iGPU), a `parsuj_slowa_verbose_json()` scala pod-słowa BPE w pełne wyrazy z czasami `WordToken`.
  3. **CPU fallback:** `faster-whisper` (`compute_type="int8"`, `beam_size=1`, `temperature=0.0`, domyślnie `4..8` wątków CPU zależnie od liczby rdzeni).
- **Detekcja PII:** rozpoznane słowa z czasami trafiają do `PIIDetector` (`spaCy` `pl_core_news_lg` albo `en_core_web_md`, zależnie od języka mowy, + wzorce) oraz `reguly.py` (liczby słowne, e-maile, frazy typu „nazywam się”), z marginesem `±0.25 s`.
- **Wątek wyjścia live (`_petla_wyjscia`) + `rubberband`:**
  - Jeśli przesunięcie półtonów ≠ 0, surowy dźwięk przechodzi na bieżąco przez `ffmpeg -af rubberband=pitch=...` (z flagami `-analyzeduration 0 -probesize 32 -flush_packets 1` oraz `stdin.flush()`).
  - `_petla_wyjscia` przytrzymuje 1-sekundowe bloki tylko do momentu `t1 <= przeanalizowane_do_s`, nakłada ton **`1000 Hz` (`beep`)** w wykrytych przedziałach PII (`AudioCensorEngine.mute_pcm`) i zapisuje wynikowy strumień `f32le` do nazwanej rury `\\.\pipe\chillicenzo_audio_out_<id>`.
- **Wczesne zakończenie audio:** gdy `producent.exe` skończy źródło i `mowa` odbierze wszystkie kawałki audio, `broker.exe` natychmiast wysyła `WIAD_DOKONCZ` do `mowa` (bez czekania na ostatnie klatki wideo).

---

## 6. Rozdzielone kodowanie wideo i muxowanie live

- **Pliki:** `chillicenzo/potoki/ffmpeg.py`, `chillicenzo/potoki/broker/uruchom.py`.
- **Wybór kodera H.264 (`ffmpeg.wykryj_koder_karty` / `opcje_kodera`):**
  1. `h264_nvenc` (NVIDIA),
  2. `h264_amf` (AMD AMF — `-quality speed -rc cqp -qp_i 22 -qp_p 22`),
  3. `libx264` (CPU fallback — `-preset veryfast -crf 20`, używany też dla bardzo małych klatek `< 128 px` lub `> 4096 px`).
- **Brak zakleszczeń przy `z_mowa=True`:**
  - `koder` koduje surowe klatki z `wyjscie.exe` na bieżąco do skompresowanego strumienia **Matroska (`pipe:1`)**, który dwa lekkie wątki w `uruchom.py` buforują w `queue.Queue()` (~0,3 MB/s zamiast ~78 MB/s surowego 1080p). Dzięki temu `wyjscie.exe` i 32 sloty SHM nigdy nie zatrzymują się w oczekiwaniu na pierwszy chunk audio.
  - Osobny proces **`muxer`** łączy skompresowane wideo z bufora (`-c:v copy`) z żywym dźwiękiem z rury `rura_audio` kodowanym do **MP3 (`libmp3lame`, `192 kb/s`)** i zapisuje wynikowy plik MP4 lub wysyła wyjściowy strumień RTSP (`-f rtsp -rtsp_transport tcp`).
- Przy `z_mowa=False` i wyjściu plikowym `koder` zapisuje tymczasowy plik obrazu, do którego na końcu `ffmpeg.dolacz_dzwiek()` dopina oryginalną ścieżkę audio.

---

## 7. Zmienne środowiskowe konfiguracyjne

| Zmienna | Domyślna wartość | Opis |
| :--- | :--- | :--- |
| `CHILLICENZO_BACKEND_AUDIO` | `auto` | Kolejność wyboru Whispera: `auto` (`cuda` → `vulkan` → `cpu`) lub wymuszenie `cuda` / `vulkan` / `cpu`. |
| `CHILLICENZO_GPU_ID` | automatyczny (pierwsze GPU `uma=0` w Vulkan / największa pamięć VRAM DXGI w DirectML) | Indeks karty graficznej dla `twarze`, `tekst` (DirectML) oraz `whisper-server.exe` (`-dev`). |
| `CHILLICENZO_MODEL_WHISPER` | `small` | Rozmiar modelu Whisper (`tiny`, `base`, `small`, `medium`). |
| `CHILLICENZO_WATKI_AUDIO` | `4..8` (`cpu_count // 2`) | Liczba wątków CPU dla `faster-whisper` (tryb CPU). |
| `CHILLICENZO_BEAM_CPU` | `1` | Parametr `beam_size` dla trybu CPU i Vulkan (`5` dla CUDA). |
| `CHILLICENZO_WHISPER_VULKAN` | `narzedzia/whisper-vulkan/whisper-server.exe` | Jawna ścieżka do binarki `whisper-server.exe`. |
| `CHILLICENZO_WHISPER_GGML` | `narzedzia/whisper-vulkan/ggml-<model>.bin` | Jawna ścieżka do pliku wag GGML dla Vulkan. |
