# Plan implementacji: Strumieniowa cenzura głosu RTSP + MP3 + konfiguracja GPU/CPU w brokerze C

## 0. Ustalenia projektowe (nie zmieniać bez pytania)
1. **Zakres:** Pełna implementacja (Etap 1 + Etap 2):
   - Strumieniowe chunkowanie audio w locie (chunki 3 s z zakładką 0,75 s) równolegle z wideo,
   - Obsługa bezpośredniego wejścia RTSP (`--rtsp-url`) obok wejścia plikowego (`--film`),
   - Strumieniowe wyjście audio na żywo (bufor opóźniający A/V w ramach limitu < 15 s) + muxowanie w locie.
2. **Maskowanie PII w dźwięku:** **Ton `beep` (1 kHz)** zamiast ciszy (zarówno w trybie live przez `AudioCensorEngine.mute_pcm(..., mode="beep")`, jak i w trybie plikowym / filtrze FFmpeg).
3. **Kodek audio wyjściowy:** **MP3 (`libmp3lame`, np. `-b:a 192k`)** zamiast AAC (`.m4a` → `.mp3`).
4. **Konfiguracja sprzętu:** Konfigurowalne `CHILLICENZO_GPU_ID` (lub argument CLI `--gpu-id`, domyślnie `0`, dla AMD RX 7600S = `1`), `--watki-audio` (domyślnie `4`), `--chunk-s` (domyślnie `3.0`).
5. **Kolejność filtrów audio (KRYTYCZNE):** Zmiana wysokości głosu (`rubberband`) **MUSI** być nakładana **PRZED** nałożeniem tonu `beep` (inaczej `rubberband` rozmywa krawędzie cenzury i zmienia częstotliwość tonu 1 kHz).
6. **Zasada nieblokowania SHM (KRYTYCZNE):** Wątek odbierający wiadomości w `pracownik.py --rola mowa` **nie może** uruchamiać Whispera synchronicznie – musi skopiować 32 KB PCM do kolejki i natychmiast odesłać `WIAD_ZROBIONE`, żeby natychmiast zwolnić slot SHM (12,5 MB).

---

## 1. Architektura docelowa

```text
[Źródło: --film LUB --rtsp-url]
        │
   producent.exe (C, 2 wątki)
   ├── wideo YUV420p ──► SHM ──► broker.exe ──► twarze (DirectML GPU) + tekst (DirectML GPU + CPU OCR)
   │                                         ──► cenzor.exe ×2 (CPU) ──► wyjscie.exe (C) ──► pipe wideo
   │                                                                                          │
   └── audio PCM 16kHz s16le (1s) ──► SHM ──► broker.exe ──► pracownik.py --rola mowa         │
                                                              ├── Wątek I/O: odbiera 1s PCM,  │
                                                              │   natychmiast zwraca ZROBIONE │
                                                              ├── Wątek AI (Whisper+spaCy+    │
                                                              │   reguly.py): chunki 3s +     │
                                                              │   zakładka 0.75s → [start,end]│
                                                              └── Wątek wyjścia live audio:   │
                                                                  raw PCM → ffmpeg rubberband │
                                                                  → bufor opóźniający (6s)    │
                                                                  → mute_pcm(mode="beep")     │
                                                                  → pipe audio ───────────────┼──► FFmpeg muxer
                                                                                                   (H.264 + MP3)
                                                                                                   → plik MP4/MOV
                                                                                                     lub RTSP out
```

---

## 2. Kolejność prac i dokładne zmiany w plikach

### Krok 1: Konfiguracja GPU (`device_id`) i wątków CPU
**Pliki:**
- `chillicenzo/potoki/wideo/twarze.py`
- `chillicenzo/potoki/wideo/tekst.py`
- `chillicenzo/potoki/audio/glos.py`

**Zmiany:**
1. W `twarze.py` (linia 11): zmienić stałą `KARTA_GRAFICZNA = 0` na odczyt z env:
   ```python
   import os
   KARTA_GRAFICZNA = int(os.environ.get("CHILLICENZO_GPU_ID", "0"))
   ```
   Dodać opcjonalny parametr `gpu_id=None` do `zrob_silnik(gpu_id=None)` i `rozpoznawanie_na_karcie(model, gpu_id=None)` (domyślnie używa `KARTA_GRAFICZNA`).
2. W `tekst.py`: sprawdzić wszystkie użycia `KARTA_GRAFICZNA` (importowanego z `twarze.py`) – upewnić się, że `zrob_detektor_tekstu(gpu_id=None)` i `DetektorTekstu` używają przekazanego `gpu_id` lub `twarze.KARTA_GRAFICZNA`.
3. W `glos.py` (linia 26 i `zrob_silnik_audio()`):
   - Odczytywać domyślne wątki z `int(os.environ.get("CHILLICENZO_WATKI_AUDIO", "4"))`.
   - Dodać parametr `watki=None` do `zrob_silnik_audio(watki=None)` i przekazać go do `AudioCensorEngine(..., cpu_threads=watki or WATKI_WHISPERA)`.

---

### Krok 2: Strumieniowa detekcja PII z zakładką + ton `beep` w `glos.py`
**Plik:** `chillicenzo/potoki/audio/glos.py`

**Zmiany:**
1. Dodać funkcję `wykryj_w_kawalku(silnik, probki, start_sec, stream_id="default", overlap_sec=0.75)`:
   - Pobiera stan strumienia `state = silnik._get_state(stream_id)`.
   - Dokleja zakładkę `state.overlap_pcm` z początku (jak w `AudioCensorEngine.process_chunk`, linie 209–220 w `chillicenzo/potoki/audio/audio_censor_engine.py`), aktualizując `state.overlap_pcm` i `state.overlap_start_sec` na ostatnie `overlap_sec` bieżącego chunka.
   - Wywołuje `slowa = silnik._transcribe_pcm(combined_pcm, combined_offset)`.
   - Filtruje: `slowa = [s for s in slowa if s.end > state.processed_up_to_sec]`.
   - Aktualizuje `state.processed_up_to_sec = start_sec + len(probki) / CZESTOTLIWOSC - overlap_sec`.
   - Uruchamia detekcję identycznie jak `znajdz_w_probkach`:
     - `przedzialy = [s.to_dict() for s in silnik._pii.detect(slowa)]`
     - `przedzialy += dodatkowe_dane_osobowe(slowa)`
     - filtr `censor=True`, margines `±MARGINES` (`0.25 s`), `polacz_przedzialy(przedzialy)`, zliczenie `slowa = ile_slow_w_przedziale(slowa, p)`.
   - Zwraca listę przedziałów `przedzialy`.
2. Zaktualizować `filtr_dzwieku(przedzialy, poltony, tryb="beep")` (linie 178–196):
   - Dla `tryb == "silence"`: zostawić obecne `volume=enable='...':volume=0`.
   - Dla `tryb == "beep"` (nowy domyślny): użyć wyrażenia FFmpeg `aeval` lub `volume=0` + nakładanie sinusa 1 kHz tylko w przedziałach PII (albo w trybie live w ogóle nie używać `filtr_dzwieku` do wyciszania, bo wycisza `mute_pcm(..., mode="beep")` – szczegóły w Kroku 4!).
   - **Uwaga dla `test_broker.py`:** `test_caly_film` (linia 73) sprawdza dziś ciszę (`RMS < 0.01` w czasie telefonu). Po zmianie na `beep` trzeba zaktualizować ten test (sprawdzać energię tonu 1 kHz / obecność sygnału beepa zamiast ciszy lub przetestować oba tryby).

---

### Krok 3: Zmiana kodeka wyjściowego audio na MP3 (`libmp3lame`)
**Pliki:**
- `chillicenzo/potoki/ffmpeg.py`
- `chillicenzo/potoki/broker/uruchom.py`

**Zmiany:**
1. W `ffmpeg.py`:
   - W `ZapisFilmu.__init__` (linia 376): zmienić `"-c:a", "aac"` na `"-c:a", "libmp3lame", "-b:a", "192k"`.
   - W `dolacz_dzwiek` (linia 468): zmienić `"-c:a", "aac"` na `"-c:a", "libmp3lame", "-b:a", "192k"`.
   - W `przygotuj_dzwiek` (linia 481): zmienić `"-c:a", "aac"` na `"-c:a", "libmp3lame", "-b:a", "192k"`.
   - W `polecenie_podgladu` (linia 498): można zostawić `aac` (tylko tymczasowy podgląd dla Qt `QMediaPlayer`) lub zmienić na `libmp3lame` po sprawdzeniu, że `QMediaPlayer` na Windows odtwarza MP3 w MP4.
2. W `uruchom.py` (linia 184): zmienić nazwę pliku tymczasowego z `_dzwiek.m4a` na `_dzwiek.mp3` (MP3 nie wchodzi w kontener `.m4a`).
3. **Uwaga dot. kontenera MP4/MOV:** `ffmpeg` obsługuje `libmp3lame` zarówno w `.mp4`, jak i `.mov`.

---

### Krok 4: Wielowątkowy worker `Mowa` + strumieniowe wyjście audio z buforem opóźniającym (Etap 1 + Etap 2)
**Pliki:**
- `chillicenzo/potoki/broker/pracownik.py`
- `chillicenzo/potoki/broker/uruchom.py`

**Architektura klasy `Mowa` w `pracownik.py`:**
1. **Nowe argumenty CLI w `pracownik.py`:**
   - `--gpu-id` (int, domyślnie z env `CHILLICENZO_GPU_ID` lub `0`)
   - `--chunk-s` (float, domyślnie `3.0`)
   - `--watki-audio` (int, domyślnie `4`)
   - `--poltony` (float, domyślnie `0.0` – przesunięcie głosu dla `rubberband`)
   - `--opoznienie-s` (float, domyślnie `6.0` – długość bufora opóźniającego audio, musi być `>= chunk_s + 2.0` i `<= 12.0`)
   - `--rura-audio-wyj` (str, opcjonalna ścieżka named pipe np. `\\.\pipe\chillicenzo_audio_out_<id>`, do której `Mowa` wypycha w locie gotowe, ocenzurowane PCM `f32le` 16 kHz mono do końcowego muxera FFmpeg).
2. **3-elementowy przepływ wewnątrz `Mowa` (2 wątki + opcjonalny podproces `ffmpeg rubberband`):**
   - **Wątek główny (`przetworz(polaczenie, miejsce, nr)`):**
     - Czyta `pcm_i16 = polaczenie.dzwiek(miejsce)` (1 s = 16000 próbek).
     - Konwertuje do `pcm_f32 = pcm_i16.astype(np.float32) / 32768.0`.
     - Wrzuca `(nr, pcm_f32)` do `self.kolejka_ai` (`queue.Queue`).
     - Jeśli `--rura-audio-wyj` jest podane: wrzuca `pcm_f32` do `self.kolejka_wyj` (lub bezpośrednio do stdin podprocesu `ffmpeg` z filtrem `rubberband=pitch=...`, jeśli `poltony != 0`).
     - **Natychmiast** zwraca `[w.wiadomosc(w.WIAD_ZROBIONE, self.rola, miejsce, nr)]`.
   - **Wątek inferencji (`_petla_ai`):**
     - Zbiera przychodzące 1-sekundowe kawałki w bufor roboczy aż `len(bufor) >= int(chunk_s * 16000)`.
     - Woła `przedzialy = self.glos.wykryj_w_kawalku(self.silnik, bufor, start_sec, stream_id=self.strumien)`.
     - Dopisuje `przedzialy` do `self.wszystkie_przedzialy` (chronione `threading.Lock`) i aktualizuje `self.przeanalizowane_do_s = start_sec + len(bufor) / 16000.0 - overlap_sec`.
     - Budzi warunek `self.cond_wyj.notify_all()` dla wątku wyjścia audio.
     - Na sentinel `None` (z `dokoncz()`): przetwarza pozostały ogon (< 3 s), ustawia `self.przeanalizowane_do_s = float("inf")`, budzi `cond_wyj`, woła `self.silnik.reset_stream(self.strumien)`.
   - **Wątek wyjścia live audio (`_petla_wyjscia`, gdy aktywne `--rura-audio-wyj`):**
     - Czyta przetworzony przez `rubberband` (lub surowy przy `poltony == 0`) strumień PCM `f32le` 16 kHz w 1-sekundowych blokach i trzyma je w `collections.deque` jako `(start_s, blok_f32)`.
     - Czeka (na `cond_wyj`), aż dla najstarszego bloku `[t0, t1]` spełniony jest warunek `t1 <= self.przeanalizowane_do_s` (czyli AI już przeanalizowało ten fragment wraz z zakładką) LUB skończyło się źródło.
     - Pobiera z `self.wszystkie_przedzialy` przedziały nachodzące na `[t0, t1]`, przesuwa ich czasy o `-t0` i woła `AudioCensorEngine.mute_pcm(blok_f32, lokalne_przedzialy, sample_rate=16000, mode="beep")`.
     - Zapisuje wynikowy `blok_f32.tobytes()` do named pipe `--rura-audio-wyj`.
     - Po zakończeniu źródła i opróżnieniu kolejki zamyka pipe (sygnalizując EOF do muxera FFmpeg).
3. **Aktualizacja `AtrapaMowy` w `pracownik.py`:**
   - Zaimplementować `_get_state(stream_id)`, `reset_stream(stream_id)`, `_transcribe_pcm(pcm, offset)` (przesuwające czasy słów o `offset`), żeby `wykryj_w_kawalku` działało bez zmian w testach.

---

### Krok 5: Broker C i Producent RTSP
**Pliki:**
- `chillicenzo/potoki/broker/broker.c`
- `chillicenzo/potoki/broker/producent.c`

**Zmiany w `broker.c`:**
1. Dodać osobną flagę `static bool g_dokoncz_audio_wyslane = false;`.
2. Gdy `g_koniec_zrodla && !g_dokoncz_audio_wyslane && g_kawalki_zrobione == g_kawalki_dzwieku`:
   - Natychmiast wysłać `WIAD_DOKONCZ` do `ROLA_AUDIO` (nie czekać, aż `g_zapisane == g_liczba_klatek`).
   - Dla `ROLA_WYJSCIE` zachować warunek `g_zapisane == g_liczba_klatek`.
3. Zaktualizować sprawdzanie `LIMIT_CISZY_MS` (linia 492), żeby nie wywalało brokera, gdy `g_dokoncz_audio_wyslane` jest już `true`.

**Zmiany w `producent.c`:**
1. Dodać opcjonalny argument `--rtsp-url <url>` (obok `--film <plik>`):
   - Wymagać podania `--film` **albo** `--rtsp-url`.
   - Gdy podano `--rtsp-url`:
     - **Pominąć** uruchamianie `nadajnik` FFmpeg (linie 202–240).
     - Uruchomić `odbiornik` FFmpeg z `-rtsp_transport tcp -i "<rtsp_url>"` zamiast `-rtsp_flags listen -i rtsp://127.0.0.1:%d/film`.
   - Gdy podano `--film`: zachować obecne działanie (plik → lokalny RTSP).

---

### Krok 6: Złożenie live A/V w `uruchom.py` (muxer FFmpeg z 2 rurami + MP3)
**Plik:** `chillicenzo/potoki/broker/uruchom.py`

**Zmiany:**
1. Dodać do `przetworz_film(...)` opcjonalne parametry:
   - `rtsp_url=None` (jeśli podany, przekazywany do `producent.exe --rtsp-url`, a parametry obrazu czytane `ffprobe` z `rtsp_url`),
   - `wyjscie_rtsp=None` (opcjonalny cel strumieniowy `-f rtsp -rtsp_transport tcp <url>`),
   - `gpu_id=None`, `chunk_s=3.0`, `watki_audio=4`, `opoznienie_s=6.0`.
2. **Tryb z `z_mowa == True` (live muxing bez czekania na koniec filmu!):**
   - `uruchom.py` tworzy nazwę rury audio `rura_audio = f"\\\\.\\pipe\\chillicenzo_audio_out_{id_zadania}"` i przekazuje ją do `pracownik.py --rola mowa --rura-audio-wyj <rura_audio> --poltony <poltony> --chunk-s <chunk_s> --opoznienie-s <opoznienie_s>`.
   - `koder` FFmpeg (linie 206–214) dostaje **dwa wejścia naraz**:
     - wejście 0 (`pipe:0`): surowe wideo `yuv420p` z `wyjscie.exe`,
     - wejście 1 (`rura_audio`): surowe ocenzurowane audio `f32le`, `16000 Hz`, `mono` z `Mowa` (z parametrem `-thread_queue_size 1024`),
     - mapowanie: `-map 0:v:0 -map 1:a:0`, kodek wideo `opcje_kodera(...)`, kodek audio **`-c:a libmp3lame -b:a 192k`**,
     - zapis bezpośrednio do `wyjscie` (lub `wyjscie_rtsp`), **bez** etapu tymczasowego `_obraz` + `_dzwiek` + `dolacz_dzwiek` na końcu!
   - **Synchronizacja A/V:** ponieważ wejście 0 i wejście 1 zaczynają się dokładnie w `t = 0.0` (pierwsza klatka wideo = `nr 0`, pierwszy bajt z `rura_audio` = próbka `0` po wyrównaniu opóźnienia `rubberband`), FFmpeg muxuje je w synchronizacji na podstawie PTS generowanych z `-r <fps>` i `-ar 16000`. Żeby FFmpeg nie zablokował się w trakcie 5–6 s buforowania pierwszego chunka audio, dodać na wejściu wideo `-thread_queue_size 512` (przy 30 fps to > 17 s bufora w FFmpeg, bezpiecznie powyżej opóźnienia 6 s z `Mowa`).
3. **Tryb z `z_mowa == False` (bez modulacji głosu):**
   - Zachować obecne kopiowanie oryginalnego dźwięku, ale kodowane do `libmp3lame` (MP3).

---

## 3. Plan weryfikacji

### Testy automatyczne
Uruchomić z katalogu `ChilliCenzo`:
```powershell
python -m pytest testy/test_broker.py testy/test_potok_wideo.py testy/test_ffmpeg.py -v
```
Wymagane nowe testy w `testy/test_broker.py`:
1. `test_caly_film`: zweryfikować, że wyjściowy strumień audio ma kodek **`mp3`** (`ffprobe`), a w przedziale PII (`0.25–0.45 s`) występuje **ton 1 kHz** (FFT peak w okolicach 1000 Hz, a nie cisza).
2. `test_mowa_chunki_i_zakladka`: wygenerować 8-sekundowy film z dźwiękiem, uruchomić z `--chunk-s 3.0`, sprawdzić że:
   - `Mowa` przetwarza 3 chunki równolegle z wideo i nie blokuje slotów SHM,
   - encja na granicy 3.0 s jest wykryta bez duplikacji.
3. `test_producent_rtsp_url`: uruchomić krótki lokalny nadajnik RTSP FFmpeg, podać `--rtsp-url` do `uruchom.przetworz_film(...)` i zweryfikować poprawny plik wynikowy (H.264 + MP3).
4. `test_konfiguracja_gpu_i_watkow`: sprawdzić przekazywanie `--gpu-id` i `--watki-audio` (oraz zmiennych `CHILLICENZO_GPU_ID`, `CHILLICENZO_WATKI_AUDIO`).

### Test ręczny (CPU/GPU + jakość PII)
1. Przetworzyć `glos/fake_input.mp4` z prawdziwymi modelami (`twarze` + `tekst` + `mowa`, `chunk_s=3.0`, `poltony=4.0`):
   - Sprawdzić w Menedżerze Zadań, że Whisper (CPU/CUDA) i DirectML (twarze/tekst) pracują **jednocześnie**.
   - Sprawdzić w logach czas od zakończenia wideo do gotowości pliku (powinien wynosić < 1–2 s zamiast całego czasu Whispera).
   - Odsłuchać wynik: głos zmieniony przez `rubberband`, dane wrażliwe przykryte czystym tonem 1 kHz bez resztek słów na brzegach, ścieżka audio w `ffprobe` = `mp3`.

---

## 4. Pułapki i warunki przerwania (Re-plan if)
- **Deadlock na rurach w `uruchom.py` (Windows Named Pipe):** Podproces `koder` FFmpeg otwiera named pipe `rura_audio` jako klient, więc `pracownik.py --rola mowa` musi wywołać `CreateNamedPipeA` (serwer) **przed** wysłaniem `WIAD_REJESTRACJA` do brokera, albo `uruchom.py` musi wystartować `koder` dopiero po sygnale gotowości rury – inaczej FFmpeg zakończy się natychmiast błędem `No such file or directory`.
- **Dryft czasu przy `rubberband`:** Filtr `rubberband` może wprowadzić stałe opóźnienie rzędu kilkudziesięciu ms (lub nieznacznie skrócić ogon). Przetestować na sygnale z wyraźnym impulsem w `t = 3.0 s`, czy `beep` trafia dokładnie w słowo. Jeśli `rubberband` przesuwa czas, uwzględnić kompensację `MARGINES = 0.25 s`.
- **Przepełnienie bufora wideo w FFmpeg:** Przy 4K 30 fps 6 sekund surowego YUV420p w `-thread_queue_size` to `180 × 12.4 MB ≈ 2.2 GB` RAM! Dla 4K rozważyć buforowanie po enkoderze albo zmniejszenie `chunk_s` do `2.0–2.5 s` (wtedy opóźnienie to ~4 s ≈ 1,5 GB) i zweryfikować zużycie RAM.
- **Re-plan if:**
  - Kompilacja `broker.c` / `producent.c` w `gcc` nie przechodzi z powodu brakujących zależności Win32 lub zmian w `protokol.h` niezgodnych z `wspolne.py` (`assert ctypes.sizeof(Wiadomosc) == 808`).
  - FFmpeg w PATH nie ma wkompilowanego `libmp3lame` lub `rubberband`.
  - Testy na `glos/fake_input.mp4` wykażą spadek skuteczności PII w trybie chunkowym 3 s poniżej progu (wtedy zwiększyć `overlap_sec` z `0.75 s` do `1.0–1.5 s`).
