"""Codex H-297b F5 (zu H-291 3.1), SQLite-Pfad des Produktfreigabe-Gates.

* Alle Lesebefehle des Gates (ausgesetzte Regeln, Aenderung nach der
  Berechnung) laufen in EINER Lesetransaktion (ein Stand); pysqlite las sie
  vorher Befehl fuer Befehl im Autocommit. Die Transaktion endet mit dem Gate:
  keine Lesesperre ueber das Rendern hinaus, eine laufende Schreibtransaktion
  bleibt unangetastet.
* Rennen Gate -> Rendern -> Archiv: eine dazwischen committete wesentliche
  Aenderung erreicht keine finale Archivfassung (erneute Pruefung in
  ``_archive_final``, F2).

PostgreSQL (geteilte/exklusive Sperren, zwei echte Transaktionen):
tests/test_postgres_h297b_product_lock_live.py. Alle Werte sind fiktive Testwerte.
"""
from __future__ import annotations

import pytest
from sqlalchemy import text

from core.reason_codes import DomainError, ReasonCode
from tests.test_ccx_p1_snapshot_hash import session_factory  # noqa: F401
from tests.test_ccx_p4_allocation_publish import _mandate, _published
from tests.test_finalize_mandate_lock import _FakeRequest
from tests.test_h12_ccx_hygiene import _user
from tests.test_h291_product_data_reapproval import _change_product_of_run

CODE = ReasonCode.PRODUCT_DATA_REAPPROVAL_REQUIRED.value


def test_gate_reads_in_one_transaction_and_releases_it(session_factory, monkeypatch):
    import services.recommendation_release_gate as gate

    _advisor_id, _approver, mid, _aid, _run_id, _decision = _published(session_factory, "h297b-snap")
    seen = []
    original = gate._assert_runs_calculated_after_product_changes

    def probe(db, *args, **kwargs):
        seen.append(db.connection().connection.dbapi_connection.in_transaction)
        return original(db, *args, **kwargs)

    monkeypatch.setattr(gate, "_assert_runs_calculated_after_product_changes", probe)
    with session_factory() as db:
        db.commit()
        raw = db.connection().connection.dbapi_connection
        assert not raw.in_transaction
        gate.assert_client_output_product_release(db, _mandate(db, mid), channel=gate.CHANNEL_CLIENT_PDF)
        assert seen == [True], "Gate las ohne gemeinsamen Stand"
        assert not raw.in_transaction, "Lesetransaktion blieb ueber das Gate hinaus offen"


def test_gate_keeps_a_running_write_transaction(session_factory):
    import services.recommendation_release_gate as gate

    _advisor_id, _approver, mid, _aid, _run_id, _decision = _published(session_factory, "h297b-write")
    with session_factory() as db:
        db.execute(text("UPDATE mandates SET updated_at = updated_at WHERE id = :m"), {"m": mid})
        raw = db.connection().connection.dbapi_connection
        assert raw.in_transaction
        gate.assert_client_output_product_release(db, _mandate(db, mid), channel=gate.CHANNEL_CLIENT_PDF)
        assert raw.in_transaction  # nicht beendet, nichts verworfen
        db.rollback()


def test_change_committed_between_gate_and_archive_never_becomes_a_final_version(session_factory, monkeypatch):
    import routers.pdf_reports as pdf
    from models.review import ContractDocument

    advisor_id, _approver, mid, _aid, run_id, _decision = _published(session_factory, "h297b-race")
    original, raced = pdf._assert_client_pdf_fx_basis, []

    def change_after_gate(db, mandate):
        if not raced:
            raced.append(True)
            _change_product_of_run(session_factory, run_id, advisor_id, currency="EUR")
        return original(db, mandate)

    monkeypatch.setattr(pdf, "_assert_client_pdf_fx_basis", change_after_gate)
    with session_factory() as db:
        with pytest.raises(DomainError) as exc:
            pdf.get_portfolio_pdf(mandate_id=mid, request=_FakeRequest(), db=db, current_user=_user(db, advisor_id))
    assert raced and exc.value.reason_code == CODE, exc.value.as_detail()
    with session_factory() as db:
        assert db.query(ContractDocument).filter_by(mandate_id=mid, document_type="Anlagerezept").count() == 0
