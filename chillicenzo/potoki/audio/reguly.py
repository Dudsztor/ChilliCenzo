# dodatkowe reguly szukania danych osobowych w slowach z Whispera
# model zespolu (pii_detector.py) szuka "czystych" zapisow, np. dokladnie 9 cyfr telefonu,
# a Whisper czesto zapisuje liczby po swojemu: "5 .01 .99 .78", "627 800 27 35 7?", "9 .08"
# i myli slowa: "pestel" zamiast "PESEL", "posztowego" zamiast "pocztowego"
#
# mowa moze byc po polsku albo po angielsku (jezyk kawalka wybiera Whisper); podpowiedzi, zwroty i kawalki
# maili obu jezykow sprawdzamy zawsze, bo sie nie myla, a zle rozpoznany jezyk nie moze zostawic numeru
# od jezyka zaleza tylko angielskie liczby slowami: "one" i "ten" to po polsku zwykle slowa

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
    "nip", "regon", "kont", "dowod", "dowód", "legitymac", "mieszkam", "ulic", "mieszkani", "urodz",
    # po angielsku
    "phone", "number", "mobile", "cell", "zip", "postcode", "postal", "code", "account", "passport",
    "ssn", "social", "licen", "address", "live", "apartment", "flat", "born", "birth",
]
# podpowiedz bywa tez zaraz ZA liczba ("33-300 to moj kod pocztowy"); szukamy kawalka w srodku slowa,
# bo Whisper skleja i przekreca ("katpocztowa")
# ("poczt", "paczt", "poszt": Whisper zapisal "kod pocztowy" jako "katpocztowa" i "katpacztawy")
PODPOWIEDZI_ZA_LICZBA = ["poczt", "paczt", "poszt", "pesel", "telefon", "postcode", "zip"]
ZASIEG_ZA_LICZBA = 4
# po tych slowach ktos dyktuje numer; Whisper gubi poczatek dyktowania (zwlaszcza gdy mowia dwie osoby naraz)
# i podaje zly czas pierwszej cyfry, wiec wyciszamy tez wszystko od takiego slowa do liczby,
# jesli sa blisko siebie (sekundy)
PODPOWIEDZI_DYKTOWANIA = ["pesel", "pestel", "pezel", "telefon", "numer", "nr", "komork", "nip", "regon", "dowod",
                          "dowód", "phone", "number", "mobile", "passport", "ssn"]
MAKS_OD_PODPOWIEDZI = 2.5
# dzwiek rozpoznajemy kawalkami: liczba na samym poczatku albo koncu kawalka jest zwykle ucieta
# (reszte cyfr Whisper zgubil albo zapisal w sasiednim kawalku), wiec wyciszamy o tyle sekund wiecej
ZAPAS_NA_BRZEGU = 1.0
# nazwy miesiecy (cale slowa): liczba obok takiego slowa to data, np. data urodzenia
MIESIACE = {
    "stycznia", "styczeń", "lutego", "luty", "marca", "marzec", "kwietnia", "kwiecień", "maja", "maj",
    "czerwca", "czerwiec", "lipca", "lipiec", "sierpnia", "sierpień", "września", "wrzesień",
    "października", "październik", "listopada", "listopad", "grudnia", "grudzień",
    "january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
    "november", "december",
}
# slowa, ktore moga stac w srodku daty ("14 maja 1984 roku", "the 14th of May")
SLOWA_DATY = {"roku", "r", "of", "the"}
# po tych slowach zaraz za liczba jest zwykle miasto albo ulica, wiec wyciszamy jeszcze jedno slowo
PODPOWIEDZI_MIEJSCA = ["kod", "pocztow", "posztow", "mieszkam", "ulic", "zip", "postcode", "postal", "live", "address"]
# po tych zwrotach jest imie i nazwisko
ZWROTY_IMIENIA = [["nazywam", "się"], ["mam", "na", "imię"], ["nazywa", "się"],
                  ["my", "name", "is"], ["my", "name's"], ["his", "name", "is"], ["her", "name", "is"],
                  ["i", "am", "called"], ["i'm", "called"]]
# kawalki slow, ktore wygladaja na adres e-mail
KAWALKI_MAILA = ["@", "małp", "maup", "gmail", "onet", "interia", "wp.pl", ".com", ".pl",
                 "yahoo", "outlook", "hotmail", ".org", ".net", ".co.uk"]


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

# angielskie liczby slowami i ile maja cyfr ("oh" = zero w dyktowanym numerze)
LICZBY_EN = {
    "zero": 1, "oh": 1, "one": 1, "two": 1, "three": 1, "four": 1, "five": 1, "six": 1, "seven": 1, "eight": 1,
    "nine": 1, "ten": 2, "eleven": 2, "twelve": 2, "thirteen": 2, "fourteen": 2, "fifteen": 2, "sixteen": 2,
    "seventeen": 2, "eighteen": 2, "nineteen": 2, "twenty": 2, "thirty": 2, "forty": 2, "fifty": 2, "sixty": 2,
    "seventy": 2, "eighty": 2, "ninety": 2, "hundred": 2,
}


# ile cyfr ma liczba zapisana slowem (0 = to nie liczba slowami)
# jezyk "en" dodaje liczby angielskie, tez z lacznikiem ("twenty-one"); polskie sprawdzamy zawsze
def cyfry_slowne(slowo, jezyk="pl"):
    tekst = oczysc(slowo)
    if jezyk == "en":
        czesci = tekst.split("-")
        if all(czesc in LICZBY_EN for czesc in czesci):
            return sum(LICZBY_EN[czesc] for czesc in czesci)
    if tekst in LICZBY_JEDNOSCI:
        return 1
    if tekst in LICZBY_SETEK:
        return 3
    if any(tekst.startswith(poczatek) for poczatek in POCZATKI_DZIESIATEK):
        return 2
    return 0


# ile cyfr ma slowo: cyfry zapisane cyframi albo liczba slowami
def ile_cyfr(slowo, jezyk="pl"):
    cyfry = len(re.findall(r"\d", slowo))
    return cyfry if cyfry else cyfry_slowne(slowo, jezyk)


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
# kawalek = slowa pochodza z jednego kawalka dzwieku (rozpoznawanie strumieniowe), a nie z calego nagrania
def znajdz_liczby(slowa, jezyk="pl", kawalek=False):
    wynik = []
    i = 0
    while i < len(slowa):
        if ile_cyfr(slowa[i].word, jezyk) == 0:
            i += 1
            continue
        koniec = i
        while (koniec + 1 < len(slowa) and ile_cyfr(slowa[koniec + 1].word, jezyk) > 0
               and slowa[koniec + 1].start - slowa[koniec].end <= MAKS_PRZERWA):
            koniec += 1

        cyfry = sum(ile_cyfr(s.word, jezyk) for s in slowa[i:koniec + 1])
        # kilka liczb jedna po drugiej (cyframi albo slowami) to dyktowany numer
        kawalki = koniec - i + 1
        if (cyfry >= MIN_CYFR or kawalki >= MIN_LICZB_SLOWAMI or jest_podpowiedz(slowa, i, PODPOWIEDZI_LICZB)
                or podpowiedz_za(slowa, koniec) is not None or poczatek_dyktowania(slowa, i) is not None):
            do = koniec
            # "33-300 to moj kod pocztowy": wyciszamy az do slowa-podpowiedzi, bo koniec numeru
            # Whisper czesto wciska w czas nastepnych slow
            za = podpowiedz_za(slowa, koniec)
            if za is not None:
                do = za - 1
            od = i
            # seria dokumentu przed numerem ("ABC 123456"): kilka wielkich liter
            if od > 0 and re.fullmatch(r"[A-ZĄĆĘŁŃÓŚŻŹ]{2,4}", slowa[od - 1].word.strip().strip(".,-")):
                od -= 1
            poczatek = poczatek_dyktowania(slowa, od)
            # kod pocztowy albo numer domu -> zaraz za nim nazwa miasta/ulicy
            if jest_podpowiedz(slowa, i, PODPOWIEDZI_MIEJSCA) and do + 1 < len(slowa):
                do += 1
            numer = przedzial("NUMER", slowa, od, do)
            if poczatek is not None:
                numer["start_sec"] = min(numer["start_sec"], poczatek)
            if kawalek and od == 0:
                numer["start_sec"] = max(0.0, numer["start_sec"] - ZAPAS_NA_BRZEGU)
            if kawalek and do == len(slowa) - 1:
                numer["end_sec"] += ZAPAS_NA_BRZEGU
            wynik.append(numer)
        i = koniec + 1
    return wynik


# numer slowa-podpowiedzi stojacego zaraz za liczba (slowo numer `koniec`), np. "... to moj kod pocztowy"
# None = nie ma takiego slowa
def podpowiedz_za(slowa, koniec):
    for k in range(koniec + 1, min(len(slowa), koniec + 1 + ZASIEG_ZA_LICZBA)):
        tekst = oczysc(slowa[k].word)
        if any(podpowiedz in tekst for podpowiedz in PODPOWIEDZI_ZA_LICZBA):
            return k
    return None


# od kiedy wyciszac numer, przed ktorym ktos powiedzial "numer", "telefon", "PESEL"...
# zwraca koniec najblizszego takiego slowa (sekundy) albo None, gdy go nie ma albo jest za daleko
def poczatek_dyktowania(slowa, pozycja):
    for j in range(pozycja - 1, -1, -1):
        if slowa[pozycja].start - slowa[j].end > MAKS_OD_PODPOWIEDZI:
            return None
        tekst = oczysc(slowa[j].word)
        if any(tekst.startswith(podpowiedz) for podpowiedz in PODPOWIEDZI_DYKTOWANIA):
            # slowo stojace tuz przed liczba wyciszamy cale, bo pierwsza cyfra czesto wypada jeszcze w jego czasie
            return slowa[j].start if slowa[pozycja].start - slowa[j].end < 0.5 else slowa[j].end
    return None


# daty: "14 maja 1984 roku", "May 14th, 1984" - liczba obok nazwy miesiaca, razem z rokiem
def znajdz_daty(slowa, jezyk="pl"):
    wynik = []

    def liczba(k):
        return 0 <= k < len(slowa) and ile_cyfr(slowa[k].word, jezyk) > 0

    def wypelniacz(k):
        return 0 <= k < len(slowa) and oczysc(slowa[k].word) in SLOWA_DATY

    for i, slowo in enumerate(slowa):
        if oczysc(slowo.word) not in MIESIACE:
            continue
        od = i
        while liczba(od - 1) or (wypelniacz(od - 1) and liczba(od - 2)):
            od -= 1
        do = i
        while liczba(do + 1) or (wypelniacz(do + 1) and liczba(do + 2)):
            do += 1
        if od == i and do == i:
            continue  # sama nazwa miesiaca to jeszcze nie data
        if wypelniacz(do + 1):
            do += 1
        data = przedzial("DATA", slowa, od, do)
        # poczatek liczby Whisper czesto wciska jeszcze w przerwe po poprzednim slowie ("urodzilem sie cz[ternastego]")
        if od > 0 and slowa[od].start - slowa[od - 1].end <= MAKS_PRZERWA:
            data["start_sec"] = slowa[od - 1].end
        wynik.append(data)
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


# imie i nazwisko po "nazywam sie" / "my name is", na wypadek gdyby spaCy ich nie rozpoznal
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
                imie = przedzial("PERSON", slowa, od, do)
                # imie czesto zaczyna sie jeszcze w czasie ostatniego slowa zwrotu, wiec wyciszamy je razem z nim
                imie["start_sec"] = slowa[od - 1].start
                wynik.append(imie)
    return wynik


# wszystkie dodatkowe reguly naraz; jezyk = jezyk mowy w tych slowach ("pl" albo "en")
def dodatkowe_dane_osobowe(slowa, jezyk="pl", kawalek=False):
    return znajdz_liczby(slowa, jezyk, kawalek) + znajdz_daty(slowa, jezyk) + znajdz_maile(slowa) + znajdz_imiona(slowa)
