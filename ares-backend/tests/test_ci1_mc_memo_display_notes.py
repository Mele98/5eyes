"""CI-1 (H-344): Memo-Schluessel der Monte-Carlo-Simulation ohne reine Anzeigetexte.

Befund: Strategie (``generate_target_allocation``) und Empfehlung
(``generate_recommendation_run``) uebergeben fuer dieselbe Allokation dieselben
Betraege, die Gesamtvermoegens-Zusammenfassung aber einmal mit und einmal ohne
``assumption_notes`` (Vorsorge-Hinweistexte fuer die Begruendung). Die Texte
standen im Memo-Schluessel; die zweite, identische Simulation lief erneut
(gemessen: 4 statt 2 Laeufe je Foundation-Generate, je ~14 s lokal).

Vertrag:
* Kein Simulationsmodul liest ``assumption_notes`` (statischer Waechter). Wer
  das Feld kuenftig in der Simulation liest, macht diesen Test rot und muss den
  Schluessel wieder vollstaendig machen.
* Das Ergebnis ist mit und ohne Texte bitgleich (echter Lauf, kein Memo),
  auch mit externer Fundament-Projektion (Direktimmobilie/Hypothek) und Zielen.
* Texte allein -> Memo-Treffer, und der Treffer ist bitgleich mit einem
  direkten Lauf auf den Eingaben des zweiten Aufrufs.
* Jede andere Eingabe (jeder Parameter, jedes Feld der Zusammenfassungen,
  jeder Bucket-Betrag) -> kein Treffer. Die Liste ist an die Signatur und an
  ``fields(PortfolioSummary)`` gebunden: ein neuer Parameter oder ein neues
  Feld macht den Test rot, bis er hier eine Variante hat (H-346 B2).
"""
from __future__ import annotations

import copy
import inspect
import json
import re
import sys
from dataclasses import fields, replace
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import services.portfolio_engine as pe
import services.portfolio_engine_mc_simulation as mc
from services.portfolio_engine import BUCKET_FIELDS, PortfolioSummary, _run_allocation_monte_carlo
from core.bucket_apportionment import largest_remainder
from models.wealth import Goal
from tests.test_audit_f23_mc_total_paths import _common_kwargs, _zero_return_cma

NOTES = (
    "Vorsorge 'Säule 3a Bestand' (Säule 3a, Konto): gebunden, nominal 0.00 % p.a.",
    "Vorsorgevermögen wird nicht verwaltet, sondern deterministisch fortgeschrieben.",
)
# Unabhaengig vom Modul festgehalten: der Miss-Waechter darf seine Ausnahmen
# nicht aus dem Code lesen, den er prueft.
DISPLAY_ONLY = ("assumption_notes",)
NOTES_B = ("B-Text völlig anders", "B-Text 2", "B-Text 3")


def _cma():
    cma = _zero_return_cma()
    cma.equity_intl_return_bps, cma.equity_intl_vol_bps = 650, 1600
    cma.bonds_chf_ig_return_bps, cma.bonds_chf_ig_vol_bps = 150, 450
    cma.liquidity_return_bps = 40
    return cma


def _kwargs(total: PortfolioSummary) -> dict:
    advisory = PortfolioSummary(
        amounts_rappen={"equities": 300_000_00, "bonds": 150_000_00, "real_estate": 0, "alternatives": 0, "liquidity": 50_000_00},
        total_rappen=500_000_00,
    )
    kw = _common_kwargs(advisory=advisory, total=total, cashflow=[-2_000_000, 0, 1_500_000, -4_000_000, 0, 0])
    kw["cma"] = _cma()
    kw["targets"] = {"equities": 5000, "bonds": 3500, "real_estate": 0, "alternatives": 0, "liquidity": 1500}
    kw["minimums"] = {"equities": 4000, "bonds": 2500, "real_estate": 0, "alternatives": 0, "liquidity": 500}
    kw["maximums"] = {"equities": 6000, "bonds": 4500, "real_estate": 0, "alternatives": 0, "liquidity": 2500}
    return kw


def _total(notes=()) -> PortfolioSummary:
    amounts = {"equities": 400_000_00, "bonds": 150_000_00, "real_estate": 0, "alternatives": 0, "liquidity": 90_000_00}
    return PortfolioSummary(amounts_rappen=amounts, total_rappen=sum(amounts.values()), assumption_notes=tuple(notes))


def _canon(result: dict) -> str:
    return json.dumps(result, sort_keys=True, default=repr)


def test_no_simulation_module_reads_the_display_only_fields():
    allowed = {
        "services/portfolio_engine.py",  # Felddefinition PortfolioSummary
        "services/portfolio_engine_pension_positions.py",  # schreibt die Texte
        "services/portfolio_engine_house_matrix.py",  # Begruendung (nicht Teil der Simulation)
        "services/portfolio_engine_mc_simulation.py",  # nur _MC_KEY_DISPLAY_ONLY_FIELDS
    }
    readers = set()
    for path in list((BACKEND_ROOT / "services").rglob("*.py")) + list((BACKEND_ROOT / "core").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if any(field in text for field in mc._MC_KEY_DISPLAY_ONLY_FIELDS):
            readers.add(path.relative_to(BACKEND_ROOT).as_posix())
    assert readers == allowed, sorted(readers ^ allowed)
    mc_source = (BACKEND_ROOT / "services/portfolio_engine_mc_simulation.py").read_text(encoding="utf-8")
    assert mc_source.count("assumption_notes") == 1, "die Simulation liest das Feld jetzt -- Schluessel wieder vollstaendig machen"
    assert "portfolio_engine_house_matrix" not in mc_source
    for name in mc._MC_ENVIRONMENT_MODULES:
        rel = "services/" + name.split(".", 1)[1].replace(".", "/") + ".py"
        if rel not in allowed and (BACKEND_ROOT / rel).exists():
            assert not re.search(r"assumption_notes", (BACKEND_ROOT / rel).read_text(encoding="utf-8")), rel


def _goal() -> Goal:
    return Goal(
        id="goal-ci1", mandate_id="mandate-f23", client_id="client-ci1", goal_family="Cashflow",
        goal_type="Einmalige_Ausgabe", label="Renovation", rank=1, weight_bps=10000,
        goal_scope="Beratungsvermögen", value_mode="nominal", target_amount_rappen=60_000_00,
        horizon_years=2, hardness="Hart", is_active=1,
        created_at="2026-03-27T00:00:00.000Z", updated_at="2026-03-27T00:00:00.000Z",
    )


def _foundation(horizon_years: int) -> dict:
    n = horizon_years + 1
    return {
        "property_series_rappen": [800_000_00 + 10_000_00 * year for year in range(n)],
        "liability_series_rappen": [500_000_00 - 5_000_00 * year for year in range(n)],
        "pledged_asset_series_rappen": [0] * n,
    }


def _rich_kwargs(total: PortfolioSummary) -> dict:
    """Wie ``_kwargs`` plus Direktimmobilie/Hypothek (externes Fundament) und ein Ziel."""
    foundation = _foundation(len(_kwargs(total)["cashflow_projection_series_rappen"]))
    property_rappen = foundation["property_series_rappen"][0]
    total = replace(total, amounts_rappen={**total.amounts_rappen, "real_estate": property_rappen},
                    total_rappen=total.total_rappen + property_rappen)
    kw = _kwargs(total)
    kw["total_wealth_rappen"] = total.total_rappen - foundation["liability_series_rappen"][0]
    kw["goals"] = [_goal()]
    kw["external_foundation_projection"] = foundation
    kw["total_liabilities_rappen"] = kw["external_foundation_projection"]["liability_series_rappen"][0]
    return kw


def test_display_only_fields_are_exactly_the_notes():
    assert mc._MC_KEY_DISPLAY_ONLY_FIELDS == DISPLAY_ONLY


def test_simulation_result_is_bit_identical_with_and_without_notes(monkeypatch):
    monkeypatch.setattr(pe, "_monte_carlo_simulations", lambda prefs: 40)
    with_notes = _run_allocation_monte_carlo(**_kwargs(_total(NOTES)))
    without = _run_allocation_monte_carlo(**_kwargs(_total()))
    assert with_notes["total_target_p50_series_rappen"], "Gesamtvermoegens-Pfade muessen gerechnet sein"
    assert _canon(with_notes) == _canon(without)


def test_bit_identical_with_external_foundation_and_goals(monkeypatch):
    monkeypatch.setattr(pe, "_monte_carlo_simulations", lambda prefs: 40)
    plain = _run_allocation_monte_carlo(**_kwargs(_total()))
    with_notes = _run_allocation_monte_carlo(**_rich_kwargs(_total(NOTES)))
    advisory_notes = _rich_kwargs(_total(NOTES_B))
    advisory_notes["advisory_summary"] = replace(advisory_notes["advisory_summary"], assumption_notes=NOTES)
    with_other_notes = _run_allocation_monte_carlo(**advisory_notes)
    without = _run_allocation_monte_carlo(**_rich_kwargs(_total()))
    no_goal = _run_allocation_monte_carlo(**{**_rich_kwargs(_total()), "goals": []})
    # Fundament und Ziel wirken wirklich (sonst prueft der Vergleich nichts Neues).
    assert _canon(without) != _canon(plain)
    assert _canon(without) != _canon(no_goal)
    assert _canon(with_notes) == _canon(without)
    assert _canon(with_other_notes) == _canon(without)


def test_notes_alone_hit_the_memo_and_the_hit_equals_a_direct_run(monkeypatch):
    monkeypatch.setattr(pe, "_monte_carlo_simulations", lambda prefs: 40)
    monkeypatch.setattr(mc, "_MC_MEMO", type(mc._MC_MEMO)())
    stats = dict(mc._MC_MEMO_STATS)
    mc.memoized_allocation_monte_carlo(**_rich_kwargs(_total(NOTES)))
    second_kwargs = _rich_kwargs(_total(NOTES_B))
    second_kwargs["advisory_summary"] = replace(second_kwargs["advisory_summary"], assumption_notes=NOTES)
    second = mc.memoized_allocation_monte_carlo(**second_kwargs)
    assert mc._MC_MEMO_STATS["misses"] - stats["misses"] == 1
    assert mc._MC_MEMO_STATS["hits"] - stats["hits"] == 1
    direct = _run_allocation_monte_carlo(**copy.deepcopy(second_kwargs))
    assert _canon(second) == _canon(direct)
    blob = _canon(second)
    assert not any(text in blob for text in NOTES + NOTES_B)
    # Der Aufrufer behaelt seine Zusammenfassung unveraendert (kein Umschreiben der Eingabe).
    assert second_kwargs["total_summary"].assumption_notes == NOTES_B
    assert second_kwargs["advisory_summary"].assumption_notes == NOTES


def _bump(value):
    """Kleinste Aenderung eines Werts (anderer Schluessel, gleiche Form wo moeglich)."""
    if value is None:
        return {"ci1": 1}
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        return value + 1
    if isinstance(value, str):
        return value + "-x"
    if isinstance(value, list):
        return value + [0] if not value else [_bump(value[0])] + value[1:]
    if isinstance(value, dict):
        if not value:
            return {"ci1": 1}
        first = sorted(value)[0]
        return {**value, first: _bump(value[first])}
    raise AssertionError(f"keine Variante fuer {type(value).__name__}")


def _summary_variants(name: str, summary: PortfolioSummary) -> dict:
    out = {}
    for f in fields(PortfolioSummary):
        if f.name in DISPLAY_ONLY:  # bewusst nicht aus dem Modul gelesen (Mutante M2)
            continue
        value = getattr(summary, f.name)
        if f.name == "amounts_rappen":
            for bucket in BUCKET_FIELDS:
                out[f"{name}.amounts_rappen[{bucket}]+1"] = replace(
                    summary, amounts_rappen={**value, bucket: value.get(bucket, 0) + 1})
        else:
            out[f"{name}.{f.name}"] = replace(summary, **{f.name: _bump(value)})
    return out


def _all_variants(base: dict) -> dict:
    parameters = list(inspect.signature(_run_allocation_monte_carlo).parameters)
    variants = {}
    for name in parameters:
        value = base.get(name, inspect.signature(_run_allocation_monte_carlo).parameters[name].default)
        if isinstance(value, PortfolioSummary):
            for label, summary in _summary_variants(name, value).items():
                variants[label] = {**copy.deepcopy(base), name: summary}
        elif name == "cma":
            cma = copy.deepcopy(base["cma"])
            cma.equity_intl_vol_bps += 1
            variants[name] = {**copy.deepcopy(base), name: cma}
        elif name == "goals":
            goal = _goal()
            goal.target_amount_rappen += 1
            variants[name] = {**copy.deepcopy(base), name: [goal]}
            variants["goals[]"] = {**copy.deepcopy(base), name: []}
        else:
            variants[name] = {**copy.deepcopy(base), name: _bump(copy.deepcopy(value))}
    covered = {label.split(".")[0].split("[")[0] for label in variants}
    assert covered == set(parameters), sorted(covered ^ set(parameters))
    return variants


def test_every_other_input_misses_the_memo(monkeypatch):
    """Generischer Miss-Waechter: jeder Parameter und jedes Feld der beiden
    Zusammenfassungen (ausser den Anzeigefeldern) einzeln minimal geaendert ->
    neuer Schluessel. Die Simulation selbst ist ersetzt: geprueft wird nur der
    Schluessel, nicht die Gueltigkeit der Variante."""
    calls = []

    def fake_run(**kwargs):
        calls.append(kwargs)
        return {"call": len(calls)}

    monkeypatch.setattr(mc, "_MC_MEMO", type(mc._MC_MEMO)())
    monkeypatch.setattr(mc, "_MC_MEMO_LIMIT", 10_000)
    monkeypatch.setattr(mc, "_run_allocation_monte_carlo", fake_run)
    base = _rich_kwargs(_total(NOTES))
    base["advisory_summary"] = replace(base["advisory_summary"], pension_bound_rappen=0,
                                       pension_exposure_amounts_rappen={"equities": 0})
    base["total_summary"] = replace(base["total_summary"], pension_bound_rappen=10_000_00,
                                    pension_exposure_amounts_rappen={"equities": 5_000_00, "bonds": 5_000_00})
    mc.memoized_allocation_monte_carlo(**copy.deepcopy(base))
    assert len(calls) == 1 and len(mc._MC_MEMO) == 1
    # Kontrolle: identische Eingabe und Texte allein treffen.
    mc.memoized_allocation_monte_carlo(**copy.deepcopy(base))
    notes_only = copy.deepcopy(base)
    notes_only["total_summary"] = replace(notes_only["total_summary"], assumption_notes=NOTES_B)
    notes_only["advisory_summary"] = replace(notes_only["advisory_summary"], assumption_notes=NOTES)
    mc.memoized_allocation_monte_carlo(**notes_only)
    assert len(calls) == 1
    hits = []
    variants = _all_variants(base)
    assert len(variants) >= 30
    for label, kwargs in variants.items():
        before, entries = len(calls), len(mc._MC_MEMO)
        mc.memoized_allocation_monte_carlo(**kwargs)
        # Neuer Lauf UND neuer Memo-Eintrag (nicht der TypeError-Ausweg ohne Schluessel).
        if len(calls) != before + 1 or len(mc._MC_MEMO) != entries + 1:
            hits.append(label)
    assert hits == [], f"Memo-Treffer trotz geaenderter Eingabe: {hits}"


def test_largest_remainder_checks_the_amount_before_the_weights():
    """H-346 B3: Der Schnellweg prueft ``total`` vor den Gewichten; die
    Fehlerart bleibt wie vor dem Schnellweg."""
    with pytest.raises(ValueError, match="Betrag muss >= 0 sein"):
        largest_remainder(-1, None, ("a",))
    with pytest.raises(ValueError, match="Betrag muss >= 0 sein"):
        largest_remainder(-1, {"a": -1}, ("a",))
