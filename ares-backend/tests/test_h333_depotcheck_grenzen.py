"""Codex H-333 (27.12.) C-H333-08/-09: Grenzaussagen des Depotchecks exakt.

C-H333-09: «mindestens 80 %» zugeordnet entscheidet sich an Zaehler und Nenner
(Rappen), nie an der auf bps gerundeten Quote. 79'999 von 100'000 ist «unter
80 %» (gedruckt abgerundet 79.9 %), 80'000 und 80'001 erlauben die Aussage.
C-H333-08: bei nicht bewertbaren Titeln nennt der Kundentext nur Anzahl und
Grund, keinen bewerteten Teilbetrag (App-Statuszeile, API, Beratungsbericht).
Zusaetzlich (gleiche Fehlerklasse): «höchstens» in der Plausibilitaetspruefung
der Risikofaehigkeit aus aufgerundeten, nicht kaufmaennisch gerundeten Werten.

Orakel: Fraction (eigene Rechnung), nicht die Produktfunktion.
"""
from __future__ import annotations

import sys
from fractions import Fraction
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tests.test_h306_dc_rechnung import (  # noqa: E402,F401
    _add_holdings,
    _ext,
    _fixed_import_clock,
    _foundation,
    _live,
    _put_external,
    session_factory,
)

BOUNDARY = (79990, 79999, 80000, 80001)


def _floor_tenths(part: int, total: int) -> str:
    q = Fraction(part * 100, total)
    tenths = int(q * 10)  # floor fuer positive Werte
    return f"{tenths // 10}.{tenths % 10}"


def _result(**kw) -> dict:
    from types import SimpleNamespace

    from services.depot_check import _init_result_dict

    result = _init_result_dict(SimpleNamespace(id="m", base_currency="CHF"))
    result.update(ist_bewertung_status="vollstaendig", **kw)
    return result


def _warnings_for(assigned: int, total: int = 100000) -> list[str]:
    """Die Original-Hinweisfunktion mit einem Ergebnis, wie compute es fuellt."""
    from services.depot_check import _aggregate_warnings
    from services.product_exposures import aggregate_exposures, exposure_assignment, exposure_coverage_bps

    weights = {"a": assigned, "b": total - assigned}
    exposures = {"a": {"CH": 10000}}
    agg = aggregate_exposures(weights, exposures)
    result = _result(
        country_exposure_bps=agg, country_exposure_coverage_bps=exposure_coverage_bps(agg),
        country_exposure_drift_bps={"CH": agg["CH"] - 5000},
        soll_country_exposure_bps={"CH": 5000, "DE": 5000},
        exposure_zuordnung={"country": exposure_assignment(weights, exposures)},
    )
    _aggregate_warnings(result)
    return result["warnings"]


@pytest.mark.parametrize("assigned", BOUNDARY)
def test_coverage_threshold_uses_unrounded_amounts(assigned):
    warnings = _warnings_for(assigned)
    reached = Fraction(assigned, 100000) >= Fraction(4, 5)
    too_low = [w for w in warnings if w.startswith("Länder: keine Aussage")]
    assert bool(too_low) is (not reached), warnings
    assert any("Überhang" in w for w in warnings) is reached, warnings
    for text in too_low:
        # nie «nur 80.0 % … mindestens 80 %»: abgerundet und «unter 80 %»
        assert "unter 80 %" in text and f"({_floor_tenths(assigned, 100000)} %, abgerundet)" in text, text
        assert "80.0 %" not in text and "mindestens" not in text, text


def test_coverage_note_never_prints_the_threshold_when_missed():
    from services.product_exposures import coverage_too_low_note

    for assigned, total in ((79999, 100000), (7999999, 10000000), (4, 5 + 1), (1, 3), (0, 7)):
        text = coverage_too_low_note("Länder", assigned, total)
        assert f"({_floor_tenths(assigned, total)} %, abgerundet)" in text, text
        assert "80.0 %" not in text


def test_legacy_rounded_coverage_is_only_a_lower_bound():
    """Ohne Betraege (Altdaten) gilt die Untergrenze der gerundeten Quote:
    8000 bp kann 79.995 % sein -> keine Aussage; 8001 bp reicht."""
    from services.product_exposures import assignment_from_coverage_bps, coverage_reaches_statement_minimum

    assert not coverage_reaches_statement_minimum(assignment_from_coverage_bps(8000))
    assert coverage_reaches_statement_minimum(assignment_from_coverage_bps(8001))
    assert not coverage_reaches_statement_minimum(assignment_from_coverage_bps(0))


@pytest.mark.parametrize("open_bps,claims", [(2000, False), (1999, True), (0, True)])
def test_stored_result_without_amounts_reads_the_lower_bound(open_bps, claims):
    """Gespeicherte Ergebnisse ohne ``exposure_zuordnung``: wie bisher aus
    «nicht zugeordnet» gelesen, aber 2000 bp offen (gerundet) heisst nie
    «80 % zugeordnet»."""
    from services.depot_check import _aggregate_warnings
    from services.product_exposures import UNASSIGNED_EXPOSURE_KEY

    exposure = {"CH": 10000 - open_bps, **({UNASSIGNED_EXPOSURE_KEY: open_bps} if open_bps else {})}
    result = _result(country_exposure_bps=exposure, country_exposure_coverage_bps=10000 - open_bps,
                     country_exposure_drift_bps={"CH": 10000 - open_bps - 5000},
                     soll_country_exposure_bps={"CH": 5000, "DE": 5000})
    result.pop("exposure_zuordnung")
    _aggregate_warnings(result)
    assert any("Überhang" in w for w in result["warnings"]) is claims, result["warnings"]
    assert any("keine Aussage" in w for w in result["warnings"]) is not claims
    assert not any("80.0 %" in w for w in result["warnings"])


def test_open_part_is_disclosed_even_when_it_rounds_to_zero():
    from services.depot_check import _aggregate_warnings

    result = _result(country_exposure_bps={"CH": 10000}, country_exposure_coverage_bps=10000,
                     exposure_zuordnung={"country": {"zugeordnet": 99999, "gesamt": 100000}})
    _aggregate_warnings(result)
    assert any(w.startswith("Ohne Zuordnung (Anteil am Depot): Länder unter 0.1 %") for w in result["warnings"]), \
        result["warnings"]


@pytest.mark.parametrize("liquid,equity", [(79999, 20001), (80000, 20000)])
def test_live_depot_check_sector_coverage_at_the_boundary(session_factory, liquid, equity):
    """End-to-end: Konto (Sektor Cash) und Fremdaktie ohne Sektordaten."""
    with session_factory() as s:
        m, adv = _foundation(s)
        _put_external(s, m, adv, [
            _ext("Konto", "Liquidität", "CHF", 0) | {"market_value_rappen": liquid},
            _ext("Fremdaktie ohne Daten", "Aktien", "CHF", 0) | {"market_value_rappen": equity},
        ])
        live = _live(s, m, adv)
    assert live["exposure_zuordnung"]["sector"] == {"zugeordnet": liquid, "gesamt": liquid + equity}
    assert live["sector_exposure_coverage_bps"] == 8000  # gerundet in beiden Faellen gleich
    too_low = [w for w in live["warnings"] if w.startswith("Sektoren: keine Aussage")]
    if Fraction(liquid, liquid + equity) < Fraction(4, 5):
        assert too_low == [f"Sektoren: keine Aussage zu Über- oder Untergewichten – zugeordnet sind unter 80 % "
                           f"({_floor_tenths(liquid, liquid + equity)} %, abgerundet)."], live["warnings"]
    else:
        assert not too_low, live["warnings"]


@pytest.mark.parametrize("product_units,external", [(79999, 200010), (80000, 200000)])
def test_advisory_report_sector_analysis_at_the_boundary(session_factory, product_units, external):
    """Beratungsbericht (Branchen): Aktiensektoren aus derselben ungerundeten Abdeckung."""
    from routers.allocation import get_advisory_report

    with session_factory() as s:
        m, adv = _foundation(s)
        _add_holdings(s, m, {"Aktien Schweiz": product_units})
        _put_external(s, m, adv, [_ext("Fremdaktie ohne Daten", "Aktien", "CHF", 0)
                                  | {"market_value_rappen": external}])
        live = _live(s, m, adv)
        rep = get_advisory_report(m.id, db=s, current_user=adv)
    held = product_units * 10
    assert live["exposure_zuordnung"]["equity_sector"] == {"zugeordnet": held, "gesamt": held + external}
    analyse = rep["branchen"]["analyse"]
    if Fraction(held, held + external) < Fraction(4, 5):
        assert analyse == ("Sektoren der Aktien: keine Aussage zu Über- oder Untergewichten – zugeordnet sind "
                           f"unter 80 % ({_floor_tenths(held, held + external)} %, abgerundet)."), analyse
    else:
        assert "keine Aussage" not in analyse, analyse


# ------------------------------------------------------------------ C-H333-08
def test_incomplete_valuation_status_names_count_and_reason_only(session_factory):
    from tests.test_h306_dc_presentation import _render_app

    with session_factory() as s:
        m, adv = _foundation(s)
        _add_holdings(s, m, {"Aktien Schweiz": 9_000_000})
        _put_external(s, m, adv, [{"label": "Titel ohne Wert", "asset_class": "Aktien", "currency": "CHF"}])
        live = _live(s, m, adv)
    assert live["ist_bewertung_status"] == "unvollstaendig"
    assert live["bewerteter_teilbestand_rappen"] == 90_000_000  # intern, kein Kundentext
    note = live["ist_bewertung_hinweis"]
    assert note == ("Depot nicht vollständig bewertet: 1 Titel ohne belegten Wert. Quoten, Abweichungen und "
                    "Konzentration sind erst mit vollständiger Bewertung beurteilbar.")
    status = _render_app(live)["dc-bucket-drift"]
    assert "Depot nicht vollständig bewertet: 1 Titel ohne belegten Wert." in status
    for amount in ("900'000", "900000", "Teilbestand"):
        assert amount not in status and amount not in note


def test_complete_valuation_has_no_status_line(session_factory):
    from tests.test_h306_dc_presentation import _render_app

    with session_factory() as s:
        m, adv = _foundation(s)
        _put_external(s, m, adv, [_ext("Konto", "Liquidität", "CHF", 900_000)])
        live = _live(s, m, adv)
    assert live["ist_bewertung_status"] == "vollstaendig" and live["ist_bewertung_hinweis"] is None
    status = _render_app(live)["dc-bucket-drift"]
    assert "nicht vollständig bewertet" not in status and "IST nicht verfügbar" not in status


# --------------------------------------------- Risikofaehigkeit «höchstens»
@pytest.mark.parametrize("rappen,shown", [(1_234_501, "CHF 12'346"), (1_234_500, "CHF 12'345"),
                                          (1_234_549, "CHF 12'346"), (-1_234_567, "CHF -12'345"), (0, "CHF 0")])
def test_free_wealth_upper_bound_is_rounded_up(rappen, shown):
    from services.risk_capacity_plausibility import _chf_at_most

    assert _chf_at_most(rappen) == shown
    value = int(shown.replace("CHF ", "").replace("'", "")) * 100
    assert value >= rappen  # «höchstens» bleibt wahr


@pytest.mark.parametrize("income,expense", [(1_000_000, 876_000), (1_000_000, 880_000), (300_000, 200_000),
                                            (1_000_000, 1_004_000), (0, 5), (0, 0), (700_001, 0)])
def test_savings_rate_upper_bound_is_rounded_up(income, expense):
    from services.risk_capacity_plausibility import _savings_rate_pct_at_most

    exact = Fraction((income - expense) * 100, income) if income > 0 else Fraction(-100 if expense > 0 else 0)
    shown = _savings_rate_pct_at_most(income, expense)
    assert shown >= exact and shown - exact < 1, (shown, exact)


def test_plausibility_messages_state_true_upper_bounds():
    """«höchstens» im Kundentext/Beratertext: gedruckter Wert >= belegter Wert."""
    from tests.test_risk_capacity_plausibility import _declared, _recorded
    from services.risk_capacity_plausibility import CHECK_FREE_WEALTH, CHECK_SAVINGS, assess_plausibility

    result = assess_plausibility(_declared(), _recorded(
        liquid_assets_rappen=81_234_501,  # CHF 812'345.01 (Band ab CHF 1 Mio, Toleranz 10 %)
        gross_assets_rappen=120_000_000,
        recurring_expense_monthly_rappen=1_314_000,  # Sparquote 12.4 %
    ))
    by_check = {f["check"]: f for f in result["findings"]}
    free = by_check[CHECK_FREE_WEALTH]
    assert "höchstens CHF 812'346 " in free["message"] and free["recorded"] == "CHF 812'346", free
    savings = by_check[CHECK_SAVINGS]
    assert Fraction(1_500_000 - 1_314_000, 1_500_000) * 100 == Fraction(124, 10)
    assert "höchstens 13 % " in savings["message"] and savings["recorded"] == "13 %", savings
