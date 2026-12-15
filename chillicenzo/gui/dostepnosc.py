# wspolne rzeczy do obslugi bez myszki i z czytnikiem ekranu (WCAG 2.1)
# - oglos: komunikat dla czytnika ekranu (4.1.3)
# - potwierdz: pytania z domyslnym "Nie" (3.3.4)
# - ustaw_tabele / ustaw_liste: Tab wychodzi z tabeli, Enter = akcja glowna, Delete = usuwanie (2.1.1, 2.1.2)
# - fokus_na_poczatek: po przejsciu na zakladke fokus na pierwszym polu (2.4.3)
# - WskaznikFokusu: gruba, kontrastowa ramka wokol elementu z fokusem, w kazdym motywie (2.4.7)
# - skroty_alt: lista skrotow Alt+litera z tekstow przyciskow i etykiet (do okna pomocy F1, 2.1.4)

import re

import shiboken6
from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent, QColor, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QApplication, QFocusFrame, QLabel, QMessageBox, QPushButton, QWidget,
)


# komunikat dla czytnika ekranu (bledy pilne, reszta "grzecznie", po skonczeniu mowy)
def oglos(widget, tekst, pilne=False):
    zdarzenie = QAccessibleAnnouncementEvent(widget, tekst)
    zdarzenie.setPoliteness(QAccessible.AnnouncementPoliteness.Assertive if pilne
                            else QAccessible.AnnouncementPoliteness.Polite)
    QAccessible.updateAccessibility(zdarzenie)


# Enter w oknie = tylko ten przycisk (None = zaden); inne przyciski (np. "Kopiuj") nie przejmuja Entera,
# gdy dostana fokus albo jako pierwsze w oknie (autoDefault w QDialog)
def ustaw_domyslny(okno, przycisk):
    for inny in okno.findChildren(QPushButton):
        inny.setAutoDefault(inny is przycisk)
        inny.setDefault(inny is przycisk)


# pytanie przed czyms waznym albo nieodwracalnym: domyslnie "Nie", zeby Enter niczego nie usuwal (Esc tez = Nie)
def potwierdz(rodzic, tytul, tekst):
    odpowiedz = QMessageBox.question(rodzic, tytul, tekst, QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
    return odpowiedz == QMessageBox.Yes


# skroty klawiszowe dzialajace tylko, gdy fokus jest na tym elemencie (np. Delete na tabeli)
def _skrot(widget, klawisz, akcja):
    skrot = QShortcut(QKeySequence(klawisz), widget, akcja)
    skrot.setContext(Qt.WidgetShortcut)
    return skrot


# tabela tylko do wybierania wierszy: Tab wychodzi z tabeli (strzalki chodza po wierszach),
# Enter = akcja glowna (np. odtworz, zapisz), Delete = usun
def ustaw_tabele(tabela, enter=None, delete=None):
    tabela.setTabKeyNavigation(False)
    tabela.setSelectionBehavior(QAbstractItemView.SelectRows)
    tabela.setSelectionMode(QAbstractItemView.SingleSelection)
    tabela.setEditTriggers(QAbstractItemView.NoEditTriggers)
    _enter_i_delete(tabela, enter, delete)


# lista (QListWidget): Enter = akcja glowna, Delete = usun
def ustaw_liste(lista, enter=None, delete=None):
    _enter_i_delete(lista, enter, delete)


def _enter_i_delete(widok, enter, delete):
    if enter is not None:
        _skrot(widok, Qt.Key_Return, enter)
        _skrot(widok, Qt.Key_Enter, enter)  # Enter z klawiatury numerycznej
    if delete is not None:
        _skrot(widok, Qt.Key_Delete, delete)
    # w zaznaczonym wierszu od razu jest "biezacy" element, zeby strzalki i Enter dzialaly od pierwszego wejscia
    widok.setFocusPolicy(Qt.StrongFocus)


# czy element mozna wybrac klawiszem Tab
def przyjmuje_fokus(widget):
    return (widget.isVisible() and widget.isEnabled()
            and bool(widget.focusPolicy() & Qt.TabFocus) and widget.focusProxy() is None)


# fokus na pierwsze pole zakladki: atrybut "pierwsze_pole", a jak go nie ma (albo jest wylaczony),
# pierwszy element zakladki w kolejnosci klawisza Tab
def fokus_na_poczatek(zakladka):
    pole = getattr(zakladka, "pierwsze_pole", None)
    if pole is not None and przyjmuje_fokus(pole):
        pole.setFocus(Qt.TabFocusReason)
        return pole
    nastepny = zakladka.nextInFocusChain()
    while nastepny is not None and nastepny is not zakladka:
        if zakladka.isAncestorOf(nastepny) and przyjmuje_fokus(nastepny):
            nastepny.setFocus(Qt.TabFocusReason)
            return nastepny
        nastepny = nastepny.nextInFocusChain()
    return None


# ---------- skroty Alt+litera ----------

WZOR_MNEMONIKU = re.compile(r"&([^&\s])")


# litera skrotu z tekstu, np. "&Zapisz" -> "Z" ("&&" to zwykly znak &)
def litera_skrotu(tekst):
    znalezione = WZOR_MNEMONIKU.search((tekst or "").replace("&&", ""))
    return znalezione.group(1).upper() if znalezione else None


def bez_ampersandow(tekst):
    return (tekst or "").replace("&&", "\0").replace("&", "").replace("\0", "&").rstrip(":")


# widoczne (w obrebie "korzen") skroty Alt: lista (litera, opis, element, ktory dostaje fokus)
def skroty_alt(korzen):
    wynik = []
    for widget in korzen.findChildren(QWidget):
        if not widget.isVisibleTo(korzen):
            continue
        if isinstance(widget, QAbstractButton):
            litera = litera_skrotu(widget.text())
            if litera:
                wynik.append((litera, bez_ampersandow(widget.text()), widget))
        elif isinstance(widget, QLabel) and widget.buddy() is not None:
            litera = litera_skrotu(widget.text())
            if litera:
                wynik.append((litera, bez_ampersandow(widget.text()), widget.buddy()))
    return wynik


# ---------- widoczny fokus ----------

# kolory ramki: ciemny niebieski na jasnym tle, zolty na ciemnym (kontrast z tlem ponad 3:1, WCAG 1.4.11)
KOLOR_JASNY_MOTYW = QColor("#0B4FB3")
KOLOR_CIEMNY_MOTYW = QColor("#FFD000")
GRUBOSC_RAMKI = 3


class RamkaFokusu(QFocusFrame):
    def paintEvent(self, event):
        tlo = self.palette().window().color()
        kolor = KOLOR_CIEMNY_MOTYW if tlo.lightness() < 128 else KOLOR_JASNY_MOTYW
        malarz = QPainter(self)
        pol = GRUBOSC_RAMKI // 2 + 1
        malarz.setPen(QPen(kolor, GRUBOSC_RAMKI))
        malarz.drawRect(self.rect().adjusted(pol - 1, pol - 1, -pol, -pol))
        malarz.end()


# jedna ramka dla calego programu, przesuwana za fokusem (styl Windows rysuje fokus bardzo slabo
# albo wcale, np. w polach tekstowych i tabelach widac tylko cienka linie)
class WskaznikFokusu(QObject):
    def __init__(self, app):
        super().__init__(app)
        self.ramka = None
        app.focusChanged.connect(self.zmiana_fokusu)

    def zmiana_fokusu(self, stary, nowy):
        # ramke usuwa Qt razem z jej rodzicem (np. zamkniete okno dialogowe)
        if self.ramka is not None and not shiboken6.isValid(self.ramka):
            self.ramka = None
        if nowy is None or nowy.isWindow():
            if self.ramka is not None:
                self.ramka.setWidget(None)
            return
        # ramka zyje w oknie elementu (moze to byc inne okno niz poprzednio, np. okienko dialogowe)
        if self.ramka is None or self.ramka.window() is not nowy.window():
            if self.ramka is not None:
                self.ramka.setWidget(None)
                self.ramka.deleteLater()
            self.ramka = RamkaFokusu(nowy)
        self.ramka.setWidget(nowy)


def wlacz_wskaznik_fokusu(app=None):
    app = app or QApplication.instance()
    return WskaznikFokusu(app)
