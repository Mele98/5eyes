"""mcq (H-375 F1): eingefrorene Python-Schleife der Allokations-MC -- NUR TEST.

Verbatim-Kopie von ``services/portfolio_engine_mc_simulation.py`` am Commit
2404bf78 (Seed-Schema v3, vor der Vektorisierung): ``_run_allocation_monte_carlo``
mit der Pfadschleife je Pfad sowie die Auswertungs-Helfer, die der neue Kern
ersetzt oder beschleunigt (``_percentile``, ``_conditional_percentile_average``,
``_goal_scope_success``, ``_depletion_offsets_from_columns``,
``_monte_carlo_goal_summary``). Die Helfer der Schleife (Steuer-, Kosten-,
Cashflow- und Rebalancing-Helfer, Payload-Bau) kommen aus der eingefrorenen
Kopie ``tests/mc_scalar_reference_helpers.py`` (mcq2, A1212 A11), nur
Konstanten und importierte Bausteine aus dem Produktmodul.

Vergleichsmodus: ``run_scalar_reference(draws, **kwargs)`` ersetzt einzig
``random.Random(seed).gauss`` durch die uebergebenen Standardnormal-Ziehungen
``draws[Pfad, Jahr, Klasse]`` in der Verbrauchsreihenfolge der Schleife (Pfad,
Jahr, Klasse). Damit rechnen Schleife und Kern mit denselben Zufallszahlen.
Nicht veraendern: diese Datei ist der Beleg der Bitgleichheit.
"""
# ruff: noqa
from __future__ import annotations

import copy
import hashlib
import json
import math
from types import SimpleNamespace

import services.portfolio_engine_mc_simulation as _production

globals().update({k: v for k, v in vars(_production).items() if not k.startswith("__")})
# mcq2 (A1212 A11): die Helfer der Schleife aus der eingefrorenen Kopie (Hash-Pin im Paritaetstest).
import mc_scalar_reference_helpers as _frozen_helpers  # noqa: E402

globals().update({name: getattr(_frozen_helpers, name) for name in _frozen_helpers.FROZEN_HELPERS})
from services.return_moments import bounded_cornish_fisher  # noqa: E402  (Schleife zieht je Pfad)

_ACTIVE_DRAWS: list = []


class _DrawRng:
    def __init__(self, seed):
        self.seed = seed
        self._values = iter(_ACTIVE_DRAWS[-1].reshape(-1).tolist())

    def gauss(self, mu, sigma):
        assert (mu, sigma) == (0.0, 1.0)
        return next(self._values)


random = SimpleNamespace(Random=_DrawRng)


def run_scalar_reference(draws, **kwargs) -> dict:
    """Die alte Schleife mit den Ziehungen ``draws`` (Pfade x Jahre x Klassen)."""
    _ACTIVE_DRAWS.append(draws)
    try:
        return _run_allocation_monte_carlo(**kwargs)
    finally:
        _ACTIVE_DRAWS.pop()


# ---- verbatim ab hier (2404bf78) ----

def _percentile(values: list[int | float], quantile: float) -> int:
    if not values:
        return 0
    ordered = sorted(float(value) for value in values)
    if len(ordered) == 1:
        return int(round(ordered[0]))
    q = max(0.0, min(1.0, float(quantile)))
    index = q * (len(ordered) - 1)
    lower = int(math.floor(index))
    upper = int(math.ceil(index))
    if lower == upper:
        return int(round(ordered[lower]))
    weight = index - lower
    value = ordered[lower] * (1 - weight) + ordered[upper] * weight
    return int(round(value))


def _conditional_percentile_average(values: list[int | float], quantile: float, *, upper_tail: bool = False) -> int:
    if not values:
        return 0
    threshold = _percentile(values, quantile)
    if upper_tail:
        tail = [float(value) for value in values if float(value) >= float(threshold)]
    else:
        tail = [float(value) for value in values if float(value) <= float(threshold)]
    if not tail:
        return int(threshold)
    return int(round(sum(tail) / len(tail)))


def _goal_scope_success(
    plan_entry: dict | None,
    scope_paths: list[list[list[int]]] | None,
    scope_reserve_balance: list[list[int]] | None = None,
    growth: list[list[float]] | None = None,
) -> dict | None:
    """Erfolg und Deckung eines Ausgabenziels auf seinem Scope-Pfad (K-01).

    zielwk2 (S-02 Bezahlt-Pfad, CIO 31.12./01.01.): skalar JE PFAD mit
    ``core.priority_cover.rank_group_charges`` (Python-Arithmetik) -- das
    unabhaengige Gegenstueck zur vektorisierten Rechnung im Produkt. ``growth``:
    Marktfaktor je Spalte und Pfad aus dieser Schleife.

    A-10: ``scope_reserve_balance`` = Reservekonto je Scope und Spalte, das im
    SOLL-Scope-Pfad als wirtschaftlicher Gesamtwert mitgefuehrt ist. Es gehoert
    anderen Quellen (quellengebundener Ledger: spaetere Abfluesse anderer
    Ziele, Cashflow-Fehlbetrag, dauerhafter Mindestbestand) und finanziert das
    Ziel nicht mit -- wie im Solver, der das Ziel auf ``A - E`` plus den
    freigegebenen Tranchen bewertet. Erfolg, puenktlich bezahlte Summe und
    Deckung lesen den Pfad deshalb ohne Reservekonto; erst dann ist ein
    negatives Vorzeichen wieder gleichbedeutend mit einem Defizit
    (``_paid_on_time_rappen``).

    ``success``: Anteil der Pfade, die an jeder eigenen Faelligkeit >= 0 sind.
    ``paid_on_time``: je Pfad der bei Faelligkeit bezahlte Betrag
    (``_paid_on_time_rappen``), 0 .. eigener Gesamtbetrag. Deckungsgrad und
    Fehlbetrag lesen diese Groesse -- fuer Zahlungsstroeme UND Einmalziele
    (Auflage Abnahme 15.12.: ein Einmalziel ist ein Strom mit einer Rate; der
    fruehere Scope-Wert plus eigene Zahlung wurde bei einem Defizit negativ).
    """
    if not plan_entry or scope_paths is None or not plan_entry["due_columns"]:
        return None
    columns = scope_paths[plan_entry["scope"]]
    balance = scope_reserve_balance[plan_entry["scope"]] if scope_reserve_balance else None
    if balance and any(balance):
        columns = [[value - int(balance[c]) for value in column] for c, column in enumerate(columns)]
    due = plan_entry["due_columns"]
    samples = len(columns[due[-1]])
    if samples <= 0:
        return None
    own_total = int(plan_entry["own_total_rappen"])
    from core.priority_cover import rank_group_charges

    def _ex_reserve(scope):
        cols = scope_paths[scope]
        bal = scope_reserve_balance[scope] if scope_reserve_balance else None
        if bal and any(bal):
            cols = [[value - int(bal[c]) for value in column] for c, column in enumerate(cols)]
        return cols

    group = plan_entry.get("group_due_by_column")
    if group is None:
        group = {c: int(plan_entry["rank_by_column"].get(c) or v) for c, v in plan_entry["own_by_column"].items()}
    higher_scopes = [(_ex_reserve(scope), hg, above) for scope, hg, above in plan_entry.get("higher_groups") or ()]
    reached = 0
    paid = []
    for k in range(samples):
        g = None if growth is None else [1.0] + [float(growth[c][k]) for c in range(1, len(growth))]
        unpaid: dict = {}
        for cols, higher_group, above in higher_scopes:
            le = [column[k] for column in cols if len(column) > k]
            for c, v in rank_group_charges(le, higher_group, above, unpaid, growth=g).items():
                unpaid[c] = unpaid[c] + v if c in unpaid else v
        le = [column[k] for column in columns if len(column) > k]
        raw = rank_group_charges(le, group, plan_entry.get("higher_due_by_column") or {}, unpaid, growth=g)
        charges = {c: min(max(int(math.floor(float(v) + 0.5)), 0), int(group[c])) for c, v in raw.items()}
        reached += int(not any(charges.get(c) for c in due))
        paid.append(_production._paid_on_time_rappen(plan_entry, columns, k, charges))
    return {
        "success_rate_pct": _rate_pct(reached, samples),  # mcq4: DIE Prozentregel (wie Produkt)
        "own_total_rappen": own_total,
        "paid_on_time_p25": _percentile(paid, 0.25),
        "paid_on_time_p50": _percentile(paid, 0.50),
    }


def _monte_carlo_goal_summary(
    goal: Goal,
    *,
    path_values_by_year: list[list[int]],
    total_path_values_by_year: list[list[int]] | None = None,
    annualized_return_samples_bps: list[int],
    inflation_series_bps: list[int],
    advisory_wealth_rappen: int,
    total_wealth_rappen: int,
    start_year: int,
    horizon_years: int,
    policy: OptimizerPolicy,
    goal_scope: dict | None = None,
) -> dict:
    helpers = _goal_metric_helpers()
    _annualize_goal_amount = helpers._annualize_goal_amount
    _compute_goal_score = helpers._compute_goal_score
    _external_assets_inflation_value = helpers._external_assets_inflation_value
    _goal_hardness_key = helpers._goal_hardness_key
    _goal_pension_state_funded = helpers._goal_pension_state_funded
    _goal_probability_factor = helpers._goal_probability_factor
    _goal_reserve_for_goal = helpers._goal_reserve_for_goal
    _goal_target_wealth_rappen = helpers._goal_target_wealth_rappen
    _goal_uses_total_scope = helpers._goal_uses_total_scope
    _norm_text = helpers._norm_text
    _real_expense_value_rappen = helpers._real_expense_value_rappen

    index = _year_index_for_goal(goal, start_year, horizon_years)
    # H301-02: Faelligkeit VOR der Messung gegen das Pfadende pruefen. Den Pfad
    # verlaengert der Horizontbauer (_simulation_horizon_derivation); ist er
    # trotzdem zu kurz, ist das Ziel nicht bewertet -- keine Spalte am
    # Pfadende als Ersatz (vorher 100 %/Score 100/Fehlbetrag 0).
    if not _is_recurring_outflow_goal(goal) and due_after_path_end(
        goal.goal_type, goal.target_date, goal.horizon_years, start_year, horizon_years,
    ):
        return not_evaluated_summary(goal.id, goal.label, index, start_year, horizon_years)
    # Advisory goals use the advised portfolio paths. Total-wealth goals can
    # additionally consume the exact total paths (direct property, liabilities
    # and pledged assets included) built by this same Monte-Carlo run.
    scaled_values = list(path_values_by_year[index])
    p10 = _percentile(scaled_values, 0.10)
    p25 = _percentile(scaled_values, 0.25)
    p50 = _percentile(scaled_values, 0.50)
    p90 = _percentile(scaled_values, 0.90)
    goal_type = _norm_text(goal.goal_type)
    hardness_key = _goal_hardness_key(goal)
    evaluation_note = None
    target = 0
    # K-01: Erfolg/Deckung eines Ausgabenziels auf seinem Scope-Pfad (mit den
    # Abfluessen aller Ziele bis und mit eigenem Rang). Fehlt der Scope (direkte
    # Alt-Aufrufer ohne Plan), gilt die bisherige Rechnung.
    scope_result = _goal_scope_success(
        (goal_scope or {}).get("plan", {}).get(str(goal.id)),
        (goal_scope or {}).get("paths"),
        (goal_scope or {}).get("reserve_balance"),
        (goal_scope or {}).get("growth"),
    )
    shortfall_p25 = None
    # 2026-07-24 (goals-1, Formel-Audit): siehe Kommentar an der Verzweigung
    # unten -- ein Flag statt der Bedingung zweimal zu wiederholen, weil sie
    # auch den pessimistic_shortfall_rappen-Block betrifft.
    # PENSION-AHV-001 (Phase 0, 2026-09): _goal_pension_state_funded() liefert
    # jetzt immer False (siehe services/portfolio_engine_reserve.py), also ist
    # dieses Flag aktuell immer False und der elif-Zweig unten unerreichbar.
    # Bewusst NICHT entfernt: er bleibt der vorgesehene Re-Entry-Punkt fuer
    # eine kuenftige Phase-1-Benefit-Reconciliation (echter AHV/BVG-Betrag).
    pension_state_funded_goal = (
        goal_type in ("Einmalige_Ausgabe", "Wiederkehrende_Ausgabe", "Pensionsausgabe")
        and _goal_pension_state_funded(goal)
    )

    # B5: Score = alpha * success_rate_pct + (1-alpha) * funded_ratio_pct
    # Pro Goal-Typ: success_rate_pct (binaer/MC) und funded_ratio_pct als
    # einheitliche Inputs in _compute_goal_score.
    if goal_type == "Renditeziel":
        target = int(goal.target_return_bps or 0)
        success_rate_pct = _rate_pct(sum(1 for sample in annualized_return_samples_bps if sample >= target), len(annualized_return_samples_bps))  # mcq4: DIE Prozentregel (wie Produkt)
        median_return = _percentile(annualized_return_samples_bps, 0.50) if annualized_return_samples_bps else 0
        funded_ratio_p50 = 0.0 if target <= 0 else round(max(0.0, min(2.0, median_return / target)), 4)
        funded_ratio_pct = 100 if target <= 0 else max(0, min(200, int(round(median_return / target * 100))))
        score = _compute_goal_score(
            success_rate_pct=success_rate_pct,
            funded_ratio_pct=funded_ratio_pct,
            hardness_key=hardness_key,
        )
    elif pension_state_funded_goal:
        # 2026-07-24 (goals-1, Formel-Audit): AHV/Renten-Goals sind staatlich
        # gedeckt -- der deterministische Pfad (_goal_reserve_for_goal,
        # Sprint B3) behandelt sie deshalb als voll erfuellt (keine
        # Portfolio-Finanzierung noetig), UNABHAENGIG von den Jahren bis
        # Zieleintritt. Der MC-Pfad rief _goal_pension_state_funded nie ab
        # und bewertete dasselbe Goal wie ein normales, voll aus dem
        # simulierten Portfolio zu finanzierendes Ausgabenziel -- Folge: der
        # MC-Bericht zeigte einen unabhaengig (und meist niedrigeren)
        # berechneten Score als der deterministische Bericht fuer dasselbe
        # Ziel. Fix: identische Formel wie _goal_reserve_for_goal (target *
        # Wahrscheinlichkeitsfaktor), damit beide Berichte konsistent sind.
        base_target = max(1, int(
            _annualize_goal_amount(goal)
            if goal_type in ("Wiederkehrende_Ausgabe", "Pensionsausgabe")
            else int(goal.target_amount_rappen or 0)
        ))
        target = base_target
        available = _goal_reserve_for_goal(goal, inflation_series_bps)
        success_rate_pct = 100 if available >= base_target else 0
        funded_ratio_p50 = round(available / base_target, 4)
        funded_ratio_pct = max(0, min(200, int(round(funded_ratio_p50 * 100))))
        score = _compute_goal_score(
            success_rate_pct=success_rate_pct,
            funded_ratio_pct=funded_ratio_pct,
            hardness_key=hardness_key,
        )
    elif goal_type in ("Einmalige_Ausgabe", "Wiederkehrende_Ausgabe", "Pensionsausgabe"):
        # GOAL-REAL-SPENDING-INFLATION-PARITY-001: reale Ziele in Nominalwerten
        # des Faelligkeitsjahres, wie im Solver (Pfadwerte sind nominal).
        target = _real_expense_value_rappen(goal, _annualize_goal_amount(goal), inflation_series_bps)
        # 2026-07-24 (Formel-Audit, Folgefund zu goals-1): bedingte Goals
        # (probability_pct < 100, Sprint B6) wurden im deterministischen Pfad
        # ueber _goal_reserve_for_goal() bereits mit dem Wahrscheinlichkeits-
        # faktor gewichtet -- der MC-Pfad wendete ihn fuer Ausgabenziele nie
        # an (nur fuer Renditeziel, Zeile ~3082). Ein 50%-wahrscheinliches
        # Ausgabenziel wurde im MC-Bericht wie ein sicheres (100%) behandelt.
        # Fix: denselben Faktor auf das Ziel anwenden -- ein bedingtes Ziel
        # braucht proportional weniger Deckung, konsistent zur Reserve-Logik.
        target = target * _goal_probability_factor(goal)
        if goal_type in ("Wiederkehrende_Ausgabe", "Pensionsausgabe"):
            # GOAL-RECURRENCE-SCHEDULE-001 / ADR-2: der zu finanzierende
            # Betrag ist die Summe der tatsaechlichen Faelligkeiten im
            # Horizont, nicht annualisierter Betrag x Jahres-Labels.
            # ``target`` traegt an dieser Stelle schon den
            # Wahrscheinlichkeitsfaktor (siehe oben), deshalb wird er hier
            # auf die occurrence-exakte Summe angewandt statt auf das
            # Produkt mit einer Jahreszahl.
            in_horizon_total = _recurring_outflow_total_rappen(
                goal, start_year, horizon_years,
                inflation_series_bps if str(getattr(goal, "value_mode", "") or "").strip().lower() == "real" else None,
            )
            if in_horizon_total <= 0:
                # H301-02: keine Faelligkeit im Pfad -> nicht bewertet (vorher 0 % als Ersatz).
                return not_evaluated_summary(goal.id, goal.label, index, start_year, horizon_years)
            else:
                # KEINE zweite Gewichtung: in_horizon_total kommt aus dem
                # gemeinsamen Enumerator und traegt probability_pct bereits
                # pro Bucket gerundet. Vorher wurde der Faktor hier erneut
                # auf die Summe angewandt und mit int() abgeschnitten --
                # daher die Divergenz 100 vs. 101 Rappen zum Solver.
                target = max(1, in_horizon_total)
                if scope_result is not None:
                    # K-01: frueher Endvermoegen OHNE Entnahmen gegen die
                    # Ratensumme -- jetzt jede Rate auf dem Pfad mit Abfluessen.
                    # C-H283-K01-01: Deckungsgrad eines Zahlungsstroms = bei
                    # Faelligkeit bezahlter Betrag / faelliger Betrag (0..100 %);
                    # ein spaeter Zufluss heilt keine verpasste Rate.
                    success_rate_pct = scope_result["success_rate_pct"]
                    funded_ratio_p50 = round(min(1.0, scope_result["paid_on_time_p50"] / target), 4)
                    shortfall_p25 = scope_result["paid_on_time_p25"]
                else:
                    success_rate_pct = _rate_pct(sum(1 for value in scaled_values if value >= target), len(scaled_values))  # mcq4: DIE Prozentregel (wie Produkt)
                    funded_ratio_p50 = round(max(0.0, p50 / target), 4)
                funded_ratio_pct = max(0, min(200, int(round(funded_ratio_p50 * 100))))
                score = _compute_goal_score(
                    success_rate_pct=success_rate_pct,
                    funded_ratio_pct=funded_ratio_pct,
                    hardness_key=hardness_key,
                )
                # Abschneide-Offenlegung als Betrags-Anteil, nicht als
                # Jahreszahl: unter Occurrence-Semantik sind zwei "Jahre"
                # verschieden viel Geld, wenn eines ein Teiljahr ist.
                full_total = _recurring_outflow_full_total_rappen(
                    goal, start_year, horizon_years
                )
                if full_total > in_horizon_total:
                    share = 100.0 * in_horizon_total / full_total
                    evaluation_note = (
                        f"Bewertet werden {share:.0f} % des Zahlungsstroms "
                        f"(Simulationshorizont: {horizon_years} Jahre)."
                    )
        else:
            target = max(1, int(target))
            if scope_result is not None:
                # K-01: Einmalziel nach den Abfluessen hoeher priorisierter Ziele.
                # Auflage Abnahme 15.12.: Deckungsgrad wie beim Zahlungsstrom
                # = bei Faelligkeit bezahlt / faellig (0..100 %). Vorher
                # Scope-Wert plus eigene Zahlung: bei einem Defizit aus
                # anderen Abfluessen negativ (-2.67) und der Fehlbetrag
                # groesser als das Ziel (1.1 Mio. bei 300'000).
                success_rate_pct = scope_result["success_rate_pct"]
                funded_ratio_p50 = round(min(1.0, scope_result["paid_on_time_p50"] / target), 4)
                shortfall_p25 = scope_result["paid_on_time_p25"]
            else:
                success_rate_pct = _rate_pct(sum(1 for value in scaled_values if value >= target), len(scaled_values))  # mcq4: DIE Prozentregel (wie Produkt)
                funded_ratio_p50 = round(max(0.0, p50 / target), 4)
            funded_ratio_pct = max(0, min(200, int(round(funded_ratio_p50 * 100))))
            score = _compute_goal_score(
                success_rate_pct=success_rate_pct,
                funded_ratio_pct=funded_ratio_pct,
                hardness_key=hardness_key,
            )
    elif goal_type in _WEALTH_GOAL_TYPES:
        # A-6: Vermoegensziel nach den Abfluessen hoeher (und gleich)
        # priorisierter Ausgabenziele -- Scope-Pfad statt Hauptpfad, auch fuer
        # den Gesamtvermoegens-Pfad. Fehlt ein Scope, gilt der Hauptpfad.
        wealth_scope = (goal_scope or {}).get("plan", {}).get(str(goal.id))
        if wealth_scope is not None:
            scaled_values = list(goal_scope["paths"][wealth_scope["scope"]][index])
            p10, p25, p50, p90 = (_percentile(scaled_values, q) for q in (0.10, 0.25, 0.50, 0.90))
            if total_path_values_by_year is not None and goal_scope.get("total_paths"):
                total_path_values_by_year = goal_scope["total_paths"][wealth_scope["scope"]]
        probability_factor = _goal_probability_factor(goal)
        target = int(round(
            _goal_target_wealth_rappen(goal, index, inflation_series_bps)
            * probability_factor
        ))
        # Total-scope goals use the exact pathwise external foundation instead
        # of reconstructing it as a CPI-grown scalar.  Expected-funding
        # semantics for contingent goals remain unchanged:
        #   advisory + p * (total - advisory) >= p * target.
        # At p=100% this is exactly the visible total-wealth path.
        if _goal_uses_total_scope(goal):
            exact_total_values = None
            if total_path_values_by_year is not None:
                if index >= len(total_path_values_by_year):
                    raise ValueError(
                        "Total-wealth goal path does not cover the goal horizon"
                    )
                exact_total_values = list(total_path_values_by_year[index])
                if len(exact_total_values) != len(scaled_values):
                    raise ValueError(
                        "Advisory and total goal paths must contain identical samples"
                    )
            if exact_total_values is not None:
                scaled_values = [
                    int(round(
                        advisory_value
                        + probability_factor * (total_value - advisory_value)
                    ))
                    for advisory_value, total_value in zip(
                        scaled_values, exact_total_values, strict=True
                    )
                ]
            else:
                # Backwards compatibility for direct low-level callers that do
                # not yet provide total paths. Production passes the exact path.
                external_projected = _external_assets_inflation_value(
                    max(
                        0,
                        int(total_wealth_rappen or 0)
                        - int(advisory_wealth_rappen or 0),
                    ),
                    index,
                    inflation_series_bps,
                )
                scaled_values = [
                    int(round(value + external_projected * probability_factor))
                    for value in scaled_values
                ]
            p10 = _percentile(scaled_values, 0.10)
            p25 = _percentile(scaled_values, 0.25)
            p50 = _percentile(scaled_values, 0.50)
            p90 = _percentile(scaled_values, 0.90)
        if target <= 0:
            success_rate_pct = 100
            funded_ratio_p50 = 2.0
            funded_ratio_pct = 200
        else:
            success_rate_pct = _rate_pct(sum(1 for value in scaled_values if value >= target), len(scaled_values))  # mcq4: DIE Prozentregel (wie Produkt)
            funded_ratio_p50 = round(p50 / target, 4)
            funded_ratio_pct = max(0, min(200, int(round(funded_ratio_p50 * 100))))
        score = _compute_goal_score(
            success_rate_pct=success_rate_pct,
            funded_ratio_pct=funded_ratio_pct,
            hardness_key=hardness_key,
        )
    elif goal_type == "Maximierung":
        target = max(1, advisory_wealth_rappen)
        success_rate_pct = 100
        funded_ratio_p50 = round(p50 / target, 4)
        score = 100
    else:
        target = max(1, advisory_wealth_rappen)
        success_rate_pct = 100
        funded_ratio_p50 = round(p50 / target, 4)
        score = max(0, min(100, int(round((_percentile(annualized_return_samples_bps, 0.50) / 100))))) if annualized_return_samples_bps else 50

    # PAR-3/PAR-6: Methodik-konforme Anzeige. Die Zielerreichung ist
    # effektiv/gewuenscht im Median, auf 100 % gedeckelt. Der pessimistische
    # CHF-Fehlbetrag basiert auf dem schlechtesten Quartil (P25-Pfad) —
    # so wie in der Beratungs-Methodik fuer Nicht-Cashflow-Ziele das
    # schlechteste Quartil ausgewiesen wird. Beim Renditeziel wird die
    # Rendite in ein implizites Endvermoegen umgerechnet, damit die Differenz
    # ebenfalls als CHF-Betrag ausweisbar ist.
    if pension_state_funded_goal:
        # 2026-07-24 (goals-1): der "pessimistische" Fehlbetrag darf hier
        # NICHT vom simulierten Portfolio-P25 abhaengen -- die Deckung kommt
        # von der staatlichen Saeule, nicht vom Portfolio. Fehlbetrag =
        # Ziel minus das, was _goal_reserve_for_goal als gedeckt ausweist
        # (0, ausser das Ziel ist bedingt/wahrscheinlichkeitsgewichtet).
        median_achievement_pct = max(0, min(100, int(round(funded_ratio_p50 * 100))))
        pessimistic_shortfall_rappen = max(0, int(target) - int(round(target * funded_ratio_p50)))
    elif goal_type == "Renditeziel":
        if target <= 0:
            median_achievement_pct = 100
            pessimistic_shortfall_rappen = 0
        else:
            median_achievement_pct = max(0, min(100, int(round(funded_ratio_p50 * 100))))
            pessimistic_return_bps = (
                _percentile(annualized_return_samples_bps, 0.25)
                if annualized_return_samples_bps
                else -10000
            )
            desired_growth = max(0.0, 1.0 + target / 10000.0) ** index
            pessimistic_growth = max(0.0, 1.0 + pessimistic_return_bps / 10000.0) ** index
            desired_value = int(round(max(0, advisory_wealth_rappen) * desired_growth))
            pessimistic_value = int(round(max(0, advisory_wealth_rappen) * pessimistic_growth))
            pessimistic_shortfall_rappen = max(0, desired_value - pessimistic_value)
    elif goal_type == "Maximierung":
        median_achievement_pct = 100
        pessimistic_shortfall_rappen = 0
    else:
        median_achievement_pct = max(0, min(100, int(round(funded_ratio_p50 * 100))))
        pessimistic_shortfall_rappen = max(0, int(target) - int(p25 if shortfall_p25 is None else shortfall_p25))
        if goal_type in ("Einmalige_Ausgabe", "Wiederkehrende_Ausgabe", "Pensionsausgabe"):
            # Ein Ausgabenziel kann hoechstens um den faelligen Betrag verfehlt werden.
            pessimistic_shortfall_rappen = min(max(0, int(target)), pessimistic_shortfall_rappen)

    # A-7 Auflage (Codex H-287, #1050): ein Ausgabenziel mit Bezug
    # "Gesamtvermoegen" wird -- wie im Solver -- auf dem Beratungsvermoegen
    # bewertet; externes Vermoegen deckt keine Ausgabe des Beratungsportfolios.
    # Die Zeile sagt das ausdruecklich, statt den gewaehlten Bezug still zu
    # uebergehen. Zahlen unveraendert.
    basis_note = expense_goal_advisory_basis_note(goal)
    if basis_note:
        evaluation_note = " ".join(part for part in (evaluation_note, basis_note) if part)
    if scope_result is not None:
        # Offen-P2-2 (CIO 31.12., #1207): Medianvermoegen eines Ausgabenziels auf
        # dem Scope-Pfad nach den vorrangigen Abfluessen (A-8), wie im Produkt.
        p10, p25, p50, p90 = _scope_goal_value_percentiles(goal, goal_scope, index) or (p10, p25, p50, p90)
    return {
        "goal_id": goal.id,
        "label": goal.label,
        "years": index,
        "success_rate_pct": success_rate_pct,
        "funded_ratio_p50": funded_ratio_p50,
        "median_achievement_pct": median_achievement_pct,
        "pessimistic_shortfall_rappen": pessimistic_shortfall_rappen,
        # H-310c (7.1): Bezugsgroesse des Fehlbetrags (Zielbetrag bzw. Summe aller Zahlungen, nominal).
        "shortfall_reference_rappen": None if goal_type in ("Renditeziel", "Maximierung") else int(target),
        "projected_value_p10_rappen": p10,
        "projected_value_p25_rappen": p25,
        "projected_value_p50_rappen": p50,
        "projected_value_p90_rappen": p90,
        "score": max(0, min(100, score)),
        "evaluation_note": evaluation_note,
        "evaluation_status": GOAL_EVALUATED,
        "not_evaluated_reason": None,
    }


def _depletion_offsets_from_columns(columns: list[list[int]], start_flags: list[bool]) -> list[int | None]:
    """A-3: Verzehr-Offsets je Pfad aus spaltenweise gespeicherten Pfadwerten."""
    return [
        _first_depletion_offset([column[k] for column in columns if len(column) > k], start_flags[k])
        for k in range(len(start_flags))
    ]


def _run_allocation_monte_carlo(
    *,
    advisory_summary: PortfolioSummary,
    cashflow_projection_series_rappen: list[int],
    goal_inflation_series_bps: list[int],
    targets: dict[str, int],
    minimums: dict[str, int],
    maximums: dict[str, int],
    cma: CapitalMarketAssumption,
    goals: list[Goal],
    advisory_wealth_rappen: int,
    total_wealth_rappen: int,
    policy: OptimizerPolicy,
    mandate_id: str,  # mcdet (H-370): Kontext, bewusst nicht im Seed
    simulation_prefs: dict | None,
    start_year: int,
    sub_allocations: list[dict] | None = None,
    target_total_rappen: int | None = None,
    target_start_value_rappen: int | None = None,  # alias from rp-ueberarbeitung
    total_summary: "PortfolioSummary | None" = None,
    total_liabilities_rappen: int = 0,
    external_foundation_projection: dict | None = None,
    reserve_release_series_rappen=None,
    reserve_ledger=None,
    wealth_tax_contract=None,
    cost_basis: dict | None = None,
) -> dict:
    """``cost_basis`` (R-00c, H-307 Q2): Kostenbasis des Mandats
    (``core.fee_agreement.forecast_cost_basis``). Mit Gebuehrenvereinbarung zahlt jeder
    Beratungs-Pfad (SOLL, IST, Scopes) nach dem Wachstum und vor Steuer und
    Cashflow den Jahressatz auf sein Vermoegen zu Jahresbeginn; die
    Gesamtvermoegens-Pfade tragen den Betrag ihres Beratungs-Pfads. Markt-
    kennzahlen (TWR, VaR, Drawdown) sind damit nach Mandatskosten. Ohne
    Vereinbarung (brutto) bitidentisch wie bisher, gleicher Zufallsstrom.

    ``wealth_tax_contract`` (A-4, H-283 §3): ``wealth_cashflows.
    ReportWealthTaxContract`` -- dieselbe Steuer wie im Optimierer (nach dem
    Wachstum, vor dem Cashflow, nur auf positivem Pfadvermoegen) auf SOLL-,
    IST- und Ziel-Scope-Pfaden; die Gesamtvermoegens-Pfade tragen den Betrag
    ihres Beratungs-Pfads. Die ersetzte statische Steuerscheibe wird aus dem
    Cashflow genommen wie in der Solver-Serie. ``None`` (kein Steuersitz bzw.
    keine effektive Steuer): bitidentisch wie bisher, keine zusaetzliche
    Zufallszahl. Marktkennzahlen (TWR, VaR/CVaR, Verlustwahrscheinlichkeit,
    Max Drawdown) bleiben Marktgroessen vor Steuern, wie sie vor Cashflows
    gemessen werden."""
    # Lazy Import (Zirkular-Import-Haertung, siehe Modul-Docstring).
    from services.portfolio_engine import (
        BUCKET_FIELDS,
        _build_cholesky_from_cma,
        _weighted_bucket_metrics,
    )
    from services.portfolio_engine_gesamtvermoegen import (
        _total_financial_target_weights,
    )

    if target_start_value_rappen is not None and target_total_rappen is None:
        target_total_rappen = target_start_value_rappen
    horizon_years = max(1, len(cashflow_projection_series_rappen))
    external_foundation = _coerce_external_foundation_projection(
        external_foundation_projection,
        horizon_years,
    )
    simulations = _monte_carlo_simulations(simulation_prefs)
    stress_multiplier = _simulation_stress_multiplier(simulation_prefs)
    rebalance_mode = _simulation_rebalance_mode(simulation_prefs)
    # Sprint U-P4 Fix M5+M6: Crisis-Korrelations-Mode + Tail-Risk-Cornish-Fisher
    crisis_strength = _simulation_crisis_strength(simulation_prefs)
    use_tail_risk = _simulation_use_tail_risk(simulation_prefs)
    # C3: gewichtete Bucket-Metriken aus Sub-Allocation.
    returns, vols = _weighted_bucket_metrics(cma, sub_allocations)
    # 2026-06-17 (User-Fachentscheid): Liquidität wertet in der PROJEKTION NICHT auf
    # (Cash = 0%). mu=0 & sigma=0 -> growth_factor=exp(0)=1.0 -> Liquidität flach im MC.
    # Echte Zinsen laufen nur über den abgeleiteten Zinsertrag-Cashflow (kein Doppelzählen).
    returns = {**returns, "liquidity": 0}
    vols = {**vols, "liquidity": 0}
    chol = _build_cholesky_from_cma(cma, crisis_strength=crisis_strength)
    # Sprint U-P4 Fix M6: Skewness/Kurtosis pro Bucket aus CMA (Cornish-Fisher)
    skew_per_bucket = [
        float(getattr(cma, f"{b}_skewness_bps", 0) or 0) / 10000.0
        for b in BUCKET_FIELDS
    ]
    excess_kurt_per_bucket = [
        float(getattr(cma, f"{b}_excess_kurt_bps", 0) or 0) / 10000.0
        for b in BUCKET_FIELDS
    ]
    log_parameters = [
        arithmetic_moments_to_log_parameters(
            returns[bucket] / 10_000.0,
            vols[bucket] / 10_000.0 * stress_multiplier,
            skew=skew_per_bucket[index],
            excess_kurtosis=excess_kurt_per_bucket[index],
            use_cornish_fisher=use_tail_risk,
        )
        for index, bucket in enumerate(BUCKET_FIELDS)
    ]
    n_assets = len(BUCKET_FIELDS)
    transaction_cost_bps = _simulation_transaction_cost_bps(simulation_prefs)
    fee_rate = annual_cost_rate(cost_basis)  # R-00c; bewusst nicht im Seed (gepaart)
    current_fee_rate = current_side_rate(cost_basis, fee_rate)  # H-316: IST-Seite (eigene Gebuehr oder wie SOLL); nicht im Seed
    fee_on_reserve = forecast_fee_on_reserve(cost_basis)  # H-310c (6.3): SOLL zahlt auch auf das Reservekonto
    target_start_total = int(target_total_rappen if target_total_rappen is not None else advisory_summary.total_rappen)
    target_start_values = _target_bucket_values(target_start_total, targets)
    # RESERVE-FUNDING-LEDGER-001: Reservekonto, siehe _external_reserve_account.
    if reserve_ledger is not None and reserve_release_series_rappen is None:
        reserve_release_series_rappen = reserve_ledger.release_series_rappen
    reserve_releases, reserve_balance = _external_reserve_account(
        advisory_summary, target_total_rappen, reserve_release_series_rappen, horizon_years,
    )
    goal_releases = _goal_release_series(reserve_ledger, horizon_years)
    # mcq (H-375 F2): Common Random Numbers, Seed-Schema v3 (siehe
    # ``MC_SEED_SCHEME``). Der Seed beschreibt nur den Zufallsraum: Horizont,
    # Pfadzahl und die Anlageklassen in ihrer Reihenfolge. Strategie, Sub-
    # Verteilung, CMA-Momente, Korrelation (F5: geht damit gar nicht mehr ein),
    # Stress, Rebalancing und Kosten wirken nur ueber die Rechnung auf
    # denselben Zufallszahlen. Nie Datenbank-IDs, nie Uhr oder Stichtag
    # (mcdet H-370; der Stichtag wirkt ueber Zeitachse und Cashflows, Reprints
    # binden ihn ueber ``valuation_date``).
    seed = _monte_carlo_seed(
        MC_SEED_SCHEME,
        horizon_years,
        simulations,
        list(BUCKET_FIELDS),
    )
    rng = random.Random(seed)

    current_by_year: list[list[int]] = [[] for _ in range(horizon_years + 1)]
    target_growth_by_year: list[list[float]] = [[] for _ in range(horizon_years + 1)]  # zielwk2 S-02
    current_growth_by_year: list[list[float]] = [[] for _ in range(horizon_years + 1)]
    target_by_year: list[list[int]] = [[] for _ in range(horizon_years + 1)]
    # F23: Total-Vermoegen-Pfade in MC parallel zu advisory. Liabilities werden
    # als initial deficit auf den IST-Total getragen; SOLL-Total bekommt sie
    # bereits beim Start abgezogen. Wenn total_summary fehlt, bleiben die Listen
    # leer und der Caller bekommt [] zurueck.
    total_current_by_year: list[list[int]] = [[] for _ in range(horizon_years + 1)]
    total_target_by_year: list[list[int]] = [[] for _ in range(horizon_years + 1)]
    total_liabilities_rappen = max(0, int(total_liabilities_rappen or 0))
    if total_summary is not None:
        if external_foundation is not None:
            (
                foundation_property_series,
                foundation_liability_series,
                foundation_pledged_asset_series,
            ) = external_foundation
            # VORSORGE-PROJECTION-001: siehe _build_simulation_payload.
            pension_series = _pension_series(
                external_foundation_projection, horizon_years,
            )
            if pension_series is not None:
                foundation_pledged_asset_series = [
                    int(pledged) + int(pension)
                    for pledged, pension in zip(
                        foundation_pledged_asset_series, pension_series,
                    )
                ]
            total_financial_summary = (
                _total_financial_summary_without_direct_property(
                    total_summary,
                    foundation_property_series[0],
                    BUCKET_FIELDS,
                )
            )
            total_target_start = total_financial_summary.total_rappen
        else:
            foundation_property_series = [0] * (horizon_years + 1)
            foundation_liability_series = [0] * (horizon_years + 1)
            foundation_pledged_asset_series = [0] * (horizon_years + 1)
            total_financial_summary = total_summary
            total_target_start = max(
                0,
                int(total_summary.total_rappen) - total_liabilities_rappen,
            )
        total_target_start_values = _target_bucket_values(
            total_target_start,
            _total_financial_target_weights(targets),
        )
    else:
        foundation_property_series = [0] * (horizon_years + 1)
        foundation_liability_series = [0] * (horizon_years + 1)
        foundation_pledged_asset_series = [0] * (horizon_years + 1)
        total_financial_summary = None
        total_target_start = 0
        total_target_start_values = {key: 0 for key in BUCKET_FIELDS}
    current_annualized_returns: list[int] = []
    target_annualized_returns: list[int] = []
    target_year_one_returns: list[int] = []
    target_year_one_losses: list[int] = []
    # DRAWDOWN-TIME-GRID-001: die Markt-Indexpfade werden gesammelt statt pro
    # Pfad sofort zu einem Drawdown reduziert. Der Max-Drawdown wird nach der
    # Schleife auf einem brueckenverfeinerten Zeitgitter gemessen (siehe
    # services/drawdown_refinement.py) -- auf dem Jahresgitter allein
    # unterschaetzt die Kennzahl den Peak-to-Trough-Verlust systematisch, und
    # zwar umso staerker, je volatiler das Mandat ist.
    target_market_paths: list[list[float]] = []
    # 2026-06-14: IST-Risiko symmetrisch zum SOLL erfassen, damit der Kennzahlen-
    # Vergleich (VaR/CVaR/Drawdown/Verlust-Wkeit/Vola) zweispaltig SOLL vs IST sein kann.
    current_year_one_returns: list[int] = []
    current_year_one_losses: list[int] = []
    current_market_paths: list[list[float]] = []
    # #96 Verzehr/Sequence-of-Returns: pro Pfad der Jahres-Offset der ERSTEN
    # Vermoegens-Erschoepfung (Pfad-Total <= 0) oder None.
    target_depletion_offsets: list[int | None] = []
    current_depletion_offsets: list[int | None] = []
    target_start_flags: list[bool] = []
    current_start_flags: list[bool] = []
    # K-01: je eindeutigem Rang-Scope ein Pfad MIT den Zielabfluessen.
    goal_scope_outflows, goal_scope_plan, goal_scope_excluded = _goal_scope_outflow_plan(
        goals,
        start_year=start_year,
        horizon_years=horizon_years,
        inflation_series_bps=goal_inflation_series_bps,
        released_goal_ids=frozenset(goal_id for goal_id, series in goal_releases.items() if any(series)),
    )
    # A-7: SOLL-Scope-Pfade erhalten wie im Solver (ScopeReplayInputs.
    # _scope_cashflow) keine Freigaben der Ziele ausserhalb des Scopes;
    # gedeckelt auf die tatsaechlich freigegebene Jahressumme.
    scope_releases = [
        [
            reserve_releases[t] - min(reserve_releases[t], sum(goal_releases[g][t] for g in excluded))
            for t in range(horizon_years)
        ]
        for excluded in goal_scope_excluded
    ]
    # A-10: die Tranche eines Ziels ausserhalb des Scopes steht dem Scope auch
    # VOR ihrer Freigabe nicht zu (Solver: nie im Scope-Vermoegen).
    scope_pending_withheld = [
        _scope_pending_withheld(reserve_releases, kept, horizon_years + 1) for kept in scope_releases
    ]
    scope_reserve_balance = [
        [reserve_balance[c] - pending[c] for c in range(horizon_years + 1)] for pending in scope_pending_withheld
    ]
    target_scope_by_year: list[list[list[int]]] = [
        [[] for _ in range(horizon_years + 1)] for _ in goal_scope_outflows
    ]
    current_scope_by_year: list[list[list[int]]] = [
        [[] for _ in range(horizon_years + 1)] for _ in goal_scope_outflows
    ]
    scope_rebalance = (rebalance_mode, targets, minimums, maximums, transaction_cost_bps)
    # A-6: dieselben Scopes auf den Gesamtvermoegens-Pfaden (F23), fuer
    # Gesamtvermoegensziele und den Gesamtvermoegens-Faecher (Plan-Scope, A-3).
    total_scope_count = len(goal_scope_outflows) if total_summary is not None else 0
    total_target_scope_by_year: list[list[list[int]]] = [
        [[] for _ in range(horizon_years + 1)] for _ in range(total_scope_count)
    ]
    total_current_scope_by_year: list[list[list[int]]] = [
        [[] for _ in range(horizon_years + 1)] for _ in range(total_scope_count)
    ]

    for _simulation_idx in range(simulations):
        current_values = {key: max(0, int(advisory_summary.amounts_rappen.get(key, 0))) for key in BUCKET_FIELDS}
        target_values = {key: max(0, int(target_start_values.get(key, 0))) for key in BUCKET_FIELDS}
        # W2.5: Lebensluecke pro Simulation als positiver Schuldenstand mitgefuehrt,
        # parallel zur deterministischen _simulate_bucket_path-Logik. Wenn Cashflow
        # mehr Vermoegen abzieht als vorhanden, akkumuliert der Rest hier und macht
        # den Pfad-Total negativ (Vermoegen aufgezehrt).
        current_deficit = 0
        target_deficit = 0
        # Total paths simulate only financial assets when a position-derived
        # foundation is supplied. Direct property and mortgage principal are
        # deterministic additions below, outside CMA and rebalancing.
        #
        # PROPERTY-RISK-MODEL-001 (Audit 2026-09-14, User-Entscheid 2026-09-16):
        # confirmed intentional, not a gap to close with a stochastic model.
        # A directly held property (self-occupied or not) is not traded like
        # the listed real-estate CMA bucket (SXI Real Estate, ~8.2% vol in the
        # correlation matrix) and does not carry equity-like market volatility
        # for planning purposes -- it simply carries an appreciation index (or
        # none), which is exactly what foundation_property_series already is.
        # schemas/wealth.py::require_plausible_property_expected_return()
        # closes the actual reported gap instead: the return input itself was
        # unbounded (1000%/year accepted and compounded exponentially here).
        if total_summary is not None:
            total_current_values = {
                key: max(
                    0,
                    int(total_financial_summary.amounts_rappen.get(key, 0)),
                )
                for key in BUCKET_FIELDS
            }
            total_target_values = {key: max(0, int(total_target_start_values.get(key, 0))) for key in BUCKET_FIELDS}
            total_current_deficit = (
                0 if external_foundation is not None else total_liabilities_rappen
            )
            total_target_deficit = 0
            total_current_by_year[0].append(
                sum(total_current_values.values())
                - total_current_deficit
                + foundation_property_series[0]
                + foundation_pledged_asset_series[0]
                - foundation_liability_series[0]
            )
            total_target_by_year[0].append(
                sum(total_target_values.values())
                - total_target_deficit
                + foundation_property_series[0]
                + foundation_pledged_asset_series[0]
                - foundation_liability_series[0]
            )
        else:
            total_current_values = None
            total_target_values = None
            total_current_deficit = 0
            total_target_deficit = 0
        current_by_year[0].append(sum(current_values.values()) - current_deficit)
        target_by_year[0].append(sum(target_values.values()) - target_deficit + reserve_balance[0])
        target_scope_states = [[dict(target_values), target_deficit] for _ in goal_scope_outflows]
        current_scope_states = [[dict(current_values), current_deficit] for _ in goal_scope_outflows]
        for scope_idx in range(len(goal_scope_outflows)):
            target_scope_by_year[scope_idx][0].append(target_by_year[0][-1] - scope_pending_withheld[scope_idx][0])
            current_scope_by_year[scope_idx][0].append(current_by_year[0][-1])
        total_target_scope_states = [[dict(total_target_values), total_target_deficit] for _ in range(total_scope_count)]
        total_current_scope_states = [[dict(total_current_values), total_current_deficit] for _ in range(total_scope_count)]
        for scope_idx in range(total_scope_count):
            total_target_scope_by_year[scope_idx][0].append(total_target_by_year[0][-1] - scope_pending_withheld[scope_idx][0])
            total_current_scope_by_year[scope_idx][0].append(total_current_by_year[0][-1])

        current_start = max(1, sum(current_values.values()))
        target_start = max(1, sum(target_values.values()))
        # H-224 (Engine-Vollaudit): ohne Bestand (Startwert 0, z.B. Aufbau-Mandat
        # ab null, oder ein durch Entnahmen aufgezehrter Pfad) ist post/pre
        # = 0/1 -- der Markt-Index fiel auf 0 und blieb dort: Max Drawdown,
        # VaR/CVaR, Verlustwahrscheinlichkeit 100 % und TWR -100 % fuer JEDE
        # Allokation, selbst reine Liquiditaet. Ohne Bestand misst der Faktor
        # die Strategie selbst: gewichtete Bucket-Wachstumsfaktoren mit den
        # SOLL-Gewichten bzw. den IST-Startgewichten. Mit Bestand bleibt jede
        # Kennzahl bit-identisch (gleicher Zufallsstrom, gleiche Formel).
        target_strategy_weights = {key: max(0, int(targets.get(key, 0))) for key in BUCKET_FIELDS}
        current_strategy_weights = (
            {key: int(current_values[key]) for key in BUCKET_FIELDS}
            if sum(current_values.values()) > 0 else dict(target_strategy_weights)
        )
        target_has_start = sum(target_values.values()) > 0
        current_has_start = sum(current_values.values()) > 0
        target_year1_factor = 1.0
        current_year1_factor = 1.0
        # #AA-4 (2026-06-12): Marktwert nach Jahr-1-Wachstum, VOR Cashflow —
        # Basis fuer cashflow-bereinigte 1-Jahres-VaR/CVaR/Loss-Prob. Eine
        # Einzahlung ist kein Markt-Gewinn und darf das Verlustrisiko nicht
        # unterschaetzen lassen (bzw. eine Entnahme nicht ueberschaetzen).
        target_year1_market_value: int | None = None
        current_year1_market_value: int | None = None
        # #AA-5 (2026-06-12): time-weighted Rendite (TWR) — geometrische Verkettung
        # der jaehrlichen MARKT-Wachstumsfaktoren (vor Cashflow). Misst die
        # Strategie-Performance unabhaengig vom Ein-/Auszahlungs-Timing; das
        # bisherige money-weighted end/start verzerrte die ausgewiesene Rendite
        # (eine Einzahlung vor einem guten Jahr hob die "CAGR" kuenstlich).
        target_twr_product = 1.0
        current_twr_product = 1.0
        # #AA-10 (2026-07-24): cashflow-neutraler Markt-Index-Pfad fuer Max
        # Drawdown. Vorher lief _max_drawdown_bps ueber target_by_year/
        # current_by_year, die den kumulierten Cashflow-Deficit (Entnahmen)
        # NETTO enthalten -- bei einem Entnahme-Mandat (Verzehrphase) zeigt
        # ein defensives Portfolio dadurch einen "Max Drawdown", der
        # ueberwiegend aus geplanten Ausgaben besteht, nicht aus Marktverlust.
        # CAGR (TWR, #AA-5) und VaR/CVaR/Loss-Prob (Jahr-1-Marktwert, #AA-4)
        # sind bereits cashflow-bereinigt -- Max Drawdown bekam diese
        # Behandlung nie und wird hier nachgezogen: derselbe post/pre-growth-
        # Faktor wie beim TWR wird zu einem eigenen Index-Pfad verkettet, der
        # gleiche Skala wie der Start-Wert hat (Interpretierbarkeit), aber nie
        # durch Entnahmen/Einzahlungen bewegt wird.
        target_market_index = float(target_start)
        current_market_index = float(current_start)
        target_market_path = [target_market_index]
        current_market_path = [current_market_index]

        for year_index, contribution in enumerate(cashflow_projection_series_rappen, start=1):
            target_pre_raw = sum(target_values.values())
            current_pre_raw = sum(current_values.values())
            target_pre_growth = max(1, target_pre_raw)
            current_pre_growth = max(1, current_pre_raw)
            year_growth: dict[str, float] = {}
            # Draw n_assets independent standard normals, then correlate via Cholesky: Z = L * W
            indep = [rng.gauss(0.0, 1.0) for _ in range(n_assets)]
            corr = [sum(chol[i][j] * indep[j] for j in range(i + 1)) for i in range(n_assets)]
            # Sprint U-P4 Fix M6: Cornish-Fisher-Transform fuer Tail-Risk
            if use_tail_risk:
                corr = [
                    float(
                        bounded_cornish_fisher(
                            corr[i],
                            skew_per_bucket[i],
                            excess_kurt_per_bucket[i],
                        )
                    )
                    for i in range(n_assets)
                ]
            for idx, key in enumerate(BUCKET_FIELDS):
                log_location, log_scale = log_parameters[idx]
                growth_factor = math.exp(
                    log_location + log_scale * corr[idx]
                )
                year_growth[key] = growth_factor
                current_values[key] = int(round(max(0, current_values[key]) * growth_factor))
                target_values[key] = int(round(max(0, target_values[key]) * growth_factor))
                if total_current_values is not None:
                    total_current_values[key] = int(round(max(0, total_current_values[key]) * growth_factor))
                    total_target_values[key] = int(round(max(0, total_target_values[key]) * growth_factor))

            # R-00c: Mandatskosten nach dem Wachstum (Satz auf Jahresbeginn).
            target_fee_paid: list[int] = []
            current_fee_paid: list[int] = []
            if fee_rate or current_fee_rate:
                # H-310c (6.3): Basis wie der Kostenausweis -- das ganze
                # Beratungsvermoegen, im SOLL Strategiepfad plus Reservekonto
                # zu Jahresbeginn (Regel v2; v1-Laeufe unveraendert).
                target_fee_base = target_pre_raw + (reserve_balance[year_index - 1] if fee_on_reserve else 0)
                if fee_rate:
                    target_deficit += _deduct_annual_fee(target_values, target_fee_base, fee_rate, paid_out=target_fee_paid)
                # H-316: IST zahlt seine eigene Gebuehr (erfasst) bzw. wie bisher die des SOLL.
                if current_fee_rate:
                    current_deficit += _deduct_annual_fee(current_values, current_pre_raw, current_fee_rate, paid_out=current_fee_paid)
                if total_current_values is not None:
                    total_current_deficit += _deduct_annual_fee(total_current_values, 0, 0.0, current_fee_paid)
                    total_target_deficit += _deduct_annual_fee(total_target_values, 0, 0.0, target_fee_paid)
            target_post_growth = sum(target_values.values())
            current_post_growth = sum(current_values.values())
            # #AA-5: Jahres-Marktfaktor (post-growth / pre-growth, beide VOR Cashflow)
            # geometrisch akkumulieren. Transaktionskosten heben sich im Verhaeltnis
            # auf -> TWR ist brutto-of-Rebalancing-Kosten (Kosten-Drag 2. Ordnung).
            target_factor = (
                target_post_growth / target_pre_growth if target_pre_raw > 0
                else _strategy_growth_factor(target_strategy_weights, year_growth)
            )
            current_factor = (
                current_post_growth / current_pre_growth if current_pre_raw > 0
                else _strategy_growth_factor(current_strategy_weights, year_growth)
            )
            target_twr_product *= target_factor
            current_twr_product *= current_factor
            target_growth_by_year[year_index].append(float(target_factor))
            current_growth_by_year[year_index].append(float(current_factor))
            # #AA-10: derselbe Markt-Faktor, aber als eigener Pfad verkettet
            # (statt nur zum Endprodukt) -- fuer den Peak-to-Trough-Drawdown
            # brauchen wir die Zwischenwerte pro Jahr, nicht nur das Ergebnis.
            target_market_index *= target_factor
            current_market_index *= current_factor
            target_market_path.append(target_market_index)
            current_market_path.append(current_market_index)
            if year_index == 1:
                # #AA-4: Marktwert nach Wachstum, VOR Cashflow/Rebalancing erfassen.
                target_year1_market_value = target_post_growth
                current_year1_market_value = current_post_growth
                target_year1_factor = target_factor
                current_year1_factor = current_factor

            # A-4: Steuer nach dem Wachstum, vor dem Cashflow (Solver-Reihenfolge).
            target_replaced_tax = current_replaced_tax = 0
            if wealth_tax_contract is not None:
                tax_year = year_index - 1
                target_tax_paid = _deduct_path_wealth_tax(
                    target_values, target_deficit, wealth_tax_contract, tax_year,
                )
                current_tax_paid = _deduct_path_wealth_tax(
                    current_values, current_deficit, wealth_tax_contract, tax_year,
                )
                if total_current_values is not None:
                    total_current_deficit += _deduct_amount_from_bucket_values(
                        total_current_values, current_tax_paid,
                    )
                    total_target_deficit += _deduct_amount_from_bucket_values(
                        total_target_values, target_tax_paid,
                    )
                # Auflage Abnahme 15.12.: SOLL mit derselben Steuerbasis wie
                # IST -- inklusive Reservekonto (Kontostand zu Jahresbeginn).
                target_replaced_tax = wealth_tax_contract.replaced_tax_rappen(
                    tax_year, current=False, reserve_rappen=reserve_balance[tax_year],
                )
                current_replaced_tax = wealth_tax_contract.replaced_tax_rappen(tax_year, current=True)

            # DECUM-DEFICIT-001: each path passes its OWN outstanding deficit
            # counter so a positive contribution nets against it debt-first,
            # matching the deterministic _simulate_bucket_path convention.
            # The four counters never cross-contaminate: each is threaded
            # through independently for its own values dict.
            # A-4: die ersetzte statische Steuerscheibe raus wie in der
            # Solver-Serie (``int(total) - int(tax_component)``); ohne
            # Steuervertrag ist sie 0 und jede Zahl bitidentisch.
            current_deficit += _apply_cashflow_to_bucket_values(
                current_values, int(contribution or 0) - current_replaced_tax, current_deficit
            )
            target_deficit += _apply_cashflow_to_bucket_values(
                target_values,
                int(contribution or 0) - target_replaced_tax + reserve_releases[year_index - 1],
                target_deficit,
            )
            if total_current_values is not None:
                total_current_deficit += _apply_cashflow_to_bucket_values(
                    total_current_values, int(contribution or 0) - current_replaced_tax, total_current_deficit
                )
                total_target_deficit += _apply_cashflow_to_bucket_values(
                    total_target_values, int(contribution or 0) - target_replaced_tax, total_target_deficit
                )

            if rebalance_mode in ("bands", "calendar"):
                band_total = sum(max(0, int(target_values.get(k, 0))) for k in BUCKET_FIELDS)
                breached = [
                    key for key in BUCKET_FIELDS
                    if _bucket_outside_band(target_values, band_total, key, minimums, maximums)
                ]
                if rebalance_mode == "calendar" or breached:
                    target_values, rebal_turnover = _rebalance_bucket_values_to_targets(target_values, targets)
                    if transaction_cost_bps > 0 and rebal_turnover > 0:
                        # Deduct transaction cost from portfolio proportionally across all buckets
                        cost_rappen = int(round(rebal_turnover * transaction_cost_bps / 10000))
                        total_after = max(1, sum(target_values.values()))
                        for key in BUCKET_FIELDS:
                            target_values[key] = max(0, int(round(
                                target_values[key] * (1 - cost_rappen / total_after)
                            )))
                if total_target_values is not None:
                    total_band_total = sum(max(0, int(total_target_values.get(k, 0))) for k in BUCKET_FIELDS)
                    total_breached = [
                        key for key in BUCKET_FIELDS
                        if _bucket_outside_band(total_target_values, total_band_total, key, minimums, maximums)
                    ]
                    if rebalance_mode == "calendar" or total_breached:
                        total_target_values, total_rebal_turnover = _rebalance_bucket_values_to_targets(total_target_values, targets)
                        if transaction_cost_bps > 0 and total_rebal_turnover > 0:
                            cost_rappen = int(round(total_rebal_turnover * transaction_cost_bps / 10000))
                            total_after = max(1, sum(total_target_values.values()))
                            for key in BUCKET_FIELDS:
                                total_target_values[key] = max(0, int(round(
                                    total_target_values[key] * (1 - cost_rappen / total_after)
                                )))

            current_by_year[year_index].append(sum(current_values.values()) - current_deficit)
            target_by_year[year_index].append(
                sum(target_values.values()) - target_deficit + reserve_balance[year_index]
            )
            # A-4 x A-7: jeder Scope-Pfad zahlt die Steuer auf SEINEM Vermoegen
            # (nach Wachstum, vor Cashflow); der Betrag geht unten an den
            # Gesamtvermoegens-Pfad desselben Scopes (Regel der Hauptpfade).
            scope_tax = None if wealth_tax_contract is None else (wealth_tax_contract, year_index - 1)
            target_scope_tax_paid = [0] * len(goal_scope_outflows)
            current_scope_tax_paid = [0] * len(goal_scope_outflows)
            target_scope_fee_paid: list[list[int]] = [[] for _ in goal_scope_outflows]
            current_scope_fee_paid: list[list[int]] = [[] for _ in goal_scope_outflows]
            for scope_idx, outflows in enumerate(goal_scope_outflows):
                outflow = int(outflows[year_index - 1])
                t_state = target_scope_states[scope_idx]
                target_scope_tax_paid[scope_idx] = _scope_year_step(
                    t_state, year_growth,
                    int(contribution or 0) - target_replaced_tax + scope_releases[scope_idx][year_index - 1] - outflow,
                    rebalance=scope_rebalance, tax=scope_tax,
                    fee_rate=fee_rate, fee_out=target_scope_fee_paid[scope_idx],
                    fee_base_extra=reserve_balance[year_index - 1] if fee_on_reserve else 0,
                )
                target_scope_by_year[scope_idx][year_index].append(
                    sum(t_state[0].values()) - t_state[1] + scope_reserve_balance[scope_idx][year_index]
                )
                c_state = current_scope_states[scope_idx]
                current_scope_tax_paid[scope_idx] = _scope_year_step(
                    c_state, year_growth, int(contribution or 0) - current_replaced_tax - outflow,
                    rebalance=None, tax=scope_tax,
                    fee_rate=current_fee_rate, fee_out=current_scope_fee_paid[scope_idx],
                )
                current_scope_by_year[scope_idx][year_index].append(sum(c_state[0].values()) - c_state[1])
            if total_current_values is not None:
                foundation_net = (
                    foundation_property_series[year_index]
                    + foundation_pledged_asset_series[year_index]
                    - foundation_liability_series[year_index]
                )
                total_current_by_year[year_index].append(
                    sum(total_current_values.values()) - total_current_deficit + foundation_net
                )
                total_target_by_year[year_index].append(
                    sum(total_target_values.values()) - total_target_deficit + foundation_net
                )
                # A-6: Gesamtvermoegens-Scope-Pfade wie der Gesamtpfad oben
                # (Cashflow ohne Reserve-Freigabe, SOLL mit Rebalancing), minus Scope-Abfluss.
                # A-7: der SOLL-Gesamtpfad haelt die Reserve im Vermoegen; die
                # Tranche eines Ziels ausserhalb des Scopes verlaesst ihn im
                # Freigabejahr mit diesem Ziel (wie die entfallende Freigabe im Solver).
                # A-4 x A-6/A-7: wie der Gesamtpfad oben traegt jeder Gesamt-Scope-
                # Pfad den Steuerbetrag SEINES Beratungs-Scope-Pfads (nach dem
                # Wachstum, vor dem Cashflow) und verliert die ersetzte statische
                # Steuerscheibe aus dem Cashflow; ohne Steuervertrag bitidentisch.
                for scope_idx, outflows in enumerate(goal_scope_outflows):
                    cashflow = int(contribution or 0) - int(outflows[year_index - 1])
                    withheld = reserve_releases[year_index - 1] - scope_releases[scope_idx][year_index - 1]
                    t_state = total_target_scope_states[scope_idx]
                    _scope_year_step(
                        t_state, year_growth, cashflow - target_replaced_tax - withheld,
                        rebalance=scope_rebalance, tax=target_scope_tax_paid[scope_idx],
                        carried_fee=sum(target_scope_fee_paid[scope_idx]),
                    )
                    total_target_scope_by_year[scope_idx][year_index].append(
                        sum(t_state[0].values()) - t_state[1] + foundation_net
                        - scope_pending_withheld[scope_idx][year_index]  # A-10
                    )
                    c_state = total_current_scope_states[scope_idx]
                    _scope_year_step(
                        c_state, year_growth, cashflow - current_replaced_tax,
                        rebalance=None, tax=current_scope_tax_paid[scope_idx],
                        carried_fee=sum(current_scope_fee_paid[scope_idx]),
                    )
                    total_current_scope_by_year[scope_idx][year_index].append(
                        sum(c_state[0].values()) - c_state[1] + foundation_net
                    )

        # Sprint U-P1 Fix C1: Pfad-Indizierung explizit via _simulation_idx
        # statt [-1]. Vorher: target_by_year[1][-1] funktionierte zufaellig
        # (Append-Reihenfolge), aber bricht bei jeder Parallelisierung silent.
        # #AA-5: time-weighted (cashflow-bereinigt) statt money-weighted end/start.
        current_annualized_returns.append(_twr_annualized_bps(current_twr_product, horizon_years))
        target_annualized_returns.append(_twr_annualized_bps(target_twr_product, horizon_years))
        if target_year1_market_value is not None:
            # #AA-4: cashflow-bereinigt — Markt-Rendite (Pre-Cashflow) statt der
            # cashflow-verzerrten target_by_year[1] (Post-Cashflow).
            t_base, t_value = (
                (target_start, target_year1_market_value) if target_has_start
                else _strategy_year_one_values(target_year1_factor)
            )
            year_one_return = _return_bps(t_base, t_value)
            target_year_one_returns.append(year_one_return)
            target_year_one_losses.append(_loss_bps(t_base, t_value))
        target_path = [values[_simulation_idx] for values in target_by_year if values]
        # #AA-10: Max Drawdown auf dem cashflow-neutralen Markt-Index-Pfad, NICHT
        # auf target_path (der enthaelt die Entnahmen/Einzahlungen -- korrekt fuer
        # die Verzehr-Erschoepfung direkt darunter, aber falsch fuer eine reine
        # Marktrisiko-Kennzahl).
        target_market_paths.append(target_market_path)
        # #96: erster Jahres-Offset mit aufgezehrtem Vermoegen (Pfad-Total <= 0).
        # H-224: ohne Startbestand ist Offset 0 kein "Aufzehren" (nichts da).
        target_depletion_offsets.append(_first_depletion_offset(target_path, target_has_start))
        target_start_flags.append(target_has_start)
        if current_year1_market_value is not None:
            c_base, c_value = (
                (current_start, current_year1_market_value) if current_has_start
                else _strategy_year_one_values(current_year1_factor)
            )
            current_year_one_returns.append(_return_bps(c_base, c_value))
            current_year_one_losses.append(_loss_bps(c_base, c_value))
        current_path = [values[_simulation_idx] for values in current_by_year if values]
        # #AA-10: siehe target_market_path oben -- symmetrisch fuer IST.
        current_market_paths.append(current_market_path)
        current_depletion_offsets.append(_first_depletion_offset(current_path, current_has_start))
        current_start_flags.append(current_has_start)

    # DRAWDOWN-TIME-GRID-001: Zeitgitter-Verfeinerung des Max-Drawdown.
    #
    # Laeuft NACH der Simulationsschleife und auf einem eigenen Zufallsstrom
    # (`bridge_seed(seed)`), damit `rng` exakt dieselbe Zahlenfolge liefert wie
    # vorher -- jede andere Kennzahl dieses Laufs bleibt dadurch bit-identisch.
    #
    # SOLL und IST bekommen bewusst DENSELBEN Bruecken-Seed: das sind Common
    # Random Numbers fuer den zweispaltigen Vergleich, die Varianz der
    # ausgewiesenen SOLL-vs-IST-Differenz sinkt dadurch, ohne eine der beiden
    # Kennzahlen zu verzerren (die Bruecke ist pro Pfad an dessen eigene
    # Jahresinkremente gebunden).
    target_drawdown_refinement = refine_max_drawdowns(
        target_market_paths, seed=seed
    )
    current_drawdown_refinement = refine_max_drawdowns(
        current_market_paths, seed=seed
    )
    target_max_drawdowns = target_drawdown_refinement.refined_bps
    current_max_drawdowns = current_drawdown_refinement.refined_bps

    goal_summaries = [
        _monte_carlo_goal_summary(
            goal,
            path_values_by_year=target_by_year,
            total_path_values_by_year=(
                total_target_by_year if total_summary is not None else None
            ),
            annualized_return_samples_bps=target_annualized_returns,
            inflation_series_bps=goal_inflation_series_bps,
            advisory_wealth_rappen=advisory_wealth_rappen,
            total_wealth_rappen=total_wealth_rappen,
            start_year=start_year,
            horizon_years=horizon_years,
            policy=policy,
            goal_scope={"plan": goal_scope_plan, "paths": target_scope_by_year,
                        "total_paths": total_target_scope_by_year,
                        "reserve_balance": scope_reserve_balance,  # A-10
                        "growth": target_growth_by_year},  # zielwk2 S-02
        )
        for goal in goals
    ]
    current_goal_summaries = [
        _monte_carlo_goal_summary(
            goal,
            path_values_by_year=current_by_year,
            total_path_values_by_year=(
                total_current_by_year if total_summary is not None else None
            ),
            annualized_return_samples_bps=current_annualized_returns,
            inflation_series_bps=goal_inflation_series_bps,
            advisory_wealth_rappen=advisory_wealth_rappen,
            total_wealth_rappen=total_wealth_rappen,
            start_year=start_year,
            horizon_years=horizon_years,
            policy=policy,
            goal_scope={"plan": goal_scope_plan, "paths": current_scope_by_year,
                        "total_paths": total_current_scope_by_year,
                        "growth": current_growth_by_year},  # zielwk2 S-02
        )
        for goal in goals
    ]

    # A-3 (H-283-Antwort, Releaseblocker): Faecher und Verzehr aus demselben
    # Plan-Scope wie die Zielerreichung -- dem Scope des niedrigsten Rangs, der
    # die Abfluesse ALLER Ausgabenziele enthaelt. Vorher kamen beide aus dem
    # Pfad ohne Zielabfluesse: ein Ziel konnte 0 % Erfolg und das Mandat
    # zugleich 0 % Verzehrrisiko und einen wachsenden Faecher zeigen.
    target_fan_by_year, current_fan_by_year = target_by_year, current_by_year
    # A-6: der Gesamtvermoegens-Faecher (F23) folgt derselben Regel.
    total_target_fan_by_year, total_current_fan_by_year = total_target_by_year, total_current_by_year
    plan_scope = _plan_scope_index(goal_scope_outflows)
    if plan_scope is not None:
        target_fan_by_year = target_scope_by_year[plan_scope]
        current_fan_by_year = current_scope_by_year[plan_scope]
        if total_scope_count:
            total_target_fan_by_year = total_target_scope_by_year[plan_scope]
            total_current_fan_by_year = total_current_scope_by_year[plan_scope]
        target_depletion_offsets = _depletion_offsets_from_columns(target_fan_by_year, target_start_flags)
        current_depletion_offsets = _depletion_offsets_from_columns(current_fan_by_year, current_start_flags)

    # Auflage Abnahme 15.12.: das Verlustrisiko ("Anteil der Verlaeufe unter
    # Startwert") liest denselben Plan-Scope wie Faecher und Verzehrrisiko.
    # Vorher der Pfad ohne Zielabfluesse: 0 % Verlustrisiko bei einem Faecher,
    # der auf -200'000 endet.
    target_terminal_values = target_fan_by_year[-1]
    economic_target_start = target_start_total + reserve_balance[0]
    downside_probability_pct = _rate_pct(sum(1 for value in target_terminal_values if value < economic_target_start), len(target_terminal_values))  # mcq4: DIE Prozentregel (wie Produkt)

    # #96 Verzehr/Sequence-of-Returns-Kennzahl (SOLL + IST).
    target_depletion_probability_pct, target_depletion_median_year = _sequence_of_returns_depletion(
        target_depletion_offsets, start_year
    )
    current_depletion_probability_pct, current_depletion_median_year = _sequence_of_returns_depletion(
        current_depletion_offsets, start_year
    )

    has_total_paths = total_summary is not None and total_current_by_year[0]
    return {
        "simulations": simulations,
        "seed": seed,
        "horizon_years": horizon_years,
        "start_year": start_year,
        "year_labels": [start_year + offset for offset in range(horizon_years + 1)],
        # H-321 P1-1/P2-3: Achse als Jahresende und regelmaessige Marken -- dieselbe
        # Quelle wie PDF und Reporting (core.depletion_display), App liest sie.
        "axis_year_labels": fan_axis_year_labels(range(start_year, start_year + horizon_years + 1)),
        "axis_tick_indices": fan_axis_tick_indices(fan_axis_year_labels(range(start_year, start_year + horizon_years + 1))),
        "current_p10_series_rappen": [_percentile(values, 0.10) for values in current_fan_by_year],
        "current_p50_series_rappen": [_percentile(values, 0.50) for values in current_fan_by_year],
        "current_p90_series_rappen": [_percentile(values, 0.90) for values in current_fan_by_year],
        "target_p10_series_rappen": [_percentile(values, 0.10) for values in target_fan_by_year],
        "target_p50_series_rappen": [_percentile(values, 0.50) for values in target_fan_by_year],
        "target_p90_series_rappen": [_percentile(values, 0.90) for values in target_fan_by_year],
        # CCX-P3-FX: weitere Quantile DERSELBEN Pfade fuer den Faecher des
        # Beratungsberichts (eine Simulation fuer App und Bericht; keine
        # Methodik-Aenderung, nur zusaetzliche Auswertung).
        "target_p5_series_rappen": [_percentile(values, 0.05) for values in target_fan_by_year],
        "target_p25_series_rappen": [_percentile(values, 0.25) for values in target_fan_by_year],
        "target_p75_series_rappen": [_percentile(values, 0.75) for values in target_fan_by_year],
        # F23: Total-Vermoegen-Pfade (Gesamtvermoegen, Liabilities mit Lebensluecke).
        # Leer wenn der Aufrufer kein total_summary uebergeben hat.
        "total_current_p10_series_rappen": (
            [_percentile(values, 0.10) for values in total_current_fan_by_year] if has_total_paths else []
        ),
        "total_current_p50_series_rappen": (
            [_percentile(values, 0.50) for values in total_current_fan_by_year] if has_total_paths else []
        ),
        "total_current_p90_series_rappen": (
            [_percentile(values, 0.90) for values in total_current_fan_by_year] if has_total_paths else []
        ),
        "total_target_p10_series_rappen": (
            [_percentile(values, 0.10) for values in total_target_fan_by_year] if has_total_paths else []
        ),
        "total_target_p50_series_rappen": (
            [_percentile(values, 0.50) for values in total_target_fan_by_year] if has_total_paths else []
        ),
        "total_target_p90_series_rappen": (
            [_percentile(values, 0.90) for values in total_target_fan_by_year] if has_total_paths else []
        ),
        "current_annualized_return_p50_bps": _percentile(current_annualized_returns, 0.50),
        "target_annualized_return_p50_bps": _percentile(target_annualized_returns, 0.50),
        # Sprint U-P1 Fix C3: VaR_95 = -(5%-Quantil der Returns), als positive
        # Loss-Zahl (Industriekonvention). Vorher: 95%-Quantil einer auf [0,∞)
        # abgeschnittenen Loss-Verteilung. Bug: wenn <5% der Pfade negativ
        # waren, lieferte das verfaelschte (zu kleine) VaR-Werte, weil viele
        # Loss-Werte exakt 0 waren und das 95%-Quantil somit den Median-Loss
        # statt das echte Tail-Quantil traf.
        "target_var_95_1y_bps": max(0, -_percentile(target_year_one_returns, 0.05)),
        "target_cvar_95_1y_bps": max(0, -_conditional_percentile_average(target_year_one_returns, 0.05, upper_tail=False)),
        "target_loss_probability_1y_pct": _rate_pct(sum(1 for value in target_year_one_returns if value < 0), len(target_year_one_returns)),  # mcq4: DIE Prozentregel (wie Produkt)
        "target_max_drawdown_p50_bps": _percentile(target_max_drawdowns, 0.50),
        # 2026-06-14: IST-Risiko symmetrisch (gleiche MC-Methodik) fuer den
        # zweispaltigen SOLL-vs-IST-Kennzahlenvergleich im Frontend.
        "current_var_95_1y_bps": max(0, -_percentile(current_year_one_returns, 0.05)),
        "current_cvar_95_1y_bps": max(0, -_conditional_percentile_average(current_year_one_returns, 0.05, upper_tail=False)),
        "current_loss_probability_1y_pct": _rate_pct(sum(1 for value in current_year_one_returns if value < 0), len(current_year_one_returns)),  # mcq4: DIE Prozentregel (wie Produkt)
        "current_max_drawdown_p50_bps": _percentile(current_max_drawdowns, 0.50),
        "target_volatility_1y_bps": _stddev_bps(target_year_one_returns),
        "current_volatility_1y_bps": _stddev_bps(current_year_one_returns),
        # K-25a: risikofreier Satz der Sharpe-Ratio = Liquiditaetsrendite der
        # CMA dieses Laufs (kein Festwert), samt Quelle fuer App und PDF.
        **risk_free_reference_from_cma(cma),
        "target_max_drawdown_p95_bps": _percentile(target_max_drawdowns, 0.95),
        # DRAWDOWN-TIME-GRID-001 Nachweis: Methodenkennung, Teilschrittzahl und
        # die Kennzahl auf dem alten Jahresgitter. Damit ist fuer jeden Lauf
        # pruefbar, wie gross die Zeitgitter-Korrektur war, statt dass die
        # Methodenaenderung nur als Zahlensprung erscheint.
        "max_drawdown_model_version": DRAWDOWN_REFINEMENT_MODEL_VERSION,
        "max_drawdown_sub_steps_per_year": target_drawdown_refinement.sub_steps,
        "max_drawdown_bridge_log_volatility_bps": int(
            round(target_drawdown_refinement.log_volatility * 10000)
        ),
        "target_max_drawdown_annual_grid_p50_bps": _percentile(
            target_drawdown_refinement.annual_bps, 0.50
        ),
        "target_max_drawdown_annual_grid_p95_bps": _percentile(
            target_drawdown_refinement.annual_bps, 0.95
        ),
        "current_max_drawdown_annual_grid_p50_bps": _percentile(
            current_drawdown_refinement.annual_bps, 0.50
        ),
        "target_downside_probability_pct": downside_probability_pct,
        # #96 Verzehr/Sequence-of-Returns: Anteil Pfade mit aufgezehrtem Vermoegen
        # vor Horizontende + mittleres Erschoepfungsjahr (None = kein Verzehr-Risiko).
        "target_depletion_probability_pct": target_depletion_probability_pct,
        "target_depletion_median_year": target_depletion_median_year,
        # W4-4: kumuliert je Spalte (Stand Ende Jahr start_year + c - 1), dieselben
        # Pfade -- Verzehr am Planungs- und am Vergleichsjahr (with_longevity_depletion).
        "target_depletion_cumulative_pct_by_column": _depletion_cumulative_pct(target_depletion_offsets, horizon_years + 1),
        "target_depletion_cumulative_paths_by_column": _depletion_cumulative_paths(target_depletion_offsets, horizon_years + 1),  # C-H333-01
        "current_depletion_probability_pct": current_depletion_probability_pct,
        "current_depletion_median_year": current_depletion_median_year,
        "goal_summaries": goal_summaries,
        "current_goal_summaries": current_goal_summaries,
        "reserve_accounting_basis": RESERVE_ACCOUNTING_BASIS,
        "external_reserve_balance_series_rappen": reserve_balance,
        # A-4: Steuerbasis der Zahlen oben (nur mit Steuervertrag -- ohne
        # bleibt das Ergebnis Schluessel fuer Schluessel wie bisher).
        **(
            {
                "wealth_tax_basis": wealth_tax_contract.basis_id(),
                "wealth_tax_disclosure": wealth_tax_contract.disclosure(),
            }
            if wealth_tax_contract is not None else {}
        ),
        # R-00c: Kostenbasis der Zahlen oben (App, Bericht, PDF lesen sie hier).
        **({"cost_basis": dict(cost_basis)} if isinstance(cost_basis, dict) else {}),
        # H-316: Satz zum Vergleich IST gegen SOLL (eine Quelle fuer App/PDF/Bericht).
        **({"comparison_label": forecast_comparison(cost_basis)["label"]} if isinstance(cost_basis, dict) else {}),
    }

