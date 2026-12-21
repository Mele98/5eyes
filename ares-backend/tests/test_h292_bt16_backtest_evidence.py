"""H-292 BT-16 / Entscheid D10: Reproduzierbarkeit des Strategie-Backtests.

* Das Ergebnis traegt einen Fingerabdruck der Eingaben (Parameter, Gewichte,
  Datenzeilen mit Version, FX-Kurse). Er ist deterministisch und aendert sich,
  sobald eine Eingabe sich aendert -- auch bei einer still ueberschriebenen
  Datenzeile.
* Das Backtest-PDF wird wie die uebrigen Kunden-PDFs archiviert (PDF-Bytes,
  Pruefsumme, Inhalts-Hash) und nennt die Pruefnummer der Eingangsdaten.
"""
from __future__ import annotations

import datetime
import hashlib
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from tests.test_ccx_p1_snapshot_hash import session_factory  # noqa: F401

DE = ("Aktien", "Obligationen", "Immobilien", "Alternative", "Liquiditaet")


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def sf(tmp_path):
    from database import Base
    from models import (  # noqa: F401
        allocation, clients, mandates, profiling, review, snapshots, tenant, users, wealth,
    )

    engine = create_engine(f"sqlite:///{tmp_path / 'bt16.db'}",
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    yield SF
    engine.dispose()


def _seed(SF) -> str:
    from models.allocation import OptimizerPolicy, TargetAllocation
    from models.clients import Client
    from models.mandates import Mandate
    from models.snapshots import AssetClassAnnualReturn, AssetClassFxHistory
    from models.users import User

    t = _now()
    sfx = uuid.uuid4().hex[:6]
    adv, cid, mid, pid = f"adv-{sfx}", str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    with SF() as s:
        s.add(User(id=adv, username=adv, password_hash="h", full_name="A", role="advisor",
                   is_active=1, created_at=t, updated_at=t))
        s.add(Client(id=cid, client_number=f"C-{sfx}", first_name="T", last_name="E",
                     advisor_id=adv, created_at=t, updated_at=t))
        s.add(Mandate(id=mid, client_id=cid, mandate_number=f"M-{sfx}", mandate_type="Anlageberatung",
                      opened_at=t, base_currency="CHF", created_at=t, updated_at=t))
        s.add(OptimizerPolicy(id=pid, policy_name="T", version=1, is_current=1, valid_from=t,
                              optimizer_engine="goal_based_v1", max_real_estate_bps=2000,
                              max_alternatives_bps=1000, min_liquidity_bps=0,
                              created_by=adv, created_at=t, updated_at=t))
        band = {f"band_{b}_{m}_bps": (0 if m == "min" else 10000)
                for b in ("equities", "bonds", "real_estate", "alternatives", "liquidity")
                for m in ("min", "max")}
        s.add(TargetAllocation(
            id=str(uuid.uuid4()), mandate_id=mid, version=1, is_current=1,
            target_equities_bps=6000, target_bonds_bps=3000, target_real_estate_bps=500,
            target_alternatives_bps=0, target_liquidity_bps=500,
            advisory_wealth_at_generation_rappen=500_000_00, policy_id=pid,
            set_by=adv, set_at=t, created_at=t, updated_at=t, **band,
        ))
        for y in range(2015, 2021):
            for de in DE:
                s.add(AssetClassAnnualReturn(id=str(uuid.uuid4()), year=y, asset_class=de,
                                             return_bps=300 + y - 2015, source="test",
                                             created_at=t, updated_at=t))
        s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency="USD", price_date="2018-12-31",
                                  rate_to_chf_x10000=9800, source="t", created_at=t, updated_at=t))
        s.commit()
    return mid


def _run(SF, mid, **kw):
    from models.mandates import Mandate
    from services.backtest_strategy import run_strategy_backtest

    with SF() as s:
        return run_strategy_backtest(s, s.get(Mandate, mid), **kw)


def test_result_carries_deterministic_input_fingerprint(sf):
    mid = _seed(sf)
    a = _run(sf, mid)
    b = _run(sf, mid)
    h = a.get("input_evidence_hash")
    assert isinstance(h, str) and len(h) == 64
    assert h == b.get("input_evidence_hash")
    ev = a.get("input_evidence") or {}
    assert ev.get("kind") == "ares.backtest.input.v1"
    assert ev.get("annual_return_rows") == 30
    assert ev.get("fx_rate_rows") == 1


def test_fingerprint_changes_with_parameters(sf):
    mid = _seed(sf)
    base = _run(sf, mid)["input_evidence_hash"]
    assert _run(sf, mid, strategy_fee_bps=50)["input_evidence_hash"] != base
    assert _run(sf, mid, start_year=2016)["input_evidence_hash"] != base
    assert _run(sf, mid, benchmark_weights_bps={"equities": 10000})["input_evidence_hash"] != base


def test_fingerprint_changes_when_data_row_is_overwritten(sf):
    from models.snapshots import AssetClassAnnualReturn, AssetClassFxHistory

    mid = _seed(sf)
    base = _run(sf, mid)["input_evidence_hash"]
    with sf() as s:
        row = s.query(AssetClassAnnualReturn).filter_by(year=2017, asset_class="Aktien").one()
        row.return_bps += 1
        s.commit()
    after_return = _run(sf, mid)["input_evidence_hash"]
    assert after_return != base, "still ueberschriebene Renditezeile aendert den Fingerabdruck nicht"
    with sf() as s:
        fx = s.query(AssetClassFxHistory).one()
        fx.rate_to_chf_x10000 = 9700
        s.commit()
    assert _run(sf, mid)["input_evidence_hash"] != after_return, "FX-Kurs nicht im Fingerabdruck"


def test_fingerprint_ignores_rows_outside_window(sf):
    from models.snapshots import AssetClassAnnualReturn

    mid = _seed(sf)
    base = _run(sf, mid, start_year=2016, end_year=2019)["input_evidence_hash"]
    with sf() as s:
        row = s.query(AssetClassAnnualReturn).filter_by(year=2020, asset_class="Aktien").one()
        row.return_bps += 5
        s.commit()
    assert _run(sf, mid, start_year=2016, end_year=2019)["input_evidence_hash"] == base


def test_pdf_shows_input_fingerprint():
    import datetime as _dt

    from services.pdf.base import BacktestData, PDFContext
    from services.pdf.documents.backtest import build_backtest_flowables

    ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=_dt.date(2026, 12, 21),
                     base_currency="CHF")
    data = BacktestData(mandate_number="M-1", initial_value_rappen=100_00,
                        soll_weights_bps={"equities": 10000}, start_year=2016, end_year=2020,
                        soll_wealth_path_rappen=[(2015, 100_00), (2020, 120_00)],
                        input_evidence_hash="ab" * 32)
    texts = [str(getattr(f, "text", "")) for f in build_backtest_flowables(ctx, data)]
    # KN3-B: im Kunden-PDF gekuerzt (8 Zeichen), nie die volle Hex-Folge.
    assert any("Prüfnummer der Eingangsdaten: " + "ab" * 4 + "<" in t for t in texts), texts
    assert not any("ab" * 32 in t for t in texts)


def _seed_returns(db) -> None:
    from models.snapshots import AssetClassAnnualReturn

    t = _now()
    for y in range(2016, 2021):
        for de in DE:
            db.add(AssetClassAnnualReturn(id=str(uuid.uuid4()), year=y, asset_class=de,
                                          return_bps=250 + y - 2016, source="test",
                                          created_at=t, updated_at=t))
    db.commit()


def _backtest_pdf(db, mid, user):
    import routers.pdf_reports as pdf
    from tests.test_finalize_mandate_lock import _FakeRequest

    return pdf.get_backtest_pdf(mandate_id=mid, request=_FakeRequest(), db=db, current_user=user)


def _backtest_docs(db, mid):
    from models.review import ContractDocument

    return db.query(ContractDocument).filter(
        ContractDocument.mandate_id == mid,
        ContractDocument.document_type == "Sonstiges",
        ContractDocument.title == "Strategie-Backtest",
    ).all()


def test_backtest_archive_type_is_allowed_by_schema_check():
    """Die Test-DB (create_all) kennt den CHECK nicht -- deshalb hier gegen
    Schema-SQL und Pydantic-Literal pruefen (CI-Livetest: 422 bei
    unbekanntem Typ)."""
    import typing
    from pathlib import Path

    from routers.pdf_reports import BACKTEST_DOCUMENT_TYPE
    from schemas.review import ContractDocumentCreate

    sql = (Path(__file__).resolve().parents[1] / "ares_schema.sql").read_text(encoding="utf-8")
    block = sql[sql.index("CREATE TABLE IF NOT EXISTS contract_documents"):]
    block = block[:block.index("title ")]
    assert f"'{BACKTEST_DOCUMENT_TYPE}'" in block
    allowed = typing.get_args(ContractDocumentCreate.model_fields["document_type"].annotation)
    assert BACKTEST_DOCUMENT_TYPE in allowed


@pytest.mark.timeout(300)
def test_backtest_pdf_is_archived_with_checksum(session_factory):  # noqa: F811
    """Echter Publikationsweg (finalisiert + Vier-Augen-publiziert): die finale
    Fassung des Backtest-PDFs liegt im Dokumentarchiv (Bytes, Pruefsumme,
    Inhalts-Hash mit Eingangs-Fingerabdruck); gleicher Inhalt -> keine neue
    Version."""
    from tests.test_ccx_p4_allocation_publish import _published
    from tests.test_h12_ccx_hygiene import _user

    advisor_id, _approver, mid, *_rest = _published(session_factory, "bt16")
    with session_factory() as db:
        _seed_returns(db)
        user = _user(db, advisor_id)
        resp = _backtest_pdf(db, mid, user)
        docs = _backtest_docs(db, mid)
        assert len(docs) == 1, "Backtest-PDF nicht archiviert"
        doc = docs[0]
        assert doc.content_hash and len(doc.content_hash) == 64
        assert doc.checksum_sha256 == hashlib.sha256(resp.body).hexdigest()
        assert doc.bound_target_allocation_id
        _backtest_pdf(db, mid, user)
        assert len(_backtest_docs(db, mid)) == 1
