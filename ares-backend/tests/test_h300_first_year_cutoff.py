"""H300-01 (Codex H-300, 21.12.2026): erstes Projektionsjahr ab Bewertungsstichtag.

Befund: Das heutige Vermoegen ist per Stichtag bewertet. Die IST-Jahrestabelle
(GET /clients/{id}/cashflow-projection) zaehlte im laufenden Jahr trotzdem den
ganzen Jahresfluss -- auch Zahlungen, die vor dem Stichtag schon geflossen und
damit im Bestand sind --, und die IST-Kurve gab dem Dezemberstand die volle
Jahresrendite. Die Engine (K-03/H285-01) zaehlt nur Zahlungen ab Stichtag.

Vertraege:
1. Tabelle = Engine (net_cashflow_series) im ersten Jahr, fuer Januar- und
   Dezember-Stichtag, bezahlt/heute faellig, Monats- und Jahresrhythmus.
2. Antwort nennt den Stichtag und die Restmonate des ersten Jahres.
3. IST-Kurve: erste Renditeperiode = Restmonate/12; ab dem Folgejahr voll.
"""
from __future__ import annotations

from datetime import date, datetime

import pytest

from models.wealth import Cashflow
from services.cashflow_timeline import net_cashflow_series
from services.valuation_clock import bound_valuation_date
from tests.import_day_clock import fixed_import_clock
from tests.livetest_monolith_js import run_js
from tests.test_h9_ist_projection_basis import NOW, _seed, session_factory  # noqa: F401

# KN6: das Jahr kommt aus dem Import-Anker NOW (keine eigene Wanduhr-Lesung),
# und jeder Test laeuft an diesem Tag -- der Router liest date.today() fuer
# das Startjahr; ueber den Jahreswechsel bliebe es sonst nicht YEAR. NOW ist
# ein UTC-Zeitpunkt, date.today() das lokale Datum: darum das lokale Jahr
# dieses Zeitpunkts (01.01. 00:30 Zuerich = 31.12. 23:30 UTC).
YEAR = datetime.fromisoformat(NOW).astimezone().year
_fixed_import_clock = fixed_import_clock(NOW)


def _projection(session, user):
    from routers.clients import cashflow_projection

    return cashflow_projection(
        "cl-ist", horizon_years=3, indexation=False, mandate_id="m-ist",
        target_currency=None, db=session, current_user=user,
    )


def _set_flows(session, flows):
    session.query(Cashflow).filter(Cashflow.client_id == "cl-ist").delete()
    for i, (kind, amount, frequency, valid_from) in enumerate(flows):
        session.add(Cashflow(
            id=f"h300-{i}", client_id="cl-ist", cashflow_type=kind, label=f"cf{i}",
            amount_rappen=amount, currency="CHF", frequency=frequency, nature="wiederkehrend",
            valid_from=valid_from, created_at=NOW, updated_at=NOW,
        ))
    session.commit()
    return session.query(Cashflow).filter(Cashflow.client_id == "cl-ist").all()


@pytest.mark.parametrize(
    ("stichtag", "flows", "expected_first", "months"),
    [
        # Dezember, undatiert jaehrlich: 1 Restmonat -> 65'000/12 - 58'000/12.
        ((12, 21), [("Income", 6_500_000, "jährlich", None), ("Expense", 5_800_000, "jährlich", None)],
         541_667 - 483_333, 1),
        # Januar-Stichtag 01.01.: volles Jahr.
        ((1, 1), [("Income", 6_500_000, "jährlich", None), ("Expense", 5_800_000, "jährlich", None)],
         700_000, 12),
        # Jahrestermin im Januar bereits bezahlt (seit 2020): im laufenden Jahr 0.
        ((12, 21), [("Income", 700_000, "jährlich", "2020-01-15")], 0, 1),
        # Heute faellig (Termin = Stichtag): noch nicht im Bestand -> zaehlt.
        ((12, 21), [("Income", 700_000, "jährlich", "2020-12-21")], 700_000, 1),
        # Monatsrhythmus seit 2020 am 21.: nur die Dezemberrate ab Stichtag.
        ((12, 21), [("Income", 50_000, "monatlich", "2020-01-21")], 50_000, 1),
        # Monatsrhythmus am 5.: Dezemberrate schon bezahlt -> 0.
        ((12, 21), [("Income", 50_000, "monatlich", "2020-01-05")], 0, 1),
    ],
)
def test_first_year_table_equals_engine_cutoff(session_factory, stichtag, flows, expected_first, months):  # noqa: F811
    with bound_valuation_date(date(YEAR, *stichtag)), session_factory() as session:
        user = _seed(session)
        cashflows = _set_flows(session, flows)
        body = _projection(session, user)
        engine_first = net_cashflow_series(cashflows, 1, start_year=YEAR)[0]
    assert body.years[0].net_rappen == engine_first == expected_first
    assert body.first_year_months == months
    assert body.valuation_date == date(YEAR, *stichtag).isoformat()
    # Ab dem Folgejahr volles Jahr (unveraendert).
    full = sum((1 if k == "Income" else -1) * a * (12 if f == "monatlich" else 1) for k, a, f, _v in flows)
    assert body.years[1].net_rappen == full


def test_first_return_period_is_shortened_to_remaining_months():
    """Echte Monolith-Funktion: 1 Restmonat -> (1+r)^(1/12) auf den Startwert,
    danach volle Jahresrendite; ohne Angabe (12) unveraendert."""
    scenario = """
      var rows=[{recurringNetRappen:58334,capitalNetRappen:0,netCashflowRappen:58334},
                {recurringNetRappen:700000,capitalNetRappen:0,netCashflowRappen:700000}];
      var a=buildBaselineProjectionFromComponentSeries(12500000,rows,91,['2026','2027','2028'],{firstYearMonths:1});
      var b=buildBaselineProjectionFromComponentSeries(12500000,rows,91,['2026','2027','2028'],{});
      return [a.seriesRappen,b.seriesRappen];
    """
    stub, full = run_js(
        ["buildBaselineProjectionFromComponentSeries"], scenario,
        prelude="function projectionYearLabels(r,y,l){return l;}function projectionSeriesCagrBps(){return 0;}",
    )
    first = round(12_500_000 * (1.0091 ** (1 / 12))) + 58_334
    assert abs(stub[1] - first) <= 1
    assert abs(stub[2] - (round(stub[1] * 1.0091) + 700_000)) <= 1
    assert abs(full[1] - (round(12_500_000 * 1.0091) + 58_334)) <= 1
