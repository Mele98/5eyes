"""S-02 (CIO-Entscheid 31.12.2026): eine Deckungsregel nach Rang.

Befund: Rang ``r`` wurde auf dem Scope-Pfad ``S<=r`` (Abfluesse aller Raenge
``<= r``) nur an den EIGENEN Faelligkeiten gemessen. Lag eine Rang-2-Zahlung
vor den Zahlungen von Rang 1, war sie auf diesem Pfad noch gedeckt -- das Geld
fehlte erst spaeter, bei Rang 1. Rang 1 galt auf seinem eigenen Scope trotzdem
als gedeckt. 0 % Rendite, CHF 1 Mio., Rang 1 = 8 x 80'000, Rang 2 =
8 x 100'000: ausgewiesen 640'000 + 520'000 = 1.16 Mio. bei 1 Mio. Vermoegen.

Regel (eine fuer Faecher, Solver und deterministische Analyse): Rang ``r``
wird auf dem Pfad bewertet, auf dem alle Zahlungen der Raenge ``1..r-1``
reserviert sind, auch die kuenftigen. Rechnerisch je Pfad und je Faelligkeit
``c`` (eigene oder hoeher priorisierte) des Scopes:

* ``neu(S, c)`` = Zuwachs des Defizits von ``S`` gegenueber der Vorspalte (ein
  spaeterer Zufluss tilgt ein Defizit, bezahlt aber keine verpasste Rate
  rueckwirkend; C-H283-K01-01);
* ``Ueberhang(c) = max(0, neu(S<=r, c) - neu(S<r, c))``, hoechstens die in
  ``c`` faellige Summe der Raenge ``<= r``. Das ist, was die Ranggruppe ``r``
  in ``c`` nicht bezahlen kann, plus was ihre frueheren Zahlungen einem hoeher
  priorisierten Ziel in ``c`` weggenommen haben. Ohne hoeheren Rang
  (``S<r`` fehlt) ist es der Defizitzuwachs selbst -- die bisherige Regel des
  obersten Rangs, unveraendert.
* Der Ueberhang wird der Ranggruppe angelastet: zuerst ihrer Faelligkeit in
  ``c``, dann rueckwaerts ihren frueheren Faelligkeiten (die spaeteste
  zuerst), jede hoechstens bis zu ihrem faelligen Betrag. Das ist die
  Reservierung: frei verfuegbares Geld finanziert die Zahlungen in der
  Reihenfolge ihrer Faelligkeit, eine Kuerzung trifft daher zuerst die
  spaeteste Zahlung. Gleichrang am selben Datum hat keine Reihenfolge; dort
  wird anteilig zum faelligen Betrag gekuerzt (S-02 Codex H-284,
  groesste Reste in der Simulation).
* Eine fruehere Zahlung in Spalte ``t`` wird um ``Ueberhang / G(t, c)``
  gekuerzt, ``G`` = Wachstumsfaktor des Pfads von ``t`` bis ``c``
  (``growth[u]`` = Faktor von Spalte ``u - 1`` nach ``u``): ein in ``t``
  reservierter Franken waere bis ``c`` auf ``G`` Franken gewachsen bzw.
  geschrumpft. Ohne ``growth`` gilt ``G = 1`` (0 % Rendite). Bei ``G <= 0``
  haette eine Reservierung nichts genuetzt; dort wird nicht gekuerzt.

Invariante je Pfad: bezahlt(Raenge < r) + bezahlt(Rang r) = Summe der in
``S<=r`` tatsaechlich ausgezahlten Faelligkeiten -- also nie mehr, als
Vermoegen, Cashflows und Ertraege des Pfads hergeben.

Die Funktion ist generisch: ``le``/``lt`` sind je Spalte indizierbar und
liefern einen Wert (ein Pfad, Ganzzahlen in Rappen) oder einen Vektor (alle
Pfade, ``numpy`` mit ``maximum=np.maximum, minimum=np.minimum``). Reines
Blatt: nur Standardbibliothek.
"""
from __future__ import annotations

from typing import Callable, Mapping, Sequence

RANK_COVER_POLICY = "rank_reserved_scope_v2"


def _new_deficit(path, column: int, maximum: Callable):
    before = maximum(0, -path[column - 1]) if column >= 1 else 0
    return maximum(0, maximum(0, -path[column]) - before)


def _python_where(condition, if_true, if_false):
    return if_true if condition else if_false


def rank_group_charges(
    le: Sequence,
    lt: Sequence | None,
    group_due_by_column: Mapping[int, int],
    higher_due_by_column: Mapping[int, int] | None = None,
    *,
    growth: Sequence | None = None,
    maximum: Callable = max,
    minimum: Callable = min,
    where: Callable = _python_where,
) -> dict:
    """Unbezahlter Betrag der Ranggruppe je eigener Faelligkeit (siehe Modul).

    ``le``: Scope-Pfad ``S<=r`` (ohne Reservekonto), ``lt``: Scope-Pfad des
    naechsthoeheren Rangs ``S<r`` oder None (oberster Rang). Faelligkeiten in
    Wertspalten (Kalenderjahr ``i`` -> Spalte ``i + 1``). Rueckgabe:
    Spalte -> unbezahlter Gruppenbetrag (0 .. Gruppenfaelligkeit), in Franken
    der jeweiligen Faelligkeit (mit ``growth`` nicht ganzzahlig)."""
    higher = {int(c): v for c, v in (higher_due_by_column or {}).items() if v > 0}
    group = {int(c): v for c, v in group_due_by_column.items() if v > 0}
    capacity = dict(group)
    charges = {c: 0 for c in group}
    funded: list[int] = []
    for column in sorted(set(group) | (set(higher) if lt is not None else set())):
        excess = _new_deficit(le, column, maximum)
        if lt is not None:
            excess = maximum(0, excess - _new_deficit(lt, column, maximum))
        excess = minimum(excess, group.get(column, 0) + (higher.get(column, 0) if lt is not None else 0))
        if column in group:
            funded.append(column)
        factor = 1
        reached = column
        for target in reversed(funded):
            if growth is not None:
                for step in range(target + 1, reached + 1):
                    factor = factor * growth[step]
                reached = target
            if growth is None or target == column:
                cut = minimum(capacity[target], excess)  # ohne Wachstum ganzzahlig exakt
            else:
                usable = factor > 0
                cut = where(usable, minimum(capacity[target], excess / where(usable, factor, 1)), 0)
            capacity[target] = capacity[target] - cut
            charges[target] = charges[target] + cut
            excess = maximum(0, excess - cut * factor)
    return charges
