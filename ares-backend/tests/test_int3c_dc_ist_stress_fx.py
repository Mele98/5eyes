"""[INT] Runde 3c: #1148 (AUD-DC-02, IST-Stress im Depot-Check-PDF) x #1150
(H-306 Rest 1, Stresszahlen in der Referenzwaehrung).

#1148 rief ``compute_ist_stress(snapshot)`` ohne Kursquelle auf. Seit #1150
verlangt die Funktion ``fx`` (``StressFx``); bei offener Kundenfreigabe waere
das PDF mit gebundenem Depot-Check an einem TypeError gescheitert. Das PDF
muss dieselbe Rechnung liefern wie POST /depot-snapshots und
GET .../ist-stress: Kurse des Stresszeitraums in der Snapshot-Waehrung.
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from services import depot_check_snapshot as dca  # noqa: E402
from services import depot_snapshot as ds  # noqa: E402
from services.backtest_stress import StressFx  # noqa: E402
from tests.test_depot_check_analysis_snapshot import _snapshot  # noqa: E402
from tests.test_depot_snapshot_ist_stress import (  # noqa: E402,F401
    SCHEMA_FILE,
    _seed,
    session_factory,
)


def test_pdf_ist_stress_uses_reference_currency_fx_like_the_api(session_factory):
    with session_factory() as s:
        _advisor, mandate = _seed(s)
        snapshot = _snapshot(s, mandate)
        analysis = dca.build_depot_check_analysis(s, mandate, snapshot)
        got = dca.analysis_ist_stress(s, mandate, analysis)
        # H-314 W4-1: wie die API (GET .../stress-replays) mit den CHF-Ereignissen.
        expected = ds.compute_ist_stress(snapshot, StressFx(s, snapshot["currency"]), db=s)
    assert got is not None
    assert got == expected
    assert got["currency"] == snapshot["currency"]
    assert got.get("reference_currency") == snapshot["currency"]


def test_pdf_ist_stress_none_without_bound_snapshot(session_factory):
    with session_factory() as s:
        _advisor, mandate = _seed(s)
        assert dca.analysis_ist_stress(s, mandate, {"snapshot_id": None}) is None


def test_pdf_ist_stress_table_names_its_currency_basis():
    """Die IST-Stresstabelle im Depot-Check-PDF traegt dieselbe Waehrungsbasis
    wie die SOLL-Tabelle (H-306 Rest 1), samt nicht ausgewiesener Szenarien."""
    from services.backtest_stress import stress_currency_context
    from tests.test_h306_dc_presentation import _depot_b, _pages

    note = stress_currency_context("EUR", [{"label": "Ölkrise"}])["currency_note"]
    scen = [{"label": "Finanzkrise", "period": "2008-2009", "cumulative_return_bps": -1831,
             "max_drawdown_bps": 2400, "recovery_text": "28 Monate"}]
    pages = _pages(_depot_b(ist_stress_scenarios=scen, ist_stress_note=None, ist_stress_currency_note=note))
    page = next(p for p in pages if "gewichtet mit den Anteilen des heutigen Depots" in p)
    assert " ".join(note.split()) in page
    assert "Ölkrise" in page


def test_pdf_builder_binds_the_ist_currency_note(session_factory):
    with session_factory() as s:
        _advisor, mandate = _seed(s)
        snapshot = _snapshot(s, mandate)
        analysis = dca.build_depot_check_analysis(s, mandate, snapshot)
        got = dca.analysis_ist_stress(s, mandate, analysis)
    assert got["currency_note"]
    src = (BACKEND_ROOT / "routers" / "pdf_reports.py").read_text(encoding="utf-8")
    assert 'ist_stress_currency_note=(ist_stress or {}).get("currency_note")' in src
