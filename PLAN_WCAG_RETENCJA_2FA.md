# Plan implementacji: obsługa bez myszki (WCAG 2.1), retencja, limit 30 min, 2FA

Stan na 2026-12-05, gałąź `upgrade`. Plan jest oparty na przeglądzie obecnego kodu (szczegóły architektury: `STAN_PROJEKTU.md`).

## 0. Podsumowanie i kolejność

| # | Zadanie | Co już jest | Ile pracy | Zależności |
|---|---|---|---|---|
| A | Limit 30 min | **ZROBIONE 2026-12-05** (A.3 pkt 1, 2, 4, 5; pkt 3 pominięty; testy w `testy/test_limit_i_retencja.py`) | — | — |
| B | Retencja (usuwanie z archiwum) | **ZROBIONE 2026-12-05** (luki 1–3 + sprzątanie MP3 dodanego po retencji; testy automatyczne; scenariusz ręczny B.3 do wykonania) | — | — |
| C | Wspólne podstawy klawiatury (WCAG) | **ZROBIONE 2026-12-05** (`gui/dostepnosc.py`, Ctrl+cyfra, F1, ramka fokusu, odtwarzacz z klawiatury i głośnością) | — | — |
| D | 2FA (prawdziwe logowanie) | **ZROBIONE 2026-12-05** (D.2–D.6 wg wartości domyślnych F3–F8; bez auto-wylogowania i DPAPI; testy w `testy/test_logowanie.py`; test ręczny z telefonem do wykonania) | — | — |
| E | WCAG zakładka po zakładce + testy | **ZROBIONE 2026-12-05** (E + E.1, testy w `testy/test_dostepnosc.py`; test ręczny E.2 z NVDA i E.3 do zrobienia) | — | — |

Proponowana kolejność: **A → B → C → D → E**. A i B są krótkie i domykają wymagania, które praktycznie już są. C przed D, żeby nowe okna 2FA od razu powstały według wspólnych reguł.

---

## A. Maksymalna długość wgrywanego filmu: 30 minut

### A.1 Co jest dziś
- `dane/magazyn.py`: `MAKS_DLUGOSC_SEKUNDY = 1800`; `sprawdz_film()` odrzuca dłuższy film komunikatem „Film jest dłuższy niż 30 minut.”, **zanim** cokolwiek zostanie zaszyfrowane do magazynu.
- Testy: `testy/test_magazyn.py` (1800,5 s → błąd), `testy/test_gui.py` (komunikat w GUI).

### A.2 Luki
1. Długość jest brana z **metadanych kontenera** (`format.duration`, a gdy ich brak — ze ścieżki wideo). Plik z błędnymi albo spreparowanymi metadanymi może podać 10 min, a mieć 2 h. Potok i tak przetworzy wszystko, co zdekoduje.
2. `format.duration` to długość **najdłuższej ścieżki**. Film z 25 min obrazu i 35 min dźwięku zostanie odrzucony, choć obraz mieści się w limicie (rzadkie, ale możliwe).
3. Użytkownik dowiaduje się o limicie dopiero po wybraniu pliku (WCAG 3.3.2: instrukcje przed wprowadzeniem danych).
4. Limit jest zdefiniowany tylko w `magazyn.py`. Inne miejsca (GUI, potok) nie mają do niego dostępu.

### A.3 Zmiany
1. Przenieść stałą do `kontrakty.py` (`MAKS_DLUGOSC_FILMU_S = 30 * 60`); `magazyn.py` ją importuje.
2. **Twardy limit w potoku**: w `uruchom.przetworz_film()` dla źródła plikowego zawsze przekazywać producentowi `--dlugosc min(dlugosc, 1800)`. Producent już obsługuje `-t` w nadajniku. Dziś `--dlugosc` idzie tylko przy osobnym MP3, więc trzeba to rozszerzyć na każdy plik. Nawet spreparowany plik nie da wyniku dłuższego niż 30 min.
3. Opcjonalnie (do decyzji): przy rozbieżności sprawdzać długość ścieżki **wideo** (`stream.duration`), a nie kontenera.
4. GUI: w zakładce „Zadania” obok przycisku „Wgraj film” stały tekst „MP4 lub MOV, H.264/H.265, maks. 30 minut”, także w filtrze/tytule okna wyboru pliku.
5. Granica: 1800,0 s jest dozwolone, każde przekroczenie (także 1800,4 s) jest odrzucane. Trzeba to potwierdzić z zespołem: kontenery często zaokrąglają, więc film nagrany „na równe 30:00” może mieć 1800,03 s. Propozycja: tolerancja 0,5 s.
6. Strumienie na żywo **nie mają limitu długości** (to nie jest „wgrywany film”). Do potwierdzenia: czy wymaganie ich dotyczy.

### A.4 Testy
- Test granicy (1800,0 ok; 1800,6 błąd; z tolerancją 1800,4 ok).
- Test potoku na atrapach: plik z `dlugosc > 1800` przekazany z pominięciem walidacji daje wynik przycięty do 1800 s (sprawdzić argument `--dlugosc` producenta).
- Test GUI: tekst z limitem jest widoczny i ma nazwę dostępną.

---

## B. Retencja: czy usuwanie z archiwum działa

### B.1 Jak działa dziś
- Ustawienie od 5 s do 7 dni (`zakladka_ustawienia.py`, `magazyn.zapisz_retencje`).
- `OknoGlowne` co **5 s** wywołuje `magazyn.usun_stare()`, a przy starcie programu robi to `app.py`.
- `usun_stare()` (pod `magazyn.blokada`): dla filmów starszych niż retencja (`dodano_czas`) usuwa zaszyfrowany oryginał i osobne MP3, ustawia `oryginal_usuniety = True` i `dzwiek = ""`. **Wynik zostaje.** Filmy w stanie `PRZETWARZANIE` są pomijane i zostaną usunięte przy następnym sprawdzeniu.
- Archiwum pokazuje „usunięty (retencja)”, a przy próbie odtworzenia wyświetla komunikat. Po usunięciu odświeżana jest bieżąca zakładka, jeśli to Archiwum, Zadania lub Nowe zadanie; odtwarzacz zatrzymuje się i kasuje jawną kopię.
- Test: `test_szyfrowanie.py::test_retencja_usuwa_oryginaly` (usuwa oryginał, zostawia wynik, pomija przetwarzany film).

**Wniosek:** podstawowa ścieżka działa i ma test. Przegląd kodu wskazał jednak trzy przypadki brzegowe do naprawy i przetestowania.

### B.2 Luki znalezione w kodzie
1. **Wyścig retencja ↔ start zadania.** „Nowe zadanie” trzyma w pamięci słownik filmu. Jeśli retencja usunie oryginał między wyborem filmu a ustawieniem `PRZETWARZANIE` (łatwe przy retencji 5 s), `ustaw_zadanie()` sprawdza nieaktualny słownik, a `przetworz_zadanie()` kończy się mało czytelnym błędem odszyfrowania. Film wraca do `OCZEKUJE` z technicznym opisem błędu.
   → W `przetworz_zadanie()` w jednej sekcji pod `magazyn.blokada`: ponownie wczytać wpis, sprawdzić `oryginal_usuniety` (jeśli tak, czytelny `BladMagazynu`) i dopiero wtedy ustawić `PRZETWARZANIE`.
2. **Strumień na żywo z filmu z magazynu nie chroni oryginału.** Strumień celowo nie zmienia statusu filmu, więc retencja może usunąć oryginał w trakcie nadawania. Póki trwa odszyfrowywanie, Windows nie pozwoli usunąć pliku (patrz pkt 3), ale zaraz potem już tak.
   → Prowadzić w `magazyn` zbiór plików „w użyciu” (dodawany w `uslugi/zadania._nadawaj`, zdejmowany w `finally`). `usun_stare()` pomija pliki z tego zbioru tak samo jak `PRZETWARZANIE`.
3. **Plik otwarty w innym wątku** (odszyfrowywanie do odtwarzacza lub zadania): na Windows `unlink` rzuca `PermissionError`. Kod to łapie i ponawia za 5 s (dobrze), ale robi `log.exception` **co 5 s** z pełnym tracebackiem, co zaśmieca log.
   → Logować `warning` bez tracebacku, najwyżej raz na film.

Do sprawdzenia przy okazji (bez znanego błędu):
- `zaszyfruj_stare_pliki()` przy starcie nie zmienia `dodano_czas`, więc retencja liczy się od wgrania, nie od zaszyfrowania. OK.
- Zmiana retencji na krótszą działa od następnego cyklu (≤ 5 s). OK, opisać w GUI.
- Rzeczywisty czas usunięcia to retencja + do 5 s (cykl timera). Opisać w GUI („w ciągu kilku sekund po upływie czasu”).

### B.3 Plan testów
Automatyczne (nowe):
- `usun_stare()` pomija plik z listy „w użyciu”, a po jego zwolnieniu usuwa.
- `przetworz_zadanie()` na filmie usuniętym w międzyczasie zwraca czytelny błąd i nie zmienia statusu na `PRZETWARZANIE`.
- Plik otwarty do odczytu (symulacja odszyfrowywania) nie zostaje usunięty, a po zamknięciu jest usuwany w kolejnym wywołaniu; log jest jeden.
- GUI: `OknoGlowne.sprawdz_retencje()` z prawdziwym `usun_stare()` na folderze tymczasowym (dziś w testach GUI jest atrapa `lambda: 0`) → Archiwum pokazuje „usunięty (retencja)”, a odtwarzacz w Archiwum zostaje zatrzymany i jego jawna kopia usunięta.
- Po usunięciu: brak plików oryginału i MP3 na dysku, wynik i jego odtworzenie w „Zaakceptowane” działają.

Ręczne (scenariusz, ok. 10 min):
1. Retencja 1 min. Wgrać film, przetworzyć, nie akceptować.
2. Zalogować się jako `archiwum` i odtwarzać oryginał w chwili upływu retencji: odtwarzacz zatrzymuje się, wpis „usunięty (retencja)”.
3. Jako `admin`: „Do akceptacji” nadal odtwarza wynik; „Nowe zadanie” nie pozwala wybrać filmu.
4. Zamknąć program przed upływem retencji i uruchomić po nim: oryginał usunięty przy starcie.
5. W `magazyn/` i `magazyn/tymczasowe/` nie zostały żadne pliki tego oryginału.

---

## C. Wspólne podstawy obsługi klawiaturą (WCAG 2.1)

Cel: **każdą funkcję da się wykonać samą klawiaturą** (2.1.1), fokus nigdzie nie utyka (2.1.2), kolejność fokusu jest logiczna (2.4.3), fokus jest zawsze widoczny (2.4.7), skróty nie kolidują (2.1.4), pola mają etykiety i instrukcje (3.3.2), a stan i błędy są ogłaszane czytnikom ekranu (4.1.2/4.1.3).

### C.1 Znalezione problemy (z przeglądu kodu)
| Problem | Gdzie | Kryterium |
|---|---|---|
| **Suwak odtwarzacza nie przewija z klawiatury**: podpięty jest tylko `sliderMoved` (sygnał wyłącznie od myszy). Strzałki zmieniają wartość suwaka, ale nie pozycję filmu, a potem `positionChanged` ją nadpisuje | `odtwarzacz.py` | 2.1.1 |
| **Tab w tabelach chodzi po komórkach** (`QTableWidget` domyślnie ma `tabKeyNavigation = True`), więc z tabeli wychodzi się tylko przez Ctrl+Tab | Zadania, Archiwum, Statystyki, Na żywo | 2.1.2, 2.4.3 |
| Przyciski bez skrótu Alt: „Wgraj film”, „Usuń zaznaczony”, „Zapisz wynik…” (Zadania); „Wybierz MP3…”, „Bez MP3”, „Anuluj”, „Start”, etykieta „Przesunięcie głosu” (Nowe zadanie); „Usuń zaznaczonego”, „Wybierz…”, „Dodaj reportera” (Reporterzy); „Odtwórz” | kilka zakładek | 2.1.1 (wygoda), 2.4.6 |
| Nie ma skrótu do konkretnej zakładki (jest tylko Ctrl+Tab po kolei, a admin ma 9 zakładek) | `okno_glowne.py` | 2.4.1/2.1.1 |
| Po przejściu na zakładkę fokus zostaje na pasku zakładek, a nie na pierwszym polu | wszystkie | 2.4.3 |
| Widoczność fokusu zależy od stylu systemu (w niektórych motywach ramka fokusu jest ledwo widoczna) | globalnie | 2.4.7 |
| Ogłoszenia dla czytnika ekranu są tylko w „Na żywo” (`ogłoś`). Postęp przetwarzania, koniec zadania, błędy wgrywania i usunięcie przez retencję nie są ogłaszane | Zadania, Nowe zadanie, Do akceptacji | 4.1.3 |
| Błąd logowania nie jest ogłaszany, a fokus nie wraca do pola | `okno_logowania.py` | 3.3.1 |
| `QMessageBox.question` przy usuwaniu: trzeba sprawdzić domyślny przycisk (Enter nie może od razu usuwać) | Zadania, Reporterzy, Do akceptacji, Ustawienia, Na żywo | 3.3.4 (dobra praktyka) |
| Brak regulacji głośności (tylko systemowa) | odtwarzacz | 2.1.1 (funkcja niedostępna w ogóle) |

### C.2 Wspólny moduł `chillicenzo/gui/dostepnosc.py`
- `oglos(widget, tekst, pilne=False)`: przeniesione z `zakladka_na_zywo.py` (`QAccessibleAnnouncementEvent`).
- `ustaw_tabele(tabela)`: `setTabKeyNavigation(False)`, zaznaczanie całych wierszy, `NoEditTriggers`, nazwa dostępna; Enter wywołuje akcję główną, Delete akcję usuwania (jeśli jest).
- `potwierdz_usuniecie(rodzic, tytul, tekst)`: `QMessageBox` z domyślnym przyciskiem **„Nie”** i Esc = Nie.
- `pierwszy_fokus(zakladka)`: każda zakładka ma metodę/atrybut `pierwsze_pole`, ustawiane przy wejściu.
- Globalny styl fokusu w `app.py`: `*:focus { outline: 2px solid <kolor>; }` oraz odpowiedniki dla `QTableView::item:focus`, `QPushButton:focus`, `QCheckBox:focus`. Kontrast ramki ≥ 3:1 w jasnym i ciemnym motywie Windows. Uwaga: arkusz stylu w Qt potrafi wyłączyć natywne rysowanie widżetu, więc sprawdzić wygląd w obu motywach.

### C.3 Okno główne
- Skróty **Ctrl+1 … Ctrl+9** do zakładek w kolejności z `ZAKLADKI_DLA_ROLI`, z opisem w nazwie dostępnej paska zakładek. Ctrl+Tab i Ctrl+Shift+Tab zostają.
- Po zmianie zakładki fokus na `pierwsze_pole` (tylko gdy zmiana nastąpiła z klawiatury lub skrótu; przy kliknięciu nie przeskakiwać).
- **F1**: okno „Skróty klawiszowe” z listą skrótów bieżącej zakładki (generowaną z mnemoników, więc lista się nie rozjedzie).
- Zasada unikalności: w obrębie jednej zakładki (razem z odtwarzaczem) każda litera Alt najwyżej raz; Alt+litera nie może się pokrywać z literą skrótu zakładki (zakładki dostają Ctrl+cyfra, więc konfliktu nie ma).

---

## D. Logowanie z 2FA (TOTP)

### D.1 Stan dziś
- `app.py` używa `AtrapaUwierzytelniania`: konta `admin`/`archiwum`, **dowolne hasło**, kod 2FA zawsze `000000`.
- Okno logowania już ma pola login, hasło i kod (6 cyfr) oraz komunikaty błędów. Interfejs `kontrakty.Uwierzytelnianie.zaloguj(login, haslo, kod_2fa)` jest gotowy, więc wystarczy podmienić **jedną linijkę** w `app.py`.
- Komentarz w `okno_logowania.py` mówi o „prawdziwym [module] od Kacpra”. Przed startem warto ustalić, czy ta część nie jest już robiona.

### D.2 Założenia (do potwierdzenia, ale można zacząć od nich)
- Standard **TOTP (RFC 6238)**: 6 cyfr, krok 30 s, HMAC-SHA1. Działa z Google Authenticator, Microsoft Authenticator, Aegis, 1Password itd.
- Implementacja TOTP **własna, ok. 30 linii** (`hmac` + `hashlib` + `struct` ze standardowej biblioteki), sprawdzona wektorami testowymi z RFC 6238. Alternatywa to `pyotp` (MIT), ale nie jest konieczna.
- Hasła: `hashlib.scrypt` (standardowa biblioteka; np. n=2^15, r=8, p=1, sól 16 B), porównania przez `hmac.compare_digest`.
- QR kod do sparowania: paczka `qrcode` (czysty Python, BSD). **Zawsze obok QR sekret tekstowy** w polu tylko do odczytu, z przyciskiem „Kopiuj” (osoba niewidoma lub bez aparatu wpisze sekret ręcznie; WCAG 1.1.1).
- Dane kont: `magazyn/uzytkownicy.json`, **zaszyfrowane** jak inne listy (`szyfrowanie.zapisz_json`); sekrety TOTP i skróty haseł są więc dodatkowo w pliku zaszyfrowanym kluczem magazynu.

### D.3 Model danych (`chillicenzo/dane/uzytkownicy.py`)
```
{
  "id", "login", "rola" (ADMIN | ARCHIWUM),
  "haslo": {"sol", "skrot", "parametry"},
  "totp_sekret" (base32) | null,       # null = 2FA jeszcze nie skonfigurowane
  "totp_ostatni_krok": int,            # ochrona przed ponownym użyciem tego samego kodu
  "kody_zapasowe": [skróty scrypt],    # 10 jednorazowych kodów
  "nieudane_proby": int, "zablokowane_do": czas,
  "wymaga_zmiany_hasla": bool, "aktywne": bool, "utworzono", "ostatnie_logowanie"
}
```

### D.4 Klasa `Uwierzytelnianie` (`chillicenzo/uslugi/logowanie.py`)
`zaloguj(login, haslo, kod)`:
1. Jeden wspólny komunikat dla złego loginu, hasła i kodu: „Nieprawidłowy login, hasło lub kod.” (nie zdradzamy, które konto istnieje). Dla nieistniejącego loginu i tak liczymy scrypt, żeby czas odpowiedzi był podobny.
2. Konto zablokowane → „Konto jest czasowo zablokowane, spróbuj za N min.”
3. Kod TOTP akceptowany w oknie **±1 krok** (±30 s, tolerancja zegara), tylko jeśli krok > `totp_ostatni_krok` (kod nie może być użyty drugi raz).
4. Zamiast kodu można podać **kod zapasowy** (format `XXXX-XXXX`), który po użyciu jest usuwany. Walidator pola trzeba zmienić z `[0-9]{0,6}` na „6 cyfr albo kod zapasowy”.
5. **5 nieudanych prób → blokada na 15 min** (licznik zapisywany na dysku, więc nie zeruje się po restarcie programu). Udane logowanie zeruje licznik.
6. Log: sukces, porażka, blokada (login, czas). **Nigdy** hasło ani kod.

### D.5 Przepływy w GUI
1. **Pierwsze uruchomienie** (brak `uzytkownicy.json`): kreator „Utwórz konto administratora”:
   login → hasło ×2 (min. 12 znaków) → ekran 2FA (QR + sekret tekstowy + „Kopiuj”) → wpisanie kodu z aplikacji na potwierdzenie → wyświetlenie 10 kodów zapasowych z przyciskiem „Zapisz do pliku…” i polem wyboru „Zapisałem kody” (bez niego nie da się przejść dalej).
2. **Logowanie**: jak dziś (jedno okno). Po błędzie fokus wraca do pola hasła lub kodu, a błąd jest ogłaszany.
3. **Pierwsze logowanie konta utworzonego przez admina** (`totp_sekret = null`, `wymaga_zmiany_hasla`): po haśle (bez kodu) od razu zmiana hasła i konfiguracja 2FA, dopiero potem okno główne. Pole kodu jest wtedy opcjonalne; trzeba to jasno opisać w oknie.
4. **Nowa zakładka „Użytkownicy”** (tylko ADMIN): lista kont (login, rola, 2FA skonfigurowane tak/nie, zablokowane, ostatnie logowanie) i przyciski: Dodaj (login, rola, hasło tymczasowe), Resetuj 2FA, Resetuj hasło, Odblokuj, Wyłącz/Włącz, Usuń. Nie da się usunąć ani wyłączyć siebie ani **ostatniego aktywnego admina**. Każda akcja jest logowana.
5. **Moje konto** (każda rola, np. w menu pod Ctrl+Shift+K albo w zakładce): zmiana hasła, wygenerowanie nowych kodów zapasowych, ponowne sparowanie 2FA (wymaga aktualnego kodu).
6. Opcjonalnie (do decyzji): automatyczne wylogowanie po N min bezczynności.

### D.6 Migracja i atrapa
- `app.py`: `uwierzytelnianie = Uwierzytelnianie()` zamiast atrapy.
- `AtrapaUwierzytelniania` zostaje **tylko dla testów**. Bez przełącznika zmienną środowiskową w aplikacji (furtka „wyłącz 2FA” to ryzyko).
- Istniejące konta `admin`/`archiwum` z atrapy nie mają haseł, więc nic nie migrujemy: przy pierwszym starcie uruchamia się kreator.
- Uwaga z przeglądu bezpieczeństwa: klucz magazynu leży w `%APPDATA%` bez dodatkowej ochrony, więc kto ma dostęp do profilu Windows, odszyfruje listę kont (w tym sekrety TOTP). Poprawka na później: owinąć klucz przez **DPAPI** (`CryptProtectData`, ctypes, bez nowych paczek).

### D.7 Testy
- TOTP: wektory testowe RFC 6238 (SHA1, czasy 59, 1111111109, …), okno ±1, odrzucenie kodu użytego drugi raz.
- Hasła: poprawne i błędne, losowa sól (dwa konta z tym samym hasłem mają różne skróty).
- Blokada: 5 błędów → blokada, po upływie czasu odblokowanie, licznik przeżywa ponowne wczytanie pliku.
- Kody zapasowe: działają raz.
- Plik `uzytkownicy.json` jest zaszyfrowany (zaczyna się od `CCZ1`) i nie zawiera haseł jawnym tekstem.
- Nie da się usunąć ostatniego admina.
- GUI: kreator i logowanie przechodzone **samą klawiaturą** (QTest), błędy ogłaszane i fokus we właściwym polu.

---

## E. WCAG zakładka po zakładce

Dla każdej zakładki: kolejność Tab, Alt+litera na każdym przycisku i polu, Enter/Delete w listach, `pierwsze_pole`, ogłoszenia.

| Zakładka / element | Do zrobienia |
|---|---|
| **Logowanie** | Ogłaszanie błędu, fokus do pola po błędzie; Esc = zamknij; obsługa kodu zapasowego (D) |
| **Zadania** | `&Wgraj film`, `&Usuń zaznaczony`, `&Zapisz wynik…`; tabela przez `ustaw_tabele` (Delete = usuń, Enter = zapisz wynik); ogłaszanie postępu wgrywania co 25% i końca; informacja o limicie 30 min (A) |
| **Nowe zadanie** | Skróty dla „Wybierz MP3”, „Bez MP3”, „Anuluj”, „&Start”, etykiety półtonów (buddy); po Start fokus na „Anuluj”; ogłaszanie postępu co 10% i końca/błędu; przy błędzie walidacji fokus na pierwszym błędnym polu |
| **Na żywo** | Już najlepsza; dodać `ustaw_tabele` dla historii, wspólne `oglos`, sprawdzić kolizje skrótów z odtwarzaczem (brak odtwarzacza tu, OK) |
| **Do akceptacji / Zaakceptowane** | Lista → odtwarzacz → Akceptuj/Odrzuć; Enter na liście = odtwórz; potwierdzenie odrzucenia z domyślnym „Nie” |
| **Archiwum** | `ustaw_tabele`; Enter = odtwórz; po usunięciu przez retencję ogłoszenie „Oryginał X usunięty po czasie przechowywania” |
| **Reporterzy** | `&Usuń zaznaczonego` (Delete na liście), `Wy&bierz zdjęcia…`, `&Dodaj reportera`; lista wybranych zdjęć jako lista z nazwą dostępną (nie sam tekst) |
| **Statystyki** | `ustaw_tabele` (strzałki po komórkach, Tab wychodzi z tabeli) |
| **Ustawienia i retencja** | OK; dodać opis „usunięcie nastąpi w ciągu kilku sekund po upływie czasu” (B) |
| **Użytkownicy** (nowa, D) | Projektowana od razu według reguł z C |
| **Odtwarzacz** | Suwak: obsługa `actionTriggered`/`valueChanged` (z flagą, żeby nie zapętlić aktualizacji), krok 5 s, PageUp/PageDown 30 s, Home/End; **Spacja/K** = odtwórz/pauza, gdy fokus jest w odtwarzaczu; regulacja głośności (`QSlider` + `&Wycisz`, M); `QVideoWidget` bez fokusu; opis dostępny suwaka z czasem „1:05 z 4:30” |

### E.1 Testy automatyczne (do `testy/test_gui.py` / nowy `testy/test_dostepnosc.py`)
1. **Brak pułapek i pełne pokrycie**: dla każdej roli i zakładki naciskamy Tab N razy (`QTest.keyClick`) i zbieramy `focusWidget()`. Każdy włączony, widoczny element interaktywny (przycisk, pole, lista, tabela, suwak, combo, checkbox) musi się pojawić, a sekwencja musi wrócić do początku (cykl).
2. **Unikalność skrótów Alt** w obrębie zakładki (parsowanie `&` z tekstów przycisków i etykiet z buddy).
3. **Każdy przycisk ma skrót Alt albo jest na liście wyjątków** (np. przycisk „Kopiuj” w okienku).
4. Wszystkie `QTableWidget` mają `tabKeyNavigation == False`.
5. Każdy element interaktywny ma niepustą nazwę dostępną (tekst albo `accessibleName`).
6. Odtwarzacz: strzałka w prawo na suwaku wywołuje `setPosition` (atrapa playera), Spacja przełącza odtwarzanie.
7. Okna potwierdzeń: domyślny przycisk to „Nie”.

### E.2 Test ręczny (przed oddaniem)
Scenariusze **bez dotykania myszy**, z włączonym NVDA (darmowy) i bez niego:
1. Pierwsze uruchomienie: utworzenie admina z 2FA → wylogowanie → logowanie z kodem → logowanie kodem zapasowym.
2. Admin: dodanie użytkownika `archiwum` → wgranie filmu → nowe zadanie z reporterem i MP3 → akceptacja → zapis wyniku na dysk.
3. Archiwum: odtworzenie oryginału, przewijanie strzałkami, pauza Spacją, głośność.
4. Na żywo: uruchomienie i zatrzymanie strumienia, skopiowanie adresu.
5. Zmiana retencji i obserwacja usunięcia (B.3).
Przy każdym kroku zapisać: czy fokus był widoczny, czy NVDA przeczytał nazwę i stan, czy coś wymagało myszy.

### E.3 Poza samą klawiaturą (żeby całe GUI spełniało AA, jak zakłada `PLAN_RTSP_NA_ZYWO.md`)
Nie jest to ten etap, ale warto zaplanować: kontrast tekstu ≥ 4,5:1 i elementów ≥ 3:1 w obu motywach (1.4.3, 1.4.11), skalowanie tekstu do 200% bez ucinania (1.4.4; test przez `QT_SCALE_FACTOR=2`), informacja nie tylko kolorem (1.4.1, w „Na żywo” już tak jest).

---

## F. Decyzje do potwierdzenia przez zespół
Do czasu decyzji obowiązują wartości domyślne z tego planu.

| # | Pytanie | Propozycja |
|---|---|---|
| F1 | Tolerancja na granicy 30 min | 0,5 s |
| F2 | Czy limit 30 min dotyczy też strumieni na żywo | Nie |
| F3 | Blokada po nieudanych logowaniach | 5 prób / 15 min |
| F4 | Kody zapasowe 2FA | Tak, 10 sztuk |
| F5 | Automatyczne wylogowanie po bezczynności | Na razie nie |
| F6 | Czy ktoś inny robi już prawdziwe logowanie (wzmianka w `okno_logowania.py`) | Sprawdzić przed startem D |
| F7 | Ochrona klucza magazynu przez DPAPI | Osobne zadanie po 2FA |
| F8 | Nowe zależności: `qrcode` (QR do 2FA) | Tak; reszta ze standardowej biblioteki |
