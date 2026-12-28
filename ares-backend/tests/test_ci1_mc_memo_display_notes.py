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
* Das Ergebnis ist mit und ohne Texte bitgleich (echter Lauf, kein Memo).
* Texte allein -> Memo-Treffer; andere Betraege -> kein Treffer.
"""
from __future__ import annotations

import json
import re
import sys
from dataclasses import replace
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import services.portfolio_engine as pe
import services.portfolio_engine_mc_simulation as mc
from services.portfolio_engine import BUCKET_FIELDS, PortfolioSummary, _run_allocation_monte_carlo
from tests.test_audit_f23_mc_total_paths import _common_kwargs, _zero_return_cma

NOTES = (
    "Vorsorge 'Säule 3a Bestand' (Säule 3a, Konto): gebunden, nominal 0.00 % p.a.",
    "Vorsorgevermögen wird nicht verwaltet, sondern deterministisch fortgeschrieben.",
)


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


def test_simulation_result_is_bit_identical_with_and_without_notes(monkeypatch):
    monkeypatch.setattr(pe, "_monte_carlo_simulations", lambda prefs: 40)
    with_notes = _run_allocation_monte_carlo(**_kwargs(_total(NOTES)))
    without = _run_allocation_monte_carlo(**_kwargs(_total()))
    assert with_notes["total_target_p50_series_rappen"], "Gesamtvermoegens-Pfade muessen gerechnet sein"
    assert _canon(with_notes) == _canon(without)


def test_notes_alone_hit_the_memo_but_other_amounts_do_not(monkeypatch):
    monkeypatch.setattr(pe, "_monte_carlo_simulations", lambda prefs: 40)
    monkeypatch.setattr(mc, "_MC_MEMO", type(mc._MC_MEMO)())
    stats = dict(mc._MC_MEMO_STATS)
    first = mc.memoized_allocation_monte_carlo(**_kwargs(_total(NOTES)))
    second = mc.memoized_allocation_monte_carlo(**_kwargs(_total()))
    assert mc._MC_MEMO_STATS["misses"] - stats["misses"] == 1
    assert mc._MC_MEMO_STATS["hits"] - stats["hits"] == 1
    assert _canon(first) == _canon(second)
    other = replace(_total(NOTES), amounts_rappen={**_total().amounts_rappen, "liquidity": 90_000_01},
                    total_rappen=_total().total_rappen + 1)
    mc.memoized_allocation_monte_carlo(**_kwargs(other))
    assert mc._MC_MEMO_STATS["misses"] - stats["misses"] == 2
    assert mc._MC_MEMO_STATS["hits"] - stats["hits"] == 1
    # Der Aufrufer behaelt seine Zusammenfassung unveraendert (kein Umschreiben der Eingabe).
    kw = _kwargs(_total(NOTES))
    mc.memoized_allocation_monte_carlo(**kw)
    assert kw["total_summary"].assumption_notes == NOTES
