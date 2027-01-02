"""mcq2 (A1212 A11): eingefrorene Helfer der Referenzschleife -- NUR TEST.

Verbatim-Kopie der Funktionen aus ``services/portfolio_engine_mc_simulation.py``,
die die eingefrorene Schleife (``tests/mc_scalar_reference.py``) transitiv
aufruft. Stand 2404bf78 (per AST Zeichen fuer Zeichen gleich), einzige
Ausnahme ``_monte_carlo_simulations`` (Kappung 20'000 Pfade seit #1212; nur die
Pfadzahl, keine Fachlogik) und mcq4: die Anzeige-Prozentquoten laufen wie im
Produkt ueber ``_rate_pct`` (EINE Rundungsregel, HALF_UP aus k/n, nur Anzeige,
keine Kernlogik). H-399 D5: ``_rate_pct`` ist hier EIGENSTAENDIG gerechnet
(Ganzzahl-Bruch, kein Produktimport) -- sonst waeren Orakel und Produkt fuer
die Rundung derselbe Algorithmus. Vorher kamen diese Helfer per ``globals().update``
aus dem Produktmodul: aenderte sich einer, aenderten sich Schleife und Kern
gleichsinnig, und der Paritaetstest konnte es nicht bemerken. Jetzt rechnet die
Referenz mit dieser Kopie; ``tests/test_h375_mc_kernel_parity.py`` pinnt den
SHA-256 dieser Datei. Nicht veraendern.
"""
# ruff: noqa
from __future__ import annotations

import services.portfolio_engine_mc_simulation as _production

globals().update({k: v for k, v in vars(_production).items() if not k.startswith("__")})

FROZEN_HELPERS = (
    "_allocate_rank_unpaid_rappen",
    "_apply_cashflow_to_bucket_values",
    "_bucket_outside_band",
    "_coerce_external_foundation_projection",
    "_deduct_amount_from_bucket_values",
    "_deduct_annual_fee",
    "_deduct_path_wealth_tax",
    "_depletion_cumulative_counts",
    "_depletion_cumulative_paths",
    "_depletion_cumulative_pct",
    "_external_reserve_account",
    "_first_depletion_offset",
    "_goal_metric_helpers",
    "_goal_rank",
    "_goal_release_series",
    "_goal_scope_outflow_plan",
    "_is_recurring_outflow_goal",
    "_loss_bps",
    "_mc_seed_part",
    "_monte_carlo_seed",
    "_monte_carlo_simulations",
    "_paid_on_time_rappen",
    "_pension_series",
    "_plan_scope_index",
    "_rate_pct",
    "_rank_member_key",
    "_rebalance_bucket_values_to_targets",
    "_recurring_outflow_full_total_rappen",
    "_recurring_outflow_total_rappen",
    "_return_bps",
    "_scope_pending_withheld",
    "_scope_year_step",
    "_sequence_of_returns_depletion",
    "_shared_recurring_series",
    "_simulation_crisis_strength",
    "_simulation_rebalance_mode",
    "_simulation_stress_multiplier",
    "_simulation_transaction_cost_bps",
    "_simulation_use_tail_risk",
    "_stddev_bps",
    "_strategy_growth_factor",
    "_strategy_year_one_values",
    "_target_bucket_values",
    "_total_financial_summary_without_direct_property",
    "_twr_annualized_bps",
    "_weights_from_bucket_values",
    "_year_index_for_goal",
    "expense_goal_advisory_basis_note",
)


def _rate_pct(hits: int, n: int) -> int:
    """H-399 D5: eigenes Orakel der Anzeigequote, unabhaengig vom Produkt.
    p = Fraction(hits, n); HALF_UP(100 p) = floor(100 p + 1/2)
    = (200 hits + n) // (2 n) (exakt, Ganzzahlen); 0 < p < 1 auf 1..99
    geklemmt, nur hits = 0 bzw. hits = n ergeben 0 bzw. 100."""
    n = max(1, int(n))
    hits = int(hits)
    if hits <= 0:
        return 0
    if hits >= n:
        return 100
    return min(99, max(1, (200 * hits + n) // (2 * n)))

def _allocate_rank_unpaid_rappen(unpaid_rappen: int, members) -> dict:
    """S-02 (Codex H-284/H-287): unbezahlten Betrag einer Ranggruppe EINMAL
    ganzzahlig auf die gleichrangigen Faelligkeiten verteilen.

    ``members``: (Schluessel, faelliger Betrag) je Ziel der Gruppe. Verteilt
    wird proportional zum faelligen Betrag (abgerundet); die Restrappen gehen
    einzeln an die groessten Bruchteile, bei Gleichstand an den hoeheren
    Schluessel (das spaeter erfasste Ziel traegt den Restrappen). Invarianten:
    Summe der Anteile = min(unbezahlt, Gruppenfaelligkeit); 0 <= Anteil <=
    eigene Faelligkeit; Ergebnis unabhaengig von der Reihenfolge von
    ``members``. Die fruehere Einzelrechnung ``unbezahlt * eigen // Gruppe``
    rundete bei 2 x 1 Rp und 1 Rp Fehlbetrag beide Anteile auf 0 ab und
    meldete 2 Rp bezahlt bei 1 Rp verfuegbar."""
    ordered = sorted((key, int(due)) for key, due in members)
    group_due = sum(due for _key, due in ordered)
    unpaid = max(0, min(int(unpaid_rappen), group_due))
    if unpaid <= 0 or group_due <= 0:
        return {key: 0 for key, _due in ordered}
    shares = {key: unpaid * due // group_due for key, due in ordered}
    rest = unpaid - sum(shares.values())
    # Groesster Bruchteil zuerst; Gleichstand: hoeherer Schluessel zuerst.
    by_remainder = sorted(ordered, key=lambda item: item[0], reverse=True)
    by_remainder.sort(key=lambda item: unpaid * item[1] % group_due, reverse=True)
    for key, _due in by_remainder[:rest]:
        shares[key] += 1
    return shares

def _apply_cashflow_to_bucket_values(
    values: dict[str, int],
    cashflow_rappen: int,
    outstanding_deficit_rappen: int = 0,
) -> int:
    """Applies cashflow to bucket values. Returns the SIGNED delta to add to the
    caller's deficit accumulator (``deficit += _apply_cashflow_to_bucket_values(...)``).

    DECUM-DEFICIT-001 (2026-09): previously a positive cashflow always landed
    100% in the ``liquidity`` bucket, even while an accumulated deficit
    (Lebensluecke) already existed from an earlier unmet outflow. That let a
    later inflow get invested and earn market return while the old debt sat
    frozen, un-repaid, until the terminal summation -- diverging from
    services/optimizer/scenario_engine.py's already-correct convention
    (``grown = where(prev > 0, prev * growth_factor, prev)`` then the
    cashflow is added DIRECTLY to the single scalar wealth value, so a
    positive inflow nets against negative wealth immediately, before any
    further growth applies to it). This function now nets a positive
    cashflow against ``outstanding_deficit_rappen`` FIRST (debt-first
    repayment, no growth on money that is conceptually still owed); only the
    residual (inflow minus repaid deficit, floored at zero) is invested into
    the liquidity bucket. The two engine paths now agree.

    Negative cashflow draws from buckets in order (liquidity, bonds,
    equities, alternatives, real_estate). If all buckets are zero and a
    negative remainder still exists, it is returned as a positive int so the
    caller can accumulate it as additional deficit.
    """
    amount = int(cashflow_rappen or 0)
    if amount >= 0:
        outstanding = max(0, int(outstanding_deficit_rappen or 0))
        repayment = min(outstanding, amount)
        residual = amount - repayment
        values["liquidity"] = int(values.get("liquidity", 0)) + residual
        return -repayment
    remaining = abs(amount)
    for key in ("liquidity", "bonds", "equities", "alternatives", "real_estate"):
        available = max(0, int(values.get(key, 0)))
        if available <= 0:
            continue
        used = min(available, remaining)
        values[key] = available - used
        remaining -= used
        if remaining <= 0:
            break
    return remaining

def _bucket_outside_band(values: dict[str, int], total: int, key: str, minimums: dict[str, int], maximums: dict[str, int]) -> bool:
    # H301-05: Bandbruch per Kreuzprodukt auf den Originalbetraegen, nicht auf
    # gerundeten Gewichten (ein Rest-Basispunkt ist kein Bandbruch). ``total``
    # wie fuer die Gewichte: Summe der nichtnegativen Bucket-Bestaende.
    return outside_band(int(values.get(key, 0)), total, int(minimums.get(key, 0)), int(maximums.get(key, 0)))

def _coerce_external_foundation_projection(
    projection: dict | None,
    horizon_years: int,
) -> tuple[list[int], list[int], list[int]] | None:
    if projection is None:
        return None
    if not isinstance(projection, dict):
        raise ValueError("external_foundation_projection must be an object")
    expected_length = max(0, int(horizon_years)) + 1
    property_series = projection.get("property_series_rappen")
    liability_series = projection.get("liability_series_rappen")
    pledged_asset_series = projection.get("pledged_asset_series_rappen")
    if not all(
        isinstance(series, list)
        for series in (
            property_series,
            liability_series,
            pledged_asset_series,
        )
    ):
        raise ValueError(
            "external_foundation_projection requires property, liability and "
            "pledged-asset series"
        )
    if any(
        len(series) != expected_length
        for series in (
            property_series,
            liability_series,
            pledged_asset_series,
        )
    ):
        raise ValueError(
            "external_foundation_projection length must match the simulation horizon"
        )
    if any(
        type(value) is not int or value < 0
        for series in (
            property_series,
            liability_series,
            pledged_asset_series,
        )
        for value in series
    ):
        raise ValueError(
            "external_foundation_projection values must be non-negative "
            "integer Rappen"
        )
    return (
        list(property_series),
        list(liability_series),
        list(pledged_asset_series),
    )

def _deduct_amount_from_bucket_values(values: dict[str, int], amount: int) -> int:
    """A-4: Betrag anteilig von allen Buckets abziehen (Gesamtvermoegens-Pfad
    traegt die Steuer seines Beratungs-Pfads). Rueckgabe: nicht gedeckter
    Rest fuer das Defizit des Pfads."""
    amount = max(0, int(amount))
    gross = sum(values.values())
    if amount <= 0 or gross <= 0:
        return amount
    take = min(amount, gross)
    factor = 1.0 - take / gross
    for key in values:
        values[key] = int(round(max(0, values[key]) * factor))
    return amount - (gross - sum(values.values()))

def _deduct_annual_fee(
    values: dict[str, int],
    start_of_year_rappen: int,
    rate: float,
    carried=None,
    year_index: int = 0,
    paid_out: list[int] | None = None,
) -> int:
    """R-00c (H-307 Q2): jaehrliche Mandatskosten eines Pfads.

    ``rate`` > 0: Satz auf das Vermoegen zu Jahresbeginn (Jahresfaktor
    ``1 + r - c``, wie ``scenario_engine.simulate_wealth_paths``), nach dem
    Wachstum anteilig von allen Buckets abgezogen. Sonst traegt ein
    Gesamtvermoegens-Pfad den Betrag seines Beratungs-Pfads (``carried``,
    Regel der Steuer A-4): nur das beratene Vermoegen kostet. Rueckgabe: der
    nicht gedeckte Rest (Defizit des Pfads). Ohne Satz und ohne Betrag: 0."""
    if rate:
        fee = int(round(max(0, int(start_of_year_rappen)) * float(rate)))
        if paid_out is not None:
            paid_out.append(fee)
    elif carried is not None and year_index < len(carried):
        fee = int(carried[year_index])
    else:
        return 0
    return _deduct_amount_from_bucket_values(values, fee) if fee > 0 else 0

def _deduct_path_wealth_tax(values: dict[str, int], deficit: int, tax, year_index: int) -> int:
    """A-4 (H-283 §3): Steuer eines Pfads nach dem Wachstum, vor dem Cashflow
    -- wie ``scenario_engine.simulate_wealth_paths`` (nur positives
    Pfadvermoegen, Satz am eigenen Pfadvermoegen, siehe
    ``wealth_cashflows.ReportWealthTaxContract``). Der Abzug wirkt
    multiplikativ auf jeden Bucket (wie ``grown * drag`` im Solver), die
    Zusammensetzung des Pfads bleibt erhalten. Gibt den abgezogenen Betrag
    zurueck."""
    gross = sum(values.values())
    wealth = gross - max(0, int(deficit or 0))
    if gross <= 0 or wealth <= 0:
        return 0
    amount = float(tax.annual_tax_rappen(year_index, values, wealth))
    if amount <= 0:
        return 0
    factor = 1.0 - amount / gross
    for key in values:
        values[key] = int(round(max(0, values[key]) * factor))
    return gross - sum(values.values())

def _depletion_cumulative_counts(depletion_offsets: list[int | None], columns: int) -> list[int]:
    counts = [0] * max(0, int(columns))
    for offset in depletion_offsets:
        if offset is not None and 0 <= int(offset) < len(counts):
            counts[int(offset)] += 1
    out, running = [], 0
    for count in counts:
        running += count
        out.append(running)
    return out

def _depletion_cumulative_paths(depletion_offsets: list[int | None], columns: int) -> dict:
    """C-H333-01: Zaehler und Nenner derselben Reihe -- Anzahl Pfade, deren
    Vermoegen spaetestens in Spalte ``c`` aufgebraucht ist, und die Anzahl
    Pfade. Daraus allein entsteht eine Untergrenze (floor) bzw. der Satz
    «in k von N simulierten Verlaeufen»; keine neuen Zufallszahlen."""
    return {"paths": len(depletion_offsets),
            "depleted": _depletion_cumulative_counts(depletion_offsets, columns)}

def _depletion_cumulative_pct(depletion_offsets: list[int | None], columns: int) -> list[int]:
    """W4-4: Anteil der Pfade (ganze %), deren Vermoegen spaetestens in Spalte
    ``c`` aufgebraucht ist, fuer c = 0..columns-1 -- dieselben Offsets und
    dieselbe Rundung wie ``_sequence_of_returns_depletion`` (letzte Spalte =
    ``target_depletion_probability_pct``). Gerundet: nur als Anzeigewert, nie
    als Schranke (C-H333-01, dafuer ``_depletion_cumulative_paths``)."""
    n = max(1, len(depletion_offsets))
    return [_rate_pct(running, n) for running in _depletion_cumulative_counts(depletion_offsets, columns)]  # mcq4: DIE Prozentregel (wie Produkt)

def _external_reserve_account(
    advisory_summary: PortfolioSummary,
    target_total_rappen: int | None,
    reserve_release_series_rappen,
    horizon_years: int,
) -> tuple[list[int], list[int]]:
    """RESERVE-FUNDING-LEDGER-001: Reservekonto neben dem SOLL-Strategiepfad.

    Der SOLL-Pfad investiert nur ``target_total`` (= A - E); die Differenz zum
    IST-Startwert ist die externe Reserve, weiterhin Kundengeld. Sie liegt als
    Bargeld (ohne Rendite) auf einem eigenen Konto und fliesst nur gemaess
    Ledger-Release in den Strategiepfad. Liefert (Release je Jahr, Kontostand
    je Jahr inkl. Start). SOLL-Ausweis = Strategiepfad + Kontostand: IST und
    SOLL erklaeren damit dieselbe wirtschaftliche Basis.
    """
    remaining = (
        0 if target_total_rappen is None
        else max(0, int(advisory_summary.total_rappen) - int(target_total_rappen))
    )
    series = list(reserve_release_series_rappen or [])
    releases: list[int] = []
    balance = [remaining]
    for index in range(horizon_years):
        released = min(remaining, max(0, int(series[index]) if index < len(series) else 0))
        remaining -= released
        releases.append(released)
        balance.append(remaining)
    return releases, balance

def _first_depletion_offset(path: list[int], has_start: bool) -> int | None:
    """#96: erster Jahres-Offset mit aufgezehrtem Vermoegen (Pfad-Total <= 0).
    H-224: ohne Startbestand ist Offset 0 kein "Aufzehren" (nichts da)."""
    return next((offset for offset, value in enumerate(path) if value <= 0 and (offset > 0 or has_start)), None)

def _goal_metric_helpers() -> SimpleNamespace:
    """Ziel-Helfer der Engine, an EINER Stelle lazy importiert (Zirkular-
    Import-Haertung, siehe Modul-Docstring) -- fuer die Zusammenfassung je Ziel
    und den Abflussplan der Scope-Pfade (K-01)."""
    from services.portfolio_engine import (
        _annualize_goal_amount,
        _compute_goal_score,
        _external_assets_inflation_value,
        _goal_hardness_key,
        _goal_pension_state_funded,
        _goal_probability_factor,
        _goal_reserve_for_goal,
        _goal_target_wealth_rappen,
        _goal_uses_total_scope,
        _norm_text,
    )
    from services.portfolio_engine_reserve import _real_expense_value_rappen

    return SimpleNamespace(
        _annualize_goal_amount=_annualize_goal_amount,
        _compute_goal_score=_compute_goal_score,
        _external_assets_inflation_value=_external_assets_inflation_value,
        _goal_hardness_key=_goal_hardness_key,
        _goal_pension_state_funded=_goal_pension_state_funded,
        _goal_probability_factor=_goal_probability_factor,
        _goal_reserve_for_goal=_goal_reserve_for_goal,
        _goal_target_wealth_rappen=_goal_target_wealth_rappen,
        _goal_uses_total_scope=_goal_uses_total_scope,
        _norm_text=_norm_text,
        _real_expense_value_rappen=_real_expense_value_rappen,
    )

def _goal_rank(goal: Goal) -> int:
    """Rang wie ``goal_liabilities._resolve_rank`` (GOAL-FUNDING-PRIORITY-001):
    ``goal.rank`` als positive Zahl, sonst 1."""
    try:
        value = int(getattr(goal, "rank", None))
    except (TypeError, ValueError):
        return 1
    return value if value > 0 else 1

def _goal_release_series(reserve_ledger, horizon_years: int) -> dict[str, list[int]]:
    """A-7: Reserve-Freigaben je Ziel-ID aus dem Ledger, wie
    ``priority_scope.goal_release_series_from_ledger`` (nur ``goal``-Ziele,
    Jahresindex im Horizont)."""
    by_goal: dict[str, list[int]] = {}
    for release in getattr(reserve_ledger, "releases", ()) or ():
        index = int(release.year_index)
        if str(release.destination_kind) == "goal" and 0 <= index < int(horizon_years):
            by_goal.setdefault(str(release.destination_id), [0] * int(horizon_years))[index] += int(release.amount_rappen)
    return by_goal

def _goal_scope_outflow_plan(
    goals: list[Goal],
    *,
    start_year: int,
    horizon_years: int,
    inflation_series_bps: list[int] | None,
    released_goal_ids: frozenset[str] = frozenset(),
) -> tuple[list[list[int]], dict[str, dict], list[tuple[str, ...]]]:
    """K-01 (H-282): Zielabfluesse fuer die Erfolgsquote der Simulation.

    Befund: Die Berichtssimulation zog Ausgabenziele nie vom Pfad ab und
    verglich bei wiederkehrenden Zielen das Endvermoegen OHNE Entnahmen mit
    der Summe der Raten (1 Mio., 80'000/Jahr, 25 Raten: 84 % statt ~38 %;
    IST 80 % statt ~22 %). Das Geld frueher Raten verzinste sich weiter, und
    ein Pfad, der mitten im Strom leer ist, galt als erfolgreich.

    Jetzt wie der Solver (GOAL-ACHIEVABILITY-ATTRIBUTION-001,
    ``priority_funded``): je Ziel ein Scope aus den Abfluessen aller
    Ausgabenziele mit Rang <= eigenem Rang (Gleichrang teilt den Scope). Die
    Simulation fuehrt je eindeutigem Scope einen eigenen Pfad mit denselben
    Zufallszahlen, Cashflows, Reserve-Freigaben und Rebalancings; das Ziel ist
    auf einem Pfad erreicht, wenn dieser an jeder eigenen Faelligkeit >= 0 ist
    (``objective._goal_probability_core``).

    Betraege aus denselben Helfern wie bisher im Bericht: wiederkehrend
    occurrence-exakt (``_shared_recurring_series``, Wahrscheinlichkeitsfaktor
    darin), einmalig der Zielbetrag im Faelligkeitsjahr
    (``_year_index_for_goal``). Bucket ``i`` wird in Spalte ``i + 1``
    abgezogen (Kalenderjahr ``start_year + i``, wie die Cashflow-Serie).

    A-7: wie ``PriorityScopeWealth._scope_key`` gehoeren zum Scope von Rang
    ``r`` auch die Ziele, deren Reserve-Freigaben er NICHT erhaelt: jedes Ziel
    mit Rang > ``r``, das Freigaben aus dem Ledger bekommt
    (``released_goal_ids``). Abfluss und quellengebundene Finanzierung
    gehoeren zusammen. Ein Scope ist damit (Abflussserie, entfallende
    Freigaben); ohne Freigaben bleibt alles wie bisher.

    Rueckgabe: (Abflussserie je Scope, goal_id -> {scope, due_columns,
    own_total_rappen}, entfallende Freigabe-Ziel-IDs je Scope).
    """
    helpers = _goal_metric_helpers()
    horizon = max(1, int(horizon_years))
    own: list[tuple[Goal, int, list[int]]] = []
    for goal in goals:
        goal_type = helpers._norm_text(goal.goal_type)
        if goal_type not in _EXPENSE_GOAL_TYPES or helpers._goal_pension_state_funded(goal):
            continue
        if goal_type in ("Wiederkehrende_Ausgabe", "Pensionsausgabe"):
            is_real = str(getattr(goal, "value_mode", "") or "").strip().lower() == "real"
            series = [
                max(0, int(value))
                for value in _shared_recurring_series(
                    goal, start_year, horizon, inflation_series_bps if is_real else None,
                )[:horizon]
            ]
            series += [0] * (horizon - len(series))
        else:
            amount = int(
                helpers._real_expense_value_rappen(goal, helpers._annualize_goal_amount(goal), inflation_series_bps)
                * helpers._goal_probability_factor(goal)
            )
            series = [0] * horizon
            series[_year_index_for_goal(goal, start_year, horizon) - 1] = max(0, amount)
        own.append((goal, _goal_rank(goal), series))

    scopes: list[list[int]] = []
    scope_index: dict[tuple, int] = {}
    scope_excluded: list[tuple[str, ...]] = []
    plan: dict[str, dict] = {}

    def _excluded(rank: int) -> tuple[str, ...]:
        # PriorityScopeWealth._excluded_ids, gefiltert auf Ziele mit Freigaben.
        return tuple(sorted({
            str(other.id) for other in goals
            if _goal_rank(other) > rank and str(other.id) in released_goal_ids
        }))

    def _index(scope: list[int], excluded: tuple[str, ...]) -> int:
        key = (tuple(scope), excluded)
        if key not in scope_index:
            scope_index[key] = len(scopes)
            scopes.append(scope)
            scope_excluded.append(excluded)
        return scope_index[key]

    for goal, rank, series in own:
        scope = [0] * horizon
        for _sibling, sibling_rank, sibling_series in own:
            if sibling_rank <= rank:
                for i, value in enumerate(sibling_series):
                    scope[i] += value
        scope_number = _index(scope, _excluded(rank))
        rank_series = [0] * horizon
        rank_members: list[list[tuple[tuple, int]]] = [[] for _ in range(horizon)]
        for sibling, sibling_rank, sibling_series in own:
            if sibling_rank == rank:
                for i, value in enumerate(sibling_series):
                    rank_series[i] += value
                    if value > 0:
                        rank_members[i].append((_rank_member_key(sibling.id), value))
        plan[str(goal.id)] = {
            "scope": scope_number,
            "due_columns": tuple(i + 1 for i, value in enumerate(series) if value > 0),
            "own_total_rappen": sum(series),
            # C-H283-K01-01: Betraege je Faelligkeit (Spalte i + 1) fuer die
            # puenktlich gedeckte Summe; Gleichrang teilt einen Fehlbetrag anteilig.
            "own_by_column": {i + 1: value for i, value in enumerate(series) if value > 0},
            "rank_by_column": {i + 1: rank_series[i] for i, value in enumerate(series) if value > 0},
            # S-02 (Codex H-284/H-287): alle gleichrangigen Faelligkeiten je
            # Spalte, stabil sortiert -- der Fehlbetrag wird EINMAL je Gruppe
            # ganzzahlig verteilt, nicht je Ziel einzeln abgerundet.
            "member_key": _rank_member_key(goal.id),
            "rank_members_by_column": {
                i + 1: tuple(sorted(rank_members[i])) for i, value in enumerate(series) if value > 0
            },
        }
    # A-6: Vermoegensziele (Solver: target_kind "wealth_at_t") auf dem Scope der
    # Ausgabenziele mit Rang <= eigenem Rang (Gleichrang inklusive), ohne
    # eigenen Abfluss -- wie ``goal_liabilities.goals_to_liabilities``. Dieser
    # Scope ist stets der eines Ausgabenziels (kein neuer Pfad); ohne hoeher
    # oder gleich priorisierte Ausgaben bleibt das Ziel auf dem Hauptpfad --
    # ausser es entfallen Freigaben nachrangiger Ziele (A-7, eigener Pfad).
    # Rendite- und Maximierungsziele sind scope-unabhaengig (TWR, wie Solver).
    for goal in goals:
        if helpers._norm_text(goal.goal_type) not in _WEALTH_GOAL_TYPES:
            continue
        rank = _goal_rank(goal)
        scope = [0] * horizon
        for _sibling, sibling_rank, sibling_series in own:
            if sibling_rank <= rank:
                for i, value in enumerate(sibling_series):
                    scope[i] += value
        excluded = _excluded(rank)
        if not any(scope) and not excluded:
            continue
        plan[str(goal.id)] = {"scope": _index(scope, excluded), "due_columns": (), "own_total_rappen": 0}
    return scopes, plan, scope_excluded

def _is_recurring_outflow_goal(goal: Goal) -> bool:
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import _norm_text

    return _norm_text(goal.goal_type).strip() in _RECURRING_GOAL_TYPES

def _loss_bps(start_value: int, end_value: int) -> int:
    return max(0, -_return_bps(start_value, end_value))

def _mc_seed_part(part):
    """F6 (H-375): typtreue, kanonische Form eines Seed-Teils. Vorher
    ``str(part or "")``: 0, None und "" fielen zusammen (z. B. 0 bp und
    "kein Wert"), ebenso 1 und "1"."""
    if part is None or isinstance(part, (bool, str)):
        return [type(part).__name__, part]
    if isinstance(part, int):
        return ["int", int(part)]
    if isinstance(part, float):
        return ["float", repr(float(part))]
    if isinstance(part, (list, tuple)):
        return ["list", [_mc_seed_part(item) for item in part]]
    raise TypeError(f"Seed-Teil ohne kanonische Form: {type(part).__name__}")

def _monte_carlo_seed(*parts) -> int:
    payload = json.dumps([_mc_seed_part(part) for part in parts], separators=(",", ":"), ensure_ascii=True)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return int(digest[:16], 16)

def _monte_carlo_simulations(simulation_prefs: dict | None) -> int:
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import DEFAULT_MONTE_CARLO_SIMULATIONS

    raw = (simulation_prefs or {}).get("monteCarloRuns")
    try:
        value = int(str(raw).strip()) if raw not in (None, "", False) else DEFAULT_MONTE_CARLO_SIMULATIONS
    except (TypeError, ValueError):
        value = DEFAULT_MONTE_CARLO_SIMULATIONS
    return max(MIN_MONTE_CARLO_SIMULATIONS, min(MAX_MONTE_CARLO_SIMULATIONS, value))

def _paid_on_time_rappen(plan_entry: dict, columns: list[list[int]], k: int) -> int:
    """C-H283-K01-01 (Codex): bei Faelligkeit bezahlter Betrag eines
    Zahlungsstroms auf Pfad ``k``.

    Ein Scope-Pfad hat ein Defizit erst, wenn alle Buckets leer sind
    (``_apply_cashflow_to_bucket_values``); der Pfadwert ist dann negativ. Neu
    unbezahlt ist in Spalte ``c`` nur der Zuwachs des Defizits gegenueber der
    Vorspalte -- ein spaeterer Zufluss tilgt das Defizit, bezahlt aber keine
    verpasste Rate rueckwirkend. Der Fehlbetrag trifft zuerst den eigenen Rang
    (hoeher priorisierte Ziele im Scope gehen vor) und wird dort EINMAL je
    Ranggruppe, Faelligkeit und Pfad ganzzahlig auf die gleichrangigen
    Faelligkeiten verteilt (S-02, ``_allocate_rank_unpaid_rappen``): die Summe
    der Einzelzahlungen ist der tatsaechlich bezahlte Gruppenbetrag. Ergebnis
    0 .. eigener Gesamtbetrag."""
    paid = 0
    own_key = plan_entry.get("member_key")
    members_by_column = plan_entry.get("rank_members_by_column") or {}
    for column, own_due in plan_entry["own_by_column"].items():
        own_due = int(own_due)
        deficit_now = max(0, -int(columns[column][k]))
        deficit_before = max(0, -int(columns[column - 1][k])) if column - 1 >= 0 else 0
        new_unpaid = max(0, deficit_now - deficit_before)
        if new_unpaid <= 0:
            paid += own_due
            continue
        members = members_by_column.get(column)
        if members is None:
            rank_due = max(own_due, int(plan_entry["rank_by_column"].get(column) or own_due))
            if rank_due != own_due:
                # Fail-closed: ohne Gruppenmitglieder ist der Restrappen nicht
                # eindeutig zuteilbar (keine stille Einzelabrundung mehr).
                raise ValueError("rank_members_by_column fehlt fuer eine geteilte Ranggruppe")
            members = ((own_key, own_due),)
        own_unpaid = _allocate_rank_unpaid_rappen(new_unpaid, members)[own_key]
        paid += own_due - own_unpaid
    return paid

def _pension_series(
    projection: dict | None,
    horizon_years: int,
) -> list[int] | None:
    """VORSORGE-PROJECTION-001: optionale deterministische Vorsorge-Serie.

    Externe Vorsorge steht nicht in total_summary.amounts_rappen (eigene
    Kategorie) und wird im Total-Pfad wie die Direktimmobilie als
    deterministische Serie addiert -- bis zum Bezug, danach steckt sie als
    Zufluss im Cashflow-Pfad."""
    if not isinstance(projection, dict):
        return None
    series = projection.get("pension_series_rappen")
    if series is None:
        return None
    expected_length = max(0, int(horizon_years)) + 1
    if (
        not isinstance(series, list)
        or len(series) != expected_length
        or any(type(value) is not int or value < 0 for value in series)
    ):
        raise ValueError(
            "pension series must contain non-negative integer Rappen "
            "covering the simulation horizon"
        )
    return list(series)

def _plan_scope_index(goal_scope_outflows: list[list[int]]) -> int | None:
    """A-3: Index des Plan-Scopes (Abfluesse aller Ausgabenziele). Die Scopes
    sind kumulativ nach Rang, der des niedrigsten Rangs hat die groesste
    Abflusssumme. None ohne Ausgabenziel mit Abfluss im Horizont."""
    if not goal_scope_outflows:
        return None
    index = max(range(len(goal_scope_outflows)), key=lambda i: sum(goal_scope_outflows[i]))
    return index if sum(goal_scope_outflows[index]) > 0 else None

def _rank_member_key(goal_id) -> tuple:
    """Stabiler Sortierschluessel eines Ziels in seiner Ranggruppe (S-02):
    unabhaengig von der Eingabereihenfolge; numerische IDs numerisch."""
    text = str(goal_id)
    try:
        return (0, int(text), text)
    except (TypeError, ValueError):
        return (1, 0, text)

def _rebalance_bucket_values_to_targets(values: dict[str, int], targets: dict[str, int]) -> tuple[dict[str, int], int]:
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import BUCKET_FIELDS

    total = sum(max(0, int(values.get(key, 0))) for key in BUCKET_FIELDS)
    target_values = _target_bucket_values(total, targets)
    turnover = int(round(sum(abs(int(target_values[key]) - int(values.get(key, 0))) for key in BUCKET_FIELDS) / 2))
    return target_values, turnover

def _recurring_outflow_full_total_rappen(
    goal: Goal, start_year: int, horizon_years: int
) -> int:
    """Gesamtbetrag OHNE Horizont-Begrenzung, fuer die Abschneide-Offenlegung.

    Bei laufenden Zielen (``is_ongoing`` ohne Enddatum) ist der Strom
    unbegrenzt; dort gibt es nichts abzuschneiden, was sich als Anteil
    ausweisen liesse, und die Funktion liefert den In-Horizon-Betrag.
    """
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import _parse_iso_date

    target_date = _parse_iso_date(goal.target_date)
    if target_date is None:
        return _recurring_outflow_total_rappen(goal, start_year, horizon_years)
    full_years = max(
        int(horizon_years), int(target_date.year) - int(start_year) + 1
    )
    return sum(_shared_recurring_series(goal, start_year, full_years))

def _recurring_outflow_total_rappen(
    goal: Goal, start_year: int, horizon_years: int,
    inflation_series_bps: list[int] | None = None,
) -> int:
    """In-Horizon-Gesamtbetrag eines wiederkehrenden Ziels, occurrence-exakt.

    Ersetzt ``annualisierter Betrag x Dauer in Jahren``. Die beiden alten
    Helfer ``_full_goal_duration_years`` und der wiederkehrende Zweig von
    ``_goal_duration_years`` sind damit ersatzlos entfallen (ADR-2c).
    """
    return sum(_shared_recurring_series(goal, start_year, horizon_years, inflation_series_bps))

def _return_bps(start_value: int, end_value: int) -> int:
    if start_value <= 0 or end_value <= 0:
        return -10000 if end_value <= 0 else 0
    return int(round((end_value / start_value - 1) * 10000))

def _scope_pending_withheld(reserve_releases: list[int], scope_release: list[int], columns: int) -> list[int]:
    """A-10: je Spalte die Summe der noch ausstehenden Freigaben, die ein Scope
    NICHT erhaelt (Tranchen der Ziele ausserhalb des Scopes, A-7). Der Solver
    fuehrt diese Tranchen im Scope gar nicht (Start ``A - E``, Freigabe aus dem
    Cashflow entfernt); im Bericht standen sie bis zum Freigabejahr noch im
    Reservekonto des Scope-Pfads. Ohne entfallende Freigaben ueberall 0."""
    withheld = [int(total) - int(kept) for total, kept in zip(reserve_releases, scope_release)]
    return [sum(withheld[column:]) for column in range(int(columns))]

def _scope_year_step(
    state: list,
    year_growth: dict[str, float],
    cashflow_rappen: int,
    *,
    rebalance: tuple | None,
    tax: tuple | int | None = None,
    fee_rate: float = 0.0,
    carried_fee: int = 0,
    fee_out: list | None = None,
    fee_base_extra: int = 0,
) -> int:
    """Ein Jahr eines Scope-Pfads (K-01), Schritt fuer Schritt wie der
    Hauptpfad in ``_run_allocation_monte_carlo``: Wachstum je Bucket, Steuer
    (A-4, ``tax`` = (Steuervertrag, Jahresindex): Steuer am eigenen
    Pfadvermoegen; ``tax`` = Betrag: Gesamtvermoegens-Scope-Pfad traegt die
    Steuer seines Beratungs-Scope-Pfads, Rest ins Defizit; None/0: keine), Cashflow
    netto (Zufluss tilgt zuerst das Defizit), dann -- nur SOLL -- Rebalancing
    mit Transaktionskosten. ``state`` = [Bucketwerte, Defizit].
    ``rebalance`` = (Modus, Ziele, Minima, Maxima, Kosten-bps) oder None."""
    values = state[0]
    start_of_year_rappen = sum(max(0, int(v)) for v in values.values())
    for key, growth_factor in year_growth.items():
        values[key] = int(round(max(0, values[key]) * growth_factor))
    # R-00c: Mandatskosten wie im Hauptpfad (Satz) bzw. Betrag des
    # Beratungs-Scope-Pfads (Gesamtvermoegens-Scope).
    state[1] += _deduct_annual_fee(  # H-310c: ``fee_base_extra`` = Reservekonto (SOLL, Regel v2)
        values, start_of_year_rappen + int(fee_base_extra), fee_rate, None if fee_rate else [carried_fee], 0, fee_out,
    )
    tax_paid = 0
    if isinstance(tax, tuple):
        tax_paid = _deduct_path_wealth_tax(values, state[1], tax[0], tax[1])
    elif tax:
        state[1] += _deduct_amount_from_bucket_values(values, int(tax))
    state[1] += _apply_cashflow_to_bucket_values(values, int(cashflow_rappen), state[1])
    if rebalance is None:
        return tax_paid
    mode, targets, minimums, maximums, transaction_cost_bps = rebalance
    if mode not in ("bands", "calendar"):
        return tax_paid
    # H301-05 (#1145, Integration 2026-12-22b): dritte Bandstelle (nur #1082-Linie)
    # ebenfalls per Kreuzprodukt auf den Originalbetraegen, nicht auf gerundeten Gewichten.
    # Schluessel wie bisher die Gewichte (BUCKET_FIELDS), ohne zusaetzlichen Lazy-Import.
    fields = tuple(_weights_from_bucket_values(values))
    band_total = sum(max(0, int(values.get(key, 0))) for key in fields)
    breached = [key for key in fields if _bucket_outside_band(values, band_total, key, minimums, maximums)]
    if mode == "calendar" or breached:
        values, turnover = _rebalance_bucket_values_to_targets(values, targets)
        if transaction_cost_bps > 0 and turnover > 0:
            cost_rappen = int(round(turnover * transaction_cost_bps / 10000))
            total_after = max(1, sum(values.values()))
            for key in values:
                values[key] = max(0, int(round(values[key] * (1 - cost_rappen / total_after))))
        state[0] = values
    return tax_paid

def _sequence_of_returns_depletion(
    depletion_offsets: list[int | None], start_year: int
) -> tuple[int, int | None]:
    """#96 Sequence-of-Returns / Verzehr-Kennzahl: Anteil der MC-Pfade, deren
    Vermoegen VOR Horizontende aufgezehrt ist (Pfad-Total <= 0), plus mittleres
    Erschoepfungsjahr (Median der betroffenen Pfade). Misst das Sequence-of-
    Returns-Risiko: schlechte Renditen frueh im Verzehr zehren das Kapital
    schneller auf. In der Akkumulation (keine Netto-Entnahmen) ist die Quote ~0%.

    depletion_offsets: pro Simulation der Jahres-Offset der ersten Erschoepfung
    (Pfad-Total <= 0) oder None, wenn der Pfad nie erschoepft.

    Jahr nach ``DEPLETION_YEAR_CONVENTION``: ``start_year + Offset`` ist das
    erste Kalenderjahr, zu dessen Beginn das Vermoegen aufgebraucht ist (Stand
    Ende Vorjahr <= 0) -- nicht das Jahr des letzten Abflusses."""
    n = max(1, len(depletion_offsets))
    depleted = sorted(offset for offset in depletion_offsets if offset is not None)
    probability_pct = _rate_pct(len(depleted), n)  # mcq4: DIE Prozentregel (wie Produkt)
    median_year = (start_year + int(depleted[len(depleted) // 2])) if depleted else None
    return probability_pct, median_year

def _shared_recurring_series(
    goal: Goal, start_year: int, horizon_years: int,
    inflation_series_bps: list[int] | None = None,
) -> list[int]:
    """Der kanonische Occurrence-Pfad, identisch zum Solver.

    GOAL-RECURRENCE-SCHEDULE-001 / ADR-2 (Owner-Entscheid 2026-10-11):
    dieselbe Funktion, die services/optimizer/goal_liabilities.py aufruft.
    Vorher rechnete diese Seite ``annualisierter Betrag x Anzahl beruehrter
    Kalenderjahr-Labels`` (``_full_goal_duration_years`` /
    ``_goal_duration_years``) -- dieselbe Ueberbuchung von Teiljahren wie
    beim Solver, nur unabhaengig implementiert.

    Index ``i`` ist das Kalenderjahr ``start_year + i``, konsistent zur
    Cashflow-Serie. ``inflation_series_bps`` (nur fuer value_mode='real'):
    derselbe Ziel-Inflationspfad wie im Solver, je Bucket kumulativ mit
    Faktor 1.0 im laufenden Jahr (GOAL-REAL-SPENDING-INFLATION-PARITY-001).
    Ohne Angabe nominal -- fuer Faelligkeitsindex und Abschneide-Anteil.

    Die Wahrscheinlichkeitsgewichtung wird IM Enumerator angewandt, damit
    Solver und Reporting identisch runden (Codex-Review 2026-10-11): vorher
    rundete der Solver pro Bucket und das Reporting die Gesamtsumme mit
    ``int()``, was bei zwei Raten zu 101 Rappen und 50 % zu 100 gegen 101
    Rappen fuehrte. Aufrufer duerfen den Faktor deshalb NICHT erneut
    anwenden.
    """
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import _parse_iso_date

    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import _goal_probability_factor

    return recurring_occurrence_series(
        amount_per_occurrence_rappen=int(goal.target_amount_rappen or 0),
        frequency=goal.frequency,
        start_date=_parse_iso_date(goal.start_date),
        end_date=_parse_iso_date(goal.target_date),
        is_ongoing=bool(int(goal.is_ongoing or 0)),
        base_year=int(start_year),
        horizon_years=int(horizon_years),
        inflation_series_bps=inflation_series_bps,
        probability_factor=_goal_probability_factor(goal),
    )

def _simulation_crisis_strength(simulation_prefs: dict | None) -> float:
    """Sprint U-P4 Fix M5: Crisis-Korrelations-Stärke aus simulation-Prefs.

    Default 0.0 (off). Akzeptiert Bool ("crisisMode": true → 1.0) ODER Float
    in [0,1] für graduellen Übergang Normal→Crisis-Regime.
    """
    if not simulation_prefs:
        return 0.0
    raw = simulation_prefs.get("crisisMode") or simulation_prefs.get("crisisStrength")
    if raw is None:
        return 0.0
    if isinstance(raw, bool):
        return 1.0 if raw else 0.0
    try:
        return max(0.0, min(1.0, float(raw)))
    except (TypeError, ValueError):
        return 0.0

def _simulation_rebalance_mode(simulation_prefs: dict | None) -> str:
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import ALLOWED_SIMULATION_REBALANCE_MODES

    raw = str((simulation_prefs or {}).get("rebalanceMode") or "bands").strip().lower()
    aliases = {
        "band": "bands",
        "bands": "bands",
        "calendar": "calendar",
        "jaehrlich": "calendar",
        "none": "none",
        "off": "none",
        "aus": "none",
    }
    mode = aliases.get(raw, "bands")
    return mode if mode in ALLOWED_SIMULATION_REBALANCE_MODES else "bands"

def _simulation_stress_multiplier(simulation_prefs: dict | None) -> float:
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import DEFAULT_SIMULATION_STRESS_MULTIPLIER

    raw = (simulation_prefs or {}).get("stressMultiplier")
    try:
        value = float(str(raw).strip()) if raw not in (None, "", False) else DEFAULT_SIMULATION_STRESS_MULTIPLIER
    except (TypeError, ValueError):
        value = DEFAULT_SIMULATION_STRESS_MULTIPLIER
    return max(0.25, min(2.5, value))

def _simulation_transaction_cost_bps(simulation_prefs: dict | None) -> int:
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import DEFAULT_REBALANCE_TRANSACTION_COST_BPS

    raw = (simulation_prefs or {}).get("transactionCostBps")
    # Cave: `0 in (None, "", False)` ist True (0 == False in Python).
    # Daher explizit auf None/leer pruefen, damit ein User-Input 0 NICHT zum
    # Default-Fallback fuehrt.
    if raw is None or raw == "" or raw is False:
        return DEFAULT_REBALANCE_TRANSACTION_COST_BPS
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        value = DEFAULT_REBALANCE_TRANSACTION_COST_BPS
    return max(0, min(200, value))

def _simulation_use_tail_risk(simulation_prefs: dict | None) -> bool:
    """Wendet die Tail-Momente der CMA an (Cornish-Fisher). Default: True.

    CMA-TAIL-ACTIVATION-GOVERNANCE-001 (2026-10-10): der Default war vorher
    False ("Sprint U-P4 Fix M6, Backwards-Compat"). Der stochastische
    Optimizer (services/optimizer/scenario_engine.py) wendet Cornish-Fisher
    aber BEDINGUNGSLOS auf jeden Bucket an. Gleiche CMA-Zeile, gleiche
    (mu, sigma) aus `_weighted_bucket_metrics()`, gleiche
    `arithmetic_moments_to_log_parameters()`-Kalibrierung -- nur dieses Flag
    unterschied sich. Folge: der Optimizer entschied unter einer
    fat-tail-Verteilung, waehrend die KUNDENSICHTBARE Projektion still auf
    eine reine Lognormalverteilung zurueckfiel. Zwei verschiedene
    Erfolgswahrscheinlichkeits-Modelle aus denselben Eingaben.

    Skewness/Kurtosis sind KEINE Simulations-Praeferenz, sondern Teil der
    (committee-freigegebenen) Kapitalmarktannahme. Eine Praeferenz darf
    governance-freigegebene CMA-Daten in der Kundenprojektion nicht
    stillschweigend verwerfen.

    Auswirkung bewusst minimal: bei skew=0 UND excess_kurt=0 liefert
    `arithmetic_moments_to_log_parameters()` mit und ohne Cornish-Fisher
    bit-identische Parameter (verifiziert) -- die Umstellung aendert also
    ausschliesslich Projektionen fuer CMA-Zeilen, die tatsaechlich
    Tail-Momente tragen.

    Ein EXPLIZIT gesetztes False wird weiterhin respektiert (bewusster
    Berater-Entscheid), erzeugt dann aber eine dokumentierte Divergenz zum
    Optimizer -- nur der stille Default-Fall ist gefixt.
    """
    if not simulation_prefs:
        return True
    raw = simulation_prefs.get("tailRisk")
    if raw is None:
        raw = simulation_prefs.get("cornishFisher")
    if raw is None:
        return True
    if isinstance(raw, bool):
        return raw
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")

def _stddev_bps(values: list[int | float]) -> int:
    """Populations-Standardabweichung (in bps) einer Return-Verteilung — fuer die
    simulierte 1-Jahres-Volatilitaet (SOLL/IST-Kennzahlenvergleich)."""
    if not values or len(values) < 2:
        return 0
    mean = sum(float(v) for v in values) / len(values)
    var = sum((float(v) - mean) ** 2 for v in values) / len(values)
    return int(round(math.sqrt(var)))

def _strategy_growth_factor(weights: dict[str, int], growth: dict[str, float]) -> float:
    """H-224: Marktfaktor einer Strategie ohne Bestand (gewichtetes Mittel der
    Bucket-Wachstumsfaktoren). Ohne Gewichte neutral (1.0) statt Totalverlust."""
    total = sum(max(0, int(w)) for w in weights.values())
    if total <= 0:
        return 1.0
    return sum(max(0, int(weights.get(k, 0))) * growth[k] for k in growth) / total

def _strategy_year_one_values(factor: float) -> tuple[int, int]:
    return _STRATEGY_BASE_RAPPEN, int(round(_STRATEGY_BASE_RAPPEN * factor))

def _target_bucket_values(total_rappen: int, weights_bps: dict[str, int]) -> dict[str, int]:
    # H301-04 (Codex H-301): groesste Reste statt Rest auf die Liquiditaet;
    # Regel und Invarianten in core/bucket_apportionment.py.
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import BUCKET_FIELDS

    weights = {key: int(weights_bps.get(key, 0) or 0) for key in BUCKET_FIELDS}
    return apportion_rappen(int(total_rappen or 0), weights, BUCKET_FIELDS)

def _total_financial_summary_without_direct_property(
    total_summary: PortfolioSummary,
    property_start_rappen: int,
    bucket_fields,
) -> PortfolioSummary:
    from services.portfolio_engine import PortfolioSummary as _PortfolioSummary

    amounts = {
        key: max(0, int(total_summary.amounts_rappen.get(key, 0)))
        for key in bucket_fields
    }
    property_start = max(0, int(property_start_rappen or 0))
    if property_start > amounts["real_estate"]:
        raise ValueError(
            "External direct-property principal exceeds the total real-estate bucket"
        )
    amounts["real_estate"] -= property_start
    return _PortfolioSummary(
        amounts_rappen=amounts,
        total_rappen=sum(amounts.values()),
    )

def _twr_annualized_bps(growth_product: float, years: int) -> int:
    # #AA-5 (2026-06-12): annualisierte time-weighted Rendite aus dem Produkt der
    # jaehrlichen Markt-Wachstumsfaktoren (cashflow-bereinigt). Eingebrochene Pfade
    # (Produkt <= 0) -> -100% (analog _annualized_return_bps Floor, #AA-6).
    if years <= 0:
        return 0
    if growth_product <= 0:
        return -10000
    return int(round((math.pow(growth_product, 1 / years) - 1) * 10000))

def _weights_from_bucket_values(values: dict[str, int]) -> dict[str, int]:
    # H301-05 (Codex H-301): Summe exakt 10'000 bp (groesste Reste).
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import BUCKET_FIELDS

    return apportion_weights_bps(values, BUCKET_FIELDS)

def _year_index_for_goal(goal: Goal, start_year: int, horizon_years: int) -> int:
    if _is_recurring_outflow_goal(goal):
        # GOAL-RECURRENCE-SCHEDULE-001 / ADR-2: der Auswertungsindex ist das
        # LETZTE Kalenderjahr-Bucket mit einer tatsaechlichen Faelligkeit --
        # dort muss der kumulierte Strom finanziert sein. Vorher war es das
        # letzte beruehrte Kalenderjahr-LABEL, also auch dann ein Jahr
        # spaeter, wenn in jenem Jahr gar keine Zahlung mehr anfiel.
        series = _shared_recurring_series(goal, start_year, horizon_years)
        paid = [i for i, value in enumerate(series) if value > 0]
        if paid:
            return max(1, min(paid[-1] + 1, int(horizon_years)))
        # Keine Faelligkeit im Horizont: der Index ist fuer das Ergebnis
        # irrelevant, _monte_carlo_goal_summary behandelt das separat.
        return max(1, min(int(horizon_years), int(horizon_years)))

    # GOAL-CALENDAR-HORIZON-PARITY-001: derselbe KALENDERJAHR-Bucket wie der
    # Solver (goal_liabilities._resolve_target_year_index /
    # _build_einmalige_ausgabe): Spalte t ist das Vermoegen am Ende des
    # Kalenderjahres start_year + t - 1. Vorher stand hier der Jahrestag-
    # Horizont (_goal_projection_years); er bewertete ein Ziel mit Datum im
    # Jahr Y meist am Ende von Y - 1, also ein Jahr zu frueh, und konnte fuer
    # dasselbe Ziel ein anderes Verdikt liefern als der Solver.
    from services.portfolio_engine import _parse_iso_date

    anchor = _parse_iso_date(goal.target_date)
    if anchor is not None:
        years = int(anchor.year) - int(start_year) + 1
    else:
        years = int(goal.horizon_years or 1)
    return max(1, min(int(years or 1), int(horizon_years)))

def expense_goal_advisory_basis_note(goal: Goal) -> str | None:
    """Hinweis zur Bewertungsbasis eines Ausgabenziels mit Bezug Gesamtvermoegen.

    A-7 Auflage (Codex H-287/H-291, #1050): EINE Regel fuer die Zielzeile der
    Simulation und die Kundenkanaele (Beratungsbericht/PDF), damit der Hinweis
    nicht nur im Payload steht. ``None`` fuer Ziele mit Beratungsbezug,
    Vermoegensziele und durch Vorsorge gedeckte Pensionsausgaben."""
    helpers = _goal_metric_helpers()
    if (
        helpers._norm_text(getattr(goal, "goal_type", None)) in _EXPENSE_GOAL_TYPES
        and helpers._goal_uses_total_scope(goal)
        and not helpers._goal_pension_state_funded(goal)
    ):
        return EXPENSE_GOAL_ADVISORY_BASIS_NOTE
    return None
