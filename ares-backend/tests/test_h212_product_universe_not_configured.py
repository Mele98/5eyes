"""H-212 (H-208 §3): leeres bzw. nicht eingerichtetes Produktuniversum ist ein
typisierter fail-closed Block ``PRODUCT_UNIVERSE_NOT_CONFIGURED``.

Vorher endete ein Lauf ohne einen einzigen Kandidaten als Freitext-ValueError
"Produktselektion unvollstaendig ... Restriktionen lockern" -- der Berater
wurde auf die Kundenpraeferenzen gelenkt statt auf das fehlende Universum der
Firma (in der Produktion/EXE wird bewusst kein Musterkatalog angelegt, EXE-P).

Belegt wird:
- leerer Kandidatenpool -> 409 mit stabilem Reason-Code, deutscher Meldung,
  Jurisdiktion; kein Empfehlungslauf bleibt zurueck;
- private Produkte einer FREMDEN Firma machen das Universum nicht "eingerichtet";
- ein einziges sichtbares aktives Produkt hebt den Block auf (danach greifen die
  bestehenden, spezifischeren Pruefungen);
- der Block steht vor der Produktauswahl und erfindet keine Produkte.
Alle Namen sind TESTWERTE.
"""
from __future__ import annotations

import inspect
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import configure_mappers, sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from database import Base, new_uuid
from models import (  # noqa: F401
    allocation, clients, mandates, profiling, review, snapshots, users, wealth,
)

configure_mappers()

from core.reason_codes import DomainError, ReasonCode
from models.allocation import TargetAllocation
from models.mandates import Mandate
from models.review import Product, RecommendationRun
from models.users import User
from services import portfolio_engine
from services.foundation_example import FOUNDATION_MANDATE_NUMBER, upsert_foundation_example_case
from services.portfolio_engine import generate_recommendation_run
from services.product_eligibility import (
    PRODUCT_UNIVERSE_NOT_CONFIGURED_MESSAGE,
    require_configured_product_universe,
)


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'h212.db'}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _seed(s) -> Mandate:
    now = "2026-03-27T00:00:00.000Z"
    s.add(User(id="advisor-1", username="advisor", password_hash="h", full_name="Advisor (Test)",
               role="advisor", is_active=1, created_at=now, updated_at=now))
    s.commit()
    upsert_foundation_example_case(s, s.get(User, "advisor-1"))
    s.commit()
    return s.query(Mandate).filter(Mandate.mandate_number == FOUNDATION_MANDATE_NUMBER).one()


def _current_ta(s, mandate) -> TargetAllocation:
    return s.query(TargetAllocation).filter(
        TargetAllocation.mandate_id == mandate.id, TargetAllocation.is_current == 1).one()


def _generate(s, mandate):
    return generate_recommendation_run(
        db=s, mandate=mandate, user_id="advisor-1", preferences=None,
        target_allocation_id=_current_ta(s, mandate).id, run_type="Optimizer", depot_bank="Testbank Fiktiv")


def _empty_the_universe(s) -> None:
    # Katalog bleibt als Zeilen bestehen (Einmal-Seed), ist aber nicht mehr aktiv:
    # genau der Zustand "kein einziges aktives Produkt".
    s.query(Product).update({Product.is_active: 0})
    s.commit()


def test_empty_universe_is_a_typed_block_and_leaves_no_run(session_factory):
    with session_factory() as s:
        mandate = _seed(s)
        runs_before = s.query(RecommendationRun).filter(RecommendationRun.mandate_id == mandate.id).count()
        _empty_the_universe(s)
        with pytest.raises(DomainError) as excinfo:
            _generate(s, mandate)
        err = excinfo.value
        assert err.reason_code == ReasonCode.PRODUCT_UNIVERSE_NOT_CONFIGURED == "PRODUCT_UNIVERSE_NOT_CONFIGURED"
        assert err.status_code == 409
        detail = err.detail
        assert detail["reason_code"] == "PRODUCT_UNIVERSE_NOT_CONFIGURED"
        assert detail["message"] == PRODUCT_UNIVERSE_NOT_CONFIGURED_MESSAGE
        assert "Produktuniversum" in detail["message"] and "Administration" in detail["message"]
        assert detail["jurisdiction"] == "CH"
        # nicht mehr der irrefuehrende Hinweis auf Kundenrestriktionen als Loesung
        assert "chf_only" not in detail["message"]
        s.rollback()
        assert s.query(RecommendationRun).filter(RecommendationRun.mandate_id == mandate.id).count() == runs_before
        # kein Produkt wurde angelegt oder reaktiviert
        assert s.query(Product).filter(Product.is_active == 1).count() == 0


def test_foreign_firms_private_products_do_not_count(session_factory):
    with session_factory() as s:
        mandate = _seed(s)
        _empty_the_universe(s)
        template = s.query(Product).first()
        s.add(Product(
            id=new_uuid(), product_name="Privatfonds Fremdfirma (Test)", provider="Anbieter (Test)",
            product_type=template.product_type, asset_class=template.asset_class,
            sub_asset_class=template.sub_asset_class, currency=template.currency,
            tenant_id="fremde-firma-test", is_active=1,
            created_at=template.created_at, updated_at=template.updated_at,
        ))
        s.commit()
        with pytest.raises(DomainError) as excinfo:
            _generate(s, mandate)
        assert excinfo.value.reason_code == "PRODUCT_UNIVERSE_NOT_CONFIGURED"


def test_one_visible_active_product_lifts_the_block(session_factory):
    with session_factory() as s:
        mandate = _seed(s)
        _empty_the_universe(s)
        s.query(Product).filter(Product.id == s.query(Product.id).order_by(Product.id).limit(1).scalar_subquery()) \
            .update({Product.is_active: 1}, synchronize_session=False)
        s.commit()
        with pytest.raises((DomainError, ValueError)) as excinfo:
            _generate(s, mandate)  # ein Produkt deckt die Strategie nicht: spezifischere Pruefung
        assert getattr(excinfo.value, "reason_code", None) != "PRODUCT_UNIVERSE_NOT_CONFIGURED"


def test_configured_catalog_is_unaffected(session_factory):
    with session_factory() as s:
        mandate = _seed(s)
        assert s.query(Product).filter(Product.is_active == 1).count() > 0
        try:
            _generate(s, mandate)
        except DomainError as exc:  # z. B. fehlende Produktnachweise: nie der neue Block
            assert exc.reason_code != "PRODUCT_UNIVERSE_NOT_CONFIGURED"


def test_guard_helper_contract():
    require_configured_product_universe([object()], jurisdiction="CH")  # nicht leer: kein Block
    with pytest.raises(DomainError) as excinfo:
        require_configured_product_universe([], jurisdiction=None)
    assert excinfo.value.detail == {
        "reason_code": "PRODUCT_UNIVERSE_NOT_CONFIGURED",
        "message": PRODUCT_UNIVERSE_NOT_CONFIGURED_MESSAGE,
        "jurisdiction": None,
    }


def test_block_runs_before_run_creation_on_the_shared_pool():
    """H-212 C-H212-958-04: Resolver und Block stehen VOR der Laufanlage."""
    source = inspect.getsource(portfolio_engine.generate_recommendation_run)
    guard = source.index("require_configured_product_universe(products, jurisdiction=jurisdiction)")
    resolve = source.index("products = resolve_product_pool(db, mandate, run_context=run_context)")
    assert resolve < guard < source.index("run = RecommendationRun(") < source.index("eligible_products = eligible_slot_products(")
