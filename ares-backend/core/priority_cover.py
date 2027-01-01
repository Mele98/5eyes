"""S-02 (CIO-Entscheide 31.12.2026 und 01.01.2027): eine Deckungsregel nach Rang.

Befund 31.12.: Rang ``r`` wurde auf dem Scope-Pfad ``S<=r`` nur an den EIGENEN
Faelligkeiten gemessen. 0 % Rendite, CHF 1 Mio., Rang 1 = 8 x 80'000, Rang 2 =
8 x 100'000: ausgewiesen 640'000 + 520'000 = 1.16 Mio. bei 1 Mio. Vermoegen.
Befund 01.01. (Pruefer A1207, S02-LOWER): ab Rang 2 galt eine Rate auf einem
dauerhaft negativen Pfad als bezahlt (Defizitzuwachs-Differenz ohne
Untergrenze), und ein Zufluss tilgte eine nie ausgegebene Rate des hoeheren
Rangs, worauf der tiefere Rang ihn bekam (Rangumkehr H6).

Regel (eine fuer Faecher, Solver und deterministische Analyse) -- der
Bezahlt-Pfad: je Pfad und je Rang ``r`` wird jede eigene Rate nur so weit als
bezahlt gewertet, wie der Pfad NACH allen vorherigen Abfluessen an ihrer
Faelligkeit reicht. Vorherige Abfluesse sind

* Fremdabfluesse und ein Fremddefizit (Ausgabe ausserhalb der Ziele, Defizit
  schon zu Beginn): sie werden vor jeder Zielrate getilgt, auf allen Raengen;
* die Raten hoeherer Raenge an frueheren oder gleichen Faelligkeiten in voller
  Hoehe (K-01-Schuldsemantik fuer den hoeheren Rang): eine unbezahlte Rate
  eines hoeheren Rangs bleibt offen, ein spaeterer Zufluss tilgt sie zuerst --
  ein tieferer Rang bekommt nie Mittel, solange ein hoeherer Rang an einer
  frueheren oder gleichen Faelligkeit unbezahlt ist;
* die kuenftigen Raten hoeherer Raenge, soweit der hoehere Rang sie auf seinem
  eigenen Bezahlt-Pfad deckt, reserviert: eine eigene Rate in ``t`` wird nur so
  weit bezahlt, dass jede spaetere gedeckte Zahlung eines hoeheren Rangs
  bezahlbar bleibt. Was der hoehere Rang ohnehin nicht bezahlen kann, wird
  nicht reserviert; ein Zufluss, der nur im Scope von Rang ``r`` steht (z. B.
  eine an Rang ``r`` gebundene Reserve-Tranche, A-7), gehoert Rang ``r``;
* die frueheren eigenen Raten, soweit sie bezahlt wurden (der unbezahlte Teil
  wurde nie ausgegeben und belastet keine spaetere eigene Rate; innerhalb des
  Rangs gilt die Reihenfolge der Faelligkeit, eine Kuerzung trifft daher zuerst
  die spaeteste Rate).

Rechnung je Pfad, Spalte ``c`` (Kalenderjahr ``i`` -> Spalte ``i + 1``,
``growth[c]`` = Marktfaktor von ``c - 1`` nach ``c``, ohne ``growth`` 1):

* Pfadmechanik wie die Simulation: ``step(w) = growth[c] * w`` fuer ``w > 0``,
  sonst ``w`` (positives Vermoegen waechst, eine Schuld nicht).
* Nettofluss ohne eigene Raten aus dem Scope-Pfad ``le = S<=r`` (alle Raten
  der Raenge ``<= r`` voll gebucht): ``f(c) = le(c) - step(le(c-1)) + eigen(c)``
  (Zufluesse, Fremdabfluesse, volle Raten hoeherer Raenge). Der Bar-Fluss
  ``g(c) = f(c) + u(c)`` bucht die hoeheren Raenge nur mit ihrer Deckung
  (``u`` = ihr unbezahlter Teil, aus ihrer eigenen Rechnung).
* Mindestbestand auf dem Bar-Pfad, rueckwaerts ab der letzten Faelligkeit eines
  hoeheren Rangs: ``M(c) = inv(M(c+1) - g(c+1))``, dazu ``M(c) >= 0``, wo ein
  hoeherer Rang in ``c`` etwas bezahlt; ``inv(R) = R`` fuer ``R <= 0``, sonst
  ``R / growth`` (bei ``growth <= 0`` unerreichbar).
* Vorwaerts zwei Pfade mit denselben eigenen Zahlungen ``x``: Schuld-Pfad
  ``D(c) = step(D(c-1)) + f(c) - x(c)`` und Bar-Pfad
  ``B(c) = step(B(c-1)) + g(c) - x(c)``; an einer eigenen Faelligkeit
  ``x(c) = min(eigen(c), max(0, min(D_vor(c), B_vor(c) - max(0, M_spaeter(c)))))``
  (``_vor`` = vor der eigenen Zahlung, ``M_spaeter`` aus den Spalten nach c).
* Rueckgabe: unbezahlt ``eigen(c) - x(c)`` je eigener Faelligkeit.

Folgen (je Pfad und je Rang, im Property-Test gegen das Orakel des Pruefers):
Erfolg <=> keine Anlastung <=> Bezahlt-Pfad an jeder eigenen Faelligkeit >= dem
Mindestbestand (>= 0) <=> Fehlbetrag 0; zahlt man genau die ausgewiesenen
Deckungen aller Raenge, bleibt der Pfad an jeder Zahlung >= 0 (Summe gedeckt
<= Vermoegen + Zufluesse + Ertraege - Fremdabfluesse); nie mehr als das
Pruefer-Orakel. Der oberste Rang ist genau dann ganz gedeckt, wenn ``le`` an
jeder eigenen Faelligkeit >= 0 ist.

Gleichrang am selben Datum: die Gruppe ist eine Rate (Summe); der unbezahlte
Betrag wird danach anteilig verteilt (S-02 Codex H-284, groesste Reste in der
Simulation).

Naeherung (benannt): ``growth`` ist der Marktfaktor des Hauptpfads; der
Scope-Pfad hat eine andere Zusammensetzung, zahlt Vermoegenssteuer und
rebalanciert anders. ``f`` nimmt diese Unterschiede auf, sodass ``D = le``
gilt, solange alles bezahlt ist; nur ein nicht ausgegebener Franken waechst
mit ``growth`` statt mit dem Scope-Wachstum (zweite Ordnung).

Die Funktion ist generisch: ``le`` ist je Spalte indizierbar und liefert einen
Wert (ein Pfad, Ganzzahlen in Rappen: ohne ``growth`` ganzzahlig exakt) oder
einen Vektor (alle Pfade, ``numpy`` mit ``maximum=np.maximum,
minimum=np.minimum, where=np.where``). Reines Blatt: nur Standardbibliothek.
"""
from __future__ import annotations

from typing import Callable, Mapping, Sequence

RANK_COVER_POLICY = "rank_paid_path_v3"


def _unreachable() -> float:
    """Unendlich (Mindestbestand nicht erreichbar bzw. keine Untergrenze)."""
    return float("inf")


def _python_where(condition, if_true, if_false):
    return if_true if condition else if_false


def rank_group_charges(
    le: Sequence,
    group_due_by_column: Mapping[int, int],
    higher_due_by_column: Mapping[int, int] | None = None,
    higher_unpaid_by_column: Mapping | None = None,
    *,
    growth: Sequence | None = None,
    maximum: Callable = max,
    minimum: Callable = min,
    where: Callable = _python_where,
) -> dict:
    """Unbezahlter Betrag der Ranggruppe je eigener Faelligkeit (siehe Modul).

    ``le``: Scope-Pfad ``S<=r`` (ohne Reservekonto, alle Raten der Raenge
    ``<= r`` voll gebucht, Spalten 0 .. letzte Faelligkeit der Raenge <= r).
    ``higher_due_by_column``: Faelligkeiten aller Raenge ``< r`` je Spalte;
    ``higher_unpaid_by_column``: deren unbezahlter Teil (Rueckgabe dieser
    Funktion fuer die hoeheren Raenge, summiert; fehlt eine Spalte: 0).
    Rueckgabe: Spalte -> unbezahlter Gruppenbetrag (0 .. Gruppenfaelligkeit),
    in Franken der jeweiligen Faelligkeit (mit ``growth`` nicht ganzzahlig)."""
    group = {int(c): v for c, v in group_due_by_column.items() if v > 0}
    if not group:
        return {}
    first, last_own = min(group), max(group)
    higher = {int(c): v for c, v in (higher_due_by_column or {}).items() if v > 0}
    unpaid = {int(c): v for c, v in (higher_unpaid_by_column or {}).items() if int(c) in higher}
    reserved = sorted(c for c in higher if c > first)
    last = max([last_own] + reserved)
    if first < 1:
        raise ValueError("Faelligkeit in Spalte 0 (vor dem ersten Jahr) ist nicht definiert")
    # Laufzeit (exakt): ohne reservierte Faelligkeit eines hoeheren Rangs nach
    # ``first`` bleibt jeder Mindestbestand offen (``required`` leer) -- der
    # Bar-Fluss wird dann nicht gebraucht.
    cash_flow: dict = {}
    for c in range(first + 1, last + 1) if reserved else ():
        flow = le[c] - _step(le[c - 1], c, growth, where) + group.get(c, 0)
        cash_flow[c] = flow + unpaid[c] if c in unpaid else flow
    # Mindestbestand nach den Zahlungen in c aus den Spalten NACH c (Bar-Pfad).
    required: dict = {}
    nxt = None
    reserved_set = set(reserved)
    for c in range(last, first - 1, -1) if reserved else ():
        later = None if nxt is None else _inverse_step(nxt - cash_flow[c + 1], c + 1, growth, where)
        if c in group and later is not None:
            required[c] = maximum(0, later)
        nxt = later
        if c in reserved_set:
            paid_there = higher[c] - unpaid[c] if c in unpaid else higher[c]
            floor = where(paid_there > 0, 0, -_unreachable())
            nxt = floor if nxt is None else maximum(nxt, floor)
    # Vorwaerts als Abweichung vom Scope-Pfad (nicht ausgegebene Betraege,
    # fortgeschrieben): solange alles bezahlt ist, exakt 0 -- keine
    # Rundungsreste an einer Faelligkeit, an der der Pfad genau 0 ist.
    # Laufzeit (exakt): vor der ersten eigenen Faelligkeit bzw. dem ersten
    # unbezahlten Betrag eines hoeheren Rangs sind beide Abweichungen 0
    # (``step(b + 0) - step(b) = 0``); ohne beides (``unpaid`` leer, kein
    # Mindestbestand) ist der Bar-Pfad der Schuld-Pfad -- eine Rechnung.
    charges = {}
    debt_spare = cash_spare = 0
    debt_open = cash_open = False
    same = not unpaid and not required
    for c in range(min([first] + list(unpaid)), last_own + 1):
        base = le[c - 1]
        if debt_open or cash_open:
            grown_base = _step(base, c, growth, where)  # einmal je Spalte
            if debt_open:
                debt_spare = _step(base + debt_spare, c, growth, where) - grown_base
            if same:
                cash_spare = debt_spare
            elif cash_open:
                cash_spare = _step(base + cash_spare, c, growth, where) - grown_base
        if c in unpaid:
            cash_open = True
            cash_spare = cash_spare + unpaid[c]
        due = group.get(c)
        if due is None:
            continue
        if same:
            free = le[c] + due + debt_spare
        else:
            need = required.get(c)
            cash_free = cash_spare if need is None else cash_spare - need
            free = le[c] + due + minimum(debt_spare, cash_free)
        paid = minimum(due, maximum(0, free))
        charges[c] = due - paid
        debt_spare = debt_spare + charges[c]
        cash_spare = debt_spare if same else cash_spare + charges[c]
        debt_open = cash_open = True
    return charges


def _step(value, column: int, growth, where):
    if growth is None:
        return value
    return where(value > 0, value * growth[column], value)


def _inverse_step(required, column: int, growth, where):
    """Kleinster Wert ``w`` mit ``step(w) >= required``."""
    if growth is None:
        return required
    factor = growth[column]
    usable = factor > 0
    grown = where(usable, required / where(usable, factor, 1), _unreachable())
    return where(required > 0, grown, required)
