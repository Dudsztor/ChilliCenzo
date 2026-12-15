// cenzor: pikselizuje ramki (twarze i tekst) w klatce yuv420p prosto w pamieci wspolnej
// kazda kratka dostaje srednia jasnosc i kolor ze swojego pola, wiec z kratek nie da sie odtworzyc szczegolow
// (twarzy ani liter); wielkosc kratki przychodzi razem z ramka (liczy ja proces twarzy albo tekstu)
// pracujemy od razu na yuv420p, bez zamiany na RGB i z powrotem: to najszybsze i nic nie tracimy
// kilka cenzorow moze pracowac naraz, kazdy na innej klatce
//
// cenzor.exe --id ID

#include "protokol.h"

#include <stdlib.h>

// pikselizacja prostokata (x0, y0)-(x1, y1) na jednej plaszczyznie obrazu (Y, U albo V):
// dzielimy go na kratki i kazda kratke wypelniamy srednia z jej pikseli
static void pikselizuj(uint8_t *plaszczyzna, uint32_t szer_pl, uint32_t wys_pl, uint32_t x0, uint32_t y0,
                       uint32_t x1, uint32_t y1, uint32_t kratka) {
    if (kratka < 1) kratka = 1;
    if (x1 > szer_pl) x1 = szer_pl;
    if (y1 > wys_pl) y1 = wys_pl;
    if (x0 >= x1 || y0 >= y1) return;
    for (uint32_t ky = y0; ky < y1; ky += kratka) {
        uint32_t kh = (ky + kratka <= y1) ? kratka : (y1 - ky);
        for (uint32_t kx = x0; kx < x1; kx += kratka) {
            uint32_t kw = (kx + kratka <= x1) ? kratka : (x1 - kx);
            uint32_t suma = 0;
            for (uint32_t y = ky; y < ky + kh; ++y) {
                const uint8_t *wiersz = plaszczyzna + (size_t)y * szer_pl + kx;
                for (uint32_t x = 0; x < kw; ++x) suma += wiersz[x];
            }
            uint8_t srednia = (uint8_t)(suma / (kw * kh));
            for (uint32_t y = ky; y < ky + kh; ++y) {
                memset(plaszczyzna + (size_t)y * szer_pl + kx, srednia, kw);
            }
        }
    }
}

// jedna ramka na wszystkich trzech plaszczyznach; w yuv420p kolor (U i V) ma dwa razy mniejsza rozdzielczosc
// niz jasnosc (Y), wiec wspolrzedne i kratke dla U i V dzielimy przez 2
static void zamaz(uint8_t *dane, uint32_t szer, uint32_t wys, uint32_t x0, uint32_t y0, uint32_t x1, uint32_t y1,
                  uint32_t kratka) {
    uint32_t szer_uv = szer / 2, wys_uv = wys / 2;
    uint8_t *y = dane;
    uint8_t *u = dane + (size_t)szer * wys;
    uint8_t *v = u + (size_t)szer_uv * wys_uv;
    uint32_t kratka_uv = kratka / 2 ? kratka / 2 : 1;
    pikselizuj(y, szer, wys, x0, y0, x1, y1, kratka);
    pikselizuj(u, szer_uv, wys_uv, x0 / 2, y0 / 2, (x1 + 1) / 2, (y1 + 1) / 2, kratka_uv);
    pikselizuj(v, szer_uv, wys_uv, x0 / 2, y0 / 2, (x1 + 1) / 2, (y1 + 1) / 2, kratka_uv);
}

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

    LARGE_INTEGER czestotliwosc;
    QueryPerformanceFrequency(&czestotliwosc);

    Wiadomosc w = {0};
    w.rodzaj = WIAD_REJESTRACJA;
    w.rola = ROLA_CENZOR;
    wyslij(rura, &w);

    while (odbierz(rura, &w)) {
        if (w.rodzaj == WIAD_ZAMKNIJ) break;
        if (w.rodzaj != WIAD_CENZURUJ || w.miejsce >= LICZBA_MIEJSC) continue;

        LARGE_INTEGER t0, t1;
        QueryPerformanceCounter(&t0);
        NaglowekMiejsca *n = naglowek(pamiec, w.miejsce);
        uint8_t *dane = obraz(pamiec, w.miejsce);
        uint32_t szer = n->szerokosc, wys = n->wysokosc;

        if (w.flagi & FLAGA_CALA_KLATKA) {
            // za duzo ramek: cala klatka w duzych kratkach
            zamaz(dane, szer, wys, 0, 0, szer, wys, wys / 12 ? wys / 12 : 1);
        } else {
            for (uint32_t i = 0; i < w.ile_ramek && i < MAKS_RAMEK; ++i) {
                Ramka *r = &w.ramki[i];
                // zapas dookola ramki (tekst ma go troche, zeby nie zostaly brzegi liter)
                uint32_t x0 = r->x > r->zapas ? r->x - r->zapas : 0;
                uint32_t y0 = r->y > r->zapas ? r->y - r->zapas : 0;
                uint32_t x1 = (uint32_t)r->x + r->szer + r->zapas;
                uint32_t y1 = (uint32_t)r->y + r->wys + r->zapas;
                zamaz(dane, szer, wys, x0, y0, x1, y1, r->kratka);
            }
        }
        QueryPerformanceCounter(&t1);

        Wiadomosc zrobione = {0};
        zrobione.rodzaj = WIAD_ZROBIONE;
        zrobione.rola = ROLA_CENZOR;
        zrobione.miejsce = w.miejsce;
        zrobione.nr = w.nr;
        zrobione.czas_us = (uint32_t)((t1.QuadPart - t0.QuadPart) * 1000000 / czestotliwosc.QuadPart);
        if (!wyslij(rura, &zrobione)) break;
    }
    return 0;
}
