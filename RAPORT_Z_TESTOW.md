# Raport z testów oprogramowania — ChilliCenzo

Data testów: 2026-12-07 (pierwsza tura) i 2026-12-08 (poprawki i powtórka)  Gałąź: `retinaface` (commit `5b56d99` + niezacommitowane zmiany)
Sprzęt/konfiguracja wykryta w logach: koder NVENC, Whisper `small` przez Vulkan (brak bibliotek CUDA), detekcja i OCR przez DirectML.

**Jak testowano.** Testy automatyczne (`pytest`) oraz skrypty wywołujące warstwę usług i pełny potok
(te same funkcje, których używa okno) na osobnym, tymczasowym magazynie z osobnym kluczem — prawdziwy `magazyn/`
i konta nie były ruszane. Materiały: `filmtext.mp4` (1080p H.265, 41 s), `testowanie.mp4` (4K H.264, 39 s),
`martin-golf.mp4` (4K H.265, 71 s, obrót 180° w metadanych), `tekst.mp3`, `ponad30min.mp3`, zdjęcia `ola1–6.png`.
Wyniki oceniane: `ffprobe`, przegląd klatek, niezależny detektor twarzy (SCRFD 1280 px) na oryginale vs wynik,
transkrypcja oryginału i wyniku (Whisper) zestawiona z wyciszonymi przedziałami.

**Czego nie testowano** (oznaczone „DO RĘCZNEGO SPRAWDZENIA”): okna i klawiatura na żywo, czytnik ekranu,
logowanie prawdziwą aplikacją w telefonie, instalacja od zera, prawdziwa kamera IP i widz z innego komputera w sieci,
nagranie z mową po angielsku (wszystkie materiały są po polsku).

**Druga tura (2026-12-08).** Błędy 1–4 i 8 poprawione w kodzie, MediaMTX v1.21.4 pobrany, dopisane testy automatyczne
(łącznie 282, wszystkie zaliczone). Powtórzone przebiegi na tych samych filmach, obie kontrole (twarze, mowa) i nowe
przypadki: tryb na żywo, wejście `.mov`, film bez dźwięku.

Legenda: **OK** = działa poprawnie, **UWAGA** = działa z zastrzeżeniem, **BŁĄD** = patrz tabela 1.

---

## 1. Wykryte błędy

| Nr | Opis wykrytego błędu | Opis usunięcia błędu |
|----|----------------------|----------------------|
| 1. | **Twarz częściowo odkryta, gdy dopiero wjeżdża w kadr.** `filmtext.mp4` ok. 8,1 s (klatki 242–243): twarz ucięta górną krawędzią kadru — widoczne okulary, nos i usta, bez pikselizacji. `martin-golf.mp4` ok. 44–52 s: w kilku klatkach pikselizacja zakrywa tylko część twarzy. Przyczyna: model wykrywa twarz dopiero, gdy widać jej większość, więc 2–3 klatki przed pierwszym wykryciem zostawały odkryte. | **Poprawione.** Ramki klatek są oddawane z opóźnieniem 0,4 s (`RamkiWstecz` w `potoki/wideo/twarze.py`, użyte w `broker/pracownik.py`): nowa twarz jest rozmazywana także na klatkach sprzed wykrycia, w miejscu cofniętym o ruch kamery, a ramka przy krawędzi sięga do krawędzi. Kontrola po poprawce (co 3. klatka wyniku): filmtext 0/310, testowanie 0/657, golf 3/613 (było 6; pozostałe to koło samochodu i dwie nieostre plamy w ciemności). Pomiar klatka po klatce: filmtext 23 → 16, golf 16 → 10 — pozostałe to pomyłki detektora kontrolnego (słuchawki, koła, twarz z kreskówki na ekranie) i bardzo małe, nieostre twarze nocą. **Pozostaje ograniczenie:** twarz o wysokości poniżej ok. 70 px w 4K w ciemności bywa niewykryta; sam podbródek/usta ucięte krawędzią kadru (bez oczu) nie są rozmazywane. |
| 2. | **Dane osobowe w mowie wyciszane niekompletnie.** (a) numer dyktowany cyfra po cyfrze — w `martin-golf.mp4` z 7 cyfr numeru telefonu wyciszone tylko 2 ostatnie, w drugim numerze pierwsze człony słyszalne; (b) pierwsza cyfra numeru PESEL w `tekst.mp3` słyszalna; (c) data urodzenia nie jest wyciszana; (d) seria dokumentu („ABC”) przed numerem słyszalna w `testowanie.mp4`; (e) `martin-golf.mp4` ok. 48 s: imię po „mam na imię” słyszalne; (f) kod pocztowy wypowiedziany między miastem a ulicą niewyciszony. *Sprostowanie do pierwszej tury:* `testowanie.mp4` jest po polsku — uwaga o „nagraniu po angielsku” wynikała z błędnie wymuszonego języka w moim skrypcie kontrolnym, nie z błędu programu. | **Poprawione** (`potoki/audio/reguly.py`, `glos.py`, `broker/pracownik.py`): daty (liczba + nazwa miesiąca + rok); seria dokumentu przed numerem; po słowach „numer/telefon/PESEL” wyciszany jest też czas od tego słowa do liczby (do 2,5 s); podpowiedź stojąca za liczbą („… kod pocztowy”, także przekręcona); imię wyciszane razem z końcem zwrotu „mam na imię”; zapas 1 s dla liczby uciętej na brzegu kawałka dźwięku; margines 0,25 → 0,35 s; przerwa krótsza niż 2,5 s między dwoma wyciszeniami też jest wyciszana (serie danych). Kontrola po poprawce (transkrypcja dźwięku wyniku): w `filmtext`, `testowanie`, `martin-golf` i `tekst.mp3` nie słychać żadnego numeru, daty, PESEL-u, imienia, nazwiska ani adresu. **Skutek uboczny:** wycisza się więcej zwykłych słów obok danych (np. `tekst.mp3`: jeden ciągły ton 12–38 s, bo dane padają tam jedno po drugim). |
| 3. | **Tekst rozmazywany zależnie od rozdzielczości wyniku.** Ten sam film 4K: przy wyniku 4K napisy na grzbietach książek i logo laptopa są rozmazane, przy wyniku 1280×720 — nie (potok liczył wtedy na klatkach pomniejszonych do 720p). | **Poprawione** (`rozmiar_potoku` w `broker/uruchom.py`): przy włączonym Tekście potok nie schodzi poniżej 1920 px na dłuższym boku, a do rozmiaru wyniku skaluje dopiero koder. Sprawdzone na klatce: wynik 720p ma te same rozmycia co 4K. Koszt: 4K → 720p ze wszystkimi opcjami trwa 26 s zamiast 21 s. |
| 4. | **Walidacja zdjęć reportera tylko po rozszerzeniu.** Plik tekstowy nazwany `.png` został przyjęty jako zdjęcie reportera (błąd wychodził dopiero przy przetwarzaniu). | **Poprawione** (`dane/reporterzy.py`): każdy plik jest próbnie dekodowany; plik, który nie jest obrazem (także pusty), jest odrzucany z komunikatem „Pliku … nie da się otworzyć jako zdjęcia. Jest uszkodzony albo ma złe rozszerzenie.” i nic po nim nie zostaje w magazynie. |
| 5. | **Spadek jakości dźwięku przy opcji „Głos”.** Wynik ma dźwięk mono 16 kHz (MP3), podczas gdy bez opcji „Głos” zostaje stereo 48 kHz. | Bez zmian — uznane za akceptowalne (decyzja z 2026-12-08). |
| 6. | **Tryb na żywo nie działał na tym komputerze: brak MediaMTX.** Folder `narzedzia/mediamtx` był pusty; uruchomienie strumienia kończyło się komunikatem „Brak MediaMTX. Uruchom instaluj.ps1 albo skrypty/pobierz_mediamtx.py.”, a 7 testów `test_strumien.py` było pomijanych. | **Usunięte** — `python skrypty\pobierz_mediamtx.py` pobrał MediaMTX v1.21.4 (suma SHA-256 sprawdzana przez skrypt). Testy `test_strumien.py` przechodzą, tryb na żywo przetestowany (sekcja I). To był brak w instalacji, nie w kodzie. |
| 7. | (obserwacja) Napis niełaciński (japoński nadruk na koszulce) nie jest rozmazywany — zgodne z regułą „≥ 2 litery łacińskie lub cyfry”. | Bez zmian — uznane za nieistotne (decyzja z 2026-12-08). |
| 8. | **Reporter zbyt często zakrywany.** `martin-golf.mp4` ze zdjęciami reportera `m1–m7.png`: reporter rozmazany przy 123 z 647 wykryć jego twarzy (19%). Zdjęcia są dobre (udane porównania 0,6–0,95 przy progu 0,38). Przyczyna: twarz, której porównanie się nie udało (wjazd w kadr, ruch, telefon przy twarzy), była sprawdzana ponownie dopiero po 30 klatkach, a po trzech nieudanych pod rząd — po kolejnych 30. | **Poprawione** (`potoki/wideo/face_censor_engine.py`, stała `PONOWNE_SPRAWDZENIE_OBCEGO`): twarz nierozpoznana jako reporter jest porównywana przy każdym wykryciu; rozpoznany reporter nadal co 30 klatek; bez zdjęć reportera nic się nie zmienia. Po poprawce: reporter rozmazany przy 17 z 647 wykryć (2,6%), druga osoba zakryta przy wszystkich 446 wykryciach. Koszt: 512 porównań zamiast 148 na 71 s filmu (cały przebieg 66 s). **Uwaga:** najwyższy wynik obcej twarzy w tym filmie to 0,33 przy progu 0,38 — zapas jest niewielki, a pomiar pochodzi z jednego filmu; przy większej liczbie prób rośnie ryzyko, że obca osoba zostanie uznana za reportera. Nowa twarz reportera jest też nadal zakrywana na kilku klatkach sprzed pierwszego wykrycia (rozmycie wstecz z błędu 1). |

---

## 2. Przetestowane funkcjonalności

### A. Instalacja i uruchomienie

| Nr | Funkcjonalność | Uwagi |
|----|----------------|-------|
| 1. | Instalacja jednym krokiem (`uruchom.bat` na czystym folderze) | DO RĘCZNEGO SPRAWDZENIA. Sam krok MediaMTX (`skrypty\pobierz_mediamtx.py`) działa. |
| 2. | Ponowne uruchomienie bez reinstalacji | DO RĘCZNEGO SPRAWDZENIA. |
| 3. | Testy automatyczne `python -m pytest` | **OK** — 282 zaliczone, 0 pominiętych, 0 nieudanych, ok. 125 s (pierwsza tura: 268 zaliczonych, 7 pominiętych z braku MediaMTX). |
| 4. | Brak wymaganych narzędzi (ffmpeg, gcc) | DO RĘCZNEGO SPRAWDZENIA. Dla braku MediaMTX komunikat jest czytelny. |
| 5. | Logi bez danych wrażliwych | **OK** — w `logi/chillicenzo.log` brak haseł i wypowiedzianych danych (sprawdzone nazwiska i miasta z nagrań), tylko typy (PERSON, NUMER…). Plik kont nie zawiera jawnych haseł, sekretów 2FA ani kodów zapasowych. |

### B. Logowanie, 2FA i konta (warstwa usług; okna — ręcznie)

| Nr | Funkcjonalność | Uwagi |
|----|----------------|-------|
| 6. | Pierwsze konto administratora + 10 kodów zapasowych | **OK**; drugie „pierwsze konto” odrzucone. |
| 7. | Walidacja loginu i hasła | **OK** — hasło < 12 znaków, hasło z loginem, login 2-znakowy i z polskimi znakami odrzucone. Login wielkimi literami jest przyjmowany i zamieniany na małe. |
| 8. | Zły kod przy parowaniu 2FA | **OK** — konto nie powstaje. |
| 9. | Okno kodów zapasowych (Kopiuj, Zapisz, pole wyboru) | DO RĘCZNEGO SPRAWDZENIA. |
| 10. | Poprawne logowanie | **OK**. |
| 11. | Błędne dane — ten sam komunikat | **OK** — nieznany login, złe hasło, zły kod i brak kodu dają „Nieprawidłowy login, hasło lub kod.” |
| 12. | Puste pola / zła postać kodu w oknie | DO RĘCZNEGO SPRAWDZENIA (pokryte testami `test_gui`/`test_logowanie`). |
| 13. | Kod TOTP jednorazowy, okno ±30 s | **OK** — ten sam kod drugi raz odrzucony, kod sprzed 90 s odrzucony, kod z poprzedniego kroku przyjęty. |
| 14. | Kod zapasowy | **OK** — działa raz, także bez kreski i małymi literami; licznik kodów maleje (10 → 8). |
| 15. | Dodanie konta | **OK** — hasło tymczasowe 19 znaków; duplikat, zła rola i zły login odrzucone. |
| 16. | Pierwsze logowanie nowego konta | **OK** — wymuszona zmiana hasła i 2FA; hasło = tymczasowe i za krótkie odrzucone; bilet konfiguracji wygasa po 10 min. |
| 17. | Przerwanie konfiguracji konta (okno) | DO RĘCZNEGO SPRAWDZENIA. |
| 18. | Reset hasła przez admina | **OK** — stare hasło nie działa, wymuszona zmiana. |
| 19. | Reset 2FA przez admina | **OK** — stary sekret nie działa, parowanie od nowa. |
| 20. | Wyłączenie / włączenie konta | **OK** — „Konto jest wyłączone. Skontaktuj się z administratorem.” |
| 21. | Usunięcie konta | **OK** (klawisz Delete w tabeli — ręcznie). |
| 22. | Ochrona własnego konta i ostatniego admina | **OK**; konto archiwum nie może dodawać, usuwać ani resetować kont (`BrakUprawnien`). |
| 23. | Moje konto — zmiana hasła | **OK**. |
| 24. | Moje konto — nowe kody zapasowe | **OK** — stare kody przestają działać. |
| 25. | Moje konto — sparowanie nowej aplikacji | **OK** — stara aplikacja przestaje działać. |

### C. Role i uprawnienia

| Nr | Funkcjonalność | Uwagi |
|----|----------------|-------|
| 26. | Zakładki administratora | OK w testach automatycznych (`test_gui`); wygląd — ręcznie. |
| 27. | Zakładki konta „archiwum” | OK w testach automatycznych; wygląd — ręcznie. |
| 28. | Odtwarzanie oryginałów tylko dla archiwum | DO RĘCZNEGO SPRAWDZENIA. |

### D. Wgrywanie filmów

| Nr | Funkcjonalność | Uwagi |
|----|----------------|-------|
| 29. | Wgranie poprawnego filmu | **OK** — H.265 1080p, H.264 4K i H.265 4K przyjęte, status OCZEKUJE. Wejście `.mov` (ten sam film 4K przepakowany do MOV): przyjęte i przetworzone ze wszystkimi opcjami w 32 s, wynik 1080p poprawny. |
| 30. | Odrzucenie złego pliku | **OK** — `.avi`, `.mkv`, `.mp3`: „Dozwolone są tylko pliki MP4 i MOV.”; MP4 z kodekiem MPEG-4: „Dozwolone są tylko kodeki H.264 i H.265.”; plik tekstowy `.mp4`: „Nie udało się odczytać pliku…”; MP3 nazwany `.mp4`: „Plik nie zawiera obrazu.” |
| 31. | Limit 30 minut | **OK** — film 30:05 odrzucony („Film jest dłuższy niż 30 minut (30:05)…”), 30:00 przyjęty. W folderze `video` nie było filmu > 30 min (tylko MP3), użyto filmu wygenerowanego. |
| 32. | Szyfrowanie magazynu | **OK** — plik i lista zaczynają się od `CCZ1`, ffprobe nie otwiera pliku, nazwy filmów nieczytelne; odszyfrowana kopia identyczna z oryginałem; zmiana 1 bajtu wykryta. |
| 33. | Usunięcie filmu | **OK** (blokada usuwania w trakcie przetwarzania — ręcznie). |
| 34. | „Zapisz wynik…” tylko dla zaakceptowanego | DO RĘCZNEGO SPRAWDZENIA. |
| 35. | Zamknięcie okna w trakcie wgrywania | DO RĘCZNEGO SPRAWDZENIA. |

### E. Reporterzy

| Nr | Funkcjonalność | Uwagi |
|----|----------------|-------|
| 36. | Dodanie reportera | **OK** — „Ola”, 6 zdjęć, zdjęcia zaszyfrowane. |
| 37. | Walidacja reportera | **OK po poprawce** — brak nazwy, 0 i 18 zdjęć, MP3, powtórzona nazwa, plik tekstowy `.png` i pusty `.jpg` odrzucone; zdjęcie w folderze z polskimi znakami przyjęte. |
| 38. | Zdjęcie bez twarzy | **OK** — przetwarzanie przerwane po 3 s: „Nie wykryto żadnej twarzy na przekazanych zdjęciach referencyjnych.”, film wraca do OCZEKUJE. |
| 39. | Usunięcie reportera | **OK** — zdjęcia usunięte z dysku. |

### F. Przetwarzanie pliku

| Nr | Funkcjonalność | Uwagi |
|----|----------------|-------|
| 40. | Pełne przetwarzanie | **OK** — 3 filmy, status DO_AKCEPTACJI, postęp rośnie 0 → 100%. |
| 41. | Brak zaznaczonych opcji | **OK** — „Wybierz co najmniej jedną opcję: twarze, tekst lub głos.” |
| 42. | Brak wgranego filmu (okno) | DO RĘCZNEGO SPRAWDZENIA. |
| 43. | Rozmazywanie twarzy | **OK po poprawce** — twarz wjeżdżająca w kadr jest zakryta także przed pierwszym wykryciem (błąd 1). Kontrola: filmtext 0/310, testowanie 0/657, golf 3/613 wątpliwych. |
| 44. | Pominięcie reportera | **OK** — reporter utworzony z kadrów rozmówczyni z `testowanie.mp4`: jej twarz ostra przez cały film, druga osoba rozmazana. „Ola” nie występuje w żadnym z filmów — z jej zdjęciami rozmazani są wszyscy (poprawnie). Bez reportera — rozmazani wszyscy. Reporter obecny w filmie ze zdjęciami `m1–m7` (`martin-golf.mp4`): po poprawce 8 ostry przy 97% wykryć, druga osoba zakryta cały czas. |
| 45. | Małe i trudne twarze | UWAGA — bardzo małe, nieostre twarze w ciemności (`martin-golf.mp4`, ok. 7–11 s) bywają pomijane w pojedynczych klatkach; podbródek ucięty krawędzią kadru nie jest rozmazywany (ograniczenie opisane przy błędzie 1). |
| 46. | Rozmazywanie tekstu i tablic | **OK po poprawce** — tablice rejestracyjne (także aut w tle), kartka z tekstem, ekran laptopa i monitora, legitymacja, grzbiety książek: rozmazane, tak samo przy wyniku 4K i 720p. Napis niełaciński pominięty (uwaga 7). |
| 47. | Wyciszanie danych osobowych (PL) | **OK po poprawce** — imiona i nazwiska, PESEL, telefon, data urodzenia, numer i seria dokumentu, miasta, ulica, kod pocztowy: wyciszone tonem 1 kHz; w transkrypcji wyniku nie zostaje żadna z tych danych. Nadmiarowo wyciszane zwykłe słowa obok danych i krótkie przerwy między danymi. Ostateczna ocena — odsłuch ręczny. |
| 48. | Wyciszanie danych osobowych (EN) | NIE TESTOWANO na nagraniu — w materiałach nie ma mowy po angielsku (sprostowanie przy błędzie 2). Reguły angielskie pokryte tylko testami automatycznymi. |
| 49. | Zmiana głosu | **OK technicznie** — przebiegi z +4, −4, 0, +12 i −12 półtonów zakończone poprawnie, dźwięk ma długość filmu (różnica ≤ 0,4 s). Brzmienie i brak trzasków — do odsłuchu ręcznego. Jakość: błąd 5. |
| 50. | Tylko wybrane opcje | **OK** — tylko Twarze: 0 klatek z tekstem, 0 wyciszeń, dźwięk oryginalny stereo 48 kHz; tylko Tekst: 0 twarzy; tylko Głos: obraz nietknięty. |
| 51. | Osobny dźwięk MP3 | **OK** — wynik ma dźwięk z MP3 z wyciszonymi danymi; MP3 36-minutowy przycięty do 41 s filmu. `.wav`, brak pliku i plik bez dźwięku odrzucone z komunikatem. |
| 52. | Film bez dźwięku | **OK** — `filmtext.mp4` z usuniętą ścieżką dźwięku: wszystkie opcje → wynik bez dźwięku, 11 twarzy, 1181 klatek z tekstem, 0 wyciszeń, 34 s; sama opcja Głos → wynik bez zmian w obrazie, bez błędu, 7 s. |
| 53. | Format wyniku | **OK** — MP4 i MOV czytelne dla ffprobe/ffmpeg (H.264 + MP3). |
| 54. | Rozdzielczość wyniku | **OK** — jak oryginał, 1280×720, 1920×1080, 2560×1440 (powiększenie z 1080p) zgodne z wyborem. 3840×2160 jako wybór jawny — nietestowane. |
| 55. | Film 4K H.265 z telefonu z obrotem | **OK** — orientacja poprawna, 2136 klatek, 71,2 s. |
| 56. | Długość i płynność | **OK** — liczba klatek = długość × fps we wszystkich przebiegach (1235, 985, 2136). Bez opcji „Głos” wynik ma 29,97 kl/s zamiast 30 (kosmetyczne). |
| 57. | Przycisk „Anuluj” | DO RĘCZNEGO SPRAWDZENIA. |
| 58. | Zamknięcie okna w trakcie przetwarzania | DO RĘCZNEGO SPRAWDZENIA. |
| 59. | Błąd w trakcie przetwarzania | **OK** (na przykładzie błędu zdjęć reportera): film wraca do OCZEKUJE z opisem, brak wyniku, folder tymczasowy pusty. Zabicie procesu ffmpeg/brokera — ręcznie. |
| 60. | Awaria aplikacji w trakcie zadania | **OK** (naprawa na starcie): film PRZETWARZANIE → OCZEKUJE z opisem, jawne kopie i niedokończony wynik usunięte, pozostałe pliki nietknięte. |
| 61. | Kopie robocze | **OK** — po każdym przebiegu (pliki i strumienie) `tymczasowe/` puste; brak osieroconych procesów. |

### G. Akceptacja, wyniki, archiwum, statystyki

| Nr | Funkcjonalność | Uwagi |
|----|----------------|-------|
| 62. | Podgląd w „Do akceptacji” | DO RĘCZNEGO SPRAWDZENIA. |
| 63. | Akceptacja | **OK** — status ZAAKCEPTOWANY, zapisane kto zdecydował; druga decyzja odrzucona („Ten film nie czeka na akceptację.”). |
| 64. | Odrzucenie i ponowne przetworzenie | **OK** — po odrzuceniu film przetworzony ponownie, stary wynik usunięty z magazynu. |
| 65. | Zapis wyniku na dysk | **OK** — wyeksportowany plik identyczny z wynikiem i odtwarzalny. |
| 66. | Odtwarzacz i jego skróty | DO RĘCZNEGO SPRAWDZENIA. |
| 67. | Archiwum | DO RĘCZNEGO SPRAWDZENIA. |
| 68. | Statystyki | **OK** (dane) — np. `filmtext`: 11 twarzy, 1181 klatek z tekstem, 3 wyciszenia; `martin-golf`: 78 twarzy, 1309 klatek z tekstem, 4 wyciszenia. Po poprawce wyciszeń jest mniej, ale są dłuższe (sąsiednie łączą się w jedno). Wygląd zakładki — ręcznie. |

### H. Retencja i ustawienia

| Nr | Funkcjonalność | Uwagi |
|----|----------------|-------|
| 69. | Zmiana czasu retencji | **OK** (zapis/odczyt); okno — ręcznie. |
| 70. | Granice retencji | **OK** — 4 s i 7 dni + 1 s odrzucone, 5 s i 7 dni przyjęte. |
| 71. | Usunięcie oryginału po czasie | **OK** — oryginał i MP3 usunięte, wynik zostaje. |
| 72. | Film bez oryginału | **OK** — „Oryginał tego filmu został już usunięty (retencja). Nie można go przetworzyć.”, status bez zmian. |
| 73. | Retencja a trwające zadanie | **OK** — film w PRZETWARZANIE nie jest usuwany. Ochrona w trakcie strumienia — testy automatyczne (teraz uruchamiane). |

### I. Tryb na żywo (RTSP)

| Nr | Funkcjonalność | Uwagi |
|----|----------------|-------|
| 74. | Uprawnienia | **OK** — konto archiwum: „Strumień na żywo może uruchomić tylko administrator.” |
| 75. | Walidacja źródła | **OK** — brak źródła, adres nie-RTSP, adres ze spacją, film z gotową wersją: czytelne komunikaty. |
| 76. | Źródło: film z magazynu | **OK** — `filmtext.mp4` nadawany w tempie rzeczywistym; wpis NA_ZYWO z adresem dla widzów; status filmu po strumieniu bez zmian. |
| 77. | Źródło: adres RTSP | **OK** — udawana kamera (drugi serwer MediaMTX, film w pętli): strumień 1080p odebrany i ocenzurowany. Prawdziwa kamera IP — ręcznie. |
| 78. | Niedostępne źródło | **OK** — po 12 s wpis ZAKOŃCZONY z opisem „Nie udało się połączyć ze strumieniem RTSP. Sprawdź adres, login i hasło oraz czy źródło nadaje.”, bez wyniku. |
| 79. | Odbiór przez widza | **OK** — strumień dostępny ok. 16 s po starcie (wczytanie modeli + zapas opóźnienia); nagranie widza 25 s i 45 s: H.264 1080p + AAC, bez błędów odbioru. Widz z innego komputera i odtwarzacz VLC — ręcznie. |
| 80. | Cenzura obrazu na żywo | **OK** — zapisany wynik strumienia: 0 odkrytych twarzy na 250 sprawdzonych; tekst rozmazany w 924 z 986 klatek. |
| 81. | Cenzura dźwięku na żywo | **OK** — ton 1 kHz w miejscach danych osobowych, zmieniona wysokość głosu; obraz i dźwięk tej samej długości u widza. Synchronizacja „na oko i ucho” — ręcznie. |
| 82. | Opóźnienie potoku | **OK** — zwykle 0,5–0,6 s (od odebrania klatki do oddania koderowi), chwilowo do 2,7 s; w tym 0,4 s nowego zapasu na rozmycie wstecz. |
| 83. | Drugi strumień naraz | **OK** — „Strumień na żywo już trwa. Zatrzymaj go, zanim uruchomisz następny.” |
| 84. | Usunięcie trwającego strumienia | **OK** — „Ten strumień jeszcze trwa. Najpierw go zatrzymaj.” |
| 85. | Obca publikacja na serwer | **OK** — próba nadawania bez hasła odrzucona (401 Unauthorized). |
| 86. | Zatrzymanie | **OK** — 2 s od sygnału do końca; wpis ZAKOŃCZONY z `zatrzymano`, wynik MP4 zapisany, zaszyfrowany i odtwarzalny (34 s, 986 klatek); po zatrzymaniu serwera adres niedostępny. |
| 87. | Utrata źródła w trakcie | **OK** — po wyłączeniu kamery strumień sam kończy się w 2 s, wpis ma `zrodlo_przerwane`, to, co nadano (56 s), jest zapisane. |
| 88. | Sprzątanie po strumieniu | **OK** — `tymczasowe/` puste, brak procesów MediaMTX/brokera. Przyciski i wskaźniki w zakładce „Na żywo” — DO RĘCZNEGO SPRAWDZENIA. |

### J. Dostępność (WCAG) i klawiatura

| Nr | Funkcjonalność | Uwagi |
|----|----------------|-------|
| 89–95. | Klawiatura, skróty, F1, czytnik ekranu, kontrast, skalowanie | DO RĘCZNEGO SPRAWDZENIA. Testy automatyczne `test_dostepnosc.py` i `test_gui.py` przechodzą. |
| 96. | Brak migotania pikselizacji | Na przejrzanych klatkach nie ma zamazywania całego kadru; ocena płynności — ręcznie. |

### K. Wydajność

| Nr | Funkcjonalność | Uwagi |
|----|----------------|-------|
| 97. | Czas przetwarzania (wszystkie opcje, z wczytaniem modeli) | **OK** — po poprawkach: 1080p H.265 41 s → 34 s; 4K H.264 39 s → 30 s; 4K H.265 71 s → 60 s; 4K → 720p: 26 s (było 21 s, patrz błąd 3); tylko Głos: 13 s. Szybciej niż czas rzeczywisty. |
| 98. | Użycie karty graficznej | **OK** — NVENC, DirectML (twarze, OCR), Whisper przez Vulkan. CUDA nieużywana (brak `cublas64_12.dll`). |
| 99. | Praca bez GPU / na innej karcie | NIE TESTOWANO. |
| 100. | Film bliski 30 min | NIE TESTOWANO (brak takiego filmu z treścią). |
| 101. | Stabilność | **OK** — ponad 25 przebiegów plików i 5 strumieni bez błędów, wycieków plików i osieroconych procesów. |
