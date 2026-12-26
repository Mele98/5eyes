"""H-310 «bfs» (Trockenlauf 3d): typisierter Veraltet-Grund fuer den Tafelwechsel.

Befund: wird eine Empfehlung wegen der neuen Sterbetafel veraltet, sagten alle
Kanaele pauschal "Vermögen, Cashflows oder Ziele haben sich seit der
Berechnung geändert" -- falsch, nichts davon hat sich geaendert.

Soll: Ursache ``kind="mortality_table"`` mit dem Text "Sterbetafel
aktualisiert (BFS 2025) – Planungshorizont neu berechnen" in jedem Kanal:
409-Meldung des Payload-Pfads, Depot-Check (Ursache + Warnung), Prognose-Gate
(Bericht/PDF), Beratungsreport (Hinweis + Asset-Allocation-Pruefung),
Depot-Check-PDF (409-Grund), Publikations-Frische (Status-API) und die
Depot-Check-Ansicht im Frontend. Die uebrigen Gruende bleiben unveraendert
(Querschnitt: Zielaenderung unter aktueller Tafel -> bisheriger Satz).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

TESTS_ROOT = Path(__file__).resolve().parent
if str(TESTS_ROOT) not in sys.path:
    sys.path.insert(0, str(TESTS_ROOT))

from test_bfs_table_freshness import _generate_under_previous_state, db_session  # noqa: E402,F401

CAUSE = "Sterbetafel aktualisiert (BFS 2025) – Planungshorizont neu berechnen"
GENERIC = "Vermögen, Cashflows oder Ziele"
FRONTEND = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "ares-main-12.js"


@pytest.fixture(params=["vor_h310", "spaetere_tafel"])
def stale_by_table(request, db_session, monkeypatch):
    """Allokation unter der Vorher-Tafel erzeugt, danach gilt BFS 2025.

    ``vor_h310``: Vorher-Code (kein Tafel-Feld im Hash, kein Schluessel in den
    Constraints). ``spaetere_tafel``: Code mit Feld, andere Tafelversion."""
    from services.allocation_input_staleness import allocation_inputs_stale_cause

    import services.portfolio_engine as pe

    hash_field = request.param == "spaetere_tafel"
    if not hash_field:
        # Vorher-Code: auch kein Tafel-Schluessel in den Constraints.
        monkeypatch.setattr(pe, "mortality_table_constraint_fields", lambda mandate: {})
    mandate, ta = _generate_under_previous_state(db_session, monkeypatch, hash_field=hash_field)
    assert ("mortality_table" in json.loads(ta.effective_constraints_json)) is hash_field
    assert allocation_inputs_stale_cause(db_session, mandate, ta) is None  # Positivkontrolle
    monkeypatch.undo()
    return db_session, mandate, ta


def test_payload_reason_is_typed_mortality_table(stale_by_table):
    from services.allocation_input_staleness import (
        allocation_inputs_stale_cause,
        allocation_inputs_stale_reason,
    )

    s, mandate, ta = stale_by_table
    reason = allocation_inputs_stale_reason(s, mandate, ta)
    assert reason is not None
    assert reason.kind == "mortality_table"
    assert reason.cause_text == CAUSE
    assert reason.startswith("Die gespeicherte Soll-Allokation ist veraltet: " + CAUSE + ".")
    assert GENERIC not in reason
    assert allocation_inputs_stale_cause(s, mandate, ta) == {"kind": "mortality_table", "text": CAUSE}


def test_every_channel_names_the_table(stale_by_table):
    import routers.pdf_reports as pdf_reports
    from core.fx_freshness import freshness_cause
    from services import advisory_report
    from services.depot_check import compute_depot_check
    from services.report_projection_gate import (
        publication_freshness,
        resolve_current_allocation_projection_gate,
    )

    s, mandate, ta = stale_by_table
    dc = compute_depot_check(s, mandate)
    assert dc["target_allocation_inputs_stale"] is True
    assert dc["target_allocation_inputs_stale_cause"] == {"kind": "mortality_table", "text": CAUSE}
    stale_warnings = [w for w in dc["warnings"] if w.startswith("Soll-Allokation ist veraltet")]
    assert stale_warnings == [
        "Soll-Allokation ist veraltet: " + CAUSE
        + " -- Band-Vergleiche unten sind nicht aussagekräftig. Strategie neu berechnen."
    ]

    gate = resolve_current_allocation_projection_gate(s, mandate)
    assert gate.reason == "inputs"
    assert gate.note.startswith(CAUSE + ". Prognosen dieser Strategie")
    assert GENERIC not in gate.advisor_message

    assert advisory_report._stale_allocation_hinweis(dc) == (
        "Hinweis: Soll-Allokation ist veraltet: " + CAUSE + "."
    )
    verdict = advisory_report._check_asset_allocation(dc, mandate)
    assert CAUSE in str(verdict) and GENERIC not in str(verdict)

    with pytest.raises(ValueError) as excinfo:
        pdf_reports._depotcheck_gate(mandate, s)
    assert "veraltet (" + CAUSE + ")" in str(excinfo.value)

    state = SimpleNamespace(
        status="PUBLISHED", reason_code=None, target_allocation_id=ta.id,
        envelope_id=None, drift=(),
    )
    fresh = publication_freshness(s, mandate, state)
    assert fresh["status"] == "STALE"
    assert fresh["causes"] == [freshness_cause("mortality_table", (), CAUSE)]
    assert fresh["causes"][0]["text"] == CAUSE
    assert CAUSE in fresh["message"] and GENERIC not in fresh["message"]


def test_frontend_depot_check_reads_the_typed_cause():
    source = FRONTEND.read_text(encoding="utf-8")
    start = source.index("function dcRenderBucketDrift")
    body = source[start:start + 900]
    assert "data.target_allocation_inputs_stale_cause" in body
    assert "Vermögen, Cashflows oder Ziele haben sich seit der Berechnung geändert" in body


def test_goal_change_under_current_table_keeps_the_generic_reason(db_session, monkeypatch):
    """Querschnitt: Allokation unter der aktuellen Tafel, danach Zielaenderung
    -> kein Tafelgrund, bisheriger Satz in allen Kanaelen."""
    from models.wealth import Goal
    from services.allocation_input_staleness import (
        allocation_inputs_stale_cause,
        allocation_inputs_stale_reason,
    )
    from services.depot_check import compute_depot_check
    from services.report_projection_gate import resolve_current_allocation_projection_gate
    import services.mortality.bfs as bfs
    import services.mortality.horizon as horizon

    mandate, ta = _generate_under_previous_state(db_session, monkeypatch, hash_field=True)
    monkeypatch.undo()
    # Unter der aktuellen Tafel neu erzeugen: Tafelversion = aktuelle.
    from services.portfolio_engine import generate_target_allocation
    from models.allocation import TargetAllocation

    assert horizon.BFS_TABLE_VERSION == bfs.BFS_TABLE_VERSION
    generate_target_allocation(db=db_session, mandate=mandate, user_id="advisor-1", preferences=None)
    db_session.commit()
    ta = db_session.query(TargetAllocation).filter(
        TargetAllocation.mandate_id == mandate.id, TargetAllocation.is_current == 1,
        TargetAllocation.deleted_at.is_(None),
    ).one()
    assert json.loads(ta.effective_constraints_json)["mortality_table"] == bfs.BFS_TABLE_VERSION
    assert allocation_inputs_stale_cause(db_session, mandate, ta) is None
    goal = db_session.query(Goal).filter(Goal.mandate_id == mandate.id).first()
    goal.target_amount_rappen = int(goal.target_amount_rappen or 0) + 100_000_00
    db_session.commit()

    reason = allocation_inputs_stale_reason(db_session, mandate, ta)
    assert reason is not None and reason.kind == "inputs"
    assert allocation_inputs_stale_cause(db_session, mandate, ta) == {"kind": "inputs", "text": None}
    dc = compute_depot_check(db_session, mandate)
    assert any(
        w.startswith("Soll-Allokation ist veraltet: Vermögen, Cashflows oder Ziele haben sich")
        for w in dc["warnings"]
    )
    gate = resolve_current_allocation_projection_gate(db_session, mandate)
    assert gate.note.startswith("Vermoegen, Cashflows oder Ziele haben sich")


def test_table_unused_at_generation_is_not_a_table_reason():
    """Schluessel vorhanden mit None (ohne Tafelbezug berechnet) -> kein
    Tafelgrund, auch wenn das Mandat heute die Tafel nutzt; gleiche Version
    -> kein Tafelgrund; ohne Tafelbezug heute -> kein Tafelgrund."""
    import services.mortality.horizon as horizon

    ta = lambda constraints: SimpleNamespace(effective_constraints_json=json.dumps(constraints))  # noqa: E731
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(horizon, "mortality_table_snapshot_fields",
                   lambda m: {"mortality_table": horizon.BFS_TABLE_VERSION})
        assert horizon.mortality_table_stale_cause(object(), ta({"mortality_table": None})) is None
        assert horizon.mortality_table_stale_cause(
            object(), ta({"mortality_table": horizon.BFS_TABLE_VERSION})) is None
        assert horizon.mortality_table_stale_cause(object(), ta({"mortality_table": "alt"})) == CAUSE
        assert horizon.mortality_table_stale_cause(object(), ta({})) == CAUSE
        mp.setattr(horizon, "mortality_table_snapshot_fields", lambda m: {})
        assert horizon.mortality_table_stale_cause(object(), ta({})) is None
