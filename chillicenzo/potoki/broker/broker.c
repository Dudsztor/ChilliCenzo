// broker: rozdziela klatki ze strumienia RTSP miedzy procesy i pilnuje kolejnosci
//
// jedna klatka idzie tak:
//   producent (RTSP) -> pamiec wspolna -> broker wysyla ja NARAZ do procesu twarzy i procesu tekstu
//   -> jak oba oddadza ramki, cenzor (C) pikselizuje je w pamieci -> wyjscie dopisuje klatke do wyniku
// kawalki dzwieku ze strumienia ida w tym samym czasie do procesu mowy
// rozne klatki sa w tym samym czasie w roznych etapach (twarze klatki 10, cenzor 8, wyjscie 7 ...)
//
// zasada: klatka trafia do wyjscia dopiero, jak oba wykrywania ja widzialy i (jesli trzeba) zostala zamazana,
// a do wyjscia ida zawsze po kolei; jak cos sie popsuje, konczymy z bledem zamiast zapisac niezamazana klatke
//
// uruchamianie (robi to aplikacja, patrz uruchom.py):
//   broker.exe --id ID --twarze 1 --tekst 1 --audio 1 --cenzorzy 2 --statystyki plik.json
// na wyjsciu (stdout) co chwile "POSTEP n" (ile klatek zapisano), co sekunde "OPOZNIENIE srednio_ms maks_ms"
// (ile ms klatki byly w potoku przez ostatnia sekunde), na koncu "KONIEC" albo "BLAD opis"

#include "protokol.h"

#include <stdbool.h>
#include <stdlib.h>

// broker ma jeden watek i obsluguje wszystkie procesy naraz przez port zakonczen (IOCP):
// kazdy odczyt i zapis na rurze zlecamy systemowi "w tle", a petla w main odbiera kolejno zdarzenia
// "operacja skonczona"; dzieki temu wolny proces nie wstrzymuje rozmowy z pozostalymi

#define MAKS_PROCESOW 32
// ile czekamy na gotowosc wszystkich procesow (modele wczytuja sie kilkanascie sekund)
#define LIMIT_STARTU_MS 300000
// ile moze nie byc zadnej wiadomosci w trakcie pracy, zanim uznamy, ze cos sie zawiesilo
#define LIMIT_CISZY_MS 120000

// rodzaj operacji zleconej systemowi (po nim poznajemy, co sie wlasnie skonczylo)
#define OP_POLACZENIE 1  // nowy proces polaczyl sie z rura
#define OP_ODCZYT 2      // przyszla wiadomosc od procesu
#define OP_ZAPIS 3       // nasza wiadomosc zostala wyslana

// etapy klatki w miejscu
#define ETAP_NIC 0          // miejsce puste
#define ETAP_WYKRYWANIE 1   // czekamy na ramki od twarzy i tekstu
#define ETAP_CENZURA 2      // cenzor zamazuje ramki
#define ETAP_GOTOWA 3       // mozna zapisac, czeka na swoja kolej
#define ETAP_WYJSCIE 4      // wyjscie przepisuje ja do kodera

// jedna zlecona operacja; OVERLAPPED musi byc pierwszym polem, bo system oddaje nam wskaznik
// na nie, a my rzutujemy go z powrotem na cala strukture
typedef struct {
    OVERLAPPED ov;
    int op;
    HANDLE rura;
    uint64_t id_polaczenia;
    Wiadomosc w;
} Operacja;

// podlaczony proces; rola = 0, dopoki nie przysle WIAD_REJESTRACJA
typedef struct {
    uint64_t id_polaczenia;
    HANDLE rura;
    uint32_t rola;
    bool dokonczyl;        // odeslal WIAD_DOKONCZONE (oddal wszystko, co mial)
} Proces;

// co broker wie o klatce lezacej w danym miejscu pamieci wspolnej
typedef struct {
    int etap;
    uint64_t nr;
    int czeka_na;          // ile wykryc jeszcze nie oddalo ramek
    uint32_t flagi;
    uint32_t ile_ramek;
    Ramka ramki[2 * MAKS_RAMEK];  // twarze i tekst razem, przed polaczeniem (polacz_ramki)
} StanMiejsca;

// statystyki czasu pracy jednej roli
typedef struct {
    uint64_t ile;
    uint64_t suma_us;
    uint32_t maks_us;
} Czasy;

static HANDLE g_iocp;
static uint8_t *g_pamiec;
static char g_rura[256];
static Proces g_procesy[MAKS_PROCESOW];
static int g_ile_procesow = 0;
static uint64_t g_nastepne_id = 1;
static StanMiejsca g_miejsca[LICZBA_MIEJSC];
static Czasy g_czasy[8];

// ustawienia z argumentow: ile procesow kazdej roli czekamy
static int g_twarze, g_tekst, g_audio, g_cenzorzy;
static const char *g_plik_statystyk;

static bool g_start = false;
static bool g_koniec_zrodla = false;
static bool g_dokoncz_wyslane = false;
static bool g_dokoncz_audio_wyslane = false;
static uint64_t g_liczba_klatek = 0;
static uint64_t g_kawalki_dzwieku = 0;
static uint64_t g_kawalki_zrobione = 0;
static uint64_t g_nastepna_do_wyjscia = 0;
static uint64_t g_zapisane = 0;
static uint64_t g_klatki_z_tekstem = 0;
static uint64_t g_klatki_z_twarzami = 0;
static uint64_t g_cale_klatki = 0;
static uint64_t g_polaczone_klatki = 0;  // klatki, w ktorych bylo za duzo ramek i laczylismy sasiednie
static uint32_t g_twarze_razem = 0;
static uint64_t g_licznik_cenzora = 0;
static uint32_t g_flagi_konca = 0;  // FLAGA_ZRODLO_PRZERWANE / FLAGA_ZATRZYMANO z WIAD_KONIEC_ZRODLA

// opoznienie obrazu w potoku (ms): w oknie 1 s (do wypisania) i przez caly czas (do statystyk)
typedef struct {
    uint64_t ile;
    uint64_t suma_ms;
    uint32_t maks_ms;
} Opoznienie;
static Opoznienie g_opoznienie_okno;
static Opoznienie g_opoznienie_razem;

static void dolicz_opoznienie(Opoznienie *o, uint32_t ms) {
    o->ile++;
    o->suma_ms += ms;
    if (ms > o->maks_ms) o->maks_ms = ms;
}

// ---------- rura ----------

// blad nie do naprawienia: wypisujemy opis dla aplikacji i konczymy; aplikacja zabije reszte procesow
// (nie probujemy ratowac klatki, bo moglaby wyjsc niezamazana)
static void blad(const char *opis) {
    printf("BLAD %s\n", opis);
    fflush(stdout);
    exit(3);
}

// wyslanie wiadomosci do procesu bez czekania; kopia wiadomosci zyje w Operacji do konca zapisu
// (zwalnia ja petla w main, gdy system zglosi OP_ZAPIS)
static void wyslij_do(Proces *p, const Wiadomosc *w) {
    Operacja *op = (Operacja *)calloc(1, sizeof(Operacja));
    if (!op) blad("brak pamieci");
    op->op = OP_ZAPIS;
    op->rura = p->rura;
    op->id_polaczenia = p->id_polaczenia;
    op->w = *w;
    BOOL ok = WriteFile(p->rura, &op->w, sizeof(Wiadomosc), NULL, &op->ov);
    if (!ok && GetLastError() != ERROR_IO_PENDING) {
        free(op);
        blad("nie udalo sie wyslac wiadomosci do procesu");
    }
}

// zlecenie odczytu nastepnej wiadomosci od procesu (wynik przyjdzie jako zdarzenie OP_ODCZYT)
static bool czytaj_z(HANDLE rura, uint64_t id) {
    Operacja *op = (Operacja *)calloc(1, sizeof(Operacja));
    if (!op) return false;
    op->op = OP_ODCZYT;
    op->rura = rura;
    op->id_polaczenia = id;
    BOOL ok = ReadFile(rura, &op->w, sizeof(Wiadomosc), NULL, &op->ov);
    if (!ok && GetLastError() != ERROR_IO_PENDING) {
        free(op);
        return false;
    }
    return true;
}

// nowa instancja rury czekajaca na nastepny proces
static void czekaj_na_proces(void) {
    HANDLE rura = CreateNamedPipeA(g_rura, PIPE_ACCESS_DUPLEX | FILE_FLAG_OVERLAPPED,
                                   PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_WAIT,
                                   PIPE_UNLIMITED_INSTANCES, 1 << 20, 1 << 20, 0, NULL);
    if (rura == INVALID_HANDLE_VALUE) blad("nie udalo sie utworzyc rury");
    if (!CreateIoCompletionPort(rura, g_iocp, 0, 0)) blad("nie udalo sie podpiac rury");
    Operacja *op = (Operacja *)calloc(1, sizeof(Operacja));
    op->op = OP_POLACZENIE;
    op->rura = rura;
    if (!ConnectNamedPipe(rura, &op->ov)) {
        DWORD kod = GetLastError();
        if (kod == ERROR_PIPE_CONNECTED) {
            PostQueuedCompletionStatus(g_iocp, 0, 0, &op->ov);
        } else if (kod != ERROR_IO_PENDING) {
            blad("nie udalo sie czekac na proces");
        }
    }
}

// ---------- procesy ----------

static Proces *znajdz_polaczenie(uint64_t id) {
    for (int i = 0; i < g_ile_procesow; ++i) {
        if (g_procesy[i].id_polaczenia == id) return &g_procesy[i];
    }
    return NULL;
}

// n-ty proces danej roli (np. drugi cenzor), NULL jak go nie ma
static Proces *proces_roli(uint32_t rola, int n) {
    for (int i = 0; i < g_ile_procesow; ++i) {
        if (g_procesy[i].rola == rola) {
            if (n == 0) return &g_procesy[i];
            n--;
        }
    }
    return NULL;
}

static int ile_roli(uint32_t rola) {
    int ile = 0;
    for (int i = 0; i < g_ile_procesow; ++i) {
        if (g_procesy[i].rola == rola) ile++;
    }
    return ile;
}

static const char *nazwa_roli(uint32_t rola) {
    switch (rola) {
        case ROLA_PRODUCENT: return "producent";
        case ROLA_AUDIO: return "mowa";
        case ROLA_TWARZE: return "twarze";
        case ROLA_TEKST: return "tekst";
        case ROLA_CENZOR: return "cenzor";
        case ROLA_WYJSCIE: return "wyjscie";
    }
    return "nieznany";
}

// wiadomosc bez danych (np. START, DOKONCZ) do pierwszego procesu danej roli, jesli taki jest
static void wyslij_proste(uint32_t rola, uint32_t rodzaj) {
    Proces *p = proces_roli(rola, 0);
    if (!p) return;
    Wiadomosc w = {0};
    w.rodzaj = rodzaj;
    wyslij_do(p, &w);
}

// czy zglosily sie wszystkie potrzebne procesy
static bool wszyscy_gotowi(void) {
    return ile_roli(ROLA_PRODUCENT) == 1 && ile_roli(ROLA_WYJSCIE) == 1 && ile_roli(ROLA_TWARZE) == g_twarze &&
           ile_roli(ROLA_TEKST) == g_tekst && ile_roli(ROLA_AUDIO) == g_audio && ile_roli(ROLA_CENZOR) == g_cenzorzy;
}

// ---------- klatki ----------

// klatka skonczyla droge: producent moze wpisac w to miejsce nastepna
static void zwolnij_miejsce(uint32_t m) {
    g_miejsca[m].etap = ETAP_NIC;
    InterlockedExchange(&naglowek(g_pamiec, m)->stan, MIEJSCE_WOLNE);
}

// gotowe klatki do wyjscia, zawsze po kolei (nastepna moze czekac na wolniejsza wczesniejsza)
static void wysylaj_do_wyjscia(void) {
    bool znaleziona = true;
    while (znaleziona) {
        znaleziona = false;
        for (uint32_t m = 0; m < LICZBA_MIEJSC; ++m) {
            if (g_miejsca[m].etap == ETAP_GOTOWA && g_miejsca[m].nr == g_nastepna_do_wyjscia) {
                Wiadomosc w = {0};
                w.rodzaj = WIAD_ZAPISZ;
                w.miejsce = m;
                w.nr = g_miejsca[m].nr;
                wyslij_do(proces_roli(ROLA_WYJSCIE, 0), &w);
                g_miejsca[m].etap = ETAP_WYJSCIE;
                g_nastepna_do_wyjscia++;
                znaleziona = true;
            }
        }
    }
}

// ramka z zapasem jako prostokat x0, y0, x1, y1 (tak jak liczy ja cenzor.c)
static void obrys_ramki(const Ramka *r, uint32_t p[4]) {
    p[0] = r->x > r->zapas ? (uint32_t)r->x - r->zapas : 0;
    p[1] = r->y > r->zapas ? (uint32_t)r->y - r->zapas : 0;
    p[2] = (uint32_t)r->x + r->szer + r->zapas;
    p[3] = (uint32_t)r->y + r->wys + r->zapas;
}

// za duzo ramek (twarze i tekst razem ponad MAKS_RAMEK): laczymy sasiednie, az sie zmieszcza
// (to samo co polacz_ramki w wspolne.py), zamiast zamazywac cala klatke, ktora migalaby widzowi
// laczymy pare, ktorej wspolny prostokat dodaje najmniej powierzchni; wynik obejmuje obie ramki
// razem z zapasem i ma wieksza z kratek
static void polacz_ramki(Ramka *ramki, uint32_t *ile, uint32_t maks) {
    uint32_t p[2 * MAKS_RAMEK][4];
    uint32_t n = *ile;
    for (uint32_t i = 0; i < n; ++i) obrys_ramki(&ramki[i], p[i]);
    while (n > maks) {
        uint32_t najl_i = 0, najl_j = 1;
        int64_t najl = INT64_MAX;
        for (uint32_t i = 0; i < n; ++i) {
            int64_t pole_i = (int64_t)(p[i][2] - p[i][0]) * (p[i][3] - p[i][1]);
            for (uint32_t j = i + 1; j < n; ++j) {
                int64_t pole_j = (int64_t)(p[j][2] - p[j][0]) * (p[j][3] - p[j][1]);
                uint32_t x0 = min(p[i][0], p[j][0]), y0 = min(p[i][1], p[j][1]);
                uint32_t x1 = max(p[i][2], p[j][2]), y1 = max(p[i][3], p[j][3]);
                int64_t koszt = (int64_t)(x1 - x0) * (y1 - y0) - pole_i - pole_j;
                if (koszt < najl) {
                    najl = koszt;
                    najl_i = i;
                    najl_j = j;
                }
            }
        }
        uint32_t *a = p[najl_i], *b = p[najl_j];
        a[0] = min(a[0], b[0]);
        a[1] = min(a[1], b[1]);
        a[2] = max(a[2], b[2]);
        a[3] = max(a[3], b[3]);
        if (ramki[najl_j].kratka > ramki[najl_i].kratka) ramki[najl_i].kratka = ramki[najl_j].kratka;
        // ostatnia na miejsce usunietej
        --n;
        memcpy(p[najl_j], p[n], sizeof(p[0]));
        ramki[najl_j] = ramki[n];
    }
    for (uint32_t i = 0; i < n; ++i) {
        ramki[i].x = (uint16_t)min(p[i][0], 65535u);
        ramki[i].y = (uint16_t)min(p[i][1], 65535u);
        ramki[i].szer = (uint16_t)min(p[i][2] - p[i][0], 65535u);
        ramki[i].wys = (uint16_t)min(p[i][3] - p[i][1], 65535u);
        ramki[i].zapas = 0;
    }
    *ile = n;
}

// oba wykrywania oddaly ramki: do cenzora (cenzorzy po kolei) albo, bez ramek, od razu do wyjscia
static void po_wykryciu(uint32_t m) {
    StanMiejsca *s = &g_miejsca[m];
    if (s->ile_ramek > MAKS_RAMEK) {
        polacz_ramki(s->ramki, &s->ile_ramek, MAKS_RAMEK);
        g_polaczone_klatki++;
    }
    if (s->ile_ramek == 0 && !(s->flagi & FLAGA_CALA_KLATKA)) {
        s->etap = ETAP_GOTOWA;
        wysylaj_do_wyjscia();
        return;
    }
    Wiadomosc w = {0};
    w.rodzaj = WIAD_CENZURUJ;
    w.miejsce = m;
    w.nr = s->nr;
    w.flagi = s->flagi;
    w.ile_ramek = s->ile_ramek;
    memcpy(w.ramki, s->ramki, sizeof(w.ramki));
    if (s->flagi & FLAGA_CALA_KLATKA) g_cale_klatki++;
    wyslij_do(proces_roli(ROLA_CENZOR, (int)(g_licznik_cenzora++ % (uint64_t)g_cenzorzy)), &w);
    s->etap = ETAP_CENZURA;
}

// producent wpisal do pamieci nowa klatke albo kawalek dzwieku: rozsylamy do procesow z modelami
static void nowa_klatka(const Wiadomosc *w) {
    uint32_t m = w->miejsce;
    if (m >= LICZBA_MIEJSC) blad("zly numer miejsca");

    // kawalek dzwieku: tylko do procesu mowy
    if (w->flagi & FLAGA_DZWIEK) {
        Proces *mowa = proces_roli(ROLA_AUDIO, 0);
        if (!mowa) {
            zwolnij_miejsce(m);
            g_kawalki_zrobione++;
            return;
        }
        Wiadomosc out = {0};
        out.rodzaj = WIAD_PRZETWORZ;
        out.miejsce = m;
        out.nr = w->nr;
        out.flagi = FLAGA_DZWIEK;
        wyslij_do(mowa, &out);
        return;
    }

    // klatka obrazu: naraz do twarzy i tekstu
    StanMiejsca *s = &g_miejsca[m];
    memset(s, 0, sizeof(*s));
    s->etap = ETAP_WYKRYWANIE;
    s->nr = w->nr;
    s->czeka_na = g_twarze + g_tekst;
    if (s->czeka_na == 0) {
        po_wykryciu(m);
        return;
    }
    Wiadomosc out = {0};
    out.rodzaj = WIAD_PRZETWORZ;
    out.miejsce = m;
    out.nr = w->nr;
    if (g_twarze) wyslij_do(proces_roli(ROLA_TWARZE, 0), &out);
    if (g_tekst) wyslij_do(proces_roli(ROLA_TEKST, 0), &out);
}

// proces twarzy albo tekstu oddal ramki dla klatki: dopisujemy je i sprawdzamy, czy to juz komplet
static void wynik_wykrycia(Proces *p, const Wiadomosc *w) {
    uint32_t m = w->miejsce;
    if (m >= LICZBA_MIEJSC || g_miejsca[m].etap != ETAP_WYKRYWANIE || g_miejsca[m].nr != w->nr) {
        blad("wynik dla klatki, ktora nie czeka na wykrywanie");
    }
    StanMiejsca *s = &g_miejsca[m];
    if (w->ile_ramek > 0) {
        if (p->rola == ROLA_TEKST) g_klatki_z_tekstem++;
        if (p->rola == ROLA_TWARZE) g_klatki_z_twarzami++;
    }
    s->flagi |= (w->flagi & FLAGA_CALA_KLATKA);
    for (uint32_t i = 0; i < w->ile_ramek && i < MAKS_RAMEK; ++i) {
        if (s->ile_ramek >= 2 * MAKS_RAMEK) {
            // nie powinno sie zdarzyc (dwa wykrycia po najwyzej MAKS_RAMEK), ale na wszelki wypadek
            s->flagi |= FLAGA_CALA_KLATKA;
            break;
        }
        s->ramki[s->ile_ramek++] = w->ramki[i];
    }
    s->czeka_na--;
    if (s->czeka_na == 0) po_wykryciu(m);
}

// statystyki calego zadania do pliku json, ktory czyta uruchom.py (liczniki do okna "Statystyki" i do logu)
static void zapisz_statystyki(double sekundy) {
    if (!g_plik_statystyk) return;
    FILE *f = fopen(g_plik_statystyk, "w");
    if (!f) return;
    fprintf(f, "{\n  \"klatki\": %llu,\n  \"klatki_z_tekstem\": %llu,\n  \"klatki_z_twarzami\": %llu,\n"
               "  \"cale_klatki\": %llu,\n  \"polaczone_klatki\": %llu,\n  \"twarze\": %u,\n  \"czas_s\": %.2f,\n"
               "  \"opoznienie_ms\": {\"srednio\": %.1f, \"maks\": %u},\n"
               "  \"zrodlo_przerwane\": %s,\n  \"zatrzymano\": %s,\n  \"czasy_ms\": {",
            (unsigned long long)g_zapisane, (unsigned long long)g_klatki_z_tekstem,
            (unsigned long long)g_klatki_z_twarzami, (unsigned long long)g_cale_klatki,
            (unsigned long long)g_polaczone_klatki, g_twarze_razem, sekundy,
            g_opoznienie_razem.ile ? (double)g_opoznienie_razem.suma_ms / (double)g_opoznienie_razem.ile : 0.0,
            g_opoznienie_razem.maks_ms, (g_flagi_konca & FLAGA_ZRODLO_PRZERWANE) ? "true" : "false",
            (g_flagi_konca & FLAGA_ZATRZYMANO) ? "true" : "false");
    bool pierwszy = true;
    for (uint32_t r = ROLA_PRODUCENT; r <= ROLA_WYJSCIE; ++r) {
        Czasy *c = &g_czasy[r];
        if (c->ile == 0) continue;
        fprintf(f, "%s\n    \"%s\": {\"srednio\": %.2f, \"maks\": %.2f, \"ile\": %llu}", pierwszy ? "" : ",",
                nazwa_roli(r), (double)c->suma_us / (double)c->ile / 1000.0, c->maks_us / 1000.0,
                (unsigned long long)c->ile);
        pierwszy = false;
    }
    fprintf(f, "\n  }\n}\n");
    fclose(f);
}

static void dolicz_czas(uint32_t rola, uint32_t czas_us) {
    if (rola > ROLA_WYJSCIE) return;
    g_czasy[rola].ile++;
    g_czasy[rola].suma_us += czas_us;
    if (czas_us > g_czasy[rola].maks_us) g_czasy[rola].maks_us = czas_us;
}

// czy wszystko juz zapisane i oddane
static bool wszystko_dokonczone(void) {
    for (int i = 0; i < g_ile_procesow; ++i) {
        uint32_t r = g_procesy[i].rola;
        if (r == ROLA_TWARZE || r == ROLA_TEKST || r == ROLA_AUDIO || r == ROLA_WYJSCIE) {
            if (!g_procesy[i].dokonczyl) return false;
        }
    }
    return true;
}

// reakcja na jedna wiadomosc od procesu (cala logika potoku zaczyna sie tutaj)
static void obsluz(Proces *p, const Wiadomosc *w) {
    switch (w->rodzaj) {
        case WIAD_REJESTRACJA:
            p->rola = w->rola;
            printf("PROCES %s gotowy\n", nazwa_roli(p->rola));
            fflush(stdout);
            break;
        case WIAD_KLATKA:
            dolicz_czas(ROLA_PRODUCENT, w->czas_us);
            nowa_klatka(w);
            break;
        case WIAD_WYNIK:
            dolicz_czas(p->rola, w->czas_us);
            wynik_wykrycia(p, w);
            break;
        case WIAD_ZROBIONE:
            dolicz_czas(p->rola, w->czas_us);
            if (w->miejsce >= LICZBA_MIEJSC) blad("zly numer miejsca");
            if (p->rola == ROLA_CENZOR) {
                g_miejsca[w->miejsce].etap = ETAP_GOTOWA;
                wysylaj_do_wyjscia();
            } else if (p->rola == ROLA_WYJSCIE) {
                zwolnij_miejsce(w->miejsce);
                g_zapisane++;
                dolicz_opoznienie(&g_opoznienie_okno, w->dodatkowe1);
                dolicz_opoznienie(&g_opoznienie_razem, w->dodatkowe1);
            } else if (p->rola == ROLA_AUDIO) {
                zwolnij_miejsce(w->miejsce);
                g_kawalki_zrobione++;
            }
            break;
        case WIAD_KONIEC_ZRODLA:
            g_koniec_zrodla = true;
            g_liczba_klatek = w->dodatkowe1;
            g_kawalki_dzwieku = w->dodatkowe2;
            g_flagi_konca = w->flagi & (FLAGA_ZRODLO_PRZERWANE | FLAGA_ZATRZYMANO);
            printf("ZRODLO koniec%s, klatki %llu, kawalki dzwieku %llu\n",
                   (g_flagi_konca & FLAGA_ZATRZYMANO) ? " (zatrzymano)"
                   : (g_flagi_konca & FLAGA_ZRODLO_PRZERWANE) ? " (zrodlo przestalo nadawac)" : "",
                   (unsigned long long)g_liczba_klatek, (unsigned long long)g_kawalki_dzwieku);
            fflush(stdout);
            // wykrywanie tekstu trzyma kilka ostatnich klatek, az zobaczy nastepne, wiec prosimy o reszte
            wyslij_proste(ROLA_TWARZE, WIAD_DOKONCZ);
            wyslij_proste(ROLA_TEKST, WIAD_DOKONCZ);
            break;
        case WIAD_DOKONCZONE:
            p->dokonczyl = true;
            if (p->rola == ROLA_TWARZE) g_twarze_razem = w->dodatkowe1;
            break;
        case WIAD_BLAD:
            printf("BLAD proces %s zglosil blad\n", nazwa_roli(p->rola));
            fflush(stdout);
            exit(3);
        default:
            blad("nieznana wiadomosc");
    }
}

int main(int argc, char **argv) {
    const char *id = argument(argc, argv, "--id", "test");
    g_twarze = atoi(argument(argc, argv, "--twarze", "1")) ? 1 : 0;
    g_tekst = atoi(argument(argc, argv, "--tekst", "1")) ? 1 : 0;
    g_audio = atoi(argument(argc, argv, "--audio", "1")) ? 1 : 0;
    g_cenzorzy = atoi(argument(argc, argv, "--cenzorzy", "2"));
    if (g_cenzorzy < 1) g_cenzorzy = 1;
    g_plik_statystyk = argument(argc, argv, "--statystyki", NULL);

    char nazwa[256];
    nazwa_pamieci(nazwa, sizeof(nazwa), id);
    nazwa_rury(g_rura, sizeof(g_rura), id);

    // pamiec wspolna (system daje ja wyzerowana, wiec nie trzeba jej czyscic)
    uint64_t rozmiar = ROZMIAR_PAMIECI;
    HANDLE mapa = CreateFileMappingA(INVALID_HANDLE_VALUE, NULL, PAGE_READWRITE, (DWORD)(rozmiar >> 32),
                                     (DWORD)(rozmiar & 0xFFFFFFFFu), nazwa);
    if (!mapa) blad("nie udalo sie utworzyc pamieci wspolnej");
    g_pamiec = (uint8_t *)MapViewOfFile(mapa, FILE_MAP_ALL_ACCESS, 0, 0, ROZMIAR_PAMIECI);
    if (!g_pamiec) blad("nie udalo sie otworzyc pamieci wspolnej");

    g_iocp = CreateIoCompletionPort(INVALID_HANDLE_VALUE, NULL, 0, 1);
    if (!g_iocp) blad("nie udalo sie utworzyc kolejki zdarzen");
    // 2 = producent i wyjscie (sa zawsze); dwie dodatkowe instancje rury na zapas, zeby proces,
    // ktory laczy sie w chwili, gdy inny wlasnie zajal instancje, nie dostal odmowy
    int ile_czekamy = 2 + g_twarze + g_tekst + g_audio + g_cenzorzy;
    for (int i = 0; i < ile_czekamy + 2; ++i) czekaj_na_proces();

    printf("BROKER gotowy, czekam na %d procesow\n", ile_czekamy);
    fflush(stdout);

    ULONGLONG start_ms = GetTickCount64();
    ULONGLONG ostatnia_wiadomosc = start_ms;
    ULONGLONG ostatni_postep = start_ms;
    ULONGLONG ostatnie_opoznienie = start_ms;
    ULONGLONG ostatni_obraz = start_ms;
    uint64_t wyslany_obraz = 0;
    ULONGLONG start_strumienia = 0;
    uint64_t pokazany_postep = (uint64_t)-1;

    // glowna petla: czekamy najwyzej 100 ms na zdarzenie z rury, a potem (takze bez zdarzenia)
    // sprawdzamy rzeczy zalezne od czasu: limity, postep, opoznienie, warunki zakonczenia
    while (1) {
        DWORD bajty = 0;
        ULONG_PTR klucz = 0;
        LPOVERLAPPED ov = NULL;
        BOOL ok = GetQueuedCompletionStatus(g_iocp, &bajty, &klucz, &ov, 100);
        ULONGLONG teraz = GetTickCount64();

        if (ov != NULL) {
            Operacja *op = (Operacja *)ov;
            if (op->op == OP_POLACZENIE) {
                if (ok && g_ile_procesow < MAKS_PROCESOW) {
                    Proces *p = &g_procesy[g_ile_procesow++];
                    memset(p, 0, sizeof(*p));
                    p->id_polaczenia = g_nastepne_id++;
                    p->rura = op->rura;
                    if (!czytaj_z(p->rura, p->id_polaczenia)) blad("nie udalo sie czytac z procesu");
                } else {
                    CloseHandle(op->rura);
                }
                czekaj_na_proces();
            } else if (op->op == OP_ODCZYT) {
                Proces *p = znajdz_polaczenie(op->id_polaczenia);
                if (p) {
                    if (!ok || bajty != sizeof(Wiadomosc)) {
                        char opis[128];
                        snprintf(opis, sizeof(opis), "proces %s zakonczyl sie przed koncem pracy", nazwa_roli(p->rola));
                        blad(opis);
                    }
                    ostatnia_wiadomosc = teraz;
                    obsluz(p, &op->w);
                    if (!czytaj_z(p->rura, p->id_polaczenia)) blad("nie udalo sie czytac z procesu");
                }
            } else if (op->op == OP_ZAPIS) {
                if (!ok) blad("proces nie odebral wiadomosci");
            }
            free(op);
        }

        // start strumienia, jak wszystkie procesy (z modelami) sa gotowe
        if (!g_start && wszyscy_gotowi()) {
            g_start = true;
            start_strumienia = teraz;
            ostatnia_wiadomosc = teraz;
            printf("START po %.1f s\n", (teraz - start_ms) / 1000.0);
            fflush(stdout);
            wyslij_proste(ROLA_PRODUCENT, WIAD_START);
        }
        if (!g_start && teraz - start_ms > LIMIT_STARTU_MS) blad("procesy nie wystartowaly na czas");
        // po zapisaniu wszystkich klatek czekamy juz tylko na proces mowy, ktory konczy ostatnie kawalki
        // dzwieku i nie przysyla w tym czasie wiadomosci (na procesorze moze to potrwac), wiec wtedy limitu nie ma
        if (g_start && !g_dokoncz_wyslane && teraz - ostatnia_wiadomosc > LIMIT_CISZY_MS) {
            blad("przetwarzanie stoi (brak wiadomosci)");
        }

        if (teraz - ostatni_postep >= 500 && g_zapisane != pokazany_postep) {
            ostatni_postep = teraz;
            pokazany_postep = g_zapisane;
            printf("POSTEP %llu\n", (unsigned long long)g_zapisane);
            fflush(stdout);
        }

        // proces mowy wie, dokad doszedl obraz: na zywo dopisuje cisze, gdy dzwiek za nim nie nadaza
        // (muxer trzyma obraz, az dostanie dzwiek z tej samej chwili)
        if (g_start && g_audio && !g_dokoncz_audio_wyslane && teraz - ostatni_obraz >= 100 &&
            g_zapisane != wyslany_obraz) {
            Proces *mowa = proces_roli(ROLA_AUDIO, 0);
            if (mowa) {
                Wiadomosc w = {0};
                w.rodzaj = WIAD_OBRAZ;
                w.nr = g_zapisane;
                wyslij_do(mowa, &w);
            }
            ostatni_obraz = teraz;
            wyslany_obraz = g_zapisane;
        }

        if (teraz - ostatnie_opoznienie >= 1000) {
            ostatnie_opoznienie = teraz;
            if (g_opoznienie_okno.ile) {
                printf("OPOZNIENIE %llu %u\n",
                       (unsigned long long)(g_opoznienie_okno.suma_ms / g_opoznienie_okno.ile),
                       g_opoznienie_okno.maks_ms);
                fflush(stdout);
                memset(&g_opoznienie_okno, 0, sizeof(g_opoznienie_okno));
            }
        }

        // po koncu zrodla i odebraniu wszystkich kawalkow dzwieku: mowa konczy od razu (nie czeka na koniec wideo)
        if (g_koniec_zrodla && !g_dokoncz_audio_wyslane && g_kawalki_zrobione == g_kawalki_dzwieku) {
            g_dokoncz_audio_wyslane = true;
            wyslij_proste(ROLA_AUDIO, WIAD_DOKONCZ);
        }
        // wszystkie klatki zapisane: wyjscie konczy swoja prace
        if (g_koniec_zrodla && !g_dokoncz_wyslane && g_zapisane == g_liczba_klatek) {
            g_dokoncz_wyslane = true;
            wyslij_proste(ROLA_WYJSCIE, WIAD_DOKONCZ);
        }
        if (g_dokoncz_wyslane && g_dokoncz_audio_wyslane && wszystko_dokonczone()) break;
    }

    double sekundy = (GetTickCount64() - start_strumienia) / 1000.0;
    zapisz_statystyki(sekundy);
    Wiadomosc zamknij = {0};
    zamknij.rodzaj = WIAD_ZAMKNIJ;
    for (int i = 0; i < g_ile_procesow; ++i) wyslij_do(&g_procesy[i], &zamknij);
    // chwila na wyslanie ZAMKNIJ (zapisy sa asynchroniczne)
    ULONGLONG koniec = GetTickCount64() + 500;
    while (GetTickCount64() < koniec) {
        DWORD bajty = 0;
        ULONG_PTR klucz = 0;
        LPOVERLAPPED ov = NULL;
        GetQueuedCompletionStatus(g_iocp, &bajty, &klucz, &ov, 50);
        if (ov) free(ov);
    }
    printf("POSTEP %llu\nKONIEC %llu klatek w %.1f s\n", (unsigned long long)g_zapisane,
           (unsigned long long)g_zapisane, sekundy);
    fflush(stdout);
    return 0;
}
