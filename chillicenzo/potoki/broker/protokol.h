// wspolne rzeczy dla brokera i wszystkich procesow (C i Python, patrz wspolne.py - liczby musza sie zgadzac)
//
// klatki leza w pamieci wspolnej (CreateFileMapping), a procesy wysylaja sobie tylko krotkie
// wiadomosci przez named pipe brokera, np. "klatka 17 jest w miejscu 5"
// (kopiowanie klatki 4K, 12 MB, miedzy procesami przy kazdym etapie byloby wolniejsze niz sama cenzura)
// nazwy pamieci i rury maja na koncu id zadania, zeby dwa zadania naraz sobie nie przeszkadzaly

#ifndef PROTOKOL_H
#define PROTOKOL_H

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

// "Local\chillicenzo_pamiec_<id>" i "\\.\pipe\chillicenzo_<id>"
#define PRZEDROSTEK_PAMIECI "Local\\chillicenzo_pamiec_"
#define PRZEDROSTEK_RURY "\\\\.\\pipe\\chillicenzo_"

// miejsca na klatki: tyle klatek moze byc naraz w przetwarzaniu (ok. 1 s filmu przy 30 kl/s)
#define LICZBA_MIEJSC 32
// klatka 4K w yuv420p (3840 x 2160 x 1,5) zaokraglona w gore do 64 bajtow
#define ROZMIAR_OBRAZU 12441600
// dzwiek: 1 s mono 16 kHz s16 (2 bajty na probke)
#define ROZMIAR_DZWIEKU 32000
// naglowek miejsca i calej pamieci (64 bajty, zeby dane zaczynaly sie rowno)
#define NAGLOWEK 64
#define ROZMIAR_MIEJSCA (NAGLOWEK + ROZMIAR_OBRAZU + ROZMIAR_DZWIEKU)
#define ROZMIAR_PAMIECI ((size_t)NAGLOWEK + (size_t)LICZBA_MIEJSC * ROZMIAR_MIEJSCA)

// ile ramek do zamazania miesci jedna wiadomosc (wiadomosc ma staly rozmiar, wiec lista ma limit)
#define MAKS_RAMEK 64

// stan miejsca (pierwsze 4 bajty naglowka miejsca), zmieniany operacjami atomowymi (Interlocked...),
// bo producent zajmuje miejsca, a broker zwalnia je w innym procesie
#define MIEJSCE_WOLNE 0   // mozna tu wpisac nowa klatke
#define MIEJSCE_ZAPIS 1   // producent wlasnie wpisuje klatke
#define MIEJSCE_GOTOWE 2  // klatka jest w srodku i idzie przez potok

// role procesow
#define ROLA_PRODUCENT 1  // RTSP -> klatki i dzwiek w pamieci
#define ROLA_AUDIO 2      // rozpoznawanie mowy i danych osobowych (Python)
#define ROLA_TWARZE 3     // wykrywanie i sledzenie twarzy (Python)
#define ROLA_TEKST 4      // wykrywanie tekstu i tablic (Python)
#define ROLA_CENZOR 5     // pikselizacja ramek w klatce (C)
#define ROLA_WYJSCIE 6    // klatki po kolei do kodera ffmpeg (C)

// rodzaje wiadomosci
#define WIAD_REJESTRACJA 1     // proces -> broker: jestem gotowy (pole rola)
#define WIAD_KLATKA 2          // producent -> broker: klatka (albo kawalek dzwieku) w miejscu
#define WIAD_PRZETWORZ 3       // broker -> twarze / tekst / audio: przetworz miejsce
#define WIAD_WYNIK 4           // twarze / tekst -> broker: ramki dla klatki
#define WIAD_CENZURUJ 5        // broker -> cenzor: zamaz ramki
#define WIAD_ZROBIONE 6        // cenzor / audio / wyjscie -> broker: skonczylem z miejscem
#define WIAD_KONIEC_ZRODLA 7   // producent -> broker: nie bedzie wiecej klatek (dodatkowe1 = klatki, dodatkowe2 = dzwiek)
#define WIAD_ZAMKNIJ 8         // broker -> wszyscy: koniec pracy
#define WIAD_START 9           // broker -> producent: wszyscy gotowi, mozna puszczac strumien
#define WIAD_DOKONCZ 10        // broker -> proces: oddaj wszystko, co jeszcze czeka
#define WIAD_DOKONCZONE 11     // proces -> broker: wszystko oddane (dodatkowe1 = statystyka procesu)
#define WIAD_ZAPISZ 12         // broker -> wyjscie: dopisz klatke z miejsca do wyniku
#define WIAD_BLAD 13           // proces -> broker: blad, przerywamy (opis jest w logu procesu)
#define WIAD_OBRAZ 14          // broker -> audio: ile klatek poszlo juz do kodera (pole nr)

// flagi wiadomosci
#define FLAGA_DZWIEK 1         // w miejscu jest tylko kawalek dzwieku (nie klatka)
#define FLAGA_CALA_KLATKA 2    // za duzo ramek: zamazujemy cala klatke (lepiej za duzo niz za malo)
// flagi WIAD_KONIEC_ZRODLA
#define FLAGA_ZRODLO_PRZERWANE 4  // strumien RTSP przestal nadawac (po co najmniej jednej klatce)
#define FLAGA_ZATRZYMANO 8        // uzytkownik zatrzymal strumien (zdarzenie --stop)

// prostokat do zamazania i wielkosc kratki pikselizacji (w pikselach)
typedef struct {
    uint16_t x;
    uint16_t y;
    uint16_t szer;
    uint16_t wys;
    uint16_t kratka;
    uint16_t zapas;
} Ramka;

// jedna wiadomosc (zawsze ten sam rozmiar, w Pythonie ten sam uklad w wspolne.py)
typedef struct {
    uint32_t rodzaj;
    uint32_t rola;
    uint32_t miejsce;
    uint32_t flagi;
    uint64_t nr;            // nr klatki (albo kawalka dzwieku)
    uint32_t ile_ramek;
    uint32_t czas_us;       // ile trwala praca (do statystyk)
    uint32_t dodatkowe1;
    uint32_t dodatkowe2;
    Ramka ramki[MAKS_RAMEK];
} Wiadomosc;

// naglowek miejsca w pamieci (miesci sie w NAGLOWEK bajtach)
typedef struct {
    volatile LONG stan;
    uint32_t flagi;
    uint64_t nr;
    uint32_t szerokosc;
    uint32_t wysokosc;
    uint32_t dlugosc_obrazu;
    uint32_t dlugosc_dzwieku;
    uint64_t czas_wejscia_us;  // kiedy producent odebral klatke (teraz_us), do pomiaru opoznienia
} NaglowekMiejsca;

// zegar wspolny dla wszystkich procesow (QueryPerformanceCounter jest jeden na caly system), w mikrosekundach
static inline uint64_t teraz_us(void) {
    static LARGE_INTEGER czestotliwosc;
    if (czestotliwosc.QuadPart == 0) QueryPerformanceFrequency(&czestotliwosc);
    LARGE_INTEGER t;
    QueryPerformanceCounter(&t);
    return (uint64_t)(t.QuadPart / czestotliwosc.QuadPart) * 1000000ull +
           (uint64_t)(t.QuadPart % czestotliwosc.QuadPart) * 1000000ull / (uint64_t)czestotliwosc.QuadPart;
}

// poczatek miejsca nr i w pamieci
static inline uint8_t *miejsce(uint8_t *pamiec, uint32_t i) {
    return pamiec + NAGLOWEK + (size_t)i * ROZMIAR_MIEJSCA;
}

// uklad jednego miejsca: [naglowek 64 B][obraz yuv420p][dzwiek]; trzy funkcje nizej daja wskaznik na kazda czesc
static inline NaglowekMiejsca *naglowek(uint8_t *pamiec, uint32_t i) {
    return (NaglowekMiejsca *)miejsce(pamiec, i);
}

static inline uint8_t *obraz(uint8_t *pamiec, uint32_t i) {
    return miejsce(pamiec, i) + NAGLOWEK;
}

static inline uint8_t *dzwiek(uint8_t *pamiec, uint32_t i) {
    return miejsce(pamiec, i) + NAGLOWEK + ROZMIAR_OBRAZU;
}

// ---------- wspolne funkcje procesow (klient rury) ----------

static inline void nazwa_pamieci(char *bufor, size_t rozmiar, const char *id) {
    snprintf(bufor, rozmiar, "%s%s", PRZEDROSTEK_PAMIECI, id);
}

static inline void nazwa_rury(char *bufor, size_t rozmiar, const char *id) {
    snprintf(bufor, rozmiar, "%s%s", PRZEDROSTEK_RURY, id);
}

// polaczenie z rura brokera (broker moze jeszcze startowac, wiec probujemy kilka sekund)
static inline HANDLE polacz_z_brokerem(const char *rura) {
    for (int proba = 0; proba < 200; ++proba) {
        HANDLE h = CreateFileA(rura, GENERIC_READ | GENERIC_WRITE, 0, NULL, OPEN_EXISTING, 0, NULL);
        if (h != INVALID_HANDLE_VALUE) {
            DWORD tryb = PIPE_READMODE_MESSAGE;
            SetNamedPipeHandleState(h, &tryb, NULL, NULL);
            return h;
        }
        if (!WaitNamedPipeA(rura, 100)) Sleep(50);
    }
    return INVALID_HANDLE_VALUE;
}

// otwarcie pamieci wspolnej utworzonej przez brokera
static inline uint8_t *otworz_pamiec(const char *nazwa, HANDLE *uchwyt) {
    *uchwyt = OpenFileMappingA(FILE_MAP_ALL_ACCESS, FALSE, nazwa);
    if (!*uchwyt) return NULL;
    uint8_t *p = (uint8_t *)MapViewOfFile(*uchwyt, FILE_MAP_ALL_ACCESS, 0, 0, ROZMIAR_PAMIECI);
    if (!p) {
        CloseHandle(*uchwyt);
        *uchwyt = NULL;
    }
    return p;
}

// wyslanie i odebranie jednej wiadomosci (1 = udalo sie, 0 = rura zamknieta, czyli druga strona skonczyla)
static inline int wyslij(HANDLE rura, const Wiadomosc *w) {
    DWORD zapisane = 0;
    BOOL ok = WriteFile(rura, w, sizeof(Wiadomosc), &zapisane, NULL);
    return ok && zapisane == sizeof(Wiadomosc);
}

static inline int odbierz(HANDLE rura, Wiadomosc *w) {
    DWORD odczytane = 0;
    BOOL ok = ReadFile(rura, w, sizeof(Wiadomosc), &odczytane, NULL);
    return ok && odczytane == sizeof(Wiadomosc);
}

// wartosc argumentu "--nazwa wartosc" albo domyslna
static inline const char *argument(int argc, char **argv, const char *nazwa, const char *domyslna) {
    for (int i = 1; i + 1 < argc; ++i) {
        if (strcmp(argv[i], nazwa) == 0) return argv[i + 1];
    }
    return domyslna;
}

#endif
