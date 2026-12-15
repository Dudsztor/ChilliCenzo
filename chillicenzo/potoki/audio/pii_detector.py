"""
pii_detector.py
Warstwa detekcji danych wrażliwych (PII) w transkrypcie mowy.
Działa na liście tokenów słów z timestampami (output Faster-Whisper).
Nie zależy od silnika transkrypcji: dostaje gotowe słowa, więc działa tak samo z Faster-Whisper i whisper.cpp.
"""
from __future__ import annotations

import re
import logging
from dataclasses import dataclass
from typing import NamedTuple

logger = logging.getLogger(__name__)


# ── Typy danych ───────────────────────────────────────────────────────────────

class WordToken(NamedTuple):
    """Pojedyncze słowo z timestampem — format wyjściowy Faster-Whisper."""
    word: str
    start: float  # sekundy od początku całego strumienia
    end: float


@dataclass
class PIISpan:
    """Wykryty przedział PII z typem encji i oryginalnym tekstem."""
    entity_type: str   # np. "PERSON", "PHONE", "PESEL", "ADDRESS", "NIP", "REGON"
    text: str
    start_sec: float
    end_sec: float
    censor: bool = True

    def to_dict(self) -> dict:
        return {
            "entity_type": self.entity_type,
            "text": self.text,
            "start_sec": round(self.start_sec, 4),
            "end_sec": round(self.end_sec, 4),
            "censor": self.censor,
        }


# ── Wzorce regex dla polskich PII ─────────────────────────────────────────────

# Numery telefonów PL (z +48, 00 48, lub bez prefiksu; rozdzielone spacją/myślnikiem lub nie)
_RE_PHONE = re.compile(
    r"(?<!\d)"                                   # nie poprzedzone cyfrą
    r"(?:(?:\+|00)\s?48\s?)?"                    # opcjonalny prefiks +48 / 0048
    r"(?:\d{3}[\s\-]?\d{3}[\s\-]?\d{3}"         # 9 cyfr w grupach 3-3-3 (np. 723 456 891 lub 723456891)
    r"|\d{2}[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2})"  # lub 2-3-2-2 (stacjonarne)
    r"(?!\d)"
)

# PESEL: 11 cyfr ciągiem lub rozdzielone (np. 7604-2308-519 lub 76042308519)
_RE_PESEL = re.compile(
    r"(?<!\d)"
    r"(?:\d{11}|\d{4}[\s\-]?\d{4}[\s\-]?\d{3}|\d{2}[\s\-]?\d{2}[\s\-]?\d{2}[\s\-]?\d{5})"
    r"(?!\d)"
)

# NIP: 10 cyfr (z myślnikami 3-3-2-2, 3-2-2-3 lub ciągłe 10 cyfr)
_RE_NIP = re.compile(
    r"(?<!\d)"
    r"(?:\d{3}[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}|\d{3}[\s\-]?\d{2}[\s\-]?\d{2}[\s\-]?\d{3}|\d{10})"
    r"(?!\d)"
)

# REGON: 14 cyfr lub 9 cyfr (przy 9 cyfrach wymagany kontekst słowa 'regon', by nie mylić z telefonem)
_RE_REGON = re.compile(
    r"(?<!\d)(?:\d{14}|(?:\bregon(?:u)?\b[\s:]{1,3})\d{9})(?!\d)",
    re.IGNORECASE,
)

# Kod pocztowy: XX-XXX lub w kontekście 'kod pocztowy XXXXX'
_RE_POSTAL = re.compile(
    r"(?<!\d)\b\d{2}-\d{3}\b(?!\d)|"
    r"(?:kod(?:u)?\s+pocztow(?:y|ego|ym)?\s+)\b\d{2}[\s\-]?\d{3}\b",
    re.IGNORECASE,
)

# Adres: ulica/aleja/plac/osiedle (w tym odmienione: ulicy, alei, placu) + nazwa + ew. numer domu
_RE_ADDRESS_NR = re.compile(
    r"\b(?:ulica|ulicy|ulicę|ulicą|ul\.|aleja|alei|aleję|al\.|plac|placu|pl\.|osiedle|osiedlu|os\.)\s+"
    r"[A-ZŻŹĆĄŚĘŁÓŃ][a-ząęółśżźćń]*(?:\s+[A-ZŻŹĆĄŚĘŁÓŃ][a-ząęółśżźćń]*)?"
    r"(?:\s+(?:nr|numer)?\s*\d+[a-zA-Z]?(?:/\d+)?)?",
    re.IGNORECASE,
)

# Adres po angielsku: numer domu + nazwa + rodzaj ulicy (np. "12 Baker Street", "5 Park Ave.")
_RE_ADDRESS_EN = re.compile(
    r"\b\d+[a-zA-Z]?\s+(?:[A-Za-z][A-Za-z'.]*\s+){1,3}"
    r"(?:street|st|road|rd|avenue|ave|lane|ln|drive|dr|boulevard|blvd|square|sq|court|ct|place|pl|way|"
    r"close|crescent|terrace|highway)\b\.?",
    re.IGNORECASE,
)

# Brytyjski kod pocztowy (np. "SW1A 1AA"); amerykański to 5 cyfr, a takie liczby wycisza reguly.py
_RE_POSTAL_EN = re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2}\b")


# ── Główna klasa ───────────────────────────────────────────────────────────────

# Języki mowy, które rozpoznajemy, i model spaCy dla każdego z nich
SPACY_MODELS = {"pl": "pl_core_news_lg", "en": "en_core_web_md"}

# Domyślne typy PII — wszystkie włączone
DEFAULT_PII_TYPES = {"PERSON", "PHONE", "PESEL", "NIP", "REGON", "ADDRESS"}


class PIIDetector:
    """
    Wykrywa dane wrażliwe w liście WordToken (z timestampami).

    Strategia:
    1. Złącza listę słów w jeden tekst z mapowaniem pozycji znakowej → timestamp.
    2. Uruchamia spaCy NER na tekście → wyciąga encje PERSON, GPE, LOC.
    3. Uruchamia wzorce regex → PHONE, PESEL, NIP, REGON, ADDRESS.
       Wzorce (polskie i angielskie) idą zawsze, niezależnie od języka: źle rozpoznany język
       nie może sprawić, że numer albo adres zostanie w nagraniu. Od języka zależy tylko model spaCy.
    4. Mapuje pozycje znakowe z powrotem na czas (start_sec / end_sec).
    """

    def __init__(
        self,
        pii_types: set[str] | None = None,
        language: str = "pl",
        spacy_model: str = "pl_core_news_lg",
        padding_sec: float = 0.05,
    ):
        """
        Args:
            pii_types:    Zbiór typów encji do cenzurowania (None = wszystkie domyślne).
            language:     Kod języka tekstu ("pl" albo "en"), wybiera model spaCy. Silnik audio
                          ustawia go po każdej transkrypcji (pole `language`).
            spacy_model:  Nazwa polskiego modelu spaCy.
            padding_sec:  Dodatkowy margines w sekundach dołączany do każdej encji
                          (kompensuje niedokładność Whisper przy granicach słów).
        """
        self.pii_types = pii_types if pii_types is not None else set(DEFAULT_PII_TYPES)
        self.padding_sec = padding_sec

        self.language = language if language in SPACY_MODELS else "pl"

        # Modele spaCy (lazy — każdy tylko raz), osobny dla każdego języka
        self._spacy_models = dict(SPACY_MODELS, pl=spacy_model)
        self._nlp: dict = {}

    # ── Lazy load spaCy ───────────────────────────────────────────────────────

    def _load_nlp(self, language: str):
        if language not in self._nlp:
            nazwa = self._spacy_models[language]
            try:
                import spacy
                self._nlp[language] = spacy.load(nazwa)
                logger.info("spaCy model '%s' załadowany.", nazwa)
            except OSError:
                logger.error(
                    "Model spaCy '%s' nie znaleziony. "
                    "Uruchom: python -m spacy download %s",
                    nazwa, nazwa,
                )
                self._nlp[language] = None
        return self._nlp[language]

    @property
    def nlp(self):
        """Wczytuje modele wszystkich języków (rozgrzewka przed startem) i zwraca polski."""
        for language in self._spacy_models:
            self._load_nlp(language)
        return self._nlp["pl"]

    # ── Budowanie tekstu z mapą pozycji → czas ────────────────────────────────

    @staticmethod
    def _build_text_with_map(
        words: list[WordToken],
    ) -> tuple[str, list[tuple[int, int, float, float]]]:
        """
        Zwraca:
            text: złączony tekst
            char_map: lista (char_start, char_end, word_start_sec, word_end_sec)
        """
        parts: list[str] = []
        char_map: list[tuple[int, int, float, float]] = []
        pos = 0
        for w in words:
            token = w.word.strip()
            if not token:
                continue
            # Spacja przed tokenem (poza pierwszym)
            if parts:
                pos += 1  # spacja
            char_start = pos
            char_end = pos + len(token)
            char_map.append((char_start, char_end, w.start, w.end))
            parts.append(token)
            pos = char_end

        text = " ".join(parts)
        return text, char_map

    @staticmethod
    def _char_to_time(
        char_start: int,
        char_end: int,
        char_map: list[tuple[int, int, float, float]],
    ) -> tuple[float, float]:
        """Mapuje zakres znakowy na przedział czasowy przez przeszukanie char_map."""
        t_start: float | None = None
        t_end: float | None = None

        for (cs, ce, ws, we) in char_map:
            # Token nakłada się na zakres encji
            if ce > char_start and cs < char_end:
                if t_start is None:
                    t_start = ws
                t_end = we

        return (t_start or 0.0, t_end or 0.0)

    # ── spaCy NER ─────────────────────────────────────────────────────────────

    # Mapowanie etykiet spaCy (PL i EN) → wewnętrzne typy PII
    _SPACY_TO_PII: dict[str, str] = {
        "persName": "PERSON",
        "PERSON":   "PERSON",
        "PER":      "PERSON",
        "GPE":      "ADDRESS",   # miejscowości
        "LOC":      "ADDRESS",   # lokalizacje
        "FAC":      "ADDRESS",   # budynki, ulice, lotniska (model angielski)
        "placeName": "ADDRESS",
    }

    def _run_spacy(
        self,
        text: str,
        char_map: list[tuple[int, int, float, float]],
    ) -> list[PIISpan]:
        spans: list[PIISpan] = []
        nlp = self._load_nlp(self.language if self.language in self._spacy_models else "pl")
        if nlp is None:
            return spans

        doc = nlp(text)
        for ent in doc.ents:
            pii_type = self._SPACY_TO_PII.get(ent.label_)
            if pii_type is None or pii_type not in self.pii_types:
                continue
            t_start, t_end = self._char_to_time(ent.start_char, ent.end_char, char_map)
            spans.append(PIISpan(
                entity_type=pii_type,
                text=ent.text,
                start_sec=max(0.0, t_start - self.padding_sec),
                end_sec=t_end + self.padding_sec,
            ))
        return spans

    # ── Regex ─────────────────────────────────────────────────────────────────

    def _run_regex(
        self,
        text: str,
        char_map: list[tuple[int, int, float, float]],
    ) -> list[PIISpan]:
        spans: list[PIISpan] = []

        patterns: list[tuple[str, re.Pattern]] = []
        if "PHONE"   in self.pii_types: patterns.append(("PHONE",   _RE_PHONE))
        if "PESEL"   in self.pii_types: patterns.append(("PESEL",   _RE_PESEL))
        if "NIP"     in self.pii_types: patterns.append(("NIP",     _RE_NIP))
        if "REGON"   in self.pii_types: patterns.append(("REGON",   _RE_REGON))
        if "ADDRESS" in self.pii_types:
            patterns.append(("ADDRESS", _RE_POSTAL))
            patterns.append(("ADDRESS", _RE_ADDRESS_NR))
            patterns.append(("ADDRESS", _RE_POSTAL_EN))
            patterns.append(("ADDRESS", _RE_ADDRESS_EN))

        for pii_type, pattern in patterns:
            for m in pattern.finditer(text):
                t_start, t_end = self._char_to_time(m.start(), m.end(), char_map)
                if t_end <= t_start:
                    continue
                spans.append(PIISpan(
                    entity_type=pii_type,
                    text=m.group(),
                    start_sec=max(0.0, t_start - self.padding_sec),
                    end_sec=t_end + self.padding_sec,
                ))
        return spans

    # ── Scalanie nakładających się przedziałów ────────────────────────────────

    @staticmethod
    def _merge_overlapping(spans: list[PIISpan]) -> list[PIISpan]:
        if not spans:
            return []
        sorted_spans = sorted(spans, key=lambda s: s.start_sec)
        merged: list[PIISpan] = [sorted_spans[0]]
        for s in sorted_spans[1:]:
            last = merged[-1]
            if s.start_sec <= last.end_sec:  # nakładanie się
                last.end_sec = max(last.end_sec, s.end_sec)
                # Połącz typy encji w etykiecie jeśli różne
                if s.entity_type not in last.entity_type:
                    last.entity_type = f"{last.entity_type}+{s.entity_type}"
                last.text = f"{last.text} / {s.text}"
            else:
                merged.append(s)
        return merged

    # ── Publiczne API ─────────────────────────────────────────────────────────

    def detect(
        self,
        words: list[WordToken],
        merge_overlapping: bool = True,
    ) -> list[PIISpan]:
        """
        Wykrywa PII w liście WordToken z timestampami.

        Args:
            words:            Lista WordToken (word, start_sec, end_sec).
            merge_overlapping: Scala sąsiadujące / nakładające się przedziały.

        Returns:
            Lista PIISpan posortowana po start_sec.
        """
        if not words:
            return []

        text, char_map = self._build_text_with_map(words)
        if not text.strip():
            return []

        spans: list[PIISpan] = []
        spans.extend(self._run_spacy(text, char_map))
        spans.extend(self._run_regex(text, char_map))

        if merge_overlapping:
            spans = self._merge_overlapping(spans)
        else:
            spans.sort(key=lambda s: s.start_sec)

        return spans
