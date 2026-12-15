# dodatkowe reguly szukania danych osobowych w slowach z Whispera
# model zespolu (pii_detector.py) szuka "czystych" zapisow, np. dokladnie 9 cyfr telefonu,
# a Whisper czesto zapisuje liczby po swojemu: "5 .01 .99 .78", "627 800 27 35 7?", "9 .08"
# i myli slowa: "pestel" zamiast "PESEL", "posztowego" zamiast "pocztowego"

import re

# liczby z co najmniej tyloma cyframi wyciszamy zawsze (telefon, PESEL, NIP, konto)
MIN_CYFR = 5
# ile slow przed liczba szukamy podpowiedzi
ZASIEG_PODPOWIEDZI = 6
# najwieksza przerwa miedzy kawalkami jednej liczby (sekundy)
MAKS_PRZERWA = 1.5

# poczatki slow, po ktorych nawet krotka liczba to dane osobowe (z czestymi pomylkami Whispera)
PODPOWIEDZI_LICZB = [
    "pesel", "pestel", "pezel", "telefon", "numer", "nr", "komork", "kod", "pocztow", "posztow",
    "nip", "regon", "kont", "dowod", "dowód", "legitymac", "mieszkam", "ulic", "mieszkani",
]
# po tych slowach zaraz za liczba jest zwykle miasto albo ulica, wiec wyciszamy jeszcze jedno slowo
PODPOWIEDZI_MIEJSCA = ["kod", "pocztow", "posztow", "mieszkam", "ulic"]
# po tych zwrotach jest imie i nazwisko
ZWROTY_IMIENIA = [["nazywam", "się"], ["mam", "na", "imię"], ["nazywa", "się"]]
# kawalki slow, ktore wygladaja na adres e-mail
KAWALKI_MAILA = ["@", "małp", "maup", "gmail", "onet", "interia", "wp.pl", ".com", ".pl"]


# slowo bez znakow interpunkcyjnych, malymi literami
def oczysc(slowo):
    return slowo.strip().strip(".,?!…:;\"'-").lower()


# liczby mowione slowami: Whisper czesto zapisuje numer tak, jak go slyszy ("sześć siedem dwadzieścia")
# jednosci tylko cale slowa (zeby "osiedle" nie bylo osiem), reszta po poczatku slowa, bo Whisper je przekreca
# ("dwadześć" zamiast "dwadzieścia")
LICZBY_JEDNOSCI = {"zero", "jeden", "jedna", "jedno", "dwa", "dwie", "trzy", "cztery", "pięć", "sześć", "siedem",
                   "osiem", "dziewięć"}
POCZATKI_DZIESIATEK = ["dziesię", "jedenaś", "dwanaś", "trzynaś", "czternaś", "piętnaś", "szesnaś", "siedemnaś",
                       "osiemnaś", "dziewiętnaś", "dwadz", "trzydz", "czterdz", "pięćdz", "sześćdz", "siedemdz",
                       "osiemdz", "dziewięćdz"]
LICZBY_SETEK = {"sto", "dwieście", "trzysta", "czterysta", "pięćset", "sześćset", "siedemset", "osiemset",
                "dziewięćset"}
# tyle liczb mowionych slowami jedna po drugiej to juz numer (np. "dwa siedem jeden"), nawet bez podpowiedzi
MIN_LICZB_SLOWAMI = 3


# ile cyfr ma liczba zapisana slowem (0 = to nie liczba slowami)
def cyfry_slowne(slowo):
    tekst = oczysc(slowo)
    if tekst in LICZBY_JEDNOSCI:
        return 1
    if tekst in LICZBY_SETEK:
        return 3
    if any(tekst.startswith(poczatek) for poczatek in POCZATKI_DZIESIATEK):
        return 2
    return 0


# ile cyfr ma slowo: cyfry zapisane cyframi albo liczba slowami
def ile_cyfr(slowo):
    cyfry = len(re.findall(r"\d", slowo))
    return cyfry if cyfry else cyfry_slowne(slowo)


# czy w kilku slowach przed pozycja jest ktores z podpowiedzi
def jest_podpowiedz(slowa, pozycja, podpowiedzi):
    for slowo in slowa[max(0, pozycja - ZASIEG_PODPOWIEDZI):pozycja]:
        tekst = oczysc(slowo.word)
        for podpowiedz in podpowiedzi:
            if tekst.startswith(podpowiedz):
                return True
    return False


def przedzial(rodzaj, slowa, od, do):
    # od i do to numery slow (do wlacznie)
    return {
        "entity_type": rodzaj,
        "text": " ".join(s.word.strip() for s in slowa[od:do + 1]),
        "start_sec": slowa[od].start,
        "end_sec": slowa[do].end,
        "censor": True,
    }


# liczby: sklejamy kawalki stojace obok siebie ("627 800 27 35") w jedna liczbe
def znajdz_liczby(slowa):
    wynik = []
    i = 0
    while i < len(slowa):
        if ile_cyfr(slowa[i].word) == 0:
            i += 1
            continue
        koniec = i
        while (koniec + 1 < len(slowa) and ile_cyfr(slowa[koniec + 1].word) > 0
               and slowa[koniec + 1].start - slowa[koniec].end <= MAKS_PRZERWA):
            koniec += 1

        cyfry = sum(ile_cyfr(s.word) for s in slowa[i:koniec + 1])
        # kilka liczb jedna po drugiej (cyframi albo slowami) to dyktowany numer
        kawalki = koniec - i + 1
        if cyfry >= MIN_CYFR or kawalki >= MIN_LICZB_SLOWAMI or jest_podpowiedz(slowa, i, PODPOWIEDZI_LICZB):
            do = koniec
            # kod pocztowy albo numer domu -> zaraz za nim nazwa miasta/ulicy
            if jest_podpowiedz(slowa, i, PODPOWIEDZI_MIEJSCA) and do + 1 < len(slowa):
                do += 1
            wynik.append(przedzial("NUMER", slowa, i, do))
        i = koniec + 1
    return wynik


# adres e-mail: wyciszamy slowo z "malpa"/".com" i po dwa slowa z kazdej strony (nazwa uzytkownika)
def znajdz_maile(slowa):
    wynik = []
    for i, slowo in enumerate(slowa):
        tekst = slowo.word.strip().lower()
        # ".m", ".maupargmail" - Whisper zapisuje kawalki maila z kropka na poczatku
        wyglada_na_mail = re.match(r"^\.[a-ząęółśżźćń]", tekst) is not None
        for kawalek in KAWALKI_MAILA:
            if kawalek in tekst:
                wyglada_na_mail = True
        if wyglada_na_mail:
            wynik.append(przedzial("EMAIL", slowa, max(0, i - 2), min(len(slowa) - 1, i + 2)))
    return wynik


# imie i nazwisko po "nazywam sie", na wypadek gdyby spaCy ich nie rozpoznal
def znajdz_imiona(slowa):
    wynik = []
    for i in range(len(slowa)):
        for zwrot in ZWROTY_IMIENIA:
            kawalek = [oczysc(s.word) for s in slowa[i:i + len(zwrot)]]
            if kawalek != zwrot:
                continue
            # bierzemy do dwoch kolejnych slow (imie, nazwisko)
            od = i + len(zwrot)
            do = min(len(slowa) - 1, od + 1)
            if od < len(slowa):
                wynik.append(przedzial("PERSON", slowa, od, do))
    return wynik


# wszystkie dodatkowe reguly naraz
def dodatkowe_dane_osobowe(slowa):
    return znajdz_liczby(slowa) + znajdz_maile(slowa) + znajdz_imiona(slowa)
