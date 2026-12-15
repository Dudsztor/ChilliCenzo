// producent: film -> strumien RTSP -> klatki i dzwiek w pamieci wspolnej
// film z pliku tez puszczamy przez RTSP, zeby plik i kamera na zywo szly dokladnie ta sama droga
//
// dwa procesy ffmpeg:
//   odbiornik: serwer RTSP (tryb listen) na rtsp://127.0.0.1:PORT/film, dekoduje strumien na surowe klatki
//              yuv420p (stdout) i dzwiek mono 16 kHz (osobna rura, tylko jesli jest potrzebny)
//   nadajnik:  wysyla plik filmu (i ewentualnie osobny MP3) jako strumien RTSP do odbiornika
// odbiornik startuje pierwszy, wiec zadna klatka z poczatku strumienia nie ginie
// jak przetwarzanie nie nadaza, nie gubimy klatek: czekamy na wolne miejsce, a TCP wstrzymuje nadajnik
//
// zatrzymanie: --stop NAZWA = nazwane zdarzenie Windows (tworzy je aplikacja); jak sie zapali, konczymy ffmpeg,
// a dalej idzie zwykle zakonczenie (KONIEC_ZRODLA z flaga FLAGA_ZATRZYMANO), wiec wynik jest kompletny
// zewnetrzny strumien (--rtsp-url), ktory przestal nadawac po co najmniej jednej klatce, to tez zwykly koniec
// (z flaga FLAGA_ZRODLO_PRZERWANE), a nie blad: to, co juz przyszlo, zostaje ocenzurowane i zapisane
//
// producent.exe --id ID --film plik.mp4 [--dzwiek plik.mp3] --szerokosc W --wysokosc H --fps F
//               --audio 0/1 --port P [--dlugosc sekundy] [--dekodowanie cpu|d3d11va|cuda] [--stop NAZWA]
// producent.exe --id ID --rtsp-url URL ... (zamiast --film)
// --tempo-rzeczywiste 1: plik nadajemy z szybkoscia odtwarzania (-re), np. plik z magazynu jako strumien na zywo

#include "protokol.h"

#include <stdbool.h>
#include <stdlib.h>

static uint8_t *g_pamiec;
static HANDLE g_rura;
static CRITICAL_SECTION g_blokada_rury;  // klatki i dzwiek wysylaja dwa watki
static uint32_t g_kursor = 0;  // od ktorego miejsca zaczynamy szukac wolnego (patrz wez_miejsce)

// dzwiek
static HANDLE g_rura_dzwieku = INVALID_HANDLE_VALUE;
static uint64_t g_kawalki = 0;
static uint8_t g_bufor_dzwieku[ROZMIAR_DZWIEKU];
static uint32_t g_w_buforze = 0;

// ile sekund strumien RTSP moze nic nie przysylac, zanim uznamy, ze przestal nadawac
#define LIMIT_ZRODLA_S 5

// zatrzymanie (--stop): watek czeka na zdarzenie i konczy procesy ffmpeg
static HANDLE g_stop = NULL;
static volatile LONG g_zatrzymany = 0;
static PROCESS_INFORMATION g_odbiornik;
static PROCESS_INFORMATION g_nadajnik;

static DWORD WINAPI watek_stopu(LPVOID nic) {
    (void)nic;
    if (WaitForSingleObject(g_stop, INFINITE) != WAIT_OBJECT_0) return 0;
    InterlockedExchange(&g_zatrzymany, 1);
    // najpierw nadajnik (plik), potem odbiornik: glowna petla dostaje koniec rury i konczy normalnie
    if (g_nadajnik.hProcess) TerminateProcess(g_nadajnik.hProcess, 0);
    if (g_odbiornik.hProcess) TerminateProcess(g_odbiornik.hProcess, 0);
    return 0;
}

// wyslanie wiadomosci do brokera z blokada, zeby wiadomosci watku klatek i watku dzwieku sie nie przeplatly
static void wyslij_wiadomosc(const Wiadomosc *w) {
    EnterCriticalSection(&g_blokada_rury);
    wyslij(g_rura, w);
    LeaveCriticalSection(&g_blokada_rury);
}

// wolne miejsce w pamieci; czekamy, az sie zwolni (nie gubimy klatek)
static uint32_t wez_miejsce(void) {
    while (1) {
        for (uint32_t proba = 0; proba < LICZBA_MIEJSC; ++proba) {
            uint32_t m = (g_kursor + proba) % LICZBA_MIEJSC;
            NaglowekMiejsca *n = naglowek(g_pamiec, m);
            if (InterlockedCompareExchange(&n->stan, MIEJSCE_ZAPIS, MIEJSCE_WOLNE) == MIEJSCE_WOLNE) {
                g_kursor = (m + 1) % LICZBA_MIEJSC;
                return m;
            }
        }
        Sleep(1);
    }
}

// wyslanie zebranego dzwieku jako jeden kawalek
static void wyslij_dzwiek(void) {
    if (g_w_buforze == 0) return;
    uint32_t m = wez_miejsce();
    NaglowekMiejsca *n = naglowek(g_pamiec, m);
    memcpy(dzwiek(g_pamiec, m), g_bufor_dzwieku, g_w_buforze);
    n->flagi = FLAGA_DZWIEK;
    n->nr = g_kawalki;
    n->dlugosc_obrazu = 0;
    n->dlugosc_dzwieku = g_w_buforze;
    InterlockedExchange(&n->stan, MIEJSCE_GOTOWE);

    Wiadomosc w = {0};
    w.rodzaj = WIAD_KLATKA;
    w.rola = ROLA_PRODUCENT;
    w.miejsce = m;
    w.flagi = FLAGA_DZWIEK;
    w.nr = g_kawalki;
    wyslij_wiadomosc(&w);
    g_kawalki++;
    g_w_buforze = 0;
}

// watek dzwieku: czyta rure od odbiornika i co 1 s dzwieku wysyla kawalek
static DWORD WINAPI watek_dzwieku(LPVOID nic) {
    (void)nic;
    if (!ConnectNamedPipe(g_rura_dzwieku, NULL) && GetLastError() != ERROR_PIPE_CONNECTED) return 1;
    while (1) {
        DWORD odczytane = 0;
        BOOL ok = ReadFile(g_rura_dzwieku, g_bufor_dzwieku + g_w_buforze, ROZMIAR_DZWIEKU - g_w_buforze,
                           &odczytane, NULL);
        if (!ok || odczytane == 0) break;
        g_w_buforze += odczytane;
        if (g_w_buforze == ROZMIAR_DZWIEKU) wyslij_dzwiek();
    }
    // reszta dzwieku na koncu strumienia
    wyslij_dzwiek();
    return 0;
}

// dokladnie tyle bajtow z rury (false = koniec strumienia)
static bool czytaj_dokladnie(HANDLE h, uint8_t *bufor, uint32_t ile) {
    uint32_t razem = 0;
    while (razem < ile) {
        DWORD odczytane = 0;
        if (!ReadFile(h, bufor + razem, ile - razem, &odczytane, NULL) || odczytane == 0) return false;
        razem += odczytane;
    }
    return true;
}

// uruchomienie ffmpeg bez okna konsoli; wyjscie = uchwyt, na ktory idzie jego stdout (NULL = do naszego logu)
// bledy ffmpeg (stderr) ida zawsze do naszego stderr, czyli do pliku logu procesu producenta
static bool uruchom(char *polecenie, HANDLE wyjscie, PROCESS_INFORMATION *pi) {
    STARTUPINFOA si = {0};
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    si.hStdOutput = wyjscie ? wyjscie : GetStdHandle(STD_ERROR_HANDLE);
    si.hStdError = GetStdHandle(STD_ERROR_HANDLE);
    memset(pi, 0, sizeof(*pi));
    return CreateProcessA(NULL, polecenie, NULL, NULL, TRUE, CREATE_NO_WINDOW, NULL, NULL, &si, pi);
}

// czeka na koniec procesu i zwraca jego kod wyjscia (0 = ffmpeg skonczyl bez bledu)
static DWORD kod_wyjscia(PROCESS_INFORMATION *pi) {
    DWORD kod = 1;
    WaitForSingleObject(pi->hProcess, INFINITE);
    GetExitCodeProcess(pi->hProcess, &kod);
    return kod;
}

// blad: opis do logu, a brokerowi WIAD_BLAD, zeby od razu przerwal caly potok
static void zglos_blad(const char *opis) {
    fprintf(stderr, "[producent] %s\n", opis);
    Wiadomosc w = {0};
    w.rodzaj = WIAD_BLAD;
    w.rola = ROLA_PRODUCENT;
    wyslij_wiadomosc(&w);
}

int main(int argc, char **argv) {
    const char *id = argument(argc, argv, "--id", "test");
    const char *film = argument(argc, argv, "--film", NULL);
    const char *rtsp_url = argument(argc, argv, "--rtsp-url", NULL);
    const char *plik_mp3 = argument(argc, argv, "--dzwiek", NULL);
    int szer = atoi(argument(argc, argv, "--szerokosc", "0"));
    int wys = atoi(argument(argc, argv, "--wysokosc", "0"));
    const char *fps = argument(argc, argv, "--fps", "30");
    bool z_dzwiekiem = atoi(argument(argc, argv, "--audio", "0")) != 0;
    int port = atoi(argument(argc, argv, "--port", "8554"));
    const char *dlugosc = argument(argc, argv, "--dlugosc", NULL);
    // obrot filmu z telefonu (0, 90, 180, 270): RTSP z -c:v copy gubi znacznik obrotu, wiec obracamy sami
    int obrot = atoi(argument(argc, argv, "--obrot", "0"));
    // dekodowanie strumienia: "cpu" albo nazwa -hwaccel ffmpeg (np. d3d11va, cuda)
    // film 4K H.265 z telefonu procesor dekodowal ok. 26 kl/s i to bylo najwolniejsze miejsce calego potoku
    // jak karta nie umie zdekodowac tego formatu, ffmpeg sam wraca do dekodowania na procesorze
    const char *dekodowanie = argument(argc, argv, "--dekodowanie", "cpu");
    char opcja_dekodowania[64] = "";
    if (strcmp(dekodowanie, "cpu") != 0) {
        snprintf(opcja_dekodowania, sizeof(opcja_dekodowania), " -hwaccel %s", dekodowanie);
    }
    const char *filtr_obrotu = "";
    if (obrot == 90) filtr_obrotu = "transpose=clock,";
    else if (obrot == 180) filtr_obrotu = "hflip,vflip,";
    else if (obrot == 270) filtr_obrotu = "transpose=cclock,";
    const char *nazwa_stopu = argument(argc, argv, "--stop", NULL);
    // tempo rzeczywiste (plik nadawany na zywo): -re w ODBIORNIKU, nie w nadajniku
    // filmy z telefonu maja obraz i dzwiek przeplecione blokami po ok. 1 s (47 pakietow dzwieku, potem 30 klatek);
    // -re w nadajniku na takim pliku czytal tylko ok. 0,6 tempa (film 4K z telefonu: ok. 18 zamiast 30 kl/s,
    // dzwiek na zywo opozniony coraz bardziej), a odbiornik dostaje juz rowno przeplecione RTP
    const char *opcja_tempa = atoi(argument(argc, argv, "--tempo-rzeczywiste", "0")) ? " -re" : "";
    if ((!film && !rtsp_url) || szer <= 0 || wys <= 0 || (uint32_t)(szer * wys * 3 / 2) > ROZMIAR_OBRAZU) {
        fprintf(stderr, "[producent] zle argumenty\n");
        return 1;
    }
    uint32_t bajty_klatki = (uint32_t)(szer * wys * 3 / 2);

    char nazwa[256], rura[256];
    nazwa_pamieci(nazwa, sizeof(nazwa), id);
    nazwa_rury(rura, sizeof(rura), id);
    HANDLE mapa;
    g_pamiec = otworz_pamiec(nazwa, &mapa);
    if (!g_pamiec) return 1;
    g_rura = polacz_z_brokerem(rura);
    if (g_rura == INVALID_HANDLE_VALUE) return 1;
    InitializeCriticalSection(&g_blokada_rury);
    if (nazwa_stopu) {
        g_stop = OpenEventA(SYNCHRONIZE, FALSE, nazwa_stopu);
        if (!g_stop) {
            zglos_blad("nie udalo sie otworzyc zdarzenia zatrzymania");
            return 1;
        }
    }

    Wiadomosc w = {0};
    w.rodzaj = WIAD_REJESTRACJA;
    w.rola = ROLA_PRODUCENT;
    wyslij_wiadomosc(&w);

    // czekamy, az broker powie, ze wszystkie modele sa gotowe
    while (1) {
        if (!odbierz(g_rura, &w)) return 1;
        if (w.rodzaj == WIAD_START) break;
        if (w.rodzaj == WIAD_ZAMKNIJ) return 0;
    }

    // rura na dzwiek od odbiornika
    char nazwa_rury_dzwieku[256];
    snprintf(nazwa_rury_dzwieku, sizeof(nazwa_rury_dzwieku), "\\\\.\\pipe\\chillicenzo_dzwiek_%s", id);
    if (z_dzwiekiem) {
        g_rura_dzwieku = CreateNamedPipeA(nazwa_rury_dzwieku, PIPE_ACCESS_INBOUND, PIPE_TYPE_BYTE | PIPE_WAIT, 1,
                                          1 << 16, 1 << 16, 0, NULL);
        if (g_rura_dzwieku == INVALID_HANDLE_VALUE) {
            zglos_blad("nie udalo sie utworzyc rury dzwieku");
            return 1;
        }
    }

    // --- odbiornik RTSP (serwer lokalny albo zewnetrzny strumien --rtsp-url) ---
    SECURITY_ATTRIBUTES sa = {sizeof(sa), NULL, TRUE};
    HANDLE czytaj_obraz = NULL, pisz_obraz = NULL;
    if (!CreatePipe(&czytaj_obraz, &pisz_obraz, &sa, bajty_klatki * 2)) return 1;
    SetHandleInformation(czytaj_obraz, HANDLE_FLAG_INHERIT, 0);

    char polecenie[4096];
    int n;
    if (rtsp_url) {
        // -timeout: strumien, ktory nic nie przysyla przez LIMIT_ZRODLA_S, konczy odbiornik
        // (inaczej broker czekalby do swojego limitu ciszy, 2 min)
        n = snprintf(polecenie, sizeof(polecenie),
                     "ffmpeg -hide_banner -loglevel error%s -rtsp_transport tcp -timeout %d",
                     opcja_dekodowania, LIMIT_ZRODLA_S * 1000000);
        if (dlugosc) n += snprintf(polecenie + n, sizeof(polecenie) - n, " -t %s", dlugosc);
        n += snprintf(polecenie + n, sizeof(polecenie) - n,
                      " -i \"%s\" -map 0:v:0 -vf scale=%d:%d -r %s -pix_fmt yuv420p -f rawvideo pipe:1",
                      rtsp_url, szer, wys, fps);
    } else {
        n = snprintf(polecenie, sizeof(polecenie),
                     "ffmpeg -hide_banner -loglevel error%s%s -rtsp_flags listen -i rtsp://127.0.0.1:%d/film "
                     "-map 0:v:0 -vf %sscale=%d:%d -r %s -pix_fmt yuv420p -f rawvideo pipe:1",
                     opcja_dekodowania, opcja_tempa, port, filtr_obrotu, szer, wys, fps);
    }
    if (z_dzwiekiem) {
        snprintf(polecenie + n, sizeof(polecenie) - n, " -map 0:a:0 -vn -ac 1 -ar 16000 -f s16le -y \"%s\"",
                 nazwa_rury_dzwieku);
    }
    PROCESS_INFORMATION odbiornik;
    if (!uruchom(polecenie, pisz_obraz, &odbiornik)) {
        zglos_blad("nie udalo sie uruchomic ffmpeg (odbiornik RTSP)");
        return 1;
    }
    CloseHandle(pisz_obraz);

    HANDLE watek = NULL;
    if (z_dzwiekiem) watek = CreateThread(NULL, 0, watek_dzwieku, NULL, 0, NULL);

    // --- nadajnik RTSP: plik -> strumien (pomijany przy zewnetrznym --rtsp-url) ---
    PROCESS_INFORMATION nadajnik = {0};
    if (!rtsp_url) {
        // odbiornik potrzebuje chwili na otwarcie portu, wiec probujemy kilka razy
        n = snprintf(polecenie, sizeof(polecenie), "ffmpeg -hide_banner -loglevel error -i \"%s\"", film);
        if (z_dzwiekiem && plik_mp3) {
            n += snprintf(polecenie + n, sizeof(polecenie) - n, " -i \"%s\" -map 0:v:0 -map 1:a:0", plik_mp3);
        } else if (z_dzwiekiem) {
            n += snprintf(polecenie + n, sizeof(polecenie) - n, " -map 0:v:0 -map 0:a:0");
        } else {
            n += snprintf(polecenie + n, sizeof(polecenie) - n, " -map 0:v:0");
        }
        if (dlugosc) n += snprintf(polecenie + n, sizeof(polecenie) - n, " -t %s", dlugosc);
        snprintf(polecenie + n, sizeof(polecenie) - n,
                 " -c:v copy -c:a aac -f rtsp -rtsp_transport tcp rtsp://127.0.0.1:%d/film", port);

        bool polaczony = false;
        for (int proba = 0; proba < 50 && !polaczony; ++proba) {
            Sleep(200);
            if (!uruchom(polecenie, NULL, &nadajnik)) break;
            // jak nadajnik od razu sie konczy, odbiornik jeszcze nie slucha
            if (WaitForSingleObject(nadajnik.hProcess, 300) == WAIT_TIMEOUT) {
                polaczony = true;
            } else {
                DWORD kod = 1;
                GetExitCodeProcess(nadajnik.hProcess, &kod);
                CloseHandle(nadajnik.hProcess);
                CloseHandle(nadajnik.hThread);
                memset(&nadajnik, 0, sizeof(nadajnik));
                if (kod == 0) {
                    // bardzo krotki film zdazyl sie wyslac w calosci
                    polaczony = true;
                }
            }
        }
        if (!polaczony) {
            TerminateProcess(odbiornik.hProcess, 1);
            zglos_blad("nie udalo sie wyslac filmu jako strumien RTSP");
            return 1;
        }
    }

    // zatrzymanie dziala od teraz (oba procesy ffmpeg juz sa)
    g_odbiornik = odbiornik;
    g_nadajnik = nadajnik;
    if (g_stop) CloseHandle(CreateThread(NULL, 0, watek_stopu, NULL, 0, NULL));

    // --- klatki ze strumienia do pamieci ---
    // odbiornik pisze surowe klatki jedna za druga, kazda ma dokladnie bajty_klatki bajtow;
    // czytamy je prosto do pamieci wspolnej (bez kopii posredniej) i zglaszamy brokerowi
    LARGE_INTEGER czestotliwosc;
    QueryPerformanceFrequency(&czestotliwosc);
    uint64_t klatki = 0;
    while (1) {
        LARGE_INTEGER t0, t1;
        QueryPerformanceCounter(&t0);
        uint32_t m = wez_miejsce();
        NaglowekMiejsca *nag = naglowek(g_pamiec, m);
        if (!czytaj_dokladnie(czytaj_obraz, obraz(g_pamiec, m), bajty_klatki)) {
            InterlockedExchange(&nag->stan, MIEJSCE_WOLNE);
            break;
        }
        nag->flagi = 0;
        nag->nr = klatki;
        nag->szerokosc = (uint32_t)szer;
        nag->wysokosc = (uint32_t)wys;
        nag->dlugosc_obrazu = bajty_klatki;
        nag->dlugosc_dzwieku = 0;
        nag->czas_wejscia_us = teraz_us();
        InterlockedExchange(&nag->stan, MIEJSCE_GOTOWE);
        QueryPerformanceCounter(&t1);

        Wiadomosc k = {0};
        k.rodzaj = WIAD_KLATKA;
        k.rola = ROLA_PRODUCENT;
        k.miejsce = m;
        k.nr = klatki;
        k.czas_us = (uint32_t)((t1.QuadPart - t0.QuadPart) * 1000000 / czestotliwosc.QuadPart);
        wyslij_wiadomosc(&k);
        klatki++;
    }
    CloseHandle(czytaj_obraz);

    DWORD kod_odbiornika = kod_wyjscia(&odbiornik);
    DWORD kod_nadajnika = (!rtsp_url && nadajnik.hProcess) ? kod_wyjscia(&nadajnik) : 0;
    if (watek) {
        WaitForSingleObject(watek, INFINITE);
        CloseHandle(watek);
    }
    bool zatrzymany = InterlockedCompareExchange(&g_zatrzymany, 0, 0) != 0;
    // zewnetrzny strumien, ktory skonczyl sie sam po co najmniej jednej klatce: koniec zrodla, nie blad
    // (zamkniete polaczenie ffmpeg konczy kodem 0, zawieszone po -timeout kodem bledu; bez --dlugosc
    // strumien nie ma wlasnego konca, wiec kazdy koniec bez zatrzymania znaczy, ze zrodlo przestalo nadawac)
    bool przerwane = !zatrzymany && rtsp_url && klatki > 0 && (kod_odbiornika != 0 || !dlugosc);
    if (klatki == 0) {
        zglos_blad(zatrzymany ? "zatrzymano przed pierwsza klatka" : "strumien RTSP nie przyslal zadnej klatki");
        return 1;
    }
    if (!zatrzymany && !przerwane && (kod_odbiornika != 0 || kod_nadajnika != 0)) {
        char opis[160];
        snprintf(opis, sizeof(opis), "strumien RTSP sie nie udal (odbiornik %lu, nadajnik %lu, klatki %llu)",
                 kod_odbiornika, kod_nadajnika, (unsigned long long)klatki);
        zglos_blad(opis);
        return 1;
    }
    if (przerwane) fprintf(stderr, "[producent] strumien RTSP przestal nadawac po %llu klatkach\n",
                           (unsigned long long)klatki);

    Wiadomosc koniec = {0};
    koniec.rodzaj = WIAD_KONIEC_ZRODLA;
    koniec.rola = ROLA_PRODUCENT;
    koniec.flagi = (zatrzymany ? FLAGA_ZATRZYMANO : 0) | (przerwane ? FLAGA_ZRODLO_PRZERWANE : 0);
    koniec.dodatkowe1 = (uint32_t)klatki;
    koniec.dodatkowe2 = (uint32_t)g_kawalki;
    wyslij_wiadomosc(&koniec);

    // zostajemy do WIAD_ZAMKNIJ: gdybysmy wyszli wczesniej, broker uznalby zamkniecie rury za awarie
    while (odbierz(g_rura, &w)) {
        if (w.rodzaj == WIAD_ZAMKNIJ) break;
    }
    return 0;
}
