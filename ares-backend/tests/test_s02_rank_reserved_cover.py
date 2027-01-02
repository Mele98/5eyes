"""S-02 (CIO-Entscheide 31.12.2026 / 01.01.2027): Bezahlt-Pfad je Rang.

Befund 31.12. (K3, 0 % Rendite, CHF 1 Mio.): Rang 1 = 8 x 80'000, Rang 2 = 8 x
100'000. Ausgewiesen waren 640'000 + 520'000 gedeckt, mehr als vorhanden.
Befund 01.01. (Pruefer A1207): ab Rang 2 galt eine Rate auf einem dauerhaft
negativen Pfad als bezahlt (P1 S02-LOWER), und ein Zufluss tilgte eine nie
ausgegebene Rate des hoeheren Rangs, worauf der tiefere Rang ihn bekam (H6).

Orakel mit Fraction, unabhaengig von der Produktfunktion (keine Formel des
Blatts, nur Pfadmechanik und Bisektion):

* ``_simulate``: Pfad wie die Simulation -- positives Vermoegen waechst, eine
  Schuld nicht, dann Fluss, dann Zahlungen.
* ``_cash_oracle`` = Orakel des Pruefers A1207 (``a1207/oracle.py``): Raenge
  aufsteigend, je Rang chronologisch gierig; eine Rate ``x`` ist maximal,
  solange jede fixierte Zahlung (hoehere Raenge, eigene fruehere) aus eigenem
  Vermoegen bezahlt bleibt; ein ungedeckter Teil wird NICHT ausgegeben.
* ``_priority_oracle`` = dasselbe mit CIO-Entscheid 2 (K-01-Schuldsemantik
  fuer hoehere Raenge): die Raten hoeherer Raenge sind fuer den tieferen Rang
  voll gebucht, eine unbezahlte bleibt offen und wird von Zufluessen zuerst
  getilgt.
* Invariante je Pfad (Renditen -40 % .. +40 %, Zufluesse UND Fremdabfluesse,
  Startdefizit): zahlt man genau die ausgewiesenen Deckungen aller Raenge, ist
  der Pfad an jeder Zahlung >= 0 -- Summe gedeckt <= Vermoegen + Zufluesse +
  Ertraege - Fremdabfluesse; nie mehr als das Pruefer-Orakel.
"""
from __future__ import annotations

import random
import sys
from fractions import Fraction
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from core.priority_cover import rank_group_charges  # noqa: E402

F = Fraction
_EPS = F(1, 10**9)


def _simulate(start, growth, flow, paid):
    """Wert nach den Zahlungen je Spalte 0..T (``growth[c]``: c-1 -> c)."""
    path = [F(start)]
    for c in range(1, len(growth)):
        prev = path[-1]
        path.append((prev * growth[c] if prev > 0 else prev) + flow[c] - paid.get(c, 0))
    return path


def _greedy(start, growth, flow, groups, *, open_higher_rates_are_debt: bool):
    """Raenge aufsteigend, je Rang chronologisch gierig (Bisektion): ``x`` ist
    maximal, solange jede fixierte Zahlung (hoehere Raenge, eigene fruehere)
    aus eigenem Vermoegen bezahlt bleibt; ein ungedeckter Teil wird nicht
    ausgegeben. ``open_higher_rates_are_debt`` (CIO 2): zusaetzlich reicht der
    Pfad, auf dem die Raten hoeherer Raenge voll gebucht sind, an der eigenen
    Faelligkeit fuer die Zahlung."""
    fixed: dict = {}
    full: dict = {}
    out: dict = {}
    for rank in sorted(groups):
        own: dict = {}
        for t in sorted(groups[rank]):
            due = F(groups[rank][t])

            def ok(x, t=t):
                paid = dict(fixed)
                paid[t] = paid.get(t, 0) + x
                path = _simulate(start, growth, flow, paid)
                if not all(path[c] >= 0 for c, v in paid.items() if v > 0 and c >= t):
                    return False
                if not open_higher_rates_are_debt or x == 0:
                    return True
                booked = dict(full)
                for c, v in own.items():
                    booked[c] = booked.get(c, 0) + v
                booked[t] = booked.get(t, 0) + x
                return _simulate(start, growth, flow, booked)[t] >= 0

            if ok(due):
                x = due
            else:
                lo, hi = F(0), due
                while hi - lo > _EPS:
                    mid = (lo + hi) / 2
                    lo, hi = (mid, hi) if ok(mid) else (lo, mid)
                x = lo
            if x > 0:
                fixed[t] = fixed.get(t, 0) + x
                own[t] = x
            out.setdefault(rank, {})[t] = x
        for c, v in groups[rank].items():
            full[c] = full.get(c, 0) + F(v)
    return out


def _cash_oracle(start, growth, flow, groups):
    return _greedy(start, growth, flow, groups, open_higher_rates_are_debt=False)


def _priority_oracle(start, growth, flow, groups):
    return _greedy(start, growth, flow, groups, open_higher_rates_are_debt=True)


def _covered(start, growth, flow, groups):
    """Gedeckter Betrag je Rang und Spalte ueber die Produktfunktion: Rang r
    auf seinem Scope-Pfad S<=r (alle Raten der Raenge <= r voll gebucht), die
    hoeheren Raenge mit ihrem unbezahlten Teil aus ihrer eigenen Rechnung."""
    out = {}
    flat = all(g == 1 for g in growth[1:])
    higher: dict = {}
    unpaid: dict = {}
    for rank in sorted(groups):
        due_le = dict(higher)
        for c, v in groups[rank].items():
            due_le[c] = due_le.get(c, 0) + v
        le = _simulate(start, growth, flow, due_le)
        charges = rank_group_charges(le, groups[rank], higher, unpaid, growth=None if flat else growth)
        for c, v in charges.items():
            assert 0 <= v <= groups[rank][c]
        out[rank] = {c: F(groups[rank][c]) - F(charges[c]) for c in groups[rank]}
        for c, v in groups[rank].items():
            higher[c] = higher.get(c, 0) + v
            unpaid[c] = unpaid.get(c, 0) + charges[c]
    return out


def _paid_path(start, growth, flow, covered):
    paid: dict = {}
    for by_column in covered.values():
        for c, v in by_column.items():
            paid[c] = paid.get(c, 0) + v
    return paid, _simulate(start, growth, flow, paid)


def _case(rng: random.Random, *, foreign: bool):
    horizon = rng.randint(3, 10)
    growth = [F(1)] + [F(rng.randint(60, 140), 100) for _ in range(horizon)]
    flow = [F(0)] * (horizon + 1)
    for c in range(1, horizon + 1):
        u = rng.random()
        if u < 0.25:
            flow[c] = F(rng.randint(1, 40) * 1_000)
        elif foreign and u < 0.40:
            flow[c] = -F(rng.randint(1, 60) * 1_000)
    groups: dict = {}
    for _ in range(rng.randint(2, 5)):
        rank = rng.randint(1, 3)
        first = rng.randint(1, horizon)
        last = rng.randint(first, horizon) if rng.random() < 0.6 else first
        amount = rng.randint(1, 60) * 1_000
        for c in range(first, last + 1):
            groups.setdefault(rank, {})
            groups[rank][c] = groups[rank].get(c, 0) + amount
    start = rng.randint(0, 250) * 1_000
    if foreign and rng.random() < 0.15:
        start = -rng.randint(1, 50) * 1_000
    return start, growth, flow, groups


def _flat(n):
    return [F(1)] * (n + 1)


def _zero(n):
    return [F(0)] * (n + 1)


# --- Handfaelle (Pruefer A1207, Abschnitt 1b) --------------------------------

def test_k3_rank_two_gets_only_what_remains_after_reserving_rank_one():
    """CIO-Befund: 640'000 + 520'000 bei 1 Mio. -> 640'000 + 360'000; die
    spaetesten Raten von Rang 2 werden zuerst gekuerzt."""
    groups = {1: {c: 80_000 for c in range(1, 9)}, 2: {c: 100_000 for c in range(1, 9)}}
    covered = _covered(1_000_000, _flat(8), _zero(8), groups)
    assert covered[1] == {c: 80_000 for c in range(1, 9)}
    assert covered[2] == {1: 100_000, 2: 100_000, 3: 100_000, 4: 60_000, 5: 0, 6: 0, 7: 0, 8: 0}


def test_h1_equal_rank_same_date_is_one_group_rate():
    covered = _covered(100, _flat(2), _zero(2), {1: {2: 60}, 2: {1: 50}})
    assert covered == {1: {2: 60}, 2: {1: 40}}


def test_h2_later_higher_rank_is_reserved_with_the_path_growth():
    """+10 % p. a., Start 1000; Rang 1 800 in S3, Rang 2 520 in S1:
    Rang 2 = 1100 - 800 / 1.1^2 = 438.84 (exakt als Bruch)."""
    growth = [F(1), F(11, 10), F(11, 10), F(11, 10)]
    covered = _covered(1000, growth, _zero(3), {1: {3: 800}, 2: {1: 520}})
    assert covered[2] == {1: F(1100) - F(800) / F(121, 100)}
    assert covered[1] == {3: 800}


def test_h3_foreign_deficit_is_paid_off_first_on_every_rank():
    """Start -100, Zufluss 30 in S1, Rang 2 30 in S1, Rang 1 50 in S2: beide
    Raenge 0 (vorher Rang 2 = 30 bezahlt auf einem Pfad im Minus)."""
    flow = _zero(2)
    flow[1] = F(30)
    assert _covered(-100, _flat(2), flow, {1: {2: 50}, 2: {1: 30}}) == {1: {2: 0}, 2: {1: 0}}


def test_h3b_permanent_deficit_path_pays_no_lower_rank_rate():
    """Reproduktion P1 (a): Scope-Pfad dauerhaft -1000, Rang 2 faellig 100
    in S1 und S2 -- vorher {1: 0, 2: 0} Anlastung (= 100 % Erfolg)."""
    assert rank_group_charges([-1000, -1000, -1000], {1: 100, 2: 100}, {}) == {1: 100, 2: 100}
    assert rank_group_charges([-1000, -1000, -1000, -1050], {1: 100, 2: 100}, {3: 50}) == {1: 100, 2: 100}


def test_h4_overlapping_streams():
    groups = {1: {2: 100, 3: 100, 4: 100}, 2: {1: 100, 2: 100, 3: 100}}
    assert _covered(400, _flat(4), _zero(4), groups)[2] == {1: 100, 2: 0, 3: 0}


def test_h5_goal_in_the_start_year():
    assert _covered(100, _flat(1), _zero(1), {1: {1: 80}, 2: {1: 50}})[2] == {1: 20}


def test_h6_no_rank_reversal_through_the_debt_semantics():
    """CIO-Entscheid 2. Start 0, Rang 1 100 in S1, Zufluss 100 in S2, Rang 1
    100 in S3, Rang 2 50 in S2. Der Zufluss gehoert Rang 1 (S3); vorher
    Rang 1 = 0 und Rang 2 = 50 (Rangumkehr)."""
    flow = _zero(3)
    flow[2] = F(100)
    groups = {1: {1: 100, 3: 100}, 2: {2: 50}}
    assert _covered(0, _flat(3), flow, groups) == {1: {1: 0, 3: 100}, 2: {2: 0}}
    assert _cash_oracle(0, _flat(3), flow, groups) == {1: {1: 0, 3: 100}, 2: {2: 0}}


def test_h6b_lower_rank_gets_nothing_while_a_higher_rate_is_open():
    """CIO-Entscheid 2, Variante ohne Rang-1-Rate in S3: die unbezahlte
    Rang-1-Rate aus S1 bleibt offen, der Zufluss in S2 tilgt sie zuerst --
    Rang 2 bekommt 0 (das Pruefer-Orakel ohne Schuldsemantik gaebe 50)."""
    flow = _zero(2)
    flow[2] = F(100)
    groups = {1: {1: 100}, 2: {2: 50}}
    assert _covered(0, _flat(2), flow, groups) == {1: {1: 0}, 2: {2: 0}}
    assert _cash_oracle(0, _flat(2), flow, groups)[2] == {2: 50}
    # erst NACH der Tilgung bekommt der tiefere Rang Mittel
    flow[2] = F(130)
    assert _covered(0, _flat(2), flow, groups)[2] == {2: 30}


def test_higher_rank_shortfall_on_its_own_path_is_not_charged_to_the_lower_rank():
    """Hand: Start 100, Rang 2 zahlt 30 in S1, Ausgabe ausserhalb der Ziele
    100 in S2, Rang 1 faellig 50 in S3. Rang 1 bezahlt auf seinem Pfad
    (100, 100, 0, -50) nichts -- das ist nicht Folge von Rang 2, fuer ihn ist
    nichts zu reservieren: Rang 2 gedeckt."""
    assert rank_group_charges([100, 100, 0, -50], {3: 50}) == {3: 50}
    assert rank_group_charges([100, 70, -30, -80], {1: 30}, {3: 50}, {3: 50}) == {1: 0}
    # Rang 1 bezahlt dort 20 (Pfad 100, 100, 20, -30): genau 20 bleiben reserviert
    assert rank_group_charges([100, 100, 20, -30], {3: 50}) == {3: 30}
    assert rank_group_charges([100, 70, -10, -60], {1: 30}, {3: 50}, {3: 30}) == {1: 30}
    # ... und eine Rang-2-Rate, die den Rest nicht beruehrt, ist gedeckt; mit
    # Ausgabe 40 statt 100: Rang 1 ganz (100, 100, 60, 10), Rang 2 zahlt 10
    assert rank_group_charges([100, 100, 60, 10], {3: 50}) == {3: 0}
    assert rank_group_charges([100, 90, 50, 0], {1: 10}, {3: 50}, {3: 0}) == {1: 0}
    assert rank_group_charges([100, 89, 49, -1], {1: 11}, {3: 50}, {3: 0}) == {1: 1}


def test_inflow_only_in_the_lower_scope_belongs_to_the_lower_rank():
    """A-7: eine Tranche, die nur im Scope von Rang 2 fliesst (Reserve an
    Rang 2 gebunden), finanziert Rang 2 -- nicht den hoeheren Rang, der sie auf
    seinem Pfad nie hatte. Start 800, Tranche 200 und Rang 2 300 in S1, Rang 1
    900 in S2 (deckt auf seinem Pfad 800): Rang 2 gedeckt 200."""
    assert rank_group_charges([800, 800, -100], {2: 900}) == {2: 100}
    assert rank_group_charges([800, 700, -200], {1: 300}, {2: 900}, {2: 100}) == {1: 100}


def test_inflow_tranche_of_the_lower_scope_with_a_later_partly_paid_higher_rate():
    """zielwk2 (CIO 8, Mutant M2): wie oben, dazu Rang 1 100 in S3 mit
    Zufluss in S3 (beide Scopes). Reserviert wird nur, was Rang 1 auf seinem
    Pfad bezahlt (S2 800, S3 100 bzw. 60); der unbezahlte Teil (S2 100, S3 40)
    wurde nie ausgegeben. Rang 2: 1'000 - x >= 800 -> gedeckt 200, Anlastung
    100 -- ohne Weitergabe des unbezahlten Teils waeren es 200 bzw. 240."""
    # Zufluss 100 in S3: Rang 1 ganz bezahlt in S3
    assert rank_group_charges([800, 800, -100, -100], {2: 900, 3: 100}) == {2: 100, 3: 0}
    assert rank_group_charges([800, 700, -200, -200], {1: 300}, {2: 900, 3: 100}, {2: 100, 3: 0}) == {1: 100}
    # Zufluss 60 in S3: Rang 1 bezahlt dort 60, 40 bleiben offen
    assert rank_group_charges([800, 800, -100, -140], {2: 900, 3: 100}) == {2: 100, 3: 40}
    assert rank_group_charges([800, 700, -200, -240], {1: 300}, {2: 900, 3: 100}, {2: 100, 3: 40}) == {1: 100}


def test_open_higher_rate_then_inflow_the_lower_rank_gets_the_smaller_of_both_bounds():
    """zielwk2 (CIO 8, Mutanten M2/M3): Rang 1 30 in S1 (Start 0, unbezahlt),
    Zufluss 100 in S2, Rang 1 50 in S3, Rang 2 80 in S2. Zwei Schranken fuer
    Rang 2 in S2: Schuldpfad (offene Rate 30 zuerst getilgt) 100 - 30 = 70;
    Bar-Pfad (Rang 1 in S3 bezahlt, die nie ausgegebene Rate 30 zaehlt nicht)
    x <= 100 - 50 / g3. Ohne Wachstum (g3 = 1) bindet der Bar-Pfad: 50; mit
    g3 = 2 der Schuldpfad: min(70, 75) = 70. Mit Fraction, Orakel gleich."""
    flow = _zero(3)
    flow[2] = F(100)
    groups = {1: {1: 30, 3: 50}, 2: {2: 80}}
    assert _covered(0, _flat(3), flow, groups) == {1: {1: 0, 3: 50}, 2: {2: 50}}
    growth = [F(1), F(1), F(1), F(2)]
    assert _covered(0, growth, flow, groups) == {1: {1: 0, 3: 50}, 2: {2: 70}}
    for g in (_flat(3), growth):
        oracle = _priority_oracle(0, g, flow, groups)
        assert all(abs(oracle[r][c] - v) <= _EPS for r, by in _covered(0, g, flow, groups).items() for c, v in by.items())
    # mit Marktwachstum (Pruefer-Fall, Rang 3 weggelassen): Start 7'000,
    # g = 1.11 / 0.61 / 1.08, Zufluss 33'000 in S2; Rang 1 28'000 in S1 (bezahlt
    # 7'770) und 29'000 in S3, Rang 2 36'000 in S2. Schuldpfad 33'000 - 20'230
    # = 12'770; Bar-Pfad 33'000 - 29'000 / 1.08 = 166'000/27 -> bindet.
    growth = [F(1), F(111, 100), F(61, 100), F(27, 25)]
    flow = [F(0), F(0), F(33_000), F(0)]
    groups = {1: {1: 28_000, 3: 29_000}, 2: {2: 36_000}}
    assert F(33_000) - F(29_000) / F(108, 100) == F(166_000, 27)
    assert _covered(7_000, growth, flow, groups) == {1: {1: F(7_770), 3: F(29_000)}, 2: {2: F(166_000, 27)}}


def test_property_open_higher_rate_inflow_and_later_higher_rate_equal_the_oracle():
    """zielwk2 (CIO 8, Mutanten M2/M3): 200 gezielte Pfade der Form «Rang 1
    in S1 teilweise offen, Zufluss, Rang 2 dazwischen, Rang 1 spaeter» mit
    Renditen -40 % .. +40 %: gleich dem Orakel mit Schuldsemantik; in beiden
    Schranken (Schuld- und Bar-Pfad) bindet jede mindestens einmal."""
    rng = random.Random(20270101)
    binding = {"schuld": 0, "bar": 0}
    for _ in range(200):
        horizon = rng.randint(3, 6)
        growth = [F(1)] + [F(rng.randint(60, 140), 100) for _ in range(horizon)]
        flow = _zero(horizon)
        inflow_at = rng.randint(2, horizon - 1)
        flow[inflow_at] = F(rng.randint(20, 120) * 1_000)
        start = rng.randint(0, 40) * 1_000
        groups = {1: {1: start + rng.randint(1, 40) * 1_000,
                      rng.randint(inflow_at + 1, horizon): rng.randint(1, 60) * 1_000},
                  2: {rng.randint(inflow_at, horizon): rng.randint(1, 80) * 1_000}}
        covered = _covered(start, growth, flow, groups)
        oracle = _priority_oracle(start, growth, flow, groups)
        for rank, by in covered.items():
            for c, v in by.items():
                assert abs(oracle[rank][c] - v) <= 2 * _EPS, (rank, c, v, oracle[rank][c])
        (col, due), = groups[2].items()
        booked = dict(groups[1])
        booked[col] = booked.get(col, 0) + covered[2][col]
        if 0 < covered[2][col] < due:
            if _simulate(start, growth, flow, booked)[col] <= _EPS:
                binding["schuld"] += 1
            else:
                binding["bar"] += 1
    assert binding["schuld"] and binding["bar"], binding


def test_missed_own_rate_is_not_spent_but_a_foreign_deficit_is_debt():
    """Eigene Rate: der unbezahlte Teil wurde nie ausgegeben. Fremddefizit:
    wird zuerst getilgt. Oberster Rang, Ganzzahlen ohne Wachstum exakt."""
    # Start 0, Rate 30 in S1 (unbezahlt), Zufluss 100 in S2, Rate 100 in S3
    assert rank_group_charges([0, -30, 70, -30], {1: 30, 3: 100}) == {1: 30, 3: 0}
    # Start 100, Rate 130 in S1 (30 fehlen), Zufluss 30 und Rate 100 in S2
    assert rank_group_charges([100, -30, -100], {1: 130, 2: 100}) == {1: 30, 2: 70}
    # Fremdabfluss 50 in S1 auf Start 20 (Defizit 30), Zufluss 40 in S2, Rate 40 in S2
    assert rank_group_charges([20, -30, -30], {2: 40}) == {2: 30}


def test_success_iff_no_charge_iff_scope_path_nonnegative_for_the_top_rank():
    """Oberster Rang: ganz gedeckt <=> Scope-Pfad an jeder eigenen
    Faelligkeit >= 0 (unveraenderte Erfolgsregel der Basis)."""
    assert rank_group_charges([50, 10, 0, 5], {1: 40, 2: 10, 3: 5}) == {1: 0, 2: 0, 3: 0}
    assert rank_group_charges([50, 10, -1, 5], {1: 40, 2: 11, 3: 5})[2] == 1


# --- Eigenschaften gegen das Orakel (300 von 300 Pfaden je Klasse) ----------

@pytest.mark.parametrize("foreign", [False, True], ids=["zufluesse", "fremdabfluesse"])
def test_property_against_the_reviewer_oracle_on_300_paths(foreign):
    """Je Pfad und je Rang: (1) gleich dem Orakel mit Schuldsemantik fuer hoehere
    Raenge (CIO 2), (2) nie mehr als das Pruefer-Orakel, (3) Invariante:
    zahlt man genau die Deckungen, ist der Pfad an jeder Zahlung >= 0,
    (4) Erfolg <=> keine Anlastung <=> Fehlbetrag 0. Keine ``abs()``:
    Fremdabfluesse und Startdefizit sind drin."""
    checked = below_cash_oracle = 0
    negative_paths = 0
    for seed in range(300):
        rng = random.Random(seed * 7 + (1 if foreign else 0))
        start, growth, flow, groups = _case(rng, foreign=foreign)
        negative_paths += int(start < 0 or any(f < 0 for f in flow))
        covered = _covered(start, growth, flow, groups)
        priority = _priority_oracle(start, growth, flow, groups)
        cash = _cash_oracle(start, growth, flow, groups)
        for rank, by_column in groups.items():
            for c, due in by_column.items():
                assert abs(covered[rank][c] - priority[rank][c]) <= 2 * _EPS, (seed, rank, c)
                assert covered[rank][c] <= cash[rank][c] + 2 * _EPS, (seed, rank, c)
                assert 0 <= covered[rank][c] <= due
            full = all(covered[rank][c] == due for c, due in by_column.items())
            shortfall = sum(F(due) - covered[rank][c] for c, due in by_column.items())
            assert full == (shortfall == 0)
            below_cash_oracle += int(sum(covered[rank].values()) < sum(cash[rank].values()) - F(1, 100))
        paid, path = _paid_path(start, growth, flow, covered)
        assert all(path[c] >= 0 for c, v in paid.items() if v > 0), (seed, path)
        checked += 1
    assert checked == 300
    if foreign:
        assert negative_paths > 100  # die Klasse enthaelt wirklich Fremdabfluesse


@pytest.mark.parametrize("seed", range(60))
def test_property_flat_paths_without_flows_end_at_the_remaining_wealth(seed):
    """0 % Rendite, keine Fluesse: keine Kuerzung ohne Not -- der Plan mit
    den Deckungen endet genau bei max(0, Start - Summe aller Raten) und
    deckt hoechstens den Start."""
    rng = random.Random(20_000 + seed)
    start, growth, flow, groups = _case(rng, foreign=False)
    growth = _flat(len(growth) - 1)
    flow = _zero(len(flow) - 1)
    covered = _covered(start, growth, flow, groups)
    _paid, path = _paid_path(start, growth, flow, covered)
    total = sum(sum(v.values()) for v in groups.values())
    assert path[-1] == max(0, start - total)
    assert sum(sum(v.values()) for v in covered.values()) <= start


def test_vectorised_form_equals_the_per_path_form():
    """numpy (alle Pfade als Vektor) = ein Pfad (Fraction)."""
    np = pytest.importorskip("numpy")
    rng = random.Random(7)
    hits = 0
    for _ in range(40):
        start, growth, flow, groups = _case(rng, foreign=True)
        per_path = _covered(start, growth, flow, groups)
        unpaid: dict = {}
        for rank in sorted(groups):
            due_le = {}
            higher = {}
            for other, by_column in groups.items():
                for c, v in by_column.items():
                    if other <= rank:
                        due_le[c] = due_le.get(c, 0) + v
                    if other < rank:
                        higher[c] = higher.get(c, 0) + v
            le = np.array([[float(v)] for v in _simulate(start, growth, flow, due_le)])
            grown = np.array([[float(g)] for g in growth])
            vector = rank_group_charges(le, groups[rank], higher, {c: np.array([v]) for c, v in unpaid.items()},
                                        growth=grown, maximum=np.maximum, minimum=np.minimum, where=np.where)
            for c, v in vector.items():
                unpaid[c] = unpaid.get(c, 0.0) + float(np.asarray(v).reshape(-1)[0])
            for c, paid in per_path[rank].items():
                charge = float(groups[rank][c] - paid)
                assert float(np.asarray(vector[c]).reshape(-1)[0]) == pytest.approx(charge, abs=1e-6)
                hits += int(charge > 0)
    assert hits > 20


def test_solver_entry_point_equals_the_per_path_form():
    """``priority_scope.rank_charges_on_paths`` (nur Pfade mit Anlastung
    gerechnet) = Produktfunktion je Pfad, mit und ohne Fremdabfluesse."""
    np = pytest.importorskip("numpy")
    from types import SimpleNamespace

    from services.optimizer.priority_scope import rank_charges_on_paths

    rng = random.Random(11)
    hits = 0
    for _ in range(40):
        start, growth, flow, groups = _case(rng, foreign=True)
        horizon = len(growth) - 1
        per_path = _covered(start, growth, flow, groups)
        liabilities = [SimpleNamespace(target_kind="cashflow_in_year", rank=rank,
                                       liability_path_rappen=tuple(by_column.get(t + 1, 0) for t in range(horizon)))
                       for rank, by_column in groups.items()]
        grown = np.array([[float(g)] for g in growth])
        unpaid: dict = {}
        for rank in sorted(groups):
            due_le = {}
            for other, by_column in groups.items():
                if other <= rank:
                    for c, v in by_column.items():
                        due_le[c] = due_le.get(c, 0) + v
            le = np.array([[float(v) for v in _simulate(start, growth, flow, due_le)]])
            vector = rank_charges_on_paths(le, rank, liabilities, growth=lambda: grown, higher_unpaid=unpaid)
            for c, v in vector.items():
                unpaid[c] = unpaid[c] + v if c in unpaid else v
            for c, paid in per_path[rank].items():
                charge = float(groups[rank][c] - paid)
                assert float(vector[c][0]) == pytest.approx(charge, abs=1e-6)
                hits += int(charge > 0)
    assert hits > 20


def test_solver_runtime_shortcuts_are_bit_identical_to_the_per_path_product_rule():
    """zielwk2 Phase B (Laufzeit): die Abkuerzungen in ``rank_charges_on_paths``
    (nur aktive Pfade, Beginn an der ersten negativen Faelligkeit, ueberall
    bezahlter hoeherer Rang = keine Spalte, Marktfaktor nur der aktiven Pfade)
    und im Blatt (Bar-Pfad = Schuld-Pfad ohne Reservierung) aendern KEIN Bit:
    viele Pfade je Fall gegen ``rank_group_charges`` je Pfad in Python-Gleitkomma."""
    np = pytest.importorskip("numpy")
    from types import SimpleNamespace

    from services.optimizer.priority_scope import rank_charges_on_paths

    rng = random.Random(20270101)
    charged = same_mode = 0
    for _ in range(25):
        _start, _growth, _flow, groups = _case(rng, foreign=True)
        horizon = max(max(by_column) for by_column in groups.values())
        liabilities = [SimpleNamespace(target_kind="cashflow_in_year", rank=rank,
                                       liability_path_rappen=tuple(by_column.get(t + 1, 0) for t in range(horizon)))
                       for rank, by_column in groups.items()]
        n_paths = 24
        growth = np.ones((horizon + 1, n_paths))
        growth[1:] = np.array([[rng.randint(60, 140) / 100 for _ in range(n_paths)] for _ in range(horizon)])
        unpaid_vec: dict = {}
        unpaid_path = [dict() for _ in range(n_paths)]
        for rank in sorted(groups):
            due_le: dict = {}
            for other, by_column in groups.items():
                if other <= rank:
                    for c, v in by_column.items():
                        due_le[c] = due_le.get(c, 0) + v
            le = np.empty((n_paths, horizon + 1))
            for k in range(n_paths):
                flow = [0.0] + [float(rng.choice((0, 0, 20_000, -30_000))) for _ in range(horizon)]
                path = [float(rng.randint(0, 150) * 1_000)]
                for c in range(1, horizon + 1):
                    prev = path[-1]
                    path.append((prev * growth[c, k] if prev > 0 else prev) + flow[c] - due_le.get(c, 0))
                le[k] = path
            vector = rank_charges_on_paths(le, rank, liabilities, growth_for_paths=lambda active: growth[:, active],
                                           higher_unpaid=unpaid_vec)
            higher = {}
            for other, by_column in groups.items():
                if other < rank:
                    for c, v in by_column.items():
                        higher[c] = higher.get(c, 0) + v
            same_mode += int(not any(c > min(groups[rank]) for c in higher))
            for k in range(n_paths):
                expected = rank_group_charges(
                    [float(v) for v in le[k]], groups[rank], higher,
                    {c: float(v) for c, v in unpaid_path[k].items()}, growth=[float(g) for g in growth[:, k]])
                for c, value in expected.items():
                    assert float(vector[c][k]) == value, (rank, c, k)
                    charged += int(value > 0)
            for c, v in vector.items():
                unpaid_vec[c] = unpaid_vec[c] + v if c in unpaid_vec else v
                for k in range(n_paths):
                    unpaid_path[k][c] = unpaid_path[k].get(c, 0.0) + float(v[k])
    assert charged > 100 and same_mode > 10


def test_solver_publication_reserves_the_later_higher_rank_payment():
    """Solver-Kanal (publish_goal_achievability auf PriorityScopeWealth), Hand:
    Start 100, 0 % Rendite. Rang 1 faellig 80 im Jahr 3, Rang 2 faellig 50 im
    Jahr 1. Nach Reservierung der 80 bleiben 20 -> Rang 2 gedeckt 20,
    Fehlbetrag 30, Erfolg 0."""
    import numpy as np

    from test_goal_attribution_priority_replay_contracts import _goal

    from services.optimizer.goal_attribution import publish_goal_achievability
    from services.optimizer.goal_liabilities import goals_to_liabilities
    from services.optimizer.priority_scope import PriorityScopeWealth, ScopeReplayInputs
    from services.optimizer.scenario_engine import N_BUCKETS, simulate_wealth_paths

    first = _goal(goal_id="erst", amount=80, rank=1, hardness="Hart")
    first.horizon_years = 3
    second = _goal(goal_id="zweit", amount=50, rank=2, hardness="Hart")
    liabilities = goals_to_liabilities([first, second], horizon_years=3)
    joint_liability = tuple(liabilities[0].joint_liability_path_rappen)
    weights = np.full(N_BUCKETS, 1.0 / N_BUCKETS)
    returns = np.ones((50, 3, N_BUCKETS))
    joint = simulate_wealth_paths(initial_wealth_rappen=100, weights=weights, return_paths=returns,
                                  cashflow_series_rappen=[0, 0, 0], liability_path_rappen=list(joint_liability))
    scopes = PriorityScopeWealth(joint=joint, liabilities=liabilities, replay=ScopeReplayInputs(
        initial_wealth_rappen=100, weights=weights, return_paths=returns, cashflow_series_rappen=(0, 0, 0),
        joint_liability_path_rappen=joint_liability))
    rows = {row.get("goal_id"): row for row in publish_goal_achievability(joint, liabilities, 100, scope_wealth=scopes)}
    assert joint[0].tolist() == [100, 50, 50, -30]
    assert rows["erst"]["probability"] == 1.0 and rows["erst"]["shortfall_p25_rappen"] == 0
    assert rows["zweit"]["probability"] == 0.0 and rows["zweit"]["shortfall_p25_rappen"] == 30
    assert 80 + (50 - rows["zweit"]["shortfall_p25_rappen"]) <= 100  # Invariante


def test_solver_publication_lower_rank_on_a_foreign_deficit_is_not_reached():
    """Solver-Kanal, P1 S02-LOWER: Start 0, Ausgabe ausserhalb der Ziele 100
    im Jahr 1 (Defizit), Zufluss 60 im Jahr 2; Rang 1 faellig 10 im Jahr 3,
    Rang 2 faellig 50 im Jahr 2. Auf dem Pfad fehlen im Jahr 2 noch 40 --
    Rang 2 ist nie erreicht (vorher: Defizitzuwachs 0 -> «bezahlt»)."""
    import numpy as np

    from test_goal_attribution_priority_replay_contracts import _goal

    from services.optimizer.goal_attribution import publish_goal_achievability
    from services.optimizer.goal_liabilities import goals_to_liabilities
    from services.optimizer.priority_scope import PriorityScopeWealth, ScopeReplayInputs
    from services.optimizer.scenario_engine import N_BUCKETS, simulate_wealth_paths

    first = _goal(goal_id="erst", amount=10, rank=1, hardness="Hart")
    first.horizon_years = 3
    second = _goal(goal_id="zweit", amount=50, rank=2, hardness="Hart")
    second.horizon_years = 2
    liabilities = goals_to_liabilities([first, second], horizon_years=3)
    joint_liability = tuple(liabilities[0].joint_liability_path_rappen)
    weights = np.full(N_BUCKETS, 1.0 / N_BUCKETS)
    returns = np.ones((20, 3, N_BUCKETS))
    cashflow = (-100, 60, 0)
    joint = simulate_wealth_paths(initial_wealth_rappen=0, weights=weights, return_paths=returns,
                                  cashflow_series_rappen=list(cashflow), liability_path_rappen=list(joint_liability))
    scopes = PriorityScopeWealth(joint=joint, liabilities=liabilities, replay=ScopeReplayInputs(
        initial_wealth_rappen=0, weights=weights, return_paths=returns, cashflow_series_rappen=cashflow,
        joint_liability_path_rappen=joint_liability))
    rows = {row.get("goal_id"): row for row in publish_goal_achievability(joint, liabilities, 0, scope_wealth=scopes)}
    assert rows["zweit"]["probability"] == 0.0 and rows["zweit"]["shortfall_p25_rappen"] == 50
    assert rows["erst"]["probability"] == 0.0


def test_bootstrap_subset_keeps_the_market_factor_of_the_reserved_path():
    """Gepaarter Bootstrap (``PriorityScopeWealth.subset``): die Auswahl hat
    keinen Replay-Kontext mehr. Der Bewertungspfad eines Ausgabenziels muss
    vorher auf dem vollen Wuerfel (mit Marktfaktor) gerechnet sein. Hand:
    -10 % p. a., Start 100, Rang 2 zahlt 50 im Jahr 1, Rang 1 80 im Jahr 3.
    Mindestbestand nach Jahr 1 = 80 / 0.9^2 = 98.77 > 90 -> Rang 2 ganz
    angelastet; ohne Marktfaktor waeren 80 reserviert und 10 bezahlt."""
    import numpy as np

    from test_goal_attribution_priority_replay_contracts import _goal

    from services.optimizer.goal_liabilities import goals_to_liabilities
    from services.optimizer.priority_scope import PriorityScopeWealth, ScopeReplayInputs
    from services.optimizer.scenario_engine import N_BUCKETS, simulate_wealth_paths

    first = _goal(goal_id="erst", amount=80, rank=1, hardness="Hart")
    first.horizon_years = 3
    second = _goal(goal_id="zweit", amount=50, rank=2, hardness="Hart")
    liabilities = goals_to_liabilities([first, second], horizon_years=3)
    joint_liability = tuple(liabilities[0].joint_liability_path_rappen)
    weights = np.full(N_BUCKETS, 1.0 / N_BUCKETS)
    returns = np.full((6, 3, N_BUCKETS), 0.9)
    returns[3:] = 1.0  # zweite Haelfte 0 %: Auswahl muss den Pfad treffen
    kwargs = dict(initial_wealth_rappen=100, weights=weights, return_paths=returns,
                  cashflow_series_rappen=(0, 0, 0), joint_liability_path_rappen=joint_liability)
    joint = simulate_wealth_paths(
        initial_wealth_rappen=100, weights=weights, return_paths=returns,
        cashflow_series_rappen=[0, 0, 0], liability_path_rappen=list(joint_liability))
    full = PriorityScopeWealth(joint=joint, liabilities=liabilities, replay=ScopeReplayInputs(**kwargs))
    index = np.array([0, 4, 1, 1, 5])
    subset = full.subset(index)
    zweit = next(goal for goal in liabilities if goal.goal_id == "zweit")
    assert np.array_equal(subset.for_goal(zweit), full.for_goal(zweit)[index])
    charges = full.rank_charges(zweit)
    assert charges[1][:3].tolist() == pytest.approx([50.0, 50.0, 50.0])  # -10 %: ganz angelastet
    assert charges[1][3:].tolist() == pytest.approx([30.0, 30.0, 30.0])  # 0 %: 20 bezahlt
    assert np.array_equal(subset.rank_charges(zweit)[1], charges[1][index])


def test_market_factor_of_the_active_paths_only_is_the_factor_of_those_paths():
    """zielwk2 Phase B (Laufzeit): der Solver holt den Marktfaktor nur fuer die
    aktiven Pfade (``_growth_columns(active)`` aus ``portfolio_factors``). Die
    aktiven Pfade sind hier die hinteren (-10 %), die vorderen (+50 %) zahlen
    alles: Anlastung je Pfad wie mit dem vollen Faktor und wie von Hand."""
    import numpy as np

    from test_goal_attribution_priority_replay_contracts import _goal

    from services.optimizer.goal_liabilities import goals_to_liabilities
    from services.optimizer.priority_scope import PriorityScopeWealth, ScopeReplayInputs
    from services.optimizer.scenario_engine import N_BUCKETS, simulate_wealth_paths

    first = _goal(goal_id="erst", amount=80, rank=1, hardness="Hart")
    first.horizon_years = 3
    second = _goal(goal_id="zweit", amount=50, rank=2, hardness="Hart")
    liabilities = goals_to_liabilities([first, second], horizon_years=3)
    joint_liability = tuple(liabilities[0].joint_liability_path_rappen)
    weights = np.full(N_BUCKETS, 1.0 / N_BUCKETS)
    returns = np.full((6, 3, N_BUCKETS), 1.5)
    returns[3:] = 0.9
    factors = np.einsum("phb,b->ph", returns, weights)
    kwargs = dict(initial_wealth_rappen=100, weights=weights, return_paths=returns,
                  cashflow_series_rappen=(0, 0, 0), joint_liability_path_rappen=joint_liability)
    joint = simulate_wealth_paths(
        initial_wealth_rappen=100, weights=weights, return_paths=returns,
        cashflow_series_rappen=[0, 0, 0], liability_path_rappen=list(joint_liability))
    with_factors = PriorityScopeWealth(joint=joint, liabilities=liabilities,
                                       replay=ScopeReplayInputs(**kwargs, portfolio_factors=factors))
    without = PriorityScopeWealth(joint=joint, liabilities=liabilities, replay=ScopeReplayInputs(**kwargs))
    zweit = next(goal for goal in liabilities if goal.goal_id == "zweit")
    charges = with_factors.rank_charges(zweit)
    assert charges[1].tolist() == pytest.approx([0.0, 0.0, 0.0, 50.0, 50.0, 50.0])
    assert np.array_equal(charges[1], without.rank_charges(zweit)[1])
    assert np.array_equal(with_factors.for_goal(zweit), without.for_goal(zweit))


def test_needed_columns_in_one_pass_equal_the_per_key_rule():
    """Laufzeit: ``_needed_columns`` (ein Durchgang) = ``_needed_column`` je
    Scope (Referenz), auch mit Gleichrang und Vermoegensziel."""
    import numpy as np

    from test_goal_attribution_priority_replay_contracts import _goal

    from services.optimizer.goal_liabilities import goals_to_liabilities
    from services.optimizer.priority_scope import PriorityScopeWealth

    goals = []
    for goal_id, amount, rank, years in (("a", 80, 1, 3), ("b", 50, 2, 1), ("c", 40, 2, 5), ("d", 30, 4, 2)):
        goal = _goal(goal_id=goal_id, amount=amount, rank=rank, hardness="Hart")
        goal.horizon_years = years
        goals.append(goal)
    liabilities = goals_to_liabilities(goals, horizon_years=6)
    scopes = PriorityScopeWealth(joint=np.zeros((3, 7)), liabilities=liabilities)
    keys = sorted({scopes._scope_key(goal) for goal in liabilities} - {None}, key=repr) + [None]
    assert scopes._needed_columns(keys, 7) == [scopes._needed_column(key, 7) for key in keys]
    assert max(scopes._needed_columns(keys, 7)) > 0


def test_solver_entry_point_never_writes_into_the_scope_paths():
    """Die vektorisierte Rechnung arbeitet auf Kopien -- der
    (schreibgeschuetzte) Scope-Pfad bleibt unberuehrt."""
    np = pytest.importorskip("numpy")
    from types import SimpleNamespace

    from services.optimizer.priority_scope import rank_charges_on_paths

    le = np.array([[100.0, -20.0, -60.0, -90.0]])
    le.setflags(write=False)
    before = le.copy()
    liabilities = [SimpleNamespace(target_kind="cashflow_in_year", rank=1, liability_path_rappen=(0, 0, 30)),
                   SimpleNamespace(target_kind="cashflow_in_year", rank=2, liability_path_rappen=(30, 40, 0))]
    charges = rank_charges_on_paths(le, 2, liabilities)
    assert np.array_equal(le, before)
    assert set(charges) == {1, 2}
    assert charges[1][0] == 30.0 and charges[2][0] == 40.0


def test_zielperf_simple_kernel_and_column_windows_are_bit_identical():
    """zielperf (Laufzeit, Sentinel): der vektorisierte Fall ohne unbezahlten
    hoeheren Rang und ohne Reservierung (``_simple_paid_path_charges``), die
    Spaltenfenster (``_ColumnWindow``) und das Marktfaktor-Fenster des
    Solvers (``growth_window``) aendern KEIN Bit gegenueber
    ``rank_group_charges`` auf denselben Vektoren -- mit und ohne
    Marktfaktor, mit Luecken zwischen den Faelligkeiten, mit Nullen und
    negativen Nullen im Pfad."""
    np = pytest.importorskip("numpy")
    from types import SimpleNamespace

    from services.optimizer.priority_scope import (
        _ColumnWindow, _simple_paid_path_charges, rank_charges_on_paths,
    )

    rng = random.Random(20270102)
    nprng = np.random.default_rng(20270102)
    compared = 0
    for case in range(60):
        horizon = rng.randint(3, 14)
        n_paths = rng.randint(1, 40)
        due_cols = sorted(rng.sample(range(1, horizon + 1), rng.randint(1, min(6, horizon))))
        group = {c: float(rng.choice((50_000, 80_000, 125_000.5))) for c in due_cols}
        le = nprng.normal(20_000, 90_000, size=(horizon + 1, n_paths)).round(2)
        le[nprng.random(le.shape) < 0.1] = 0.0
        le[nprng.random(le.shape) < 0.05] = -0.0
        growth = None if case % 3 == 0 else nprng.uniform(0.6, 1.4, size=(horizon + 1, n_paths))
        expected = rank_group_charges(le, group, {}, {}, growth=growth,
                                      maximum=np.maximum, minimum=np.minimum, where=np.where)
        lo = min(group) - 1
        window = _ColumnWindow(np.ascontiguousarray(le[lo:]), lo)
        grown = None if growth is None else _ColumnWindow(np.ascontiguousarray(growth[lo + 1:]), lo + 1)
        for got in (_simple_paid_path_charges(le, group, growth), _simple_paid_path_charges(window, group, grown)):
            assert list(got) == list(expected)
            for c in expected:
                assert np.asarray(got[c]).tobytes() == np.asarray(expected[c]).tobytes(), (case, c)
                compared += 1
        # Solver-Eingang: Marktfaktor nur im Fenster der aktiven Pfade.
        liabilities = [SimpleNamespace(target_kind="outflow_stream", rank=1,
                                       liability_path_rappen=tuple(int(group.get(t + 1, 0)) for t in range(horizon)))]
        paths = np.ascontiguousarray(le.T)
        full = np.ones((horizon + 1, n_paths)) if growth is None else growth
        by_full = rank_charges_on_paths(paths, 1, liabilities, growth_for_paths=lambda active: full[:, active])
        by_window = rank_charges_on_paths(
            paths, 1, liabilities,
            growth_window=lambda active, cols: full[:, active] if cols is None else full[cols[0] + 1:cols[1] + 1][:, active],
        )
        assert list(by_full) == list(by_window)
        for c in by_full:
            assert by_full[c].tobytes() == by_window[c].tobytes(), (case, c)
    assert compared > 200
