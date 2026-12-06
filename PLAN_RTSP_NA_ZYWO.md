# Plan implementacji: tryb na żywo (RTSP → cenzura → RTSP/plik) + dostępność GUI (WCAG 2.1 AA)

## 0. Wymagania

1. **Źródło** zadania: plik z magazynu (jak dziś) **albo** adres strumienia RTSP.
2. **Wynik**: plik (jak dziś) **albo** strumień RTSP z lokalnego MediaMTX; w trybie na żywo zawsze także zaszyfrowany plik w magazynie (D2).
3. **Tryb na żywo** (źródło RTSP albo wynik RTSP, także plik z magazynu wysyłany jako RTSP): bez akceptacji redaktora. Program od razu cenzuruje, a na wyjściu jest tylko ocenzurowana wersja.
4. **Opóźnienie** wyjścia względem źródła: najwyżej **15 s**, przez cały czas trwania strumienia.
5. **GUI** spełnia **WCAG 2.1 na poziomie AA** (całe GUI, nie tylko nowe ekrany).

### Decyzje

Zatwierdzone (D1–D4); D5–D7 to propozycje, które obowiązują, dopóki nikt ich nie zmieni.

| # | Pytanie | Decyzja |
|---|---|---|
| D1 | Gdzie publikujemy wynik RTSP? `ffmpeg -f rtsp` tylko **wysyła** strumień na serwer, sam nie jest serwerem. | **Lokalny MediaMTX** uruchamiany przez aplikację (rozdział 2.8). Widzowie odbierają `rtsp://<komputer>:8554/chillicenzo/<id>`. |
| D2 | Czy wynik na żywo zapisujemy też do magazynu? | **Tak, zawsze**: ocenzurowana wersja trafia zaszyfrowana do magazynu (muxer `tee`: RTSP + plik). Oryginału ze strumienia **nie** nagrywamy. |
| D3 | Plik z magazynu jako źródło i RTSP jako wynik: czy to też tryb na żywo? | **Tak, pomija redaktora.** Plik odtwarzamy w tempie rzeczywistym (`-re` w nadajniku). |
| D4 | Kto może uruchomić tryb na żywo (pomija redaktora)? | **Tylko `ADMIN`.** Każde uruchomienie i zatrzymanie zapisujemy w logu (kto, kiedy, ustawienia, adres bez hasła). Dziś aplikacja ma tylko konta `ADMIN` i `ARCHIWUM`; role `OPERATOR` i `ZATWIERDZAJĄCY` są zdefiniowane w `kontrakty.py`, ale nieużywane, więc gdy dojdą, tryb na żywo pozostaje dla nich niedostępny. |
| D5 | Co, gdy analiza nie nadąża i grozi przekroczenie 15 s? | **Zasada „w razie wątpliwości cenzuruj”**: dźwięk nieprzeanalizowany na czas zastępujemy tonem; klatki, których nie zdążymy przetworzyć, pomijamy (na wyjściu powtarzamy ostatnią **ocenzurowaną** klatkę). Nieocenzurowany obraz ani dźwięk nigdy nie wychodzi. |
| D6 | Głos wyłączony w ustawieniach przy trybie na żywo | Oryginalny dźwięk przechodzi bez zmian, opóźniony do obrazu (dziś przy wyjściu RTSP bez mowy wynik nie ma dźwięku wcale, patrz krok 2.5). |
| D7 | Kodek dźwięku w wyniku RTSP | AAC (MP3 w RTP jest słabo wspierane przez odtwarzacze i serwery). W trybie na żywo AAC także w pliku zapisywanym do magazynu (jedno kodowanie dla obu wyjść `tee`); zadania plikowe zostają przy MP3. |

---

## 1. Stan obecny (co już jest, co brakuje)

**Jest (backend):**
- `producent.c` przyjmuje `--rtsp-url` i czyta zewnętrzny strumień (`-rtsp_transport tcp`).
- `uruchom.przetworz_film(..., rtsp_url=, wyjscie_rtsp=, czas_rtsp=, opoznienie_s=)` umie wysłać wynik jako `-f rtsp` i ma test `test_broker.py` (RTSP z czasem 2 s).
- Mowa działa strumieniowo (kawałki 5 s + zakładka 0,75 s, muxer łączy obraz z dźwiękiem w locie).
- `kontrakty.py` ma już `TYP_STRUMIEN`, ale nic go nie używa.

**Brakuje:**
1. **Zatrzymania strumienia.** Dziś strumień kończy się tylko po `--dlugosc` albo po zerwaniu połączenia. Nie ma przycisku „Stop” ani łagodnego zakończenia z dokończeniem kolejki.
2. **Kontroli opóźnienia.** Producent przy braku wolnego miejsca **czeka** (`wez_miejsce`), co przy pliku jest poprawne, ale przy strumieniu na żywo opóźnienie rośnie bez ograniczenia. `--opoznienie-s` jest przekazywane do Mowy, ale nie jest egzekwowane.
3. **Pomiaru opóźnienia.** Nikt nie mierzy, ile sekund klatka spędza w potoku.
4. **Warstwy zadań i GUI.** `zadania.py` i GUI znają tylko pliki i ścieżkę `OCZEKUJE → PRZETWARZANIE → DO_AKCEPTACJI`.
5. **Dźwięku bez mowy przy wyjściu RTSP** (`bez_dolaczania = True`, a `dolacz_dzwiek` się nie wykonuje).
6. **Odporności na zawieszone źródło.** Broker czeka 120 s ciszy (`LIMIT_CISZY_MS`), zanim zgłosi błąd.
7. **Bezpieczeństwa adresów.** `uruchom.py` loguje `rtsp_url` w całości (może zawierać `user:hasło@`).

---

## 2. Backend: tryb na żywo w potoku brokera

### 2.1 Znacznik czasu klatki i pomiar opóźnienia
**Pliki:** `protokol.h`, `wspolne.py`, `producent.c`, `wyjscie.c`, `broker.c`, `uruchom.py`

- Do `NaglowekMiejsca` dodać `uint64_t czas_wejscia_us` (jest miejsce: nagłówek zajmuje 32 z 64 bajtów). Producent wpisuje czas z `QueryPerformanceCounter` w chwili odebrania klatki od ffmpeg.
- `wyjscie.c` przy zapisie klatki liczy `teraz - czas_wejscia_us` i odsyła to w `WIAD_ZROBIONE` (pole `czas_us`).
- Broker co sekundę wypisuje na stdout `OPOZNIENIE <ms_obrazu>` (średnia i maksimum z ostatniej sekundy). `uruchom.py` przekazuje to do nowej funkcji zwrotnej `stan(dict)` (obok `postep`).
- Opóźnienie całkowite = opóźnienie obrazu w potoku + opóźnienie dźwięku w Mowie (muxer czeka na wolniejszy z nich) + bufor wyjścia. Mowa raz na sekundę zapisuje do logu/rury stanu `przeanalizowane_do_s` względem czasu źródła.

### 2.2 Twardy limit opóźnienia obrazu (pomijanie klatek)
**Pliki:** `producent.c`, `broker.c`, `wyjscie.c`, `protokol.h`

- Nowy argument `producent --na-zywo 1`. W tym trybie `wez_miejsce` **nie czeka**: jak nie ma wolnego miejsca, klatkę odczytujemy z rury ffmpeg i odrzucamy (inaczej ffmpeg i bufor TCP zaczną zbierać opóźnienie).
- Pominiętą klatkę producent zgłasza brokerowi nową wiadomością `WIAD_POMINIETA` (nr klatki, bez miejsca), żeby numeracja się zgadzała.
- `wyjscie.c` trzyma kopię ostatniej zapisanej klatki (12,4 MB przy 4K) i dla pominiętej zapisuje ją jeszcze raz. Liczba klatek i znaczniki czasu kodera (`-r fps`) zostają stałe, więc obraz nie rozjeżdża się z dźwiękiem.
- Statystyka `pominiete_klatki` trafia do `statystyki.json` i do GUI.
- Dodatkowo próg wieku klatki: jeśli najstarsza klatka w potoku ma > `LIMIT_OBRAZU_S` (domyślnie 4 s), producent pomija co drugą klatkę, aż wiek spadnie poniżej połowy progu.

### 2.3 Twardy limit opóźnienia dźwięku
**Plik:** `pracownik.py` (klasa `Mowa`, `_petla_wyjscia`)

- `--opoznienie-s` staje się terminem: blok 1 s, który czeka w `_petla_wyjscia` dłużej niż `opoznienie_s`, a Whisper go jeszcze nie przeanalizował, wychodzi **cały zastąpiony tonem** (zasada D5). Liczymy takie bloki (`wymuszone_wyciszenia`) do statystyk i GUI.
- Domyślne wartości dla trybu na żywo: `chunk_s = 3.0`, `opoznienie_s = 8.0`. Przy pliku bez zmian (5,0 / 6,0).
- Ostrzeżenie w GUI, gdy wymuszone wyciszenia przekraczają np. 10% bloków (Whisper nie nadąża, np. backend CPU: zalecić mniejszy model).

### 2.4 Zatrzymanie strumienia
**Pliki:** `producent.c`, `uruchom.py`

- `uruchom.py` tworzy nazwane zdarzenie Windows `Local\chillicenzo_stop_<id>` (`ctypes.windll.kernel32.CreateEventW`) i przekazuje nazwę producentowi.
- Producent sprawdza zdarzenie między klatkami; po ustawieniu kończy odbiornik ffmpeg, wysyła `WIAD_KONIEC_ZRODLA` i dalej działa normalna ścieżka dokończenia (Mowa, wyjście, muxer zamykają się czysto, plik wynikowy jest kompletny).
- `przetworz_film(..., zatrzymaj=threading.Event)`: wątek w `uruchom.py` przepisuje `zatrzymaj.set()` na zdarzenie Windows.
- Dokończenie po „Stop” ma limit 20 s, potem `procesy.zabij()` (zabezpieczenie przed zawieszeniem).

### 2.5 Wyjście: RTSP, plik albo oba
**Pliki:** `uruchom.py`, `ffmpeg.py`

- Muxer dostaje cel jako listę: `plik` (zadanie plikowe) albo, w trybie na żywo, zawsze oba przez `-f tee "[f=rtsp:rtsp_transport=tcp:onfail=ignore]rtsp://127.0.0.1:<port>/chillicenzo/<id>|[f=mp4:movflags=+frag_keyframe+empty_moov]plik.mp4"` (MP4 fragmentowany, żeby plik był czytelny także po przerwaniu). Plik powstaje jawnie w `magazyn/tymczasowe/` i po końcu strumienia jest szyfrowany do magazynu, a kopia usuwana (tak jak dziś w `zadania.przetworz_zadanie`), również po błędzie. `onfail=ignore` po stronie RTSP: awaria serwera nie przerywa zapisu do magazynu.
- W pliku z `tee` dźwięk musi mieć jeden kodek dla obu wyjść, więc w trybie na żywo AAC także w pliku (D7); MP3 zostaje w zadaniach plikowych.
- Ścieżka bez mowy (głos wyłączony) w trybie na żywo też idzie przez muxer: oryginalny dźwięk z producenta trafia do osobnej rury (bez analizy), a muxer łączy go z obrazem. Usuwa to brak dźwięku z punktu 1.5.
- Koder w trybie na żywo z ustawieniami niskiego opóźnienia: brak B-klatek (`-bf 0`), GOP = 2 s (`-g 2*fps`), żeby nowy widz szybko dostał klatkę kluczową; NVENC `-tune ll`, AMF `-usage lowlatency`, x264 `-tune zerolatency`. Nowa funkcja `ffmpeg.opcje_kodera(..., na_zywo=True)`.
- Dźwięk w RTSP: AAC (D7).

### 2.6 Odporność źródła
- Odbiornik ffmpeg w trybie `--rtsp-url`: `-timeout 5000000` (5 s bez danych = koniec źródła), żeby zerwany strumień kończył zadanie szybko i czytelnym komunikatem „Źródło RTSP przestało nadawać”, a nie po 120 s ciszy brokera.
- Ponowne łączenie: **poza zakresem v1**. Po zerwaniu zadanie kończy się, a operator uruchamia je ponownie jednym przyciskiem („Wznów”), z tymi samymi ustawieniami.
- Przed startem: `ffprobe` z limitem 10 s (sprawdzenie adresu, rozdzielczości, czy jest dźwięk). Błąd → komunikat w GUI, bez uruchamiania modeli.

### 2.7 Bezpieczeństwo
- Funkcja `ukryj_haslo(url)` (`rtsp://user:***@host/...`) we wszystkich logach i komunikatach błędów; w metadanych zadania adres zapisany zaszyfrowany (jak inne dane w magazynie).
- Obsługa `rtsps://` (TLS) na wejściu i wyjściu, jeśli ffmpeg ma ją wkompilowaną. W README zalecenie używania RTSPS albo sieci zaufanej.
- Każdy proces potoku, który padnie, kończy cały strumień (`procesy.padniety`, jest już dziś). Dzięki temu nie ma ścieżki, w której obraz omija cenzora. Test to potwierdza (3.2).

### 2.8 Lokalny serwer MediaMTX (D1)
**Nowe pliki:** `skrypty/pobierz_mediamtx.py`, `chillicenzo/potoki/serwer_rtsp.py`, `narzedzia/mediamtx/` (w `.gitignore`)

- **Instalacja:** `pobierz_mediamtx.py` pobiera przypiętą wersję `mediamtx_<wersja>_windows_amd64.zip` z GitHub Releases, sprawdza SHA-256 zapisaną w skrypcie i rozpakowuje do `narzedzia/mediamtx/` (wzorem `pobierz_whisper_vulkan.py`). Wywołanie dopisane do `instaluj.ps1`. Licencja MIT: kopia `LICENSE` obok binarki.
- **Konfiguracja** generowana przy każdym uruchomieniu do folderu tymczasowego (nie z pliku w repo):
  - tylko protokół RTSP (`rtmp: no`, `hls: no`, `webrtc: no`, `srt: no`), port z ustawień (domyślnie 8554, przy zajętym kolejny wolny i komunikat w GUI),
  - **publikować** może tylko ChilliCenzo: losowy login i hasło na sesję (`authInternalUsers` z akcją `publish` tylko dla tego konta, adres `127.0.0.1`),
  - **odbiór**: domyślnie z sieci lokalnej, opcjonalnie z loginem i hasłem do odbioru ustawianym w zakładce „Ustawienia” (przechowywane zaszyfrowane, jak inne dane),
  - logi MediaMTX do logu aplikacji (bez haseł).
- **Cykl życia** (`serwer_rtsp.SerwerRtsp`): uruchamiany przy starcie pierwszego strumienia, zatrzymywany przy zamknięciu aplikacji (i przy awarii, przez `Job Object` Windows, żeby nie zostawał osierocony proces). Gotowość sprawdzana połączeniem TCP z portem przed startem potoku, limit 5 s.
- **Adres dla widzów** pokazywany w zakładce „Na żywo” z przyciskiem „Kopiuj adres”: `rtsp://<adres IP komputera>:<port>/chillicenzo/<id zadania>`.
- **Zapora Windows:** pierwsze uruchomienie z odbiorem z sieci wywoła pytanie systemu; instrukcja w README, opcjonalnie reguła dodawana przez `instaluj.ps1` (tylko profil sieci prywatnej).

---

## 3. Warstwa zadań (`chillicenzo/uslugi/zadania.py`, `kontrakty.py`, `magazyn.py`)

- `kontrakty.py`: nowe statusy `STATUS_NA_ZYWO = "NA_ZYWO"` (trwa) i `STATUS_ZAKONCZONY = "ZAKONCZONY"` (koniec strumienia). Klasa `UstawieniaStrumienia(zrodlo_rtsp: str | None, film: str | None)` z `bledy()` (dokładnie jedno źródło, poprawność adresu `rtsp://`/`rtsps://`). Wynik jest zawsze ten sam: lokalny MediaMTX + plik w magazynie (D1, D2).
- `zadania.py`: `uruchom_strumien(ustawienia, ustawienia_strumienia, uzytkownik, stan=None, zatrzymaj=None)`:
  - **sprawdza rolę**: inna niż `ROLA_ADMIN` → `BrakUprawnien` (D4); sprawdzenie w warstwie zadań, nie tylko ukrycie zakładki w GUI,
  - zakłada wpis zadania z `typ = TYP_STRUMIEN`, status `NA_ZYWO`, kto uruchomił; przy źródle z magazynu (D3) wpis wskazuje film, a film zachowuje swój dotychczasowy status (strumień nie zmienia ścieżki akceptacji tego filmu),
  - uruchamia `SerwerRtsp`, wywołuje `przetworz_film(..., rtsp_url=, wyjscie_rtsp=, plik_wyniku=, zatrzymaj=, stan=)`,
  - po końcu: szyfruje plik wyniku do magazynu, status `ZAKONCZONY` (nie `DO_AKCEPTACJI`), statystyki (czas trwania, maks. opóźnienie, pominięte klatki, wymuszone wyciszenia).
- Wynik strumienia w magazynie podlega tej samej retencji co inne wyniki i jest widoczny w „Zadaniach”/„Statystykach” z oznaczeniem „na żywo, bez akceptacji”. Pobranie na dysk: z zakładki „Zadania” (tylko admin), bez przechodzenia przez „Zaakceptowane”.
- Przy starcie aplikacji wpisy `NA_ZYWO` po awarii zmieniamy na `ZAKONCZONY` z opisem „przerwane” (analogicznie do dzisiejszego powrotu `PRZETWARZANIE → OCZEKUJE` w `magazyn.py:426`).
- Zakładki „Do akceptacji” i „Zaakceptowane” filtrują `TYP_STRUMIEN`. Strumienie widać w „Zadaniach” i „Statystykach” z osobnymi kolumnami.
- Jeden strumień naraz na komputer (karta graficzna). Gdy działa strumień, nowe zadania plikowe czekają w kolejce (komunikat w GUI).

---

## 4. GUI: zakładka „Na żywo”

**Nowy plik:** `chillicenzo/gui/zakladka_na_zywo.py`, wpis w `ZAKLADKI_DLA_ROLI` (`okno_glowne.py`) tylko dla `ROLA_ADMIN`.

Układ (jeden formularz, kolejność Tab = kolejność wizualna):
1. **Źródło**: przełącznik (`QRadioButton`) „Strumień RTSP” / „Film z magazynu” + pole adresu albo lista filmów.
2. **Wynik** (tylko informacja, bez wyboru): adres dla widzów z przyciskiem „Kopiuj adres” oraz napis „Ocenzurowana wersja zostanie zapisana w magazynie”.
3. **Cenzura**: te same opcje co w „Nowym zadaniu” (twarze, tekst, głos + półtony, reporter, rozdzielczość). Wspólny widżet wydzielony z `zakladka_nowe_zadanie.py`, żeby nie dublować kodu.
4. Przycisk **„Sprawdź źródło”** (ffprobe), **„Start”**, **„Stop”** (z potwierdzeniem).
5. **Panel stanu** (aktualizowany co 1 s): stan (łączenie / nadaje / kończenie / zakończono / błąd), czas trwania, **opóźnienie** (liczba w sekundach + słowne „w normie / blisko limitu / przekroczone”, nie tylko kolor), pominięte klatki, wymuszone wyciszenia, ostatni błąd.
6. Wyraźna informacja przed startem: „Wynik zostanie opublikowany od razu, bez akceptacji redaktora”.

Przetwarzanie w `QThread` (jak w „Nowym zadaniu”), `stan` przekazywany sygnałem Qt. Zamknięcie okna w trakcie strumienia pyta o zatrzymanie (rozszerzenie `okno_glowne.py:115`).

---

## 5. Dostępność: WCAG 2.1 AA w całym GUI

GUI ma już dobrą bazę: nazwy dostępne (`setAccessibleName`), skróty `&` i `setBuddy`, systemowy styl bez własnych kolorów. Do zrobienia, kryterium po kryterium:

| Kryterium | Co zrobić |
|---|---|
| **1.1.1** treść nietekstowa | Ikony i podglądy (odtwarzacz, zdjęcia reporterów) z `setAccessibleName`/`Description`. |
| **1.3.1** informacje i relacje | Każde pole z etykietą (`QFormLayout.addRow` albo `setBuddy`); grupy w `QGroupBox` z tytułem; tabele z nagłówkami kolumn. |
| **1.4.1** nie tylko kolor | Stany zadań i opóźnienie zawsze także tekstem. |
| **1.4.3 / 1.4.11** kontrast 4,5:1 tekst, 3:1 elementy i fokus | Sprawdzić w motywie jasnym, ciemnym i trybie wysokiego kontrastu Windows; żadnych sztywnych kolorów w `setStyleSheet` (dziś tylko `font-weight`, OK). |
| **1.4.4** powiększenie tekstu do 200% | Test z `QT_SCALE_FACTOR=2` i skalowaniem Windows 200%: bez uciętych napisów (usunąć `setFixed*`, układy elastyczne, przewijanie w `QScrollArea`, gdzie trzeba). |
| **1.4.10 / 1.4.12** dopasowanie, odstępy tekstu | Okno 1280×720 przy 200% bez poziomego przewijania formularzy. |
| **1.4.13** treść przy najechaniu | Podpowiedzi (`setToolTip`) też dostępne z klawiatury i jako opis (`setAccessibleDescription`). |
| **2.1.1 / 2.1.2** klawiatura, bez pułapek | Każda funkcja z klawiatury (także odtwarzacz: spacja, strzałki, Home/End); suwak i ekran odtwarzacza nie łapią fokusu na stałe. |
| **2.2.1** limity czasu | Kod 2FA i retencja: komunikat przed upływem czasu, możliwość przedłużenia albo brak limitu w GUI. |
| **2.3.1** błyski | Podgląd wyniku: pikselizacja nie może migać > 3 razy/s (sprawdzić tracker na granicy wykrycia). |
| **2.4.3 / 2.4.7** kolejność i widoczność fokusu | `setTabOrder` w każdej zakładce; widoczna ramka fokusu w każdym stylu. |
| **2.4.6** nagłówki i etykiety | Opisowe nazwy przycisków („Zatrzymaj strumień”, nie „Stop” bez kontekstu). |
| **3.2.2** przewidywalność | Zmiana wartości pola nie uruchamia akcji (start tylko przyciskiem). |
| **3.3.1 / 3.3.3** błędy i podpowiedzi | Błąd przy polu (tekst obok pola + fokus na pierwsze błędne pole), nie tylko `QMessageBox`; treść mówi, jak poprawić. |
| **3.3.4** zapobieganie błędom | Potwierdzenie przy starcie publikacji na żywo i przy „Stop” (decyzje nieodwracalne). |
| **4.1.2** nazwa, rola, wartość | Wszystkie pola mają nazwę dostępną; własne widżety z `QAccessibleInterface`, jeśli powstaną. |
| **4.1.3** komunikaty o stanie | Postęp, opóźnienie, „strumień zakończony”, błędy: `QAccessibleAnnouncementEvent` (Qt 6.8+, mamy 6.12) z grzecznością „polite”, a błędy „assertive”; nie częściej niż co 10 s dla opóźnienia (bez zalewania czytnika). |

Narzędzia i odbiór:
- **Test automatyczny** `testy/test_dostepnosc.py` (pytest-qt, offscreen): dla każdej zakładki i każdej roli sprawdza, że każdy widżet przyjmujący fokus ma nazwę dostępną, że kolejność Tab obejmuje wszystkie pola, że żaden `setStyleSheet` nie ustawia koloru bez pary tła o kontraście ≥ 4,5:1.
- **Test ręczny** według listy powyżej: czytnik **NVDA** i **Narrator**, **Accessibility Insights for Windows** (FastPass + przegląd ręczny), samą klawiaturą, przy 200% i w wysokim kontraście. Wynik jako tabela kryteriów (spełnia / nie dotyczy / uwagi) w `DOSTEPNOSC.md`.
- Treść filmów (napisy do nagrań, 1.2.x) nie jest częścią GUI. Odtwarzacz ma tylko nie blokować napisów wbudowanych w plik.

---

## 6. Budżet opóźnienia (cel ≤ 15 s, projektujemy na ≤ 10 s)

| Etap | Szacunek | Ograniczenie |
|---|---|---|
| Bufor odbiornika RTSP | 0,5–1 s | `-fflags nobuffer -flags low_delay` w odbiorniku na żywo |
| Potok obrazu (32 miejsca, tekst czeka 2 wykrycia = 16 klatek) | 0,5–1,5 s | 2.2: pomijanie klatek, próg 4 s |
| Mowa (kawałek 3 s + Whisper + zakładka) | 4–8 s | 2.3: termin 8 s, potem ton |
| Muxer czeka na wolniejszą ścieżkę | = maks(obraz, dźwięk) | wynika z powyższych |
| Koder + serwer RTSP + bufor odtwarzacza | 1–2 s | 2.5: brak B-klatek, GOP 2 s |
| **Razem** | **≈ 7–11 s** | twarde limity dają górną granicę ≈ 12 s |

Uwaga: 4K przetwarzamy dziś z szybkością ok. 1,25× czasu rzeczywistego (70 s filmu w 56 s), więc zapas jest mały. Dla trybu na żywo domyślnie proponujemy wynik 1080p (producent zmniejsza od razu), a 4K tylko po zaznaczeniu przez operatora, z ostrzeżeniem.

---

## 7. Testy

**Automatyczne** (`testy/test_broker.py`, `testy/test_na_zywo.py`, atrapy modeli):
1. Źródło RTSP (lokalny nadajnik ffmpeg `testsrc` + sinus) → wynik plik: kompletny plik, dźwięk i obraz zsynchronizowane.
2. Źródło RTSP → wynik RTSP (lokalny MediaMTX przez `SerwerRtsp`) → odbiór `ffprobe`: strumień ma obraz H.264 i dźwięk AAC; równocześnie plik w magazynie jest zaszyfrowany, a jawna kopia w `tymczasowe/` usunięta.
2a. MediaMTX: publikacja bez hasła sesji jest odrzucana; po zamknięciu aplikacji proces `mediamtx.exe` nie zostaje.
2b. Plik z magazynu jako źródło: wynik w tempie rzeczywistym (czas strumienia ≈ długość filmu), film nie trafia do „Do akceptacji”.
2c. Konto inne niż `ADMIN` → `uruchom_strumien` rzuca `BrakUprawnien`; zakładki „Na żywo” nie ma.
3. „Stop” w trakcie: zadanie kończy się w < 20 s, status `ZAKONCZONY`, plik wynikowy (fragmentowany MP4) da się odczytać.
4. **Opóźnienie**: źródło z zegarem w obrazie i znacznikami czasu; spowolniona atrapa twarzy (np. 100 ms/klatkę) → zmierzone opóźnienie końcowe nadal < 15 s, `pominiete_klatki > 0`.
5. **Fail-closed dźwięku**: spowolniona atrapa Mowy → bloki po terminie są tonem (FFT ~1 kHz), a nie oryginałem.
6. **Fail-closed obrazu**: atrapa twarzy zgłasza błąd w trakcie → strumień się kończy, żadna klatka nie wychodzi bez przejścia przez cenzora.
7. Zerwane źródło → zadanie kończy się w ≤ 10 s z komunikatem o źródle.
8. Strumień nie trafia do „Do akceptacji”; plikowe zadania dalej trafiają.
9. `ukryj_haslo`: adres z hasłem nie pojawia się w żadnym logu (przeszukanie plików logów po teście).
10. `test_dostepnosc.py` (rozdział 5).

**Ręczne:** strumień z kamery IP / telefonu (1080p i 4K) przez 30 min: wykres opóźnienia z GUI, obciążenie karty i procesora, stabilność pamięci (brak wycieku w `wyjscie.c` przy powtarzaniu klatek).

---

## 8. Kolejność prac i szacunek

| Etap | Zakres | Szacunek |
|---|---|---|
| 1 | 2.1 pomiar opóźnienia, 2.4 stop, 2.6 timeout, 2.7 ukrywanie hasła | 2–3 dni |
| 2 | 2.2 pomijanie klatek, 2.3 termin dźwięku, testy 4–6 | 3–4 dni |
| 3 | 2.5 wyjścia (tee, dźwięk bez mowy, koder niskiego opóźnienia, AAC), 2.8 MediaMTX, testy 1–3, 7 | 3–4 dni |
| 4 | 3 warstwa zadań (rola admin, zapis do magazynu), testy 8–9 | 1–2 dni |
| 5 | 4 zakładka „Na żywo” | 2–3 dni |
| 6 | 5 WCAG: test automatyczny + poprawki we wszystkich zakładkach + audyt ręczny i `DOSTEPNOSC.md` | 3–5 dni |

**Stan etapu 1 (zrobione):**
- **Pomiar opóźnienia obrazu:** `czas_wejscia_us` w nagłówku miejsca. Broker co sekundę wypisuje `OPOZNIENIE`, a `przetworz_film(stan=)` przekazuje te wartości dalej. W statystykach są `opoznienie_srednie_s` i `opoznienie_maks_s`.
- **Stop:** `zatrzymaj=threading.Event` i zdarzenie `--stop` w producencie. Zatrzymanie przed startem kończy się wyjątkiem `Zatrzymano`. Na dokończenie jest limit `LIMIT_DOKONCZENIA_S` = 30 s.
- **Koniec źródła:** `-timeout` 5 s w odbiorniku RTSP i 10 s w ffprobe. Źródło, które przestało nadawać, kończy zadanie z zapisanym wynikiem i flagą `zrodlo_przerwane`, a nie błędem.
- **Hasła:** `logi.ukryj_haslo` i `FiltrHasel` na handlerach logów, maskowanie logów procesów i komunikatów błędów.
- **Przeniesione do etapu 2:** opóźnienie dźwięku. Pomiar obejmuje obraz od odebrania klatki do kodera, bez bufora odbiornika, kodera i muxera.

**Zmiana kolejności (na prośbę): najpierw MediaMTX, usługa strumienia i zakładka „Na żywo” (zrobione), potem etap 2.**
- **MediaMTX** v1.21.4 (SHA-256 przypięta) w `chillicenzo/potoki/serwer_rtsp.py`, pobieranie przez `skrypty/pobierz_mediamtx.py` i `instaluj.ps1`:
  - tylko RTSP/TCP,
  - publikacja wyłącznie z hasłem sesji z 127.0.0.1, odbiór dla wszystkich (`chillicenzo/<id>`),
  - Job Object: serwer kończy się razem z aplikacją,
  - zatrzymanie przy wyjściu z aplikacji.
- **Wyjście:** muxer `tee` (RTSP + fragmentowany MP4), AAC, klatka kluczowa co 2 s, bez klatek B. Plik z magazynu nadawany jest z `-re`.
- **Warstwa zadań:**
  - `zadania.uruchom_strumien`: tylko `ADMIN`, jeden strumień naraz,
  - osobna lista `strumienie.json` w magazynie, a wynik szyfrowany do magazynu,
  - `napraw_po_przerwaniu` ratuje nadaną część po awarii programu i nie kasuje wyników strumieni.
- **GUI:** zakładka „Na żywo” (źródło RTSP albo film, sprawdzenie źródła, opcje cenzury, Start/Stop z potwierdzeniem, adres dla widzów z kopiowaniem, opóźnienie z oceną tekstem, historia z zapisem i usuwaniem wyniku). Komunikaty o stanie są ogłaszane czytnikom ekranu.
- **Odstępstwo od D6:** bez opcji „Głos” strumień idzie bez dźwięku. Oryginalny dźwięk bez analizy mowy mógłby wypuścić dane osobowe.
- **Jeszcze nie ma:**
  - hasła do odbioru (opcja w „Ustawieniach”),
  - wspólnego widżetu opcji z „Nowym zadaniem” (na razie są zdublowane),
  - ochrony limitu 15 s, czyli etapu 2: przy zbyt wolnym potoku opóźnienie może rosnąć.

Etapy 1–3 można sprawdzać bez GUI (wywołanie `przetworz_film` z testów). Etap 6 da się prowadzić równolegle z 1–4.
