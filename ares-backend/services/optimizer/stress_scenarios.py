"""Deterministische Stress-Szenarien fuer Optimizer-Audit (Phase 5.2).

Master-Spec: docs/planning/2026-05-05-stochastic-optimizer-spec.md (Sec D #15)

KEINE Constraints fuer den Solver, sondern POST-OPTIMIZATION Audit-Tests: nach
Solver-Konvergenz wird die Allocation in jedem Krisenpfad simuliert und in
OptimizerResult.stress_evaluations geschrieben (Beraterpanel «Stress-Tests
(historisch)»).

H-306 rest2 (Zusatzpunkt 6): Ares hat EINEN historischen Stresskatalog
(core.stress_catalog, Katalog-Hash in services.backtest_stress). Frueher hatte
der Optimierer eigene, vereinfachte Pfade mit anderen Zahlen fuer dieselbe
Krise (2008: Aktien -38 % statt -42 %) und eine nur hier vorhandene «Grosse
Depression 1929» ohne Quellenbeleg und ohne Kurse; beides ist entfallen. Die
Faktorpfade werden aus dem Katalog abgeleitet (Faktor = 1 + Rendite je Phase)
und wie dort ungesichert in die Referenzwaehrung umgerechnet.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

import numpy as np

from core.reason_codes import DomainError, ReasonCode
from core.customer_terms import stress_source_note
from core.customer_terms import STRESS_REFERENCE_MODEL_SUFFIX, STRESS_STORED_MODEL_WITHHELD_TEXT  # A1210-05
from core.stress_catalog import (
    STRESS_CATALOG, STRESS_CATALOG_CURRENCY, STRESS_CATALOG_PROXY_NAMES, fx_windows, scenario_period,
)

from .scenario_engine import BUCKET_ORDER, N_BUCKETS, simulate_wealth_paths


# ============================================================================
# Stress-Szenarien: Faktorpfade aus dem einen Katalog (core.stress_catalog)
# ============================================================================
# Pro Szenario: ndarray (n_phasen, 5) mit multiplikativen Faktoren in der
# NOTIERUNGSWAEHRUNG des Katalogs (Reihenfolge BUCKET_ORDER). Fuer Kunden-
# ausgaben nie direkt verwenden: ``convert_stress_scenarios`` rechnet in die
# Referenzwaehrung um.


def _catalog_factor_path(scenario: Mapping) -> np.ndarray:
    return np.array(
        [[1.0 + float(e.get(b, 0) or 0) / 10000.0 for b in BUCKET_ORDER]
         for e in scenario.get("annual_returns_bps", [])],
        dtype=np.float64,
    )


STRESS_SCENARIOS: dict[str, np.ndarray] = {
    sc["id"]: _catalog_factor_path(sc) for sc in STRESS_CATALOG
}


# ============================================================================
# Result-DataClass
# ============================================================================


@dataclass(frozen=True)
class StressResult:
    """Eval-Ergebnis pro Stress-Szenario."""
    scenario_name: str
    end_wealth_rappen: int
    min_year_wealth_rappen: int  # tiefster Pfad-Wert (kann negativ sein = Lebensluecke)
    # STRESS-SEMANTICS-001: peak-to-trough des FLUSSFREIEN Portfolio-Indexes
    # (cumprod(weights @ factors)), immer in [0, 10000]. Frueher auf dem
    # flussbehafteten Vermoegens-Pfad gerechnet -> Werte > 100 % moeglich.
    max_drawdown_bps: int
    # Flussfreie kumulierte Portfolio-Rendite ueber die Krisenjahre.
    cumulative_return_bps: int = 0
    # Gleicher Vermoegens-Lauf (gleiche Flows, gleiches Padding) OHNE Krise.
    baseline_end_wealth_rappen: int = 0
    # end_wealth - baseline_end_wealth = was die Krise selbst kostet.
    crisis_impact_end_wealth_rappen: int = 0


# ============================================================================
# Pad-Funktion fuer Stress-Pfade kuerzer als Optimizer-Horizon
# ============================================================================


def _pad_stress_to_horizon(
    stress_path: np.ndarray,
    horizon_years: int,
    pad_factor: float = 1.0,
) -> np.ndarray:
    """Padded Stress-Pfad auf horizon_years mit pad_factor (Default 1.0 = 0%).

    Stress-Szenarien sind typischerweise 3-5 Jahre. Wenn der Optimizer-
    Horizon laenger ist (z.B. 20J fuer Pension-Mandant), padded mit nominalen
    Returns - der Stress passiert in den ersten Jahren und danach laeuft
    es flat weiter. Das Padding ist KEINE Renditeprognose: sein Effekt auf
    End-/Min-Vermoegen wird in evaluate_stress_scenarios ueber eine
    No-Crisis-Baseline mit identischem Padding herausgerechnet
    (STRESS-SEMANTICS-001).
    """
    stress_years, n_buckets = stress_path.shape
    if stress_years >= horizon_years:
        return stress_path[:horizon_years].copy()
    padded = np.full((horizon_years, n_buckets), pad_factor, dtype=np.float64)
    padded[:stress_years] = stress_path
    return padded


def _portfolio_index_metrics(
    weights: np.ndarray, crisis_path: np.ndarray
) -> tuple[int, int]:
    """Max-Drawdown + kumulierte Rendite des flussfreien Portfolio-Indexes.

    Index_t = prod_{s<=t}(weights @ factors_s), Start 1.0 (= Peak zu t=0).
    Ohne Cashflows/Ziel-Ausgaben: das ist die Standard-Definition des
    Drawdowns einer Strategie. Returns (max_drawdown_bps in [0, 10000],
    cumulative_return_bps).
    """
    growth = crisis_path @ weights
    index = np.concatenate(([1.0], np.cumprod(growth)))
    running_peak = np.maximum.accumulate(index)
    drawdowns = np.where(running_peak > 0, (running_peak - index) / running_peak, 0.0)
    max_dd_bps = int(round(float(np.max(drawdowns)) * 10000))
    max_dd_bps = min(10000, max(0, max_dd_bps))
    cumulative_bps = int(round((float(index[-1]) - 1.0) * 10000))
    return max_dd_bps, cumulative_bps


def evaluate_stress_scenarios(
    *,
    weights: np.ndarray,
    initial_wealth_rappen: int,
    cashflow_series_rappen: list[int],
    liability_path_rappen: list[int] | None,
    horizon_years: int,
    scenarios: dict[str, np.ndarray] | None = None,
) -> dict[str, StressResult]:
    """Simuliert die Allocation in jedem Stress-Szenario, deterministisch.

    Zwei getrennte Sichten (STRESS-SEMANTICS-001):

    1. Portfolio-Sicht (flussfrei): ``max_drawdown_bps`` und
       ``cumulative_return_bps`` aus dem Index cumprod(weights @ factors)
       ueber die Krisenjahre. Unabhaengig von Vermoegen und Cashflows,
       Drawdown immer in [0, 10000].

    2. Vermoegens-Sicht (mit Kunden-Cashflows und Ziel-Ausgaben):
       ``end_wealth_rappen`` / ``min_year_wealth_rappen`` (kann negativ
       werden = Lebensluecke). Padding: der 3-5-jaehrige Krisenpfad wird mit
       Faktor 1.0 (= 0 % nominal) auf ``horizon_years`` aufgefuellt -- es
       werden bewusst KEINE Renditeannahmen fuer die Jahre nach der Krise
       erfunden. Weil dieses Padding (zusammen mit den Entnahmen) End- und
       Min-Vermoegen dominiert, wird derselbe Lauf zusaetzlich unter einer
       Baseline OHNE Krise gerechnet (alle Jahre Faktor 1.0, gleiche Flows):
       ``baseline_end_wealth_rappen``; ``crisis_impact_end_wealth_rappen`` =
       end_wealth - baseline_end_wealth zeigt, was die Krise selbst kostet.

    Nutzt simulate_wealth_paths der Engine - ein einzelner Pfad pro
    Szenario, also (1, horizon, 5) shape.
    """
    weights = np.asarray(weights, dtype=np.float64).reshape(N_BUCKETS)
    horizon_years = max(1, int(horizon_years))
    if scenarios is None:
        # nur Katalog-Arithmetik (Notierungswaehrung); Kundenausgaben gehen
        # ueber evaluate_stress_set (Referenzwaehrung).
        scenarios = STRESS_SCENARIOS

    def _simulate_end_and_min(path: np.ndarray) -> tuple[int, int]:
        wealth = simulate_wealth_paths(
            initial_wealth_rappen=initial_wealth_rappen,
            weights=weights,
            return_paths=path.reshape(1, horizon_years, N_BUCKETS),
            cashflow_series_rappen=cashflow_series_rappen,
            liability_path_rappen=liability_path_rappen,
        )[0]  # nur 1 path
        return int(round(wealth[-1])), int(round(np.min(wealth)))

    # Baseline ohne Krise: identisches Padding (Faktor 1.0) ueber alle Jahre.
    baseline_path = np.ones((horizon_years, N_BUCKETS), dtype=np.float64)
    baseline_end, _baseline_min = _simulate_end_and_min(baseline_path)

    results: dict[str, StressResult] = {}
    for name, stress in scenarios.items():
        stress = np.asarray(stress, dtype=np.float64)
        path = _pad_stress_to_horizon(stress, horizon_years)
        end_wealth, min_wealth = _simulate_end_and_min(path)
        crisis_years = min(stress.shape[0], horizon_years)
        max_dd_bps, cumulative_bps = _portfolio_index_metrics(
            weights, path[:crisis_years]
        )
        results[name] = StressResult(
            scenario_name=name,
            end_wealth_rappen=end_wealth,
            min_year_wealth_rappen=min_wealth,
            max_drawdown_bps=max_dd_bps,
            cumulative_return_bps=cumulative_bps,
            baseline_end_wealth_rappen=baseline_end,
            crisis_impact_end_wealth_rappen=end_wealth - baseline_end,
        )
    return results


def stress_results_to_dict(results: dict[str, StressResult]) -> dict[str, dict]:
    """Konvertiert StressResult-dict in JSON-serialisierbares dict-of-dicts.

    Wird im OptimizerResult.reasoning eingebettet bzw. als JSON-Spalte
    persistiert (Phase 6: extra Audit-Spalte stress_evaluations_json).
    """
    return {
        name: {
            "scenario_name": r.scenario_name,
            "end_wealth_rappen": r.end_wealth_rappen,
            "min_year_wealth_rappen": r.min_year_wealth_rappen,
            "max_drawdown_bps": r.max_drawdown_bps,
            "cumulative_return_bps": r.cumulative_return_bps,
            "baseline_end_wealth_rappen": r.baseline_end_wealth_rappen,
            "crisis_impact_end_wealth_rappen": r.crisis_impact_end_wealth_rappen,
        }
        for name, r in results.items()
    }


# ============================================================================
# H-306 rest2: Stresswerte in der Referenzwaehrung des Mandats
# ============================================================================
# Gleiche Regel und gleiche Phasen wie der Backtest-Stresskatalog
# (services.backtest_stress, PR #1150): jeder Faktor einer Anlageklasse, deren
# Notierungswaehrung (STRESS_CATALOG_CURRENCY) von der Referenzwaehrung
# abweicht, wird ungesichert mit den Kursen zu Beginn und Ende der Phase
# umgerechnet, f_ref = f_lokal * FX_Ende / FX_Beginn (= (1 + r) * FX_Ende /
# FX_Beginn). Die Kurse liefert ``fx`` (``services.backtest_stress.StressFx``:
# Quelle, Quellenprioritaet, Frischegrenzen und Kurspraezision wie der
# Backtest). Fehlt ein Kurs, wird das Szenario typisiert nicht ausgewiesen --
# nie ein Lokalwert.
STRESS_NO_FX_BASIS_MESSAGE = (
    "Ohne Wechselkurse des Krisenzeitraums keine Stresszahlen in der "
    "Referenzwährung; das Szenario wird nicht ausgewiesen."
)


@dataclass(frozen=True)
class StressScenarioSet:
    """In die Referenzwaehrung umgerechnete Stresspfade eines Laufs.

    ``scenarios``: Phasenpfade (Faktoren in Referenzwaehrung, eine Zeile je
    Katalogphase); ``years``: Kalenderjahr je Phase (Covid 2020: zwei Phasen
    in einem Jahr); ``unavailable``: je nicht umrechenbares Szenario Name,
    Reason-Code, Grund; ``fx_basis``: verwendete Kurse."""

    reference_currency: str
    scenarios: Mapping[str, np.ndarray]
    years: Mapping[str, tuple[int, ...]] = None  # type: ignore[assignment]
    unavailable: tuple[dict, ...] = ()
    fx_basis: tuple[dict, ...] = ()
    # d1chf2 (H-354 P2-D): Szenarien mit den Referenzreihen der Klassen
    # ``buckets`` (CHF: Obligationen = Anleihen Schweiz, wie im Backtest).
    # Gilt, sobald eine dieser Klassen gewichtet ist: ``scenarios`` ersetzt die
    # Pfade, ``missing`` (Name -> Grund) ist «nicht berechnet».
    reference: Mapping | None = None


def _catalog_meta(name: str, note: str | None = None) -> dict:
    # H-317: Datengrundlage wie im Backtest-Stress (Panel zeigt sie unter der Tabelle).
    note = note or stress_source_note(STRESS_CATALOG, STRESS_CATALOG_PROXY_NAMES)
    for sc in STRESS_CATALOG:
        if sc["id"] == name:
            return {"label": sc["label"], "period": scenario_period(sc), "source_note": note}  # H-311 WM-03
    return {"label": name, "period": None, "source_note": note}


def convert_stress_scenarios(fx) -> StressScenarioSet:
    """Rechnet die Katalogpfade mit den Kursen von ``fx`` in dessen
    Referenzwaehrung um (ungesichert, Phasengrenzen wie der Backtest)."""
    ref = str(getattr(fx, "reference_currency", "") or "").upper()
    converted: dict[str, np.ndarray] = {}
    years: dict[str, tuple[int, ...]] = {}
    unavailable: list[dict] = []
    # Codex C-H333-06: Verwendungsliste je Aufruf und Szenario (eine geteilte
    # Instanz traegt sonst die Kurse frueherer Rechnungen mit); nur Kurse
    # ausgewiesener Szenarien gehoeren zur Kursbasis.
    used: dict = {}
    # d1chf2 (H-354 P2-D): dieselben Referenzreihen-Zellen wie der Backtest-Stress.
    ref_source = getattr(fx, "reference_stress_catalog", None)
    ref_catalog = ref_source() if callable(ref_source) else None
    ref_paths: dict[str, np.ndarray] = {}
    for scenario in STRESS_CATALOG:
        name = scenario["id"]
        path = _catalog_factor_path(scenario)
        overlaid = ref_catalog["scenarios"].get(name) if ref_catalog else None
        ref_path = _catalog_factor_path(overlaid) if overlaid is not None else None
        if hasattr(fx, "used"):
            fx.used = {}
        # H-317b: eine Kursquelle je Szenario (wie compute_stress_bundle; Duck-Type,
        # keine Kante Optimierer -> Backtest-Service).
        select = getattr(fx, "select_source", None)
        if callable(select):
            select(scenario)
        try:
            for i, (start, end) in enumerate(fx_windows(scenario)):
                for j, bucket in enumerate(BUCKET_ORDER):
                    ccy = STRESS_CATALOG_CURRENCY[bucket]
                    if ccy != ref:
                        path[i, j] = path[i, j] * float(fx.ratio(ccy, start, end))
                    if ref_path is not None and ref_catalog["catalog_currency"][bucket] != ref:
                        ref_path[i, j] = ref_path[i, j] * float(fx.ratio(ccy, start, end))
        except DomainError as exc:
            unavailable.append({
                "scenario_name": name,
                # nur Kursgruende; statisch aufloesbar (Katalogvertrag wie #1150)
                "reason_code": (
                    ReasonCode.BACKTEST_FX_PRECISION_INSUFFICIENT
                    if exc.reason_code == ReasonCode.BACKTEST_FX_PRECISION_INSUFFICIENT
                    else ReasonCode.BACKTEST_FX_RATE_MISSING
                ),
                "message": exc.message,
            })
            continue
        converted[name] = path
        if ref_path is not None:
            ref_paths[name] = ref_path
        years[name] = tuple(int(e["year"]) for e in scenario["annual_returns_bps"])
        used.update(getattr(fx, "used", None) or {})
    reference = None
    if ref_catalog:
        reference = {
            "buckets": tuple(ref_catalog["buckets"]),
            "scenarios": ref_paths,
            "missing": {n: ref_catalog["missing_reasons"][n]["message"]
                        for n, sc in ref_catalog["scenarios"].items() if sc is None},
            # h357b: Grund je Szenario wie compute_stress_bundle.
            "missing_reason_codes": {n: ref_catalog["missing_reasons"][n]["reason_code"]
                                     for n, sc in ref_catalog["scenarios"].items() if sc is None},
            "source_note": ref_catalog["source_note"],
            # A1210-05: Fassung/Freigabe je Szenario mit Modellwerten.
            "modelled": dict(ref_catalog.get("modelled_scenarios") or {}),
        }
    return StressScenarioSet(
        reference_currency=ref,
        scenarios=converted,
        years=years,
        unavailable=tuple(unavailable),
        fx_basis=tuple(used[k] for k in sorted(used)),
        reference=reference,
    )


def _annual_factor_path(phases: np.ndarray, years: tuple[int, ...] | None) -> np.ndarray:
    """Vermoegens-Lauf rechnet in Jahresschritten: Phasen desselben
    Kalenderjahres je Anlageklasse multipliziert (Covid 2020: Crash x Erholung)."""
    if not years:
        return phases
    rows: list[np.ndarray] = []
    last = None
    for year, row in zip(years, phases):
        if year == last:
            rows[-1] = rows[-1] * row
        else:
            rows.append(np.array(row, dtype=np.float64))
        last = year
    return np.array(rows, dtype=np.float64)


def evaluate_stress_set(
    stress_set: StressScenarioSet | None, **evaluate_kwargs,
) -> dict[str, dict] | None:
    """Stress-Auswertung in der Referenzwaehrung (``evaluate_stress_scenarios``
    auf den umgerechneten Pfaden) inkl. nicht ausgewiesener Szenarien.
    ``None`` ohne Kursbasis (``stress_set`` fehlt): keine Zahlen."""
    if stress_set is None:
        return None
    years = stress_set.years or {}
    weights = np.asarray(evaluate_kwargs["weights"], dtype=np.float64).reshape(N_BUCKETS)
    ref = stress_set.reference
    use_ref = bool(ref) and any(weights[BUCKET_ORDER.index(b)] > 0 for b in ref["buckets"])
    paths = dict(stress_set.scenarios)
    missing: dict[str, str] = {}
    note = None
    if use_ref:
        missing = {n: m for n, m in ref["missing"].items() if n in paths}
        paths = {n: ref["scenarios"].get(n, p) for n, p in paths.items() if n not in missing}
        note = ref["source_note"]
    annual = {n: _annual_factor_path(p, years.get(n)) for n, p in paths.items()}
    results = evaluate_stress_scenarios(**evaluate_kwargs, scenarios=annual)
    ccy = stress_set.reference_currency
    payload = {}
    for name, entry in stress_results_to_dict(results).items():
        # Portfolio-Kennzahlen auf den Katalogphasen wie der Backtest-Stress
        # (Tiefpunkt innerhalb 2020 sichtbar); gleiche Krise = gleiche Zahl.
        dd, cum = _portfolio_index_metrics(weights, np.asarray(paths[name]))
        payload[name] = {**entry, "max_drawdown_bps": dd, "cumulative_return_bps": cum,
                         **_catalog_meta(name, note), "available": True,
                         "reference_currency": ccy, "currency_converted": True}
        # A1210-05: Bindung an Fassung/Freigabe (None = ohne Modellwerte); ein
        # Eintrag ohne den Schluessel ist Altbestand (vor A1210-05).
        modelled = (ref.get("modelled") or {}) if use_ref else {}
        payload[name]["stress_model"] = dict(modelled[name]) if name in modelled else None
    for name, message in missing.items():
        # d1chf2: Referenzreihe ohne Wert -> nicht berechnet (nie die Katalogzelle)
        payload[name] = {
            "scenario_name": name,
            "reason_code": (ReasonCode.STRESS_MODEL_NOT_RELEASED
                            if (ref.get("missing_reason_codes") or {}).get(name) == ReasonCode.STRESS_MODEL_NOT_RELEASED
                            else ReasonCode.STRESS_REFERENCE_SERIES_MISSING),
            "message": message, **_catalog_meta(name, note), "available": False,
            "reference_currency": ccy, "currency_converted": False,
        }
    for item in stress_set.unavailable:
        if item["scenario_name"] in missing:
            continue  # wie compute_stress_bundle: fehlende Referenzreihe vor Kursgrund
        payload[item["scenario_name"]] = {
            **item, **_catalog_meta(item["scenario_name"], note), "available": False,
            "reference_currency": ccy, "currency_converted": False,
        }
    order = list(STRESS_SCENARIOS)
    return dict(sorted(payload.items(), key=lambda kv: order.index(kv[0]) if kv[0] in order else len(order)))


def stress_reasoning_lines(stress_evals: dict[str, dict] | None) -> list[str]:
    """Begruendungszeilen (Praefix ``Stress '`` bzw. ``Stress-Auswertung``, die
    der Router ohne Kundenfreigabe entfernt) in der Referenzwaehrung."""
    if stress_evals is None:
        return [f"Stress-Auswertung nicht ausgewiesen: {STRESS_NO_FX_BASIS_MESSAGE}"]
    lines = []
    for name, r in stress_evals.items():
        if not r.get("available"):
            lines.append(f"Stress '{name}' nicht ausgewiesen: {r.get('message')}")
            continue
        # AA-UX-FORMAT-001: Tausendertrennung gerades Apostroph (wie PDFs).
        impact = f"{r['crisis_impact_end_wealth_rappen'] / 100:+,.0f}".replace(",", "'")
        lines.append(
            f"Stress '{name}': Portfolio kumuliert {r['cumulative_return_bps'] / 100:+.1f}%, "
            f"Max. Drawdown (Portfolio) {r['max_drawdown_bps'] / 100:.1f}%, "
            f"Krisen-Effekt auf End-Vermoegen {impact} {r['reference_currency']} "
            "(vs. gleicher Verlauf ohne Krise; ungesichert umgerechnet)."
        )
    return lines


STRESS_LEGACY_UNCONVERTED_MESSAGE = (
    "Ältere Auswertung ohne Umrechnung in die Referenzwährung; die Zahlen "
    "werden nicht ausgewiesen. Strategie neu berechnen."
)


def stored_stress_in_reference_currency(parsed: Mapping) -> dict:
    """Gespeicherte Auswertung fuer die Ausgabe: Eintraege aus der Zeit vor
    H-306 rest2 (Lokalwerte, ohne ``currency_converted``) werden typisiert
    nicht ausgewiesen; die gespeicherte Spalte selbst bleibt unveraendert."""
    out: dict = {}
    for name, entry in parsed.items():
        entry = entry if isinstance(entry, Mapping) else {}
        if entry.get("currency_converted") is True or entry.get("available") is False:
            out[name] = dict(entry)
        else:
            out[name] = {
                "scenario_name": name, "available": False,
                "reason_code": ReasonCode.BACKTEST_FX_RATE_MISSING,
                "message": STRESS_LEGACY_UNCONVERTED_MESSAGE, "currency_converted": False,
            }
    return out


def _model_binding_valid(tag: Mapping, release: Mapping | None) -> bool:
    rel = (release or {}).get("release") or {}
    return bool(release and release.get("released") is True and tag.get("release_id")
                and (tag.get("model_version"), tag.get("model_sha256"), tag.get("release_id"),
                     tag.get("decision_sha256"))
                == (release.get("model_version"), release.get("model_sha256"), rel.get("id"),
                    rel.get("decision_sha256")))


def stored_stress_model_withheld(parsed: Mapping | None) -> bool:
    """Braucht die gespeicherte Auswertung den Freigabestand? (nur dann lesen)"""
    return isinstance(parsed, Mapping) and any(
        isinstance(e, Mapping) and e.get("available") is True
        and (isinstance(e.get("stress_model"), Mapping) or _legacy_model_entry(e))
        for e in parsed.values())


def _legacy_model_entry(entry: Mapping) -> bool:
    """Altbestand (vor A1210-05, ohne Bindungsschluessel) mit Modellquelle."""
    return "stress_model" not in entry and STRESS_REFERENCE_MODEL_SUFFIX in str(entry.get("source_note") or "")


def gate_stored_stress_model(parsed: Mapping, release: Mapping | None) -> tuple[dict, set[str]]:
    """A1210-05 (H-380): gespeicherte Solver-Auswertungen unterliegen beim
    LESEN demselben Gate und Widerruf wie die Live-Rechnung. Ein Szenario mit
    Modellwerten (``stress_model``: Fassung und Freigabe zur Zeit der
    Rechnung) bleibt nur, wenn heute genau diese Freigabe gilt; Altbestand
    ohne Bindung (Modellquelle im Hinweis) wird zurueckgehalten. Rueckgabe:
    (Auswertung, zurueckgehaltene Szenario-Ids); gespeichert bleibt alles."""
    out: dict = {}
    withheld: set[str] = set()
    for name, entry in parsed.items():
        entry = dict(entry) if isinstance(entry, Mapping) else {}
        tag = entry.get("stress_model")
        legacy = _legacy_model_entry(entry)
        if entry.get("available") is True and (legacy or (isinstance(tag, Mapping)
                                                           and not _model_binding_valid(tag, release))):
            withheld.add(str(name))
            entry = {"scenario_name": name, "available": False, "reason_code": ReasonCode.STRESS_MODEL_NOT_RELEASED,
                     "message": STRESS_STORED_MODEL_WITHHELD_TEXT, "label": entry.get("label"),
                     "period": entry.get("period"), "reference_currency": entry.get("reference_currency"),
                     "currency_converted": False}
        out[name] = entry
    return out, withheld


def is_stress_line_of(line: Any, scenario_ids: set[str]) -> bool:
    """Begruendungszeile eines zurueckgehaltenen Szenarios (A1210-05)."""
    return isinstance(line, str) and any(line.startswith(f"Stress '{sid}'") for sid in scenario_ids)


def is_unconverted_stress_line(line: str) -> bool:
    """Gespeicherte Begruendungszeile mit Stress-Lokalwerten (vor H-306 rest2)."""
    return line.startswith("Stress '") and ": Portfolio kumuliert" in line and "ungesichert umgerechnet" not in line
