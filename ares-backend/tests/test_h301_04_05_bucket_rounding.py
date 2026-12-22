"""H301-04/05 (Codex H-301): eine Rundungsregel fuer Bucket-Betraege und -Gewichte.

Unabhaengiges Orakel: statt den Sortier-Algorithmus nachzubauen, sucht es
per Aufzaehlung den ganzzahligen Vektor mit exakter Summe, der der exakten
Quote (``fractions.Fraction``) im quadratischen Abstand am naechsten liegt.
Dieses Minimum ist genau die Menge der Groesste-Reste-Aufteilungen; bei
Gleichstand prueft das Orakel nur die Zugehoerigkeit zur Minimalmenge, die
feste Gleichstandsregel wird mit handgerechneten Faellen geprueft.
Bandorakel: exakter Bruch ``Fraction(value, total) * 10'000``.
"""
from __future__ import annotations

import itertools
import random
from fractions import Fraction
from math import floor

import pytest

from services.portfolio_engine import BUCKET_FIELDS
from services.portfolio_engine_mc_simulation import (
    _simulate_bucket_path,
    _target_bucket_values,
    _weights_from_bucket_values,
)
from services.bucket_apportionment import outside_band

KEYS = list(BUCKET_FIELDS)


def _oracle_minimizers(total: int, weights: dict[str, int]) -> list[dict[str, int]]:
    weight_sum = sum(weights.get(k, 0) for k in KEYS)
    if weight_sum == 0 or total == 0:
        return [{k: 0 for k in KEYS}]
    quota = {k: Fraction(total * weights.get(k, 0), weight_sum) for k in KEYS}
    options = [(floor(quota[k]), floor(quota[k]) + 1) if quota[k].denominator != 1 else (int(quota[k]),) for k in KEYS]
    best: list[dict[str, int]] = []
    best_dist = None
    for combo in itertools.product(*options):
        if sum(combo) != total:
            continue
        dist = sum((a - quota[k]) ** 2 for a, k in zip(combo, KEYS))
        if best_dist is None or dist < best_dist:
            best, best_dist = [dict(zip(KEYS, combo))], dist
        elif dist == best_dist:
            best.append(dict(zip(KEYS, combo)))
    assert best, "Orakel: keine Aufteilung gefunden"
    return best


def _random_weights(rng: random.Random) -> dict[str, int]:
    zero = set(rng.sample(KEYS, rng.randint(0, 3)))
    cuts = sorted(rng.randint(0, 10_000) for _ in range(len(KEYS) - 1 - len(zero)))
    parts = [b - a for a, b in zip([0, *cuts], [*cuts, 10_000])]
    active = [k for k in KEYS if k not in zero]
    weights = {k: 0 for k in KEYS}
    for key, part in zip(active, parts):
        weights[key] = part
    assert sum(weights.values()) == 10_000
    return weights


@pytest.mark.parametrize("seed", range(400))
def test_target_bucket_values_property_against_oracle(seed):
    rng = random.Random(seed)
    weights = _random_weights(rng)
    total = rng.choice([0, 1, 2, 3, 7, 99, 10_000_003, rng.randint(0, 10**12)])
    result = _target_bucket_values(total, weights)
    assert sum(result.values()) == total
    assert all(v >= 0 for v in result.values())
    assert all(result[k] == 0 for k in KEYS if weights[k] == 0)
    assert result in _oracle_minimizers(total, weights)


@pytest.mark.parametrize("seed", range(400))
def test_weights_from_bucket_values_property_against_oracle(seed):
    rng = random.Random(10_000 + seed)
    values = {k: rng.choice([0, 0, 1, rng.randint(0, 50), rng.randint(0, 10**11)]) for k in KEYS}
    weights = _weights_from_bucket_values(values)
    if sum(values.values()) == 0:
        assert weights == {k: 0 for k in KEYS}
        return
    assert sum(weights.values()) == 10_000
    assert all(w >= 0 for w in weights.values())
    assert all(weights[k] == 0 for k in KEYS if values[k] == 0)
    assert weights in _oracle_minimizers(10_000, values)


def test_codex_h301_04_no_negative_liquidity():
    weights = dict(zip(KEYS, [2500, 2500, 2500, 2500, 0]))
    assert _target_bucket_values(10_000_000, weights) == dict(zip(KEYS, [2_500_000] * 4 + [0]))
    result = _target_bucket_values(10_000_003, weights)
    # Gleichrang: gleiche Reste und Gewichte -> feste Bucket-Reihenfolge.
    assert result == dict(zip(KEYS, [2_500_001, 2_500_001, 2_500_001, 2_500_000, 0]))


def test_codex_h301_05_three_equal_holdings_sum_to_10000():
    weights = _weights_from_bucket_values(dict(zip(KEYS, [1, 1, 1, 0, 0])))
    assert weights == dict(zip(KEYS, [3334, 3333, 3333, 0, 0]))


def test_one_rappen_and_zero_targets():
    weights = dict(zip(KEYS, [2000, 0, 3000, 0, 5000]))
    assert _target_bucket_values(1, weights) == dict(zip(KEYS, [0, 0, 0, 0, 1]))
    assert _target_bucket_values(0, weights) == {k: 0 for k in KEYS}
    assert _weights_from_bucket_values(dict(zip(KEYS, [0, 0, 1, 0, 0]))) == dict(zip(KEYS, [0, 0, 10_000, 0, 0]))


def test_tie_break_prefers_larger_weight_then_bucket_order():
    # Gleiche Reste (je 1/2 Rappen), verschiedene Gewichte: 7500 vor 2500.
    weights = dict(zip(KEYS, [2500, 0, 0, 0, 7500]))
    assert _target_bucket_values(2, weights) == dict(zip(KEYS, [0, 0, 0, 0, 2]))
    assert _target_bucket_values(6, weights) == dict(zip(KEYS, [1, 0, 0, 0, 5]))
    # Gleiche Reste und gleiche Gewichte: feste Bucket-Reihenfolge.
    equal = dict(zip(KEYS, [2500, 0, 2500, 0, 5000]))
    assert _target_bucket_values(3, equal) == dict(zip(KEYS, [1, 0, 1, 0, 1]))
    assert _target_bucket_values(1, dict(zip(KEYS, [0, 5000, 0, 5000, 0]))) == dict(zip(KEYS, [0, 1, 0, 0, 0]))
    # Unabhaengig von der Reihenfolge des Eingabe-Dicts.
    reordered = {k: equal[k] for k in reversed(KEYS)}
    assert _target_bucket_values(3, reordered) == _target_bucket_values(3, equal)


@pytest.mark.parametrize("seed", range(300))
def test_band_check_uses_exact_cross_products(seed):
    rng = random.Random(20_000 + seed)
    total = rng.choice([1, 3, 7, rng.randint(1, 10**9)])
    value = rng.randint(0, total)
    exact = Fraction(value * 10_000, total)
    lo = rng.randint(0, 10_000)
    hi = rng.choice([lo, rng.randint(lo, 10_000)])  # auch Punktband
    assert outside_band(value, total, lo, hi) == (exact < lo or exact > hi)


def test_point_band_and_extra_basis_point():
    # Punktband exakt getroffen: kein Bruch.
    assert not outside_band(3_000, 10_000, 3000, 3000)
    # 1 Rappen daneben: echter Bruch, obwohl gerundet 3000 bp.
    assert outside_band(2_999_999, 10_000_000, 3000, 3000)
    # Gleichrang-Restpunkt: drei gleiche Bestaende, Ausweis 3334 bp, Band 3000-3334:
    # kein Bruch, weil der exakte Anteil 3333,33 bp innerhalb liegt.
    assert not outside_band(1, 3, 3000, 3334)


def _path_events(values: dict[str, int], minimums: dict[str, int], maximums: dict[str, int]):
    targets = dict(zip(KEYS, [3000, 3000, 2000, 1000, 1000]))
    _, events = _simulate_bucket_path(
        start_values=values,
        returns_by_asset={k: 0 for k in KEYS},
        cashflow_series_rappen=[0],
        targets=targets,
        minimums=minimums,
        maximums=maximums,
        start_year=2026,
        rebalance_mode="bands",
    )
    return events


def test_bucket_path_detects_sub_basis_point_breach_on_original_amounts():
    # Aktien 2'999'960 von 10'000'000 Rappen = 2999,96 bp: gerundet 3000 bp
    # (frueher: kein Bruch), exakt unter der Untergrenze 3000 -> Rebalancing.
    values = dict(zip(KEYS, [2_999_960, 3_000_040, 2_000_000, 1_000_000, 1_000_000]))
    minimums = dict(zip(KEYS, [3000, 2000, 1000, 500, 500]))
    maximums = dict(zip(KEYS, [6000, 6000, 3000, 2000, 2000]))
    events = _path_events(values, minimums, maximums)
    assert len(events) == 1 and events[0]["breached_buckets"]
    # Exakt auf der Grenze: kein Bruch, kein Ereignis.
    values_on_edge = dict(zip(KEYS, [3_000_000, 3_000_000, 2_000_000, 1_000_000, 1_000_000]))
    assert _path_events(values_on_edge, minimums, maximums) == []
