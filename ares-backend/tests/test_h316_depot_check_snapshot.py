"""H-316 §5.1: der gespeicherte Depot-Check (V3) bindet die Gebuehren je
Vergleichsseite; JSON und PDF lesen den gebundenen Kostenvergleich, eine
spaetere Benchmark-Gebuehr erscheint als «Stand vom …», eine IST-Gebuehr macht
die Strategie veraltet (F12); V2 bleibt lesbar.
"""
from __future__ import annotations

import copy
import json

import pytest

from models.wealth import WealthPosition
from routers.pdf_reports import _build_depotcheck_data
from services import depot_check_snapshot as dca
from services.depot_snapshot import _sha256
from tests.test_depot_check_bound_inputs import _stored
from tests.test_depot_e2e_snapshot_identity import session_factory  # noqa: F401

FEE = json.dumps({"annual_bps": 110, "as_of": "2026-11-30", "fee_origin": "client_statement",
                  "vat_rate_bps": 810, "vat_status": "plus_vat"}, sort_keys=True, separators=(",", ":"))


def _advisory_depot(session, mandate):
    from core.fee_agreement import is_provider_fee_depot

    rows = session.query(WealthPosition).filter(
        WealthPosition.client_id == mandate.client_id, WealthPosition.deleted_at.is_(None)).all()
    return next(row for row in rows if is_provider_fee_depot(row))


@pytest.mark.timeout(300)
def test_v3_binds_side_fees_and_pdf_reads_the_bound_comparison(session_factory):  # noqa: F811
    with session_factory() as session:
        mandate, _advisor, _created, analysis = _stored(session)
        inputs = analysis["inputs"]
        assert analysis["analysis_version"] == "DepotCheckAnalysisV3"
        assert inputs["side_fees_hash"] == _sha256(inputs["side_fees"])
        assert inputs["side_fees"]["benchmark_fee"] is None
        assert all(d["fee"] is None for d in inputs["side_fees"]["provider_depots"])
        bound = dca.bound_cost_comparison(inputs)
        assert dca.public_depot_check_payload(analysis)["cost_comparison"] == bound
        assert bound["ist"]["status"] == "not_recorded" and bound["difference_rappen"] is None
        pdf = _build_depotcheck_data(mandate, session, analysis=analysis)
        assert pdf.cost_comparison == bound and pdf.inputs_note is None
        # Spaeter erfasste Gebuehr: Input der IST-Prognose (F12) -> Strategie veraltet,
        # das gespeicherte PDF wird nicht mehr still ausgegeben.
        _advisory_depot(session, mandate).provider_fee_json = FEE
        session.commit()
        live = dca.capture_depot_check_inputs(session, mandate)
        assert [d["fee"]["annual_bps"] for d in live["side_fees"]["provider_depots"] if d["fee"]] == [110]
        assert live["side_fees_hash"] != inputs["side_fees_hash"]
        live_cmp = dca.bound_cost_comparison(live)
        assert live_cmp["ist"]["status"] == "recorded" and live_cmp["ist"]["pct_text"]
        with pytest.raises(ValueError, match="veraltet"):
            _build_depotcheck_data(mandate, session, analysis=analysis)
        # Benchmark-Gebuehr ist kein Allokations-Input: PDF bleibt beim Stand, mit Hinweis.
        _advisory_depot(session, mandate).provider_fee_json = None
        mandate.benchmark_fee_json = json.dumps({"annual_bps": 40, "fee_origin": "assumed_user_input",
                                                 "vat_status": "no_vat"}, sort_keys=True, separators=(",", ":"))
        session.commit()
        pdf = _build_depotcheck_data(mandate, session, analysis=analysis)
    assert pdf.cost_comparison == bound
    assert pdf.inputs_note and "Gebühren je Vergleichsseite" in pdf.inputs_note


@pytest.mark.timeout(300)
def test_v2_analysis_stays_readable_without_cost_comparison(session_factory):  # noqa: F811
    with session_factory() as session:
        mandate, _advisor, _created, analysis = _stored(session)
        legacy = copy.deepcopy(analysis)
        # [INT] 3e: V3 bindet auch die CMA des Tracking Errors (#1166) -- V2 hat
        # keinen der V3-Inputs, daher alle Nicht-V2-Schluessel entfernen.
        for key in set(legacy["inputs"]) - set(dca._INPUT_KEYS_V2):
            legacy["inputs"].pop(key)
        legacy["analysis_version"] = "DepotCheckAnalysisV2"
        body = {key: legacy[key] for key in dca._BODY_KEYS}
        legacy["analysis_hash"] = _sha256(body)
        legacy["analysis_snapshot_id"] = f"dca-{legacy['analysis_hash'][:24]}"
        dca.verify_depot_check_analysis(legacy)
        assert dca.public_depot_check_payload(legacy)["cost_comparison"] is None
        pdf = _build_depotcheck_data(mandate, session, analysis=legacy)
    assert pdf.cost_comparison is None
    # V3 ohne Seitengebuehren ist unvollstaendig (keine stille Herabstufung).
    forged = copy.deepcopy(legacy)
    forged["analysis_version"] = "DepotCheckAnalysisV3"
    with pytest.raises(dca.DepotCheckAnalysisIntegrityError):
        dca.verify_depot_check_analysis(forged)
