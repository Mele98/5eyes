"""Prioritaetsgeschuetzte Vermoegenspfade per direktem Replay (Engine v10).

GOAL-ATTRIBUTION-CASHFLOW-INVERSION-001 / GOAL-FUNDING-PRIORITY-001
(Codex-Reviews 2026-10-18)
===================================================================

Ein Ziel mit Rang ``r`` wird auf dem Vermoegenspfad bewertet, von dem nur die
Abfluesse des kumulativen Scopes ``S_r = {h | rank(h) <= r}`` abgezogen sind
(``goal_attribution``-Vertrag). Bis Engine v8 wurde dieser Pfad RUECKWAERTS
aus dem gemeinsamen Pfad rekonstruiert::

    growth = (W_joint[t+1] + L_joint[t]) / W_joint[t]
    W_scope[t+1] = W_scope[t] * growth - L_scope[t]

Das ist nur exakt, wenn ``W_joint[t+1] + L_joint[t]`` reines Wachstum ist. Es
enthaelt aber auch den additiven Cashflow, die Mortalitaetsmaske (Cashflow und
Liability nach dem Tod = 0), das W2.5-Verbot der Verzinsung negativer
Vermoegen und den pfadabhaengigen Steuerdrag. Gegenbeispiel (Nullrendite,
Start 100, Rang-3-Abfluss 80 in Jahr 1, Cashflow +100 in Jahr 2):
direkter Replay 100 -> 100 -> 200, Rekonstruktion 100 -> 100 -> 600.

**Vertrag ab Engine ``saa_resampled_v10``.** Jeder eindeutige Prioritaets-
Scope, der vom gemeinsamen Pfad abweicht, wird DIREKT mit
``scenario_engine.simulate_wealth_paths`` simuliert -- mit exakt denselben
Szenarien (Common Random Numbers, dieselben Portfolio-Faktoren), Cashflows,
Steuerparametern, Kalenderjahren, Alter, Ruhestandsstatus, Dividend-Yields
und pfadweiser Todesmaske, nur mit dem Liability-Pfad des Scopes. Freigaben
der externen Reserve (``services/reserve_funding_ledger.py``), die in die
Abfluesse eines Ziels AUSSERHALB des Scopes fliessen, werden mit diesem Ziel
aus dem Cashflow entfernt: Abfluss und seine quellengebundene Finanzierung
gehoeren zusammen (jede Ziel-Tranche fliesst je Jahr hoechstens in Hoehe des
eigenen Abflusses zurueck).

Ein Replay je eindeutigem Scope (Liability-Pfad + entfallende Freigaben),
nicht je Ziel: gleichrangige Ziele -- und ein Rang ohne eigene Abfluesse --
teilen sich denselben Replay. Der Scope des hoechsten Rangs ist der
gemeinsame Pfad und kostet keinen Replay. Ohne Steuer beginnt der Replay erst
im ersten Jahr, in dem der Scope vom gemeinsamen Lauf abweicht (davor sind
beide Rekursionen Operation fuer Operation identisch).

**Vermoegensziele und Reservekonto (A-11, H-284).** Der Solver investiert
``A - E``; die externe Reserve ``E`` liegt als Bargeld auf dem Reservekonto
und bleibt bis zur Freigabe Geld des Kunden (``RESERVE_ACCOUNTING_BASIS`` =
wirtschaftlicher Gesamtwert). Ein Vermoegensziel (``wealth_at_t``) fragt nach
dem Vermoegen des Kunden im Zieljahr und wird deshalb auf Scope-Pfad PLUS
Reservekonto des Scopes bewertet -- dieselbe Groesse wie im Bericht
(``portfolio_engine_mc_simulation``: ``scope_reserve_balance``). Reservekonto
des Scopes = Kontostand minus die noch ausstehenden Tranchen der Ziele
AUSSERHALB des Scopes (sie stehen ihm nie zu, A-7/A-10). Ausgabenziele lesen
weiterhin den Scope-Pfad ohne Reservekonto (quellengebundener Ledger).

Ohne Replay-Kontext gibt es fuer abweichende Scopes KEINE Zahl: die
Bewertung bricht fail-closed ab (``PriorityScopeUnavailableError``) statt aus
einem aggregierten Pfad etwas zu erfinden.

Ausnahme ohne Rueckwaertsrechnung: stammt der gemeinsame Pfad unveraendert aus
``simulate_wealth_paths``, liegt dessen eingefrorener Kontext vor
(``retained_simulation_context``). Er wird -- nach bestandener
Paritaetspruefung des gemeinsamen Pfads -- als Replay-Kontext verwendet;
Ergebnis ist derselbe direkte Replay wie mit explizitem Kontext.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from typing import Iterable, Mapping, Sequence

import numpy as np

from core.priority_cover import rank_group_charges

from .goal_liabilities import GoalLiability
from .retained_simulation_context import retained as _retained_context
from .scenario_engine import simulate_wealth_paths

# v2 (A-11, Codex-Entscheid H-287): ``for_goal`` liefert einem Vermoegensziel
# den Scope-Pfad plus das Reservekonto des eigenen Scopes; Ausgabenziele lesen
# weiter nur freigegebene Tranchen. v1 mass Vermoegensziele auf ``A - E``.
# Die Kennung steht im Zielfunktionsvertrag (``goal_scope_replay_policy``) und
# in der Attribution; Nachweise mit v1 bleiben aus ihren gespeicherten Feldern
# pruefbar (``verify_objective_contract_evidence``).
PRIORITY_SCOPE_POLICY_VERSION = "direct_crn_replay_per_rank_v2"


# Vorbereitete Scope-Eingaben je Plan-Signatur (Inhalt der Cashflows, des
# gemeinsamen Liability-Pfads und der Freigaben). Reine Performance im
# Solver-Hotpath (je Auswertung ein neuer Replay-Kontext), keine Semantik.
_PREPARED_SCOPES: dict = {}
# Identitaets-Abkuerzung darauf (die Eintraege halten die Objekte, ids bleiben
# damit eindeutig; nur fuer unveraenderliche Tupel).
_PREPARED_BY_IDENTITY: dict = {}
# Scope-Schluessel und Batch-Pruefung je Liability-Liste (Identitaet, die
# Liste wird im Eintrag gehalten) und (Freigaben, gemeinsamer Pfad).
_BATCH_KEYS: dict = {}
# zielwk2 (Phase B, Laufzeit): S-02-Strukturgroessen je Liability-Batch und Rang
# (Faelligkeiten, Vertreter der hoeheren Raenge) -- im Solver entsteht je
# Auswertung ein neues Objekt fuer denselben Batch. Schluessel: Identitaet der
# Liste plus die Identitaeten ihrer (unveraenderlichen) Ziele.
_RANK_STRUCT: dict = {}
# zielperf (Laufzeit): Reservekonto je Scope (A-11), reine Funktion der
# unveraenderlichen Plan-Serien des Replay-Kontexts (Identitaet + Inhaltsschluessel).
_RESERVE_BALANCE: dict = {}
_TILED: dict = {}


def _rows_of(balance: np.ndarray, shape: tuple):
    """``balance`` (Spalten) als volle Zeilenmatrix fuer ``paths + balance``
    (dieselbe elementweise Addition ohne Broadcast ueber kurze Zeilen,
    Laufzeit); nur fuer gecachte, schreibgeschuetzte Kontostaende."""
    if balance.ndim != 1 or len(shape) != 2 or balance.flags.writeable or balance.shape[0] != shape[1]:
        return balance
    key = (id(balance), int(shape[0]))
    hit = _TILED.get(key)
    if hit is None or hit[0] is not balance:
        if len(_TILED) >= 64:
            _TILED.pop(next(iter(_TILED)))
        tiled = np.tile(balance, (int(shape[0]), 1))
        tiled.setflags(write=False)
        hit = _TILED[key] = (balance, tiled)
    return hit[1]


def _batch_memo(liabilities) -> dict:
    """Merkliste der Strukturgroessen eines Liability-Batches."""
    ident = tuple(id(goal) for goal in liabilities)
    entry = _RANK_STRUCT.get(id(liabilities))
    if entry is None or entry[0] is not liabilities or entry[1] != ident:
        if len(_RANK_STRUCT) >= 64:
            _RANK_STRUCT.pop(next(iter(_RANK_STRUCT)))
        entry = (liabilities, ident, {})
        _RANK_STRUCT[id(liabilities)] = entry
    return entry[2]


def _rank_struct(liabilities, rank: int, memo: dict | None = None) -> dict:
    """Strukturgroessen des Rangs ``rank`` im Batch (einmal je Batch gerechnet)."""
    memo = _batch_memo(liabilities) if memo is None else memo
    hit = memo.get(("rank", rank))
    if hit is None:
        expense = [o for o in liabilities if o.target_kind in _EXPENSE_KINDS]
        representatives = []
        for other_rank in sorted({_rank(o) for o in expense if _rank(o) < rank}):
            representatives.append(min((o for o in expense if _rank(o) == other_rank), key=lambda o: str(o.goal_id)))
        hit = {
            "due": rank_due_by_column(rank, liabilities),
            "higher_representatives": tuple(representatives),
            "top_alone": not any(_rank(o) < rank for o in liabilities)
            and sum(1 for o in expense if _rank(o) == rank) == 1,
        }
        memo[("rank", rank)] = hit
    return hit


def _due_columns(liabilities, rank: int, charges: dict, memo: dict | None = None):
    """Faelligkeitsspalten der Ranggruppe (Reihenfolge von ``charges``): ein
    ``slice``, wenn sie lueckenlos aufsteigen, sonst ein Index-Array; je Batch,
    Rang und Spaltenfolge einmal (Laufzeit)."""
    memo = _batch_memo(liabilities) if memo is None else memo
    key = ("due_columns", rank, tuple(charges))
    hit = memo.get(key)
    if hit is None:
        cols = [int(c) for c in charges]
        if cols == list(range(cols[0], cols[0] + len(cols))):
            hit = slice(cols[0], cols[0] + len(cols))
        else:
            hit = np.asarray(cols, dtype=np.intp)
            hit.setflags(write=False)
        memo[key] = hit
    return hit


class PriorityScopeUnavailableError(ValueError):
    """Ein Prioritaets-Scope weicht vom gemeinsamen Pfad ab, aber es fehlt
    der Replay-Kontext, um ihn direkt zu simulieren."""


def _scope_differs(goal: GoalLiability) -> bool:
    scope = goal.priority_scope_liability_path_rappen
    joint = goal.joint_liability_path_rappen
    if not scope or not joint:
        return False
    return [int(v) for v in scope] != [int(v) for v in joint]


def _last_read_column(goal: GoalLiability, n_cols: int) -> int:
    """Hoechste Spalte des Vermoegenspfads, die die Bewertung von ``goal`` liest.

    Spiegelt ``objective.shortfall_squared_per_path``/``_goal_probability_core``/
    ``_success_margin_per_path``/``maximize_growth_per_path`` und die
    Failure-Events in ``goal_attribution`` (Spalten 1..letzte Bewertungsspalte).
    """
    last = max(1, int(n_cols) - 1)
    kind = goal.target_kind
    if kind == "wealth_at_t":
        return max(1, min(int(goal.target_year_index), last))
    if kind in ("cashflow_in_year", "outflow_stream"):
        due = [
            index + 1
            for index, amount in enumerate(goal.liability_path_rappen or ())
            if float(amount or 0) > 0.0 and index + 1 < int(n_cols)
        ]
        return max(due) if due else 0
    if kind in ("return_rate", "maximize"):
        return max(1, min(int(goal.target_year_index or last), last))
    return last


_EXPENSE_KINDS = ("cashflow_in_year", "outflow_stream")


def _rank(goal: GoalLiability) -> int:
    return int(getattr(goal, "rank", 1) or 1)


def rank_due_by_column(rank: int, liabilities: Sequence[GoalLiability]) -> tuple[dict, dict]:
    """(Faelligkeit der Ranggruppe, Faelligkeit aller hoeheren Raenge) je
    Vermoegensspalte (Jahr ``i`` -> Spalte ``i + 1``). Neue Dicts je Aufruf."""
    key = tuple(
        (_rank(other), tuple(other.liability_path_rappen or ()))
        for other in liabilities
        if other.target_kind in _EXPENSE_KINDS and _rank(other) <= rank
    )
    group, higher = _rank_due_by_column_cached(int(rank), key)
    return dict(group), dict(higher)


@lru_cache(maxsize=256)
def _rank_due_by_column_cached(rank: int, key: tuple) -> tuple[dict, dict]:
    # Laufzeit: je Optimierer-Auswertung derselbe Inhalt (Schluessel = Inhalt).
    group: dict[int, float] = {}
    higher: dict[int, float] = {}
    for other_rank, path in key:
        target = group if other_rank == rank else higher
        for index, amount in enumerate(path):
            if float(amount or 0) > 0.0:
                target[index + 1] = target.get(index + 1, 0.0) + float(amount)
    return group, higher


_MISSING = object()
_JOINT_REF = object()  # subset(): Bewertungspfad = gemeinsamer Pfad der Auswahl


def _pick(values, index):
    """``values[index]`` (Pfadauswahl entlang Achse 0); fuer Ganzzahl-Indizes
    per ``take`` (dieselben Elemente, Laufzeit)."""
    if isinstance(values, np.ndarray) and values.ndim >= 1 and isinstance(index, np.ndarray) and (
        index.dtype.kind in "iu" and index.ndim == 1
    ):
        return values.take(index, axis=0)
    return values[index]


class _IndexedCache(dict):
    """Cache einer Pfadauswahl: ``source[key][index]`` erst beim ersten Zugriff
    (zielwk2 Phase B: ``subset`` ohne Vorab-Materialisierung)."""

    __slots__ = ("_source", "_index")

    def __init__(self, source: dict, index):
        dict.__init__(self)
        self._source = source
        self._index = index

    def get(self, key, default=None):
        if dict.__contains__(self, key):
            return dict.__getitem__(self, key)
        if key in self._source:
            value = _pick(self._source[key], self._index)
            dict.__setitem__(self, key, value)
            return value
        return default

    def __getitem__(self, key):
        value = self.get(key, _MISSING)
        if value is _MISSING:
            raise KeyError(key)
        return value

    def __contains__(self, key) -> bool:
        return dict.__contains__(self, key) or key in self._source

    def __len__(self) -> int:
        return len(set(self._source) | set(dict.keys(self)))


class _ColumnWindow:
    """Spalten ``offset ..`` einer Spaltenmatrix, indiziert mit der
    Spaltennummer (``window[c] = rows[c - offset]``) -- fuer
    ``rank_group_charges``, das nur einzelne Spalten liest (Laufzeit)."""

    __slots__ = ("_rows", "_offset")

    def __init__(self, rows: np.ndarray, offset: int):
        self._rows = rows
        self._offset = int(offset)

    def __getitem__(self, column: int):
        index = int(column) - self._offset
        if index < 0:
            raise IndexError(column)
        return self._rows[index]


def _column_rows(matrix, start: int, stop: int):
    """Spalten ``start .. stop - 1`` einer Spaltenmatrix als 2-D-Block."""
    if isinstance(matrix, _ColumnWindow):
        return matrix._rows[start - matrix._offset:stop - matrix._offset]
    return np.asarray(matrix)[start:stop]


def _simple_paid_path_charges(le, group_due_by_column, growth) -> dict:
    """``rank_group_charges`` fuer den Fall ohne unbezahlten hoeheren Rang und
    ohne reservierte Faelligkeit (Bar-Pfad = Schuld-Pfad, Mindestbestand
    offen), vektorisiert ueber die Pfade (Laufzeit, zielperf): dieselben
    Gleitkomma-Operationen in derselben Reihenfolge je Pfad und Spalte; nur
    ``step(le[c - 1])`` ist fuer alle Spalten in einem Schritt gerechnet
    (elementweise dieselbe Operation). Bit-gleich zu ``rank_group_charges``
    (Test ``test_s02_rank_reserved_cover``)."""
    group = {int(c): v for c, v in group_due_by_column.items() if v > 0}
    if not group:
        return {}
    first, last_own = min(group), max(group)
    if first < 1:
        raise ValueError("Faelligkeit in Spalte 0 (vor dem ersten Jahr) ist nicht definiert")
    # step(le[c - 1]) fuer c = first + 1 .. last_own (wie priority_cover._step).
    bases = _column_rows(le, first, last_own)
    if growth is None:
        factors = None
        grown_bases = bases
    else:
        factors = _column_rows(growth, first + 1, last_own + 1)
        grown_bases = np.where(bases > 0, bases * factors, bases)
    # le[c] + Faelligkeit fuer alle Spalten in einem Schritt (dieselbe Addition).
    columns = range(first, last_own + 1)
    dense = len(group) == len(columns)
    if dense:
        owed = _column_rows(le, first, last_own + 1) + np.array(
            [group[c] for c in columns], dtype=np.float64,
        )[:, None] if all(isinstance(group[c], float) for c in columns) else None
    else:
        owed = None
    charges: dict = {}
    debt_spare = 0
    for step, c in enumerate(columns):
        if step:  # ab der ersten eigenen Faelligkeit (= first) offen
            value = bases[step - 1] + debt_spare
            if factors is not None:
                # = where(value > 0, value * factor, value), ohne Zwischen-Array
                np.multiply(value, factors[step - 1], out=value, where=value > 0)
            debt_spare = value - grown_bases[step - 1]
        due = group.get(c)
        if due is None:
            continue
        free = (le[c] + due if owed is None else owed[step]) + debt_spare
        paid = np.minimum(due, np.maximum(0, free))
        charges[c] = due - paid
        debt_spare = debt_spare + charges[c]
    return charges


def rank_charges_on_paths(
    le_paths, rank: int, liabilities: Sequence[GoalLiability], *, growth=None, higher_unpaid=None,
    due_by_column: tuple[dict, dict] | None = None, compact: dict | None = None,
    growth_for_paths=None, growth_window=None,
) -> dict:
    """S-02: ``core.priority_cover.rank_group_charges`` (Bezahlt-Pfad)
    vektorisiert ueber die Pfade. ``le_paths`` (Pfad x Spalte) = Scope-Pfad
    ``S<=rank``; ``growth`` (Spalte x Pfad) = Marktfaktor oder eine Funktion,
    die ihn liefert (nur gerufen, wenn ein Pfad etwas anzulasten hat);
    ``higher_unpaid``: Spalte -> Vektor, unbezahlter Teil aller hoeheren Raenge
    (ihre eigene Rechnung; fehlt er, gelten sie als bezahlt -- konservativ).
    Rueckgabe: Spalte -> Vektor. ``compact`` (optional, Laufzeit): erhaelt
    ``active`` (Pfade mit moeglicher Anlastung) und ``charges`` (Spalte x
    aktive Pfade, Zeilen in der Reihenfolge der Rueckgabe); ausserhalb von
    ``active`` ist jede Anlastung 0 und der Scope-Pfad an den eigenen
    Faelligkeiten >= 0. ``growth_for_paths`` (optional, Laufzeit): Funktion der
    aktiven Pfade, die nur deren Marktfaktor liefert (statt ``growth``).
    ``growth_window`` (optional, Laufzeit, Vorrang): Funktion
    ``(aktive Pfade, (lo, hi))``, die nur die Wertspalten ``lo + 1 .. hi``
    liefert (Zeile ``i`` = Spalte ``lo + 1 + i``)."""
    le = np.asarray(le_paths)  # Laufzeit: Gleitkomma erst fuer die aktiven Pfade
    group, higher = due_by_column if due_by_column is not None else rank_due_by_column(rank, liabilities)
    n_cols = int(le.shape[1]) if le.ndim == 2 else 0
    group = {c: v for c, v in group.items() if c < n_cols}
    higher = {c: v for c, v in higher.items() if c < n_cols}
    n_paths = int(le.shape[0]) if le.ndim == 2 else 0
    block = np.zeros((len(group), n_paths), dtype=np.float64)
    out = {column: block[i] for i, column in enumerate(group)}
    if not group:
        return out
    unpaid = {int(c): np.asarray(v, dtype=np.float64) for c, v in (higher_unpaid or {}).items() if int(c) in higher}
    # Laufzeit (exakt): ein Pfad, auf dem S<=rank ab der ersten eigenen
    # Faelligkeit bis zur letzten reservierten Spalte nie negativ ist und jeder
    # hoehere Rang alles bezahlt, zahlt jede eigene Rate ganz (der Scope-Pfad
    # selbst erfuellt alle Bedingungen) -- nur die uebrigen Pfade rechnen.
    first = min(group)
    last = max([max(group)] + [c for c in higher if c > first])
    window = le[:, first:last + 1]
    # Laufzeit (exakt): bei Ganzzahlen ist das ODER der Bits genau dann negativ,
    # wenn ein Wert negativ ist (Vorzeichenbit).
    negative = None
    columns = None
    base_col = max(first - 1, 0)
    if window.dtype.kind == "i":
        short = np.bitwise_or.reduce(window, axis=1) < 0
    else:
        # Laufzeit (dieselben Werte): Spalten ``first - 1 .. last`` einmal
        # transponiert kopieren (Spalte x Pfad) -- die Reduktionen laufen dann
        # ueber zusammenhaengende Zeilen; ``negative`` ist Spalte x Pfad.
        columns = np.ascontiguousarray(le[:, base_col:last + 1].T, dtype=np.float64)
        negative = columns[first - base_col:] < 0
        short = np.logical_or.reduce(negative, axis=0)
    for vector in unpaid.values():
        short |= vector > 0.0
    active = short.nonzero()[0]
    if compact is not None:
        compact["active"] = active
        compact["charges"] = None
    if active.size == 0:
        return out
    # Ein auf den aktiven Pfaden ueberall bezahlter hoeherer Rang ist dasselbe wie
    # eine fehlende Spalte (unbezahlt 0) -- exakt, spart die Bar-Pfad-Rechnung.
    unpaid_active = {c: v[active] for c, v in unpaid.items()}
    unpaid_active = {c: v for c, v in unpaid_active.items() if v.any()}
    evaluated = group
    simple = not unpaid_active and not any(c > first for c in higher)
    if simple:
        # Laufzeit (exakt, ohne Reservierung und ohne offenen hoeheren Rang):
        # bis zur ersten Faelligkeit, an der ein aktiver Pfad negativ ist, wird
        # jede Rate ganz bezahlt und beide Abweichungen bleiben 0 -- die
        # Rechnung beginnt dort (die frueheren Anlastungen sind 0).
        # Laufzeit (exakt): ein nicht aktiver Pfad ist im Fenster nirgends
        # negativ -- die erste Spalte mit einem negativen aktiven Pfad ist die
        # erste Spalte mit einem negativen Pfad ueberhaupt.
        column_negative = (
            (window[active] < 0).any(axis=0) if negative is None else np.logical_or.reduce(negative, axis=1)
        )
        start = first + int(np.argmax(column_negative))
        evaluated = {c: v for c, v in group.items() if c >= start}
    # Laufzeit (dieselben Werte): ``rank_group_charges`` liest ``le`` nur in den
    # Spalten ``lo .. last`` und den Marktfaktor nur in ``lo + 1 .. last``
    # (``lo`` = Spalte vor der ersten eigenen Faelligkeit bzw. dem ersten
    # unbezahlten Betrag eines hoeheren Rangs) -- nur dieses Fenster der
    # aktiven Pfade wird kopiert (elementweise dieselben Gleitkommawerte).
    lo = min([min(evaluated, default=first)] + list(unpaid_active)) - 1
    if lo >= 0 and columns is not None and lo >= base_col:
        scope = _ColumnWindow(columns[lo - base_col:].take(active, axis=1), lo)
    elif lo >= 0:
        scope = _ColumnWindow(np.ascontiguousarray(le[active, lo:last + 1].T, dtype=np.float64), lo)
    else:  # Faelligkeit in Spalte 0: rank_group_charges weist sie ab (ValueError)
        scope = np.asarray(le[active].T, dtype=np.float64)
    if growth_window is not None and lo >= 0:
        picked = growth_window(active, (lo, last))
        grown = None if picked is None else _ColumnWindow(np.asarray(picked, dtype=np.float64), lo + 1)
    elif growth_for_paths is not None or growth_window is not None:
        picked = growth_for_paths(active) if growth_for_paths is not None else growth_window(active, None)
        grown = None if picked is None else np.asarray(picked, dtype=np.float64)
    else:
        if callable(growth):
            growth = growth()
        grown = None if growth is None else np.asarray(growth, dtype=np.float64)[:, active]
    if simple and lo >= 0:
        charges = _simple_paid_path_charges(scope, evaluated, grown)
    else:
        charges = rank_group_charges(
            scope, evaluated, higher, unpaid_active,
            growth=grown, maximum=np.maximum, minimum=np.minimum, where=np.where,
        )
    # Laufzeit (dieselben Werte): Anlastungen der aktiven Pfade kompakt
    # (Spalte x aktive Pfade) und in einem Schritt in den Block.
    dense = np.zeros((len(group), active.size), dtype=np.float64)
    for row, column in enumerate(group):
        value = charges.get(column)
        if value is not None:
            dense[row] = value
    block[:, active] = dense
    if compact is not None:
        compact["charges"] = dense
    return out


def _as_int_tuple(values: Iterable[int] | None) -> tuple[int, ...]:
    return tuple(int(v) for v in (values or ()))


def _batch_identity(goal: GoalLiability) -> tuple:
    """Was ein Ziel im Batch bestimmt (Scope-, Rang- und Pfadbezug)."""
    return (
        str(goal.goal_id),
        int(getattr(goal, "rank", 1) or 1),
        str(goal.target_kind),
        int(goal.target_amount_rappen or 0),
        int(goal.target_year_index or 0),
        _as_int_tuple(goal.liability_path_rappen),
        _as_int_tuple(goal.priority_scope_liability_path_rappen),
        _as_int_tuple(goal.joint_liability_path_rappen),
    )


@dataclass(frozen=True)
class ScopeReplayInputs:
    """Alles, was ``simulate_wealth_paths`` fuer den gemeinsamen Pfad bekam,
    ausser dem Liability-Pfad -- der eingefrorene Replay-Kontext.

    ``joint_liability_path_rappen``: der Liability-Pfad, mit dem der
    gemeinsame Pfad simuliert wurde (Bindung: ein Ziel aus einem anderen
    Batch wird abgewiesen). ``goal_reserve_release_series_rappen``: je
    Ziel-ID die Reserve-Freigaben, die im ``cashflow_series_rappen`` bereits
    enthalten sind und in genau die Abfluesse dieses Ziels fliessen.
    """

    initial_wealth_rappen: int
    weights: np.ndarray
    return_paths: np.ndarray
    cashflow_series_rappen: tuple[int, ...]
    joint_liability_path_rappen: tuple[int, ...] | None = None
    death_year_index_per_path: np.ndarray | None = None
    tax_regime: object | None = None
    dividend_yield_bps_per_bucket: np.ndarray | None = None
    base_calendar_year: int = 2026
    mandate_age_at_start: int | None = None
    is_retired: bool = False
    first_year_tax_months: int = 12  # B3: Zeitanteil des Steuerabzugs in t = 0
    portfolio_factors: np.ndarray | None = None
    goal_reserve_release_series_rappen: tuple[tuple[str, tuple[int, ...]], ...] = ()
    # DYNAMIC-RETIREMENT-PHASE-001: derselbe Jahres-Status wie im gemeinsamen Pfad.
    is_retired_series: tuple[bool, ...] | None = None
    # A-11: Stand des externen Reservekontos je Vermoegensspalte (0..Horizont),
    # ``ReserveFundingLedgerV1.balance_series``. Leer = kein Reservekonto.
    reserve_balance_series_rappen: tuple[int, ...] = ()

    def scope_reserve_balance(
        self, excluded_release_goal_ids: Iterable[str], n_cols: int,
    ) -> np.ndarray | None:
        """A-11: Reservekonto eines Scopes je Vermoegensspalte, oder ``None``.

        Kontostand minus die ab der Spalte noch ausstehenden Freigaben der
        Ziele ausserhalb des Scopes -- wie ``scope_reserve_balance`` im
        Bericht. Mit Todesmaske friert der Stand je Pfad im Todesjahr ein
        (danach fliesst keine Freigabe mehr in den Pfad): Ergebnis dann
        ``(Pfade, Spalten)``, sonst ``(Spalten,)``.
        """
        if not any(self.reserve_balance_series_rappen):
            return None
        n_cols = int(n_cols)
        excluded = frozenset(str(goal_id) for goal_id in excluded_release_goal_ids)
        # Laufzeit (dieselben Werte): reine Funktion der unveraenderlichen
        # Plan-Serien -- im Solver je Auswertung dieselben Objekte.
        death = self.death_year_index_per_path
        cacheable = (
            isinstance(self.reserve_balance_series_rappen, tuple)
            and isinstance(self.goal_reserve_release_series_rappen, tuple)
            and (death is None or (isinstance(death, np.ndarray) and not death.flags.writeable))
        )
        memo_key = (
            id(self.reserve_balance_series_rappen), id(self.goal_reserve_release_series_rappen),
            id(death), excluded, n_cols,
        )
        if cacheable:
            entry = _RESERVE_BALANCE.get(memo_key)
            if entry is not None and entry[0] is self.reserve_balance_series_rappen and (
                entry[1] is self.goal_reserve_release_series_rappen
            ) and entry[2] is death:
                return entry[3]
        balance = self._scope_reserve_balance_uncached(excluded, n_cols)
        if cacheable:
            balance.setflags(write=False)
            if len(_RESERVE_BALANCE) >= 64:
                _RESERVE_BALANCE.pop(next(iter(_RESERVE_BALANCE)))
            _RESERVE_BALANCE[memo_key] = (
                self.reserve_balance_series_rappen, self.goal_reserve_release_series_rappen, death, balance,
            )
        return balance

    def _scope_reserve_balance_uncached(self, excluded: frozenset, n_cols: int) -> np.ndarray:
        series = [int(v) for v in self.reserve_balance_series_rappen[:n_cols]]
        series += [series[-1]] * (n_cols - len(series))
        balance = np.asarray(series, dtype=np.float64)
        withheld = np.zeros(n_cols, dtype=np.float64)
        for goal_id, release in self.goal_reserve_release_series_rappen:
            if str(goal_id) in excluded:
                for index, released in enumerate(release[:n_cols]):
                    withheld[index] += int(released)
        # Spalte c: Freigaben der Jahre t >= c stehen noch aus.
        balance = balance - np.cumsum(withheld[::-1])[::-1]
        if self.death_year_index_per_path is None:
            return balance
        death = np.asarray(self.death_year_index_per_path, dtype=np.int64)
        columns = np.minimum(np.arange(n_cols)[None, :], np.clip(death, 0, n_cols - 1)[:, None])
        return balance[columns]

    def _scope_cashflow(self, excluded_release_goal_ids: Iterable[str]) -> list[int]:
        horizon = int(np.asarray(self.return_paths).shape[1])
        cashflow = list(self.cashflow_series_rappen)
        excluded = {str(goal_id) for goal_id in excluded_release_goal_ids}
        if excluded:
            cashflow = (cashflow + [0] * horizon)[:horizon]
            for goal_id, series in self.goal_reserve_release_series_rappen:
                if str(goal_id) not in excluded:
                    continue
                for index, released in enumerate(series[:horizon]):
                    cashflow[index] -= int(released)
        return cashflow

    def prepare_scope(
        self,
        liability_path_rappen: Sequence[int],
        excluded_release_goal_ids: Iterable[str],
    ) -> tuple[np.ndarray, np.ndarray, int]:
        """``(Cashflow, Liability, erstes abweichendes Jahr)`` eines Scopes.

        Reine Funktion der eingefrorenen Plan-Inputs (Cashflows, gemeinsamer
        Liability-Pfad, Freigaben, Horizont) -- im Solver je Kontext einmal
        berechnet und danach wiederverwendet (Cache nach Inhalt).
        """
        horizon = int(np.asarray(self.return_paths).shape[1])
        excluded = tuple(sorted(str(g) for g in excluded_release_goal_ids))
        path_key = (
            liability_path_rappen if isinstance(liability_path_rappen, tuple)
            else tuple(int(v) for v in liability_path_rappen)
        )
        key = (path_key, excluded)
        # Schneller Weg: dieselben (unveraenderlichen) Tupel-Objekte wie beim
        # letzten Aufruf -> kein Neuaufbau der Inhaltssignatur.
        identity = (
            horizon, id(self.cashflow_series_rappen),
            id(self.joint_liability_path_rappen),
            id(self.goal_reserve_release_series_rappen),
        )
        fast = _PREPARED_BY_IDENTITY.get(identity)
        if fast is not None and fast[0] is self.cashflow_series_rappen and (
            fast[1] is self.joint_liability_path_rappen
        ) and fast[2] is self.goal_reserve_release_series_rappen and isinstance(
            self.cashflow_series_rappen, tuple
        ) and isinstance(self.joint_liability_path_rappen, (tuple, type(None))):
            cache = fast[3]
        else:
            signature = (
                horizon,
                tuple(int(v) for v in self.cashflow_series_rappen),
                None if self.joint_liability_path_rappen is None
                else tuple(int(v) for v in self.joint_liability_path_rappen),
                self.goal_reserve_release_series_rappen,
            )
            cache = _PREPARED_SCOPES.get(signature)
            if cache is None:
                if len(_PREPARED_SCOPES) >= 64:
                    _PREPARED_SCOPES.pop(next(iter(_PREPARED_SCOPES)))
                cache = _PREPARED_SCOPES[signature] = {}
            if len(_PREPARED_BY_IDENTITY) >= 64:
                _PREPARED_BY_IDENTITY.pop(next(iter(_PREPARED_BY_IDENTITY)))
            _PREPARED_BY_IDENTITY[identity] = (
                self.cashflow_series_rappen, self.joint_liability_path_rappen,
                self.goal_reserve_release_series_rappen, cache,
            )
        hit = cache.get(key)
        if hit is not None:
            return hit

        def _padded(values) -> np.ndarray:
            out = np.zeros(horizon, dtype=np.float64)
            arr = np.asarray(list(values or ()), dtype=np.float64)
            n = min(horizon, arr.size)
            out[:n] = arr[:n]
            return out

        cashflow = _padded(self._scope_cashflow(excluded))
        liability = _padded(key[0])
        if self.joint_liability_path_rappen is None:
            divergence = 0
        else:
            differs = (cashflow != _padded(self.cashflow_series_rappen)) | (
                liability != _padded(self.joint_liability_path_rappen)
            )
            divergence = int(np.argmax(differs)) if differs.any() else horizon
        cashflow.setflags(write=False)
        liability.setflags(write=False)
        prepared = (cashflow, liability, divergence)
        cache[key] = prepared
        return prepared

    def simulate_many(
        self,
        scopes: Sequence[tuple[Sequence[int], Iterable[str]]],
        *,
        joint: np.ndarray | None = None,
        stops: Sequence[int] | None = None,
    ) -> list[np.ndarray]:
        """Mehrere Scopes -- auf allen bewerteten Spalten bitidentisch zu einem
        direkten ``simulate``.

        Ohne Steuer ist jeder Pfad unabhaengig (keine Querschnittsstatistik):

        * bis zum ersten Jahr ``t0``, in dem Cashflow oder Liability des
          Scopes vom gemeinsamen Lauf abweichen, sind beide Rekursionen
          Operation fuer Operation identisch -- Spalten ``0..t0`` kommen aus
          ``joint``;
        * ab ``t0`` wird mit genau den Operationen des steuerfreien Kerns
          (``scenario_engine._simulate_wealth_paths_untaxed``) weitergerechnet,
          aber nur bis zur Spalte ``stops[i]`` -- der letzten Spalte, die ein
          Ziel dieses Scopes ueberhaupt liest. Spalten danach sind ``NaN``
          (nie gelesen; ein Fehlzugriff wuerde laut statt still falsch).

        Mit Steuer haengen ``median``/``binned`` vom Querschnitt aller Pfade
        ab -- dann je Scope ein vollstaendiger direkter Aufruf ab Jahr 0.
        """
        scopes = list(scopes)
        if self.tax_regime is not None:
            return [
                self.simulate(path, excluded_release_goal_ids=excluded)
                for path, excluded in scopes
            ]
        return_paths = np.asarray(self.return_paths, dtype=np.float64)
        n_paths, horizon, _buckets = return_paths.shape
        factors = self.portfolio_factors
        if factors is None:
            factors = np.einsum(
                "phb,b->ph", return_paths,
                np.asarray(self.weights, dtype=np.float64).reshape(-1),
            )
        factors = np.asarray(factors, dtype=np.float64)
        death_idx = None
        if self.death_year_index_per_path is not None:
            death_idx = np.asarray(self.death_year_index_per_path, dtype=np.int32)
            if death_idx.shape != (n_paths,):
                raise ValueError(
                    f"death_year_index_per_path must be shape ({n_paths},), got {death_idx.shape}"
                )
        joint_arr = None
        if joint is not None and self.joint_liability_path_rappen is not None:
            candidate = np.asarray(joint, dtype=np.float64)
            if candidate.shape == (n_paths, horizon + 1):
                joint_arr = candidate

        results: list[np.ndarray] = []
        grown = np.empty(n_paths, dtype=np.float64)
        positive = np.empty(n_paths, dtype=bool)
        for index, (path, excluded) in enumerate(scopes):
            cashflow, liability, divergence = self.prepare_scope(path, excluded)
            stop = horizon if stops is None else max(0, min(horizon, int(stops[index])))
            if joint_arr is not None:
                start = min(divergence, stop)
                out = joint_arr.copy()
            else:
                start = 0
                out = np.empty((n_paths, horizon + 1), dtype=np.float64)
                out[:, 0] = float(self.initial_wealth_rappen)
            prev = np.ascontiguousarray(out[:, start])
            for t in range(start, stop):
                np.greater(prev, 0, out=positive)
                np.copyto(grown, prev)
                np.multiply(prev, factors[:, t], out=grown, where=positive)
                nxt = np.empty(n_paths, dtype=np.float64)
                if death_idx is not None:
                    alive = t < death_idx
                    np.add(grown, cashflow[t] * alive, out=nxt)
                    np.subtract(nxt, liability[t] * alive, out=nxt)
                else:
                    np.add(grown, cashflow[t], out=nxt)
                    if liability[t] != 0.0:
                        np.subtract(nxt, liability[t], out=nxt)
                out[:, t + 1] = nxt
                prev = nxt
            if stop < horizon:
                out[:, stop + 1:] = np.nan
            out.setflags(write=False)
            results.append(out)
        return results

    def simulate(
        self,
        liability_path_rappen: Sequence[int] | None,
        *,
        excluded_release_goal_ids: Iterable[str] = (),
    ) -> np.ndarray:
        """Direkter Aufruf von ``simulate_wealth_paths`` (gleiche CRN)."""
        cashflow = self._scope_cashflow(excluded_release_goal_ids)
        return simulate_wealth_paths(
            initial_wealth_rappen=self.initial_wealth_rappen,
            weights=self.weights,
            return_paths=self.return_paths,
            cashflow_series_rappen=cashflow,
            liability_path_rappen=(
                None if liability_path_rappen is None else list(liability_path_rappen)
            ),
            tax_regime=self.tax_regime,
            dividend_yield_bps_per_bucket=self.dividend_yield_bps_per_bucket,
            base_calendar_year=self.base_calendar_year,
            mandate_age_at_start=self.mandate_age_at_start,
            is_retired=self.is_retired,
            first_year_tax_months=self.first_year_tax_months,
            is_retired_series=self.is_retired_series,
            death_year_index_per_path=self.death_year_index_per_path,
            portfolio_factors=self.portfolio_factors,
            retain_scope_context=False,
        )


def retained_replay_inputs(wealth_paths: np.ndarray) -> ScopeReplayInputs | None:
    """Replay-Kontext aus dem festgehaltenen Kontext von ``simulate_wealth_paths``.

    ``None``, wenn ``wealth_paths`` nicht unveraendert (Identitaet) aus
    ``simulate_wealth_paths`` stammt. Ziel-gebundene Reserve-Freigaben sind
    dem festgehaltenen Kontext nicht bekannt (keine); Aufrufer mit solchen
    Freigaben uebergeben ihren Replay-Kontext explizit (Solver).
    """
    context = _retained_context(wealth_paths)
    if context is None:
        return None
    return ScopeReplayInputs(
        initial_wealth_rappen=context["initial_wealth_rappen"],
        weights=context["weights"],
        return_paths=context["return_paths"],
        cashflow_series_rappen=context["cashflow_series_rappen"],
        joint_liability_path_rappen=context["liability_path_rappen"],
        death_year_index_per_path=context["death_year_index_per_path"],
        tax_regime=context["tax_regime"],
        dividend_yield_bps_per_bucket=context["dividend_yield_bps_per_bucket"],
        base_calendar_year=context["base_calendar_year"],
        mandate_age_at_start=context["mandate_age_at_start"],
        is_retired=context["is_retired"],
        first_year_tax_months=context["first_year_tax_months"],
        portfolio_factors=context["portfolio_factors"],
        is_retired_series=context["is_retired_series"],
    )


@dataclass
class PriorityScopeWealth:
    """Vermoegenspfad je Finanzierungs-Scope: gemeinsam + ein Replay je Scope.

    ``joint``: der tatsaechlich simulierte gemeinsame Pfad (alle Abfluesse).
    ``liabilities``: der VOLLE Batch (bestimmt, welche Ziele ausserhalb eines
    Scopes liegen -- auch wenn ein Aufrufer nur ein einzelnes Ziel bewertet).
    Replays werden lazy und genau einmal je eindeutigem Scope gerechnet.
    """

    joint: np.ndarray
    liabilities: Sequence[GoalLiability]
    replay: ScopeReplayInputs | None = None
    _cache: dict = field(default_factory=dict, repr=False)
    _keys: dict = field(default_factory=dict, repr=False)
    _checked: set = field(default_factory=set, repr=False)
    # A-11: Scope-Pfad + Reservekonto je Scope-Schluessel (Vermoegensziele).
    _economic: dict = field(default_factory=dict, repr=False)
    # S-02 (CIO 31.12.): Gruppenanlastung und Bewertungspfad je Rang.
    _reserved: dict = field(default_factory=dict, repr=False)
    # subset(): Bewertungspfade des vollen Wuerfels, erst beim Zugriff auf die
    # Pfadauswahl eingeschraenkt (Laufzeit; Werte identisch).
    _reserved_source: tuple | None = field(default=None, repr=False)
    # True, solange ein aus ``simulate_wealth_paths`` festgehaltener Kontext
    # noch nicht gegen ``joint`` geprueft wurde (Pruefung lazy, beim ersten
    # abweichenden Scope).
    _retained_unverified: bool = field(default=False, repr=False)
    # Strukturgroessen des Batches (``_batch_memo``), je Objekt einmal
    # nachgeschlagen (Laufzeit: der Identitaetsschluessel kostet je Aufruf).
    _memo: dict | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.replay is None:
            retained = retained_replay_inputs(self.joint)
            if retained is None:
                return
            self.replay = retained
            self._retained_unverified = True
            return
        # Schluessel und Batch-Pruefung je (Liability-Liste, Freigaben,
        # gemeinsamer Pfad) nur einmal -- im Solver entsteht je Auswertung ein
        # neues Objekt fuer denselben Batch.
        signature = (
            self.replay.goal_reserve_release_series_rappen,
            None if self.replay.joint_liability_path_rappen is None
            else tuple(self.replay.joint_liability_path_rappen),
        )
        entry = _BATCH_KEYS.get(id(self.liabilities))
        if entry is not None and entry[0] is self.liabilities and entry[1] == signature:
            self._keys = entry[2]
            self._checked = entry[3]
            return
        if len(_BATCH_KEYS) >= 64:
            _BATCH_KEYS.pop(next(iter(_BATCH_KEYS)))
        _BATCH_KEYS[id(self.liabilities)] = (
            self.liabilities, signature, self._keys, self._checked,
        )

    def _batch(self) -> dict:
        memo = self._memo
        if memo is None:
            memo = self._memo = _batch_memo(self.liabilities)
        return memo

    @property
    def replay_count(self) -> int:
        return len(self._cache)

    def _scope_key(self, goal: GoalLiability):
        """``(scope_path, entfallende Freigaben)`` oder None (Scope = gemeinsamer Pfad); je Objekt gecacht."""
        entry = self._keys.get(id(goal))
        if entry is not None and entry[0] is goal:
            return entry[1]
        key = None
        if _scope_differs(goal):
            # Schluessel = was die Simulation tatsaechlich bestimmt: der
            # Scope-Liability-Pfad und die mit ihm entfallenden Reserve-
            # Freigaben. Ein Rang ohne eigene Abfluesse (z.B. reines
            # Vermoegensziel) teilt so den Replay des naechsthoeheren Rangs.
            released = {
                str(goal_id)
                for goal_id, _series in (
                    self.replay.goal_reserve_release_series_rappen if self.replay else ()
                )
            }
            excluded = tuple(
                goal_id for goal_id in self._excluded_ids(int(getattr(goal, "rank", 1) or 1))
                if goal_id in released
            )
            key = (_as_int_tuple(goal.priority_scope_liability_path_rappen), excluded)
        self._keys[id(goal)] = (goal, key)
        return key

    def _needed_column(self, key, n_cols: int) -> int:
        """Letzte Vermoegensspalte, die ein Ziel mit Scope ``key`` liest.

        Dieselben Spalten wie die Bewertung in ``objective``/``goal_attribution``
        (Faelligkeiten, Zieljahr, Renditehorizont); unbekannte Zielarten lesen
        konservativ den ganzen Pfad.
        """
        needed = 0
        for goal in self.liabilities:
            if self._scope_key(goal) == key:
                needed = max(needed, _last_read_column(goal, n_cols), self._reserved_last_column(goal, n_cols))
        return needed

    def _needed_columns(self, keys, n_cols: int) -> list[int]:
        """``_needed_column`` fuer alle ``keys`` in einem Durchgang (Laufzeit;
        dieselben Werte: je Ziel der eigene Scope bis zur letzten gelesenen
        bzw. reservierten Spalte); je Batch, Schluesseln und Spaltenzahl einmal."""
        memo = self._batch()
        memo_key = ("needed", tuple(keys), int(n_cols), tuple(self._scope_key(goal) for goal in self.liabilities))
        hit = memo.get(memo_key)
        if hit is None:
            hit = memo[memo_key] = self._needed_columns_uncached(keys, n_cols)
        return list(hit)

    def _needed_columns_uncached(self, keys, n_cols: int) -> list[int]:
        needed: dict = {}
        reserved_by_rank: dict[int, int] = {}
        for goal in self.liabilities:
            reserved = 0
            if goal.target_kind in _EXPENSE_KINDS:
                rank = _rank(goal)
                if rank not in reserved_by_rank:
                    reserved_by_rank[rank] = self._reserved_last_column(goal, n_cols)
                reserved = reserved_by_rank[rank]
            key = self._scope_key(goal)
            needed[key] = max(needed.get(key, 0), _last_read_column(goal, n_cols), reserved)
        return [needed.get(key, 0) for key in keys]

    def _reserved_last_column(self, goal: GoalLiability, n_cols: int) -> int:
        """S-02: ein Ausgabenziel liest seinen Scope bis zur letzten Faelligkeit
        aller Ziele mit Rang <= eigenem Rang (reservierte kuenftige Zahlungen)."""
        if goal.target_kind not in _EXPENSE_KINDS:
            return 0
        rank = _rank(goal)
        return max((_last_read_column(other, n_cols) for other in self.liabilities
                    if other.target_kind in _EXPENSE_KINDS and _rank(other) <= rank), default=0)

    def rank_charges(self, goal: GoalLiability) -> dict:
        """S-02 (CIO 31.12./01.01.): unbezahlter Gruppenbetrag je Faelligkeit
        des Rangs von ``goal`` (Vektor ueber die Pfade), ``core.priority_cover``:
        Bezahlt-Pfad des Rangs r auf seinem Scope-Pfad; die hoeheren Raenge
        gehen mit ihrem unbezahlten Teil aus ihrer eigenen Rechnung ein
        (rekursiv, je Rang einmal gerechnet)."""
        rank = _rank(goal)
        hit = self._reserved_lookup(("charges", rank))
        if hit is not None:
            return hit
        struct = _rank_struct(self.liabilities, rank, self._batch())
        higher_unpaid: dict = {}
        for representative in struct["higher_representatives"]:
            charges = self.rank_charges(representative)
            done = self._reserved.get(("compact", _rank(representative)))
            if done is not None and done.get("active") is not None and done["active"].size == 0:
                # Laufzeit (exakt): ohne aktiven Pfad ist der hoehere Rang
                # ueberall bezahlt (unbezahlt 0 = fehlende Spalte).
                continue
            for column, value in charges.items():
                higher_unpaid[column] = higher_unpaid[column] + value if column in higher_unpaid else value
        due = struct["due"]
        compact: dict = {}
        charges = rank_charges_on_paths(
            self.funding_paths(goal), rank, self.liabilities, growth_window=self._growth_columns,
            higher_unpaid=higher_unpaid, due_by_column=due, compact=compact,
        )
        self._reserved[("charges", rank)] = charges
        self._reserved[("compact", rank)] = compact
        return charges

    def _reserved_lookup(self, key: tuple):
        hit = self._reserved.get(key)
        if hit is not None or self._reserved_source is None:
            return hit
        source, index, shared = self._reserved_source
        value = source.get(key)
        if value is None:
            return None
        if isinstance(value, dict):
            hit = {column: _pick(np.asarray(v), index) if np.ndim(v) else v for column, v in value.items()}
        else:
            ref = shared.get(id(value), _MISSING)
            if ref is _MISSING:
                hit = _pick(value, index)
            elif ref is _JOINT_REF:
                hit = self.joint
            else:
                hit = self._cache[ref]
        self._reserved[key] = hit
        return hit

    def _growth_columns(self, active=None, window: tuple[int, int] | None = None) -> np.ndarray | None:
        """Marktfaktor je Wertspalte und Pfad (Spalte u: u-1 -> u), derselbe wie
        im Replay (``simulate_many``); None ohne Replay-Kontext (0 %).
        ``window = (lo, hi)`` (mit ``active``, Laufzeit): nur die Spalten
        ``lo + 1 .. hi`` (Zeile ``i`` = Spalte ``lo + 1 + i``)."""
        replay = self.replay
        if replay is None:
            return None
        hit = self._reserved.get(("growth",))
        if hit is not None:
            if window is not None and active is not None:
                return hit[window[0] + 1:window[1] + 1][:, active]
            return hit if active is None else hit[:, active]
        factors = replay.portfolio_factors
        if factors is not None and active is not None and window is not None:
            # Laufzeit (dieselben Werte): Faktorspalte u - 1 ist Wertspalte u.
            return np.asarray(factors, dtype=np.float64)[active, window[0]:window[1]].T
        if factors is not None and active is not None:
            # Laufzeit (dieselben Werte): nur die Spalten der aktiven Pfade.
            picked = np.asarray(factors, dtype=np.float64)[active]
            return np.concatenate([np.ones((1, picked.shape[0])), picked.T], axis=0)
        if factors is None:
            factors = np.einsum(
                "phb,b->ph", np.asarray(replay.return_paths, dtype=np.float64),
                np.asarray(replay.weights, dtype=np.float64).reshape(-1),
            )
        factors = np.asarray(factors, dtype=np.float64)
        growth = np.concatenate([np.ones((1, factors.shape[0])), factors.T], axis=0)
        self._reserved[("growth",)] = growth
        return growth if active is None else growth[:, active]

    def _reserved_paths(self, goal: GoalLiability) -> np.ndarray:
        """Bewertungspfad eines Ausgabenziels (S-02, CIO 31.12.): an jeder
        Faelligkeit der Ranggruppe ``-unbezahlter Gruppenbetrag``, wo etwas
        unbezahlt bleibt, sonst ``max(0, Scope-Pfad)``; uebrige Spalten = der
        Scope-Pfad. ``>= 0`` an allen eigenen Faelligkeiten <=> jede eigene
        Zahlung gedeckt <=> Fehlbetrag 0 auf dem Pfad -- dieselbe Definition
        wie Faecher und Fehlbetrag (``objective._goal_probability_core``
        unveraendert). Ohne Aenderung: der Scope-Pfad selbst (identisch)."""
        rank = _rank(goal)
        hit = self._reserved_lookup(("paths", rank))
        if hit is not None:
            return hit
        paths = self.funding_paths(goal)
        if _rank_struct(self.liabilities, rank, self._batch())["top_alone"]:
            # Oberster Rang, allein in seiner Gruppe: ``>= 0`` an jeder eigenen
            # Faelligkeit <=> keine Anlastung (priority_cover, Defizit zuerst
            # getilgt) -- der Scope-Pfad selbst, ohne Rechnung (Laufzeit).
            self._reserved[("paths", rank)] = paths
            return paths
        out = paths
        base = np.asarray(paths)
        charges = self.rank_charges(goal)
        compact = self._reserved.get(("compact", rank))
        if charges and compact is not None:
            # Laufzeit (dieselben Werte): nur die aktiven Pfade -- ausserhalb ist
            # jede Anlastung 0 und der Pfad an den Faelligkeiten >= 0 (unveraendert).
            active = compact["active"]
            if active.size:
                cols = _due_columns(self.liabilities, rank, charges, self._batch())
                charge = compact["charges"].T  # aktive Pfade x Spalte
                out = np.array(base, dtype=np.float64, copy=True)
                # Laufzeit (dieselben Werte): zusammenhaengende Faelligkeiten
                # als Spaltenbereich, sonst ein Index-Gitter.
                where = (active, cols) if isinstance(cols, slice) else np.ix_(active, cols)
                current = out[where]
                np.maximum(current, 0.0, out=current)
                np.copyto(current, -charge, where=charge > 0.0)
                out[where] = current
                out.setflags(write=False)
        elif charges:
            # alle Faelligkeitsspalten in einem Schritt (Laufzeit; Werte wie je
            # Spalte); geaendert werden nur Pfade mit Anlastung oder negativem Wert.
            cols = np.fromiter(charges, dtype=np.intp, count=len(charges))
            charge = np.stack([np.asarray(charges[c], dtype=np.float64) for c in charges])  # Spalte x Pfad
            current = base[:, cols].T
            unpaid = charge > 0.0
            touched = np.flatnonzero(unpaid.any(axis=0) | (current < 0).any(axis=0))
            if touched.size:
                out = np.array(base, dtype=np.float64, copy=True)
                sub_current = np.maximum(np.asarray(current[:, touched], dtype=np.float64), 0.0)
                out[np.ix_(touched, cols)] = np.where(unpaid[:, touched], -charge[:, touched], sub_current).T
                out.setflags(write=False)
        self._reserved[("paths", rank)] = out
        return out

    def _excluded_ids(self, rank: int) -> list[str]:
        return sorted({
            str(other.goal_id) for other in self.liabilities
            if int(getattr(other, "rank", 1) or 1) > rank
        })

    def _check_batch(self, goal: GoalLiability, replay: ScopeReplayInputs) -> None:
        if id(goal) in self._checked:
            return
        joint_path = _as_int_tuple(goal.joint_liability_path_rappen)
        bound = replay.joint_liability_path_rappen
        if bound is not None:
            horizon = max(len(joint_path), len(bound))
            if (joint_path + (0,) * horizon)[:horizon] != (tuple(bound) + (0,) * horizon)[:horizon]:
                raise PriorityScopeUnavailableError(
                    f"Ziel {goal.goal_id!r} stammt aus einem anderen Liability-"
                    "Batch als der gemeinsame Pfad (joint_liability_path weicht ab)."
                )
        self._checked.add(id(goal))

    def for_goal(self, goal: GoalLiability) -> np.ndarray:
        """Der fuer ``goal`` massgebliche Vermoegenspfad.

        A-11: ein Vermoegensziel liest den Scope-Pfad plus das Reservekonto
        des Scopes (wirtschaftlicher Gesamtwert, wie der Bericht); alle
        anderen Zielarten den Scope-Pfad allein.
        """
        if goal.target_kind in _EXPENSE_KINDS:
            return self._reserved_paths(goal)
        if goal.target_kind != "wealth_at_t":
            return self.funding_paths(goal)
        return self._with_reserve_account(self._scope_key(goal), goal)

    def plan_paths(self, goal: GoalLiability) -> np.ndarray:
        """Gemeinsamer Pfad fuer die Plan-Solvenz (alle Ziele, alle Freigaben).

        A-11: fuer ein Vermoegensziel inklusive des ganzen Reservekontos (im
        Plan-Scope liegt kein Ziel ausserhalb), sonst der gemeinsame Pfad.
        """
        if goal.target_kind != "wealth_at_t":
            return self.joint
        return self._with_reserve_account(None, None)

    def _with_reserve_account(self, key, goal: GoalLiability | None) -> np.ndarray:
        """Scope-Pfad ``key`` (None = gemeinsamer Pfad) plus Reservekonto des Scopes."""
        hit = self._economic.get(key)
        if hit is not None:
            return hit
        paths = self.joint if key is None else self.funding_paths(goal)
        balance = None if self.replay is None else self.replay.scope_reserve_balance(
            key[1] if key is not None else (), int(np.asarray(paths).shape[1]),
        )
        if balance is None:
            return paths
        paths = np.asarray(paths, dtype=np.float64)
        out = paths + _rows_of(balance, paths.shape)
        out.setflags(write=False)
        self._economic[key] = out
        return out

    def funding_paths(self, goal: GoalLiability) -> np.ndarray:
        """Scope-Pfad ohne Reservekonto (gemeinsamer Pfad oder direkter Replay).

        Der investierte Pfad, aus dem Abfluesse bezahlt werden: massgeblich
        fuer Ausgabenziele und fuer die Insolvenz-Ursache jeder Zielart (das
        quellengebundene Reservekonto deckt keinen Liquiditaetsengpass).
        """
        key = self._scope_key(goal)
        if key is None:
            return self.joint
        hit = self._cache.get(key)
        if hit is not None:
            return hit
        replay = self.replay
        if replay is None:
            raise PriorityScopeUnavailableError(
                f"Ziel {goal.goal_id!r} (Rang {goal.rank}) hat einen eigenen "
                "Prioritaets-Scope, aber keinen Replay-Kontext. Eine "
                "Rueckwaertsrekonstruktion aus dem gemeinsamen Pfad ist nicht "
                "exakt (Cashflows, Mortalitaet, W2.5, Steuer) und entfaellt."
            )
        if self._retained_unverified:
            # Festgehaltener Kontext: erst nutzen, wenn er den gemeinsamen
            # Pfad exakt reproduziert (Array/Eingaben seither unveraendert).
            self.verify_joint_parity()
            self._retained_unverified = False
        self._check_batch(goal, replay)
        # Alle noch offenen abweichenden Scopes des Batches in einem Lauf
        # (ein Replay je eindeutigem Scope; steuerfrei ab dem ersten abweichenden Jahr).
        pending = {key: goal}
        for other in self.liabilities:
            other_key = self._scope_key(other)
            if other_key is not None and other_key not in self._cache and other_key not in pending:
                self._check_batch(other, replay)
                pending[other_key] = other
        keys = sorted(pending)
        n_cols = int(np.asarray(self.joint).shape[1])
        results = replay.simulate_many(
            [(scope_path, excluded) for scope_path, excluded in keys],
            joint=self.joint,
            stops=self._needed_columns(keys, n_cols),
        )
        for pending_key, result in zip(keys, results):
            self._cache[pending_key] = result
        return self._cache[key]

    def subset(self, index) -> "PriorityScopeWealth":
        """Dieselben Scopes, eingeschraenkt auf die Pfade ``index``.

        Fuer gepaarte Bootstrap-Vergleiche: alle abweichenden Scopes werden
        zuerst auf dem vollen Wuerfel simuliert (die Steuer-Modi ``median``/
        ``binned`` haengen von Querschnittsstatistiken ueber ALLE Pfade ab),
        danach wird nur noch ausgewaehlt. Das Ergebnis hat keinen
        Replay-Kontext mehr.
        """
        for goal in self.liabilities:
            if self._scope_key(goal) is not None or goal.target_kind in _EXPENSE_KINDS:
                # Ausgabenziele auch im gemeinsamen Scope: der S-02-Bewertungspfad
                # braucht den Marktfaktor des Replays (fehlt der Auswahl).
                self.for_goal(goal)
            if goal.target_kind == "wealth_at_t":
                self.for_goal(goal)
                self.plan_paths(goal)
        subset = PriorityScopeWealth(
            joint=_pick(self.joint, index), liabilities=self.liabilities, replay=None,
        )
        # zielwk2 (Phase B, Laufzeit): Auswahl erst beim ersten Zugriff (keine
        # Vorab-Materialisierung aller Scopes je Bootstrap-Stichprobe).
        subset._cache = _IndexedCache(self._cache, index)
        subset._economic = _IndexedCache(self._economic, index)
        # Unveraenderte Bewertungspfade sind der Scope-Pfad selbst: geteilt, nicht kopiert.
        # Verweis per Schluessel statt Closure auf ``subset`` (Laufzeit: kein
        # Referenzzyklus je Stichprobe, der erst vom zyklischen GC frei wird).
        shared = {id(value): key for key, value in self._cache.items()}
        shared[id(self.joint)] = _JOINT_REF
        subset._reserved_source = ({k: v for k, v in self._reserved.items() if k != ("growth",)}, index, shared)
        subset._keys = self._keys
        return subset

    def verify_publication_binding(
        self,
        wealth_paths: np.ndarray,
        liabilities: Sequence[GoalLiability],
    ) -> None:
        """Bindet eine Publikation an genau diesen Wrapper (fail-closed).

        GOAL-ACHIEVABILITY-ATTRIBUTION-001 (Restbefund PR #659): die
        Zielzeilen lesen ``for_goal`` (also ``self.joint`` oder einen Replay
        davon), die Plan-Solvenz liest den separat uebergebenen
        ``wealth_paths``. Beide muessen derselbe Pfad sein -- bit-genau, nicht
        nur im Endwert -- und die publizierten Ziele derselbe Batch, aus dem
        die Scopes gebildet wurden. Sonst stammen Zielzeilen und Plan-Solvenz
        aus zwei verschiedenen Plaenen. Reine Pruefung, keine Rechnung.
        """
        joint = np.asarray(self.joint)
        if wealth_paths is not self.joint and not (
            joint.shape == np.shape(wealth_paths)
            and np.array_equal(joint, wealth_paths, equal_nan=True)
        ):
            raise PriorityScopeUnavailableError(
                "Publizierter gemeinsamer Vermoegenspfad und Scope-Wrapper "
                "stammen nicht aus demselben Plan; keine Zielzeile ohne "
                "eindeutige Pfadquelle."
            )
        if sorted(map(_batch_identity, liabilities)) != sorted(
            map(_batch_identity, self.liabilities)
        ):
            raise PriorityScopeUnavailableError(
                "Publizierte Ziele und Scope-Wrapper stammen aus "
                "verschiedenen Ziel-Batches."
            )

    def verify_joint_parity(self) -> None:
        """Bindet ``joint`` an den Replay-Kontext (fail-closed bei Abweichung).

        Ein gemeinsamer Pfad, der nicht aus genau diesem Kontext stammt, darf
        keine Scope-Replays tragen -- sonst vergleicht die Publikation zwei
        verschiedene Plaene.
        """
        replay = self.replay
        if replay is None or not any(_scope_differs(g) for g in self.liabilities):
            return
        bound = replay.joint_liability_path_rappen
        expected = replay.simulate(None if bound is None else list(bound))
        joint = np.asarray(self.joint, dtype=np.float64)
        if expected.shape != joint.shape or not np.allclose(
            expected, joint, rtol=0.0, atol=1e-6,
        ):
            raise PriorityScopeUnavailableError(
                "Gemeinsamer Vermoegenspfad und Replay-Kontext stimmen nicht "
                "ueberein; Prioritaets-Scopes sind so nicht bewertbar."
            )


def scope_wealth_for(
    wealth_paths: np.ndarray,
    liabilities: Sequence[GoalLiability],
    scope_wealth: PriorityScopeWealth | None,
) -> PriorityScopeWealth:
    """``scope_wealth`` oder ein Kontext-loser Wrapper um ``wealth_paths``.

    Der Wrapper liefert fuer Ziele ohne eigenen Scope den gegebenen Pfad und
    bricht fuer abweichende Scopes fail-closed ab.
    """
    if scope_wealth is not None:
        return scope_wealth
    return PriorityScopeWealth(joint=wealth_paths, liabilities=list(liabilities))


def goal_release_series_from_ledger(ledger, horizon: int) -> tuple[tuple[str, tuple[int, ...]], ...]:
    """Ziel-Freigaben eines ``ReserveFundingLedgerV1`` je Ziel-ID (sortiert)."""
    if ledger is None:
        return ()
    by_goal: dict[str, list[int]] = {}
    for release in getattr(ledger, "releases", ()) or ():
        if str(getattr(release, "destination_kind", "")) != "goal":
            continue
        index = int(release.year_index)
        if not 0 <= index < int(horizon):
            continue
        series = by_goal.setdefault(str(release.destination_id), [0] * int(horizon))
        series[index] += int(release.amount_rappen)
    return tuple((goal_id, tuple(by_goal[goal_id])) for goal_id in sorted(by_goal))


def release_mapping(
    series: Mapping[str, Sequence[int]] | Iterable[tuple[str, Sequence[int]]] | None,
) -> tuple[tuple[str, tuple[int, ...]], ...]:
    """Kanonische, unveraenderliche Form der Freigaben je Ziel."""
    if not series:
        return ()
    items = series.items() if isinstance(series, Mapping) else series
    return tuple(sorted((str(k), _as_int_tuple(v)) for k, v in items))


__all__ = [
    "PRIORITY_SCOPE_POLICY_VERSION",
    "PriorityScopeUnavailableError",
    "PriorityScopeWealth",
    "ScopeReplayInputs",
    "goal_release_series_from_ledger",
    "release_mapping",
    "retained_replay_inputs",
    "scope_wealth_for",
]
