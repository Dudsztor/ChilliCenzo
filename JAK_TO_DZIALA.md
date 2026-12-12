# ChilliCenzo – jak działa przetwarzanie filmu

Stan na 2026-12-02. Liczby wzięte z kodu: `chillicenzo/potoki/...`, `chillicenzo/uslugi/zadania.py`.

## 0. Zanim przyjdzie film

- **Modele:** wczytuje je przy każdym zadaniu osobny proces dla każdego modelu (patrz rozdział „Broker”), a nie aplikacja. Każdy proces rozgrzewa swój model w rozmiarze tego filmu, zanim broker puści strumień (DirectML przy pierwszej klatce nowego rozmiaru kompiluje model, ok. 2 s). Po zalogowaniu aplikacja tylko kompiluje w tle programy brokera (C), jeśli ich jeszcze nie ma.
- **Statusy:** `OCZEKUJE` → `PRZETWARZANIE` → `DO_AKCEPTACJI`. Po błędzie film wraca do `OCZEKUJE` z opisem błędu, a niedokończony wynik jest usuwany.
- **Magazyn:** filmy, dźwięk MP3, wyniki, zdjęcia reporterów i listy (`filmy.json`, `reporterzy.json`) są zaszyfrowane **AES-256-GCM** (`chillicenzo/dane/szyfrowanie.py`). Klucz leży w `%APPDATA%\ChilliCenzo\klucz_magazynu.bin`. Jawne kopie powstają tylko na czas przetwarzania i oglądania w `magazyn/tymczasowe/` i są usuwane zaraz potem oraz na starcie programu. Oryginały znikają po czasie retencji (5 s – 7 dni, zakładka „Ustawienia i retencja”).

## Broker: przetwarzanie równoległe na strumieniu RTSP (`potoki/broker/`)

Od 2026-12-02 każde zadanie przechodzi przez brokera (`zadania.przetworz_zadanie` → `broker/uruchom.py`). Opisy wątków w rozdziałach 1–2 dotyczą starego przetwarzania w jednym procesie (`wideo/przebieg.py`). Zostało ono już tylko dla uruchamiania z konsoli (`python -m chillicenzo.potoki.wideo`) i testów.

| Proces | Język | Co robi |
|---|---|---|
| `producent.exe` | C | uruchamia ffmpeg jako serwer RTSP (`-rtsp_flags listen`) i drugi ffmpeg, który wysyła plik (i ewentualnie MP3) jako strumień RTSP po TCP; klatki ze strumienia (`yuv420p`) i dźwięk (16 kHz mono, kawałki po 1 s) wkłada do pamięci wspólnej |
| `broker.exe` | C | kolejka zdarzeń (IOCP, named pipe); każdą klatkę wysyła **naraz** do procesu twarzy i procesu tekstu, dźwięk do procesu mowy; pilnuje kolejności klatek |
| `pracownik.py --rola twarze` | Python | InsightFace: wykrywanie, śledzenie, reporter; odsyła tylko ramki |
| `pracownik.py --rola tekst` | Python | RapidOCR (`TekstWTle`, co 8. klatka); odsyła ramki z kilkuklatkowym opóźnieniem |
| `pracownik.py --rola mowa` | Python | zbiera dźwięk ze strumienia, po końcu strumienia Whisper i dane osobowe na całym nagraniu |
| `cenzor.exe` ×2 | C | pikselizuje ramki w klatce w pamięci wspólnej (średnia w kratce, jak `INTER_AREA`) |
| `wyjscie.exe` | C | klatki po kolei na stdout → ffmpeg (NVENC albo x264) → plik obrazu |

- **Pamięć wspólna:** 32 miejsca na klatki (do 4K). Przez rurę idą tylko krótkie wiadomości (808 bajtów, np. „klatka 17 w miejscu 5”). Układ jest w `protokol.h` i `wspolne.py`.
- **Kolejność:** klatka idzie do cenzora dopiero, gdy **oba** wykrywania oddadzą ramki tej klatki, a do wyjścia zawsze po kolei. Za dużo ramek (ponad 64) = cała klatka w dużych kratkach.
- **Bez gubienia klatek:** jak przetwarzanie nie nadąża, producent czeka na wolne miejsce, a TCP wstrzymuje wysyłanie strumienia.
- **Błędy:** proces z błędem wysyła `BLAD` (opis w swoim logu, linijka `BLAD: ...`); aplikacja zabija wszystkie procesy, usuwa niedokończony wynik i zadanie wraca do `OCZEKUJE` z tym opisem. Klatka nigdy nie trafia do wyniku przed oboma wykrywaniami.
- **Dźwięk wyniku:** po obrazie dołączamy dźwięk z oryginału (albo MP3) z filtrem: wyciszenia z procesu mowy i zmiana głosu.
- **Pomiar (film 4K, 39 s, 985 klatek, RTX 3060):** modele gotowe po 9,7 s, strumień przetworzony w 30,3 s (ok. 32 kl/s), całość 43 s. Średnio na klatkę: twarze 22 ms, tekst 17 ms, cenzor 3,6 ms, wyjście 11 ms (procesy liczą naraz). Twarze i tekst liczą na karcie w osobnych procesach, więc nie potrzebują już wspólnej blokady `BLOKADA_KARTY`.
- **Kompilacja:** `uruchom.zbuduj_programy` kompiluje pliki `.c` do `potoki/broker/bin/` (gcc z MSYS2, `-static`), gdy programów nie ma albo źródła są nowsze.

## 1. Odczyt klatek (`potoki/ffmpeg.py`)

- **Dekodowanie:** ffmpeg dekoduje film na **procesorze**. Dekodowanie na karcie odrzuciliśmy, bo spowalniało modele.
- **Liczba klatek:** filmy powyżej 30 kl/s ffmpeg zmniejsza do 30 (filtr `fps`). `-fps_mode passthrough` sprawia, że każda klatka pojawia się dokładnie raz (ważne przy filmach z telefonu, które mają zmienną liczbę klatek).
- **Format:** surowe `yuv420p` idzie rurą z buforem 1 MB, a `cv2.cvtColor` zamienia je na BGR. Jeden bufor jest używany dla wszystkich klatek.
- **Czytanie z wyprzedzeniem:** osobny wątek odczytu czyta do 8 klatek do przodu.

## 2. Wątki (działają równocześnie)

| Wątek | Co robi | Gdzie liczy |
|---|---|---|
| odczyt | ffmpeg → klatki | procesor |
| twarze | wykrywanie, śledzenie, rozpoznawanie reportera, rozmycie twarzy; robi też kopię klatki do szukania tekstu | karta (DirectML) i procesor |
| tekst: wykrywanie | DBNet: gdzie jest coś, co wygląda na tekst | karta (DirectML) |
| tekst: odczyt | odczyt ramek i decyzja, czy to napis | procesor |
| główny | czeka na ramki tekstu, rozmazuje tekst, oddaje klatki do zapisu | procesor |
| zapis | BGR → yuv420p → ffmpeg NVENC | procesor i koder na karcie |
| mowa | Whisper, szukanie danych osobowych, przygotowanie dźwięku | karta (CUDA) i procesor |

- **Blokada karty:** wykrywanie twarzy, rozpoznawanie twarzy i wykrywanie tekstu korzystają z jednej blokady `BLOKADA_KARTY`. Dwa modele DirectML liczone naraz z różnych wątków wywracały program.
- **Whisper:** liczy przez CUDA (inną bibliotekę), więc nie korzysta z tej blokady.

## 3. Twarze (`twarze.py` + `face_censor_engine.py`)

- **Tak, obraz jest zmniejszany przed wykrywaniem twarzy.** Dłuższy bok jest zmniejszany do 800 px z zachowaniem proporcji, a wymiary są zaokrąglane do wielokrotności 32:
  - 1080p i 4K → **800×448**,
  - film pionowy → 448×800.

  Bez tego model wpisywałby klatkę w kwadrat 800×800 i liczył pusty czarny pas. Przy 800×448 wykrywanie trwa ok. 8 ms zamiast 14 ms, a twarze mają tę samą skalę.
- **Zmniejszanie przed blokadą karty:** zmniejszenie (`cv2.resize`) robimy jeszcze przed wzięciem blokady karty, żeby karta nie czekała, aż procesor zmniejszy 25 MB klatki 4K. Ramki są potem przeliczane z powrotem na pełną klatkę.
- **Wykrywanie:**
  - model RetinaFace (MobileNetV2, plik `retinaface_mv2.onnx`), próg pewności 0,30,
  - wykrywanie działa **co 2. klatkę** (`detect_interval=2`),
  - pomiędzy wykryciami tracker przesuwa ramki o przewidywaną prędkość.
- **Śledzenie:**
  - twarz jest dopasowywana do przewidzianej pozycji, gdy IoU ≥ 0,15,
  - tor bez wykrycia jest pamiętany przez `fps` wykryć (ok. 2 s), więc można go odnaleźć,
  - twarz zgubiona przez wykrywanie jest **dalej rozmazywana przez 1 s** w przewidzianym miejscu, a jej prędkość co krok spada o połowę, żeby ramka nie odjechała. Dotyczy to tylko twarzy wykrytych co najmniej 2 razy, bo pojedyncze fałszywe wykrycie wisiałoby inaczej rozmyte przez całą sekundę.
  - **rozmycie wstecz** (`RamkiWstecz` w `twarze.py`): ramki klatek są oddawane z opóźnieniem 0,4 s (najwyżej 12 klatek). Nowa twarz jest rozmazywana także na klatkach sprzed pierwszego wykrycia, w miejscu cofniętym o ruch kamery, a ramka blisko krawędzi kadru sięga do samej krawędzi. Bez tego twarz wjeżdżająca w kadr była przez 2–3 klatki odkryta (widoczne usta, nos, okulary), bo model wykrywa ją dopiero, gdy widać jej większość.
- **Czy to reporter:**
  - sprawdzamy to dla nowej twarzy; rozpoznanego reportera potem co 30 klatek, a twarz jeszcze nierozpoznaną przy każdym wykryciu (inaczej jedno nieudane porównanie zostawiało reportera zakrytego na sekundę),
  - twarz jest wycinana z klatki w **pełnej rozdzielczości** (112×112, wyrównana według punktów: oczy, nos, usta),
  - ArcFace na karcie liczy wektor 512 liczb, po jednej twarzy (DirectML zwalnia na stałe przy różnych rozmiarach wejścia),
  - podobieństwo (cosinus) ≥ 0,38 oznacza reportera, 3 nieudane sprawdzenia z rzędu oznaczają, że to już nie reporter.
- **Wektor reportera:** średnia z wektorów z jego zdjęć. Bez zdjęć to same zera, więc nikt nie pasuje i **rozmazujemy wszystkich**.
  - Każde zdjęcie dostaje własny rozmiar wykrywania: poziomy 800×448 albo pionowy 448×800, ten, w którym twarz wychodzi większa. Innych rozmiarów nie używamy, bo DirectML zwalnia na stałe przy nowych rozmiarach wejścia. Potem model wraca do rozmiaru filmu.
  - Zdjęcie bez twarzy jest pomijane, a błąd pojawia się dopiero wtedy, gdy żadne zdjęcie nie ma twarzy.
- **Rozmycie:**
  - na pełnej klatce, w miejscu,
  - ramka powiększona o 25% z każdej strony,
  - pikseloza: 8 kratek na krótszym boku, każda kratka to średni kolor swojego pola.
- **Kopia do tekstu:** wątek twarzy robi kopię klatki do szukania tekstu **przed** rozmyciem twarzy, bo rozmyta twarz mogłaby wyglądać jak napis.

## 4. Tekst (`tekst.py`)

1. **Kiedy:** co 8. klatkę. Wcześniej było co 3., ale ramki i tak trzymamy przed i po wykryciu (punkt 7). Co 5, co 6 i co 8 klatek rozmazany tekst wychodził podobnie, a co 8 cały film liczy się wyraźnie szybciej.
2. **Na czym szukamy:** na kopii klatki, której dłuższy bok ma najwyżej **1920 px**: 1080p idzie w pełnej rozdzielczości, a 4K jest zmniejszane do 1920×1080. Przy 1280 px (tak było wcześniej) drobny druk na kartkach znikał.
3. **Wykrywanie na karcie:**
   - DBNet z progiem pewności 0,3 (przy 0,5 część linijek z kartek przepadała),
   - model dostaje zwykłą klatkę w bajtach (0–255). Zamiana na liczby, normalizacja i przestawienie osi dzieją się w samym modelu na karcie, a nie w numpy na procesorze. Wynik jest ten sam, a dla 1920×1088 oszczędza to ok. 14–28 ms procesora i 4 razy mniej danych idzie na kartę,
   - osobna sesja modelu na każdy rozmiar obrazu (ten sam problem z DirectML).
4. **Bloki linijek:**
   - „linijka” to ramka co najmniej 2 razy szersza niż wysoka,
   - linijki uznajemy za sąsiednie, gdy:
     - ich wysokości różnią się najwyżej 2 razy,
     - i leżą jedna pod drugą z przerwą najwyżej 1,5 wysokości linijki albo są kawałkami tej samej linijki obok siebie,
   - **3 lub więcej sąsiednich linijek** tworzą blok: rozmazujemy wszystkie bez odczytu, a do tego obrys całego bloku.
5. **Pozostałe ramki:**
   - **najpierw pamięć:** ta sama ramka co w poprzednim wykrywaniu bierze stamtąd decyzję. „Ta sama” znaczy: IoU ≥ 0,5 albo podobny rozmiar (±30%) i przesunięcie mniejsze niż jej wysokość. Decyzję „napis” sprawdzamy od nowa co 10 wykryć, a „nie napis” co 4.
   - **jeśli w pamięci jej nie ma, odczyt na procesorze** (chiński model PP-OCRv4): napis to co najmniej 2 litery łacińskie lub polskie albo cyfry przy pewności odczytu ≥ 0,5,
   - z długiej linijki czytamy tylko początek (do 8 wysokości, ok. 10 znaków). RapidOCR dopełnia wszystkie wycinki w paczce do szerokości najdłuższego, więc jedna długa linijka potrafiła wydłużyć odczyt z ok. 55 do 360 ms.
   - **odrzuconą linijkę czytamy jeszcze raz, obróconą o 180°** (kartka trzymana do góry nogami).
6. **Dwa wątki:** kiedy procesor czyta wykrycie N, karta już szuka tekstu dla wykrycia N+1.
7. **Czas:**
   - klatka czeka na wyniki **dwóch następnych** wykryć,
   - ramki z jednego wykrycia rozmazują tekst od 16 klatek przed nim do 20 klatek po nim (trzymanie 12 klatek zamiast 6 pomaga przy kartce w ruchu), dzięki temu napis, który dopiero się pojawia, też jest rozmyty, a rozmycie nie mruga,
   - opóźnienie: 9–16 klatek plus czas liczenia (ok. 0,5–0,7 s).
8. **Rozmycie:** ramka powiększona o 0,3 wysokości linijki, kratka pikselozy ma 1/3 wysokości ramki.

## 5. Zapis

- **Zamiana i kodowanie:** wątek zapisu zamienia klatki BGR na yuv420p i wysyła je rurą do ffmpeg:
  - **NVENC H.264** (preset p4, cq 23) do 4096 px,
  - x264 veryfast crf 20 powyżej 4096 px albo bez karty NVIDIA.
- **Rozdzielczość wyniku:** opcjonalne skalowanie robi ffmpeg.
- **Ze zmianą głosu:** obraz najpierw trafia do pliku tymczasowego `_obraz`, bo filtr dźwięku jest znany dopiero po rozpoznaniu mowy.
- **Bez zmiany głosu:** dźwięk jest brany prosto z oryginału (głos bez zmian).

## 6. Dźwięk (`potoki/audio/`)

1. **Na starcie filmu** osobny wątek dekoduje dźwięk (16 kHz mono).
2. **Whisper:**
   - faster-whisper na karcie przez CUDA (`int8_float16`), a gdy się nie da, na procesorze (4 wątki),
   - język polski albo angielski (Whisper sam wybiera dla każdego kawałka dźwięku), beam 5, czasy każdego słowa,
   - VAD pomija ciszę dłuższą niż 300 ms,
   - 41 s dźwięku zajmuje ok. 4,5 s.
3. **Dane osobowe w słowach:**
   - **spaCy:** osoby → `PERSON`, miejsca → `ADDRESS`,
   - **wzorce:** `PHONE`, `PESEL`, `NIP`, `REGON`, kod pocztowy, numer domu,
   - **nasze reguły (`reguly.py`):**
     - liczby sklejone z kawałków (5 i więcej cyfr wyciszamy zawsze),
     - podpowiedzi typu „telefon”, „pesel” (także z pomyłkami Whispera),
     - „nazywam się …”,
     - adresy e-mail,
     - daty (liczba obok nazwy miesiąca, z rokiem), np. data urodzenia,
     - seria dokumentu przed numerem („ABC 123456”) i podpowiedź stojąca za liczbą („… to mój kod pocztowy”),
     - po słowach „numer”, „telefon”, „PESEL” wyciszamy też czas od tego słowa do liczby (do 2,5 s), bo Whisper gubi początek dyktowanego numeru.
4. **Przedziały:** margines ±0,35 s, nachodzące na siebie są łączone.
5. **Filtr:** najpierw `rubberband` (wysokość głosu = 2^(półtony/12)), potem `volume=0` w przedziałach. Wyciszenie musi być po zmianie głosu, inaczej na brzegach słychać resztki słów.
6. **Przygotowanie dźwięku:** dźwięk po filtrze (AAC) jest przygotowywany zaraz po rozpoznaniu mowy, jeszcze w trakcie liczenia klatek. Na końcu zostaje tylko dołączenie z `-c copy` (0,1–0,2 s zamiast 1,5 s).
7. **Wynik i logi:** w statystykach zapisujemy tylko rodzaj i czas, np. „PHONE 38.4–39.8 s”. Samych słów nie zapisujemy nigdzie.

## 7. Szybkość (1080p, 41 s, laptop po przerwie)

| | Czas |
|---|---|
| całość 1080p 30 kl/s | ok. 33,5 s (37 kl/s, ok. 22% szybciej niż film) |
| twarze | ok. 19 ms na klatkę |
| wykrywanie tekstu (1920 px) | ok. 88 ms co 8 klatek |
| odczyt tekstu | ok. 130 ms co 8 klatek |
| całość 4K 25 kl/s | ok. 52 s (20 kl/s), pomiar sprzed zmian tekstu, nie powtarzany |

Dla porównania: tekst w 1280 px co 3 klatki (stare ustawienie) dawał ok. 31 s, ale rozmazywał tylko ok. 90% tekstu na kartkach.

Przy 4K wąskie gardło to twarze (33 ms na klatkę) i zapis (17 ms na klatkę), a nie tekst.

## 8. Słabe miejsca

- **Fałszywe twarze na nadrukach:** wykrywanie twarzy co jakiś czas bierze za twarz rysunek (np. buźkę z nadruku na koszulce). Jeśli złapie go co najmniej 2 razy, jest on teraz rozmazywany bez przerwy, a nie tylko w pojedynczych klatkach.
- **Tekst na kartkach:** pomiar na 15 klatkach z czytelnymi kartkami (ręcznie zaznaczone obszary tekstu), średnia z 4 przesunięć startu filmu: rozmazane jest ok. 96,5% ich powierzchni (najgorsze przesunięcie 95,5%, wcześniej ok. 90%). To tylko jeden film i mała próbka, wynik waha się o 1–2 punkty. Najsłabiej wypada kartka podniesiona i przesuwana w ręce, gdy obok jest druga (68–88% zależnie od chwili wykrycia): w takich klatkach linijki bywają nierozmyte i czytelne. Kartki rozmazane ruchem albo widoczne tylko rogiem (tekst i tak nieczytelny) są łapane słabo.
- **Nie mierzone:** tekst na ekranach monitorów (zwykle nie jest rozmazywany, bo jest drobny) i karteczka przypięta do tablicy. Tablic rejestracyjnych nie było na filmie testowym.
- **Fałszywe rozmycia:** głównie prawdziwy tekst poza kartkami (logo JBL, nadruk na koszulce), czasem mała ramka przy pinezkach na tablicy albo przy krawędzi w poruszonej klatce.
- **Klucz szyfrowania:** leży w zwykłym pliku w profilu użytkownika Windows, bez dodatkowej ochrony (np. DPAPI). Kto ma dostęp do tego konta Windows, może odszyfrować magazyn. Konto „archiwum” chroni odtwarzanie oryginałów tylko w aplikacji.
