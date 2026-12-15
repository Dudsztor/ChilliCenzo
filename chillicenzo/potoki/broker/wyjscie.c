// wyjscie: dopisuje gotowe (ocenzurowane) klatki do kodera ffmpeg
// osobny proces, zeby wolny koder wstrzymywal tylko zapis, a nie brokera i reszte potoku
// klatki przychodza od brokera juz po kolei, a my piszemy je surowo (yuv420p) na stdout,
// skad czyta je ffmpeg uruchomiony przez aplikacje (patrz uruchom.py)
// w WIAD_ZROBIONE (dodatkowe1) odsylamy, ile ms klatka byla w potoku (do pomiaru opoznienia)
//
// wyjscie.exe --id ID

#include "protokol.h"

int main(int argc, char **argv) {
    const char *id = argument(argc, argv, "--id", "test");
    char nazwa[256], rura_nazwa[256];
    nazwa_pamieci(nazwa, sizeof(nazwa), id);
    nazwa_rury(rura_nazwa, sizeof(rura_nazwa), id);
    HANDLE mapa;
    uint8_t *pamiec = otworz_pamiec(nazwa, &mapa);
    if (!pamiec) return 1;
    HANDLE rura = polacz_z_brokerem(rura_nazwa);
    if (rura == INVALID_HANDLE_VALUE) return 1;
    HANDLE stdout_ = GetStdHandle(STD_OUTPUT_HANDLE);

    LARGE_INTEGER czestotliwosc;
    QueryPerformanceFrequency(&czestotliwosc);

    Wiadomosc w = {0};
    w.rodzaj = WIAD_REJESTRACJA;
    w.rola = ROLA_WYJSCIE;
    wyslij(rura, &w);

    while (odbierz(rura, &w)) {
        if (w.rodzaj == WIAD_ZAMKNIJ) break;

        if (w.rodzaj == WIAD_DOKONCZ) {
            // koniec klatek: zamykamy stdout, ffmpeg konczy plik
            if (stdout_ != INVALID_HANDLE_VALUE) {
                CloseHandle(stdout_);
                stdout_ = INVALID_HANDLE_VALUE;
            }
            Wiadomosc d = {0};
            d.rodzaj = WIAD_DOKONCZONE;
            d.rola = ROLA_WYJSCIE;
            wyslij(rura, &d);
            continue;
        }
        if (w.rodzaj != WIAD_ZAPISZ || w.miejsce >= LICZBA_MIEJSC) continue;

        LARGE_INTEGER t0, t1;
        QueryPerformanceCounter(&t0);
        NaglowekMiejsca *n = naglowek(pamiec, w.miejsce);
        uint8_t *dane = obraz(pamiec, w.miejsce);
        // WriteFile moze zapisac mniej, niz prosimy (rura do kodera ma ograniczony bufor), stad petla
        uint32_t razem = 0;
        while (razem < n->dlugosc_obrazu) {
            DWORD zapisane = 0;
            if (!WriteFile(stdout_, dane + razem, n->dlugosc_obrazu - razem, &zapisane, NULL) || zapisane == 0) {
                // koder sie wywalil
                fprintf(stderr, "[wyjscie] nie udalo sie zapisac klatki do ffmpeg\n");
                Wiadomosc b = {0};
                b.rodzaj = WIAD_BLAD;
                b.rola = ROLA_WYJSCIE;
                wyslij(rura, &b);
                return 1;
            }
            razem += zapisane;
        }
        QueryPerformanceCounter(&t1);
        // opoznienie obrazu w potoku: od odebrania klatki przez producenta do oddania jej koderowi (ms)
        uint64_t wiek_us = n->czas_wejscia_us ? teraz_us() - n->czas_wejscia_us : 0;

        Wiadomosc zrobione = {0};
        zrobione.rodzaj = WIAD_ZROBIONE;
        zrobione.rola = ROLA_WYJSCIE;
        zrobione.miejsce = w.miejsce;
        zrobione.nr = w.nr;
        zrobione.czas_us = (uint32_t)((t1.QuadPart - t0.QuadPart) * 1000000 / czestotliwosc.QuadPart);
        zrobione.dodatkowe1 = (uint32_t)(wiek_us / 1000 > 0xFFFFFFFFull ? 0xFFFFFFFFull : wiek_us / 1000);
        if (!wyslij(rura, &zrobione)) break;
    }
    return 0;
}
