"""H-314 W4-1 (G5): IST unvollstaendig bewertet -> Faktorschocks nur fuer den
Vorschlag; das heutige Depot ist «nicht berechnet» mit Grund (nie ein
Teilbestand als Depot). Ungehaltene Titel des Laufs zaehlen im SOLL mit."""
from __future__ import annotations

import pytest

from tests.test_ccx_p1_snapshot_hash import session_factory  # noqa: F401
from tests.test_k3_external_holdings import _depot_check, _item, _set_external
from tests.test_ccx_p4_allocation_publish import _finalizable_run
from tests.test_k3_external_holdings import _fixed_import_clock  # noqa: F401


@pytest.mark.timeout(300)
def test_incomplete_ist_shows_only_the_proposal(session_factory):  # noqa: F811
    _adv, mid, _aid, _run = _finalizable_run(session_factory, "w41inc")
    _set_external(session_factory, mid, [_item("bewertet", value=200_000_00), _item("offen", value=None)])
    dc = _depot_check(session_factory, mid)
    assert dc["ist_bewertung_status"] == "unvollstaendig"
    block = dc["hypothetical_stress"]
    assert block["status"] == "berechnet"
    assert block["ist"] is None and block["ist_reason_code"] == "STRESS_EXPOSURE_NOT_VALUED"
    assert block["soll"] is not None and block["soll_reason_code"] is None
    assert all(row["ist"]["status"] == "nicht_ausgewiesen" for row in block["zeilen"])
    assert dc["fund_characteristics"]["duration_coverage_bps"] is None  # kein IST, keine Abdeckung
    # SOLL = alle Zielbetraege des Laufs (auch ungehaltene Titel).
    targets = sum(int(p["target_amount_rappen"]) for p in _run_targets(session_factory, mid))
    assert block["soll"]["coverage"]["depot_value_rappen"] == targets
    first = block["hinweise"][0]
    assert first["punkte"][0].startswith("Heutiges Depot: ") and first["seiten"][0] == "ist"


def _run_targets(session_factory, mid):  # noqa: F811
    from models.mandates import Mandate
    from models.review import RecommendationPosition
    from services.depot_check import _select_latest_run

    with session_factory() as db:
        run = _select_latest_run(db, db.get(Mandate, mid))
        return [{"target_amount_rappen": p.target_amount_rappen}
                for p in db.query(RecommendationPosition).filter(RecommendationPosition.run_id == run.id).all()
                if (p.target_amount_rappen or 0) > 0 and p.product_id]
